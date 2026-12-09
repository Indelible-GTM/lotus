"""Scheduled routines (docs/managed.md, "Scheduled routines"): a routine the owner taught Lotus (save_routine) can carry
a schedule, kept beside it in their notes as plain text anyone can read and edit:

    - **weekly wrap** (every Friday at 5:00pm): Pull this week's leads from HubSpot, update the pipeline sheet, ...

A schedule is one of: every day, every weekday, every <day of the week>, on the <Nth> of every month, or once on a
date (written with its year, and gone from the notes once it has run or been skipped), at a time, in the person's own
time zone (kept in data/routines.json with what has run). A hosted machine runs on Pacific time and sleeps after 10 idle
minutes, so every time here is an aware datetime, and listener.Routines checks the wall clock every TICK_S rather than
sleeping until a run is due (a suspended machine's monotonic clock stands still).

Pure: no listener, no network. listener.Routines runs what is due here, and tells Lotus ID when to wake the machine.
"""
import calendar, datetime, json, os, re, zoneinfo
import keys   # link-safe reads and writes in the workspace (hosted: a worker can write it)

HERE = os.path.dirname(os.path.abspath(__file__))
UTC = datetime.timezone.utc
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
REPEATS = ("daily", "weekdays", "weekly", "monthly", "once")
MONTHS = [m.lower() for m in calendar.month_name]
GRACE_S = 2 * 3600   # a run missed while the machine was off or asleep still runs within this long; older ones are skipped
LINE = re.compile(r"^- \*\*(?P<name>.+?)\*\*(?: \((?P<when>[^)]*)\))?: (?P<steps>.*)$")


def state_path():
    return os.environ.get("LOTUS_ROUTINES_STATE") or os.path.join(HERE, "data", "routines.json")


def load():
    """{"tz": IANA name they gave, "last": {name: [its schedule's words and zone, ISO of its last run]}, "running": name,
    "saved": {name: line()}: each schedule as the owner last saved it in their own voice, the only ones that run by themselves}."""
    try:
        with open(state_path()) as f: s = json.load(f)
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError): return {}


def save(s):
    p = state_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w") as f: json.dump(s, f, indent=1)
    os.replace(p + ".tmp", p)


# ---------------------------------------------------------------- the rule: plain words <-> {repeat, day, time}
def ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def clock(hhmm):
    h, m = map(int, hhmm.split(":"))
    return f"{h % 12 or 12}:{m:02d}{'am' if h < 12 else 'pm'}"


def text(rule):
    """The rule as it's written in the notes: "every Friday at 5:00pm"."""
    at = " at " + clock(rule["time"])
    if rule["repeat"] == "daily": return "every day" + at
    if rule["repeat"] == "weekdays": return "every weekday" + at
    if rule["repeat"] == "weekly": return f"every {DAYS[rule['day']]}" + at
    if rule["repeat"] == "once":
        d = datetime.date.fromisoformat(rule["day"])
        return f"once on {DAYS[d.weekday()]}, {d:%B} {d.day}, {d.year}" + at
    return f"on the {ordinal(rule['day'])} of every month" + at


def make(repeat, day=None, time=None, today=None):
    """A rule from save_routine's fields (repeat, a weekday name or a day of the month, a time), or ValueError with what's
    wrong, in words the model can pass on. A one-off's day is a date (2026-12-07), "today", "tomorrow", "in 3 days" or the
    next such day of the week, from `today`, the person's own date (the model isn't told it, so what's wrong says it)."""
    repeat = str(repeat or "").strip().lower()
    if repeat not in REPEATS: raise ValueError(f"repeat must be one of {', '.join(REPEATS)}")
    t = parse_time(str(time or ""))
    if not t: raise ValueError("the time must be like 17:00 or 5pm, or for a one-off a delay like \"in 30 minutes\" or \"in 2 hours\"")
    d = None
    if repeat == "weekly":
        d = weekday(str(day or ""))
        if d is None: raise ValueError("a weekly routine needs its day of the week")
    if repeat == "monthly":
        m = re.fullmatch(r"\s*(\d{1,2})(?:st|nd|rd|th)?\s*", str(day or ""))
        d = int(m.group(1)) if m else 0
        if not 1 <= d <= 31: raise ValueError("a monthly routine needs its day of the month, 1 to 31")
    if repeat == "once":
        word, w = " ".join(str(day or "").lower().split()), weekday(str(day or ""))
        ahead = {"today": 0, "tomorrow": 1}.get(word)
        if m := re.fullmatch(r"in (\d{1,4}) (day|week)s?", word): ahead = int(m[1]) * (7 if m[2] == "week" else 1)
        elif w is not None and today: ahead = (w - today.weekday() - 1) % 7 + 1   # the next one
        try: d = datetime.date.fromisoformat(word) if ahead is None else today + datetime.timedelta(days=ahead)
        except (ValueError, TypeError):
            raise ValueError("a one-off's day must be a date like 2026-12-07, today, tomorrow, \"in 3 days\" or a day of the week alone"
                             + (f" (today is {DAYS[today.weekday()]}, {today})" if today else "")) from None
        if today and not today.year - 1 <= d.year <= today.year + 5: raise ValueError(f"{d} isn't a day it can run")
        d = d.isoformat()
    return {"repeat": repeat, "day": d, "time": t}


