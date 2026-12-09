"""A teammate's request in someone else's room goes to the teammate's own Mac (docs/managed.md, Contract 2): the host's
Lotus sends it to the relay bridge's local task port (relay_bridge.py, session C's) with the board key, and the answer, or
why there isn't one, comes back to the room. A fake bridge stands in for relay_bridge.py, with its rules: the key in
X-Lotus-Key, and any request with an Origin refused. Needs the Lotus venv:

    .venv/bin/python -m unittest tests.test_teammate
"""
import _env  # noqa: F401
import asyncio, http.server, json, os, sys, tempfile, threading, types, unittest
from unittest import mock
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import listener, wizard


class FakeBridge(http.server.BaseHTTPRequestHandler):
    answer, seen = {"text": "Done: the deck is in your Drive."}, []
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        FakeBridge.seen.append((dict(self.headers), body))
        ok = self.headers.get("X-Lotus-Key") == "boardkey" and "Origin" not in self.headers and self.path == "/task"
        out = json.dumps(FakeBridge.answer if ok else {"error": "forbidden"}).encode()
        self.send_response(200 if ok else 403); self.send_header("Content-Length", str(len(out))); self.end_headers()
        self.wfile.write(out)


def voiceprints(path, people, guests=()):
    """A voiceprints.npz as Lotus ID's sync writes it: names, person_ids, rows, and which are guests (in only through
    the room's code), named as Lotus ID names them (speaker.room_names)."""
    import speaker
    n, names = len(people), speaker.room_names([(p[1], p[0]) for p in people], set(guests))
    np.savez(path, names=np.array([names[p[1]] for p in people]), person_ids=np.array([p[1] for p in people]),
             guests=np.array([int(p[1] in guests) for p in people]),
             who=np.repeat(np.arange(n), 2), emb_resnet34=np.ones((2 * n, 256), np.float32), emb_campp=np.ones((2 * n, 512), np.float32))


class FakeRoom:
    def __init__(self):
        now = __import__("time").time()
        self.pending, self.wake, self.conv = [], False, "20261204-100000"
        self.speakers = {"20261204-100000": {("p-ben", "Ben"): now, ("p-ana", "Ana"): now}, "earlier": {("p-cleo", "Cleo"): now}}
    async def flush(self): pass


