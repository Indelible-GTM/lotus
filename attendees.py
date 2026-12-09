"""Copies: each person's part of a conversation, from the machine that heard it to their own Lotus, as a transcript file like
its own. Who was there for what is decided elsewhere (presence.py): this only carries the parts it is given.

Sending runs in Lotus (listen.py). The room calls send(conversation, parts) and goes on: it never waits for a network. A
thread for each person, a few at once, asks Lotus ID whether they may have a copy (ids only: POST /device/attendees), then
sends it through the relay bridge's /copy, which wakes a sleeping machine as a task does.

A copy waiting for its person's machine holds words this machine's owner may not have been there for, and its workers can
read its disk. So it waits in this process's memory only (Outbox), never in a file, and a restart loses it: better someone
without their words than words given to someone who wasn't there. Delivered or not, it's gone from here within a day of the
first words in it, as the privacy page promises. The log gets counts, never words, names or ids.

What was sent can be taken back with an empty part (send). That has no words in it, so it may wait longer, and on disk.

Receiving runs in the relay bridge (relay_bridge.py), its own process. What comes is another Lotus's word, and that Lotus
may not be an honest one. So a copy travels as times, names and words, never as a finished file: receive() checks each and
writes it itself, with a title and header of its own, where store.py keeps transcripts: one file for a day's copies from one
person. search_today.py finds it there and says whose record it is. Nothing of it goes to Lotus or a worker by itself.
"""
import atexit, collections, contextlib, dataclasses, datetime, json, os, re, threading, time, unicodedata
import screen, store, teamshare, wizard

MAX_COPY = 900 * 1024   # a copy's most characters, its entries as JSON (\u escapes and all): under the relay's 1 MiB frames
WHO_MAX, TEXT_MAX = 60, 4000   # a name's and a line's most characters; the rest is cut
HELD_MAX = 16 * 1024 * 1024   # the most characters waiting at once; past it the oldest copies go
RETRY_S = (60, 3600)    # tried again after this, doubling up to that
TICK_S = 60             # the wall clock is looked at this often: a suspended machine's other clock stops
TASK_PORT = 7863        # relay_bridge.TASK_PORT
POST_S = 200            # longer than the bridge waits for the copy's answer (relay_bridge.COPY_WAIT_S)
KEEP_S = 24 * 3600 - 300   # a copy goes this long after its first words, delivered or not: a day, less what's between two looks at
                           # the clock (TICK_S) and a try that began just before (Lotus ID's 20 s, then POST_S)
BACK_S = 7 * 24 * 3600  # taking one back is tried this long
AT_ONCE = 8             # people sent to at the same time; an older Lotus, which ignores a copy, holds one place for POST_S
FINAL = ("refused", "full")   # answers that end a copy, besides "saved"; any other is tried again. "not-a-teammate" too: the
                              # relay's list of who shares a team can be older than Lotus ID's, which is asked first
HOUR, DAY = datetime.timedelta(hours=1), datetime.timedelta(days=1)
BEFORE, LONGEST = HOUR, 22 * HOUR   # a line is at most this long before its conversation opened (its id), and after
OLDEST, AHEAD = 3 * DAY, DAY   # a copy waits a day at most, and a clock can be wrong by one: one older or later than this isn't from
                               # a conversation just had
# What's kept from one person, and from everyone, in bytes: an hour of talk is roughly 50 KB. How many there are doesn't count, as
# a person's are one file a day. Recall reads them all each time.
FROM_ONE, FROM_ALL = 16 * 2 ** 20, 64 * 2 ** 20
ROOM_AGAIN = 0.9   # once they've been told it's full, nothing new is kept, a short one neither, until it's under this much of the limit
FULL = "I'm out of space for conversations from {name}'s room, so I'm not keeping new ones from there. I still have the earlier ones."   # approved, word for word
FULL_ALL = "I'm out of space for conversations from other people's rooms, so I'm not keeping new ones. I still have the earlier ones."
TOLD = os.path.join(wizard.DATA, "copies-full.json")        # whose limit this machine's person has been told of (tell)
BACK = os.path.join(wizard.DATA, "copies-taken-back.json")   # what is to be taken back (Outbox): ids and times, no words
# Control characters, every kind of line break, marks that turn text round, and halves of characters (they can't be written)
BREAKS = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069\ud800-\udfff]")
ROOM_ID = re.compile(r"[0-9]{8}-[0-9]{6}")   # a room's conversation (listen.py)
ID = re.compile(r"^- Conversation: (\S+)$", re.M)   # a copy's own, in its header, and its number
MADE = re.compile(r"^- Made: ([0-9]{1,16})$", re.M)
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def log(what): print(f"         (copies: {what})")


