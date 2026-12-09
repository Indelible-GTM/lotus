"""Quality numbers from a hosted Lotus: how fast it answers, when it misses a request, talks over someone, hears itself
or freezes. Lotus's makers see them across everyone (PostHog, through Lotus ID) to find where Lotus goes wrong and fix it.

Numbers and fixed kinds only. Every event is checked against SCHEMA before it is written here, and again by Lotus ID
(POST /device/telemetry) before it goes on: a name or key not listed, a string not in its list, or a number out of its
range drops the whole event. So no words, names, emails, transcripts, app names or anything typed can leave this way,
whatever a caller passes. Lotus ID adds the person's random id; PostHog never sees an IP or this machine.

Off unless LOTUS_TELEMETRY=1, which only a hosted machine sets (cloud/start.sh): a self-hosted Lotus sends nothing.

- note(event, **props): from any of the machine's programs (listen.py, the relay bridge, the sign-in check). One line
  appended to logs/telemetry.jsonl. Never raises and never touches the network, so the voice never waits on it.
- ship(): its own process at the lowest CPU priority (`nice -n 19 python3 telemetry.py ship`). Every SHIP_S it takes the
  spool, sends it to Lotus ID's POST /device/telemetry in one request and deletes it, sent or not: offline means dropped.
  At most DAY_MAX events leave a machine a day, and gate scores (LOW) stop first, at LOW_MAX.
- LOCAL kinds (room_opened) are never sent: the shipper adds them up into one daily_use per day.
- Watch: what listener.Room tells it as lines come and Lotus speaks. It flags missed requests (the same person says the
  same thing again, or "did you hear me", within MISSED_S of a line Lotus never answered) and sums each conversation. It
  holds the last few lines' words in memory for that, never writes them, and sends only the flag and timings.

    python3 telemetry.py ship        # the loop (cloud/start.sh)
    python3 telemetry.py show        # what is waiting to go, and today's counts
"""
import collections, datetime, json, os, re, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
LOGS = os.path.join(HERE, "logs")
SPOOL = os.path.join(LOGS, "telemetry.jsonl")
STATE = os.path.join(LOGS, "telemetry-day.json")
SPOOL_MAX = 512 * 1024    # bytes: past this (the shipper isn't running) new events are dropped, not piled up on the disk
SHIP_S = 60
DAY_MAX = 600             # events a machine sends a day (PostHog's free plan is 1M a month across everyone)
LOW_MAX = 200             # ...of which gate scores, the most numerous and least urgent
BATCH = 200               # the most one request carries (Lotus ID refuses more)
KEEP_S = 47 * 3600        # older than this isn't sent: Lotus ID moves anything past 48 h to 48 h ago, the wrong day
MISSED_S = 60             # a repeat or "did you hear me" this soon after a line Lotus never answered is a missed request