class Teammate(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeBridge)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        FakeBridge.seen, FakeBridge.answer = [], {"text": "Done: the deck is in your Drive."}
        self.vp = os.path.join(self.d, "voiceprints.npz")
        voiceprints(self.vp, [("Ana", "p-ana"), ("Ben", "p-ben")])
        dev = {"token": "lotus_dev_x", "person": {"id": "p-ana", "name": "Ana"}}
        self.patches = [mock.patch.object(listener.speaker, "VOICEPRINTS", self.vp), mock.patch.object(listener, "TASK_PORT", self.srv.server_port),
                        mock.patch.object(wizard, "device", lambda: dev), mock.patch.object(listener, "PARTNER", None),
                        mock.patch.object(listener, "save_workers", lambda: None),
                        mock.patch.dict(os.environ, {"LOTUS_BOARD_KEY": "boardkey"})]
        for p in self.patches: p.start()

    def tearDown(self):
        for p in self.patches: p.stop()
        self.srv.shutdown()

    def session(self):
        s = object.__new__(listener.Session)
        s.tasks, s.conv, s.speak, s.events = {}, "20261204-100000", FakeRoom(), []
        s.event = lambda kind, **kw: s.events.append((kind, kw))
        return s

    def run_one(self, person, brief="Find the launch deck in my Drive and share it with the room."):
        s = self.session()
        async def go():
            text = s.hand_to_teammate(person, brief)
            for _ in range(100):
                if s.speak.pending or not s.tasks: break
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.05)
            return text
        return s, asyncio.run(go())

    def test_teammates_are_everyone_but_this_macs_owner(self):
        self.assertEqual(listener.teammates(), {"Ben": "p-ben"})

    def test_a_teammates_request_goes_to_their_mac_and_the_answer_comes_back(self):
        s, text = self.run_one("ben")
        self.assertIn("Sent to Ben's own Mac (t1)", text)          # their name as their voiceprint has it
        headers, body = FakeBridge.seen[0]
        self.assertEqual((body["person"], body["room"]), ("p-ben", "20261204-100000"))
        self.assertIn("launch deck", body["brief"]); self.assertTrue(body["id"])
        self.assertEqual(headers["X-Lotus-Key"], "boardkey"); self.assertNotIn("Origin", headers)
        self.assertEqual(s.speak.pending, [(None, "[automated] Ben's Mac (t1) did it: Done: the deck is in your Drive.")])
        self.assertTrue(s.speak.wake); self.assertEqual(s.tasks, {})
        self.assertNotIn("t1", listener.RUNNING)                           # restart.sh no longer waits for it

    def test_their_mac_offline_is_held_not_done_here(self):
        FakeBridge.answer = {"error": "offline"}
        s, _ = self.run_one("Ben")
        note = s.speak.pending[0][1]
        self.assertIn("Ben's Mac isn't online", note); self.assertIn("holding it", note); self.assertIn("Don't do it here instead", note)

    def test_not_on_a_team(self):
        FakeBridge.answer = {"error": "not-a-teammate"}
        self.assertIn("isn't in this Lotus's people", self.run_one("Ben")[0].speak.pending[0][1])

    def test_their_lotus_says_why_it_couldnt(self):
        # their Lotus got it and gave its own reason (a lost sign-in): that reason is passed on, not "on the way to"
        FakeBridge.answer = {"error": "Not logged in · Please run /login"}
        note = self.run_one("Ben")[0].speak.pending[0][1]
        self.assertIn("got the request but couldn't do it", note); self.assertIn("Not logged in", note)
        self.assertNotIn("on the way to", note); self.assertIn("Don't do it here instead", note)

    def test_their_lotus_takes_no_requests(self):
        FakeBridge.answer = {"error": "unavailable"}
        self.assertIn("can't take requests from other rooms", self.run_one("Ben")[0].speak.pending[0][1])

    def test_no_bridge_running(self):
        self.srv.shutdown(); self.srv.server_close()
        self.assertIn("isn't connected to the relay", self.run_one("Ben")[0].speak.pending[0][1])

    def test_a_guest_or_the_owner_is_never_sent(self):
        for who in ("Guest 1", "Unknown", "Ana", "Priya"):
            s, text = self.run_one(who)
            self.assertTrue(text.startswith("Not sent"), who); self.assertEqual(FakeBridge.seen, [])

    def test_only_when_they_themselves_were_heard_asking(self):
        import time
        s = self.session(); s.speak.speakers = {"20261204-100000": {("p-ana", "Ana"): time.time()}, "earlier": {("p-ben", "Ben"): time.time()}}
        self.assertIn("hasn't spoken", s.hand_to_teammate("Ben", "share the deck"))   # Ben spoke only in another conversation
        s.speak.speakers["20261204-100000"]["p-ben", "Ben"] = time.time() - 600
        self.assertIn("hasn't spoken", s.hand_to_teammate("Ben", "share the deck"))   # ...or ten minutes ago
        s.speak.speakers["20261204-100000"]["p-ben", "Ben"] = time.time(); s.speak.conv = None
        self.assertIn("hasn't spoken", s.hand_to_teammate("Ben", "share the deck"))   # the conversation has ended
        self.assertEqual(FakeBridge.seen, [])

    def test_unpaired_says_so(self):
        with mock.patch.object(wizard, "device", lambda: {}):
            self.assertIn("isn't paired", self.session().hand_to_teammate("Ben", "x"))

    def test_the_bridge_refuses_without_the_key(self):
        with mock.patch.dict(os.environ, {"LOTUS_BOARD_KEY": "wrong"}):
            self.assertEqual(listener.send_to_teammate("p-ben", "x"), {"error": "forbidden"})

    def test_only_a_paired_mac_gets_the_rule_and_pairing_later_is_told(self):
        self.assertIn("teammate_task", listener.teammate_rule()); self.assertIn("Ben", listener.teammate_rule())
        with mock.patch.object(wizard, "device", lambda: {}):
            self.assertEqual(listener.teammate_rule(), ""); self.assertFalse(listener.paired())
            before = listener.room_rules()
        rule, note = listener.room_change(before)                                  # paired after the day began
        self.assertIn("teammate_task", note)

    def test_the_small_room_rule_ending_is_said_on_a_paired_mac(self):
        voiceprints(self.vp, [("Ana", "p-ana"), ("Ben", "p-ben")])
        before = listener.room_rules()
        self.assertTrue(before[0])                                                 # two people: the small-room rule is on
        voiceprints(self.vp, [("Ana", "p-ana"), ("Ben", "p-ben"), ("Cleo", "p-cleo")])
        os.utime(self.vp, (1, 2))                                                  # a new mtime for the cache
        rule, note = listener.room_change(before)
        self.assertEqual(rule[0], ""); self.assertIn("no longer applies", note); self.assertIn("Cleo", note)


if __name__ == "__main__":
    unittest.main()
