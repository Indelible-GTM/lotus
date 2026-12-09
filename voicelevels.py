"""How sure Lotus is of who said a line: sure, probably or unknown. speaker.SpeakerID.identify does the matching; this reads it.

- Sure: identify named someone (its rule, unchanged). Only this lets Lotus act for them, say private things, feed their
  voiceprint, or count them as there.
- Probably: the closest person scores PROBABLY_TOP or more, with three or more people enrolled. It puts "probably Ana" on the
  line and nothing else. It is never put in a line's `who` or `pid`, which is what everything above goes by
  (speaker.voice_key), so nothing that asks who someone is can take it for an answer.
- Unknown: the rest.

identify matches the first FIRST_S of a line. A longer line that isn't sure gets a long look: up to LONG_S of what was
already said, by the same rule, in the background (LongLooks). It can make the line sure; if not, it decides "probably",
which was measured on up to LONG_S and so is never read from the first look of a longer line. An ordinary reply doesn't wait for it.

A long line can be two people: a guest begins, Ana ends it, and as a whole it sounds like Ana. So a long look is sure only if the
first FIRST_S was closest to the same person and sounds like the last of it (one_voice, SAME_VOICE).

PROBABLY_TOP was locked before it was tested (on a board, three enrolled, 1,093 lines): partners' lines marked Unknown
36.0% -> 28.8%, all lines wrongly named 1.9% -> 2.4%. With one or two enrolled it wasn't tested, so there is no "probably" there.
A cloned voice passes all of this: what needs more than a voice still does.

LOTUS_VOICE_LEVELS=0 turns it all off, without a release: no "probably", no long look.
"""
import concurrent.futures, os, sys, threading, time
from typing import NamedTuple, Optional

SR = 16000
FIRST_S, LONG_S = 3.0, 10.0   # FIRST_S is speaker.KEEP_S (a test keeps them the same)
PROBABLY_TOP = 0.38
PROBABLY_MIN = 3              # people enrolled
# 2026-12-08, public speech with made-up echo and noise, three enrolled, picked on one run, these are from a second: without it 306 of 650
# lines a stranger began and Ana ended were hers; with it 8. It costs most of what the long look finds in one person's lines (96 -> 29).
SAME_VOICE = 0.45
SURE, PROBABLY, UNKNOWN = "sure", "probably", "unknown"
SLOW_MS = 2000                # a long look should be done within this 95 times in 100


def on(): return os.environ.get("LOTUS_VOICE_LEVELS", "1") != "0"


class Reading(NamedTuple):
    look: dict                # identify's answer the line goes by: its name and pid are who it is, when sure
    probably: Optional[str]   # the name to show as "probably ...", for a line that isn't sure
    due: bool                 # a long look could still change this

    @property
    def level(self): return SURE if known(self.look) else PROBABLY if self.probably else UNKNOWN


def one_voice(first, look, last):
    """Whether a line the long look gave to someone is one person's from start to end. All three are identify's answers: on its first
    FIRST_S, on all of it, and on its last (after the first). Too little left after the first to tell: no."""
    a, b = first.get("emb"), last.get("emb")
    if not a or not b or not first.get("scores"): return False
    closest = lambda x: max(x["scores"], key=x["scores"].get)
    return closest(first) == closest(look) and sum(float(a[m] @ b[m]) for m in a) / len(a) >= SAME_VOICE


def known(look):
    """Whether identify named someone: by person id, or by name with voiceprints that have no ids."""
    return bool(look.get("pid") or look.get("name"))


def read(first, dur, long=None, guess=None):
    """A line's Reading. first: identify's answer on its first FIRST_S; dur: the line's length in seconds; long: the long look's
    answer, once there is one. guess: who speaker.likely takes an unnamed line to be from (a person id), if anyone; when it's
    someone else, the line is nobody's, so that Lotus never goes by one person while the line shows another."""
    if known(first) or not on(): return Reading(first, None, False)
    if dur > FIRST_S and long is None: return Reading(first, None, bool(first.get("scores")))   # no scores: nobody is enrolled
    look = first if long is None else long
    return Reading(look, None if known(look) else _probably(look, guess), False)