def clean(s, most): return " ".join(BREAKS.sub(" ", s).split())[:most].rstrip()


def lines(conversation, entries, here=False):
    """[(time, name, words)] of a part, oldest first, each on one line and no longer than it may be; what has no words is left
    out. Raises for anything that isn't a part of that conversation (NOT_A_PART). Both ends do this: the sender so that it
    sends no more than it must, the receiver because it can't know the sender did. Each time has its offset, and by its own
    clock falls in the conversation, whose id is when it opened on that clock. `here`: that is this machine's (the sender)."""
    if not ROOM_ID.fullmatch(conversation): raise ValueError
    opened, out, last, second = datetime.datetime.strptime(conversation, "%Y%m%d-%H%M%S"), [], None, 0
    for e in entries:
        t = datetime.datetime.fromisoformat(e["t"]).replace(microsecond=0)
        if here:
            if t.tzinfo is None:   # half an hour or more back from the line before: the clocks went back, and it's that hour's second time
                if last and last - t > HOUR / 2: second = 1
                last, t = t, t.replace(fold=second)
            t = t.astimezone()
        if t.utcoffset() is None or not opened - BEFORE <= t.replace(tzinfo=None) <= opened + LONGEST: raise ValueError
        if words := clean(e["text"], TEXT_MAX): out.append((t, clean((e["who"] or "").replace(":", " "), WHO_MAX) or "Unknown", words))
    return sorted(out, key=lambda l: l[0])


NOT_A_PART = (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError)


# Sending (Lotus) ------------------------------------------------------------------------------------------------------------

def send(conversation, parts, team=False, own=None):
    """Sends each person their part of a conversation this machine heard, for their own Lotus. conversation: the room's id.
    parts: {Lotus ID person id: [{"t": ISO time (this machine's, unless it has an offset), "who": the name to show ("Guest 1" and
    "Lotus" too; None is "Unknown"), "text"}, ...]}, each their whole part as it is now, oldest first. It replaces the one they were
    sent, longer or shorter. An empty list takes that one back: what waits here goes at once, and what their Lotus has is replaced
    with nothing. Someone who isn't in `parts` keeps what they have. This machine's own person is skipped.

    Words are only sent within a day of the first of them (KEEP_S), and taking them back is tried for a week (BACK_S). So to take some
    lines out of a part, send [] and then the shorter part: should that not get there, all of it is still taken back.

    team: these have lines their person wasn't there for, shared with the team they're in (Team.share_work). Lotus ID is asked that
    too before they go, and their Lotus says so in the file. own: {person id: the part they were there for}, which goes instead to
    someone no longer in the team, or when the whole is too old or too long to go.

    Never raises, and waits for no machine: it checks the lines (about 5 ms for an hour of talk) and returns True when every part is
    on its way, False when one couldn't be (logged, the others go, and the one it was to replace isn't left waiting here)."""
    copies, bad = {}, []
    try:
        me, now = wizard.device()["person"]["id"], time.time()
        for person, entries in parts.items():
            if person == me: continue
            try:
                if not UUID.fullmatch(person) or not isinstance(entries, (list, tuple)): raise ValueError
                copies[person, conversation] = wire(conversation, entries)
            except NOT_A_PART as e: bad.append(type(e).__name__)   # only its type, here and below: its message could quote the words
        late = [k for k, e in copies.items() if e and said_at(e) + KEEP_S <= now]
        fit = {k: e for k, e in copies.items() if k not in late and len(json.dumps(e)) <= MAX_COPY}
        theirs = {k: wire(conversation, own[k[0]]) for k in copies if own and own.get(k[0])}
        alone = {k: e for k, e in theirs.items() if e and k not in fit and said_at(e) + KEEP_S > now and len(json.dumps(e)) <= MAX_COPY}
        OUTBOX.put({**fit, **alone}, [(p, conversation) for p in parts if (p, conversation) not in {**fit, **alone}], set(fit) if team else (), theirs)
    except Exception as e: log(f"not made, {type(e).__name__}"); return False
    if bad: log(f"{len(bad)} not made, {', '.join(sorted(set(bad)))}")
    if late: log(f"{len(late)} not sent, a day old")
    if long := len(copies) - len(fit) - len(late): log(f"{long} too long to send")
    return not bad and len(fit) == len(copies)


