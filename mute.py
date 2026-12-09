"""Lotus's mute, kept in logs/mute.json while it lasts, so a restart stays muted and the dashboard and the watchdog
can see it. Two levels:
  agent      Lotus stops hearing the room: lines are still recorded and logged (tagged "muted"), but none reach the
             gate or Opus, and they're left out of the transcript store.
  recording  a private stretch: nothing is written either (no audio, no lines, no transcript in lotus.log). The ears
             still run, in memory only, so Lotus can hear its name.
Either way, a line with its name (listener.WAKE) wakes it before any model sees the line. A mute ends then, when its
minutes run out, or at the latest at 4 am, the day boundary (listener.day), so a forgotten mute can't leave it deaf.
A pause for a call ("call": its key) and a mute someone asked for are separate, and end separately. With both, the file is
the call's, the stricter, and has the rest in "also".

Lotus's mute tool sets either. A plain "Lotus, off the record" sets the second in code (off_record, Room.go_off_record).
"""
import datetime, json, os, re, time

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "logs", "mute.json")
LEVELS = ("agent", "recording")
NUMBERS = {"half an": 0.5, "half": 0.5, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
           "fifteen": 15, "twenty": 20, "thirty": 30, "forty five": 45, "forty": 40, "fifty": 50, "sixty": 60, "ninety": 90}
N = "|".join(NUMBERS) + r"|\d{1,20}"
# A plain request to stop recording (off_record): a sentence that opens with Lotus's name and one of these is one, whatever
# follows it. A mute that wasn't meant is said aloud, and its name ends it; a secret saved isn't undone. Only what says
# when ("stop recording at five": LATER) or makes it talk about the request itself ("off the record mode is nice": MODE) is left
# to the model, and so is "don't record it": that's a thing, where "this" is the conversation. Every repeat has a limit: Whisper can loop on a word, and an
# open-ended one took minutes on such a line, with the ears waiting.
FILL = (r"(?:(?:hey|hi|hello|ok|okay|yo|so|and|but|uh|um|oh|well|right|yeah|yes|no|actually|wait|hold on|hang on|sorry(?: about (?:this|that))?|excuse me"
        r"|one (?:thing|sec|second|moment)|please|just|all ?right)\W{1,4}){0,4}")
LATER = r"(?:at|on|in|by|when|whenever|if|once|after|before|unless|until|till|from|during|tomorrow|tonight|later|next|every|with|about|to)\b(?!')"
SAY = r"(?: that)? (?:i|we)(?: say| said|'re saying| are saying)\b"   # "anything we say": all of it, but "anything" alone when "on this call" follows, which isn't a time (LATER)
THIS = rf"(?:(?:any of )?this(?: (?:conversation|chat|part|bit|meeting|call|discussion|stuff))?|us|me|(?:anything|everything)(?:{SAY}(?! (?!to be (?:recorded|saved)){LATER}))?|the rest|the next (?:part|bit)|(?:our|the) (?:conversation|chat)|what (?:i|we) say)"
IT = rf"(?:{THIS}|that|it)"
WHAT = rf"(?: {IT}\b(?!'s\b| is\b| was\b))?"   # "stop recording this", not "stop recording this is private"
STOP = "|".join((   # what they want, said as an order or a wish
    r"(?:(?:go|be|stay) )?off the record", rf"(?:keep|take|have|make) {IT} off the record",
    rf"(?:i|we)(?: want|'d like| would like) {IT} off the record", rf"{IT} (?:is|stays|should be|needs to be) off the record",
    rf"(?:stop|pause) (?:(?:the )?recording|transcribing|(?:taking|making) (?:any )?notes|listening and recording|saving){WHAT}",
    r"turn (?:off (?:the )?recording|(?:the )?recording off)", r"(?(name)no (?:more )?recording|(?!))",   # with no name first, it's an answer
    rf"(?:don't|do not|not|(?:i|we) (?:don't|do not) want you to) (?:(?:record|transcribe)(?! (?:it|that)\b(?!')){WHAT}"
    rf"|(?:save|store|log) {THIS}(?:(?<=thing)(?=(?: that)? (?:i|we)\b)|(?! (?!please|now|right now|for)\w))|(?:take|make) (?:any )?notes|write {THIS} down)",
    r"(?:i|we)(?: (?:don't|do not) want to|'d rather not| would rather not) be recorded", rf"(?:i|we) (?:don't|do not) want {IT} (?:to be )?(?:recorded|saved)",
    "go private"))
