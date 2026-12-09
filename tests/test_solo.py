"""The gate in a room of one (listener.Room.solo, Room.score): the person alone with their own phone or browser is
answered without the gate, a room with another voice in it still asks Jev, and a slow Jev wakes Lotus rather than
leaving the line waiting. Without it Lotus can stay on "Listening" in a phone room until it's called by name. Needs
the Lotus venv; no model, board or network:

    .venv/bin/python -m unittest tests.test_solo
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, os, sys, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import listener
from test_speed import FakeSession, room

PHONE = {"device": "Maya's phone", "device_kind": "phone"}
BROWSER = {"device": "Laptop", "device_kind": "browser"}
BOARD = {"device": "Office board", "device_kind": "board"}
ASK = "Show me which of the orders are still waiting for paint? Or just list every order we have open."


def line(text, who="Maya", conv="c1", device=PHONE, **kw):
    return {"t": "2026-12-05T15:42:08", "conv": conv, "who": who, "text": text, **(device or {}), **kw}


class Solo(unittest.TestCase):
    def setUp(self):
        for name, value in (("owner_voice", lambda: "Maya"), ("owner", lambda: "Maya")):
            p = mock.patch.object(listener, name, value); p.start(); self.addCleanup(p.stop)
        self.scored = []

    async def score(self, client, earlier, latest, working_on=()):   # what Jev gave a line like it: under GATE
        self.scored.append(latest["text"])
        return {"addressed": 0.28, "help": 0.2, "job": 0.0}

    def heard(self, r, *lines, score=None):
        async def go():
            with mock.patch.object(listener.gate, "score", score or self.score), mock.patch("builtins.print"):
                for ln in lines:
                    await r.on_line(ln)
                    if r.session: r.session.idle_turn = True   # Lotus's turn on that line is over before the next
                await asyncio.gather(*r.bg)   # the background score of a line Lotus wakes for anyway
        asyncio.run(go())

    def sent(self, r): return [t for t in r.session.sent if ASK in t]

    def test_alone_on_the_phone_an_unnamed_request_wakes(self):
        r = room(); r.session = FakeSession()
        self.heard(r, line("Okay."), line(ASK))
        self.assertEqual(len(self.sent(r)), 1)
        gate = [kw for kind, kw in r.session.events if kind == "gate" and kw["text"] == ASK]
        self.assertEqual((gate[0]["solo"], gate[0]["waking"], gate[0]["addressed"]), (True, True, 0.28))   # still scored and logged

    def test_alone_in_a_browser_too(self):
        r = room(); r.session = FakeSession()
        self.heard(r, line(ASK, device=BROWSER))
        self.assertEqual(len(self.sent(r)), 1)

    def test_an_unnamed_line_of_theirs_wakes(self):
        """In a room of one the owner's short lines often go unnamed: an Unknown line in their conversation is theirs."""
        r = room(); r.session = FakeSession()
        self.heard(r, line("Morning."), line(ASK, who=None))
        self.assertEqual(len(self.sent(r)), 1)

    def test_another_partner_in_the_room_keeps_the_gate(self):
        r = room(); r.session = FakeSession()
        self.heard(r, line("Did you see the numbers?", who="Ben"), line(ASK))
        self.assertEqual(self.sent(r), []); self.assertFalse(r.wake)
        self.assertIn(ASK, self.scored)

    def test_a_guest_voice_keeps_the_gate(self):
        r = room(); r.session = FakeSession()
        self.heard(r, line("Hi."), line("Nice to meet you.", who=None, guest="Guest 1"), line(ASK))
        self.assertEqual(self.sent(r), []); self.assertFalse(r.wake)

    def test_another_partners_line_on_the_phone_keeps_the_gate(self):
        r = room(); r.session = FakeSession()
        self.heard(r, line(ASK, who="Ben"))
        self.assertEqual(self.sent(r), [])

    def test_another_voice_ends_solo_for_the_rest_of_the_conversation(self):
        r = room(); r.session = FakeSession()
        self.heard(r, line("Morning."), line("Hi, I'm Sam.", who=None, guest="Guest 1"), line("Hi Sam."), line(ASK))
        self.assertEqual(self.sent(r), []); self.assertFalse(r.wake)

    def test_a_new_conversation_starts_solo_again(self):
        r = room(); r.session = FakeSession()
        self.heard(r, line("Bye then.", who="Ben"), line("Okay."))
        self.heard(r, line(ASK, conv="c2"))
        self.assertEqual(len(self.sent(r)), 1)

    def test_an_unknown_first_line_counts_as_theirs(self):
        """The owner's own first line in a phone room can come through Unknown (0.334)."""
        r = room(); r.session = FakeSession(); r.conv = "c1"
        self.heard(r, line(ASK, who=None))
        self.assertEqual(len(self.sent(r)), 1)

    def test_the_owner_alone_at_a_board_keeps_the_gate(self):
        """A board is a shared room: the gate was tuned for it. A line with no device (the USB board, a Mac's mic) too."""
        for device in (BOARD, None):
            with self.subTest(device=device):
                r = room(); r.session = FakeSession()
                self.heard(r, line(ASK, device=device))
                self.assertEqual(self.sent(r), []); self.assertFalse(r.wake)

    def test_every_line_unknown_on_their_phone_still_reaches_lotus(self):
        """The voiceprint misses every line: on their own phone the first Unknown line opens the conversation, and the
        request after it wakes Lotus with both."""
        r = room(); r.session = FakeSession()
        self.heard(r, line("Okay, so.", who=None), line(ASK, who=None))
        self.assertEqual(r.conv, "c1")
        self.assertEqual(len(self.sent(r)), 1)
        self.assertTrue(any("Okay, so." in t for t in r.session.sent))

    def test_unknown_lines_on_a_board_still_wait_for_a_partner(self):
        for device in (BOARD, None):
            with self.subTest(device=device):
                r = room(); r.session = FakeSession()
                self.heard(r, line(ASK, who=None, device=device))
                self.assertIsNone(r.conv); self.assertEqual(r.session.sent, []); self.assertEqual(len(r.waiting), 1)

    def test_after_a_guest_an_unknown_line_on_the_phone_waits(self):
        r = room(); r.session = FakeSession()
        self.heard(r, line("Hello there.", who=None, guest="Guest 1"), line(ASK, who=None))
        self.assertIsNone(r.conv); self.assertEqual(r.session.sent, [])

    def test_the_owner_is_whoever_the_voiceprints_name_for_this_machines_person(self):
        """owner_voice unpatched: the name speaker.py gives a line comes from the same voiceprints file, matched by the
        Lotus ID person id the machine is paired to, so a full name there is still the owner's."""
        import tempfile, numpy as np, speaker, wizard
        p = os.path.join(tempfile.mkdtemp(), "voiceprints.npz")
        np.savez(p, names=np.array(["Maya Lee", "Ben"]), person_ids=np.array(["p-maya", "p-ben"]), who=np.array([0, 1]),
                 emb_resnet34=np.zeros((2, 256), np.float32), emb_campp=np.zeros((2, 512), np.float32))
        mock.patch.stopall()
        with mock.patch.object(speaker, "VOICEPRINTS", p), \
             mock.patch.object(wizard, "device", lambda: {"person": {"id": "p-maya", "name": "Maya Lee"}}):
            self.assertEqual(listener.owner_voice(), "Maya Lee")
            r = room(); r.session = FakeSession()
            self.heard(r, line(ASK, who="Maya Lee", pid="p-maya"))
            self.assertEqual(len(self.sent(r)), 1)
            r = room(); r.session = FakeSession()
            self.heard(r, line("Hi.", who="Ben", pid="p-ben"), line(ASK, who="Maya Lee", pid="p-maya"))
            self.assertEqual(self.sent(r), [])

    def test_a_slow_gate_wakes(self):
        async def slow(*a, **k):
            await asyncio.sleep(1); return {"addressed": 0.0, "help": 0.0, "job": 0.0}
        r = room(); r.session = FakeSession()
        t0 = time.time()
        with mock.patch.object(listener, "GATE_S", 0.05):
            self.heard(r, line(ASK, device=BOARD), score=slow)
        self.assertLess(time.time() - t0, 0.5)
        self.assertEqual(len(self.sent(r)), 1)
        self.assertIn(("gate", {"text": ASK, "timeout": 0.05}), r.session.events)

    def test_a_quick_gate_still_decides(self):
        async def quick(*a, **k): return {"addressed": 0.1, "help": 0.0, "job": 0.0}
        r = room(); r.session = FakeSession()
        self.heard(r, line(ASK, device=BOARD), score=quick)
        self.assertEqual(self.sent(r), [])


if __name__ == "__main__":
    unittest.main()
