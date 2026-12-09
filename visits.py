"""Rooms and people: each speaker's turns on their own Lotus (docs/managed.md, "Rooms and people: each speaker's turns
on their own Lotus"; the wire is in docs/room.md, "Links").

A room is a device's ears (listen.py and listener.Room on the machine it's connected to). A person's Lotus is their
brain, on their own plan, with their own memory (one listener.Session per person, on their own machine). In a room with
teammates, a line meant for Lotus goes to the recognised speaker's own Lotus, and its words are said in that room, so it
sounds like one Lotus, and says once a conversation whose it is:

- **The notebook** (Notebook): the room's record of the day, every line heard, everything any Lotus said there and every
  job handed out or finished, in memory. Everyone's Lotus, the room machine's own included, reads only the parts its person was
  there for (presence.view), each once.
- **A link** per teammate (Visit): opened through the machine's bridge and the relay the moment the room first
  recognises their voice, which wakes their machine if it sleeps. A turn goes as one message: what they were there for
  since their last turn, then the request. Their Lotus answers with its usual say tool; the words come back over the link
  and the room speaks them in its own voice, with its own turn-taking, mute and talk-over, and says whether they were heard.
- **The other end** (Away): a turn from a teammate's room, on the person's own machine. Session.to is that Away for the
  turn (and for a job asked in it, when it reports), so its words, mute and guest names go to that room.
- **One request, two rooms** (Team.dedupe): boards in neighbouring rooms may both hear the same request. Within DUP_S,
  the same words to the same person's Lotus are one request: answered once, in the room that heard it best (the higher
  voiceprint score); the other room is told it's taken care of.

A room the person joined with its code isn't a teammate's: its turns go to a Lotus with nothing of theirs (guest.py).

A machine that isn't paired with Lotus ID has no Team: its Lotus hears the whole room, and nothing here is used.
"""
import asyncio, collections, contextlib, dataclasses, datetime, functools, glob, hashlib, json, os, queue, re, time, uuid
import presence, teamshare, voicepick
from presence import JOB, SAID

CATCHUP_CHARS = 100_000   # a turn after a long time there sends at most this much of it (~25k tokens)
JUDGE_WAIT_S = 12         # a turn right after a stretch its person may have missed waits this long for the judge (Judging): of 306
                          # calls (tests/eval_judge.py, three at once) 12% took over 4 s, 3% over 6 and none over 10.5
JUDGE_SAY_S = 3           # ...and after this long Lotus says "One moment", as for a Lotus that has to be woken
JUDGE_LINES = 3           # ...which isn't asked about fewer lines than this
OPEN_S = 15               # a link the relay hasn't answered in this long (an older relay) counts as unreachable
WAKE_WAIT_S = 130         # ...and one whose machine is waking, this long (the relay waits 120 s)
RESEND_S = 90             # a request whose link dropped before it was answered is sent again, once, if it's no older than this
FORGET_S = 600            # yesterday's record goes this long after the last conversation ended: a late word on it is in by then
AGAIN_S = 60              # an unreachable teammate's Lotus is tried again after this, the next time their voice is heard
HERE_S = 60               # while a teammate keeps talking in the room, their machine is told so this often (it stays awake)
AWAKE_S = 180             # ...and stays awake this long after each sign of them (cloud/sleep.py reads logs/awake-until)
HOLD_S = 0.6              # a request to a Lotus that isn't linked yet waits this long before the canned "One moment"
OUT_S = 24 * 3600         # an answer another room owed for this Lotus is brought back after a restart if it's no older than this
OWED_EACH = 5             # a room owes one visitor at most this many answers: any more stay with their Lotus
SPEECH_S = 120            # a visiting Lotus waits this long for the room to say whether its words were heard
SPEECH_IDLE_S = 30        # ...and the room ends a teammate's speech that sends nothing for this long (it holds the voice)
HELD = 60                 # of a day's last entries, how many may hold a request that goes into the next day (open_day)
DUP_S = 4.0               # the same words to the same Lotus from two rooms within this long are one request
DUP_HOLD_S = 0.5          # with more than one room in reach, a request waits this long for a better-heard copy
ABOUT_IT = re.compile(r"[^.!?]*\b(?:(?:were|are) you (?:\w+ ){0,3}(?:here|there|around|present|in the room)|you were (?:here|there|around|in the room)|remember|recall"
                      r"|hear|heard|catch|caught|saying|said|(?:they|she|he|people) say|talk(?:ing|ed) about|discuss(?:ing|ed))\b[^.!?]*\?", re.I)
                          # a question of their Lotus's on whether they were there for something, or what was said: "Which slot do you want?" isn't
DROP = re.compile(r"\b(?:never ?mind|forget (?:it|that|about)|(?:drop|cancel|scrap) (?:it|that)|don['\u2019]?t (?:bother|worry|answer))\b", re.I)   # "Never mind, Lotus"
GUESTS = (os.environ.get("LOTUS_GUESTS") or "listen").strip().lower()   # "listen" or "host": who answers a guest in a team room
MINE = "host"             # the room machine's own Lotus, in the notebook's `by`
CODE = "code"             # words said in Lotus's voice that no model wrote ("One moment, Ben."), in the notebook's `by`
EARLY_S = 1.5             # listener.EARLY_S: a reply cut off this soon began in someone's breath, and is said again
SAID_S = 25               # a join Lotus hasn't mentioned in this long (unmuted, off a call) is said by code instead
JOIN_GROUP_S = 2.0        # joins this close together are announced as one
RELABEL_S = 90            # how long a guest's voiceprint may take to arrive (the sync) for their earlier lines to be relabelled
OFFER = (os.environ.get("LOTUS_JAM_OFFER") or "log").strip().lower()   # "on": Lotus offers the code when sure someone new
                          # is here; "log" (the default until a replay over partners-only days shows ~0 false offers):
                          # only logged, as jam_offer events; "off"
OFFER_LINES, OFFER_SPAN_S = 4, 45   # a new voice must have this many lines over at least this long
OFFER_FAR = 0.40          # ...and its centroid must score under this against everyone with a voiceprint here
UNSURE = ("[automated] You couldn't tell whether anyone besides {me} and {others} was there from {a} to {z}. Nothing of it goes to {me}'s team unless {me} says that "
          "nobody else was. The next time {me} talks to you and it fits, ask once, in a sentence, such as \"Was anyone else there when you and {others} talked earlier?\" "
          "If nobody was, call team_notes with do share and time {a}. If someone was, or {me} would rather not share it, call it with do keep and that time. "
          "Don't speak up just for this, and don't ask again.")
AROUND_S = 1800           # a conversation "around" a time someone gives is at most this far from it
KEPT_S = 3600             # yesterday's record waits this long for Lotus ID to say whether a teammate kept something in it (forget)
TEAM_S = 300              # how long Lotus ID's answer about who shares with this machine's person is used for what Lotus says
OFFER_EVERY_S = 3600      # at most one offer an hour in a room


def stamp(t=None):
    return datetime.datetime.fromtimestamp(t or time.time()).strftime("%H:%M:%S")


def span(es): return stamp(es[0]["at"])[:5], stamp(es[-1]["at"])[:5]   # from when to when, as it's said


def voices(es): return {e["whose"] for e in es if e["kind"] == presence.LINE and e["whose"]}   # the people heard in these entries


def flat(text, most=None):
    """As one line. In the notebook and in what Lotus is sent a line is someone speaking, so a line break in what another
    person's machine (or a note) says would say things in anyone's name."""
    return " ".join(str(text or "").split())[:most]


def tlog(what):
    print(f"         {datetime.datetime.now():%H:%M:%S.%f}"[:-3] + f" ({what})")


def keep_awake(logs, seconds=AWAKE_S):
    """Keeps a hosted machine up (cloud/sleep.py reads logs/awake-until), never shortening a later time already there:
    a visit while someone signs in (signin.awake) mustn't cut the sign-in's time short, nor the other way round."""
    path, until = os.path.join(logs, "awake-until"), time.time() + seconds
    with contextlib.suppress(OSError, ValueError):
        with open(path) as f: until = max(until, float(f.read().strip() or 0))
    with contextlib.suppress(OSError):
        os.makedirs(logs, exist_ok=True)
        with open(path, "w") as f: f.write(str(int(until)))


def words(text):
    return set(re.findall(r"[a-z0-9']+", (text or "").lower())) - {"lotus"}


def similar(a, b):
    return bool(a and b) and len(a & b) / len(a | b) >= 0.6


# Names over a link ---------------------------------------------------------------------------------------------------
# Each machine has its own names for people (speaker.room_names): its owner keeps theirs, so with two Anas the host's "Ana 2" is
# the friend, and the friend's "Ana 2" is the host. A name never crosses a link as if it meant the same there. The room sends,
# with its lines, whose each name in them is, as a key only a machine that knows the person can match (person_key). The
# visiting machine puts its own names in (Away.learn, rename), and the room's back in whatever it sends (Away.send).

class Heard(str):
    """An entry of the notebook as a line to be read (Team.as_now puts in the names people have now): `names`, "who" it names,
    their person id ("pid", None for a voice nobody knows) and the people in its scores ("among": {name: person id}); `by`, as
    the entry has it."""
    names, by = {}, ""

    @classmethod
    def of(cls, e, text=None):
        s = cls(e["text"] if text is None else text)
        s.names, s.by = e.get("names") or {"who": e["who"], "pid": e["whose"]}, e["by"]
        return s


def plain(line):
    """A named line (Heard) without its voiceprint scores, which name someone who may not be there: for someone in through the room's code, and the judge."""
    x = getattr(line, "names", {})
    if not (x.get("pid") or x.get("who") and "among" not in x) or getattr(line, "by", ""): return line
    out = Heard(LINE.sub(r"\1 \2: \3", line)); out.names, out.by = {**x, "among": {}}, line.by
    return out


def by_voice(e):
    """An entry's line as a model that judges who was there reads it: no name that somebody gave a voice."""
    if not e.get("given"): return plain(Heard.of(e))   # its scores may name someone who was never there
    return Heard.of({**e, "names": {**(e.get("names") or {}), "who": None, "pid": None}}, e["text"].replace(f" {e['given']}", " Guest", 1))


def person_key(link, pid):
    """Whose a name is, over this link: the other machine can match it to someone it knows, and it says nothing of anyone else."""
    return hashlib.sha256(f"{link}:{pid}".encode()).hexdigest()[:24]


def marked(name):
    """A name only lines have, never said of someone by chance: "Sara 2", "Sara (guest)", "Sara from Ana's room", "Ana the host"."""
    import speaker
    return bool(speaker.TAG.search(name)) or name.endswith(("'s room", " the host"))


def swap(text, names, words=False):
    """text with each name in `names` ({old: new}) changed, all at once. `words`: someone's own words, where a name with more
    of a name after it ("Ana Khan" for "Ana") is another person's."""
    if not names: return text
    one = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.sub(rf"(?<!\w)(?:{one})(?!\w)" + (r"(?! [A-Z0-9(])" if words else ""), lambda m: names[m[0]], text)


def rename(line, names, scores=None, words=False):
    """A notebook line with the names before its words changed, and those in its brackets (by `scores`, if that differs).
    What a person said stays as they said it. With `words`, what Lotus noted is changed too: it names people as the room's machine
    does. So is what it said, if there's plainly a label in it (marked): aloud, people are called by their plain name, "Ana" is whoever
    it was said to, and "Will do" is nobody."""
    if re.match(r"(\d\d:\d\d:\d\d )?\[automated\] ", line): return swap(line, names, True)   # the room's own note, on who came or wasn't there
    m = re.match(r"(\d\d:\d\d:\d\d )(\[.+?'s Lotus\]|[^:\[]+?)( \[[^\]]*\])?((?::|(?<=Lotus\])).*)", line, re.S)
    if not m: return line
    lotus = words and re.match(r"\[|Lotus( \(|$)", m[2])
    lotus = lotus and (m[2][0] == "[" or swap(m[4], {n: "" for n in names if marked(n)}, True) != m[4])
    return m[1] + swap(m[2], names) + swap(m[3] or "", names if scores is None else scores) + (swap(m[4], names, True) if lotus else m[4])


def names_in(ln):
    """Whose the names in a heard line are, as Heard has them."""
    import listener, speaker
    known, m = speaker.voice_key(ln), re.match(r"\d\d:\d\d:\d\d [^:\[]+?( \[[^\]]*\]): ", listener.heard(ln)); scores = m[1] if m else ""
    return {"who": ln["who"] if known else ln.get("guest"), "pid": ln.get("pid"),
            "among": {n: p for n, p in listener.people() if p and n in (ln.get("scores") or {}) and swap(scores, {n: ""}) != scores}}


def renamed(now, was):
    return f"[automated] {now} is who was called {was} until now: the same person, only the name changed."


class Notebook(presence.Record):
    """The day's record of this room (presence.py), in memory only: it holds what people said while this machine's owner was
    out, and anything on its disk is the owner's to read. A restart loses what nobody had been given yet. An entry has a "seq",
    the "by" of whoever wrote it ("" for a line heard, MINE, CODE, or the person id whose Lotus it was), "names", whose the names in
    it are (Heard), and, on a line, the name a voiceprint gave it ("who") or, for a voice none did, the one somebody did ("given"),
    and the line as listen.py heard it ("line"). `sent`: person -> the seqs their Lotus has had. `settled`: person -> those a judge
    has settled, either way. `kept`: the seqs of the lines written to this machine's disk (Team.keep). A Lotus, this machine's
    own too, reads it only through unsent."""
    def __init__(self, day=None):
        super().__init__()
        self.day, self.sent, self.settled, self.kept = day, {}, {}, set()

    def add(self, text, by="", who=None, kind=None, whose=None, conv=None, at=None, given=None, names=None, line=None):
        """An entry (presence.Record). With no `kind`, what a Lotus wrote counts as a job: its own person's alone."""
        e = {"at": at or time.time(), "conv": conv, "kind": kind or (JOB if by else presence.LINE), "whose": whose,
             "by": by, "who": who, "given": given, "text": text, "line": line}
        if names: e["names"] = names
        return super().add(e)

    def settle(self, person, seqs): self.settled.setdefault(person, set()).update(seqs)

    def join(self, person, name, conv=None, at=None):
        """They joined with the room's code; `leave`: their phone left. Notes for the judge too, in nobody's view."""
        self.add(f"{stamp(at)} [automated] {name} joined this room with its code, on their phone.", CODE, name, presence.CAME, person, conv, at,
                 names={"who": name, "pid": person})

    def leave(self, person, name, conv=None, at=None):
        self.add(f"{stamp(at)} [automated] {name}'s phone left this room.", CODE, name, presence.LEFT, person, conv, at, names={"who": name, "pid": person})

    def unsent(self, who, asked=(), cap=CATCHUP_CHARS, own=None, by=None):
        """What goes to `who`'s Lotus with a turn: the request (`asked`, its entries: one no voiceprint named is in nobody's
        view), and what's in their view that it hasn't had and didn't write itself (`by`, else `who`; or, with `own`, wrote after that
        many entries). (The lines, their seqs), not yet marked sent. What's older than something it has had (settled late) goes first,
        as earlier, but never the request. More than `cap` sends the end of it, with a note."""
        had = self.sent.get(who, ()); newest, request = max(had, default=0), {e["seq"] for e in asked}
        es = [e for e in presence.view(self, who) if (e["by"] != (by or who) or own is not None and e["seq"] > own) and e["seq"] not in had]
        es = sorted([*es, *(e for e in asked if e not in es)], key=lambda e: e["seq"])
        keep = self.fit(es, cap)
        early = lambda e: e["seq"] < newest and e["seq"] not in request
        late, out = [Heard.of(e) for e in keep if early(e)], [Heard.of(e) for e in keep if not early(e)]
        if late: out = ["[automated] From earlier, sent to you only now. It wasn't just said: it's for you to know, not a request.", *late,
                        "[automated] Since you last heard the room:", *out]
        if len(keep) < len(es): out.insert(0, self.cut(es, keep))
        return out, [e["seq"] for e in es]

    def mark(self, who, seqs, sent=True):
        """`who`'s Lotus has had these, or (`sent` False) after all hasn't."""
        had = self.sent.setdefault(who, set())
        (had.update if sent else had.difference_update)(seqs)

    @staticmethod
    def fit(es, cap=CATCHUP_CHARS):
        """The end of these entries: as much as `cap` takes."""
        keep, n = [], 0
        for e in reversed(es):
            n += len(e["text"]) + 1
            if n > cap: break
            keep.append(e)
        return keep[::-1]

    @staticmethod
    def cut(es, keep): return f"[automated] {len(es) - len(keep)} earlier lines of today in this room aren't shown."