# What each kind of event may carry: a number type with its range, or a tuple of the only strings allowed.
ROOMS = ("phone", "browser", "board", "mac", "call", "other")
BRAINS = ("opus", "claude", "codex", "other")
MODELS = ("opus", "sonnet", "haiku", "fable", "gpt", "other")
STT = ("groq", "deepgram", "openai", "openrouter", "cloudflare", "whisper", "other")   # stt.py's providers (whisper: self-hosted); a test keeps them the same
MS = (int, -60_000, 3_600_000)        # ms (a stamp can sit just before the end of the line it is measured from)
SECS = (int, 0, 7 * 86_400)
COUNT = (int, 0, 1_000_000)
STT_MS = (int, 0, 600_000)            # one utterance's audio
STT_USE = {**{f"stt_{p}_s": COUNT for p in STT}, **{f"stt_{p}_n": COUNT for p in STT}}   # daily_use's audio seconds and requests
P = (float, 0.0, 1.0)
MATCH = (float, 0.0, 200.0)           # ownvoice.match's score: under ~10 for a person's voice, a median of 24 for a simulated echo
B = (bool,)
# Which image the machine runs, on every event, so a fix can be compared before and after across machines: the tag of
# Fly's FLY_IMAGE_REF (cloud/build.sh labels images cloud-<commit>). Only this shape of label passes.
BUILD = (re.compile(r"[a-z]{1,20}-(?:[0-9a-f]{7,40}|[0-9a-z]{26})"),)   # a word and a commit, or a Fly deployment id
SCHEMA = {
    # one answered exchange (listener.Session.timing): ms from the end of the last line heard. audio is the first word.
    "turn": {"outcome": ("said", "held", "quiet", "stopped"), "whisper_after_pause": MS, "gate_ms": MS, "handed": MS,
             "sent": MS, "first_token": MS, "say": MS, "clear_wait_ms": MS, "audio": MS, "turn_ms": MS, "api_ms": MS,
             "room": ROOMS, "brain": BRAINS, "via": ("visit",)},   # via visit: answered in a teammate's room, timed from its send, no outcome
    # a line the gate scored while Lotus was asleep (listener.Room.on_line). lag_ms: from the line's end to its score.
    "gate": {"addressed": P, "help": P, "job": P, "woke": B, "named": B, "solo": B, "lag_ms": MS, "gate_ms": MS, "room": ROOMS},
    # Watch.line: how (a repeat, or a check like "are you there"), how long after the unanswered line, and that line's gate
    "missed_request": {"how": ("repeat", "check"), "gap_s": (int, 0, 600), "woke": B, "named": B, "addressed": P,
                       "room": ROOMS, "brain": BRAINS},
    "talked_over": {"look": B, "room": ROOMS},                     # someone spoke over Lotus and it stopped (Room.talked_over)
    # ...or would have, but Lotus didn't stop: the board was re-learning its echo (Room.echo_until). Once per reply.
    "talkover_ignored": {"lockout_left_s": (int, 0, 600), "room": ROOMS},
    # a line Lotus took for its own voice and dropped (Room.echo): its length in words and the share of them in Lotus's
    # recent words. Real echo is a whole sentence near 1.0; a person re-asking is a few words at 0.7-0.9 (Dec 3).
    # aec: the room page's browser said it cancels echo (board.Wifi.canceller). A self_echo with aec true is a leak.
    "self_echo": {"words": (int, 0, 1000), "match": P, "aec": B, "room": ROOMS},
    # a room page let Lotus's own voice through (ownvoice): Lotus knew it by its sound and kept talking (once per reply), or
    # stopped, and the words heard look like its own (Room.stopped_itself). The second is the failure: a reply cut off with nobody talking.
    "own_voice": {"how": ("kept", "stopped"), "match": MATCH, "aec": B, "room": ROOMS},
    # a reply nobody heard: no room page or board was on ("gone"), or the one it went to left or played no sound ("unheard").
    # owed: it's said again later, and those tries aren't counted. late: one counted before had been played after all.
    "unheard": {"why": ("gone", "unheard", "late"), "owed": B, "room": ROOMS},
    # a room page's mic level during Lotus's last reply and the room's, in dBFS ("echo:<reply>:<room>", room.js): calibration
    "echo_level": {"reply_db": (int, -120, 0), "room_db": (int, -120, 0), "aec": B, "room": ROOMS},
    "interrupted": {"how": ("talked_over", "owed", "as_it_began"), "room": ROOMS},   # a reply cut off
    "worker": {"phase": ("started", "done"), "outcome": ("done", "failed", "stopped", "other"), "model": MODELS,
               "agent": ("claude", "codex", "sdk", "other"), "duration_s": SECS},
    "freeze": {"what": ("listener_hung", "brain_stuck", "brain_stalled"), "seconds": SECS, "workers": COUNT},
    "restart": {"why": ("start", "hung", "brain_stuck")},
    "signin_dropped": {"sign_in": ("claude", "codex")},
    "room_failed": {"reason": ("board", "lotus", "busy", "other"), "room": ROOMS},
    "conversation": {"lines": COUNT, "unknown_lines": COUNT, "voices": (int, 0, 100), "turns": COUNT, "woke": COUNT,
                     "missed": COUNT, "duration_s": SECS, "aec": B, "room": ROOMS,
                     # how sure Lotus was of who spoke (voicelevels.Counts): lines by level, long looks and their time summed, times it was left unsure
                     **dict.fromkeys(("sure_lines", "probably_lines", "none_lines", "long_looks", "long_sure", "long_slow", "asked_who"), COUNT),
                     "long_ms": (int, 0, 1_000_000_000)},
    # a day of use: rooms opened by kind, exchanges, and audio sent to each transcription provider (stt_<provider>_s
    # seconds, _n requests), what transcription costs per person (Deepgram bills by the audio second)
    "daily_use": {"rooms": COUNT, "turns": COUNT, **{k: COUNT for k in ROOMS}, **STT_USE},
    "room_opened": {"room": ROOMS},                                # LOCAL: summed into daily_use
    "stt": {"provider": STT, "ms": STT_MS},             # LOCAL: one utterance transcribed (listen.py), summed
}
LOCAL = {"room_opened", "stt"}
LOW = {"gate", "echo_level"}   # the numerous calibration kinds: first to stop at LOW_MAX