def weekday(s):
    """A day's name alone ("Friday", "fridays", "fri", "tues") -> 0-6, else None: "Monday, December 14" is a date, not Monday."""
    s = s.strip().lower().rstrip(".")
    s = s[:-1] if s.endswith("days") else s
    return next((i for i, n in enumerate(DAYS) if n.lower().startswith(s)), None) if len(s) >= 3 else None


def delay(s):
    """"in 20 minutes", "in an hour", "in 1.5 hours", "in 1 hour 30 minutes" -> a timedelta, else None. The model's only
    clock is the machine's (Pacific when hosted), so it never works out such a time itself."""
    m = re.fullmatch(r"in(?: (\d{1,3}(?:\.\d+)?|an?) ?(?:hours?|hrs?|h))?(?:(?: and)? (\d{1,4}|a) ?(?:minutes?|mins?|m))?",
                     " ".join(str(s or "").lower().split()))
    if not m or not any(m.groups()): return None
    h, mi = (0 if x is None else 1 if x.startswith("a") else float(x) for x in m.groups())
    return datetime.timedelta(hours=h, minutes=mi)


def parse_time(s):
    """"17:00", "5pm", "5:30 pm", "noon", "midnight" -> "HH:MM" (24-hour), else None."""
    s = s.strip().lower().replace(".", "")
    if s in ("noon", "midday"): return "12:00"
    if s == "midnight": return "00:00"
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm|a|p)?", s)
    if not m: return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap:
        if not 1 <= h <= 12: return None
        h = h % 12 + (12 if ap.startswith("p") else 0)
    elif m.group(2) is None: return None   # a bare "5" could be morning or evening: never guessed
    return f"{h:02d}:{mi:02d}" if h < 24 and mi < 60 else None


def parse(words):
    """The schedule as written beside a routine (text(), or the person's own edit of it: "Fridays at 5pm", "every
    weekday at 9:00am", "daily at 8am", "on the 1st of every month at 9am", "once on Monday, December 7, 2026 at
    10:00am") -> a rule, else None."""
    s = " ".join(str(words or "").lower().split())
    m = re.search(r"\bat\s+(noon|midday|midnight|\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.?m\.?|p\.?m\.?)?)\s*$", s)
    t = parse_time(m.group(1)) if m else None
    if not t: return None
    head = s[:m.start()].strip()
    if re.fullmatch(r"(every\s+)?(day|daily|morning|evening|night)", head): return {"repeat": "daily", "day": None, "time": t}
    if re.fullmatch(r"(every\s+)?(weekday|weekdays|work\s?day|work\s?days)", head): return {"repeat": "weekdays", "day": None, "time": t}
    w = re.fullmatch(r"(?:every\s+(?:week\s+on\s+)?|weekly\s+on\s+|on\s+)?([a-z]+?)s?", head)
    if w and (d := weekday(w.group(1))) is not None:
        return {"repeat": "weekly", "day": d, "time": t}
    once = re.fullmatch(r"once\s+on\s+(?:[a-z]+,?\s+)?([a-z]+)\s+(\d{1,2}),?\s+(\d{4})", head)
    if once and once.group(1) in MONTHS:
        try: return {"repeat": "once", "day": datetime.date(int(once.group(3)), MONTHS.index(once.group(1)), int(once.group(2))).isoformat(), "time": t}
        except ValueError: return None
    mo = re.fullmatch(r"(?:on\s+)?(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(?:every|each)\s+month|monthly\s+on\s+the\s+(\d{1,2})(?:st|nd|rd|th)?", head)
    if mo and 1 <= int(mo.group(1) or mo.group(2)) <= 31:
        return {"repeat": "monthly", "day": int(mo.group(1) or mo.group(2)), "time": t}
    return None