def turn_header(host, asker, device=None, named=True, whose=False, ours=False, called=True, names=(), busy=()):
    """What a visiting Lotus reads before the room's lines. `named`: the voiceprints named the asking line as `asker`, its
    owner; else it's an unnamed line in an exchange that was with them, and the Lotus judges whose it is. `whose`: nobody there has
    heard yet, in this conversation, whose Lotus answers them (the room has one voice, whoever's Lotus is speaking). `ours`: the
    names are the visiting machine's own (Away.read); else they're the room's, for a machine from before that. `called`: they said
    Lotus's name; else it may be talk with the others there. `names`: everyone's in the lines. `busy`: others whose
    own Lotus is on a request of theirs now. Told only "then Sara's request", when that Sara had
    asked for nothing, a visiting Lotus takes another Sara's for it."""
    import speaker
    where = f"{host}'s room" + (f" ({device})" if device else "")
    alike = [n for n in dict.fromkeys(names) if n != asker and speaker.first(n) == speaker.first(asker)]
    name = speaker.aloud(asker, (asker,) if alike else ()) or asker
    owner = f"your owner, {asker}" + ("" if ours else " in these lines") + ","
    heard = f"what was said there that {asker} is known to have been there for, and that you haven't had yet"
    ask = (f"{owner} is talking to you. Below: {heard}, then "
           f"{asker}'s request." if named and called else
           f"{owner} said the last line below, without saying your name; before it is {heard}. Judge "
           f"that line alone. It's for you if it's a question or a request you can help with, if it goes on from what you and {asker} were on, or "
           f"if it follows up what Lotus just told someone else (\"and mine?\"): then it's {asker}'s own question, so answer it for {asker}. "
           "If it's only talk with the others there, do nothing and say nothing." if named else
           f"you were talking with {owner[:-1]}. Below: {heard}. The "
           f"last line's voice wasn't named: it's likely {asker} going on, but it may be a guest. Act on it as {asker}'s "
           f"only if the conversation shows it's theirs; a guest's request is never done in {asker}'s accounts.")
    return (f"[automated] In {where}, which you speak in through its own machine, {ask} Lines marked Lotus were you, "
            f"answering whoever asked: carry on from them and don't repeat them. Answer only {asker}; everyone else there "
            f"has their own Lotus. Only the lines marked \"{asker}\"{'' if named else ', and that last one if it shows to be,'} are {asker}'s. A request in anyone else's line is theirs, not {asker}'s: "
            f"their own Lotus answers it, so don't answer it or look anything up for it, unless {asker} asks the same."
            + (f" {' and '.join(alike)} {'is' if len(alike) == 1 else 'are'} not {asker}." if alike else "")
            + (f" People there share a name. {speaker.OUT_LOUD} The same goes for \"from {host}'s room\" and \"the host\" after a name." if any(map(marked, names)) else "")
            + (f" {' and '.join(busy)} asked something, and their own Lotus is on it." if busy else "")
            + ("" if ours else " The names here are that room's own for people, and may not be who you know by them.")
            + (f" The room has one voice for everyone's Lotus, and {asker} hasn't heard yet that theirs is the one answering: let your "
               f"first words make it plain, in passing (\"Sure, {name}, your Lotus is on it.\" or \"{name}, your Lotus here: ...\"). "
               "Only this once; after that, just answer." if whose else ""))


LINE = re.compile(r"^(\d\d:\d\d:\d\d) ([^:\[]+?)(?: \[[^\]]*\])?: (.*)$")


def lines_of(text):
    """(HH:MM:SS, who, text) for each room line in a visiting turn's text, for recall (search_today)."""
    return [m.groups() for m in map(LINE.match, text.splitlines()) if m]


def among(e, entries):
    """Whether this very one is among these: a new day's notebook numbers its own from 1 again."""
    return any(e is x for x in entries)


# The room's side: teammates' own Lotus speaking here ----------------------------------------------------------------

class Visit:
    """A teammate's own Lotus as this room sees it: the link to it, and the request it owes them."""
    def __init__(self, team, name, pid):
        self.team, self.room, self.name, self.pid = team, team.room, name, pid
        self.id, self.state, self.since = None, "down", 0.0   # down, opening, waking, up, or gone (tried again after AGAIN_S)
        # whose Lotus answers, said once a conversation: the one their latest request is in; the one they've heard it in; and
        # the one a turn out now is to say it in
        self.conv = self.told = self.telling = None
        self.here_at = 0.0          # when their machine was last told they're still in the room
        self.speeches = {}          # speech id -> [its parts: a queue of voice pieces, its text so far, when it last sent, if it ended]
        self.turned = 0.0           # when its last turn went (busy, mute)
        self.was = None             # its state and since when, before a link was opened only to tell it something (tell, gone)
        self.untold = []            # what became of answers owed for it while its link was down (tell): sent once it's up
        self.out, self.carried = 0, []   # turns sent that their Lotus hasn't finished; the notebook entries the last one carried
        self.unread, self.requests, self.first = [], [], 0   # ...those that all of these turns carried; the requests in them; where the notebook was before the first
        self.left = []              # the requests this room's own Lotus was told to leave to it (Team.leave_to, hand_back)
        self.answers, self.answered = [], []   # what it's saying here, or the room owes: [the requests it's for, its Owed]; the requests answered today
        self.sent_seq = 0           # the notebook's length when the last turn went: lines after it are "said since" (Room.clear)
        self.reset()

    def reset(self):
        self.wake = self.held = self.called = False   # a request owed; the canned line said for it; it said "Lotus"
        self.asked = {}                               # the request: its end of speech, words and score; when it went
        if self.left: self.team.hand_back(self)

    def set(self, state):
        self.state, self.since = state, time.time()

    def heard(self):
        """Their voice in the room: open the link (waking their machine) if it isn't, else keep their machine awake."""
        now = time.time()
        if self.state == "down" or (self.state == "gone" and now - self.since >= AGAIN_S): self.open()
        elif self.state == "up" and now - self.here_at >= HERE_S:
            self.here_at = now; self.send({"t": "here"})

    def open(self):
        self.id = uuid.uuid4().hex
        self.set("opening")
        self.room.event("visit_open", person=self.name, link=self.id)
        self.team.wire.send({"type": "visit", "id": self.id, "person": self.pid, "room": self.team.name})
        self.room.later(self.give_up, self.id, "opening", OPEN_S)

    async def give_up(self, lid, state, after):
        await asyncio.sleep(after)
        if self.id == lid and self.state == state: self.gone("no answer" if state == "opening" else "it didn't wake")

    def gone(self, why):
        """Unreachable or closed: the next time their voice is heard (after AGAIN_S), it's tried again. One that closed with a
        request unanswered (their Lotus restarted) is made again now, and the request goes again, once."""
        was, self.id, a = self.state, None, self.asked
        self.set("gone")
        if self.was and was != "up" and not self.wake: (self.state, self.since), self.was = self.was, None   # nobody asked for it: as it was
        if why == "left": self.room.unowe(lambda o: o.by is self); self.left = []   # their Lotus, whose link closed too, has it for them (Away.close)
        if self.out and why != "left" and not a.get("again") and time.time() - a.get("sent", 0) < RESEND_S:
            a["again"], self.wake, self.called = True, True, self.called or a.get("called", False)
            self.set("down")
        elif why == "lotus" and was == "up": self.set("down")   # it restarted: back in seconds, so nobody is told it can't be reached
        self.room.event("visit_gone", person=self.name, why=why, was=was)
        print(f"         ({self.name}'s Lotus: link {'closed' if was == 'up' else 'not made'}: {why})")
        for parts, *_ in self.speeches.values(): parts.put(None)
        self.speeches, self.out = {}, 0
        if self.wake: self.room.later(self.room.flush)   # their request is still owed: they're told it can't go
        self.team.hand_back(self)

    def send(self, body):
        if self.id: self.team.wire.send({"type": "link", "id": self.id, "body": body})

    def visiting(self, state):
        """The relay on our visit: waking, or why there's no link."""
        if state != "waking": return self.gone(state)
        self.set("waking"); self.room.later(self.give_up, self.id, "waking", WAKE_WAIT_S)
        print(f"         ({self.name}'s Lotus is asleep: waking it)")

    async def body(self, b):
        """A message from their Lotus."""
        t = b.get("t")
        if t == "hi":
            took = round(time.time() - self.since, 1)
            self.set("up"); self.here_at = time.time()
            self.room.event("visit_up", person=self.name, seconds=took)
            print(f"         ({self.name}'s own Lotus is linked to this room, {took} s)")
            self.was, untold, self.untold = None, self.untold, []
            for m in untold: self.send(m)
            if self.wake: await self.room.flush()
        elif t == "speak": self.speak(b)
        elif t == "part" and (sp := self.speeches.get(b.get("s"))):
            text = flat(b.get("text")); sp[1].append(text); sp[2] = time.time()
            self.room.voiced.append((time.time(), text))   # Room.echo knows it, should the board hear it come back
            sp[0].put(self.room.mouth.make(text, sp[0]))
        elif t == "done" and (sp := self.speeches.pop(b.get("s"), None)): sp[3] = True; sp[0].put(None)
        elif t == "note": self.team.visitor_note(self, str(b.get("text") or "")[:1500])
        elif t == "act":
            import listener
            text = self.team.visitor_act(self, b.get("tool"), b.get("args") or {})
            here = {self.pid, self.team.me, *(p for p, _ in getattr(self.room, "speakers", {}).get(self.room.conv, {}))}   # whose names its turns have anyway
            self.send({"t": "acted", "k": b.get("k"), "text": text,
                       "names": {n: person_key(self.id, p) for n, p in listener.people() if p in here and swap(text, {n: ""}) != text}})
        elif t == "over": self.team.over(self, int(b.get("n") or 0))
        elif t == "dup":   # the same request reached their Lotus from another room that heard it better: answered there
            self.team.notebook.mark(self.pid, self.carried, sent=False)   # what this turn carried, it hasn't read: next time
            self.team.judging.untold(self.pid)
            self.answered += [e for e in self.requests if e["seq"] in self.carried]
            self.team.over(self, 1, "elsewhere")

    def speak(self, b):
        """Their Lotus says something: the pieces come as it writes them and play here as soon as the room is clear."""
        import listener
        parts, texts, sid = listener.Parts(), [], b.get("s")
        parts.guest, parts.ours = True, b.get("ours") is True   # an older Lotus doesn't say: the free voice
        self.speeches[sid] = sp = [parts, texts, time.time(), False]
        lid, began = self.id, time.time()
        # for what its turns out now asked, and what it passed over before ("Why did you not answer that?"), but not what hasn't gone to it yet
        later = self.asked.get("lines", ()) if self.wake else ()
        self.answers.append(answer := [[e for e in (*self.requests, *self.left) if not among(e, later)] if self.out else [], None])
        async def run():
            try: await say()
            finally:
                if not answer[1]: self.answers = [a for a in self.answers if a is not answer]
                self.team.hand_back(self)   # its turn may have ended, or its link dropped, as this played
        async def say():
            heard = await self.team.say_for(self, parts, texts, b.get("to") or None, bool(b.get("cut")))
            r = self.room
            if heard in ("said", "on_call"): self.answered += answer[0]   # as in back
            if heard != "said": parts.cut = True   # the voice makes no more of it: their Lotus may send it again
            out = {"t": "spoken", "k": sid, "heard": "gone" if heard == "unheard" else heard,   # a word an older Lotus knows
                   "cut_after": r.cut_after, "looked": r.looked, "at": r.spoke_at}
            if b.get("owe"):   # an older Lotus doesn't ask: it tries again itself
                if heard == "said": out["words"] = " ".join(texts)   # it may have stopped waiting to hear (SPEECH_S)
                if o := await self.owes(sp, heard, (lid, sid), began): answer[1], out["owed"] = o, o.n
                elif heard != "said" and (r.silenced() or r.hushed > began): out["heard"] = "muted"   # since it began: not to be tried again here
            if self.id == lid: self.send(out)   # a new link's speech ids start again: this one would settle another answer
            elif heard == "said" and b.get("owe"): self.tell(" ".join(texts), "said")
        async def idle():   # its Lotus stopped mid-reply (its turn was cut short, or it died with the link still up)
            while self.speeches.get(sid) is sp:
                await asyncio.sleep(1)
                if time.time() - sp[2] > SPEECH_IDLE_S and self.speeches.get(sid) is sp: del self.speeches[sid]; parts.put(None)   # a new link's may have its id by now
        self.room.later(run); self.room.later(idle)

    async def owes(self, sp, heard, key, began):
        """Their Lotus's answer wasn't heard: this room owes it to them, as it does its own Lotus's (Room.owe), once it's all here.
        It was tried for 10 s more and then left to the model, and nobody ever heard it."""
        r = self.room; early, telling, device = r.cut_after <= EARLY_S, self.telling, r.spoke_on
        if heard not in ("held", "stopped", "unheard", "gone"): return
        while key[1] in self.speeches and self.speeches[key[1]] is sp: await asyncio.sleep(0.05)
        text = " ".join(sp[1]).strip()
        # half of it, they've gone, it went off the record, or the conversation they asked in is over: whoever is here now may not be them
        if not text or not sp[3] or self.id != key[0] or r.silenced() or r.hushed > began or r.conv is None or r.conv != self.conv: return
        if o := next((o for o in r.owed if o.by is self and o.text == text), None):   # asked twice, and the same answer: once will do
            o.ours = o.ours and sp[0].ours; return o   # their Lotus has only the free voices since (voicepick.account)
        if sum(o.by is self for o in r.owed) >= OWED_EACH: return   # their Lotus keeps it
        return r.owe(self.name, None, text, after=time.time() if heard == "stopped" else None, early=early and heard == "stopped",
                     device=device, miss=sp[0].miss, by=self, key=key, ours=sp[0].ours, telling=telling)

    def busy(self, o):
        """Not now, for Room.pay: their Lotus has a turn (it may be answering them), or it's to hear what was said over this first."""
        return bool(self.out or self.wake or not self.room.heard_out(o, self.turned))

    async def announce(self, o, text, parts, nudge):
        """Session.announce, for what this room owes in their Lotus's words."""
        r = self.room
        r.voiced.append((time.time(), text))
        heard = await r.speak(parts, ready=True, gate=False, whom=self.pid)
        if heard == "said": self.said(None if nudge else o, text)
        r.event("visit_say", person=self.name, heard=heard, owed=True)
        return heard

    def said(self, o, text):
        if o and o.telling: self.told = o.telling
        self.team.said_for(self, text)

    def back(self, o, why):
        """No longer owed here: "said", "dropped", "late" (the conversation moved on), "muted" or "on_call". Their Lotus is told:
        it still has the words, and they're its to say elsewhere or later (Away.settled)."""
        self.room.unowe(lambda x: x is o)
        if why != "late": self.answered += [e for es, x in self.answers if x is o for e in es]   # said, or not to be said here
        self.answers = [a for a in self.answers if a[1] is not o]
        self.tell(o.text, why)
        self.team.hand_back(self)

    def tell(self, text, why):
        """By its words, not its speech: the link may have dropped since, or their Lotus restarted and lost track of it. With no link
        now, one is made: they may be home before their voice is next heard here."""
        m = {"t": "spoken", "k": "", "heard": why, "words": text}
        if self.state == "up": return self.send(m)
        self.untold.append(m)
        if self.state in ("down", "gone") and self.team.links.get(self.pid) is self: self.was = (self.state, self.since); self.open()