def on(): return os.environ.get("LOTUS_TELEMETRY") == "1"


def clean(event, props, local=False):
    """props checked against SCHEMA[event], or None if anything in them isn't allowed. None values are left out. The
    range is checked before rounding, so NaN, infinity and a number too big for a float fail it rather than raise."""
    spec = SCHEMA.get(event) if isinstance(event, str) else None
    spec = spec and {**spec, "build": BUILD}
    if spec is None or (event in LOCAL and not local) or not isinstance(props, dict): return None
    out = {}
    for k, v in props.items():
        if v is None: continue
        s = spec.get(k) if isinstance(k, str) else None
        if s is None: return None
        if isinstance(s[0], re.Pattern):                            # a label of a fixed shape
            if not (isinstance(v, str) and s[0].fullmatch(v)): return None
        elif isinstance(s[0], str):                                 # one of a fixed list
            if not (isinstance(v, str) and v in s): return None
        elif s[0] is bool:
            if not isinstance(v, bool): return None
        else:                                                       # a bool is not a number here
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not s[1] <= v <= s[2]: return None
            v = round(v) if s[0] is int else round(float(v), 3)
        out[k] = v
    return out


def within(v, kind):
    """v moved into a number kind's range (MS, SECS, ...), for a measure whose outliers are the point: past the range,
    clean() would drop the whole event."""
    return max(kind[1], min(kind[2], v))


def room_kind(kind):
    """A device's kind (board.Wifi.device, the relay's hello) as one of ROOMS."""
    k = str(kind or "").lower()
    return k if k in ROOMS else "other"


def stt_kind(provider):
    p = str(provider or "").lower()
    return p if p in STT else "other"


def model_kind(model):
    m = str(model or "").lower()
    return next((k for k in MODELS[:-1] if k in m), "other")


def build():
    """The image tag from FLY_IMAGE_REF ("registry.fly.io/lotus-cloud-img:cloud-2fc4713" gives "cloud-2fc4713"), or None."""
    tag = os.environ.get("FLY_IMAGE_REF", "").rpartition(":")[2].lower()
    return tag if BUILD[0].fullmatch(tag) else None


def note(event, **props):
    """One event onto the spool, if this is a hosted machine and it's allowed, with the machine's build. Never raises."""
    if not on(): return False
    try:
        c = clean(event, {"build": build(), **props}, local=True)
        if c is None:
            print(f"         (telemetry: {event!r} not sent, not in telemetry.SCHEMA)", file=sys.stderr); return False
        line = json.dumps({"e": event, "at": round(time.time(), 3), "p": c}) + "\n"
        os.makedirs(LOGS, exist_ok=True)
        with open(SPOOL, "a") as f:
            if f.tell() > SPOOL_MAX: return False
            f.write(line)
        return True
    except Exception:
        return False