POLITE = r"(?:please|now|right now|thanks|thank you|ok|okay|for (?:now|me|us)|from (?:here|now)(?: on)?|if you (?:can|could|don't mind))\b"
UNIT = r"(?:seconds?|secs?|moment|minutes?|hours?|bit|while|day|evening|call|meeting|conversation|chat)\b"
TAIL = (rf"(?>(?:\W{{1,3}}(?:{POLITE}|(?:until|till) [\w']{{1,20}}"
        rf"|for (?:(?:{N}|{UNIT}|the|next|rest|of|a|few|couple|another|about|just|more|quarter|whole|this|our|and|little|like|maybe|some|long|good|or|so) ){{1,8}}{UNIT}(?: and a half)?)){{0,3}})")
MODE = r"(?:mode|feature|button|setting|option|thing|stuff|is|isn't|was|are|means?|does|doesn't|works?)\b"
ASKED = re.compile(
    rf"(?:^|(?<=[.!?]))(?>\W{{0,3}}){FILL}(?P<name>lotus\W{{1,4}}(?:(?:and )?then\W{{1,4}})?{FILL})?"
    r"(?:(?P<may>(?:can|could|would|will) (?:you|we)) |let'?s |let us |(?:i|we)(?: want| need|'d like| would like)(?: you)? to )?(?:(?:please|just) ){0,2}"
    rf"(?>{STOP})\b(?P<how>{TAIL})(?P<named>[, ]{{1,3}}lotus\b(?P<how2>{TAIL}))?\s{{0,3}}"
    rf"(?P<end>[.!?…]{{1,3}}|[,;:–—]|$|\b(?=\w)(?!{MODE})(?:(?<=off the record )|(?!{LATER})))", re.I)
# How long, when that's all they said of it: "for ten minutes", "for an hour and a half", "for an hour and fifteen minutes".
PART = re.compile(rf"(?:({N}) )?(hour|minute)s?( and a half)?", re.I)
LASTS = re.compile(rf"(?:\W{{1,3}}{POLITE})*\W{{1,3}}for (?:the next )?{PART.pattern}(?: (?:and )?{PART.pattern})*(?:\W{{1,3}}{POLITE})*", re.I)
AGAIN = re.compile(rf"\b(?!an\b)(?:{N}|minutes?|hours?|longer|more|couple|few|quarter|until|till)\b", re.I)
CALLED = re.compile(rf"(?:^|(?<=[.!?]))(?>\W{{0,3}}){FILL}lotus(?:\s{{0,2}}[.!?\u2026]|\W{{0,4}}{FILL}$)", re.I)   # its name by itself: the request is still to come
# What a line with its name may be about (on_privacy). PRIVACY wakes Lotus for a voice it doesn't know; HEARD is broader, and
# only ever has code say a sentence (Room.tell_how): "Lotus, delete that last email." is nobody's worry, and goes where it would.
PRIVACY = (r"record(?:s|ed|ing|ings)?|notes?|transcri\w{1,9}|listen(?:s|ed|ing)?|privat\w{1,4}|privacy|confidential|mute"
           r"|(?:save|saving|saved|store|storing|stored|keep|keeping|kept) (?:all |any of )?(?:this|that|what|anything|everything)|between us|writ(?:e|ing) (?:this|that|it) down")