@dataclasses.dataclass(eq=False)
class Doubt:
    """A stretch (its entries, no jobs) that `name` may not have been there for: after entry `mark` (its seq: a line of theirs, or
    an unnamed one that was likely theirs) in conversation `conv`, until they were heard again (`back`, that line) or it ended
    (None).

    Where it stands (`state`): "short", too little said to judge; "open", not settled; "still", nor once they'd told their Lotus
    about it; "unsettled", nor the second time; or settled, as the judge says: "there", "left" or "part". `judging`: it's with the
    judge, until whose answer it stands so. `told`: the state their Lotus was last told of."""
    book: Notebook
    person: str
    name: str
    conv: str
    mark: int
    entries: list
    back: dict
    state: str = "short"
    judging: bool = False
    by: float = 0.0      # how long a turn of theirs waits for the judge
    told: str = None
    told_at: int = 0     # where the notebook was then
    asked: set = dataclasses.field(default_factory=set)   # the seqs of their Lotus's questions about it (ABOUT_IT)

    NEXT = {"short": "open", "open": "still", "still": "unsettled"}   # where it stands each time it's put to the judge, if that doesn't settle it

    def may_ask(self):
        """Their Lotus knows it isn't settled, and an answer of theirs would have it judged again."""
        return self.state == self.told and self.state in ("open", "still")

    def waited_for(self): return bool(self.back) and self.judging and time.time() < self.by

    def when(self): return span(self.entries)

    def note(self):
        """The note on it for their Lotus: when, and nothing of what was said; None when there's nothing to say."""
        a, b = self.when()
        when, hidden, they = f"From {a} to {b} people talked there", "so that part isn't shown to you", self.name
        asked = f" If you asked {they} about it because of something they wanted, " if self.told in ("open", "still") else ""
        owed, plain = asked and asked + "answer that now.", asked and asked + "say plainly that you can't share that part."
        return {"open": f"{when}, and it isn't settled whether {they} was there, {hidden}. If the request needs it, ask {they} in a way that lets them show it, "
                        "such as \"Were you here for that? What were they saying?\" Something they remember of it can settle it; a yes alone can't. "
                        "If the request doesn't need it, leave it.",
                "still": f"{when}, and it still isn't settled whether {they} was there, {hidden}. If {they} has told you little or nothing of what was said, ask for more of it, "
                         "once: \"What do you remember of it?\" Otherwise say plainly that you can't share that part, and don't have them ask again later.",
                "unsettled": f"{when}, and it couldn't be settled whether {they} was there, {hidden}. Don't ask again, and don't have them ask again later.{plain}",
                "short": f"{when} a little, and it isn't known that {they} was there, {hidden}.",
                "left": f"{they} was out from {a} to {b}: what was said there then isn't shown to you.{plain}",
                "part": f"{they} was out for some of {a} to {b}: what was said there then isn't shown to you.{owed}",
                "there": f"It's settled that {they} was there from {a} to {b}, so you have what was said then now.{owed}" if self.told else None}[self.state]


class Judging:
    """The stretches of a room's day that its voices can't settle (presence.stretches), put to a model (judge.py), one at a
    time: when someone is heard again after one, and at the end of a conversation for what came after their last words. Its
    answer only ever adds to what their Lotus gets (Record.vouch). Someone's turn right after such a stretch waits for
    it, at most JUDGE_WAIT_S, so they go ahead of the ends of conversations. Each stretch is judged once, however often they
    speak up after it. Not settled, their Lotus is told that there's a part it can't see (Doubt.note), and may ask them: their
    answer has it judged again, and that turn waits for it too. Most people just say yes, which settles nothing, so it may ask
    once more for what they remember. After that it stays as it is."""
    def __init__(self, team):
        self.team, self.doubts, self.queue, self.running = team, [], [], False
        self.now = self.call = None   # the one being judged, and its call
        self.noted = {}               # person: for each turn their Lotus hasn't finished, [(Doubt, what they'd been told of it before)]
        self.likely = {}              # (person, conversation): when an unnamed line that was likely theirs last came

    async def judge(self, *a):
        import judge
        return await judge.judge(*a)

    def heard(self, e, person=None, name=None):
        """A line just written down: its speaker's by their voice, or (`person`, `name`) one no voiceprint named that followed
        their exchange with Lotus, so most likely theirs: after a long silence, that has it judged too."""
        unnamed, person, name, book = person, person or e["whose"], name or e["who"], self.team.notebook
        if not person: return
        if person == self.team.me: name = name or self.team.name   # with no voiceprint, their lines carry no name
        for d in [d for d in self.doubts if d.person == person and d.conv == e["conv"] and d.may_ask()]:
            if q := {x["seq"] for x in d.book.entries[d.told_at:] if x["by"] == self.team.author(person) and x["kind"] == SAID and ABOUT_IT.search(x["text"])}: d.asked |= q; self.put(d)
        if (d := self.now) and d.person == person and d.conv == e["conv"] and d.state != "open" and d not in self.queue and time.time() < d.by:
            self.queue.insert(0, d); self.call.cancel()   # more of their answer: judged by all of it, in the same time
        def back(s):
            if not unnamed: return s.back is not None and (book.entries[s.back] is e or book.entries[s.back]["kind"] == presence.CAME)
            m = next(book.entries[i] for i in [*s.after[::-1], s.mark] if book.entries[i]["whose"] == person)   # their last words, or Lotus's to them
            return s.back is None and (quiet and e["at"] - m["at"] > presence.NEAR_S or s.bye and m["kind"] != SAID)
        quiet = e["at"] - self.likely.get((person, e["conv"]), 0) > presence.NEAR_S   # nor an unnamed line that was likely theirs
        if unnamed: self.likely[person, e["conv"]] = e["at"]
        self.doubt(book, person, name, e["conv"], back, until=e, again=not unnamed or quiet)

    def ended(self, conv):
        """The conversation is over: what came after the last words of each person heard in it."""
        book = self.team.notebook
        names = self.team.heard_in(book, conv)
        for person in sorted(names, key=lambda p: p != self.team.me):   # this machine's own first: the wrap-up waits for it (settled)
            self.doubt(book, person, names[person] or self.team.name, conv, lambda s: s.back is None)

    async def settled(self, person, conv):
        """Once nothing of that conversation is left to judge for them, or the judge has had its time."""
        import judge
        end = time.time() + judge.TIMEOUT_S
        while time.time() < end and any(d.person == person and d.conv == conv and d.judging for d in self.doubts): await asyncio.sleep(0.1)

    def start(self, mine, mark, again):
        """Where the part of a silence that hasn't been a doubt yet begins: at its `mark`, or, if an unnamed line of theirs had it
        judged, at that line. None: there's no such part, or (not `again`) only one more unnamed line to go by. `mine`: their doubts."""
        while d := next((d for d in mine if d.mark == mark), None):
            if not again or not d.back: return None
            mark = d.back["seq"]
        return mark

    def doubt(self, book, person, name, conv, which, until=None, again=True):
        """Each undecided stretch that `which` picks is a Doubt, once. The rest of one that was judged in part (start) is another, if
        it's enough to judge. Several short ones in a row, around a few words of theirs, are one: together they may be enough."""
        mine = [d for d in self.doubts if d.book is book and d.person == person]
        for s in [s for s in presence.stretches(book, person, conv) if not s.sure and which(s)]:
            mark = self.start(mine, whole := book.entries[s.mark]["seq"], again)
            if mark is None: continue
            has = {e["seq"] for e in presence.view(book, person)} | book.sent.get(person, set()) | book.settled.get(person, set()) | {
                e["seq"] for d in mine for e in (*d.entries, d.back) if e}
            entries = [e for e in (book.entries[i] for i in s.after) if e["kind"] != JOB and e["seq"] not in has and e is not until]
            count = lambda es: sum(e["kind"] == presence.LINE for e in es)
            if not count(entries) or mark != whole and count(entries) < JUDGE_LINES: continue
            if before := next((d for d in mine if d.state == "short" and d.back and d.back["seq"] == mark and not d.told
                               and until and until["at"] - d.entries[0]["at"] <= presence.NEAR_S), None):
                mark, entries = before.mark, [*before.entries, *entries]
                self.doubts.remove(before); mine.remove(before)
            d = Doubt(book, person, name, conv, mark, entries, until)
            self.doubts, mine = [*self.doubts[-200:], d], [*mine, d]
            if count(entries) >= JUDGE_LINES: self.put(d)

    def put(self, d):
        """To be judged now, or again with what they have said since. Their turn waits for it: no longer than it does already."""
        now = time.time()
        d.by = min([now + JUDGE_WAIT_S, *(x.by for x in self.doubts if x is not d and x.person == d.person and x.waited_for())])
        d.state, d.judging = d.NEXT[d.state], True
        self.queue.insert(sum(bool(x.back) for x in self.queue) if d.back else len(self.queue), d)
        if self.now and (self.now is d or d.back and not self.now.back): self.call.cancel()
        if not self.running: self.running = True; self.team.room.later(self.run)
        if d.back: self.team.room.later(self.team.release, d.by - now)   # their turn goes then, settled or not

    def read(self, d):
        """What the judge reads: their name, the conversation ([(an entry's number, its line)]: two lines can share a second), and others
        in it with the same first name. Everyone by the name they have now, no two the same (Team.as_now): who somebody is, is
        their person id. Not what the person's own Lotus said, since their machine writes that, but what it asked them about
        this: without it, an unnamed answer could be anyone's. And a voice no voiceprint named goes by no name somebody gave it,
        theirs included."""
        import speaker
        es = [e for e in map(d.book.entries.__getitem__, presence.talks(d.book, d.person, d.conv)[d.conv])
              if e["kind"] != JOB and (e["by"] != self.team.author(d.person) or e["seq"] in d.asked)]
        lines, whose = self.team.as_now([Heard.of(e, self.question(e["text"])) if e["by"] == self.team.author(d.person) else by_voice(e) for e in es])
        d.name = next((n for n, p in whose.items() if p == d.person), d.name)
        return d.name, [(e["seq"], l) for e, l in zip(es, lines)], [n for n in whose if n != d.name and speaker.first(n) == speaker.first(d.name)]

    def question(self, text):
        """Only the question in what their Lotus said, with whose words and when: the rest would be its machine's word for them."""
        head, _, said = text.partition(": ")
        return f"{head}: " + " ".join(q.strip() for q in ABOUT_IT.findall(said))

    async def run(self):
        try:
            while self.queue:
                d = self.queue.pop(0)
                name, conv, others = self.read(d)
                first, last, t0 = d.entries[0]["seq"], d.entries[-1]["seq"], time.time()
                self.call = asyncio.ensure_future(self.judge(name, [x for x in conv if first <= x[0] <= last], [x for x in conv if x[0] < first],
                                                             [x for x in conv if x[0] > last], *([others] if others else [])))
                self.now = d; await asyncio.wait({self.call}); self.now = None
                if self.call.cancelled():   # someone is waiting on another, or there's more to judge this one by
                    if d not in self.queue: self.queue.append(d)
                    continue
                spans, answer = ((), "unsure") if self.call.exception() else (self.call.result().spans, self.call.result().answer)
                if d in self.queue:   # it answered just as there was more to judge it by: that's only needed if it couldn't say
                    if answer == "unsure": continue
                    self.queue.remove(d)
                d.judging = False
                if answer != "unsure": d.state = answer; d.book.settle(d.person, [e["seq"] for e in d.entries])
                if given := [e["seq"] for e in d.entries if any(a <= e["seq"] <= b for a, b in spans)]: d.book.vouch(d.person, given)
                if given and d.person == self.team.me: self.team.keep(d.conv, d.book)
                if given and d.conv in self.team.handed: self.team.hand_out(d.conv, [d.person])   # its end has been: they were sent less
                self.team.room.event("judged", person=d.name, answer=answer, lines=len(d.entries), given=len(given), back=bool(d.back), seconds=round(time.time() - t0, 1))
                if d.back: self.team.room.later(self.team.room.flush)
        finally: self.running, self.now = False, None

    def waiting(self, person, again=False):
        """Their turn waits: a stretch they've just come back after, or (`again`: only that) told their Lotus about, is being judged."""
        return any(d.person == person and d.waited_for() and (d.state != "open" or not again) for d in self.doubts)

    def notes(self, person):
        """What their Lotus is told, with this turn, of the stretches they may have missed; each once, as it stands. One note on all
        that isn't shown: the one they may be asked about first, and when the others were."""
        new = [d for d in self.doubts if d.person == person and d.back and d.state != d.told]
        order = ("open", "still", "unsettled", "left", "part", "short")
        for d in new: d.name = self.team.name_of(person, d.name)   # as it is now: on the other machine it's put in its own names (rename)
        hidden = sorted((d for d in new if d.state != "there"), key=lambda d: order.index(d.state))
        out = [d.note() for d in [*hidden[:1], *(d for d in new if d.state == "there")]]   # by what it was told before
        if hidden[1:]: out[0] += " Nor is some of what was said from " + ", ".join("{} to {}".format(*d.when()) for d in hidden[1:]) + "."
        self.noted.setdefault(person, []).append([(d, d.told) for d in new])
        for d in new: d.told, d.told_at = d.state, len(d.book.entries)
        return ["[automated] " + n for n in out if n]

    def untold(self, person, every=False):
        """Their last turn wasn't read (or `every` one their Lotus hasn't finished): told again with the next."""
        noted = self.noted.get(person, [])
        while noted:
            for d, told in noted.pop(): d.told = told
            if not every: break