def wire(conversation, entries): return [{"t": t.isoformat(), "who": who, "text": text} for t, who, text in lines(conversation, entries, here=True)]   # checked, as it's sent


def said_at(entries): return datetime.datetime.fromisoformat(entries[0]["t"]).timestamp()   # a checked part's first words


def team():
    """{person id: since when}, of the team this machine's person shares conversations with (lotusid/teams.py), themselves included.
    Empty without one, and with no answer to go by: then nothing is shared."""
    try: return members()
    except (OSError, *NOT_A_PART): return {}


def members():
    """team(), but OSError with no answer to go by."""
    import calls
    status, a = calls.lotus_id("GET", "/device/team")
    if status not in (200, 404): raise OSError("Lotus ID didn't say")
    return {m["id"]: datetime.datetime.fromisoformat(m["joined_at"]).timestamp() for m in a["members"]} if status == 200 else {}   # 404: teams are off there


def kept_talks():
    """[(person ids, began, ended)]: the conversations someone in the team asked any of its Lotuses to keep from it. None with no answer to go by."""
    import calls
    try:
        status, a = calls.lotus_id("GET", "/device/team/kept")
        return [(set(k["people"]), float(k["began"]), float(k["ended"])) for k in a["kept"]] if status == 200 else None
    except (OSError, *NOT_A_PART): return None


def keep_talk(people, began, ended):
    """Tells the team's other Lotuses, through Lotus ID, to keep a conversation too. False: it didn't answer, so try again."""
    import calls
    try: status, _ = calls.lotus_id("POST", "/device/team/kept", {"people": sorted(people), "began": began, "ended": ended})
    except OSError: return False
    return 0 < status < 500 and status != 429


def around(began, ended):
    """What this machine's person's calendar had between two times (seconds since 1970), a line each, for a model to read (teamshare.question):
    when, the title and who was invited. Only through Lotus ID, which goes an hour back. Not all-day events, nor ones they declined."""
    import calls
    if not calls.via_id(): return []
    out = []
    for ev in next(iter(calls.id_calendar(0).values())):
        try: a, z = calls.when(ev["start"]), calls.when(ev["end"])
        except (KeyError, TypeError, ValueError): continue
        who = [g for g in ev.get("attendees") or () if not g.get("resource")]
        if ev.get("status") == "cancelled" or a.timestamp() >= ended or z.timestamp() <= began or any(g.get("self") and g.get("responseStatus") == "declined" for g in who): continue
        names = [g.get("displayName") or g.get("email") or "" for g in who if g.get("responseStatus") != "declined"][:12]
        out.append(f"{a:%H:%M}-{z:%H:%M} {(ev.get('summary') or 'no title')[:200]}" + (f"; invited: {', '.join(names)}" if names else ""))
    return out[:10]


def allowed(people, team=False):
    """Which of these people may have a copy from this machine's room now, as Lotus ID says (`team`: and are in its person's team); None with no answer to go by
    (unreachable, an error, a Lotus ID from before POST /device/attendees)."""
    import calls   # Lotus ID with this machine's device token
    try: status, a = calls.lotus_id("POST", "/device/attendees", {"people": sorted(people), **({"team": True} if team else {})})
    except OSError: return None
    to = a.get("to") if status == 200 and isinstance(a, dict) else None
    return set(to) if isinstance(to, list) else None


def post(person, conversation, entries, made, team=False):
    """The bridge's answer to one copy: {"text": "saved"} or {"error"}."""
    status, raw = wizard._http(f"http://127.0.0.1:{TASK_PORT}/copy", {"Content-Type": "application/json",
                               "X-Lotus-Key": os.environ.get("LOTUS_BOARD_KEY", "")},
                               json.dumps({"person": person, "conversation": conversation, "entries": entries, "made": made, **({"team": True} if team else {})}).encode(), "POST", timeout=POST_S)
    try: out = json.loads(raw) if status else {}
    except ValueError: out = {}
    return out if isinstance(out, dict) else {}


