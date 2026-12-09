"""The board's LED ring, server side (board.py): which state wins, what the log files say, and what goes down the socket.
No board or network:

    .venv/bin/python -m unittest tests.test_board_led
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, json, os, sys, tempfile, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import board, mute


def board_stop(w):
    """Ends a test's board.Wifi event loop: its keep_status loop would otherwise go on calling board.status, which a later
    test points at its own status file (the relay tests flaked on GitHub's runners that way)."""
    w.loop.call_soon_threadsafe(w.loop.stop)


class State(unittest.TestCase):
    def test_idle_by_default(self):
        self.assertEqual(board.led_state(), "idle")

    def test_priority(self):
        self.assertEqual(board.led_state(work=True), "work")
        self.assertEqual(board.led_state(work=True, addressed=True), "addressed")
        self.assertEqual(board.led_state(addressed=True, mute="agent"), "muted")
        self.assertEqual(board.led_state(addressed=True, mute="recording"), "private")
        self.assertEqual(board.led_state(mute="recording", trouble=True), "trouble")


class Inputs(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        p = mock.patch.object(board, "LOGS", self.dir); p.start(); self.addCleanup(p.stop)

    def put(self, name, obj):
        with open(os.path.join(self.dir, name), "w") as f: json.dump(obj, f)

    def test_no_files(self):
        self.assertEqual(board.led_inputs(), {"mute": None, "work": False, "trouble": False})

    def test_mute_and_workers(self):
        mute.save(mute.make(30, "recording", "a private call"), os.path.join(self.dir, "mute.json"))
        self.put("workers.json", {"pid": 1, "workers": {"t1": "drafting the email (started 10:00)"}})
        self.assertEqual(board.led_inputs(), {"mute": "recording", "work": True, "trouble": False})

    def test_no_workers(self):
        self.put("workers.json", {"pid": 1, "workers": {}})
        self.assertFalse(board.led_inputs()["work"])

    def test_groq_failing(self):
        self.put("groq.json", {"fails": 2, "at": 0, "error": "x"})
        self.assertFalse(board.led_inputs()["trouble"])
        self.put("groq.json", {"fails": 3, "at": 0, "error": "x"})
        self.assertTrue(board.led_inputs()["trouble"])

    def test_stuck_turn(self):
        now = time.time()
        self.put("turn.json", {"sent": now - 60})
        self.assertFalse(board.led_inputs(now)["trouble"])
        self.put("turn.json", {"sent": now - board.TURN_S})
        self.assertTrue(board.led_inputs(now)["trouble"])


class Lights(unittest.TestCase):
    """Wifi.lights against a fake socket, on a fake clock. Each step runs while lights() waits: if it called led(), the
    wait ends at once (10 ms on the clock), else after its 2 s timeout."""
    def run_lights(self, steps, fail=0):
        wifi = object.__new__(board.Wifi)
        wifi.addressed_at, wifi.lit = 0.0, asyncio.Event()
        wifi.loop = mock.Mock(call_soon_threadsafe=lambda f: f())
        sent, clock, fails = [], [1000.0], [fail]
        class WS:
            async def send_str(self, s):
                if fails[0]: fails[0] -= 1; raise ConnectionResetError
                sent.append(s)
        async def wait_for(aw, timeout):
            aw.close()
            if not steps: raise asyncio.CancelledError
            steps.pop(0)(wifi)
            clock[0] += 0.01 if wifi.lit.is_set() else timeout
        with mock.patch.object(board.time, "time", lambda: clock[0]), \
             mock.patch.object(board.asyncio, "wait_for", wait_for), \
             mock.patch.object(board, "led_inputs", lambda now=None: {"mute": None, "work": False, "trouble": False}):
            with self.assertRaises(asyncio.CancelledError): asyncio.run(wifi.lights(WS()))
        return sent

    nothing = staticmethod(lambda w: None)

    def test_sends_at_once_then_on_change(self):
        sent = self.run_lights([self.nothing, lambda w: w.led(addressed=True), self.nothing,
                                lambda w: w.led(addressed=False), self.nothing])
        self.assertEqual(sent, ["led:idle", "led:addressed", "led:idle"])

    def test_resends_every_10_s(self):
        self.assertEqual(self.run_lights([self.nothing] * 10), ["led:idle"] * 3)   # 20 s

    def test_addressed_runs_out(self):
        sent = self.run_lights([lambda w: w.led(addressed=True)] + [self.nothing] * int(board.ADDRESSED_S / 2 + 1))
        changes = [s for i, s in enumerate(sent) if i == 0 or s != sent[i - 1]]   # it's also resent every 10 s meanwhile
        self.assertEqual(changes, ["led:idle", "led:addressed", "led:idle"])

    def test_a_failed_send_is_tried_again(self):
        with mock.patch("builtins.print"): sent = self.run_lights([self.nothing], fail=1)
        self.assertEqual(sent, ["led:idle"])


class DeadSocket(unittest.TestCase):
    """A board that vanished leaves a socket that never answers. Its reconnect must still get through at once (on
    2026-11-30 the old socket was closed politely, which waited on the dead one, and the board blinked red, offline)."""

    def test_reconnect_replaces_a_dead_socket(self):
        import base64, socket, aiohttp
        with socket.socket() as s: s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
        with mock.patch.dict(os.environ, {"LOTUS_BOARD_KEY": "k"}), mock.patch.object(board, "status", lambda *a: None):
            w = board.Wifi(port)
        self.addCleanup(board_stop, w)
        # A: handshake by hand, then never read or answer again, like a board that lost its Wi-Fi
        dead = socket.create_connection(("127.0.0.1", port))
        dead.sendall((f"GET /board?key=k HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.assertIn(b"101", dead.recv(1024))
        for _ in range(50):
            if w.ws is not None: break
            time.sleep(0.05)
        self.assertIsNotNone(w.ws)

        async def never(*a, **k): await asyncio.Event().wait()
        w.ws.close = never   # as on Fly: the proxy stopped reading, so a polite close waits forever on a full buffer

        async def reconnect():   # B: the board coming back; it must hear its LED state within 3 s
            async with aiohttp.ClientSession() as http:
                async with http.ws_connect(f"http://127.0.0.1:{port}/board?key=k") as ws:
                    m = await asyncio.wait_for(ws.receive(), 3)
                    return m.data, w.ws._heartbeat
        t0 = time.time()
        data, heartbeat = asyncio.run(reconnect())
        self.assertTrue(str(data).startswith("led:"))
        self.assertLess(time.time() - t0, 3)
        self.assertEqual(heartbeat, board.HEARTBEAT_S)
        dead.close()


if __name__ == "__main__":
    unittest.main()
