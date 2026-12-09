"""machine/idle.py: when the portal's changes may restart Lotus. No network, no venv needed:

    python3 -m unittest tests.test_idle
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import json, os, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "machine"))
import idle, mute


class Idle(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory(); self.addCleanup(self.d.cleanup)
        self.h = self.d.name; os.makedirs(f"{self.h}/logs")
        p = f"{self.h}/logs/lines-20261117.jsonl"
        open(p, "w").close(); t = time.time() - 600; os.utime(p, (t, t))   # nothing said for 10 minutes

    def test_quiet_room(self):
        self.assertTrue(idle.idle(self.h))

    def test_paused_for_a_call(self):
        """2026-11-17: a call's pause writes no lines, so the room looked quiet and Lotus restarted mid-call."""
        mute.save({**mute.make(60, "recording", "on a call"), "call": "x"}, f"{self.h}/logs/mute.json")
        self.assertFalse(idle.idle(self.h))

    def test_mute_that_ran_out(self):
        m = mute.make(10, "agent", "TV"); m["until"] = "2000-01-01T00:00:00"
        with open(f"{self.h}/logs/mute.json", "w") as f: json.dump(m, f)
        self.assertTrue(idle.idle(self.h))

    def test_busy(self):
        with open(f"{self.h}/logs/workers.json", "w") as f: json.dump({"workers": [{"id": 1}]}, f)
        self.assertFalse(idle.idle(self.h))

    def test_someone_talking(self):
        os.utime(f"{self.h}/logs/lines-20261117.jsonl")
        self.assertFalse(idle.idle(self.h))

    def test_someone_talking_whose_words_arent_this_machines_to_write(self):
        open(f"{self.h}/logs/heard", "w").close()              # listen.py, at each line on a paired machine: no words in it
        self.assertFalse(idle.idle(self.h))
        t = time.time() - 600; os.utime(f"{self.h}/logs/heard", (t, t)); self.assertTrue(idle.idle(self.h))


if __name__ == "__main__":
    unittest.main()
