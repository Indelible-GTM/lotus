"""How sure Lotus is of who said a line (voicelevels.py), read from the real speaker.identify with made-up voices.

    .venv/bin/python -m unittest discover -s tests -p test_voicelevels.py
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import os, sys, threading, time, unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import speaker, voicelevels as vl

SR = speaker.SR


def look(*scores, dur=3.0):
    """identify's answer for a voice with these scores against Ana, Bo, Cy..., by its real rule: each person's voiceprint is
    an axis, and the voice has that much of each."""
    s = object.__new__(speaker.SpeakerID); n = len(scores)
    s.checked, s.names, s.ids, s.have = time.time(), ["Ana", "Bo", "Cy", "Di"][:n], [f"p-{i}" for i in range(n)], list(range(n))
    s.cent = {m: list(np.eye(n + 1)[:n]) for m in speaker.MODELS}
    v = np.array([*scores, np.sqrt(1 - sum(x * x for x in scores))])
    s.embed = lambda pcm: {m: v for m in speaker.MODELS}
    out = s.identify(np.zeros(int(dur * SR), np.int16))
    if n and dur >= 0.5: out.setdefault("near", f"p-{int(np.argmax(scores))}")   # who-was-there's identify gives it itself
    return out


class Levels(unittest.TestCase):
    def test_the_first_look_is_as_long_as_identifys(self):
        self.assertEqual(vl.FIRST_S, speaker.KEEP_S)

    def test_sure_is_identifys_own_rule(self):
        r = vl.read(look(.62, .20, .10), 3.0)
        self.assertEqual((r.level, r.look["name"], r.probably, r.due), (vl.SURE, "Ana", None, False))

    def test_sure_by_person_id_alone(self):
        self.assertEqual(vl.read({"name": None, "pid": "p-9"}, 2.0).level, vl.SURE)

    def test_probably_names_the_line_and_nobody_to_act_for(self):
        r = vl.read(look(.30, .42, .25), 2.5)
        self.assertEqual((r.level, r.probably, r.due), (vl.PROBABLY, "Bo", False))
        self.assertIsNone(r.look["name"]); self.assertIsNone(r.look.get("pid"))

    def test_the_bar_for_probably(self):
        self.assertEqual(vl.read(look(.38, .30, .25), 3.0).level, vl.PROBABLY)
        self.assertEqual(vl.read(look(.37, .30, .25), 3.0).level, vl.UNKNOWN)

    def test_a_stranger_is_unknown(self):
        self.assertEqual(vl.read(look(.15, .12, .10), 3.0).level, vl.UNKNOWN)

    def test_two_voices_at_once_are_unknown(self):
        """A little like Ana and nothing like the others: the spread alone would carry it over identify's bar."""
        r = vl.read(look(.33, .08, .01), 3.0)
        self.assertGreaterEqual(r.look["value"], speaker.BAR); self.assertEqual(r.level, vl.UNKNOWN)

    def test_one_or_two_enrolled_have_no_probably(self):
        for scores in ((.43,), (.43, .10), (.50, .46)):
            with self.subTest(scores): self.assertEqual(vl.read(look(*scores), 3.0).level, vl.UNKNOWN)
        self.assertEqual(vl.read(look(.50), 3.0).level, vl.SURE)
        self.assertEqual(vl.read(look(.50, .10), 3.0).level, vl.SURE)

    def test_a_line_too_short_to_score(self):
        r = vl.read(look(.62, .20, .10, dur=0.3), 0.3)
        self.assertEqual((r.level, r.due), (vl.UNKNOWN, False))

    def test_another_guess_at_the_line_that_disagrees_leaves_it_unknown(self):
        bo = look(.30, .42, .25)
        self.assertEqual(vl.read(bo, 2.5, guess="p-1").probably, "Bo")
        self.assertIsNone(vl.read(bo, 2.5, guess="p-0").probably)


class LongLook(unittest.TestCase):
    def test_due_only_for_a_longer_line_that_isnt_sure(self):
        unsure, sure = look(.42, .35, .30), look(.62, .20, .10)
        self.assertTrue(vl.read(unsure, 6.0).due)
        self.assertFalse(vl.read(unsure, 3.0).due)
        self.assertFalse(vl.read(sure, 6.0).due)
        self.assertFalse(vl.read(look(), 6.0).due)   # nobody enrolled

    def test_one_or_two_enrolled_get_one_too(self):
        r = vl.read(look(.42), 6.0)
        self.assertTrue(r.due); self.assertEqual(vl.read(look(.42), 6.0, long=look(.50)).level, vl.SURE)

    def test_a_longer_line_isnt_probably_anyone_before_it(self):
        self.assertEqual(vl.read(look(.42, .35, .30), 6.0).level, vl.UNKNOWN)

    def test_it_can_make_the_line_sure_probably_or_neither(self):
        first = look(.36, .30, .30)
        for long, level in ((look(.62, .20, .10), vl.SURE), (look(.40, .32, .30), vl.PROBABLY), (look(.30, .28, .25), vl.UNKNOWN)):
            with self.subTest(level):
                r = vl.read(first, 6.0, long)
                self.assertEqual((r.level, r.due), (level, False)); self.assertIs(r.look, long)

    def test_it_never_takes_sure_away(self):
        self.assertEqual(vl.read(look(.62, .20, .10), 6.0, long=look(.10, .10, .10)).level, vl.SURE)

    def test_off(self):
        with mock.patch.dict(os.environ, LOTUS_VOICE_LEVELS="0"):
            r = vl.read(look(.42, .35, .30), 2.5)
            self.assertEqual((r.level, r.probably), (vl.UNKNOWN, None))
            self.assertFalse(vl.read(look(.42, .35, .30), 6.0).due)
            self.assertEqual(vl.read(look(.62, .20, .10), 6.0).level, vl.SURE)


