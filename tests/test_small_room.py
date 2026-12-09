"""Rooms of one or two (docs/managed.md, Contract 3): under three people with voiceprints, the brain is told that an
Unknown or Guest line isn't a guest by default and to ask the host by name before acting on it. Needs the Lotus venv:

    .venv/bin/python -m unittest tests.test_small_room
"""
import _env  # noqa: F401
import io, os, sys, tempfile, unittest
from unittest import mock
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import listener


class SmallRoom(unittest.TestCase):
    def test_a_room_of_one_asks_the_host(self):
        s = listener.small_room(["Ana"], "Ana")
        self.assertIn("## A room of one", s)
        self.assertIn('"Ana, was that you?"', s)
        self.assertIn("never gets anything done", s)
        self.assertIn("A question to you, you may just answer", s)   # to you: not one to someone else (e2e case 5.3)

    def test_a_room_of_two_asks_the_likelier_one(self):
        s = listener.small_room(["Ana", "Ben"], "Ana")
        self.assertIn("## A room of two", s); self.assertIn("more likely of the two", s)

    def test_three_or_more_change_nothing(self):
        self.assertEqual(listener.small_room(["Ana", "Ben", "Cleo"], "Ana"), "")

    def test_nobody_enrolled_is_the_hosts_room(self):
        s = listener.small_room([], "Ana")
        self.assertIn("Nobody here has a voiceprint yet", s); self.assertIn("as Ana", s)

    def test_a_portal_machine_keeps_its_own_rules(self):
        with mock.patch.object(listener, "PARTNER", object()):
            self.assertEqual(listener.small_room(["Ana"], "Ana"), "")

    def test_enrolled_reads_the_voiceprints(self):
        p = os.path.join(tempfile.mkdtemp(), "v.npz")
        np.savez(p, names=np.array(["Ana", "Gone"]), who=np.array([0, 0]), emb_resnet34=np.zeros((2, 256), np.float32),
                 emb_campp=np.zeros((2, 512), np.float32))
        self.assertEqual(listener.enrolled(p), ["Ana"])                  # a name with no rows isn't enrolled
        self.assertEqual(listener.enrolled(os.path.join(tempfile.mkdtemp(), "none.npz")), [])

    def test_a_change_after_the_day_began_is_told_once(self):
        with mock.patch.object(listener, "host", lambda: "Ana"):
            with mock.patch.object(listener, "enrolled", lambda path=None: []): before = listener.room_rules()
            with mock.patch.object(listener, "enrolled", lambda path=None: ["Ana"]):
                rule, note = listener.room_change(before)
                self.assertIn('"Ana, was that you?"', note); self.assertTrue(note.startswith("[automated]"))
                self.assertEqual(listener.room_change(rule), (rule, ""))          # once
            with mock.patch.object(listener, "enrolled", lambda path=None: ["Ana", "Ben", "Cleo"]):
                self.assertIn("no longer applies", listener.room_change(rule)[1])

    def test_the_prompt_carries_it(self):
        with mock.patch.object(listener, "enrolled", lambda path=None: ["Ana"]), mock.patch.object(listener, "host", lambda: "Ana"):
            self.assertIn('"Ana, was that you?"', listener.system_prompt())


if __name__ == "__main__":
    unittest.main()