def quietly(fn, *args):
    """fn(*args) for a hook in Lotus's own path (listener.Room, Session): off, it isn't run; a mistake in it is printed and
    swallowed, so counting can never stop Lotus hearing or speaking (a fake room missing one method hung a test)."""
    if not on(): return None
    try: return fn(*args)
    except Exception as e:
        print(f"         (telemetry: {getattr(fn, '__name__', 'hook')} failed, {type(e).__name__}: {str(e)[:80]})", file=sys.stderr)
        return None


# ---------------------------------------------------------------------------------------------------------- shipping
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _day(at): return datetime.datetime.fromtimestamp(at).strftime("%Y-%m-%d")


def _state(now):
    """The day's counts (logs/telemetry-day.json), or a fresh day's if the file is missing or not in its shape."""
    try:
        with open(STATE) as f: s = json.load(f)
        if (isinstance(s, dict) and isinstance(s.get("day"), str) and DAY.fullmatch(s["day"])
                and type(s.get("sent")) is int and type(s.get("low")) is int and isinstance(s.get("use"), dict)
                and all(type(v) is int for v in s["use"].values())): return s
    except (OSError, ValueError): pass
    return {"day": _day(now), "sent": 0, "low": 0, "use": {}}


def _save(s):
    os.makedirs(LOGS, exist_ok=True)
    with open(STATE + ".tmp", "w") as f: json.dump(s, f)
    os.replace(STATE + ".tmp", STATE)


def _drain():
    """The spool's records: taken by rename (writers start a new file), read and deleted. A line that isn't JSON is
    skipped, not the rest with it."""
    taken = SPOOL + ".sending"
    try: os.replace(SPOOL, taken)
    except OSError: return []
    try:
        with open(taken, errors="replace") as f: lines = f.readlines()
    except OSError: lines = []
    finally:
        try: os.remove(taken)
        except OSError: pass
    recs = []
    for l in lines:
        try: recs.append(json.loads(l))
        except (ValueError, RecursionError): pass
    return recs


def _roll(s, day, out):
    """A later day: the last one's daily_use goes out (if Lotus was used), and the counts start again. Never backwards:
    a line stamped before the day it is taken on (written just before midnight) counts in that day."""
    if day <= s["day"]: return
    use = s["use"]
    props = {"build": build(), "rooms": use.get("rooms", 0), "turns": use.get("turns", 0), **{k: use[k] for k in ROOMS if k in use}}
    for p in STT:   # audio summed in ms (take), sent in whole seconds
        if f"stt_{p}_n" in use:
            props[f"stt_{p}_s"] = within(round(use.get(f"stt_{p}_ms", 0) / 1000), STT_USE[f"stt_{p}_s"])
            props[f"stt_{p}_n"] = within(use[f"stt_{p}_n"], STT_USE[f"stt_{p}_n"])
    u = clean("daily_use", props)
    if s["use"] and u:
        end = datetime.datetime.strptime(s["day"], "%Y-%m-%d").replace(hour=23, minute=59).timestamp()
        out.append({"event": "daily_use", "at": end, "props": u})
    s.update(day=day, sent=0, low=0, use={})