def _probably(look, guess):
    scores = look.get("scores") or {}
    if look.get("enrolled", len(scores)) < PROBABLY_MIN or look["top"] < PROBABLY_TOP: return None
    if guess and guess != look.get("near"): return None
    return max(scores, key=scores.get)


def shown(ln, reading):
    """The line (listen.py's record) as `reading` has it, changed in place: named, or with "probably". Never both, and a voice
    somebody gave a name keeps that and no "probably"."""
    look = reading.look
    if known(look) and not (ln.get("pid") or ln.get("who")):
        for k in ("guest", "was", "conv_who", "conv_pid", "probably"): ln.pop(k, None)
        ln.update(who=look.get("name"), **{k: look.get(k) for k in ("top", "lead", "spread", "scores")})
        if look.get("pid"): ln["pid"] = look["pid"]
    elif reading.probably and not known(look) and (ln.get("guest") or "Guest ").startswith("Guest "): ln["probably"] = reading.probably
    return ln


def level(ln): return SURE if ln.get("pid") or ln.get("who") else PROBABLY if ln.get("probably") else UNKNOWN


def _low():
    """This thread at the lowest priority, on Linux with one CPU: beside a 3 s look of 213 ms the long one then took 0.9 s, and slowed it
    by nothing. Not with two model threads: the long look took 8.8 s."""
    import speaker
    if sys.platform == "linux" and speaker.THREADS == 1:
        try: os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)
        except OSError: pass


class LongLooks:
    """The long looks, one at a time on a thread of their own. identify: audio -> its answer, matching all it is given. The audio is
    a copy of at most LONG_S in memory, gone once it has been looked at. A hosted machine has one CPU and a look takes over
    a second of it, so at most `most` wait: a new one takes the place of the oldest, whose line stays as it is."""
    def __init__(self, identify, most=3):
        self.identify, self.most = identify, most
        self.pool = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="long-look", initializer=_low)
        self.lock, self.waiting = threading.Lock(), []

    def start(self, pcm, first):
        """first: identify's answer on the line's first FIRST_S. -> a Future of (identify's answer, ms from now until it was there), or cancelled."""
        with self.lock:
            self.waiting = [f for f in self.waiting if not (f.running() or f.done())]
            dropped = self.waiting.pop(0) if len(self.waiting) >= self.most else None
            f = self.pool.submit(self._look, pcm[: int(LONG_S * SR)].copy(), first, time.monotonic())
            self.waiting.append(f)
        if dropped: dropped.cancel()   # outside the lock: it runs the line's own callbacks
        return f

    def _look(self, pcm, first, t0):
        look, n = self.identify(pcm), int(FIRST_S * SR)
        if known(look) and not one_voice(first, look, self.identify(pcm[max(n, len(pcm) - n):])): look = {**look, "name": None, "pid": None}
        return look, round((time.monotonic() - t0) * 1000)


class Counts:
    """One conversation's numbers, for watching how this does: counts only, never a name or a word. line() as a line is
    read, looked() when its long look is done, asked() when Lotus asks who it is."""
    def __init__(self):
        self.lock, self.n = threading.Lock(), dict.fromkeys(
            ("sure_lines", "probably_lines", "none_lines", "long_looks", "long_sure", "long_slow", "long_ms", "asked_who"), 0)

    KEY = {SURE: "sure_lines", PROBABLY: "probably_lines", UNKNOWN: "none_lines"}

    def line(self, level):
        with self.lock: self.n[self.KEY[level]] += 1

    def looked(self, before, after, ms):
        """The line line() counted as `before` (a level) is `after` now."""
        with self.lock:
            self.n[self.KEY[before]] -= 1; self.n[self.KEY[after]] += 1
            self.n["long_looks"] += 1; self.n["long_ms"] += ms
            self.n["long_sure"] += after == SURE; self.n["long_slow"] += ms > SLOW_MS

    def asked(self):
        with self.lock: self.n["asked_who"] += 1

    def props(self):
        with self.lock: return dict(self.n)