@dataclasses.dataclass(eq=False)   # two copies with the same words are still two
class Copy:
    entries: list   # [] takes back what they were sent
    size: int       # its characters as JSON
    made: int       # its number, later ones higher: on the other side an earlier one never replaces a later (receive)
    until: float    # when it goes, delivered or not
    back: float     # until when what they were sent before is to be taken back, should these words not get there; 0: it stays
    due: float
    tries: int = 0  # the one tried least goes first
    team: bool = False   # it has lines shared with their team (send)
    own: list = None     # ...and this is the part of it they were there for


class Outbox:
    """The copies not delivered yet, in memory only, and the threads that send them. What is to be taken back is also on disk (BACK),
    so that a restart doesn't forget it: whose, which conversation and until when, and no words."""
    def __init__(self):
        self.held = {}   # (person id, conversation): Copy, oldest first
        self.busy = set()   # the people being sent to now
        self.missed = collections.Counter()   # how many tries in a row each person's machine didn't take
        self.new = threading.Condition()
        self.sender, self.made, self.noted = None, 0, None   # made: the last one's number; noted: what BACK holds, None before it's read

    def put(self, copies, unfit=(), team=(), own={}):
        """copies: {(person id, conversation): entries}, checked. Each takes the place of the one waiting, and its turn. The words
        waiting for an `unfit` one go: it may have been to take something out of them. team: those with lines shared with a team (send)."""
        now, gone = time.time(), 0
        with self.new:
            self.read(now)
            for k in unfit: self.lose(k, now)
            for k, entries in copies.items():
                was = self.held.get(k)
                self.hold(k, entries, now, (was.back if was else 0) if entries else now + BACK_S, *((was.due, was.tries) if was else (now,)), team=k in team, own=own.get(k) if k in team else None)
            while sum(c.size for c in self.held.values()) > HELD_MAX: self.lose(next(k for k, c in self.held.items() if c.entries), now); gone += 1
            self.start()
        if gone: log(f"{gone} dropped, too much waiting")

    def hold(self, k, entries, now, back, due, tries=0, team=False, own=None):
        self.made = max(self.made + 1, int(now * 1e6))   # a clock set back doesn't make a later one earlier
        self.held[k] = Copy(entries, len(json.dumps(entries)), self.made, min(said_at(entries), now) + KEEP_S if entries else back, back, due, tries, team, own)

    def lose(self, k, now):
        """The words waiting for someone go, undelivered. What was to be taken back when they came still is."""
        c = self.held.get(k)
        if not c or not c.entries: return
        if c.back > now: self.hold(k, [], now, c.back, c.due, c.tries)
        else: del self.held[k]

    def resume(self):
        """Lotus started: what was to be taken back when it stopped goes on."""
        with self.new: self.read(time.time()); self.start()

    def start(self):
        self.write()
        if self.held and self.sender is None:
            self.sender = threading.Thread(target=self.run, daemon=True); self.sender.start()
            atexit.register(self.lost)
        self.new.notify()

    def read(self, now):
        if self.noted is not None: return
        self.noted = []
        with contextlib.suppress(OSError, *NOT_A_PART), open(BACK) as f:
            self.noted = json.load(f)
            for person, conversation, back in self.noted:   # a worker can write there too
                if UUID.fullmatch(person) and ROOM_ID.fullmatch(conversation) and back > now:
                    self.hold((person, conversation), [], now, min(back, now + BACK_S), now)

    def write(self):
        rows = [[*k, c.back] for k, c in self.held.items() if c.back]
        if rows == self.noted: return
        try:
            with open(BACK + ".tmp", "w") as f: json.dump(rows, f)
            os.replace(BACK + ".tmp", BACK); self.noted = rows
        except OSError as e: log(f"couldn't note what's to be taken back, {type(e).__name__}")

    def look(self, now):
        """What has waited as long as it may goes."""
        n = collections.Counter()
        for k, c in [(k, c) for k, c in self.held.items() if c.until <= now]:
            n[bool(c.entries)] += 1
            if c.own and said_at(c.own) + KEEP_S > now: self.hold(k, c.own, now, c.back, c.due, c.tries)   # only their team's lines are that old
            elif c.entries: self.lose(k, now)
            else: del self.held[k]
        if n[True]: log(f"{n[True]} dropped, a day old")
        if n[False]: log(f"{n[False]} couldn't be taken back")
        self.write()

    def due(self, now):
        """The people with a copy to send now, whoever has waited longest first."""
        return list(dict.fromkeys(person for (person, _), c in self.held.items() if c.due <= now))

    def run(self):
        with self.new:
            while True:
                self.look(time.time())
                for person in self.due(time.time()):
                    if person in self.busy or len(self.busy) >= AT_ONCE: continue
                    self.busy.add(person)
                    try: threading.Thread(target=self.send_to, args=(person,), daemon=True).start()
                    except RuntimeError: self.busy.discard(person)   # no thread to be had: at the next tick
                self.new.wait(TICK_S if self.held else None)

    def send_to(self, person):
        try: self.deliver(person)
        except Exception as e: log(f"not sent, {type(e).__name__}")
        finally:
            with self.new: self.busy.discard(person); self.new.notify()

    def deliver(self, person, now=None):
        """Sends a person the copies of theirs that are due, each only as Lotus ID allows right before it: someone who hasn't
        agreed to the terms that say so, or no longer shares a team with this machine's person, gets none and theirs goes. One that
        is taken back goes whatever they agreed to. No answer from Lotus ID, or their machine offline, off, silent or failing for
        the moment: that one and all else of theirs wait, from when the try ended, and another of them goes first. Sent again
        after an answer that got lost, a copy replaces itself on the other side (receive)."""
        began, n = time.time(), collections.Counter()
        now = now or began
        with self.new:
            self.look(now)
            due = [k for k, _ in sorted(((k, c) for k, c in self.held.items() if k[0] == person and c.due <= now), key=lambda kc: kc[1].tries)]
        for k in due:   # not the copies themselves: the words of one that goes meanwhile would stay here as long as the tries before it take
            if not (c := self.held.get(k)): continue
            how = None   # not taken, unless the try gets to say otherwise
            try:
                team = {"team": True} if c.team and c.entries else {}
                may = allowed([person], **team) if c.entries else {person}
                if self.held.get(k) is not c: how = "replaced"; continue   # taken back while that was asked: what took its place is due
                r = {} if may is None or now + time.time() - began >= c.until else post(*k, c.entries, c.made, **team) if person in may else {"error": "refused"}
                how = "saved" if r.get("text") == "saved" else r["error"] if r.get("error") in FINAL else None
            finally:
                with self.new:
                    if how is None:
                        c.tries += 1; self.missed[person] += 1
                        until = now + time.time() - began + min(RETRY_S[0] * 2 ** (self.missed[person] - 1), RETRY_S[1])
                        for (p, _), o in self.held.items():   # the one that may have taken its place meanwhile too
                            if p == person: o.due = max(o.due, until)
                    else: self.missed.pop(person, None)
                    if how == "saved":   # their machine is there now: what waits for it goes too
                        for (p, _), o in self.held.items():
                            if p == person: o.due = min(o.due, now)
            if how is None: break
            n["delivered" if how == "saved" else "dropped"] += 1
            with self.new:
                if self.held.get(k) is c:   # else another came while this one was on its way: it's due
                    if c.own and how != "saved": self.hold(k, c.own, now, c.back, now)   # not in the team any more, as Lotus ID or their own Lotus says
                    elif how != "saved" and c.entries: self.lose(k, now)
                    else: del self.held[k]
                    self.write()
        if due: log(f"{n['delivered']} delivered, {n['dropped']} dropped, {len(self.held)} waiting")

    def lost(self):
        if n := sum(bool(c.entries) for c in self.held.values()): log(f"{n} lost, Lotus is stopping")