class Looks(unittest.TestCase):
    def looks(self, identify, **kw):
        l = vl.LongLooks(identify, **kw); self.addCleanup(l.pool.shutdown); return l

    def test_it_looks_at_ten_seconds_at_most_of_a_copy(self):
        seen = []
        whole = np.arange(15 * SR, dtype=np.int32).astype(np.int16)
        self.looks(lambda pcm: seen.append((len(pcm), pcm.base is None)) or {}).start(whole, {}).result(5)
        self.assertEqual(seen, [(10 * SR, True)])

    def test_starting_one_doesnt_wait_for_it(self):
        go = threading.Event(); self.addCleanup(go.set)
        f = self.looks(lambda pcm: go.wait(5) and {"top": .2}).start(np.zeros(SR, np.int16), {})
        self.assertFalse(f.done()); go.set()
        self.assertEqual(f.result(5)[0], {"top": .2})

    def test_the_time_includes_the_wait_for_the_one_before(self):
        l = self.looks(lambda pcm: time.sleep(0.1) or {})
        a, b = l.start(np.zeros(SR, np.int16), {}), l.start(np.zeros(SR, np.int16), {})
        self.assertGreaterEqual(a.result(5)[1], 95); self.assertGreaterEqual(b.result(5)[1], 190)

    def test_a_new_one_takes_the_place_of_the_oldest_waiting(self):
        go, started = threading.Event(), threading.Event(); self.addCleanup(go.set)
        l = self.looks(lambda pcm: started.set() or go.wait(5) and {"n": len(pcm)}, most=2)
        first = l.start(np.zeros(1, np.int16), {}); self.assertTrue(started.wait(5))
        old, b, c = [l.start(np.zeros(n, np.int16), {}) for n in (2, 3, 4)]
        self.assertTrue(old.cancelled()); go.set()
        self.assertEqual([f.result(5)[0]["n"] for f in (first, b, c)], [1, 3, 4])

    def test_one_that_fails_doesnt_stop_the_next(self):
        l = self.looks(lambda pcm: {"ok": 1 // len(pcm)})
        with self.assertRaises(ZeroDivisionError): l.start(np.zeros(0, np.int16), {}).result(5)
        self.assertEqual(l.start(np.zeros(1, np.int16), {}).result(5)[0], {"ok": 1})


class TwoPeople(unittest.TestCase):
    """A guest begins a line and Ana ends it: as a whole it sounds like Ana. Then nobody is sure."""
    ANA, GUEST = np.array([1.0, 0.0]), np.array([0.2, 0.98])

    def said(self, begins, ends, first, seconds=8):
        pcm = np.zeros(seconds * SR, np.int16); pcm[3 * SR:] = 1; parts = []
        def identify(x):
            if len(x) == len(pcm): return {"name": "Ana", "pid": "p-ana", "top": .6, "scores": {"Ana": .6, "Ben": .2, "Cy": .1}}
            parts.append((len(x), int(x.min()))); return {"emb": {"m": ends}} if len(x) >= SR else {}
        l = vl.LongLooks(identify); self.addCleanup(l.pool.shutdown)
        self.got = l.start(pcm, {"emb": {"m": begins}, "scores": first}).result(5)[0]; self.parts = parts
        return self.got["name"], self.got["pid"]

    def test_one_person_all_the_way_is_sure(self):
        self.assertEqual(self.said(self.ANA, self.ANA, {"Ana": .33, "Ben": .2}), ("Ana", "p-ana")); self.assertEqual(self.parts, [(3 * SR, 1)])

    def test_another_voice_at_the_start_isnt(self):
        self.assertEqual(self.said(self.GUEST, self.ANA, {"Ana": .33, "Ben": .2}), (None, None)); self.assertEqual(self.got["top"], .6)

    def test_nor_a_start_closest_to_someone_else(self):
        self.assertEqual(self.said(self.ANA, self.ANA, {"Ana": .2, "Ben": .33}), (None, None))

    def test_nor_one_with_too_little_left_to_compare(self):
        pcm = np.zeros(int(3.2 * SR), np.int16)
        l = vl.LongLooks(lambda x: {"name": "Ana", "pid": "p-ana", "scores": {"Ana": .6}} if len(x) == len(pcm) else {}); self.addCleanup(l.pool.shutdown)
        self.assertIsNone(l.start(pcm, {"emb": {"m": self.ANA}, "scores": {"Ana": .3}}).result(5)[0]["name"])


class Count(unittest.TestCase):
    def test_a_conversation(self):
        c, sure, unsure = vl.Counts(), look(.62, .20, .10), look(.36, .30, .30)
        c.line(vl.read(sure, 2.0).level); c.line(vl.read(look(.42, .35, .30), 2.0).level); c.line(vl.read(look(.1, .1, .1), 2.0).level)
        for long, ms in ((sure, 1500), (unsure, 2500)):
            before = vl.read(unsure, 6.0).level; c.line(before); c.looked(before, vl.read(unsure, 6.0, long).level, ms)
        c.asked()
        self.assertEqual(c.props(), {"sure_lines": 2, "probably_lines": 1, "none_lines": 2, "long_looks": 2, "long_sure": 1,
                                     "long_slow": 1, "long_ms": 4000, "asked_who": 1})

    def test_numbers_only(self):
        c = vl.Counts(); c.line(vl.read(look(.30, .42, .25), 2.5).level)
        self.assertTrue(all(type(v) is int for v in c.props().values()))


if __name__ == "__main__":
    unittest.main()