def take(now=None):
    """The events to send now, from the spool (taken and deleted) and the day's counts: LOCAL ones summed, the day's caps
    applied. Updates the day's state. A record whose time isn't a number from the last KEEP_S is skipped."""
    now = time.time() if now is None else now
    s, out = _state(now), []
    for r in _drain():
        at = r.get("at") if isinstance(r, dict) else None
        if isinstance(at, bool) or not isinstance(at, (int, float)) or not now - KEEP_S <= at <= now + 300: continue
        e, p = r.get("e"), clean(r.get("e"), r.get("p"), local=True)
        if p is None: continue
        _roll(s, _day(at), out)
        if e == "room_opened":
            s["use"]["rooms"] = s["use"].get("rooms", 0) + 1
            s["use"][p.get("room", "other")] = s["use"].get(p.get("room", "other"), 0) + 1
            continue
        if e == "stt":
            k = f"stt_{p.get('provider', 'other')}"
            s["use"][k + "_ms"] = s["use"].get(k + "_ms", 0) + p.get("ms", 0); s["use"][k + "_n"] = s["use"].get(k + "_n", 0) + 1
            continue
        if e == "turn": s["use"]["turns"] = s["use"].get("turns", 0) + 1
        out.append({"event": e, "at": r["at"], "props": p})
    _roll(s, _day(now), out)
    out.sort(key=lambda ev: (ev["event"] != "daily_use", ev["event"] in LOW))   # first in line for the day's cap; gate last
    kept = []
    for ev in out:
        if ev["at"] < now - KEEP_S or s["sent"] >= DAY_MAX or (ev["event"] in LOW and s["low"] >= LOW_MAX): continue
        s["sent"] += 1; s["low"] += ev["event"] in LOW
        kept.append(ev)
    _save(s)
    return kept


def send(events):
    """POSTs them to Lotus ID with this machine's device token. True if it took them."""
    import wizard
    dev, base = wizard.device(), os.environ.get("LOTUS_ID_URL") or wizard.read_env().get("LOTUS_ID_URL")
    if not (dev.get("token") and base): return False
    ok = True
    for i in range(0, len(events), BATCH):
        st, _ = wizard._http(base.rstrip("/") + "/device/telemetry",
                             {"Authorization": f"Bearer {dev['token']}", "Content-Type": "application/json", "User-Agent": "lotus-telemetry/1"},
                             json.dumps({"events": events[i:i + BATCH]}).encode(), "POST", timeout=20)
        ok = ok and st == 200
    return ok


def ship(once=False):
    """The loop: lowest CPU priority, one request a minute at most, nothing kept when it fails."""
    try: os.nice(19)
    except (AttributeError, OSError): pass
    while True:
        try:
            ev = take()
            if ev and not send(ev): print(time.strftime("%H:%M:%S"), f"telemetry: {len(ev)} events not taken; dropped", flush=True)
        except Exception as e:
            print(time.strftime("%H:%M:%S"), f"telemetry: {type(e).__name__}", flush=True)
        if once: return
        time.sleep(SHIP_S)


# ------------------------------------------------------------------------------------------- missed requests, conversations
WORD = re.compile(r"[a-z0-9']+")
CHECK = re.compile(r"\b((did|can|could|do) you (hear|get|catch) (me|that|what i said)|are you (there|listening|still there|awake|with me)"
                   r"|you there|hello\W+(lotus|jarvis)|(lotus|jarvis)\W+(are you there|hello))\b", re.I)


def words(text): return WORD.findall(str(text or "").lower())


def similar(a, b):
    """How much two lines share their words (Jaccard), for "the same request again"."""
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if a and b else 0.0