OUTBOX = Outbox()


# Receiving (the bridge) -----------------------------------------------------------------------------------------------------

SAVING = threading.Lock()   # one copy at a time: each is measured against the limits with the last one saved


def receive(sender, conversation, entries, made, team=False):
    """A part of a conversation in `sender`'s room, saved here as a transcript: "saved". The relay names the sender and has
    checked that the two share a team, as it does for a task. "refused": it isn't a part of a conversation of the last days, a
    later one came before it, or this machine's person hasn't agreed to copies. "full": there's as much from them, or in all, as is
    kept, and it stays; the person is told once. A copy that comes again replaces itself in the day's file. Raises OSError, with
    nothing changed, when Lotus ID doesn't answer or the file can't be written: the sender tries again.

    No entries: the sender takes back what it sent of that conversation, in the last ten days. In its place stays that it did,
    without a word of it, and the file: a hosted Lotus's backup brings back a file that's gone. `made` is the sender's number for
    the message: words that come after a later message are refused, so a copy still on its way can't undo its being taken back. Taking
    back works whatever its number: they come from the sender's clock, and one that was put right can give a lower one.
    team: it has lines this person wasn't there for, shared with their team, and the file says so. Only from someone who is in it now:
    the sender asked before it went, and the machine may have been a while waking.
    Only what came from the same sender is ever touched: the file is theirs alone, and the copy in it is found by its conversation."""
    now = datetime.datetime.fromtimestamp(time.time(), datetime.timezone.utc)
    try:
        if not UUID.fullmatch(sender) or not isinstance(entries, list) or len(json.dumps(entries)) > MAX_COPY: return "refused"
        if type(made) is not int or not 0 < made < 2 ** 53: return "refused"
        said, opened = lines(conversation, entries), datetime.datetime.strptime(conversation, "%Y%m%d-%H%M%S").replace(tzinfo=datetime.timezone.utc)
        if entries and not said: return "refused"
        first, last, oldest = (said[0][0], said[-1][0], OLDEST) if said else (opened, opened, OLDEST + datetime.timedelta(seconds=BACK_S))
        if not now - oldest <= first <= last <= now + AHEAD: return "refused"
    except NOT_A_PART: return "refused"
    if said and not agreed() or said and team and not (teamshare.on() and sender in members()): return "refused"
    day, name = f"{conversation[:8]}-from-{sender[:8]}.md", f"{conversation}-from-{sender[:8]}"
    path = os.path.join(store.TRANSCRIPTS, f"{conversation[:4]}-{conversation[4:6]}", day)
    with SAVING:
        talks, had = {}, 0
        with contextlib.suppress(FileNotFoundError), open(path, encoding="utf-8", errors="replace") as f:
            talks = {(ID.search(t) or [t, t])[1]: t.rstrip("\n") + "\n" for t in store.talks(f.read())}; had = os.path.getsize(path)
        if (was := MADE.search(talks.get(name, ""))) and int(was[1]) + talks[name].startswith("# Taken back") > made:   # the copy itself, again, too
            if said: return "refused"   # final for the sender, which then takes back what it was to (Outbox.lose)
            made = max(made, int(was[1]))
        talks[name] = transcript(name, known(sender), said, made, team) if said else f"# Taken back\n\n- Conversation: {name}\n- Made: {made}\n"
        text = "\n".join(talks[n] for n in sorted(talks)).encode()
        theirs, everyones = kept(day, len(text))
        sizes, full = {"": (everyones, FROM_ALL), sender: (theirs, FROM_ONE)}, told()
        over = next((who for who, (size, most) in sizes.items() if size > most * (ROOM_AGAIN if who in full else 1)), None)
        if over is not None and len(text) > had:   # what makes it smaller is always taken
            if not said: return "saved"   # there's nothing of it here to take back
            tell(over); return "full"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            with open(path + ".tmp", "wb") as f: f.write(text)
            os.replace(path + ".tmp", path)
        except BaseException:
            with contextlib.suppress(OSError): os.remove(path + ".tmp")
            raise
        tell(None, [who for who, (size, most) in sizes.items() if size < most * ROOM_AGAIN])
    return "saved"