# ---------------------------------------------------------------- when it runs
def zone(name):
    """A ZoneInfo for an IANA name, else None."""
    try: return zoneinfo.ZoneInfo(str(name or "").strip()) if name else None
    except (zoneinfo.ZoneInfoNotFoundError, ValueError): return None


def hosted():
    """A hosted Lotus (a Fly machine: Pacific time, asleep when idle), not a Mac on someone's desk."""
    return bool(os.environ.get("FLY_APP_NAME"))


def tz(s):
    """The person's zone: the one they gave (s["tz"]), else a Mac's own; never a hosted machine's Pacific clock."""
    return zone(s.get("tz") or (None if hosted() else local_zone()))


def local_zone():
    """This computer's own zone, as an IANA name (a Mac set to where its person is), or None. UTC is a server's or a
    container's default, not anyone's: None, so Lotus asks."""
    p = os.path.realpath("/etc/localtime")
    name = p.split("zoneinfo/", 1)[1] if "zoneinfo/" in p else ""
    return name if zone(name) and not name.startswith(("Etc/", "UTC", "GMT", "Universal", "Zulu", "UCT")) else None


def slot(rule, day, tz):
    """The run on local date `day`, in UTC, or None if the rule skips that day. A monthly day past the month's end (the
    31st in April) runs on its last day. A time the clocks skip (2:30am the night they go forward) runs an hour later;
    one they repeat (1:30am the night they go back) runs once, the first time."""
    r = rule["repeat"]
    if r == "once" and day.isoformat() != rule["day"]: return None
    if r == "weekdays" and day.weekday() > 4: return None
    if r == "weekly" and day.weekday() != rule["day"]: return None
    if r == "monthly" and day.day != min(rule["day"], calendar.monthrange(day.year, day.month)[1]): return None
    h, m = map(int, rule["time"].split(":"))
    return datetime.datetime(day.year, day.month, day.day, h, m, tzinfo=tz).astimezone(UTC)   # fold=0: first of a repeat


def once_at(rule, tz):
    """A one-off's time, in UTC."""
    return slot(rule, datetime.date.fromisoformat(rule["day"]), tz)


def next_at(rule, after, tz):
    """The first run strictly after `after` (aware), in UTC; None for a one-off whose time has passed."""
    if rule["repeat"] == "once":
        return t if (t := once_at(rule, tz)) > after else None
    day = after.astimezone(tz).date() - datetime.timedelta(days=1)
    for _ in range(400):
        if (t := slot(rule, day, tz)) and t > after: return t
        day += datetime.timedelta(days=1)
    raise ValueError("no run within a year")


def said(t, tz, now):
    """A run time as Lotus says it, in the person's zone: "today at 5:00pm", "tomorrow at 9:00am", "Friday at 5:00pm",
    "Friday, January 1 at 9:00am"."""
    loc, today = t.astimezone(tz), now.astimezone(tz).date()
    at = " at " + clock(f"{loc.hour}:{loc.minute}")
    days = (loc.date() - today).days
    if days == 0: return "today" + at
    if days == 1: return "tomorrow" + at
    if days == -1: return "yesterday" + at
    if 1 < days < 7: return DAYS[loc.weekday()] + at
    return f"{DAYS[loc.weekday()]}, {loc:%B} {loc.day}" + at


# ---------------------------------------------------------------- the notes
def read(kb):
    """[(name, schedule words or None, steps)] from "## Routines" in the folder's CLAUDE.md, in order."""
    try:
        lines = keys.read_text(os.path.join(kb, "CLAUDE.md")).splitlines()
    except OSError: return []
    at = next((i for i, l in enumerate(lines) if l.strip() == "## Routines"), None)
    if at is None: return []
    out = []
    for l in lines[at + 1:]:
        if l.startswith("## "): break
        if m := LINE.match(l.strip()): out.append((m["name"], m["when"], m["steps"]))
    return out