class Watch:
    """Missed requests and each conversation's numbers, from what listener.Room sees. The recent lines' words stay here
    in memory only, for the repeat check; nothing but numbers and kinds goes to note().

    A line's speaker is its voice's name or guest label, or None when no voiceprint could tell. Short lines often go
    unnamed, and "Lotus, are you there?" is one, so an unnamed line may be anyone's: it can repeat, or be repeated by,
    any voice, while two named voices never stand for each other."""
    REPEAT = 0.6          # word overlap that makes a line the same request again
    MIN_WORDS = 3

    def __init__(self, brain="other", send=None):
        self.brain, self.send = brain if brain in BRAINS else "other", send or note
        self.recent = collections.deque(maxlen=12)   # {"at", "who", "words", "named", "woke", "addressed", "done"}
        self.conv, self.c = None, None
        self.spoke_at, self.room = 0.0, "other"

    @staticmethod
    def same(a, b): return a == b or a is None or b is None

    def line(self, conv, who, text, room=None, named=False, at=None, aec=None):
        """A line heard. A missed request it shows (a repeat of, or a check after, the same voice's unanswered line) is
        sent at once. aec: whether the room page's browser cancels echo, if it said (the conversation keeps the last).
        Returns the line's entry, for gated() once the gate has had it."""
        import voicelevels   # here: Lotus ID has this file for SCHEMA, and not that one
        at = time.time() if at is None else at
        if room: self.room = room_kind(room)
        if conv != self.conv or self.c is None:
            self.end()
            self.conv, self.c = conv, {"first": at, "last": at, "lines": 0, "unknown_lines": 0, "voices": set(), "turns": 0,
                                       "woke": 0, "missed": 0, "levels": voicelevels.Counts()}
        c = self.c
        c["last"], c["lines"] = at, c["lines"] + 1
        if aec is not None: c["aec"] = aec
        if who: c["voices"].add(who)
        else: c["unknown_lines"] += 1
        w, check, how = words(text), bool(CHECK.search(str(text or ""))), None
        for prev in reversed(self.recent):
            if at - prev["at"] > MISSED_S: break
            if prev["done"] or prev["at"] <= self.spoke_at or not self.same(prev["who"], who): continue
            how = "check" if check else "repeat" if (len(w) >= self.MIN_WORDS and len(prev["words"]) >= self.MIN_WORDS
                                                    and similar(w, prev["words"]) >= self.REPEAT) else None
            if how:
                prev["done"] = True; c["missed"] += 1
                self.send("missed_request", how=how, gap_s=round(at - prev["at"]), woke=prev["woke"], named=bool(prev["named"] or named),
                          addressed=prev["addressed"], room=self.room, brain=self.brain)
                break
        entry = {"at": at, "who": who, "words": w, "named": bool(named), "woke": False, "addressed": None, "done": how is not None}
        self.recent.append(entry)
        return entry

    def levels(self, conv):
        """How sure Lotus was of who said each line of this conversation, to count in; None once it's over, or with it all off."""
        import voicelevels
        return self.c["levels"] if self.c and conv == self.conv and voicelevels.on() else None

    def gated(self, entry, woke, addressed=None):
        """The gate's call on a line (line()'s entry): whether it woke Lotus, and how sure it was the line was for Lotus,
        when it was asked. By entry, not "the newest line": lines are gated side by side, and finish in any order."""
        entry["woke"], entry["addressed"] = bool(woke), addressed
        if woke and self.c: self.c["woke"] += 1

    def spoke(self, at=None):
        """Lotus said something in this room: the lines before it count as answered."""
        self.spoke_at = time.time() if at is None else at

    def turn(self):
        if self.c: self.c["turns"] += 1

    def end(self):
        """The conversation is over (listen.py said so, or a new one began): its numbers go."""
        import voicelevels
        c, self.c = self.c, None
        if not c: return
        self.send("conversation", lines=c["lines"], unknown_lines=c["unknown_lines"], voices=min(len(c["voices"]), 100),
                  turns=c["turns"], woke=c["woke"], missed=c["missed"], duration_s=within(round(c["last"] - c["first"]), SECS),
                  room=self.room, **({"aec": c["aec"]} if "aec" in c else {}), **(c["levels"].props() if voicelevels.on() else {}))


def show():
    try:
        with open(SPOOL) as f: n = sum(1 for _ in f)
    except OSError: n = 0
    print(f"on: {on()}  waiting: {n}  today: {json.dumps(_state(time.time()))}")


if __name__ == "__main__":
    {"ship": ship, "show": show}.get(sys.argv[1] if len(sys.argv) > 1 else "show", show)()