def save_own(conversation, entries):
    """What the team shares of a conversation in this machine's own room, for its own person, who wasn't there for it all: saved as a
    copy is, so it never passes for something they heard. No entries: it's taken back. receive()'s answer, or None when it couldn't be."""
    try:
        return receive(wizard.device()["person"]["id"], conversation, wire(conversation, entries), int(time.time() * 1e6), True)
    except (OSError, *NOT_A_PART) as e: log(f"not kept, {type(e).__name__}")


def agreed():
    """Whether this machine's own person has agreed to the terms that say they get copies, as Lotus ID says now. The sender asked
    too, but it may not be an honest Lotus. OSError with no answer to go by."""
    import calls
    status, a = calls.lotus_id("GET", "/device")
    person = a.get("person") if status == 200 and isinstance(a, dict) else None
    yes = person.get("copies") if isinstance(person, dict) else None
    if not isinstance(yes, bool): raise OSError("Lotus ID didn't say")
    return yes


def known(person):
    """The name this Lotus knows them by (its synced voiceprints), never one the copy gives. Everyone picks their own in Lotus ID, so
    one that another person here has, or this machine's own person, says nothing of who it is: "someone"."""
    people, me = wizard.voiceprint_people(wizard.voiceprints_path()) or [], wizard.device().get("person") or {}
    bare = lambda n: "".join(c for c in unicodedata.normalize("NFKC", n).casefold() if unicodedata.category(c)[0] in "LMN")   # a dot or a case doesn't make it another
    name = clean(next((n for n, p in people if p == person), ""), WHO_MAX)
    if bare(name) in {bare(n or "") for n, p in [*people, (me.get("name"), me.get("id"))] if p != person}: return "someone"
    return name or "someone"