HEARD = PRIVACY + (r"|hear(?:s|d|ing)?|sav(?:e|es|ed|ing)|stor(?:ed|ing)|keep(?:s|ing)?|kept|delete|erase|microphone"
                   r"|(?:can|could|would|will) you (?:please |just )?stop")


TOLD_S = 40   # since Lotus said how, "Off the record, please." needs no name


def said_how(voiced, now=None):
    """Whether Lotus, the model or code, has just said how to go off the record (`told` below). voiced: [(when, what it said)]."""
    return any(re.search(r"off.the.record|stop recording", t, re.I) for at, t in voiced if (now or time.time()) - at < TOLD_S)


def off_record(text, called=False, told=False):
    """The one rule for it, in a room (listener.Room.asks_off_record) and on a call (call.Call.asks_off). A plain request to Lotus to stop recording ("Lotus, off the record", "hey Lotus, can you stop recording for an
    hour"): (its minutes, None when none were plainly said; where in the text it ends), or None. `called`: its name was
    said just before, so the request needn't have it. `told`: Lotus has just said how, so a line that's the request and
    nothing else needn't. "Lotus, off the record?" asks if it is. A time that isn't all they said of it ("an hour, maybe
    two") is none, which lasts until its name: never shorter than they asked."""
    t = re.sub(r"--+|(?<=\s)-(?=\s)", lambda m: "," * len(m[0]), text)   # a dash
    t = t.translate({0x2019: "'", ord("-"): " "})   # a curly apostrophe; "off-the-record", "forty-five"
    m = next((m for m in ASKED.finditer(t) if (called or m["name"] or m["named"] or CALLED.search(t, 0, m.start()) or (told and m.span() == (0, len(t))))
              and (m["may"] or m["how"] or m["how2"] or "?" not in m["end"])), None)
    if m is None: return None
    how = m["how"] + (m["how2"] or "")
    if not LASTS.fullmatch(how) or AGAIN.search(t, m.end()): return None, m.end()
    return sum(((int(n) if n.isdigit() else NUMBERS[(n or "one").lower()]) + bool(half) / 2) * (60 if unit.lower() == "hour" else 1)
               for n, unit, half in PART.findall(how)), m.end()


def on_privacy(text, called=False, about=PRIVACY):
    """A line that says Lotus's name (`called`: said just before) and may be `about` being recorded. Not a plain request."""
    return bool((called or re.search(r"\blotus\b", text, re.I)) and re.search(rf"\b(?:{about})\b", text, re.I))


def day_end(now):
    """The next 4 am after `now`."""
    end = now.replace(hour=4, minute=0, second=0, microsecond=0)
    return end if end > now else end + datetime.timedelta(days=1)


def make(minutes, level, reason, now=None):
    """A mute from now for `minutes` (None or 0: until woken), never past the next 4 am."""
    now = now or datetime.datetime.now()
    cap = day_end(now)
    until = min(now + datetime.timedelta(minutes=min(float(minutes), 24 * 60)), cap) if minutes and float(minutes) > 0 else cap
    return {"since": now.isoformat(timespec="seconds"), "until": until.isoformat(timespec="seconds"),
            "level": level if level in LEVELS else "agent", "reason": " ".join(str(reason or "").split())[:300]}   # one line: a visitor's Lotus may give it


def active(m, now=None):
    return bool(m) and datetime.datetime.fromisoformat(m["until"]) > (now or datetime.datetime.now())


def read_all(path=None, now=None):
    """The mutes whose time isn't up, the one in force first (none: no file, or an unreadable one)."""
    try:
        with open(path or PATH) as f: m = json.load(f)
        return [x for x in (m, *m.pop("also", ())) if active(x, now)]
    except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError): return []


def read(path=None, now=None):
    """The mute in force, or None."""
    return next(iter(read_all(path, now)), None)


def save(m, path=None):
    path = path or PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f: json.dump(m, f)
    os.replace(tmp, path)   # the dashboard never reads half a file


def clear(path=None):
    try: os.remove(path or PATH)
    except FileNotFoundError: pass