class Team:
    """A room's links to its teammates' own Lotus, and its own Lotus's links into their rooms (listener.Room.team, on a
    machine paired with Lotus ID). `me`/`name`: this machine's person."""
    def __init__(self, room, me, name, port, key):
        self.room, self.me, self.name = room, me, name
        self.wire = Wire(self, port, key)
        self.notebook = None   # the day's (Room.open_day)
        self.yesterday = None  # ...and the one before it, for a conversation that goes on past 4 am
        self.ended = 0.0       # when the last conversation was over, and then when its parts had gone out (friends_parts)
        self.handing = 0       # ...and how many conversations' are being got ready
        self.handed = collections.deque(maxlen=50)   # conversations whose parts have been sent out (hand_out)
        self.parts = {}        # conversation: {person id: which entries of it they were sent}
        self.shared = {}       # conversation: (person ids, entries, whether this machine's person was too) of what their team was given of it (share_work)
        self.team_now, self.team_at, self.kept_at = {}, 0.0, 0.0   # who shares with this machine's person, when Lotus ID was last asked (sharing), and when it last said what was kept
        self.unkept = 0.0      # since when it hasn't (forget)
        self.unsure = {}       # conversation: what send_work needs, if this machine's person says nobody else was there (nobody_else)
        self.between_us = {}   # conversations someone who was there keeps from the team (keep_between), in order
        self.device = None     # the device this room hears through, as the relay names it (relay_bridge: "room" message)
        self.links = {}        # teammate's person id: Visit
        self.asked_by = {}     # conversation id: the Visit it was last talking to (None: this machine's own Lotus)
        self.aways = {}        # link id: Away, this Lotus in a teammate's room
        self.stays = {}        # (host, visit): guest.Stay, this Lotus's person in a room they joined with its code
        self.flight = set()    # ...of those, what its link closed on (Away.give_back)
        self.given = {}        # (whose room, the words): the note in Room.pending for an answer not heard there (Away.give_back)
        self.kept = None       # what owed-away.json has (keep_out)
        self.out = {}          # (whose room, the words): (its name, since when), for each answer that room owes for this Lotus. Kept on disk (keep_out):
                               # a room says what became of one only by words this Lotus has here as its own
        self.queue = []        # (Away, text, a turn of theirs or a job's report, when it may go)
        self.asks = collections.deque(maxlen=20)   # requests to this Lotus, from any room, for dedupe
        self.local = None      # this room's own request held for a better-heard copy (dedupe), and its hold's end
        self.guests = {}       # person id: name, in this room through its code and not a teammate (docs/room.md, "Joining a room")
        self.inside = {}       # person id: name, everyone in this room through its code, teammates too (here)
        self.asked = []        # entries for this machine's own Lotus whoever's they are: they called it by name, or went on with its person's exchange
        self.exchange = None, 0.0   # the conversation its person was last talking to it in, and when
        self.gone = {}         # person id: when they said goodbye on a line no voiceprint named, most likely theirs
        self.hailed = self.waits = False   # its own person's request called it by name; "One moment" for it is on its way (own_wait)
        self.code = None       # this room's code, as the relay last gave it
        self.code_asked = None # a future for the code, while the relay is asked
        self.joined = []       # (name, the relay's jam_in) waiting to be announced together (JOIN_GROUP_S)
        self.voices = {}       # (conversation, guest label): when its first line came, for the offer
        self.offered = (None, 0.0)   # the conversation the code was last offered in, and when

    def keep_out(self):
        """logs/owed-away.json: what other rooms owe for this Lotus, and what it has for home that hasn't gone with a turn yet, so a
        restart loses neither (restore). `me`: whose they are, as a machine can be paired again, to someone else."""
        here = {p[1] for p in self.room.pending}
        kept = [[*k, host, t] for k, (host, t) in self.out.items()] + [[*k, host, t] for k, (note, host, t) in self.given.items() if note in here]
        if kept == self.kept: return
        self.kept = kept
        with contextlib.suppress(OSError):
            p = os.path.join(self.room.logs, "owed-away.json")
            with open(p + ".tmp", "w") as f: json.dump({"me": self.me, "out": kept}, f)
            os.replace(p + ".tmp", p)

    async def restore(self):
        """This Lotus restarted (Room.__init__, before its link is up): what other rooms owed for it, they may have said or not, and
        say so once they're linked (Visit.tell). Not a day later, and never another person's."""
        try:
            with open(os.path.join(self.room.logs, "owed-away.json")) as f: was = json.load(f)
            left = [(str(p), str(text), str(host), float(t)) for p, text, host, t in was["out"]] if was["me"] == self.me else []
        except (OSError, ValueError, TypeError, KeyError): left = []
        for person, text, host, t in left:
            if time.time() - t < OUT_S: Away(self, "", host, person).give_back(text, t=t)
        self.kept = None; self.keep_out()

    @functools.cached_property
    def judging(self): return Judging(self)

    def as_now(self, lines, v=None):
        """Lines of the notebook (Heard) with everyone by the name they have now, whatever a line had when it was
        written, and whose each name in them is: {name: person id, or None for a voice nobody here knows}. No two people in
        them have the same one. `v`: whose Lotus they're for."""
        import listener
        now = {self.me: self.name, **({v.pid: v.name} if v else {}), **{p: n for n, p in listener.people() if p}}
        pid = {n: p for p, n in now.items()}   # for an entry from before they kept whose the names are: whose it is now
        whose = {now[self.me]: self.me, **({now[v.pid]: v.pid} if v else {})}
        def shown(n, p):
            if not n or not p and re.fullmatch(r"Guest \d+", n): return n
            n = now.get(p, n)
            while whose.get(n, p) != p or p not in now and n in pid: n += " (guest)"   # someone else has the name now
            whose[n] = p
            return n
        out = []
        for line in lines:
            x, by = getattr(line, "names", {}), getattr(line, "by", "")
            for n, p in pid.items():
                if by and swap(line, {n: ""}, True) != line: shown(n, p)   # named in what Lotus said
            out.append(rename(line, {x["who"]: shown(x["who"], x["pid"] if "among" in x or x.get("pid") else pid.get(x["who"]))} if x.get("who") else {},
                              {n: shown(n, p) for n, p in (x.get("among") or {}).items()}))
        return out, whose

    def for_them(self, v, lines):
        """The notebook's `lines` as they go to v's Lotus, and whose the names in them are: {name: person_key, or "" for a
        voice nobody here knows}, the host's first."""
        lines, whose = self.as_now(lines, v)
        return lines, {n: person_key(v.id, p) if p else "" for n, p in whose.items()}

    def author(self, person):
        """What their own Lotus's entries in the notebook have as `by`."""
        return MINE if person == self.me else person

    def open_day(self, day):
        """The day's notebook. A request still owed an answer goes into a new day."""
        old = self.notebook
        if old and old.day == day: return   # a new session, the same day
        if not old:   # it was once kept on disk
            for p in glob.glob(os.path.join(self.room.logs, "notebook-*.jsonl")):
                with contextlib.suppress(OSError): os.remove(p)
        self.notebook, self.yesterday, moved = Notebook(day), old, {}
        def move(e):   # without its line: that's kept, or not, and handed out as yesterday's
            if id(e) not in moved: moved[id(e)] = self.notebook.add(**{**{k: x for k, x in e.items() if k not in ("seq", "bye")}, "line": None})
            return moved[id(e)]
        for v in self.links.values():
            v.requests = [move(e) for e in v.requests] if v.out or v.asked.get("again") else []   # it may have to be sent again
            v.unread, v.carried, v.first = [e["seq"] for e in v.requests], [], len(self.notebook.entries)
            v.left, v.answered = [], []   # the new day's session was told nothing
            if v.unread: self.notebook.mark(v.pid, v.unread)
            if v.wake: v.asked["lines"] = [move(e) for e in v.asked["lines"]]
        for v in self.links.values(): v.sent_seq = len(self.notebook.entries)
        if old and self.room.wake:   # this machine's own person's words to it, not yet sent
            had = old.sent.get(self.me, ())
            self.asked = [move(e) for e in old.entries[-HELD:] if among(e, self.asked) or e["whose"] == self.me and not e["by"] and e["seq"] not in had]

    def forget(self):
        """What was said while this machine's person was out is in memory for a day, no longer, as the privacy page promises
        (Room.watch_turn calls this all the time). The new day's notebook opens though nobody speaks, and yesterday's goes, with the
        doubts about it, once nothing can come of it any more: no conversation is on, being judged or on its way to the friends in it."""
        import listener
        r, j = self.room, self.judging
        if r.conv is not None or r.wake or self.handing or j.running or time.time() - self.ended < FORGET_S: return
        if any(v.wake or v.out for v in self.links.values()): return
        if self.shared:   # a teammate may have kept one of them: while its words are here, it can be taken back (ask_team)
            self.sharing()
            self.unkept = self.kept_at < self.team_at and (self.unkept or time.time())
            if self.unkept and time.time() - self.unkept < KEPT_S: return
        if self.notebook and self.notebook.day != listener.day():
            self.open_day(listener.day())
            r.answered(); r.recent.clear()   # the lines it has for turn-taking and the gate
        if self.yesterday:
            j.doubts = [d for d in j.doubts if d.book is not self.yesterday]
            self.yesterday = None
            today = {e["conv"] for e in self.notebook.entries} if self.notebook else ()   # nor do its words stay for these
            for held in (self.shared, self.unsure):
                for c in [c for c in held if c not in today]: del held[c]

    def person(self, pid):
        """Whose a line is, by the person id its voiceprint match gave. Someone who comes through the room's code only while they're in."""
        import listener
        return None if pid in listener.guest_ids() and pid not in self.guests else pid or None

    def name_of(self, pid, name):
        """What this room calls someone now; `name`, if it doesn't know."""
        import listener
        return {**{p: n for n, p in listener.people() if p}, **self.guest_names()}.get(pid) or name

    def note(self, text, by="", who=None, **kw):
        """An entry for the notebook: a line heard, or what the Lotus `by` said or did, its own person's."""
        if not self.notebook: return None
        import listener
        v = self.links.get(by)   # "Lotus (for Ben): ...", "[Ben's Lotus] ..."
        names = {"who": v.name, "pid": by} if v else {"who": listener.owner(), "pid": self.me} if by == MINE else None
        whose = self.me if by == MINE else None if by == CODE else by or None
        return self.notebook.add(text, by, who, **{"whose": whose, "conv": self.room.conv, "names": names, **kw})

    def hear(self, lines):
        """Lines heard, for the notebook, now that Lotus is listening to their conversation (Room.on_line); the last one's
        entry. Each began when the ears say, or when the Room had it at the latest ("at"), and is whose the voiceprint match says
        ("pid"), whatever they're called, or this machine's own person's if it counts as that ("own", Team.own)."""
        import listener, speaker
        for ln in lines:
            known, g = speaker.voice_key(ln), ln.get("guest")
            given = g if g and not known and not speaker.LABEL.fullmatch(g.lower()) else None
            e = self.note(listener.heard(ln), who=ln["who"] or known, conv=ln["conv"], at=ln["at"], given=given, line=None if ln.get("muted") else ln,   # heard in a paused call: nobody keeps it
                          whose=self.me if ln.get("own") else self.person(ln.get("pid")), names=ln.get("names") or names_in(ln))
        if e and e["whose"] == self.me:
            if presence.goodbye(e): self.exchange = None, 0.0   # what's said next isn't them going on
            self.keep(e["conv"], self.notebook)
        if e: self.judging.heard(e)
        return e

    def said_goodbye(self, book, e, yes):
        """A model says whether this line was a goodbye (Room.ask_leaving). If it was and they're back already, what came between is
        judged after all. If it wasn't, though the pattern says so, that only counts while they haven't spoken again: come late, the
        pattern stands."""
        i = book.entries.index(e)
        if not yes and any(x["whose"] == e["whose"] and x["kind"] == presence.LINE for x in book.entries[i + 1:]): return
        e["bye"] = yes
        if not yes: return self.keep(e["conv"], book) if e["whose"] == self.me else None
        if e["whose"] == self.me: self.exchange = None, 0.0
        for s in [s for s in presence.stretches(book, e["whose"], e["conv"]) if s.mark >= i and s.back is not None and not s.sure]:
            if book is self.notebook and book.entries[s.back]["kind"] == presence.LINE: self.judging.heard(book.entries[s.back])
        if e["conv"] in self.handed and e["whose"] != self.me: self.hand_out(e["conv"], [e["whose"]])   # they were sent more

    def own(self, ln, solo):
        """Whether a line counts as this machine's own person's: named as theirs; said alone with their own phone or browser
        (Room.solo); or no voiceprint here is theirs yet and none named the line: then any such voice may be theirs, one told apart
        as a guest's ("Guest 1") too, which theirs always is until they record it. Alone with their phone, a voice nobody is named for
        isn't theirs while their goodbye holds (presence.stretches, as in lately): they may have left it with someone."""
        import speaker
        if solo and not speaker.voice_key(ln) and self.me in self.voices_here() and self.notebook:
            if any(s.bye for s in presence.stretches(self.notebook, self.me, ln["conv"])[-1:]): return False
        if solo or speaker.voice_key(ln): return solo or self.person(ln.get("pid")) == self.me
        return self.me not in self.voices_here()

    def lately(self, person, conv, at):
        """Where in the notebook a voiceprint last named them in this conversation, if that was at most NEAR_S before `at` and they
        haven't said goodbye or left since; else None. Always from a named line: one that's only likely theirs, or goes on with their
        exchange, mustn't keep them here, or someone who sounds like them could, a line at a time, long after they'd gone."""
        if not self.notebook or not (ss := presence.stretches(self.notebook, person, conv)): return None
        s, m = ss[-1], self.notebook.entries[ss[-1].mark]
        ok = m["kind"] == presence.LINE and 0 <= at - m["at"] <= presence.NEAR_S and not s.bye and self.gone.get(person, 0) < m["at"]
        return s.mark if ok else None

    def here(self, now):
        """Who is in the room with this machine's person, for their own page: {"people": [{"name", "at", "code"}], "alone"}. Someone in
        through the code, until they leave ("at": when they joined, if it's known), and whoever a voiceprint named lately. `alone`: only its
        own person was, so a room where nobody has spoken, or a voice it doesn't know has (Room.others_at), is neither. Without a voiceprint
        of theirs every voice counts as its person's (own), so it can't tell."""
        import listener
        es = self.notebook.entries if self.notebook else []
        came, left = ({e["whose"]: e["at"] for e in es if e["kind"] == k} for k in (presence.CAME, presence.LEFT))
        near = {e["whose"] for e in es if e["kind"] == presence.LINE and 0 <= now - e["at"] <= presence.NEAR_S}   # lately reads the whole day: only for these
        out = [{"name": self.name_of(p, n), "at": came.get(p, 0), "code": True} for p, n in self.inside.items()]
        for n, p in listener.people():
            if p not in near or p == self.me or p in self.inside or (i := self.lately(p, None, now)) is None: continue
            if left.get(p, 0) >= es[i]["at"]: continue   # between conversations, which lately doesn't see
            out.append({"name": n, "at": es[i]["at"], "code": False})
        alone = (not out and self.me in near and self.me in self.voices_here() and self.lately(self.me, None, now) is not None
                 and now - self.room.others_at > presence.NEAR_S)
        return {"people": out, "alone": alone}

    def likely(self, ln, entry):
        """The person a line no voiceprint named is most likely from (speaker.likely), if they were lately here; else None."""
        import speaker
        person = entry and not entry["whose"] and self.person(speaker.likely(ln))
        return person if person and self.lately(person, entry["conv"], entry["at"]) is not None else None

    def request(self, person, entry):
        """A request most likely theirs: they get it, and what was said since they were last named. It isn't a mark (presence.py)."""
        i, es = self.lately(person, entry["conv"], entry["at"]), self.notebook.entries
        self.notebook.vouch(person, [e["seq"] for e in es[i:] if e["conv"] == entry["conv"] and e["seq"] <= entry["seq"] and e["at"] >= es[i]["at"]])
        if presence.goodbye(entry): self.gone[person] = entry["at"]
        if person == self.me: self.keep(entry["conv"], self.notebook)

    def reaches(self, ln, entry, called, enrolled, likely=None):
        """Whether a line that woke this machine's own Lotus may reach it: its person's own, or most `likely` theirs (with what's in
        their view); or alone, with nothing around it, one that `called` it, or that no voiceprint named and goes on with
        its person's exchange, while they were lately here."""
        import speaker
        if entry is None: return True
        mine = self.me in (entry["whose"], likely)
        conv, at = self.exchange
        goes_on = (not speaker.voice_key(ln) and (not ln.get("guest") or enrolled < 3) and conv == ln["conv"] and time.time() - max(at, self.room.gate_at) <= 60
                   and (self.me not in self.voices_here() or self.lately(self.me, conv, entry["at"]) is not None))
        if not mine and not called and not goes_on: return False
        self.exchange = (ln["conv"] if (mine or goes_on) and not presence.goodbye(entry) else None), time.time()
        if not mine:
            self.asked.append(entry); self.keep(ln["conv"], self.notebook, entry)
            if goes_on: self.judging.heard(entry, self.me, self.name)
        return True

    def voices_here(self):
        """The person ids with a voiceprint in this room."""
        import listener
        return [p for _, p in listener.people()]

    def own_turn(self, pending):
        """(What this machine's own Lotus is sent, whether any of it was said in the room): the room through its person's view,
        with the notes waiting for it (`pending`; its heard lines are only there for turn-taking) before or after."""
        lines, seqs = self.notebook.unsent(self.me, self.asked, cap=float("inf"), by=MINE)
        if seqs: self.notebook.mark(self.me, seqs)
        self.asked, self.hailed = [], False
        lines, _ = self.as_now(lines)
        self.judging.noted.pop(self.me, None)   # a turn of its own that isn't read comes back as text (Session.give_back)
        last = max((i + 1 for i, (_, t) in enumerate(pending) if isinstance(t, Heard)), default=0)
        notes = lambda items: [t for _, t in items if not isinstance(t, Heard)]
        return "\n".join([*notes(pending[:last]), *self.judging.notes(self.me), *self.leave_to(), *lines, *notes(pending[last:])]), bool(seqs)

    def leave_to(self):
        """For this machine's own Lotus, before the lines of its turn (its person's request stays last): the requests a friend's Lotus is
        on, of those its person was there for, each once. It has the lines at once but the answer only when that has been said, so
        whatever woke it in between (a finished job) showed it a question nobody seemed to have answered, and both answered."""
        on, out = [(w, es) for w in self.links.values() if (es := self.on(w))], []
        there = presence.view(self.notebook, self.me) if on else ()
        for w, es in on:
            new = [e for e in es if among(e, there) and not among(e, w.left)]
            if not new: continue
            w.left = [*w.left, *new]
            out.append(f"[automated] {w.name}'s own Lotus is on what was said to Lotus at {self.times(new)}, and is answering it or about to. Don't answer "
                       f"that, or the questions before it that it's about: the room would hear two answers. Say only what's yours to say, such as a "
                       f"finished job's news. If {self.name} asks you the same, answer. If it ends up saying nothing, you're told.")
        return out

    def hand_back(self, v):
        """v's Lotus may be through with some of what this machine's own was told to leave to it. What nobody heard an answer to, its own is
        told of, now: it has had those lines, and would never look at them again. Not while v's has a turn, which may answer them yet.
        Only what its person was there for, as it's known now, in the conversation still going on, and not from before it last went
        off the record."""
        if v.out or v.wake or not v.left: return
        on, r = self.on(v), self.room
        done, v.left = [e for e in v.left if not among(e, on)], [e for e in v.left if among(e, on)]
        if not done or r.silenced() or r.conv is None: return
        there = presence.view(self.notebook, self.me, r.conv)
        es = [e for e in done if among(e, there) and not among(e, v.answered) and e["at"] >= r.hushed]
        if not es: return
        r.pending.append((None, f"[automated] {v.name}'s own Lotus is through with what was said at {self.times(es)}, and nobody heard an answer from it. "
                                "It's no longer left to it: judge those lines as you would any others here. If one was for you, or still wants an "
                                "answer you can give, answer it now. If it was only talk, say nothing."))
        r.wake = True; r.later(r.flush)

    @staticmethod
    def times(es): return " and ".join(dict.fromkeys(e["text"][:8] for e in es))

    def next_lines(self):
        """What its next turn will bring from the notebook, for a hand-over to leave out (Session.catch_up)."""
        return self.notebook.unsent(self.me, self.asked, cap=float("inf"), by=MINE)[0] if self.notebook else []

    def keep(self, conv, book, *more):
        """The lines of a conversation that are this machine's person's to have by now, and `more` their Lotus is sent alone, are
        printed and written to its disk (Room.keep), each once. Nobody's words are before that, nor what's heard in a paused call."""
        for e in sorted([*presence.view(book, self.me, conv), *more], key=lambda e: e["seq"]):
            if e["line"] and e["seq"] not in book.kept: book.kept.add(e["seq"]); self.room.keep(e["line"])

    async def over_for_owner(self, conv):
        """A conversation is over, and this machine's person had a part in it: False if not, and their Lotus doesn't hear of it.
        What came after their last words is judged first, so it goes with the news (Room.on_end). The friends who were in it are
        sent their parts once theirs is."""
        self.ended = time.time()
        self.judging.ended(conv)
        self.room.later(self.friends_parts, conv)
        if not self.part(self.me, conv): return False
        await self.judging.settled(self.me, conv)
        return True

    def part(self, person, conv):
        """The entries of a conversation they were there for, oldest first."""
        return [e for book in (self.yesterday, self.notebook) if book for e in presence.view(book, person, conv)]

    def heard_in(self, book, conv):
        """Who may have been in a conversation, and their name in it: a voice named in it, or someone in by the room's code."""
        return {e["whose"]: e["who"] for e in (book.entries if book else ()) if e["conv"] in (conv, None) and e["kind"] in (presence.LINE, presence.CAME) and e["whose"]}

    async def friends_parts(self, conv):
        people = {p for book in (self.yesterday, self.notebook) for p in self.heard_in(book, conv)} - {self.me}
        self.handing += 1
        try:
            for person in sorted(people): await self.judging.settled(person, conv)
            self.handed.append(conv)
            self.hand_out(conv, sorted(people))
        finally: self.handing -= 1; self.ended = time.time()
        self.room.later(self.share_work, conv)

    def sharing(self):
        """{person id: since when} of the team this machine's person shares with, as Lotus ID last said, {} without one or nobody else in it.
        It asks again in the background, TEAM_S apart. What is shared goes by a fresh answer (share_work); this is for what Lotus says."""
        if not teamshare.on(): return {}
        if time.time() - self.team_at > TEAM_S: self.team_at = time.time(); self.room.later(self.ask_team)
        return self.team_now if len(self.team_now) > 1 and self.me in self.team_now else {}

    async def ask_team(self):
        import attendees
        self.team_now = await asyncio.to_thread(attendees.team)
        if self.shared: await self.ask_kept()

    async def ask_kept(self):
        """Lotus ID's answer about what was kept from the team (attendees.kept_talks), None without one. What went to the team and is in it is
        taken back, whatever the question was for: a teammate's Lotus heard it too, and was asked to keep it."""
        import attendees
        asked = time.time()
        if (kept := await asyncio.to_thread(attendees.kept_talks)) is None: return None
        for conv in [c for c in self.shared if self.kept_by(c, kept)]: self.between_us[conv] = True; self.take_back(conv)
        self.kept_at = max(self.kept_at, asked)   # not when it came: one kept meanwhile may not be in it
        return kept

    async def joined_by(self, at):
        """The team's members, asked now, who were in it at that time: nothing from before they joined, and who left and came back begins again."""
        import attendees
        return {p for p, since in (await asyncio.to_thread(attendees.team)).items() if since <= at}

    def kept_by(self, conv, kept):
        """Whether this conversation is one of `kept` (attendees.kept_talks): at the same time, with someone who was in it."""
        es = self.entries_of(conv)
        who = voices(es)
        return bool(es) and any(a <= es[-1]["at"] and es[0]["at"] <= z and people & who for people, a, z in kept)

    async def tell_kept(self, es):
        """The team's other Lotuses keep it too, one that heard it as well: through Lotus ID, tried for an hour."""
        import attendees
        who = voices(es)
        for wait in (0, 10, 60, 600, 3000):
            await asyncio.sleep(wait)
            if await asyncio.to_thread(attendees.keep_talk, who, es[0]["at"], es[-1]["at"]): return
        self.room.event("team_keep", failed=True)

    def members_in(self, es, team):
        """Entries as a model reads them, and {name: person id} of the team's members by the names they have there."""
        lines, whose = self.as_now([by_voice(e) for e in es])
        names = {n: p for n, p in whose.items() if p in team}
        names.update({n: p for p in set(team) - set(names.values()) if (n := self.name_of(p, None)) and n not in whose})
        return lines, names

    def entries_of(self, conv):
        """A conversation's words in the order they were said. They're written down in another: what came before Lotus's notice can be later."""
        return sorted((e for b in (self.yesterday, self.notebook) if b for e in b.entries
                       if e["conv"] == conv and (e["kind"] == SAID or e["kind"] == presence.LINE and e["line"])), key=lambda e: e["at"])

    async def someone_else(self, conv):
        """Whether a model is sure that someone outside the team is in the conversation going on (notice.Notice.look)."""
        es = self.entries_of(conv)[-teamshare.LIVE_LINES:]
        if not voices(es) & self.team_now.keys(): return False   # no member is here: nothing would be shared
        lines, names = self.members_in(es, self.team_now)
        try: yes = teamshare.someone_else(await self.ask_work(teamshare.question(list(names), lines), teamshare.LIVE, teamshare.LIVE_TIMEOUT_S))
        except Exception as e: self.room.event("team_look", why=type(e).__name__); return False
        self.room.event("team_look", someone_else=yes)
        return yes

    async def share_work(self, conv):
        """What two or more members of this machine's person's team said about work, or one with someone else who was told
        (notice.TEAM_WORDS), to the members who weren't there (teamshare.py), an hour after it was over
        (send_work). Only what was heard: Lotus's own words can be from someone's email. It waits in memory, as the notebook does, and
        whatever goes wrong, or a restart, or the notebook's day being over first, leaves it unshared."""
        import attendees, notice
        if not teamshare.on(): return
        es = self.entries_of(conv)
        if conv in self.between_us: return await self.tell_kept(es)   # it went on after they asked: kept to its end
        books = [b for b in (self.yesterday, self.notebook) if b and any(e["conv"] == conv for e in b.entries)]
        # the last notice, which teamshare's "late" counts from: it's said again because someone came who hadn't heard the one before
        told = next((i for i in reversed(range(len(es))) if es[i]["kind"] == SAID and es[i]["by"] == CODE and es[i]["text"].endswith((notice.TEAM_WORDS, notice.WORDS))), None)
        if told is not None and not es[told]["text"].endswith(notice.TEAM_WORDS): told = None
        least = 2 if told is None else 1
        heard = voices(es)
        if len(heard) < least: return
        team = await self.joined_by(es[0]["at"])
        if self.me not in team or len(team) < 2 or len(heard & team) < least: return
        lines, names = self.members_in(es, team)
        try: r = teamshare.reading(await self.ask_work(teamshare.question(list(names), lines, await self.planned(es))), lines, names)
        except Exception as e: return self.room.event("team_share", do="failed", why=type(e).__name__)   # only its type: its message may quote the words
        do, which = teamshare.decide(r, told)
        if r.outsider != "yes": least = 2
        work = [es[i] for i in which if es[i]["kind"] == presence.LINE]
        there = {names[n] for n in r.members} & heard
        if do != teamshare.KEEP and (not work or len(there) < least): do = teamshare.KEEP
        self.room.event("team_share", do=do, lines=len(work), of=len(es))
        if do == teamshare.SHARE: await self.send_work(conv, books, team, there, least, work)
        elif do == teamshare.ASK and self.me in there and conv not in self.between_us:   # only of a conversation they were in: it's theirs to say, and to know of
            self.unsure[conv] = conv, books, team, there, least, work
            with_, (a, z) = " and ".join(sorted(n for n, p in names.items() if p in there - {self.me})), span(es)
            self.room.pending.append((None, UNSURE.format(me=self.name, others=with_, a=a, z=z)))

    async def planned(self, es):
        """What the owner's calendar had then: evidence only, so without it the words are read alone."""
        import attendees
        try: return await asyncio.to_thread(attendees.around, es[0]["at"], es[-1]["at"])
        except Exception as e: self.room.event("team_calendar", why=type(e).__name__); return []

    async def send_work(self, conv, books, team, there, least, work):
        """Those lines to the team's members who weren't there, an hour from now, unless someone who was there stops it (keep_between)."""
        import attendees
        gone = lambda: conv in self.between_us or any(b is not self.yesterday and b is not self.notebook for b in books)
        keep_awake(self.room.logs, teamshare.HOLD_S + AWAKE_S)
        end = time.time() + teamshare.HOLD_S   # by the clock: a suspended machine's timers stop
        while not gone() and (left := end - time.time()) > 0: await asyncio.sleep(min(left, 30))
        if gone(): return
        now = await self.joined_by(self.entries_of(conv)[0]["at"])
        kept = await self.ask_kept()
        if kept is None or self.kept_by(conv, kept): return self.room.event("team_share", do="kept", answered=kept is not None)
        if gone() or self.me not in now or len(there & now) < least: return
        own = not {id(e) for e in work} <= {id(e) for e in self.part(self.me, conv)}
        self.shared[conv] = team & now, work, own
        self.hand_out(conv, sorted((team & now) - {self.me}))
        if own: await asyncio.to_thread(attendees.save_own, conv, self.said_in(work))
        if own and conv in self.between_us: await asyncio.to_thread(attendees.save_own, conv, [])   # asked for while it was being saved

    def talk_at(self, person, at=None, among=None):
        """The entries of the conversation meant: the one going on, or else the last; with `at` ("14:05"), the one around then. Of those
        `person` spoke in, or any for a voice nobody knows. None: there's none in memory (a day, or since a restart)."""
        talks = {}
        for b in (self.yesterday, self.notebook):
            for e in b.entries if b else ():
                if e["conv"] and e["kind"] == presence.LINE and (among is None or e["conv"] in among): talks.setdefault(e["conv"], []).append(e)
        talks = [es for es in talks.values() if not person or any(e["whose"] == person for e in es)]
        if not talks: return None
        if not at: return talks[-1]
        now = datetime.datetime.now(); t = datetime.datetime.combine(now.date(), datetime.datetime.strptime(str(at).strip(), "%H:%M").time())
        t = (t - datetime.timedelta(days=t > now)).timestamp()
        off = lambda es: max(es[0]["at"] - 60 - t, t - es[-1]["at"], 0)   # its own minute counts
        best = min(reversed(talks), key=off)
        return best if off(best) <= AROUND_S else None

    def keep_between(self, person, at=None):
        """Someone who was there keeps a conversation (talk_at) from the team: not shared yet, it won't be; shared, their teammates' Lotuses are
        told to drop it. What's said back says which conversation it was, so that a wrong one is noticed."""
        if not teamshare.on(): return "Nothing said here goes to a team."
        try: es = self.talk_at(person, at)
        except ValueError: return "Not done: give the time as HH:MM, such as 14:05."
        if not es: return "Not done: there's no conversation of theirs around then that you still have. Ask when it was. From another day, or before a restart, it can't be taken back here: say so."
        conv, (a, z) = es[0]["conv"], span(es)
        self.between_us[conv] = True; self.unsure.pop(conv, None)
        while len(self.between_us) > 200: self.between_us.pop(next(iter(self.between_us)))
        self.room.event("team_keep", conv=conv, shared=conv in self.shared)
        self.room.later(self.tell_kept, es)
        if conv not in self.shared: return f"Done: the conversation from {a} to {z} doesn't go to the team, all of it." + ("" if self.sharing() else " (There's no team here that would get it.)")
        self.take_back(conv)
        return f"Done: the conversation from {a} to {z} had gone to the team, and is being taken back. Someone may have asked their Lotus about it already."

    def take_back(self, conv):
        import attendees
        team, _, own = self.shared.pop(conv)
        self.hand_out(conv, sorted(team - {self.me}))   # each has their own part again, or nothing
        if own: self.room.later(asyncio.to_thread, attendees.save_own, conv, [])

    def nobody_else(self, at=None):
        """This machine's person says nobody else was in a conversation a model wasn't sure of (UNSURE): it goes after all."""
        try: es = self.talk_at(self.me, at, among=self.unsure)
        except ValueError: return "Not done: give the time as HH:MM, such as 14:05."
        if not es: return "Not done: you weren't asked about a conversation around then. What goes to the team is never decided by someone asking for it."
        self.room.later(self.send_work, *self.unsure.pop(es[0]["conv"]))
        return "Done: the work parts go to the team in about an hour, unless someone who was there stops it."

    async def ask_work(self, text, instructions=None, timeout=None):
        import judge, listener
        if len(text) > teamshare.MAX_CHARS: raise ValueError
        return await judge.ask(text, listener.BRAIN, None, timeout or teamshare.TIMEOUT_S, instructions or teamshare.INSTRUCTIONS)

    def hand_out(self, conv, people):
        """Each of these people's whole part of a conversation, to their own Lotus (attendees.send): the words said, theirs and
        others', and Lotus's. No jobs, nor what's heard in a paused call, which nobody keeps. Someone sent words that aren't
        theirs any more has it all taken back first ([]): a shorter part alone could leave the longer one in place."""
        import attendees
        had, given = self.parts.setdefault(conv, {}), {}   # given: the part they were there for, of those with lines of their team's too
        for c in [c for c in self.parts if c not in self.shared][:-50]: del self.parts[c]   # a shared one may still be taken back
        back, parts, (team, work, _) = {}, {}, self.shared.get(conv, ((), (), False))
        for p in people:
            es = [e for e in self.part(p, conv) if e["kind"] == SAID or e["line"]]
            own = {id(e) for e in es}
            if p in team and (more := [e for e in work if id(e) not in own]): given[p] = self.said_in(es); es = sorted([*es, *more], key=lambda e: (e["at"], e["seq"]))
            seqs, before = [(e["at"], e["seq"]) for e in es], had.get(p, [])
            if seqs == before: continue
            if not set(before) <= set(seqs): back[p] = []
            if es: parts[p] = self.said_in(es)
            had[p] = seqs
        if back: attendees.send(conv, back)
        if own := {p: x for p, x in parts.items() if p not in given}: attendees.send(conv, own)
        if more := {p: x for p, x in parts.items() if p in given}: attendees.send(conv, more, team=True, own=given)

    def said_in(self, es):
        """Entries as a copy has them, everyone by the name they have now."""
        lines, _ = self.as_now([plain(Heard.of(e)) for e in es])
        def one(e, l):
            m = LINE.match(l)
            if ln := e["line"]: return {"t": ln["t"], "who": m[2] if m else "Unknown", "text": ln["text"]}
            return {"t": datetime.datetime.fromtimestamp(e["at"]).isoformat(timespec="seconds"), "who": "Lotus", "text": e["text"].split(": ", 1)[-1]}
        return [one(e, l) for e, l in zip(es, lines)]

    async def own_wait(self):
        """This machine's own person's request waits for the judge: said if they called Lotus, or are answering it (wait_line)."""
        await asyncio.sleep(JUDGE_SAY_S)
        self.waits = False
        if not (self.room.wake and self.judging.waiting(self.me, again=not self.hailed)): return
        text = "One moment."
        self.room.voiced.append((time.time(), text))   # Room.echo
        if await self.room.speak(self.room.whole(text), gate=False) == "said": self.room.spoke(text, by=CODE, whose=self.me)   # their request, still waiting, doesn't hold it

    def said_since(self, v):
        """What `v`'s person has said since their Lotus's turn went: by their voice, or in a line that's owed to it. Only that holds
        its answer back (Room.clear), and "Never mind, Lotus" from someone who has asked it nothing themselves since. Anyone else may
        be talking to their own Lotus, and its answer once never came for that."""
        entries, owed = self.notebook.entries if self.notebook else [], {e["seq"] for e in v.asked.get("lines", ())}
        lines = [e for e in entries if e["kind"] == presence.LINE and e["seq"] >= min(owed, default=0)]
        def about(e):
            if e["whose"] == v.pid or e["seq"] in owed: return True
            said = presence.words(e)
            return bool(DROP.search(said) and presence.TO_LOTUS.search(said)) and not any(
                x["seq"] < e["seq"] and (x["whose"] or x["who"]) == (e["whose"] or e["who"]) and presence.TO_LOTUS.search(presence.words(x)) for x in lines)
        return [e for e in entries[v.sent_seq:] if e["kind"] == presence.LINE and about(e)]

    # Routing ---------------------------------------------------------------------------------------------------------

    def recognised(self, name, pid, people):
        """A teammate's voice in this room (`pid`, from the voiceprint match; `people`: {name: person id} of those whose own
        Lotus answers them here): their own Lotus is linked now, so it's awake when they ask."""
        if not pid or pid == self.me or pid not in people.values(): return
        v = self.links.get(pid)
        if v is None: v = self.links[pid] = Visit(self, name, pid)
        v.name = name   # what they're called now
        v.heard()

    def in_team(self, conv):
        return any(p in self.links for p, _ in self.room.speakers.get(conv, {}))

    def route(self, ln, enrolled, likely=None, called=True, at=None):
        """Whose Lotus a line for Lotus goes to: a Visit (a teammate's own), "listen" (a guest's, with LOTUS_GUESTS=listen:
        nobody's), or None (this machine's own). A line no voiceprint named isn't a guest: short lines mostly go unnamed,
        so it goes to the Lotus of whoever it's most `likely` from, or else whoever's this conversation was just talking to; unless
        it `called` Lotus, only while they were lately here (`at`: when it began). A guest is a voice speaker.Guests told
        apart with three or more people enrolled (below that, its labels may be a missed partner: listener.small_room)."""
        import speaker
        conv = ln["conv"]
        if speaker.voice_key(ln): to = self.links.get(ln.get("pid"))
        elif likely: to = self.links.get(likely)
        elif ln.get("guest") and enrolled >= 3: return "listen" if GUESTS == "listen" else None
        else:
            to = self.asked_by.get(conv)
            if to and not called and self.lately(to.pid, conv, at) is None: return None
        self.asked_by[conv] = to
        while len(self.asked_by) > 50: self.asked_by.pop(next(iter(self.asked_by)))
        return to

    def owe(self, v, ln, entry=None, called=False):
        """A request for a teammate's Lotus, from line ln (its entry in the notebook, which goes with the turn whoever's it is).
        `called`: they said Lotus's name just before it."""
        import listener, speaker
        if not v.wake: v.asked = {"end": self.room.heard_t.get("end") or time.time(), "text": ln["text"], "top": ln.get("top") or 0, "lines": []}
        if entry: v.asked["lines"].append(entry)
        if entry and not entry["whose"] and not listener.BARE.fullmatch(ln["text"]):   # its name alone may be anyone's: the request tells (Room.route)
            self.judging.heard(entry, v.pid, v.name)
        v.asked["named"] = bool(speaker.voice_key(ln))   # the latest line: named by the voiceprints, or one that followed the exchange
        v.conv = ln["conv"]
        v.wake, v.called = True, v.called or called or bool(presence.TO_LOTUS.search(ln["text"]))

    def turn(self, v):
        """A request owed to a teammate's Lotus (Room.flush, under its lock): what they were there for since its last turn, then
        the request, as one message (Notebook.unsent). Not linked yet: a canned "One moment" if it isn't up in HOLD_S, and the turn goes when
        it is. Unreachable: the room says so, with no model involved. Either way, as far as this room's own Lotus goes,
        the lines so far are answered: it reads them as context with its next turn, and they hold up nobody's reply. Not while
        it's owed a turn itself: they go with that, and one of them is the request."""
        import listener
        now = listener.names_now()
        for w in self.links.values(): w.name = now.get(w.pid, w.name)   # a sync may have changed what they're called since they spoke
        if not self.room.wake: self.room.answered()
        if v.state == "down": v.open()
        if v.state == "gone":   # said only to someone who called Lotus by name: no model judged the rest
            if v.called: self.room.event("visit_unreachable", person=v.name); self.canned(f"{self.hail(v)}I can't reach your Lotus right now.", v)
            return v.reset()
        if v.state != "up":
            if not v.held: v.held, v.asked["state"] = True, v.state; self.room.later(self.hold_line, v)
            return
        if self.judging.waiting(v.pid):   # flushed again once it's settled, or late (Judging)
            if not v.asked.get("waits"): v.asked["waits"] = True; self.room.later(self.wait_line, v, v.asked)
            return self.room.lights(addressed=True)
        a = v.asked; a["called"] = v.called; v.wake = v.held = v.called = False
        whose = a.get("named", True) and v.told != v.conv   # never of a line that may be a guest's
        if whose or v.telling != v.conv: v.telling = v.conv if whose else None
        a.setdefault("state", "up")
        lines = self.carry(v, a.get("lines", ()), a.get("again", False)) if self.notebook else []
        # sent again: what it answered the first time isn't said as well as what it answers now
        had = [o for o in self.room.owed if o.by is v and o.t >= a.get("sent", 0)] if a.get("again") else []
        if had: self.room.unowe(lambda o: o in had)
        a["sent"], v.out = time.time(), v.out + 1
        v.turned = a["sent"]
        v.sent_seq = len(self.notebook.entries) if self.notebook else 0
        lines, names = self.for_them(v, lines)
        host, busy = next(iter(names)), self.busy(v)
        for w in busy: names.setdefault(w.name, person_key(v.id, w.pid))
        called, busy = a["called"], [w.name for w in busy]
        head = turn_header(host, v.name, self.device, a.get("named", True), whose, called=called, names=names, busy=busy)
        if a.get("again"): head += ("\n[automated] The link dropped before this was answered, so you may have had it already. Answer it now, "
                                    "but if you did or started what it asks, don't do that again: say how it went.")
        if had: head += (" Nobody has heard what you'd answered, and it won't be said now unless you say it: "
                         + "; ".join(f'"{" ".join(o.text.split())}"' for o in had) + ".")
        if owed := [o for o in self.room.owed if o.by is v]: head += "\n" + listener.still_owed(owed)
        v.send({"t": "turn", "text": "\n".join([head] + lines), "names": names,
                "head": {"host": host, "device": self.device, "named": a.get("named", True), "whose": whose, "called": called, "busy": busy},
                "ask": {"text": a.get("text"), "top": a.get("top"), "at": a.get("end"), "again": a.get("again", False), "had": [o.text for o in had]}})
        self.room.event("visit_turn", person=v.name, lines=len(lines))
        tlog(f"sent to {v.name}'s own Lotus: {len(lines)} lines")
        self.room.lights(addressed=True)

    def carry(self, v, asked, again):
        """What goes with a turn to v's Lotus, now marked as had. `again`: the link dropped before it was through with the last turns, so
        they're made again, as one: their requests, what else is in its person's view now, and what it said and started since, so it
        can tell what's done."""
        if again:
            self.notebook.mark(v.pid, v.unread, sent=False); self.judging.untold(v.pid, every=True)
        elif not v.out:
            v.unread, v.requests, v.first = [], [], len(self.notebook.entries); self.judging.noted.pop(v.pid, None)
        v.requests = [*v.requests, *(e for e in asked if not among(e, v.requests))]
        lines, v.carried = self.notebook.unsent(v.pid, v.requests if again else asked, own=v.first if again else None)
        if v.carried: self.notebook.mark(v.pid, v.carried)
        v.unread = [*v.unread, *v.carried]
        if v.pid in self.guests: lines = [plain(l) for l in lines]
        return self.judging.notes(v.pid) + lines

    def busy(self, v):
        """Others whose own Lotus is on a request of theirs, of those that v's person was there for: of anyone else's, it's told nothing."""
        on = [(w, es) for w in self.links.values() if w is not v and (es := self.on(w))]
        there = presence.view(self.notebook, v.pid) if on and self.notebook else ()
        return [w for w, es in on if any(among(e, there) for e in es)]

    def on(self, w):
        """The requests w's Lotus is on: sent and not finished, or to be sent (again); and those it's answering aloud, or whose answer
        the room still owes (Visit.owes)."""
        return [*(w.requests if w.out or w.wake and w.asked.get("again") else ()), *(w.asked.get("lines", ()) if w.wake else ()),
                *(e for es, o in w.answers if o is None or among(o, self.room.owed) for e in es)]

    def hail(self, v, how="{}, "):
        """Their name as a line said to them has it, or nothing."""
        import listener
        n = listener.aloud(listener.names_now().get(v.pid, v.name))
        return how.format(n) if n else ""

    async def hold_line(self, v):
        await asyncio.sleep(HOLD_S)
        if v.wake and v.called and v.state != "up": self.canned(f"One moment{self.hail(v, ', {}')}. I'm getting your Lotus.", v, whose=True)

    async def wait_line(self, v, asked):
        """Their turn waits for the judge: said to someone who called Lotus, or who's answering it."""
        await asyncio.sleep(JUDGE_SAY_S)
        if v.wake and v.asked is asked and self.judging.waiting(v.pid, again=not v.called): self.canned(f"One moment{self.hail(v, ', {}')}.", v, whose=None)

    def canned(self, text, v, whose=False):
        """A line in Lotus's voice that no model wrote. `whose`: it says their Lotus is coming, so the turn that may go while it
        plays needn't. False (it can't be reached) means their next answer has to say whose it is; None changes nothing."""
        before = v.told
        if whose is not None: v.told = v.conv if whose else None
        async def run():
            self.room.voiced.append((time.time(), text))   # Room.echo
            if await self.room.speak(self.room.whole(text), whom=v.pid) == "said":
                self.room.spoke(text, by=CODE, whose=v.pid)
                v.asked.setdefault("canned", self.room.mouth.t_first)
            elif whose: v.told = before
        self.room.later(run)

    async def say_for(self, v, parts, texts, to, cut):
        """A teammate's Lotus speaking in this room: this room's turn-taking, mute and talk-over, as for its own."""
        r = self.room
        heard = await r.speak(parts, to, cut, since=v, whom=v.pid, asked=v.asked.get("end"))   # held, it's owed (Visit.owes)
        text = " ".join(texts).strip()
        if v.telling and text and (heard == "said" or heard == "stopped" and r.cut_after > EARLY_S):   # its first words were heard
            v.told, v.telling = v.telling, None
        if heard == "said" and text:
            self.said_for(v, text)
            for o in [o for o in r.owed if o.by is v and o.text == text]: v.back(o, "said")   # asked again, and the same answer: not twice
            if "sent" in v.asked and "audio" not in v.asked: v.asked["audio"] = r.mouth.t_first; self.timing(v)
        r.event("visit_say", person=v.name, heard=heard)   # not its words: they're this machine's to keep only if its person was there
        return heard

    def said_for(self, v, text):
        """A teammate's Lotus's words, heard here: in the notebook, for whoever was there. Not on the console, which is the owner's."""
        self.room.spoke(text, by=v.pid, label=f"Lotus (for {v.name})")
        print(f"         ({v.name}'s own Lotus spoke)")

    def timing(self, v, outcome="said"):
        """One line per answered request of a teammate's, in ms from the end of the asking line (as Session.timing): sent
        to their Lotus, the canned line's first audio, the answer's first audio."""
        a = v.asked; base = a.get("end")
        if not base: return
        ms = lambda x: None if x is None else round((x - base) * 1000)
        rec = {"person": v.name, "outcome": outcome, "state": a.get("state"), "sent": ms(a.get("sent")),
               "canned": ms(a.get("canned")), "audio": ms(a.get("audio"))}
        self.room.event("visit_timing", **rec)
        print("         (timing, ms from the end of speech: " + ", ".join(f"{k} {x}" for k, x in rec.items() if x is not None) + ")")

    def over(self, v, n, outcome="quiet"):
        """Their Lotus finished a turn that answered n of ours (several, when they said more before it answered)."""
        v.out = max(v.out - n, 0)
        if not v.out: v.telling = None   # its turn ended without being heard: a job's report later doesn't say whose it is
        if v.out or v.wake: return
        self.room.lights(addressed=False)
        if "sent" in v.asked and "audio" not in v.asked: self.timing(v, outcome)
        v.asked = {}
        self.hand_back(v)

    def visitor_note(self, v, text):
        """A teammate's Lotus started or finished a job: in the notebook as theirs, and nobody else's (presence.view), as one line
        (a newline in it mustn't start a line that seems said by someone in the room)."""
        self.note(f"{stamp()} [{v.name}'s Lotus] {flat(text, 1500)}", by=v.pid, kind=JOB)

    def visitor_act(self, v, tool, args):
        """mute, name_speaker, drop_owed (its own) and team_notes (to keep something from this room's team) from a teammate's Lotus act on this room, as this room's own Lotus's would. Not
        name_speaker from someone in through the code: it says who is speaking here, and their machine could make a voice the owner's."""
        args = {k: flat(x, 300) if isinstance(x, str) else x for k, x in args.items()} if isinstance(args, dict) else {}
        try:
            if tool == "drop_owed":
                gone = [o for o in self.room.owed if o.by is v and str(args.get("number") or o.n) == str(o.n)]
                for o in gone: v.back(o, "dropped")
                return f"Dropped {len(gone)}." if gone else "Nothing was owed."
            if tool == "mute": return self.room.mute_for(args, by=v.name, sent=v.turned)
            if tool == "team_notes" and args.get("do") == "keep": return self.keep_between(v.pid, args.get("time"))
            if tool == "name_speaker" and v.pid not in self.guests:
                return self.room.name_speaker(str(args.get("label", "")), str(args.get("name", "")), visitor=True)
        except (TypeError, ValueError) as e: return f"Not done: {type(e).__name__}: {str(e)[:120]}"
        return "Not done: that isn't something you do in another person's room."

    # The wire ----------------------------------------------------------------------------------------------------------

    async def on_wire(self, msg):
        """A message from this machine's bridge: on our links to teammates (Visit), or theirs to us (Away)."""
        t, lid = msg.get("type"), msg.get("id")
        v = next((v for v in self.links.values() if lid and v.id == lid), None)
        if t == "visiting" and v: v.visiting(msg.get("state"))
        elif t == "room": self.device = flat(msg.get("device"), 60) or None
        elif t == "visit" and isinstance(lid, str):
            if msg.get("with") == "team": a = Away(self, lid, flat(msg.get("room"), 60) or "a teammate", msg.get("from"))
            else: import guest; a = guest.join(self, lid, msg)   # the relay's word; none, or any other: a code room
            self.aways[lid] = a   # only now: nothing is taken from a link whose kind isn't settled
            keep_awake(self.room.logs)
            a.send({"t": "hi"})
            print(f"         (linked to {a.host}'s room: this Lotus answers {self.name} there)")
        elif t == "link" and isinstance(b := msg.get("body"), dict):
            if v: await v.body(b)
            elif a := self.aways.get(lid): await self.away_body(a, b)
            else: self.wire.send({"type": "unlink", "id": lid, "reason": "lotus"})   # from before this Lotus restarted: they open a new one
        elif t == "unlink":
            if v: v.gone(msg.get("reason") or "closed")
            elif a := self.aways.pop(lid, None): a.close(); print(f"         (unlinked from {a.host}'s room)")
        elif t in ("guest_jobs", "guest_out"): import guest; guest.told(self, msg)
        elif t == "jam_code":
            self.code = str(msg.get("code") or "") or None
            if self.code_asked and not self.code_asked.done(): self.code_asked.set_result(self.code)
        elif t == "jam_in": self.jam_in(msg)
        elif t == "jam_out": self.jam_out(msg)
        elif t == "relay" and not msg.get("up"):
            for v in self.links.values():
                if v.state not in ("down", "gone"): v.gone("relay")
            for a in self.aways.values(): a.close()
            self.aways = {}

    # People in this room through its code (docs/room.md, "Joining a room") ----------------------------------------------

    async def room_code(self, wait=5.0):
        """This room's code, asked of the relay (it gives the same one while it's good); None if it doesn't answer."""
        self.code_asked = asyncio.get_running_loop().create_future()
        self.wire.send({"type": "jam_code"})
        try: return await asyncio.wait_for(asyncio.shield(self.code_asked), wait)
        except asyncio.TimeoutError: return None

    def new_voice(self, ln):
        """A line speaker.Guests gave a guest label. When the voice is surely someone new (OFFER_LINES lines over
        OFFER_SPAN_S, and far from every voiceprint here: a teammate the bar missed sits close to their own), Lotus is told
        once, so it can say how they join. Partners are sometimes labelled guests (seen Dec 4), hence the care, and
        hence LOTUS_JAM_OFFER=log until replays show it doesn't fire on partners alone."""
        label, conv = str(ln.get("guest") or ""), ln.get("conv")
        if OFFER == "off" or not re.fullmatch(r"Guest \d+", label) or ln.get("was"): return
        first = self.voices.setdefault((conv, label), time.time())
        while len(self.voices) > 200: self.voices.pop(next(iter(self.voices)))
        if self.offered[0] == conv or time.time() - self.offered[1] < OFFER_EVERY_S: return
        r = self.room; spk, guests = getattr(r, "spk", None), getattr(r, "guests", None)
        if not spk or not guests: return
        with guests.lock:
            v = next((v for v in guests.voices if v["label"] == label and not v["partner"] and v["sum"] is not None), None)
            if v is None or v["lines"] < OFFER_LINES or time.time() - first < OFFER_SPAN_S: return
            c = guests.centroid(v)
            near = max((guests.score(c, {m: spk.cent[m][p] for m in spk.cent}) for p in spk.have), default=-1.0)
        if near >= OFFER_FAR: return
        self.offered = (conv, time.time())
        r.event("jam_offer", label=label, lines=v["lines"], span=round(time.time() - first), near=round(near, 3), mode=OFFER)
        print(f"         ({label} is someone new: {v['lines']} lines, nearest voiceprint {near:.2f}"
              + (", offering the room's code)" if OFFER == "on" else ", offer logged only)"))
        if OFFER == "on": r.later(self.offer, label)

    async def offer(self, label):
        code = await self.room_code()
        if not code: return
        r = self.room
        r.pending.append((None, f"[automated] {label} seems to be someone new here: a voice that isn't anyone whose "
                                f"voiceprint this room has. If they have Lotus, they can join this room: open Lotus on "
                                f"their phone, tap Join a room, and enter {' '.join(code)}. Then Lotus knows their voice "
                                "here and their own Lotus answers them. If they don't have Lotus, they can sign up for "
                                "it first. Mention it once, briefly, at a natural pause, in your own words; "
                                "never repeat it. If the conversation shows they're a teammate after all, or nobody new, "
                                "say nothing."))
        r.wake = True; await r.flush()

    def jam_in(self, msg):
        """Someone joined with the code. Their voiceprint is on its way (the bridge syncs it), and until they leave their own
        Lotus answers them. That they came goes into the notebook (presence.CAME), but not when a visit is only told again. The
        room hears it from Lotus (announce), and their earlier lines in this conversation get their name (relabel)."""
        import speaker
        pid, raw = msg.get("person"), flat(msg.get("name"), 60)
        name = speaker.usable(raw) or "a friend"   # to say: anyone may call themselves anything
        if not isinstance(pid, str) or pid == self.me: return
        again = bool(msg.get("again")) or pid in self.guests   # the same visit told again: never announced twice
        if pid in self.team_ids(): msg = {**msg, "teammates": True}   # whatever the relay could learn at the join
        self.inside[pid] = name
        if not msg.get("teammates"): self.guests[pid] = raw
        if self.notebook and not again: self.notebook.join(pid, self.name_of(pid, name), self.room.conv)
        self.room.event("jam_in", person=name, days=msg.get("days"), suggest_team=bool(msg.get("suggest_team")))
        print(f"         ({name} joined this room with its code)")
        v = self.links.get(pid)
        if v is not None and v.state == "gone": v.set("down")   # refused before they joined: try again when next heard
        if again or any(m["person"] == pid for _, m in self.joined): return
        self.joined.append((name, msg))
        if len(self.joined) == 1: self.room.later(self.announce)
        self.room.later(self.relabel, pid)

    def team_ids(self):
        """Person ids on this room's owner's teams now (the synced voiceprints)."""
        import listener
        return set(listener.teammates(me=self.me).values())

    def guest_names(self):
        """{person id: the name the room knows them by} of the people in through the code: the voiceprints' (listener.people)
        or, until theirs has synced, what it will be there."""
        import listener, speaker
        here = {p: n for n, p in listener.people() if p}   # as the lines have them: nobody else is given one of these
        names = speaker.room_names({self.me: self.name, **self.guests, **here}.items(), set(self.guests), self.me)
        out, taken = {p: here[p] for p in self.guests if p in here}, {speaker.same(n) for n in here.values()}
        for p in self.guests:
            if p in here: continue
            n, i = names[p], 2
            while speaker.same(n) in taken: n = f"{speaker.GUEST.sub('', names[p])} (guest {i})"; i += 1
            out[p] = n; taken.add(speaker.same(n))
        return out

    def remove(self, name):
        """Lotus was asked to take someone who joined with the code out of the room (the remove_from_room tool): (who went,
        whether the relay was told), or (None, the people it may mean) and nobody goes."""
        import speaker
        names = self.guest_names()
        who, some = speaker.called(name or "", names.values())
        if who is None: return None, some
        pid = next(p for p, n in names.items() if n == who)
        told = self.wire.ws is not None
        self.wire.send({"type": "jam_kick", "person": pid})   # the bridge drops their voiceprint; the relay, their phone
        self.room.event("jam_kick", person=who, relay=told)
        self.jam_out({"person": pid, "why": "removed"})       # out of this room's routing now, whatever the relay does
        return who, told

    def jam_out(self, msg):
        """They left (or their phone was gone too long): their voiceprint goes with the next sync, and nothing more is
        routed to their Lotus from this room."""
        pid = msg.get("person")
        name = self.guest_names().get(pid)
        if self.notebook and (name or pid in self.team_ids()): self.notebook.leave(pid, self.name_of(pid, "Someone"), self.room.conv)
        self.guests.pop(pid, None); self.inside.pop(pid, None)
        if name is None or pid in self.team_ids(): return   # a teammate's link isn't the code's to close
        v = self.links.pop(pid, None)
        if v is not None:
            for conv, to in list(self.asked_by.items()):
                if to is v: del self.asked_by[conv]
            if v.id: self.wire.send({"type": "unlink", "id": v.id, "reason": "left"})
            v.id = None; v.set("gone")
            self.room.unowe(lambda o: o.by is v); v.left = []   # their Lotus has it for them (Away.close)
        self.room.event("jam_out", person=name, why=msg.get("why"))
        self.room.pending.append((None, f"[automated] {name} has left this room (their phone left it), so their own Lotus "
                                        "no longer answers them here."))
        print(f"         ({name} left this room)")

    async def announce(self):
        """Lotus tells the room who just joined, in its own words. If it hasn't said their names within SAID_S of being
        able to speak (muted or on a call, it waits), the code says it: someone being able to act in this room must
        never go unheard."""
        await asyncio.sleep(JOIN_GROUP_S)
        joined, self.joined = self.joined, []
        if not joined: return
        names = [n for n, _ in joined]
        who = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        suggest, pids = [n for n, m in joined if m.get("suggest_team")], [m["person"] for _, m in joined]
        shown = self.guest_names()
        note = (f"[automated] {who} just joined this room from {'their phone' if len(names) == 1 else 'their phones'}, "
                "with the room's code. Their own Lotus now answers them here, with their own accounts. Tell the room now, briefly and in "
                f"your own words, that {who} {'is' if len(names) == 1 else 'are'} in and Lotus can work for "
                f"{'them' if len(names) == 1 else 'each of them'} now. Say the name{'s' if len(names) > 1 else ''}: "
                "this is how everyone knows who can ask.")
        for n, p in zip(names, pids):
            if shown.get(p, n) != n: note += f" In the lines here, {n} is \"{shown[p]}\"."
        unknown = [n for n, m in joined if m.get("voiceprint") is False]
        if unknown:
            note += (f" {', '.join(unknown)} hasn't let Lotus use their voice in other people's rooms yet, so this room can't "
                     "tell their voice from a guest's: say so, and that they can allow it on their Lotus page.")
        if suggest:
            s_who = suggest[0] if len(suggest) == 1 else ", ".join(suggest)
            note += (f" {s_who} and {self.name} have been in a room together on a few days now and haven't added each other "
                     f"on Lotus: in the same breath, suggest they do, so {s_who}'s voice is known here without a code. "
                     "Either of them can tap Add on their Lotus page. Say \"add each other\", never \"team\".")
        seq = len(self.notebook.entries) if self.notebook else 0
        r = self.room
        r.pending.append((None, note)); r.wake = True
        await r.flush()
        waited = 0.0
        while waited < SAID_S:
            await asyncio.sleep(1.0)
            if not r.silenced(): waited += 1.0
            said = [e["text"].split(": ", 1)[-1] for e in (self.notebook.entries[seq:] if self.notebook else [])
                    if e["by"] == MINE and e["kind"] == SAID]   # this room's own Lotus, not a guest's answering them
            if all(any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", t, re.I) for t in said) for n in names): return
        r.event("jam_said_by_code", people=names)
        text = f"{who} {'is' if len(names) == 1 else 'are'} in. I can work for {'them' if len(names) == 1 else 'each of them'} here now."
        for _ in range(60):   # until it's actually heard: people are usually talking when someone arrives
            if all(p not in self.guests for p in pids): return   # they left meanwhile
            if not r.silenced():
                r.voiced.append((time.time(), text))
                if await r.speak(r.whole(text)) == "said": r.spoke(text); return
            await asyncio.sleep(10.0)

    async def relabel(self, pid):
        """Once the guest's voiceprint has arrived, the guest voices of this conversation that are theirs ("Guest 2")
        get their name, back to its first line (name_speaker: the transcript renames earlier lines too)."""
        r, end = self.room, time.time() + RELABEL_S
        spk, guests = getattr(r, "spk", None), getattr(r, "guests", None)
        if not spk or not guests: return   # no speaker ID here
        while time.time() < end and pid not in spk.ids: await asyncio.sleep(2.0)
        if pid not in spk.ids: return
        p = spk.ids.index(pid); name = spk.names[p]
        if any(spk.cent[m][p] is None for m in spk.cent): return
        import speaker
        with guests.lock:
            voices = [v for v in guests.voices if not v["partner"] and not v["named"] and v["sum"] is not None]
            theirs = {m: spk.cent[m][p] for m in spk.cent}
            scored = [(guests.score(theirs, guests.centroid(v)), v["label"]) for v in voices]
        for score, label in scored:
            if score >= speaker.GUEST_KNOWN:
                said = r.name_speaker(label, name)
                r.event("jam_relabel", label=label, person=name, score=round(score, 3))
                print(f"         ({label} was {name}: {said})")

    # This Lotus in teammates' rooms ------------------------------------------------------------------------------------

    def rooms_in_reach(self):
        """How many rooms may hear this Lotus's person now: the links into teammates' rooms, and this machine's own room
        if anyone spoke in it lately."""
        return sum(a.open and not a.stay for a in self.aways.values()) + (time.time() - self.room.voice_at < 30)

    def dup_of(self, ask):
        return next((o for o in reversed(self.asks) if o["src"] is not ask["src"] and abs(o["at"] - ask["at"]) <= DUP_S
                     and similar(o["words"], ask["words"])), None)

    def dedupe(self, ask):
        """A request to this Lotus, from a teammate's room (src: its Away) or this machine's own (src None): False if it's
        one already taken (sent, or held and heard at least as well), else True, and a worse copy still held is dropped."""
        old = self.dup_of(ask)
        if old and (old["sent"] or old["top"] >= ask["top"]):
            self.room.event("dup", kept=old["src"].host if old["src"] else self.name, dropped=ask["src"].host if ask["src"] else self.name)
            return False
        if old:   # held, and heard worse than this one: this one is answered instead
            self.room.event("dup", kept=ask["src"].host if ask["src"] else self.name, dropped=old["src"].host if old["src"] else self.name)
            if old["src"]: self.queue = [q for q in self.queue if q[2] is not old]; old["src"].send({"t": "dup"})
            elif self.local and self.local[0] is old: self.room.wake, self.local = old["mine"], None
        self.asks.append(ask)
        return True

    def own_ask(self, ln, mine):
        """This room heard this machine's own person ask Lotus something (Room.on_line). With another room in reach, it
        waits DUP_HOLD_S for a better-heard copy; a copy already taken means this one isn't sent at all."""
        if self.rooms_in_reach() < 2: return True
        ask = {"at": self.room.heard_t.get("end") or time.time(), "words": words(ln["text"]), "top": ln.get("top") or 0,
               "src": None, "sent": False, "mine": mine}
        if not self.dedupe(ask): return False
        self.local = (ask, time.time() + DUP_HOLD_S)
        self.room.later(self.release, DUP_HOLD_S)
        return True

    async def release(self, after):
        await asyncio.sleep(after + 0.01)
        await self.room.flush()

    def held_back(self):
        """Room.flush: this room's own request is still waiting for a better-heard copy."""
        if self.local and time.time() < self.local[1]: return True
        if self.local: self.local[0]["sent"], self.local = True, None
        return False

    async def away_body(self, a, b):
        t = b.get("t")
        if t == "acted" and not a.stay and isinstance(b.get("names"), dict): a.notes += a.learn(b["names"]); b = {**b, "text": swap(str(b.get("text") or ""), a.names)}
        if t in ("spoken", "acted"): return a.answer(b)
        keep_awake(self.room.logs)
        if t == "turn" and b.get("text"):
            named = isinstance(b.get("head"), dict) and b["head"].get("named") is True   # that room's voiceprints knew this machine's person (save_routine)
            if a.stay: return a.stay.turn(str(b["text"]), b.get("ask"), named)   # a room joined by code: a Lotus with nothing of theirs, never this session, sent again or not
            text = a.read(b)
            self.room.event("visit_turn", host=a.host, text=text)   # recall finds the room's lines here (search_today)
            q = b.get("ask") or {}
            ask = {"at": float(q.get("at") or time.time()), "words": words(q.get("text")), "top": float(q.get("top") or 0),
                   "src": a, "sent": False, "had": [str(t) for t in q.get("had") or []], "again": bool(q.get("again")),
                   "named": named}
            if not self.dedupe(ask) and not q.get("again"): return a.send({"t": "dup"})   # sent again: the copy it's like is its own
            hold = DUP_HOLD_S if self.rooms_in_reach() > 1 else 0
            self.queue.append((a, text, ask, time.time() + hold))
            if hold: self.room.later(self.release, hold)
            else: await self.room.flush()

    def report(self, a, note):
        """A job asked in a teammate's room finished: its report goes to this Lotus as a turn of that room's."""
        self.queue.append((a, note, None, 0.0))

    async def away_turn(self, session):
        """Room.flush, under its lock: a turn from a teammate's room goes to this Lotus's session on its own, never merged
        with this room's lines, and its words go back there. True when the session was given one (or interrupted for
        one), so this room's own lines wait."""
        ready = [q for q in self.queue if q[3] <= time.time()]
        if not ready: return False
        a = ready[0][0]
        if not session.idle_turn:
            if session.to is a: await session.restart()   # they said more before it answered: it hears it all at once
            return True
        mine = [q for q in ready if q[0] is a]
        self.queue = [q for q in self.queue if q not in mine]
        for q in mine:
            if q[2]: q[2]["sent"] = True
        if not a.open:   # a job's report from a room that's gone: this machine's own room hears it instead
            reports = [(None, q[1]) for q in mine if not q[2]]
            if reports: self.room.pending += reports; self.room.wake = True
            return False
        session.to, a.covering = a, a.covering + sum(bool(q[2]) for q in mine)
        asks = [q[2] for q in mine if q[2]]   # by its newest line, as at home; only reports: nobody's voice asked (Session.owner_asked)
        session.away_named = time.time() if asks and asks[-1].get("named") else 0.0
        tlog(f"a turn from {a.host}'s room")
        for q in mine:   # sent again: what it had answered is in this turn now, not for later (a turn that never gets here leaves it)
            for t in (q[2] or {}).get("had", ()): a.take(t); self.out.pop((a.person, flat(t)), None); self.keep_out()
            flying = [t for p, t in self.flight if p == a.person]
            if (q[2] or {}).get("again"): [a.take(t) for t in flying]
            self.flight = {x for x in self.flight if x[0] != a.person}   # another request: those weren't sent again, and stay for home
        await session.send("\n".join(a.news() + [q[1] for q in mine]))
        return True


class Away:
    """A turn from a teammate's room (the other end of their Visit), on the person's own machine: Session.to while this
    Lotus answers there. It has what the session's tools use of a room (make, whole, speak, land, spoke, voiced, held,
    looked, spoke_at), and sends it all over the link: the room's machine says the words."""
    def __init__(self, team, lid, host, person=None):
        self.team, self.id, self.host, self.person = team, lid, flat(host)[:60], person or lid   # person: as the relay says, not the room
        self.open, self.n, self.waiting, self.covering = True, 0, {}, 0   # waiting: id -> future of the room's answer
        self.voiced, self.held, self.mouth = collections.deque(maxlen=10), [], self   # the tools reach Voice as room.mouth
        self.looked, self.cut_after, self.spoke_at, self.t_unsaid = False, 0.0, 0.0, None
        self.stay = None   # guest.Stay, when the person is in that room only through its code (guest.There)
        self.owing = {}                      # what this Lotus is saying there: speech id -> its words, till the room says how it went
        self.heard, self.unheard = [], []    # since its last turn there, what was said of it, and what never was
        self.there, self.notes = None, []   # that room's name for its host; who is called something else, for the next turn
        self.names, self.called = {}, {}   # that room's name for someone: ours; person_key: what we last called them

    def learn(self, names, host=None):
        """Whose that room's names are ({name: person_key}), as the names this machine has for them. Someone it doesn't know
        keeps the room's name, marked when it's also the name of someone it does. Returns notes of who is called something
        else since the last time."""
        import listener, speaker
        host = self.there = host or self.there
        here = {**{p: n for n, p in listener.people() if p}, self.team.me: listener.owner_voice()}
        ours, notes = {person_key(self.id, p): n for p, n in here.items()}, []
        good = [(n, k) for n, k in list(names.items())[:500] if isinstance(n, str) and isinstance(k, str) and n and not re.search(r"[:\[\]\n]", n)]
        for n, k in sorted(good, key=lambda x: x[0] != host):   # the host first: others are "from Ana's room"
            new = ours.get(k) or n
            if k not in ours and any(speaker.first(n) == speaker.first(x) for x in here.values()):
                new = f"{n} the host" if n == host else f"{n} from {self.host}'s room"
            if n == host: self.host = new
            if k and self.called.setdefault(k, new) != new: notes.append(renamed(new, self.called[k])); self.called[k] = new
            self.names.pop(n, None); self.names[n] = new   # the newest last: what send() goes by
        return notes

    def read(self, b):
        """A turn's text, with this machine's own names for the people in it."""
        import listener
        me, text, head = listener.owner_voice(), str(b["text"]), b.get("head")
        if not isinstance(b.get("names"), dict) or not isinstance(head, dict):   # a room from before it said whose its names are
            return (f"[automated] You answer your owner, {me}, whatever these lines call them: the names in them are "
                    f"that room's own, and may not be who you know by them.\n{text}")
        notes, self.notes = self.notes + self.learn(b["names"], head.get("host")), []
        busy = [self.names[n] for n in (head.get("busy") if isinstance(head.get("busy"), list) else ()) if isinstance(n, str) and n in self.names]
        return "\n".join([turn_header(self.host, me, head.get("device"), bool(head.get("named")), bool(head.get("whose")), ours=True,
                                      called=bool(head.get("called", True)), names=[self.names[n] for n in b["names"] if n in self.names], busy=busy),
                          *notes, *[rename(l, self.names, words=True) for l in text.split("\n")[1:]]])

    def send(self, body):
        """To that room, with its own names for people in what's said, noted or asked of it."""
        back = {ours: n for n, ours in self.names.items()}
        put = lambda d, keys, words: {k: swap(x, back, words) if k in keys and isinstance(x, str) else x for k, x in d.items()}
        said = {n: x for n, x in back.items() if marked(n)}   # out loud: only what is plainly a label (rename)
        if isinstance(body.get("text"), str): body = {**body, "text": swap(body["text"], said if body.get("t") == "part" else back, True)}
        body = put(body, ("to",), False)
        if isinstance(body.get("args"), dict): body["args"] = put(body["args"], ("label", "name"), False)
        if self.open: self.team.wire.send({"type": "link", "id": self.id, "body": body})

    def close(self):
        self.open = False
        for f in self.waiting.values():
            if not f.done(): f.set_result(None)
        if any(a is not self and a.open and a.person == self.person for a in self.team.aways.values()): return   # linked to that room again already
        left = [t for p, t in self.team.out if p == self.person]
        for text in left: self.give_back(text)

    def answer(self, b):
        k = b.get("k")
        if b.get("owed") is not None and self.owing.get(k): self.team.out[self.person, self.owing[k]] = (self.host, time.time()); self.team.keep_out()
        if (f := self.waiting.get(k)) and not f.done(): return f.set_result(b)
        key = (self.person, flat(b.get("words") or ""))
        if key in self.team.out or key in self.team.given: self.settled(key[1], b.get("heard"))   # only this Lotus's own words, as it has them

    def settled(self, text, how):
        """What became of an answer that room owed for this Lotus (Visit.back), perhaps on a link that has dropped since."""
        owed = self.team.out.get((self.person, text))
        if how in ("said", "dropped"):
            self.team.out.pop((self.person, text), None); self.team.keep_out()
            self.take(text)
            if how == "said": self.heard.append(text)
            return
        if owed is not None: self.give_back(text)   # else it was, when the link dropped
        if how == "late": self.unheard.append(text)   # or there, whichever they're heard in first; off the record since, or on a call, not there

    def give_back(self, text, flight=False, t=None):
        """Not heard there, for all it knows: this Lotus has it for its person, in their own room. `flight`: the link closed as it was
        said, so the room may send the request again, and it's answered there after all (Team.away_turn)."""
        owed = self.team.out.pop((self.person, flat(text)), None)
        self.take(text)   # never two of the same
        if flight: self.team.flight.add((self.person, flat(text)))
        note = (f"[automated] In {self.host}'s room, {self.team.name} may not have heard this from you: \"{flat(text)}\". Say it when you "
                "next hear them here, if it still matters.")
        self.team.given[self.person, flat(text)] = (note, self.host, t or (owed[1] if owed else time.time()))
        while len(self.team.given) > 50: self.team.given.pop(next(iter(self.team.given)))
        self.team.room.pending.append((None, note))
        self.team.keep_out()

    def take(self, text):
        """That note is withdrawn; True if it hadn't gone with a turn yet."""
        note, r = self.team.given.pop((self.person, flat(text)), (None,))[0], self.team.room
        self.team.flight.discard((self.person, flat(text)))
        i = next((i for i, p in enumerate(r.pending) if note and p[1] == note), None)
        if i is not None: r.pending = r.pending[:i] + r.pending[i + 1:]; self.team.keep_out()
        return i is not None

    def news(self):
        """For the next turn from that room: what it said of what it owed, and what it never did."""
        out = [f"[automated] Said in {self.host}'s room at a pause, by itself: \"{t}\"" for t in self.heard] + [
               f"[automated] Not heard in {self.host}'s room: the conversation moved on before a pause: \"{t}\". Say it now, if it still matters."
               for t in self.unheard if self.take(t)]   # the rest went with a turn in their own room
        self.heard, self.unheard = [], []
        return out

    def key(self, kind):
        self.n += 1; k = f"{kind}{self.n}"
        self.waiting[k] = asyncio.get_running_loop().create_future()
        return k

    async def answered(self, k, timeout):
        try: return await asyncio.wait_for(self.waiting[k], timeout)
        except asyncio.TimeoutError: return None
        finally: self.waiting.pop(k, None)

    def make(self, piece, parts=None):   # Voice.make: the room's machine makes the audio
        q = queue.Queue(); q.put(piece); q.put(None); return q

    def whole(self, text):
        import listener
        parts = listener.Parts()
        for s in listener.sentences(text): parts.put(self.make(s))
        parts.put(None)
        return parts

    def spoke(self, text): pass   # the room's machine keeps its own record of what was said there

    async def speak(self, parts, to=None, cut=False):
        """Room.speak for a turn of the room's: each piece is sent as it's written, and the room says whether it was
        heard: "said", "held", "stopped", "muted", "on_call", or "gone" (the link closed)."""
        if not self.open: return "gone"
        k = self.key("s")
        self.send({"t": "speak", "s": k, "to": to, "cut": cut, "owe": True,   # not heard, the room keeps it and says it later
                   "ours": voicepick.chosen()[1] is not None})                # Parts.ours
        f, words = self.waiting[k], []
        while not f.done() and (piece := await asyncio.to_thread(parts.get)) is not None:   # stopped there: no more
            for text in iter(piece.get, None): words.append(text); self.send({"t": "part", "s": k, "text": text})
        self.owing[k] = flat(" ".join(words))
        self.send({"t": "done", "s": k})
        b = await self.answered(k, SPEECH_S)
        text = self.owing.pop(k, "")
        if not b: return "gone"
        if b.get("heard") == "said": self.take(text)   # kept for home from another time, and heard now
        self.cut_after, self.looked = float(b.get("cut_after") or 0), bool(b.get("looked"))
        self.spoke_at = float(b.get("at") or time.time())
        parts.there = n if type(n := b.get("owed")) is int else None   # the model reads it: never a room's own words
        return b.get("heard") or "gone"

    async def land(self, heard, parts, text, to):
        """Room.land: a reply someone is waiting for, held or cut off as it began, is tried again there (from its text:
        its pieces went over the link already)."""
        if heard == "held": heard = await self.speak(self.whole(text), to)
        if heard == "stopped" and self.cut_after <= EARLY_S: heard = await self.speak(self.whole(text), to, cut=True)
        return heard

    async def act(self, tool, args):
        k = self.key("a")
        self.send({"t": "act", "k": k, "tool": tool, "args": args})
        return flat(((await self.answered(k, 20)) or {}).get("text"), 1000) or f"Not done: {self.host}'s room didn't answer."


class Wire:
    """This machine's Lotus to its own bridge (relay_bridge.py, /link on the task port): links in and out."""
    def __init__(self, team, port, key):
        self.team, self.url, self.key = team, f"http://127.0.0.1:{port}/link", key
        self.ws, self.out = None, asyncio.Queue()

    def send(self, msg):
        if self.ws is None:
            if msg.get("type") == "visit": self.team.room.later(self.team.on_wire, {"type": "visiting", "id": msg["id"], "state": "relay"})
            return
        self.out.put_nowait(msg)

    async def run(self):
        import aiohttp
        async with aiohttp.ClientSession() as http:
            while True:
                try:
                    async with http.ws_connect(self.url, headers={"X-Lotus-Key": self.key}, heartbeat=20, max_msg_size=1 << 22) as ws:
                        self.ws, self.out = ws, asyncio.Queue()   # what was queued for a socket now gone was for dead links
                        pump = asyncio.ensure_future(self.pump(ws, self.out))
                        try:
                            async for m in ws:
                                if m.type != aiohttp.WSMsgType.TEXT: continue
                                try: msg = json.loads(m.data)
                                except ValueError: continue
                                if not isinstance(msg, dict): continue
                                try: await self.team.on_wire(msg)
                                except Exception as e:   # one bad message mustn't drop every link
                                    print(f"         (link message failed: {type(e).__name__}: {str(e)[:160]})")
                        finally: pump.cancel()
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError): pass
                except Exception as e: print(f"         (link wire error: {type(e).__name__}: {str(e)[:120]})")
                if self.ws is not None:
                    self.ws = None
                    await self.team.on_wire({"type": "relay", "up": False})
                await asyncio.sleep(0.5)   # the bridge comes back with the machine (cloud/sleep.py): every 0.5 s counts

    async def pump(self, ws, out):
        while True: await ws.send_str(json.dumps(await out.get()))