def edit(kb, gone, add=None, owner=""):
    """The notes with the lines under "## Routines" that gone(match) says taken out, and `add` put in. Only that section: a
    bullet of the same shape elsewhere (- **Lena**: ...) isn't a routine."""
    path = os.path.join(kb, "CLAUDE.md")
    try: lines = keys.read_text(path).splitlines()
    except FileNotFoundError: lines = []   # none yet. Notes that can't be read (a link, on a hosted Lotus) are never written over
    if add and not any(l.strip() == "## Routines" for l in lines):
        lines += ["", "## Routines", "", f"When {owner} says one of these names, do its steps. One with a schedule in "
                  f"brackets also runs by itself then, in their own time zone. A routine changed here runs by itself again "
                  f"once {owner} says yes to it in their own voice.", ""]
    at = next((i for i, l in enumerate(lines) if l.strip() == "## Routines"), None)
    if at is None: return
    end = next((i for i in range(at + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    ours = [l for l in lines[at:end] if not ((m := LINE.match(l.strip())) and gone(m))]
    if add:
        n = len(ours)
        while n > 1 and not ours[n - 1].strip(): n -= 1
        ours.insert(n, add)
    os.makedirs(kb, exist_ok=True)
    keys.place(path, "\n".join(lines[:at] + ours + lines[end:]).strip("\n") + "\n")   # never through a link a worker left


def write(kb, name, when, steps, owner):
    """Saves one routine line (replacing one of the same name, with or without a schedule) under "## Routines"."""
    edit(kb, lambda m: m["name"].casefold() == name.casefold(), f"- **{name}**" + (f" ({when})" if when else "") + f": {steps}", owner)


def remove(kb, name, was=None):
    """Takes a routine off the notes; with `was` (line()), only the one that ran, not another of its name."""
    edit(kb, lambda m: m["name"].casefold() == name.casefold() if was is None else
         m["name"] == name and (r := parse(m["when"])) and line(r, m["steps"]) == was)


# ---------------------------------------------------------------- what is due
def scheduled(kb):
    """({name: (rule, steps)}, [(name, words)] whose schedule can't be read)."""
    ok, bad = {}, []
    for name, when, steps in read(kb):
        if not when: continue
        rule = parse(when)
        if rule: ok[name] = (rule, steps)
        else: bad.append((name, when))
    return ok, bad


def line(rule, steps):
    """A scheduled routine as the owner saved it: changed by hand or by a worker, it no longer matches."""
    return f"{text(rule)}: {steps}"


def saved(s, name):
    return (s.get("saved") or {}).get(name)


def forget(s, name):
    """Its approval to run by itself, gone, however the name was capitalised."""
    for n in [n for n in s.get("saved") or {} if n.casefold() == name.casefold()]: s["saved"].pop(n)


def overview(kb, s, now):
    """[{name, steps, when, next}] of every routine in the notes, what runs by itself first, soonest first: `when` its
    schedule's words or None, `next` its next run as Lotus says it ("due now": a one-off waiting its turn), or None when it
    won't run by itself (no schedule, one the owner didn't save in their own voice, one that can't be read, or no zone known)."""
    z, out = tz(s), []
    for name, when, steps in read(kb):
        rule, t, nxt = parse(when), None, None
        if rule and z and saved(s, name) == line(rule, steps):
            if t := next_at(rule, now, z): nxt = said(t, z, now)
            elif (now - (t := once_at(rule, z))).total_seconds() <= GRACE_S: nxt = "due now"
        out.append((nxt is None, t or now, {"name": name, "steps": steps, "when": when, "next": nxt}))
    return [x for *_, x in sorted(out, key=lambda x: x[:2])]


def due(ok, s, now):
    """What to do now, from scheduled()'s routines and the state `s` (updated in place: a routine first seen, or whose
    schedule changed, starts from now, so nothing from before it was set runs; a one-off keeps its one time, since its
    owner saved it for then, and is never lost to a late first look or a new zone). [(name, rule, steps, slot, "run"|"skip")]:
    the latest missed run of each routine, run if it's within GRACE_S, else skipped (its earlier misses go with it)."""
    z, last, out = tz(s), s.setdefault("last", {}), []
    if not z: return []
    for name in [n for n in last if n not in ok]: last.pop(name)   # gone from the notes
    for name, (rule, steps) in ok.items():
        if (last.get(name) or [None])[0] != (key := f"{text(rule)}, {z.key}"):   # a new schedule or zone starts from now
            start = once_at(rule, z) - datetime.timedelta(seconds=1) if rule["repeat"] == "once" else now.astimezone(UTC)
            last[name] = [key, start.isoformat(timespec="seconds")]
        t, latest = datetime.datetime.fromisoformat(last[name][1]), None
        while (t := next_at(rule, t, z)) and t <= now: latest = t
        if latest: out.append((name, rule, steps, latest, "run" if (now - latest).total_seconds() <= GRACE_S else "skip"))
    return sorted(out, key=lambda x: x[3])


def next_wake(ok, s, now):
    """The next run of any of scheduled()'s routines (aware UTC), or None."""
    z = tz(s)
    return min((t for rule, _ in ok.values() if (t := next_at(rule, now, z))), default=None) if z else None
