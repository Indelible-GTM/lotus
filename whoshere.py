"""Who said a line, weighing who was just talking. It is only written down: nothing anyone sees, hears or that Lotus does goes by it.

speaker.SpeakerID.identify and voicelevels.py decide who a line is from its voice alone, by how far the closest person is ahead of the
others, so every friend with a voiceprint makes everybody harder to name. Here, for each person:

- Evidence: how much likelier their score is if it's them than if it isn't (SLOPE, OFFSET). It doesn't know who else is enrolled.
- Odds before the line: people heard in this conversation in the last WINDOW_MIN minutes, halving every HALF_LIFE_MIN, counted by voice
  alone (heard) and never by these odds, so a guess can't feed itself; the regulars; everyone else, who share OTHERS however many they
  are. A stranger always has a share.
- The best person is named if the two together reach BAR; else nobody is.

Regulars: this Lotus's own person, and whoever was surely named on LEAST of the last DAYS days. That rule is a guess. They are read from the
lines logs, so no record of who was around is made for this.

Measured on 112 lines from a board with estimated friends: 27.7% unnamed with 3 enrolled or 500. Not tested: phones, laptops,
calls, real friends who sound alike.

LOTUS_VOICE_ODDS=log turns it on; it's off otherwise. Then a line has "odds" in the lines log: {"id": who it would be (speaker.voice_key) or
None, "p": how likely the best person is, "long": whether that's by the long look}. Never for a line off the record or while recording is paused.
"""
import collections, datetime, json, math, os, threading

import speaker

SLOPE, OFFSET = 16.9149112701416, -5.025326728820801
USUAL = 4            # how many lines' worth the odds before the conversation count for
STRANGER, OTHERS = 0.35, 0.05
UNMATCHED = 0.25     # of an earlier line nobody matched, how much counts for a stranger
BAR = 0.6
HALF_LIFE_MIN, WINDOW_MIN = 2, 5
HEARD = 2.2          # an earlier line's person had one chance in ten before their voice was heard, however many are enrolled
HOLD_MIN = 30   # a line written later than this after it was said (visits.Judging) has no note
DAYS, LEAST = 14, 3


def heard(scores):
    """Whose an earlier line was, by voice alone, and how surely: (person, 0 to 1). scores: {person: score}."""
    person = max(scores, key=scores.get)
    return person, 1 / (1 + math.exp(HEARD - SLOPE * scores[person] - OFFSET))


def who(scores, earlier, usual):
    """-> (person, or None under BAR; the best person's probability). earlier: (minutes ago, person, how surely), as heard has them;
    usual: the regulars."""
    if not scores: return None, 0.0
    here = scores.keys() & usual; others = len(scores) - len(here)
    if here: each, rest = (1 - STRANGER - (OTHERS if others else 0)) / len(here), OTHERS / max(others, 1)
    else: each = rest = (1 - STRANGER) / others
    before, stranger = {p: USUAL * (each if p in here else rest) for p in scores}, USUAL * STRANGER
    for ago, person, sure in earlier:
        if not 0 <= ago <= WINDOW_MIN: continue
        fade = 0.5 ** (ago / HALF_LIFE_MIN)
        if person in before: before[person] += fade * sure   # else: no longer enrolled
        stranger += UNMATCHED * fade * (1 - sure)
    odds = {p: before[p] * math.exp(SLOPE * s + OFFSET) for p, s in scores.items()}
    best = max(odds, key=odds.get); p = odds[best] / (sum(odds.values()) + stranger)
    return (best if p >= BAR else None), p


def regulars(logs, today):
    """Who was surely named on LEAST or more of the DAYS days before `today`, from the lines logs there are."""
    n = collections.Counter()
    for ago in range(1, DAYS + 1):
        named = set()
        try:
            with open(os.path.join(logs, f"lines-{today - datetime.timedelta(days=ago):%Y%m%d}.jsonl"), "rb") as f:
                for l in f:
                    try: r = json.loads(l)
                    except ValueError: continue   # torn
                    if isinstance(r, dict) and not r.get("muted"): named.add(speaker.voice_key(r))
        except OSError: continue
        n.update(named - {None})
    return {p for p, days in n.items() if days >= LEAST}


def on(): return os.environ.get("LOTUS_VOICE_ODDS") == "log"


class Heard:
    """A line heard: its conversation, when, its scores (until it's written), whose it is by voice alone (heard), the guest voice
    it joined, its note for the log, and whether it has been written."""
    def __init__(self, conv, t, voice): self.conv, self.t, self.voice, self.scores, self.whose, self.long, self.note, self.kept = conv, t, voice, {}, (None, 0.0), False, {}, False

    def scored(self, scores, long): self.scores, self.whose, self.long = scores, heard(scores), long