def transcript(name, whose, said, made, team=False):
    """The part as a transcript (store.parse reads it, search_today.py searches it), in this machine's time, as its own rooms
    are. No summary and no wrap-up title: both tell of the whole conversation."""
    said = [(t.astimezone(), w, x) for t, w, x in said]
    first, last = said[0][0], said[-1][0]
    people = sorted({w for _, w, _ in said if w not in ("Unknown", "Lotus") and not store.LABEL.fullmatch(w)})
    return "\n".join([f"# In {whose}'s room", "", f"- When: {first:%Y-%m-%d %H:%M} ({max(1, round((last - first).total_seconds() / 60))} min)",
                      f"- People: {', '.join(people) or 'none named'}",
                      f"- Shared by: {whose}'s Lotus. " + ("What was said there about work, shared with your team. You may not have been there for it."
                                                        if team else "Its record of the part you were there for, not this Lotus's own."),
                      f"- Conversation: {name}", f"- Made: {made}", "", "## Transcript", ""] + [f"{t:%H:%M:%S} {w}: {x}" for t, w, x in said]) + "\n"


def kept(name, size):
    """(the bytes of copies from a sender, of everyone's together), with the sender's file of this name at this size."""
    sizes = {}
    for p in filter(store.is_copy, store.files()):
        with contextlib.suppress(OSError): sizes[os.path.basename(p)] = os.path.getsize(p)
    sizes[name] = size
    return sum(s for n, s in sizes.items() if n.endswith(name[-11:])), sum(sizes.values())   # "1a2b3c4d.md"


def told():
    """Whose limit this machine's person has been told of: person ids, and "" for everyone's together."""
    try:
        with open(TOLD) as f: return [p for p in json.load(f) if isinstance(p, str)]
    except (OSError, ValueError, TypeError): return []


def tell(who, room=()):
    """`who`'s copies ("": everyone's together) are at their limit: this machine's person is told once, by their own Lotus, through
    a note for it (screen.note, full_news). `room`: whose have room again, so the next time is news. Nothing here stops a copy or its
    answer."""
    try:
        was = told(); now = [p for p in was if p not in room]
        if who is not None and who not in now: now.append(who); screen.note({"kind": "copies-full", "person": who})
        if now == was: return
        with open(TOLD + ".tmp", "w") as f: json.dump(now, f)
        os.replace(TOLD + ".tmp", TOLD)
    except OSError as e: log(f"couldn't leave word that they're full, {type(e).__name__}")


def full_news(n):
    """What Lotus says about a copies-full note (tell), or None when it isn't one. From the person's id alone: a worker can write a
    note too, so no words from one ever reach the brain."""
    who = n.get("person")
    if n.get("kind") != "copies-full" or not (who == "" or isinstance(who, str) and UUID.fullmatch(who)): return None
    return FULL.format(name=known(who)) if who else FULL_ALL