class Silent:
    """Who each line would be named, for the lines log and nothing else. It's worked out when a line is written, from the lines written
    before it: on a paired machine what was said while its person was out is never written, and nor may a note show who said it.
    listen.py's thread calls line() for each line, in order; looked() comes on the long look's own thread, written() on Room's.
    Only the last half hour or so (HOLD_MIN) is held, in memory until the next line comes: no words, no voice.
    owner: -> this machine's own person. called: a name -> the one person enrolled who has it, or None."""
    now = staticmethod(datetime.datetime.now)

    def __init__(self, logs, owner, called):
        self.logs, self.owner, self.called = logs, owner, called
        self.lock, self.lines, self.day, self.usual = threading.Lock(), [], None, frozenset()
        self.read(datetime.date.today())

    def read(self, day):
        """The regulars for `day`, in the background: two weeks of logs take too long for a line to wait for. The owner is one at once."""
        def go():
            try:
                usual = frozenset(regulars(self.logs, day) | me)
                if self.day == day: self.usual = usual
            except Exception as e: print(f"         (voice odds: no regulars: {type(e).__name__})")
        try: me = {self.owner()} - {None}
        except Exception: me = set()
        self.day, self.usual, self.reading = day, self.usual | me, threading.Thread(target=go, daemon=True, name="regulars")
        try: self.reading.start()
        except RuntimeError: print("         (voice odds: no regulars: no thread)")

    def line(self, conv, t, look, voice=None, long=False):
        """look: identify's answer the line goes by, `long` if that was the long look's; voice: the guest voice it joined (speaker.Guests.joined).
        -> its Heard, with an empty note until it's written, or None: too short to score, nobody enrolled, or a fault here, which must
        never cost the line."""
        try:
            if not look.get("by_key"): return None
            x = Heard(conv, t, voice); x.scored(look["by_key"], long)
            with self.lock: self.lines = [y for y in self.lines if minutes(y.t, t) <= HOLD_MIN + WINDOW_MIN] + [x]   # with what came before a line that may still be written
            return x
        except Exception as e: print(f"         (voice odds: {type(e).__name__})"); return None

    def looked(self, x, f):
        """The long look at line x is done (a Future, voicelevels.LongLooks.start): its note goes by that, if it isn't written yet, and so do the lines after it."""
        if f.cancelled() or f.exception(): return
        try:
            if not (look := f.result()[0]).get("by_key"): return
            with self.lock:
                x.scored(look["by_key"], True)
                if look.get("name") or look.get("pid"): x.voice = None   # surely theirs, whatever the guest voice it had joined is called later
        except Exception as e: print(f"         (voice odds: {type(e).__name__})")

    def written(self, note, now=None):
        """The line with this note is being written: the note is filled in, and the line counts for those after it. -> the note, empty
        if there's nothing to say: written too long after it was said, or a fault here."""
        try:
            with self.lock:
                i = next((i for i, y in enumerate(self.lines) if y.note is note), None)
                if i is None or self.lines[i].kept: return note
                x = self.lines[i]
                if now and minutes(x.t, now) > HOLD_MIN: return note   # by the clock, not by what else was heard: that may not be its person's to know
                if x.t.date() != self.day: self.read(x.t.date())
                before = [(m, *self.whose(y)) for y in self.lines[:i] if y.kept and y.conv == x.conv and 0 < (m := minutes(y.t, x.t)) <= WINDOW_MIN]
                person, p = who(x.scores, before, self.usual)
                note.update(id=person, p=round(p, 3), long=x.long); x.kept, x.scores = True, None
        except Exception as e: print(f"         (voice odds: {type(e).__name__})")
        return note

    def at_writing(self, room):
        """On a paired machine Room writes the lines (Room.keep), once they're its person's to have: each note is filled in there."""
        keep = room.keep
        def noted(ln):
            if "odds" in ln and ln.get("n") not in room.looking and (room.mute_level() == "recording" or not self.written(ln["odds"], self.now())):   # looking: Room.keep comes back to it
                ln = {k: v for k, v in ln.items() if k != "odds"}
            return keep(ln)
        room.keep = noted

    def whose(self, x):
        """Who an earlier line counts for: whoever its voice was given the name of (name_speaker), nobody if they have no voiceprint, else by voice."""
        if not (x.voice and x.voice["named"]): return x.whose
        return (named, 1.0) if (named := self.called(x.voice["label"])) else (None, 0.0)


def minutes(a, b): return (b - a).total_seconds() / 60
