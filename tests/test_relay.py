"""The relay (relay/relay.py) and the Mac's bridge (relay_bridge.py), on localhost: who gets in, how a page reaches its
host's Mac, the newest page winning, tasks between teammates, and a room end to end through the real board.Wifi (a page
sending PCM and Opus, Lotus's voice and LED state coming back, a real board taking over). No network:

    .venv/bin/python -m unittest tests.test_relay
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, base64, contextlib, json, os, sys, tempfile, time, types, unittest
from unittest import mock

import aiohttp, numpy as np
from aiohttp import web

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "relay"))
import board, relay_bridge
try: import relay
except ImportError: raise unittest.SkipTest("relay/ isn't in this tree")
from test_board_pcm import decoded, free_port, opus_packets, tone


def board_stop(w):
    """Ends a test's board.Wifi event loop: its keep_status loop would otherwise go on calling board.status, which a later
    test points at its own status file (the relay tests flaked on GitHub's runners that way)."""
    w.loop.call_soon_threadsafe(w.loop.stop)


TOKENS = {"mac-a": {"person_id": "ana", "kind": "mac", "name": "Ana's Mac", "teams": ["t1"]},
          "phone-a": {"person_id": "ana", "kind": "phone", "name": "Ana's iPhone", "teams": ["t1"]},
          "tab-a": {"person_id": "ana", "kind": "browser", "name": "Ana's MacBook", "teams": ["t1"]},
          "mac-b": {"person_id": "ben", "kind": "mac", "name": "Ben's Mac", "teams": ["t1"]},
          "mac-c": {"person_id": "cy", "kind": "mac", "name": "Cy's Mac", "teams": ["t2"]},
          "board-a": {"person_id": "ana", "kind": "board", "name": "Ana's board", "teams": ["t1"]},
          "phone-b": {"person_id": "ben", "kind": "phone", "name": "Ben's iPhone", "teams": ["t1"]}}


async def serve(app):
    """Runs an aiohttp app on a free localhost port: (runner, http url)."""
    runner = web.AppRunner(app, access_log=None); await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0); await site.start()
    return runner, f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"


async def start_relay(tokens=None, **kw):
    r = relay.Relay(tokens or relay.Tokens(url="", dev=json.loads(json.dumps(TOKENS))), **kw)
    runner, url = await serve(r.app())
    return r, runner, url


async def hello(s, url, token):
    ws = await s.ws_connect(url)
    await ws.send_str(json.dumps({"type": "hello", "token": token, "seals": True}))   # as a bridge says now (relay.Mac.seals)
    return ws


async def until(cond):
    for _ in range(100):
        if cond(): return
        await asyncio.sleep(0.02)


def bridge(url, token, **kw):
    return relay_bridge.Bridge(token=token, relay=url.replace("http", "ws"), board_key="k", **kw)


async def control(ws, timeout=3):
    """The next control message (JSON) on ws, skipping audio and board text."""
    end = time.time() + timeout
    while time.time() < end:
        m = await ws.receive(timeout=end - time.time())
        if m.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING): return {"closed": True}
        if m.type == aiohttp.WSMsgType.TEXT and m.data.startswith("{") and (d := json.loads(m.data)).get("type") != "guest_jobs": return d   # test_guest.py has those
    raise asyncio.TimeoutError


class Routing(unittest.TestCase):
    """The relay alone, with fake Macs and pages."""
    def run_async(self, f):
        async def go():
            r, runner, url = await start_relay()
            self.url = url
            async with aiohttp.ClientSession() as s:
                async def sock(path, token): return await hello(s, url + path, token)
                try: await f(r, sock)
                finally: await runner.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())

    def test_shutdown_closes_every_socket(self):
        """A relay that stops (a restart, a deploy) closes its sockets as going away, so a page, a board and a bridge
        reconnect at once rather than when their heartbeat gives up."""
        async def go():
            r, runner, url = await start_relay()
            async with aiohttp.ClientSession() as s:
                mac = await hello(s, url + "/mac", "mac-a"); await asyncio.sleep(0.05)
                page = await hello(s, url + "/room", "phone-a")
                o = await control(mac); await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
                self.assertEqual(await control(page), {"type": "ready"})
                waiting = await hello(s, url + "/mac", "mac-c")   # connected, in no room
                t = time.time(); await runner.cleanup()
                for ws in (mac, page, waiting):
                    m = await ws.receive(timeout=2)
                    while m.type == aiohttp.WSMsgType.TEXT: m = await ws.receive(timeout=2)   # "ended" and the like
                    self.assertIn(m.type, (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING))
                self.assertLess(time.time() - t, 2)
        with mock.patch("builtins.print"): asyncio.run(go())

    def test_shutdown_cuts_a_board_off_without_a_close_frame(self):
        """Its firmware stops for good at a close frame. In a room or waiting for one, over a raw socket: what it is sent
        last is never a close (opcode 8), and the connection ends at once."""
        async def board(url, token):
            host, port = url.split("//")[1].split(":")
            rd, wr = await asyncio.open_connection(host, int(port))
            wr.write((f"GET /board?key={token} HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {base64.b64encode(bytes(16)).decode()}\r\n\r\n").encode())
            self.assertIn(b"101", await rd.readuntil(b"\r\n\r\n"))
            return rd, wr
        async def opcodes(rd):
            got = []
            with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
                while True:
                    h = await rd.readexactly(2); got.append(h[0] & 15); await rd.readexactly(h[1] & 127)
            return got
        for seated in (True, False):
            async def go():
                r, runner, url = await start_relay()
                async with aiohttp.ClientSession() as s:
                    if seated: mac = await hello(s, url + "/mac", "mac-a"); await until(lambda: "ana" in r.macs)
                    rd, wr = await board(url, "board-a")
                    if seated:
                        o = await control(mac); await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
                        await until(lambda: r.mac_of("ana").room); self.assertTrue(r.mac_of("ana").room.board)
                    else: await until(lambda: any(isinstance(c, relay.Board) for c in r.conns))
                    end = asyncio.ensure_future(runner.cleanup())
                    self.assertNotIn(8, await asyncio.wait_for(opcodes(rd), 1.5))
                    await end; wr.close()
            with self.subTest(seated=seated), mock.patch("builtins.print"): asyncio.run(go())

    def test_bad_token_denied(self):
        async def f(r, sock):
            ws = await sock("/mac", "nope")
            self.assertEqual(await control(ws), {"type": "denied"})
            self.assertEqual(r.macs, {})
        self.run_async(f)

    def test_only_a_mac_may_be_a_mac(self):
        """A phone's token on the Mac socket would take its person's rooms and teammates' tasks: refused."""
        async def f(r, sock):
            self.assertEqual(await control(await sock("/mac", "phone-a")), {"type": "denied"})
            self.assertEqual(r.macs, {})
        self.run_async(f)

    def test_not_an_object(self):
        async def f(r, sock):
            ws = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
            await ws.send_str("[]"); await ws.send_str('{"type": "task", "id": ["x"], "person": ["ben"]}')
            await ws.send_str('{"type": "result", "id": {"a": 1}}')
            await asyncio.sleep(0.05)
            self.assertIn("ana", r.macs)   # still connected
            async with aiohttp.ClientSession() as s:
                raw = await s.ws_connect(self.url + "/room"); await raw.send_str("[1]")
                self.assertEqual(await control(raw), {"type": "denied"})
        self.run_async(f)

    def test_no_mac_offline(self):
        async def f(r, sock):
            self.assertEqual(await control(await sock("/room", "phone-a")), {"type": "offline"})
        self.run_async(f)

    def test_room_both_ways(self):
        async def f(r, sock):
            mac = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
            page = await sock("/room", "phone-a")
            o = await control(mac)
            self.assertEqual((o["type"], o["device"], o["kind"]), ("open", "Ana's iPhone", "phone"))
            await page.send_bytes(b"early")                    # before the Mac accepted: dropped
            await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
            self.assertEqual(await control(page), {"type": "ready"})
            await page.send_str("codec:pcm"); await page.send_bytes(b"\1" * 640)
            await page.send_str('{"type": "accept", "room": "x"}')   # a page can't send control messages on
            self.assertEqual((await mac.receive()).data, "codec:pcm")
            self.assertEqual((await mac.receive()).data, b"\1" * 640)
            await mac.send_str("led:addressed"); await mac.send_bytes(b"\2" * 640)
            self.assertEqual((await page.receive()).data, "led:addressed")
            self.assertEqual((await page.receive()).data, b"\2" * 640)
            await page.close()
            self.assertEqual(await control(mac), {"type": "close", "room": o["room"]})
        self.run_async(f)

    def test_page_notes(self):
        """What Lotus owes the room, and what it's working on, go from the machine to its page (only those fields), never
        to a board; other JSON from the machine stays with the relay."""
        async def f(r, sock):
            mac = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
            page = await sock("/room", "phone-a")
            o = await control(mac); await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
            self.assertEqual(await control(page), {"type": "ready"})
            await mac.send_str(json.dumps({"type": "people", "alone": 1, "people": [{"name": "Dev", "at": 1765000000.5, "code": True, "person": "p9"}, "x", {"name": None, "at": "soon"}]}))
            self.assertEqual(await control(page), {"type": "people", "alone": False, "people": [{"name": "Dev", "at": 1765000000.5, "code": True}, {"name": "", "at": 0, "code": False}]})   # names, never ids
            await mac.send_str(json.dumps({"type": "owed", "to": "Priya", "text": "17 since October.", "extra": 1}))
            self.assertEqual(await control(page), {"type": "owed", "to": "Priya", "text": "17 since October."})
            await mac.send_str(json.dumps({"type": "owed", "to": "Priya", "text": "17.", "until": 1765000000.5}))   # the page's end for it
            self.assertEqual(await control(page), {"type": "owed", "to": "Priya", "text": "17.", "until": 1765000000.5})
            await mac.send_str(json.dumps({"type": "owed", "to": "Priya", "text": "17.", "until": "soon"}))
            self.assertEqual(await control(page), {"type": "owed", "to": "Priya", "text": "17."})
            await mac.send_str(json.dumps({"type": "working", "what": ["Count Ben's leads", 7]}))
            self.assertEqual(await control(page), {"type": "working", "what": ["Count Ben's leads", "7"]})
            await mac.send_str(json.dumps({"type": "working", "what": "not a list"}))
            self.assertEqual(await control(page), {"type": "working", "what": []})
            cards = [{"id": "c1", "kind": "connect", "name": "homeserver", "why": "to read messages", "where": "https://example.test/h",
                      "fields": [{"env": "HOMESERVER_PASSWORD", "label": "Password", "secret": True, "value": "made-up"}], "at": 1, "until": 2},
                     {"id": "c2", "kind": "signin", "tool": "faketool", "url": "https://example.test/device", "code": "WXYZ-1234",
                      "until": float("nan")},   # not a time: left out
                     {"id": "c3", "kind": "show", "title": "Download", "link": "javascript:alert(1)", "steps": ["Open it", 5], "until": True},
                     {"id": "c4", "kind": "signin", "tool": "x", "url": "http://example.test"},   # no https link: dropped
                     {"id": "c6", "kind": "add", "name": "Ben", "email": "ben@example.com", "token": "made-up"},
                     {"id": "c5", "kind": "script"}, "not a card"]
            await mac.send_str(json.dumps({"type": "screen", "cards": cards}))
            self.assertEqual(await control(page), {"type": "screen", "cards": [
                {"id": "c1", "kind": "connect", "until": 2, "name": "homeserver", "why": "to read messages", "where": "https://example.test/h",
                 "fields": [{"env": "HOMESERVER_PASSWORD", "label": "Password", "secret": True}]},   # its end, as a number
                {"id": "c2", "kind": "signin", "tool": "faketool", "url": "https://example.test/device", "code": "WXYZ-1234"},
                {"id": "c3", "kind": "show", "title": "Download", "text": "", "link": None, "steps": ["Open it", "5"]},
                {"id": "c6", "kind": "add", "name": "Ben", "email": "ben@example.com"}]})
            u = "https://example.test/doc"
            await mac.send_str(json.dumps({"type": "screen", "cards": [   # words, a finished job, a link they gave, the list
                {"id": "d1", "kind": "show", "title": "Email", "text": "Hi Ben,\n\n" + "x" * 3000, "html": "<b>", "at": 5},
                {"id": "d2", "kind": "done", "title": "Brief", "link": u, "at": 6, "pop": 7.5, "until": 9, "summary": "made-up"},
                {"id": "d3", "kind": "done", "title": "No link", "link": "javascript:alert(1)"}, {"id": "d4", "kind": "given", "link": "http://example.test"},
                {"id": "d5", "kind": "given", "link": u, "at": "now", "until": 10 ** 400, "who": "made-up"}, {"id": "d6", "kind": "finished", "title": "made-up", "until": 9}]}))
            self.assertEqual(await control(page), {"type": "screen", "cards": [
                {"id": "d1", "kind": "show", "title": "Email", "text": ("Hi Ben,\n\n" + "x" * 3000)[:2000], "link": None, "steps": [], "at": 5},
                {"id": "d2", "kind": "done", "title": "Brief", "link": u, "at": 6, "pop": 7.5, "until": 9},
                {"id": "d5", "kind": "given", "link": u}, {"id": "d6", "kind": "finished", "until": 9}]})
            many = [{"id": f"m{i}", "kind": "finished"} for i in range(40)]
            await mac.send_str(json.dumps({"type": "screen", "cards": many}))   # oldest first: a new sign-in card is never the one left out
            self.assertEqual([c["id"] for c in (await control(page))["cards"]], [c["id"] for c in many[-32:]])   # 20, and the 12 finished jobs a day keeps
            await mac.send_str(json.dumps({"type": "screen", "cards": "nope"}))
            self.assertEqual(await control(page), {"type": "screen", "cards": []})
            await mac.send_str(json.dumps({"type": "nonsense"})); await mac.send_str("led:idle")
            self.assertEqual((await page.receive(timeout=2)).data, "led:idle")   # the unknown type wasn't passed on
        self.run_async(f)

    def test_the_room_page_is_never_an_old_copy(self):
        """Without a cache rule a browser may show the page it kept (no new button until a refresh): it asks each time."""
        async def f():
            _, runner, url = await start_relay()
            try:
                async with aiohttp.ClientSession() as s:
                    for path in ("/room/", "/room/room.js"):
                        async with s.get(url + path) as r: self.assertEqual((r.status, r.headers.get("Cache-Control")), (200, "no-cache"), path)
            finally: await runner.cleanup()
        asyncio.run(f())

    def test_newest_page_wins(self):
        async def f(r, sock):
            mac = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
            phone = await sock("/room", "phone-a"); o1 = await control(mac)
            await mac.send_str(json.dumps({"type": "accept", "room": o1["room"]})); await control(phone)
            tab = await sock("/room", "tab-a"); o2 = await control(mac)
            self.assertEqual((o2["device"], o2["kind"]), ("Ana's MacBook", "browser"))
            await mac.send_str(json.dumps({"type": "accept", "room": o2["room"]}))
            self.assertEqual(await control(phone), {"type": "moved"})
            self.assertEqual(await control(tab), {"type": "ready"})
            await mac.send_bytes(b"voice")
            self.assertEqual((await tab.receive()).data, b"voice")
        self.run_async(f)

    def test_refused_and_ended(self):
        async def f(r, sock):
            mac = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
            page = await sock("/room", "phone-a"); o = await control(mac)
            await mac.send_str(json.dumps({"type": "refuse", "room": o["room"], "reason": "board"}))
            self.assertEqual(await control(page), {"type": "busy", "reason": "board"})
            page = await sock("/room", "phone-a"); o = await control(mac)
            await mac.send_str(json.dumps({"type": "accept", "room": o["room"]})); await control(page)
            await mac.send_str(json.dumps({"type": "end", "room": o["room"], "reason": "board"}))
            self.assertEqual(await control(page), {"type": "ended", "reason": "board"})
            page = await sock("/room", "phone-a"); o = await control(mac)
            await mac.send_str(json.dumps({"type": "accept", "room": o["room"]})); await control(page)
            await mac.close()
            self.assertEqual(await control(page), {"type": "ended", "reason": "mac"})
        self.run_async(f)

    def test_accept_after_the_page_left(self):
        """The Mac answers a page that has already gone: the relay tells it to close what it opened."""
        async def f(r, sock):
            mac = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
            page = await sock("/room", "phone-a"); o = await control(mac)
            await page.close(); await asyncio.sleep(0.1)
            await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
            self.assertEqual(await control(mac), {"type": "close", "room": o["room"]})
        self.run_async(f)

    def test_tasks(self):
        async def f(r, sock):
            a, b, c = await sock("/mac", "mac-a"), await sock("/mac", "mac-b"), await sock("/mac", "mac-c")
            await asyncio.sleep(0.05)
            await a.send_str(json.dumps({"type": "task", "id": "t-1", "room": "r", "person": "ben", "brief": "email Haritha"}))
            got = await control(b)
            self.assertEqual(got, {"type": "task", "id": "t-1", "room": "r", "person": "ben", "brief": "email Haritha", "from": "ana"})
            await c.send_str(json.dumps({"type": "result", "id": "t-1", "text": "forged"}))   # only Ben's Mac may answer
            await b.send_str(json.dumps({"type": "result", "id": "t-1", "text": "sent"}))
            self.assertEqual(await control(a), {"type": "result", "id": "t-1", "text": "sent"})
            await a.send_str(json.dumps({"type": "task", "id": "t-2", "person": "cy", "brief": "x"}))
            self.assertEqual(await control(a), {"type": "result", "id": "t-2", "error": "not-a-teammate"})
            await a.send_str(json.dumps({"type": "task", "id": "t-3", "person": "dee", "brief": "x"}))
            self.assertEqual(await control(a), {"type": "result", "id": "t-3", "error": "offline"})
            await a.send_str(json.dumps({"type": "task", "id": "t-5", "person": "ben", "brief": "x"}))
            await control(b)
            await a.send_str(json.dumps({"type": "task", "id": "t-5", "person": "ben", "brief": "again"}))
            self.assertEqual(await control(a), {"type": "result", "id": "t-5", "error": "duplicate"})
            await b.send_str(json.dumps({"type": "result", "id": "t-5", "text": "ok"})); await control(a)
            await a.send_str(json.dumps({"type": "task", "id": "t-4", "person": "ben", "brief": "x"}))
            await control(b); await b.close()
            self.assertEqual(await control(a), {"type": "result", "id": "t-4", "error": "offline"})
            self.assertEqual(r.tasks, {})
        self.run_async(f)

    def test_leaving_the_team_stops_tasks(self):
        """The recheck refreshes teams: once Ben is out of t1, Ana's tasks to him are refused."""
        async def f(r, sock):
            with mock.patch.object(relay, "RECHECK_S", 0.1):
                a, b = await sock("/mac", "mac-a"), await sock("/mac", "mac-b"); await asyncio.sleep(0.05)
                r.tokens.dev["mac-b"]["teams"] = []
                await asyncio.sleep(0.3)
                self.assertEqual(await control(a), {"type": "voiceprints_changed"})   # Ben left Ana's team: Ana's machine syncs
                await a.send_str(json.dumps({"type": "task", "id": "t-9", "person": "ben", "brief": "x"}))
                self.assertEqual(await control(a), {"type": "result", "id": "t-9", "error": "not-a-teammate"})
        self.run_async(f)

    def test_leaving_the_team_closes_open_links(self):
        """A link opened while Ana and Ben shared a team closes once Ben is out of it: neither machine can go on putting
        words in the other's room or turns to the other's Lotus."""
        async def f(r, sock):
            with mock.patch.object(relay, "RECHECK_S", 0.1):
                a, b = await sock("/mac", "mac-a"), await sock("/mac", "mac-b"); await asyncio.sleep(0.05)
                await a.send_str(json.dumps({"type": "visit", "id": "L1", "person": "ben", "room": "Ana"}))
                self.assertEqual((await control(b))["type"], "visit")
                r.tokens.dev["mac-b"]["teams"] = []
                await until(lambda: "L1" not in r.links)
                got_a = [await control(a), await control(a)]
                self.assertIn({"type": "unlink", "id": "L1", "reason": "left"}, got_a)
                got_b = [await control(b), await control(b)]
                self.assertIn({"type": "unlink", "id": "L1", "reason": "left"}, got_b)
                await b.send_str(json.dumps({"type": "link", "id": "L1", "body": {"t": "speak", "text": "hi"}}))
                with self.assertRaises(asyncio.TimeoutError): await control(a, timeout=0.3)
        self.run_async(f)

    def test_revoked_token_dropped(self):
        async def f(r, sock):
            with mock.patch.object(relay, "RECHECK_S", 0.1):
                mac = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
                del r.tokens.dev["mac-a"]
                self.assertEqual(await control(mac), {"type": "denied"})
                r.tokens.dev["mac-a"] = TOKENS["mac-a"]
        self.run_async(f)


class Waking(unittest.TestCase):
    """Cloud machines (docs/room.md, "The wire"): the relay wakes a person's machine through the wake hook when their
    page, board or a teammate's task needs it, and boards come in on /board with their token in the URL."""
    def run_async(self, f, hook_status=200):
        async def go():
            calls = []
            async def wake(req):
                if req.headers.get("Authorization") != "Bearer w": return web.json_response({}, status=401)
                body = await req.json(); calls.append(body)
                if body["person_id"] not in ("ana", "ben"): return web.json_response({"state": "none"}, status=404)
                if body.get("from") == "cy": return web.json_response({"state": "not-a-teammate"}, status=403)
                return web.json_response({"state": "starting"}, status=hook_status)
            app = web.Application(); app.router.add_post("/wake", wake)
            hr, hook = await serve(app)
            r, runner, url = await start_relay(wake_url=hook + "/wake", wake_secret="w")
            async with aiohttp.ClientSession() as s:
                async def sock(path, token): return await hello(s, url + path, token)
                async def boot(token, after=0.2):
                    """A cloud machine's bridge connecting after it was woken."""
                    await asyncio.sleep(after)
                    return await sock("/mac", token)
                try: await f(r, sock, boot, calls, s, url)
                finally:
                    await s.close(); await runner.cleanup(); await hr.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())

    def test_page_wakes_its_machine(self):
        async def f(r, sock, boot, calls, s, url):
            page = await sock("/room", "phone-a")
            self.assertEqual(await control(page), {"type": "waking"})
            self.assertEqual(calls, [{"person_id": "ana", "why": "room"}])
            tab = await sock("/room", "tab-a")   # a second device while it wakes: the machine isn't woken twice
            self.assertEqual(await control(tab), {"type": "waking"})
            self.assertEqual(len(calls), 1)
            await tab.close()
            mac = await boot("mac-a")
            o = await control(mac)
            self.assertEqual((o["type"], o["board"]), ("open", False))
            await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
            self.assertEqual(await control(page), {"type": "ready"})
            self.assertEqual(len(calls), 1)
        self.run_async(f)

    def test_no_machine_offline(self):
        async def g(r, sock, boot, calls, s, url):
            r.tokens.dev["phone-c"] = {"person_id": "cy", "kind": "phone", "name": "Cy's iPhone", "teams": ["t2"]}
            self.assertEqual(await control(await sock("/room", "phone-c")), {"type": "offline"})   # hook: no machine
            self.assertEqual(await control(await sock("/room", "phone-c")), {"type": "offline"})
            self.assertEqual(len(calls), 1)   # "none" is remembered: a board left on with its Mac off doesn't ask every 20 s
        self.run_async(g)
        async def h(r, sock, boot, calls, s, url):
            self.assertEqual(await control(await sock("/room", "phone-a")), {"type": "offline"})   # hook failing
        self.run_async(h, hook_status=500)

    def test_turned_off(self):
        """Its owner turned their Lotus off (409): the page says so (the answer is remembered, so a page retrying or a
        board waiting doesn't ask the hook again), a teammate's task gets "off", and turning it on (its machine
        connects) lets the next page in."""
        async def f(r, sock, boot, calls, s, url):
            self.assertEqual(await control(await sock("/room", "phone-a")), {"type": "off"})
            self.assertEqual(await control(await sock("/room", "phone-a")), {"type": "off"})
            self.assertEqual(len(calls), 1)
            b = await sock("/mac", "mac-b"); await asyncio.sleep(0.05)
            await b.send_str(json.dumps({"type": "task", "id": "t-off", "person": "ana", "brief": "x"}))
            self.assertEqual(await control(b), {"type": "result", "id": "t-off", "error": "off"})
            mac = await boot("mac-a", after=0)   # turned on: the account page starts the machine
            page = await sock("/room", "phone-a"); o = await control(mac)
            await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
            self.assertEqual(await control(page), {"type": "ready"})
            self.assertNotIn("ana", r.asked)
        self.run_async(f, hook_status=409)

    def test_machine_that_never_comes(self):
        async def f(r, sock, boot, calls, s, url):
            with mock.patch.object(relay, "WAKE_S", 0.3):
                page = await sock("/room", "phone-a")
                self.assertEqual(await control(page), {"type": "waking"})
                self.assertEqual(await control(page), {"type": "offline"})
        self.run_async(f)

    def test_lotus_still_starting(self):
        """A just-woken machine's bridge is up before listen.py: its "lotus" refusals are asked again, not shown."""
        async def f(r, sock, boot, calls, s, url):
            with mock.patch.object(relay, "LOTUS_AGAIN_S", 0.05):
                page = await sock("/room", "phone-a"); await control(page)
                mac = await boot("mac-a")
                o = await control(mac)
                await mac.send_str(json.dumps({"type": "refuse", "room": o["room"], "reason": "lotus"}))
                o = await control(mac)
                await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
                self.assertEqual(await control(page), {"type": "ready"})
        self.run_async(f)

    def test_silent_machine_dropped_and_woken(self):
        """A machine frozen without warning leaves a socket that never answers: the open is asked again, the heartbeat
        drops the socket, and the machine is woken."""
        async def f(r, sock, boot, calls, s, url):
            with mock.patch.object(relay, "OPEN_S", 0.2), mock.patch.object(relay, "MAC_HEARTBEAT_S", 0.2):
                stale = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
                page = await sock("/room", "phone-a")
                self.assertEqual((await control(stale))["type"], "open")    # ...and says nothing
                self.assertEqual(await control(page), {"type": "waking"})
                mac = await boot("mac-a")
                o = await control(mac)
                await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
                self.assertEqual(await control(page), {"type": "ready"})
        self.run_async(f)

    def test_board(self):
        async def f(r, sock, boot, calls, s, url):
            for bad in ("", "?key=nope", "?key=phone-a"):   # no token, a wrong one, a phone's
                with self.assertRaises(aiohttp.WSServerHandshakeError): await s.ws_connect(url + "/board" + bad)
            self.assertEqual(len(r.refused), 2)
            with mock.patch.object(r.tokens, "who", side_effect=AssertionError("asked Lotus ID")):
                with self.assertRaises(aiohttp.WSServerHandshakeError): await s.ws_connect(url + "/board?key=nope")
            # The board wakes its machine and waits; it hears only the board protocol.
            b = await s.ws_connect(url + "/board?key=board-a")
            self.assertEqual((await b.receive(timeout=3)).data, "led:work")
            self.assertEqual(calls[-1], {"person_id": "ana", "why": "board"})
            await b.send_bytes(b"too early")
            mac = await boot("mac-a")
            o = await control(mac)
            self.assertEqual((o["type"], o["board"], o["device"], o["kind"]), ("open", True, "Ana's board", "board"))
            await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
            await b.send_bytes(b"opus")
            self.assertEqual((await mac.receive(timeout=3)).data, b"opus")
            await mac.send_str("led:idle"); await mac.send_bytes(b"voice")
            self.assertEqual([(await b.receive(timeout=3)).data for _ in range(2)], ["led:idle", b"voice"])
            # A page is kept out while the board is in the room, and for BOARD_HOLD_S after it leaves.
            self.assertEqual(await control(await sock("/room", "phone-a")), {"type": "busy", "reason": "board"})
            await b.close()
            self.assertEqual(await control(mac), {"type": "close", "room": o["room"]})
            self.assertEqual(await control(await sock("/room", "phone-a")), {"type": "busy", "reason": "board"})
            r.board_left["ana"] -= relay.BOARD_HOLD_S
            page = await sock("/room", "phone-a"); o = await control(mac)
            await mac.send_str(json.dumps({"type": "accept", "room": o["room"]})); await control(page)
            # The board comes back: it takes the room, and the page is told.
            b = await s.ws_connect(url + "/board", headers={"Authorization": "Bearer board-a"})
            o = await control(mac); self.assertTrue(o["board"])
            await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
            self.assertEqual(await control(page), {"type": "ended", "reason": "board"})
            # The machine goes away: the board stays connected, and is in its room again when one is back.
            await mac.close()
            self.assertEqual((await b.receive(timeout=3)).data, "led:work")
            self.assertEqual(await control(await sock("/room", "phone-a")), {"type": "busy", "reason": "board"})
            mac = await boot("mac-a"); o = await control(mac); self.assertTrue(o["board"])
            await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
            await b.send_bytes(b"again"); self.assertEqual((await mac.receive(timeout=3)).data, b"again")
            # Only the Lotus on it goes away: the same.
            await mac.send_str(json.dumps({"type": "end", "room": o["room"], "reason": "lotus"}))
            o = await control(mac); self.assertEqual((o["type"], o["board"]), ("open", True))
            # asked again every LOTUS_AGAIN_S while it starts, as a machine just woken is
            with mock.patch.object(relay, "LOTUS_AGAIN_S", 0.05):
                for _ in range(3):
                    await mac.send_str(json.dumps({"type": "refuse", "room": o["room"], "reason": "lotus"})); o = await control(mac, 1)
            await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
            await b.send_bytes(b"back"); self.assertEqual((await mac.receive(timeout=3)).data, b"back")
            self.assertFalse(b.closed)
        self.run_async(f)

    def test_board_waits_for_lotus(self):
        """A self-hosted Mac whose Lotus isn't running: the board stays connected and is offered again."""
        async def f(r, sock, boot, calls, s, url):
            with mock.patch.object(relay, "BOARD_AGAIN_S", (0.05, 0.1)):
                mac = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
                b = await s.ws_connect(url + "/board?key=board-a")
                o = await control(mac)
                await mac.send_str(json.dumps({"type": "refuse", "room": o["room"], "reason": "lotus"}))
                o = await control(mac)
                await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
                await asyncio.sleep(0.05)
                self.assertTrue(r.mac_of("ana").room.board)
                self.assertFalse(b.closed)
        self.run_async(f)

    def test_task_wakes_the_teammate(self):
        async def f(r, sock, boot, calls, s, url):
            a = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
            await a.send_str(json.dumps({"type": "task", "id": "t-1", "room": "r", "person": "ben", "brief": "book it"}))
            await asyncio.sleep(0.1)
            self.assertEqual(calls[-1], {"person_id": "ben", "why": "task", "from": "ana"})
            await a.send_str(json.dumps({"type": "task", "id": "t-1", "person": "ben", "brief": "again"}))
            self.assertEqual(await control(a), {"type": "result", "id": "t-1", "error": "duplicate"})
            b = await boot("mac-b")
            got = await control(b)
            self.assertEqual((got["type"], got["from"], got["brief"]), ("task", "ana", "book it"))
            await b.send_str(json.dumps({"type": "result", "id": "t-1", "text": "booked"}))
            self.assertEqual(await control(a), {"type": "result", "id": "t-1", "text": "booked"})
            # Someone outside Ben's teams: the hook refuses before waking anything.
            c = await sock("/mac", "mac-c"); await asyncio.sleep(0.05)
            await b.close(); await asyncio.sleep(0.05)
            await c.send_str(json.dumps({"type": "task", "id": "t-2", "person": "ben", "brief": "x"}))
            self.assertEqual(await control(c), {"type": "result", "id": "t-2", "error": "not-a-teammate"})
            await c.send_str(json.dumps({"type": "task", "id": "t-3", "person": "dee", "brief": "x"}))
            self.assertEqual(await control(c), {"type": "result", "id": "t-3", "error": "offline"})
            self.assertEqual(r.tasks, {})
        self.run_async(f)

    def test_task_waits_out_a_machine_that_never_comes(self):
        async def f(r, sock, boot, calls, s, url):
            with mock.patch.object(relay, "WAKE_S", 0.2):
                a = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
                await a.send_str(json.dumps({"type": "task", "id": "t-1", "person": "ben", "brief": "x"}))
                self.assertEqual(await control(a), {"type": "result", "id": "t-1", "error": "offline"})
                self.assertEqual(r.tasks, {})
        self.run_async(f)


class FakeBoard:
    """A board as its firmware's source reads: its mic goes out all the time, and a close frame stops it for good (its client
    has enable_close_reconnect off), so the relay mustn't send it one."""
    def __init__(self): self.texts, self.voice, self.stopped, self.tasks = [], [], False, []

    async def plug(self, s, url, token="board-a"):
        self.ws = await s.ws_connect(f"{url}/board?key={token}")
        async def mic():
            with contextlib.suppress(Exception):
                while True: await self.ws.send_bytes(b"board"); await asyncio.sleep(0.02)
        async def hear():
            while True:
                m = await self.ws.receive()
                if m.type == aiohttp.WSMsgType.TEXT: self.texts.append(m.data)
                elif m.type == aiohttp.WSMsgType.BINARY: self.voice.append(m.data)
                else: self.stopped = m.type == aiohttp.WSMsgType.CLOSE; return
        self.tasks = [asyncio.ensure_future(mic()), asyncio.ensure_future(hear())]
        return self

    def drop(self):
        """The network goes (a TCP reset: the relay sees it at once)."""
        for t in self.tasks: t.cancel()
        self.ws._response.connection.transport.abort()

    def unplug(self):
        """The power goes: nothing is sent, not even a goodbye, and no ping is answered."""
        for t in self.tasks: t.cancel()


@mock.patch.object(relay, "TAKE_GRACE_S", 0.9)
@mock.patch.object(relay, "PARKED_S", 0.1)
@mock.patch.object(relay, "BOARD_LIVE_S", 0.4)
class UseThisDevice(unittest.TestCase):
    """A page whose person tapped "Use this device instead" has the room, and their board waits, connected, until it's given
    back (docs/room.md, "A board"). The grace (30 s) is 0.9 s here. Ana's machine is a stand-in that takes whatever it's
    offered, as the bridge does; what it heard is what reached her Lotus."""
    CAN = {"type": "busy", "reason": "board", "take": True, "hosted": False}

    def run_async(self, f, **kw):
        async def go():
            r, runner, url = await start_relay(**kw)
            self.r, self.url, self.heard, self.opens = r, url, [], []
            async with aiohttp.ClientSession() as s:
                self.s = s
                machines = [asyncio.ensure_future(self.machine("mac-a"))]
                await until(lambda: "ana" in r.macs)
                try: await f(r)
                finally:
                    for m in machines: m.cancel()
                    await runner.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())

    async def machine(self, token):
        ws = await hello(self.s, self.url + "/mac", token)
        async for m in ws:
            if m.type == aiohttp.WSMsgType.BINARY: self.heard.append(m.data)
            elif m.type == aiohttp.WSMsgType.TEXT and m.data.startswith("{") and (d := json.loads(m.data))["type"] == "open":
                self.opens.append(d); await ws.send_str(json.dumps({"type": "accept", "room": d["room"]}))

    async def page(self, key="page-one", token="tab-a", **kw):
        """room.js's hello: which load of the page it is, and whether this is a tap or its own retry."""
        ws = await self.s.ws_connect(self.url + "/room")
        await ws.send_str(json.dumps({"type": "hello", "token": token, "page": key, "take": False, "again": False, **kw}))
        return ws

    async def board(self):
        b = await FakeBoard().plug(self.s, self.url)
        await until(lambda: self.in_room() == "board")
        self.assertEqual(self.in_room(), "board")
        return b

    async def taken(self, **kw):
        """The board is in the room and a page took it."""
        b = await self.board(); p = await self.page(take=True, **kw)
        self.assertEqual(await control(p), {"type": "ready"})
        self.assertEqual(await control(p), {"type": "board", "waiting": True})
        return b, p

    def in_room(self, person="ana"):
        m = self.r.mac_of(person)
        return m and m.room and m.room.who["kind"]

    def heartbeat(self, seconds):
        real = relay.Relay.socket
        return mock.patch.object(relay.Relay, "socket", lambda r, req, hb=None, most=relay.MAX_MSG: real(r, req, seconds, most))

    def abort(self, ws): ws._response.connection.transport.abort()

    async def lasts(self, kind, seconds):
        end = time.time() + seconds
        while time.time() < end: self.assertEqual(self.in_room(), kind); await asyncio.sleep(0.01)

    def test_a_tap_takes_the_room_from_the_board_and_giving_it_back(self):
        async def f(r):
            b = await self.board()
            self.assertEqual(await control(await self.page()), self.CAN)          # opened, not tapped: a board wins
            t = time.time(); p = await self.page(take=True)
            self.assertEqual(await control(p), {"type": "ready"}); self.assertLess(time.time() - t, 0.5)
            self.assertEqual(await control(p), {"type": "board", "waiting": True})
            await until(lambda: b.texts.count("led:muted") >= 3)                  # its light, again and again (it forgets in 30 s)
            self.assertGreaterEqual(b.texts.count("led:muted"), 3)
            self.heard.clear(); await p.send_bytes(b"page"); await asyncio.sleep(0.2)
            self.assertEqual(set(self.heard), {b"page"})                          # the board's mic goes nowhere
            n = len(self.opens); await self.lasts("browser", 0.5); self.assertEqual(len(self.opens), n)   # and it asks for nothing
            await p.send_str(json.dumps({"type": "give"})); t = time.time()
            self.assertEqual(await control(p), {"type": "ended", "reason": "board", "take": True, "hosted": False})
            self.assertLess(time.time() - t, 0.5); self.assertEqual(self.in_room(), "board")
            self.assertFalse(b.stopped); self.assertFalse(b.ws.closed)            # one socket all along
            self.assertEqual(await control(await self.page(again=True)), self.CAN)   # its retry: the board has it
        self.run_async(f)

    def test_unplugged_and_its_socket_not_timed_out(self):
        """The relay still thinks the board is in the room. The page has it at once, isn't offered to give it
        back to a board that isn't there, and keeps it when the dead socket finally goes."""
        async def f(r):
            b = await self.board(); b.unplug(); await asyncio.sleep(0.5)
            self.assertEqual(self.in_room(), "board")
            t = time.time(); p = await self.page(take=True)
            self.assertEqual(await control(p), {"type": "ready"}); self.assertLess(time.time() - t, 0.5)
            await until(lambda: not any(isinstance(c, relay.Board) for c in r.conns))
            self.assertFalse(any(isinstance(c, relay.Board) for c in r.conns))    # the heartbeat found it
            await self.lasts("browser", 0.3)
            with self.assertRaises(asyncio.TimeoutError): await control(p, timeout=0.2)   # no "waiting" was ever said
            self.assertNotIn("ana", r.board_left)
        with self.heartbeat(0.8): self.run_async(f)

    def test_in_the_minute_after_a_board_left(self):
        async def f(r):
            b = await self.board(); b.drop(); await until(lambda: "ana" in r.board_left)
            self.assertEqual(await control(await self.page()), self.CAN)
            self.assertEqual(await control(await self.page(take=True)), {"type": "ready"})
        self.run_async(f)

    def test_a_board_that_keeps_reconnecting(self):
        async def f(r):
            b, p = await self.taken()
            for _ in range(4):
                b.drop(); await asyncio.sleep(0.1); b = await FakeBoard().plug(self.s, self.url)
                await until(lambda: "led:muted" in b.texts)
                self.assertIn("led:muted", b.texts); self.assertEqual(self.in_room(), "browser")
            self.assertFalse(p.closed); self.assertEqual(len([o for o in self.opens if o["board"]]), 1)   # only before the tap
            await p.send_str(json.dumps({"type": "give"})); await until(lambda: self.in_room() == "board")
            self.assertEqual(self.in_room(), "board")
        self.run_async(f)

    def test_given_back_while_the_boards_old_socket_lingers(self):
        """A Wi-Fi blink while the page has the room: the board is back on a new socket, its old one not yet timed out. The
        new one gets the room, whichever was parked first, and is never closed for the old one."""
        async def f(r):
            for _ in range(5):
                old, p = await self.taken(); old.unplug()
                new = await FakeBoard().plug(self.s, self.url); await until(lambda: "led:muted" in new.texts)
                n = len(self.opens); self.heard.clear(); await p.send_str(json.dumps({"type": "give"}))
                await until(lambda: b"board" in self.heard); await asyncio.sleep(0.2)
                self.assertEqual((self.in_room(), new.stopped, len(self.opens) - n), ("board", False, 1)); self.assertIn(b"board", self.heard)
                new.drop(); old.drop(); await until(lambda: not any(isinstance(c, relay.Board) for c in r.conns))
        self.run_async(f)

    def test_the_page_closing_gives_it_back_at_once(self):
        async def f(r):
            b, p = await self.taken()
            await p.send_str(json.dumps({"type": "give"})); await p.close(); t = time.time()   # room.js's end()
            await until(lambda: self.in_room() == "board")
            self.assertEqual(self.in_room(), "board"); self.assertLess(time.time() - t, 0.5); self.assertFalse(b.stopped)
            await self.lasts("board", 0.3)
            # the same page loaded again (a new key) has no claim: the board keeps the room
            self.assertEqual(await control(await self.page("page-two")), self.CAN)
        self.run_async(f)

    def test_a_blink_keeps_the_room_and_a_longer_one_gives_it_back(self):
        async def f(r):
            b, p = await self.taken(); await p.send_bytes(b"page"); self.abort(p)
            await self.gone(); await asyncio.sleep(0.3)                            # 10 s of the 30
            self.assertIsNone(self.in_room())                                     # held for it: the board isn't let in
            self.assertEqual(await control(await self.page("page-two")), {**self.CAN, "other": True})   # nor a page reloaded meanwhile
            p = await self.page(again=True)                                       # back by itself
            self.assertEqual(await control(p), {"type": "ready"})
            self.assertEqual(await control(p), {"type": "board", "waiting": True})
            await self.lasts("browser", 1.1)                                      # past the first drop's grace
            await p.send_bytes(b"page"); t = time.time(); self.abort(p); await self.gone()
            while self.in_room() != "board" and time.time() - t < 3: await asyncio.sleep(0.01)
            self.assertEqual(self.in_room(), "board"); self.assertAlmostEqual(time.time() - t, 0.9, delta=0.3)
            self.assertEqual(await control(await self.page(again=True)), self.CAN)   # too late: the board's again
        self.run_async(f)

    async def gone(self): await until(lambda: self.in_room() is None)

    def test_the_grace_runs_from_when_it_was_last_heard(self):
        """A laptop whose network went says nothing: the relay finds out at a heartbeat, and the board doesn't wait for that
        and then the whole grace."""
        async def f(r):
            b = await self.board()
            p = await self.s.ws_connect(self.url + "/room", autoping=False)
            await p.send_str(json.dumps({"type": "hello", "token": "tab-a", "page": "page-one", "take": True}))
            self.assertEqual(await control(p), {"type": "ready"}); await p.send_bytes(b"page"); t = time.time()
            while self.in_room() != "board" and time.time() - t < 4: await asyncio.sleep(0.01)
            self.assertEqual(self.in_room(), "board"); self.assertLess(time.time() - t, 1.5)   # not 0.9 + 0.9
        with self.heartbeat(0.6): self.run_async(f)

    def test_back_before_the_relay_saw_it_go(self):
        """The page is back on another network while its old socket still looks open: it has its room at once."""
        async def f(r):
            b = await self.board()
            old = await self.s.ws_connect(self.url + "/room", autoping=False)
            await old.send_str(json.dumps({"type": "hello", "token": "tab-a", "page": "page-one", "take": True}))
            self.assertEqual(await control(old), {"type": "ready"})
            t = time.time(); p = await self.page(again=True)
            self.assertEqual(await control(p), {"type": "ready"}); self.assertLess(time.time() - t, 0.5)
            await self.lasts("browser", 1.1)
        self.run_async(f)

    def test_retries_and_reloads_never_take_over(self):
        async def f(r):
            b = await self.board()
            for kw in ({"again": True}, {}, {"take": "true"}, {"take": 1}, {"take": True, "key": "x"}, {"take": True, "key": 7}):
                got = await control(await self.page(**kw))
                self.assertEqual((got["type"], got["reason"]), ("busy", "board"), kw)
            self.assertEqual(r.held, {}); self.assertEqual(self.in_room(), "board")
        self.run_async(f)

    def test_two_pages_the_newest_tap_wins(self):
        async def f(r):
            b, laptop = await self.taken()
            # a page nobody tapped, retrying or just opened, doesn't take it from the one they did
            for kw in ({"again": True}, {}):
                self.assertEqual(await control(await self.page("page-two", "phone-a", **kw)), {**self.CAN, "other": True})
            self.assertEqual(await control(await hello(self.s, self.url + "/room", "phone-a")), {"type": "busy", "reason": "board"})
            self.assertEqual(self.in_room(), "browser")
            phone = await self.page("page-two", "phone-a", take=True)
            self.assertEqual(await control(phone), {"type": "ready"})
            self.assertEqual(await control(laptop), {"type": "moved", "take": True})   # its own button takes it back
            self.assertEqual(await control(phone), {"type": "board", "waiting": True})
            await self.lasts("phone", 1.1)                                        # the laptop going doesn't end the phone's hold
            laptop = await self.page(take=True)
            self.assertEqual(await control(laptop), {"type": "ready"}); self.assertEqual(await control(phone), {"type": "moved", "take": True})
        self.run_async(f)

    def test_no_board_about_the_newest_page_wins_as_ever(self):
        """Its board is unplugged and forgotten: opening another page moves Lotus there, but a background tab's retry doesn't,
        and a board plugged in later has the room from the page nobody tapped."""
        async def f(r):
            b = await self.board(); b.drop(); await until(lambda: "ana" in r.board_left)
            laptop = await self.page(take=True); self.assertEqual(await control(laptop), {"type": "ready"})
            r.board_left.clear()
            self.assertEqual(await control(await self.page("page-two", again=True)), {**self.CAN, "other": True})
            phone = await self.page("page-three", "phone-a"); self.assertEqual(await control(phone), {"type": "ready"})
            self.assertEqual(await control(laptop), {"type": "moved"}); self.assertEqual(r.held, {})
            await self.board(); self.assertEqual((await control(phone))["reason"], "board")
        self.run_async(f)

    def test_only_their_own_pages(self):
        """The room is the token's person's: someone else's page, a teammate or not, takes over nothing of Ana's, and a guest
        in her room through its code has no page there at all. Nor may a machine's own token, which its workers can read."""
        async def f(r):
            b = await self.board(); r.tokens.dev["mac-a"]["person_name"] = "Ana"
            ben = asyncio.ensure_future(self.machine("mac-b")); await until(lambda: "ben" in r.macs)
            p = await self.page("page-ben", "phone-b", take=True)
            self.assertEqual(await control(p), {"type": "ready"})                 # his own Lotus
            self.assertEqual(set(r.held), {"ben"}); self.assertEqual(self.in_room("ben"), "phone")
            guest = await self.s.ws_connect(self.url + "/jam")
            await guest.send_str(json.dumps({"type": "hello", "token": "phone-b", "page": "page-ben", "take": True}))
            await guest.send_str(json.dumps({"type": "join", "code": r.jam_code("ana")}))
            self.assertEqual((await control(guest))["type"], "in")
            for t in ("take", "give", "hello"): await guest.send_str(json.dumps({"type": t, "take": True}))
            await p.send_str(json.dumps({"type": "give", "person": "ana"}))
            self.assertEqual(await control(await self.page(token="mac-a", take=True)), {"type": "busy", "reason": "board"})
            self.assertEqual(await control(await self.page(token="board-a", take=True)), {"type": "denied"})
            await self.lasts("board", 0.3); self.assertFalse(b.stopped); self.assertNotIn("led:muted", b.texts)
            ben.cancel()
        self.run_async(f, wake_url="", wake_secret="w")

    def test_a_removed_device_lets_the_board_in(self):
        async def f(r):
            b, p = await self.taken(); del r.tokens.dev["tab-a"]
            for c in list(r.conns): c.poke.set()
            self.assertEqual(await control(p), {"type": "denied"})
            await until(lambda: self.in_room() == "board"); self.assertEqual(self.in_room(), "board")
        self.run_async(f)

    def test_the_machine_restarting_doesnt_give_it_to_the_board(self):
        async def f(r):
            b, p = await self.taken()
            await r.mac_of("ana").ws.close(); self.assertEqual(await control(p), {"type": "ended", "reason": "mac"})
            m = asyncio.ensure_future(self.machine("mac-a")); await until(lambda: "ana" in r.macs)
            await asyncio.sleep(0.2); self.assertIsNone(self.in_room())
            p = await self.page(again=True); self.assertEqual(await control(p), {"type": "ready"})
            await self.lasts("browser", 1.1); self.assertFalse(b.stopped); m.cancel()
        self.run_async(f)

    def test_the_machine_restarting_with_the_board_in_the_room(self):
        """An update restarts their machine (2026-12-06: the board stayed off until it was plugged in again). Nothing closes
        the board, a page doesn't get in meanwhile, and a tap there still does."""
        async def f(r):
            b = await self.board()
            for _ in range(2):
                await r.mac_of("ana").ws.close(); await until(lambda: "ana" not in r.macs)
                self.assertEqual(await control(await self.page()), self.CAN)
                m = asyncio.ensure_future(self.machine("mac-a")); await until(lambda: self.in_room() == "board")
                self.heard.clear(); await until(lambda: b"board" in self.heard); self.assertIn(b"board", self.heard)
            await r.mac_of("ana").ws.close(); await until(lambda: "ana" not in r.macs)
            self.assertEqual(await control(await self.page(take=True)), {"type": "offline"})
            m = asyncio.ensure_future(self.machine("mac-a")); await until(lambda: "ana" in r.macs)
            p = await self.page(again=True); self.assertEqual(await control(p), {"type": "ready"}); await self.lasts("browser", 0.3)
            self.assertFalse(b.stopped); m.cancel()
        self.run_async(f)

    def test_plugged_in_again_while_it_waits(self):
        """Its machine is away and the board is plugged in again: its dead socket, which the relay still has, never takes the
        room from the new one, or the new one would be closed, and off for good. Whichever is offered first."""
        async def f(r):
            for _ in range(3):
                old = await self.board()
                await r.mac_of("ana").ws.close(); await until(lambda: "ana" not in r.macs)
                old.unplug(); new = await FakeBoard().plug(self.s, self.url)
                await until(lambda: sum(isinstance(c, relay.Board) for c in r.conns) == 2)
                m = asyncio.ensure_future(self.machine("mac-a")); await until(lambda: self.in_room() == "board")
                room = r.mac_of("ana").room; self.assertEqual(room, max((c for c in r.conns if isinstance(c, relay.Board)), key=lambda c: c.since))
                await asyncio.sleep(0.3); self.assertIs(r.mac_of("ana").room, room); self.assertFalse(new.stopped)
                self.abort(old.ws); new.drop(); await until(lambda: not any(isinstance(c, relay.Board) for c in r.conns)); r.board_left.clear()
        self.run_async(f)

    def test_gone_as_the_machine_takes_it(self):
        """A board whose connection went just before its machine's accept is read: nothing is left in the room, and nobody's
        machine is woken for it once it leaves."""
        async def f(r):
            b = await self.board(); page = r.mac_of("ana").room; mac = r.mac_of("ana")
            b.drop(); await until(lambda: page not in r.conns)
            page.answer = asyncio.get_running_loop().create_future(); mac.pending[page.id] = page
            await r.mac_says(mac, json.dumps({"type": "accept", "room": page.id}))
            self.assertIsNone(mac.room); self.assertEqual(page.answer.result(), {"type": "gone"})
            with mock.patch.object(r, "wake", side_effect=AssertionError("woken for a board that has gone")):
                await mac.ws.close(); await until(lambda: "ana" not in r.macs); await asyncio.sleep(0.1)
        self.run_async(f)

    @mock.patch.object(relay, "TROUBLE_S", 0.25)
    def test_a_waiting_boards_ring(self):
        """It turns while its Lotus is away, then blinks red; back in the room, only Lotus says what it shows."""
        async def f(r):
            b = await self.board(); await r.mac_of("ana").ws.close()
            await until(lambda: "led:trouble" in b.texts); self.assertIn("led:work", b.texts[:b.texts.index("led:trouble")])
            m = asyncio.ensure_future(self.machine("mac-a")); await until(lambda: self.in_room() == "board")
            await asyncio.sleep(0.05); n = len(b.texts); await asyncio.sleep(0.4); self.assertEqual(b.texts[n:], []); m.cancel()
        self.run_async(f)

    def test_tapped_while_the_board_is_being_let_in(self):
        """Both wait for the machine, or the board was already offered to it: the page has the room, and the machine is never
        left with the board's."""
        async def f(r):
            mac = await hello(self.s, self.url + "/mac", "mac-a"); await until(lambda: len(r.macs["ana"]) == 2)   # a newer one, by hand
            b = await FakeBoard().plug(self.s, self.url); o1 = await control(mac); self.assertTrue(o1["board"])
            p = await self.page(take=True); o2 = await control(mac); self.assertFalse(o2["board"])
            for o in (o1, o2): await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
            self.assertEqual(await control(mac), {"type": "close", "room": o1["room"]})
            self.assertEqual(await control(p), {"type": "ready"})
            await self.lasts("browser", 0.3); self.assertFalse(b.stopped)
        self.run_async(f)

    def test_tapped_and_gone_or_refused_before_the_machine_answered(self):
        """The machine closed the board's room to open the page's: the board is offered again, never left in a room the
        machine no longer has."""
        async def f(r):
            mac = await hello(self.s, self.url + "/mac", "mac-a"); await until(lambda: len(r.macs["ana"]) == 2)
            b = await FakeBoard().plug(self.s, self.url)
            async def offered(is_board, answer="accept", **kw):
                while (o := await control(mac)).get("type") != "open": pass
                self.assertEqual(o["board"], is_board)
                if answer: await mac.send_str(json.dumps({"type": answer, "room": o["room"], **kw}))
            await offered(True); await until(lambda: self.in_room() == "board")
            p = await self.page(take=True); await offered(False, None)
            await p.send_str(json.dumps({"type": "give"})); await p.close()       # closed at once
            await offered(True); await until(lambda: self.in_room() == "board"); self.assertEqual(self.in_room(), "board")
            p = await self.page(take=True); await offered(False, "refuse", reason="lotus")
            self.assertEqual(await control(p), {"type": "busy", "reason": "lotus"})   # its retry would keep it; it doesn't come
            await offered(True); await until(lambda: self.in_room() == "board"); self.assertEqual(self.in_room(), "board")
            self.assertFalse(b.stopped)
        self.run_async(f)

    def test_a_board_on_their_other_machine_is_kept_off_too(self):
        async def f(r):
            b = await self.board(); m = asyncio.ensure_future(self.machine("mac-a")); await until(lambda: len(r.macs["ana"]) == 2)
            p = await self.page(take=True); self.assertEqual(await control(p), {"type": "ready"})
            await until(lambda: "led:muted" in b.texts)
            self.assertEqual([x.room and x.room.board for x in r.macs["ana"]], [None, False]); m.cancel()
        self.run_async(f)

    def test_a_hosted_lotus_says_so(self):
        """The page points to the account page's Your keys only where that has them: a hosted Lotus."""
        async def f(r):
            await self.board(); r.mac_of("ana").who["name"] = relay.CALL_MAC
            self.assertEqual(await control(await self.page()), {**self.CAN, "hosted": True})
        self.run_async(f)


class LotusId(unittest.TestCase):
    """Tokens checked against a fake Lotus ID: only a 401 or 403 refuses; an outage asks the device to try again."""
    def test_answers(self):
        async def go():
            answer, asked = {"status": 200}, []
            async def me(req):
                asked.append(1)
                if req.headers.get("Authorization") != "Bearer good": return web.json_response({}, status=401)
                if answer["status"] != 200: return web.json_response({}, status=answer["status"])
                return web.json_response({"device": {"id": "d1", "kind": "mac", "name": "Mac"},   # session A's GET /device
                                          "person": {"id": "ana", "name": "Ana", "email": "a@x"},
                                          "teams": [{"id": "t1", "name": "T", "role": "owner"}]})
            app = web.Application(); app.router.add_get("/device", me)
            idr, id_url = await serve(app)
            t = relay.Tokens(url=id_url, dev={})
            self.assertEqual(await t.who("good"), {"device_id": "d1", "person_id": "ana", "kind": "mac", "name": "Mac", "person_name": "Ana", "teams": ["t1"]})
            self.assertIsNone(await t.who("bad"))
            answer["status"] = 503
            self.assertEqual(await t.who("good"), relay.UNSURE)
            await t.http.close()
            _, rr, url = await start_relay(relay.Tokens(url=id_url, dev={}))
            async with aiohttp.ClientSession() as s:
                self.assertEqual(await control(await hello(s, url + "/room", "good")), {"type": "unavailable"})
                # A board retrying every 2 s while Lotus ID is down: asked once, answered 503 from memory after that.
                n = len(asked)
                for _ in range(2):
                    with self.assertRaises(aiohttp.WSServerHandshakeError) as e: await s.ws_connect(url + "/board?key=good")
                    self.assertEqual(e.exception.status, 503)
                self.assertEqual(len(asked), n + 1)
            await rr.cleanup(); await idr.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())


class Revoked(unittest.TestCase):
    """Lotus ID says one of a person's devices was removed, a person left a team, or deleted their Lotus ID: the
    sockets' tokens are checked again now (dead ones go, teams are current), not at the 60 s recheck."""
    def test_removed_device_and_deleted_person(self):
        async def go():
            tokens = relay.Tokens(url="", dev=json.loads(json.dumps(TOKENS)))
            r, runner, url = await start_relay(tokens)
            with mock.patch.dict(os.environ, {"RELAY_NOTIFY_SECRET": "s3"}):
                async with aiohttp.ClientSession() as s:
                    mac = await hello(s, url + "/mac", "mac-a"); ben = await hello(s, url + "/mac", "mac-b")
                    await until(lambda: len(r.macs) == 2)
                    page = await hello(s, url + "/room", "phone-a")
                    o = await control(mac); await mac.send_str(json.dumps({"type": "accept", "room": o["room"]}))
                    self.assertEqual(await control(page), {"type": "ready"})
                    async def tell(body, auth="Bearer s3"):
                        async with s.post(url + "/notify", json=body, headers={"Authorization": auth}) as resp:
                            return resp.status, (await resp.json() if resp.status == 200 else None)
                    changed = {"type": "devices_changed", "person_id": "ana"}
                    self.assertEqual((await tell(changed, "Bearer nope"))[0], 403)
                    del tokens.dev["phone-a"]                       # Lotus ID removed Ana's phone
                    t = time.time()
                    self.assertEqual(await tell(changed), (200, {"checking": 2}))   # her Mac and her phone
                    self.assertEqual(await control(page), {"type": "denied"}); self.assertLess(time.time() - t, 2)
                    await asyncio.sleep(0.1)
                    self.assertIn("ana", r.macs)                    # her Mac's token still works: it stays
                    tokens.dev["mac-b"]["teams"] = []               # Ben left team t1: his Mac's teams are current at once
                    self.assertEqual(await tell({"type": "voiceprints_changed", "person_id": "ben", "team_ids": ["t1"]}),
                                     (200, {"told": 2}))
                    await until(lambda: r.macs["ben"][0].who["teams"] == [])
                    self.assertEqual(r.macs["ben"][0].who["teams"], [])
                    del tokens.dev["mac-a"]                         # she deleted her Lotus ID (Lotus ID says voiceprints_changed)
                    self.assertEqual(await tell({"type": "voiceprints_changed", "person_id": "ana", "team_ids": []}),
                                     (200, {"told": 1}))
                    while (o := await control(mac)).get("type") in ("close", "voiceprints_changed"): pass   # before the denial
                    self.assertEqual(o, {"type": "denied"})
                    await until(lambda: "ana" not in r.macs)
                    self.assertNotIn("ana", r.macs); self.assertIn("ben", r.macs)
                    await ben.close()
            await runner.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())


class VoiceprintPush(unittest.TestCase):
    """Lotus ID tells the relay whose voiceprint changed; the relay tells those Macs; each bridge asks its service to sync."""
    def test_push(self):
        async def go():
            synced = []
            whys = []
            async def sync(req): whys.append((await req.json()).get("why")); return web.json_response({})
            app = web.Application(); app.router.add_post("/sync/key", sync)
            svc, svc_url = await serve(app)
            r, runner, url = await start_relay()
            with mock.patch.dict(os.environ, {"RELAY_NOTIFY_SECRET": "s3", "LOTUS_SYNC_URL": svc_url + "/sync/key"}):
                macs = [bridge(url, t, board_port=1, task_port=0) for t in ("mac-a", "mac-b", "mac-c")]
                tasks = [asyncio.ensure_future(m.run()) for m in macs]
                await until(lambda: len(r.macs) == 3)
                async with aiohttp.ClientSession() as s:
                    body = {"type": "voiceprints_changed", "person_id": "ana", "team_ids": ["t1"]}
                    async with s.post(url + "/notify", json=body) as resp: self.assertEqual(resp.status, 403)
                    async with s.post(url + "/notify", json=body, headers={"Authorization": "Bearer s3"}) as resp:
                        self.assertEqual(await resp.json(), {"told": 2})   # Ana's and Ben's Macs (team t1), not Cy's
                await until(lambda: whys.count("changed") == 2)
                self.assertEqual(whys.count("connect"), 3)                       # each bridge on connecting
                await macs[0].open("r1")                                         # a room opening asks for a sync too
                await until(lambda: "room" in whys)
                for t in tasks: t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            await runner.cleanup(); await svc.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())


    def test_a_lost_team_notice_heals(self):
        """Cy joins team t1 and Lotus ID's notice never comes (2026-12-04): the relay's own recheck sees Cy's teams
        change and tells Cy's machine and everyone in t1 to sync, not Lotus ID."""
        async def go():
            r, runner, url = await start_relay()
            async with aiohttp.ClientSession() as s:
                a, b, c = [await hello(s, url + "/mac", t) for t in ("mac-a", "mac-b", "mac-c")]
                await until(lambda: len(r.macs) == 3)
                r.tokens.dev["mac-c"]["teams"] = ["t2", "t1"]
                for conn in list(r.conns):
                    if conn.person == "cy": conn.poke.set()
                for ws in (a, b, c): self.assertEqual(await control(ws), {"type": "voiceprints_changed"})
                r.tokens.dev["mac-a"]["teams"] = ["t1"]   # nothing moved for Ana on a recheck: no sync
                for conn in list(r.conns):
                    if conn.person == "ana": conn.poke.set()
                with self.assertRaises(asyncio.TimeoutError): await control(a, timeout=0.3)
            await runner.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())


class Jam(unittest.TestCase):
    """Joining someone else's room with its code (docs/room.md, "Joining a room"): Cy isn't on Ana's team. Ana's Lotus
    asks for the code, Cy's phone checks it, joins on a /jam socket (no audio), and Ana's machine is told who's in with a
    ticket for Cy's voiceprint. A link from Ana's room to Cy's Lotus goes through while Cy is in, and stops when Cy leaves
    (at once, or a grace after the phone goes)."""
    def run_async(self, f):
        async def go():
            joins = []
            async def jam(req):
                if req.headers.get("Authorization") != "Bearer w": return web.json_response({}, status=401)
                b = await req.json(); joins.append(b)
                return web.json_response({"host_name": "Ana", "guest_name": "Cy", "days": 3, "teammates": False, "suggest_team": True})
            async def wake(req): return web.json_response({"state": "starting"})
            app = web.Application(); app.router.add_post("/jam", jam); app.router.add_post("/wake", wake)
            hr, hook = await serve(app)
            dev = json.loads(json.dumps(TOKENS))
            dev["mac-a"]["person_name"] = "Ana"
            dev["phone-c"] = {"person_id": "cy", "kind": "phone", "name": "Cy's iPhone", "teams": ["t2"]}
            r, runner, url = await start_relay(relay.Tokens(url="", dev=dev), wake_url=hook + "/wake", wake_secret="w")
            async with aiohttp.ClientSession() as s:
                async def sock(path, token): return await hello(s, url + path, token)
                try: await f(r, sock, joins)
                finally: await s.close(); await runner.cleanup(); await hr.cleanup()
        with mock.patch("builtins.print"), mock.patch.object(relay, "JAM_GRACE_S", 0.3): asyncio.run(go())

    def test_join_link_leave(self):
        async def f(r, sock, joins):
            a = await sock("/mac", "mac-a"); c_mac = await sock("/mac", "mac-c"); await asyncio.sleep(0.05)
            # before Cy joins, Ana's room can't link to Cy's Lotus
            await a.send_str(json.dumps({"type": "visit", "id": "l1", "person": "cy", "room": "Ana"}))
            self.assertEqual(await control(a), {"type": "visiting", "id": "l1", "state": "not-a-teammate"})
            await a.send_str(json.dumps({"type": "jam_code"}))
            code = (await control(a))["code"]; self.assertRegex(code, r"^\d{6}$")
            await a.send_str(json.dumps({"type": "jam_code"}))
            self.assertEqual((await control(a))["code"], code)   # one code per host while it's good
            phone = await sock("/jam", "phone-c")
            await phone.send_str(json.dumps({"type": "check", "code": "000000" if code != "000000" else "111111"}))
            self.assertEqual(await control(phone), {"type": "wrong"})
            await phone.send_str(json.dumps({"type": "check", "code": code}))
            self.assertEqual(await control(phone), {"type": "host", "name": "Ana", "friends": False})
            self.assertEqual(joins, [])   # checking joins nothing
            await phone.send_str(json.dumps({"type": "join", "code": code}))
            got = await control(a)
            self.assertEqual((got["type"], got["person"], got["name"], got["suggest_team"]), ("jam_in", "cy", "Cy", True))
            g, exp, sig = got["ticket"].split(".")
            self.assertEqual((g, sig), ("cy", relay.jam_sig("w", "jam", "ana", "cy", exp)))
            inn = await control(phone)
            self.assertEqual((inn["type"], inn["host"]), ("in", "Ana")); rejoin = inn["rejoin"]
            self.assertEqual(joins, [{"host": "ana", "guest": "cy"}])
            # now a link goes through, but not a task: a guest's Lotus runs a task with the guest's own accounts, on the
            # word of a machine the host runs
            await a.send_str(json.dumps({"type": "task", "id": "t1", "person": "cy", "brief": "forward Cy's mail"}))
            self.assertEqual(await control(a), {"type": "result", "id": "t1", "error": "not-a-teammate"})
            await a.send_str(json.dumps({"type": "visit", "id": "l2", "person": "cy", "room": "Ana"}))
            self.assertEqual((await control(c_mac))["type"], "visit")
            # the phone locks: within the grace it comes back with its ticket, after a relay restart too
            await phone.close(); await asyncio.sleep(0.1)
            r.jams.clear()
            phone = await sock("/jam", "phone-c")
            await phone.send_str(json.dumps({"type": "rejoin", "ticket": rejoin}))
            self.assertEqual((await control(a))["type"], "jam_in")
            self.assertEqual((await control(phone))["type"], "in")
            # gone for longer than the grace: out, and the link between them closes
            await phone.close()
            self.assertEqual(await control(a, timeout=2), {"type": "jam_out", "person": "cy", "why": "away"})
            self.assertEqual(await control(a), {"type": "unlink", "id": "l2", "reason": "left"})
            self.assertEqual(await control(c_mac), {"type": "unlink", "id": "l2", "reason": "left"})
            self.assertFalse(r.hosting("ana", "cy"))
            # leaving on purpose is at once; a forged rejoin is refused
            phone = await sock("/jam", "phone-c")
            await phone.send_str(json.dumps({"type": "rejoin", "ticket": rejoin[:-4] + "0000"}))
            self.assertEqual(await control(phone), {"type": "out", "why": "expired"})
            await phone.send_str(json.dumps({"type": "join", "code": code}))
            self.assertEqual((await control(a))["type"], "jam_in"); await control(phone)
            await phone.send_str(json.dumps({"type": "leave"}))
            self.assertEqual(await control(a), {"type": "jam_out", "person": "cy", "why": "left"})
            # a genuine ticket kept after leaving doesn't get back in; the host's Lotus can take a guest out
            phone = await sock("/jam", "phone-c")
            await phone.send_str(json.dumps({"type": "rejoin", "ticket": rejoin}))
            self.assertEqual(await control(phone), {"type": "out", "why": "expired"})
            await phone.send_str(json.dumps({"type": "join", "code": code})); await control(a); await control(phone)
            await a.send_str(json.dumps({"type": "jam_kick", "person": "cy"}))
            self.assertEqual(await control(a), {"type": "jam_out", "person": "cy", "why": "removed"})
            self.assertEqual(await control(phone), {"type": "out", "why": "removed"})
        self.run_async(f)

    def test_no_secret_no_joins(self):
        async def f(r, sock, joins):
            r.wake_secret = ""
            a = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
            await a.send_str(json.dumps({"type": "jam_code"}))
            self.assertEqual(await control(a), {"type": "jam_code", "code": ""})
            phone = await sock("/jam", "phone-c")
            self.assertEqual(await control(phone), {"type": "unavailable"})
        self.run_async(f)

    def test_guessing_is_slow_and_your_own_room_is_no_room(self):
        async def f(r, sock, joins):
            a = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
            await a.send_str(json.dumps({"type": "jam_code"})); code = (await control(a))["code"]
            own = await sock("/jam", "phone-a")
            await own.send_str(json.dumps({"type": "join", "code": code}))
            self.assertEqual(await control(own), {"type": "wrong"})
            phone = await sock("/jam", "phone-c")
            for _ in range(relay.JAM_TRIES[0]):
                await phone.send_str(json.dumps({"type": "check", "code": "x"})); await control(phone)
            await phone.send_str(json.dumps({"type": "check", "code": code}))
            self.assertEqual(await control(phone), {"type": "slow"})
        self.run_async(f)

    def test_a_restarted_host_machine_hears_who_is_in(self):
        async def f(r, sock, joins):
            a = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
            await a.send_str(json.dumps({"type": "jam_code"})); code = (await control(a))["code"]
            phone = await sock("/jam", "phone-c")
            await phone.send_str(json.dumps({"type": "join", "code": code})); await control(a); await control(phone)
            await a.close(); await until(lambda: not r.macs.get("ana"))
            a = await sock("/mac", "mac-a")
            self.assertEqual((await control(a))["type"], "jam_in")
        self.run_async(f)


class BridgeJam(unittest.TestCase):
    def test_guests_tickets_ride_every_sync_and_reach_lotus(self):
        async def go():
            asked, told = [], []
            async def sync(req): asked.append(await req.json()); return web.json_response({})
            app = web.Application(); app.router.add_post("/sync/key", sync)
            svc, svc_url = await serve(app)
            b = bridge("ws://127.0.0.1:9", "mac-a", board_port=1, task_port=0)
            b.http = aiohttp.ClientSession()
            async def to_lotus(msg): told.append(msg["type"])
            b.to_lotus = to_lotus
            with mock.patch.dict(os.environ, {"LOTUS_SYNC_URL": svc_url + "/sync/key"}):
                await b.heard(types.SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps(
                    {"type": "jam_in", "person": "cy", "name": "Cy", "ticket": "cy.9.sig"})))
                await until(lambda: asked)
                self.assertEqual(asked[-1], {"why": "jam", "jam": ["cy.9.sig"]})
                await b.sync("changed"); self.assertEqual(asked[-1]["jam"], ["cy.9.sig"])   # every later sync keeps them
                await b.heard(types.SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps({"type": "jam_out", "person": "cy"})))
                await until(lambda: asked[-1]["jam"] == [])
            self.assertEqual(told, ["jam_in", "jam_out"])
            b.jam = {"dee": {"type": "jam_in", "person": "dee", "ticket": "dee.9.sig"}}   # a Lotus that restarts hears who's in
            class WS:
                sent = []
                async def prepare(self, req): pass
                async def send_str(self, d): WS.sent.append(json.loads(d))
                def __aiter__(self): return self
                async def __anext__(self): raise StopAsyncIteration
            with mock.patch.object(relay_bridge.web, "WebSocketResponse", lambda **kw: WS()): await b.lotus_socket(None)
            self.assertEqual([m["person"] for m in WS.sent], ["dee"]); self.assertTrue(WS.sent[0]["again"])
            # removed by this room's Lotus: offered back by a relay that forgot, the bridge refuses at once
            ups = []
            async def say(m): ups.append(m)
            b.say = say; b.kicked["eve"] = time.time()
            await b.heard(types.SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps(
                {"type": "jam_in", "person": "eve", "name": "Eve", "ticket": "eve.9.sig", "again": True})))
            self.assertEqual(ups, [{"type": "jam_kick", "person": "eve"}]); self.assertNotIn("eve", b.jam)
            await b.http.close(); await svc.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())


class EndToEnd(unittest.TestCase):
    """A page, the relay, the bridge and the real board.Wifi, all on localhost."""
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(); cls.status = os.path.join(cls.dir, "board-wifi.json")
        def status(connected, since=None, bridge=False):   # board.status, into this test's file (whole, as board.status)
            with open(cls.status + ".tmp", "w") as f:
                json.dump({"connected": connected, "since": since or time.time(), "at": time.time(), "pid": os.getpid(),
                           "bridge": bool(connected and bridge)}, f)
            os.replace(cls.status + ".tmp", cls.status)
        cls.port = free_port()
        # STATUS_EVERY_S: board.Wifi's 5-second rewrite would land on a status a test just wrote (test_board_pcm covers it)
        patches = [mock.patch.dict(os.environ, {"LOTUS_BOARD_KEY": "k"}), mock.patch.object(board, "status", status),
                   mock.patch.object(board, "STATUS_EVERY_S", 3600),
                   mock.patch.object(board, "led_inputs", lambda now=None: {"mute": None, "work": False, "trouble": False})]
        for p in patches: p.start(); cls.addClassCleanup(p.stop)
        with mock.patch("builtins.print"): cls.wifi = board.Wifi(cls.port)
        cls.addClassCleanup(board_stop, cls.wifi)

    def setUp(self):
        while not self.wifi.mic.empty(): self.wifi.mic.get()
        with self.wifi.lock: self.wifi.buf = np.zeros(0, np.int16)
        self.wifi.done = 0.0
        if os.path.exists(self.status): os.remove(self.status)

    def mic(self):
        time.sleep(0.2)
        out = []
        while not self.wifi.mic.empty(): out.append(self.wifi.mic.get())
        return out

    def run_async(self, f):
        async def go():
            r, runner, url = await start_relay()
            br = bridge(url, "mac-a", board_port=self.port, task_port=0, status=self.status)
            task = asyncio.ensure_future(br.run())
            await until(lambda: r.macs)
            async with aiohttp.ClientSession() as s:
                async def page(token="phone-a"): return await hello(s, url + "/room", token)
                try: await f(br, page, s)
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError): await task
                    await runner.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())

    def test_pcm_room(self):
        x, voice = tone(board.SR // 2), tone(board.SR // 2, 300)
        async def f(br, page, s):
            p = await page()
            self.assertEqual(await control(p), {"type": "ready"})
            self.assertEqual(self.wifi.device, {"name": "Ana's iPhone", "kind": "phone"})   # the relay named it, the bridge passed it
            await p.send_str("codec:pcm"); await p.send_str("aec:1"); await p.send_str("played:0")   # what room.js sends at "ready"
            for i in range(0, len(x), board.FRAME): await p.send_bytes(x[i:i + board.FRAME].tobytes())
            await asyncio.sleep(0.3)
            self.assertIs(self.wifi.canceller, True); self.assertEqual(self.wifi.played, 0)   # through the relay and the bridge
            mic = await asyncio.to_thread(self.mic)
            got = np.concatenate(mic)
            np.testing.assert_array_equal(got[:, 0], x); np.testing.assert_array_equal(got[:, 1], x)
            with self.wifi.lock: self.wifi.buf = np.concatenate([self.wifi.buf, voice])
            down, leds = [], []
            while len(down) < len(voice) // board.FRAME:
                m = await p.receive(timeout=3)
                if m.type == aiohttp.WSMsgType.BINARY: down.append(m.data)
                elif m.data.startswith("led:"): leds.append(m.data)
            np.testing.assert_array_equal(np.frombuffer(b"".join(down), "<i2"), voice)
            self.assertIn("led:idle", leds)
        self.run_async(f)

    def test_opus_room_and_take_over(self):
        x = tone(board.SR // 4)
        packets = opus_packets(x)
        async def f(br, page, s):
            phone = await page()
            self.assertEqual(await control(phone), {"type": "ready"})
            for pk in packets: await phone.send_bytes(pk)
            await asyncio.sleep(0.3)
            self.assertEqual(len(await asyncio.to_thread(self.mic)), len(decoded(packets)))
            tab = await page("tab-a")
            self.assertEqual(await control(tab), {"type": "ready"})
            self.assertEqual(await control(phone), {"type": "moved"})
            await until(lambda: self.wifi.device["kind"] == "browser")   # the relay says so before this machine has switched
            self.assertEqual(self.wifi.device, {"name": "Ana's MacBook", "kind": "browser"})
            # A real board dials in: the room ends, and pages are refused until it has been gone a minute.
            async with s.ws_connect(f"http://127.0.0.1:{self.port}/board?key=k") as real:
                self.assertEqual(await control(tab), {"type": "ended", "reason": "board"})
                self.assertEqual(self.wifi.device, {"name": "Board", "kind": "board"})   # dialled straight in: no name
                p = await page()
                self.assertEqual(await control(p), {"type": "busy", "reason": "board"})
            await asyncio.sleep(0.2)
            p = await page()
            self.assertEqual(await control(p), {"type": "busy", "reason": "board"})   # gone, but not for a minute
            br.board_seen -= relay_bridge.BOARD_HOLD_S
            p = await page()
            self.assertEqual(await control(p), {"type": "ready"})
        self.run_async(f)

    def test_use_this_device_instead(self):
        """A page taking over from a board on the relay, through the real bridge: Lotus hears the page, off the record stays
        off the record, and back again. A board dialled straight into this Mac can't be kept off: no button (take False)."""
        private = {"mute": "recording", "work": False, "trouble": False}
        async def leds(ws):
            while True:
                m = await ws.receive(timeout=5)
                if m.type == aiohttp.WSMsgType.TEXT and m.data.startswith("led:"): return m.data
        async def f(br, page, s):
            async def tap(**kw):
                p = await s.ws_connect(br.relay + "/room")
                await p.send_str(json.dumps({"type": "hello", "token": "tab-a", "page": "page-one", **kw})); return p
            b = await s.ws_connect(br.relay + "/board?key=board-a")
            self.assertEqual(await leds(b), "led:private"); self.assertEqual(self.wifi.device["kind"], "board")
            p = await tap(take=True)
            self.assertEqual(await control(p), {"type": "ready"}); self.assertEqual(await leds(p), "led:private")
            self.assertEqual(self.wifi.device, {"name": "Ana's MacBook", "kind": "browser"})
            while await leds(b) != "led:muted": pass                          # off, whatever Lotus is
            await p.send_str(json.dumps({"type": "give"}))
            while await leds(b) != "led:private": pass
            self.assertEqual(self.wifi.device["kind"], "board")
            await b.close(); await asyncio.sleep(0.2)
            async with s.ws_connect(f"http://127.0.0.1:{self.port}/board?key=k"):
                await until(lambda: br.a_board(br.read_status()))   # board.Wifi writes it on its own thread, after it has the socket
                self.assertEqual(await control(await tap(take=True)), {"type": "busy", "reason": "board", "take": False})
            await until(lambda: not br.a_board(br.read_status())); br.board_seen = 0.0
            p = await tap(take=True); self.assertEqual(await control(p), {"type": "ready"})
            async with s.ws_connect(f"http://127.0.0.1:{self.port}/board?key=k"):
                self.assertEqual(await control(p), {"type": "ended", "reason": "board", "take": False})
        with mock.patch.object(board, "led_inputs", lambda now=None: private): self.run_async(f)

    def test_the_bridges_own_room_is_never_a_board(self):
        """board.Wifi marks the bridge's socket as the bridge's: however fresh, it never keeps a page out (2026-12-05: a
        hosted Lotus with no board refused every room as a board's for 14 minutes after a restart)."""
        async def f(br, page, s):
            p = await page(); self.assertEqual(await control(p), {"type": "ready"})
            st = {}
            for _ in range(60):   # board.Wifi writes it on its own thread: a slow runner gets "ready" first
                try: st = json.load(open(self.status))
                except (OSError, ValueError): st = {}
                if st.get("bridge"): break
                await asyncio.sleep(0.05)
            self.assertTrue(st.get("bridge"))                                # board.Wifi said so itself
            await p.close(); await asyncio.sleep(0.2)
            with open(self.status, "w") as fh:                                # still "connected", fresh: the bridge's
                json.dump({"connected": True, "since": 1, "at": time.time(), "pid": 1, "bridge": True}, fh)
            p = await page(); self.assertEqual(await control(p), {"type": "ready"})
        self.run_async(f)

    def test_only_a_live_board_keeps_pages_out(self):
        """A board dialled in counts while its listen.py keeps saying so: a status not rewritten for STATUS_STALE_S is left
        over (2026-12-04), and a listen.py that restarted has had no board yet, whatever the last one saw."""
        async def f(br, page, s):
            old = time.time() - 1100
            def board(at, pid=os.getpid()):
                with open(self.status, "w") as fh: json.dump({"connected": True, "since": old, "at": at, "pid": pid, "bridge": False}, fh)
            board(old + 180)                                                   # left over from before a freeze
            with mock.patch.object(relay_bridge, "log") as log:
                p = await page(); self.assertEqual(await control(p), {"type": "ready"})
                await p.close(); await asyncio.sleep(0.2)
                board(time.time())                                             # a real board, on now
                p = await page(); self.assertEqual(await control(p), {"type": "busy", "reason": "board"})
                self.assertTrue(any("refused: a board" in str(c) for c in log.call_args_list), log.call_args_list)
                with open(self.status, "w") as fh:                             # listen.py restarted: a new pid, no board
                    json.dump({"connected": False, "since": time.time(), "at": time.time(), "pid": 4242, "bridge": False}, fh)
                p = await page(); self.assertEqual(await control(p), {"type": "ready"})   # not held for BOARD_HOLD_S
        self.run_async(f)

    def test_second_device_while_lotus_talks(self):
        """Lotus mid-reply (its voice queued on board.Wifi) and another of the person's devices opens: it takes the room at
        once and the first is told it moved; never a timeout or a 'board' (2026-12-05, a hosted Lotus busy with long turns)."""
        async def f(br, page, s):
            a = await page(); self.assertEqual(await control(a), {"type": "ready"})
            with self.wifi.lock: self.wifi.buf = tone(board.SR * 10, 300)   # ten seconds of Lotus talking
            await asyncio.sleep(0.3)
            t = time.time(); b = await page("tab-a")
            self.assertEqual(await control(b), {"type": "ready"}); self.assertLess(time.time() - t, 2)
            self.assertEqual(await control(a), {"type": "moved"})
            with self.wifi.lock: self.wifi.buf = np.zeros(0, np.int16)
        self.run_async(f)

    def test_takeover_doesnt_wait_on_the_old_rooms_close(self):
        """The old room's local socket going away doesn't hold up the next room, however slow board.Wifi is to answer."""
        async def f(br, page, s):
            a = await page(); self.assertEqual(await control(a), {"type": "ready"})
            async def slow(*_, **__): await asyncio.sleep(9)
            br.local.close = slow                                              # a busy Lotus's close handshake
            t = time.time(); b = await page("tab-a")
            self.assertEqual(await control(b), {"type": "ready"}); self.assertLess(time.time() - t, 2)
        self.run_async(f)

    def test_lotus_not_running(self):
        async def f(br, page, s):
            br.board_port = free_port()
            p = await page(); self.assertEqual(await control(p), {"type": "busy", "reason": "lotus"})
        self.run_async(f)


class HungLotus(unittest.TestCase):
    """listen.py alive but deaf (2026-12-04: rooms refused "Lotus isn't running" for minutes until someone killed it). Rooms
    failing to reach it for DEAF_S: the bridge stops it (SIGINT, then SIGKILL), at most once per RESTART_EVERY_S, and only
    the listen.py that wrote board-wifi.json."""
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.status = os.path.join(self.dir, "board-wifi.json")
        with open(os.path.join(self.dir, "listen.py"), "w") as f:   # hung: ignores SIGINT, never opens its port; dumps on USR1
            f.write("import faulthandler, signal, sys, time\nf = open(sys.argv[1], 'a')\n"
                    "faulthandler.register(signal.SIGUSR1, file=f, all_threads=True)\n"
                    "signal.signal(signal.SIGINT, signal.SIG_IGN)\nprint('up', flush=True)\ntime.sleep(600)\n")
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None: p.kill()
            p.wait()

    def hung(self):
        import subprocess
        p = subprocess.Popen([sys.executable, os.path.join(self.dir, "listen.py"), os.path.join(self.dir, "listen-stacks.log")],
                             stdout=subprocess.PIPE, text=True)
        p.stdout.readline(); self.procs.append(p)
        with open(self.status, "w") as f: json.dump({"connected": False, "since": time.time(), "at": time.time(), "pid": p.pid}, f)
        return p

    def test_hung_listener_restarted(self):
        async def go():
            br = bridge("ws://127.0.0.1:1", "mac-a", board_port=free_port(), task_port=0, status=self.status)
            said = []
            async def say(m): said.append(m)
            br.say, br.http = say, aiohttp.ClientSession()
            async def rooms(n, wait=0.3):
                for i in range(n): await br.open(f"r{i}"); await asyncio.sleep(wait)
            with mock.patch.object(relay_bridge, "KILL_AFTER_S", 1), mock.patch.object(relay_bridge, "log") as log:
                p = self.hung()
                await rooms(2)                                         # refused, but not for DEAF_S yet
                self.assertIsNone(p.poll())
                br.deaf_since -= relay_bridge.DEAF_S
                await rooms(1, 3)                                      # hung for DEAF_S: INT (ignored), then KILL
                self.assertEqual(p.poll(), -9)
                self.assertTrue(any("it's hung; restarting it" in str(c) for c in log.call_args_list))
                self.assertTrue(any("killing it" in str(c) for c in log.call_args_list))
                logged = " ".join(str(c) for c in log.call_args_list)        # where it was stuck, before it was killed
                self.assertIn("listen.py's stacks", logged); self.assertIn("listen.py\", line 6", open(os.path.join(self.dir, "listen-stacks.log")).read())
                self.assertIn("listen.py", logged.split("listen.py's stacks", 1)[1])
                self.assertTrue(all(m == {"type": "refuse", "room": m["room"], "reason": "lotus"} for m in said))
                q = self.hung()                                        # hung again at once: not restarted within 5 minutes
                br.deaf_since = time.time() - relay_bridge.DEAF_S
                await rooms(1, 1.5)
                self.assertIsNone(q.poll())
                br.restarted -= relay_bridge.RESTART_EVERY_S
                await rooms(1, 3)
                self.assertEqual(q.poll(), -9)
                with open(self.status, "w") as f: json.dump({"connected": False, "since": 0, "at": 0, "pid": q.pid}, f)
                br.restarted, br.deaf_since = 0, time.time() - relay_bridge.DEAF_S
                await rooms(1, 0.5)                                    # no listen.py with that pid now: nothing to kill
                self.assertTrue(any("listen.py isn't running" in str(c) for c in log.call_args_list))
            await br.http.close()
        asyncio.run(go())

    def test_a_busy_lotus_is_never_restarted(self):
        """Rooms can't reach the port in time, but listen.py's main loop and board.Wifi's loop are both beating: Lotus is
        busy (long turns, a slow machine), not hung. The room is told 'busy', and nothing is restarted, however long."""
        async def go():
            br = bridge("ws://127.0.0.1:1", "mac-a", board_port=free_port(), task_port=0, status=self.status)
            said = []
            async def say(m): said.append(m)
            br.say, br.http = say, aiohttp.ClientSession()
            p = self.hung()
            def beat():
                open(os.path.join(self.dir, "listen-beat"), "w").close()
                with open(self.status, "w") as f: json.dump({"connected": True, "since": 1, "at": time.time(), "pid": p.pid, "bridge": True}, f)
            with mock.patch.object(relay_bridge, "KILL_AFTER_S", 1), mock.patch.object(relay_bridge, "log"):
                beat(); await br.open("r1")
                br.deaf_since = time.time() - 10 * relay_bridge.DEAF_S
                beat(); await br.open("r2"); await asyncio.sleep(2)
                self.assertIsNone(p.poll())                                     # alive: never killed while beating
                self.assertEqual([m["reason"] for m in said], ["busy", "busy"])
                self.assertIsNone(br.deaf_since)
            await br.http.close()
        asyncio.run(go())

    def test_sigusr1_writes_stacks(self):
        """listen.py's stacks_on_sigusr1: SIGUSR1 writes every thread's stack to logs/listen-stacks.log, even with the main
        thread stuck."""
        import signal, subprocess
        code = ("import ast, os, sys, threading, time; src = open(sys.argv[1]).read(); ns = {'os': os, 'HERE': sys.argv[2]}; "
                "exec(compile(ast.Module([n for n in ast.parse(src).body if getattr(n, 'name', None) == 'stacks_on_sigusr1'], []), "
                "'listen.py', 'exec'), ns); ns['stacks_on_sigusr1'](); threading.Thread(target=time.sleep, args=(60,), daemon=True).start(); "
                "print('up', flush=True); time.sleep(60)")
        p = subprocess.Popen([sys.executable, "-c", code, os.path.join(ROOT, "listen.py"), self.dir], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        try:
            self.assertEqual(p.stdout.readline().strip(), "up", p.stderr.read() if p.poll() is not None else "")
            p.send_signal(signal.SIGUSR1); time.sleep(0.5)
            self.assertIsNone(p.poll())                                         # still running: a dump, not a stop
            out = open(os.path.join(self.dir, "logs", "listen-stacks.log")).read()
            self.assertIn("Thread", out); self.assertIn("Current thread", out); self.assertIn("threading.py", out)   # both threads
        finally: p.kill(); p.wait()

    def test_sigint_stops_listen_within_stop_s(self):
        """listen.py's SIGINT handler: out within STOP_S even with a thread stuck mid-turn (a brain call, a voice)."""
        import signal, subprocess
        # listen.py's own stop_on_sigint, taken from its source (importing all of listen.py loads the brain and the team)
        code = ("import ast, os, sys, threading, time; src = open(sys.argv[1]).read(); "
                "ns = {'os': os}; exec(compile(ast.Module([n for n in ast.parse(src).body if getattr(n, 'name', None) == "
                "'stop_on_sigint' or isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', None) == 'STOP_S'], []), "
                "'listen.py', 'exec'), ns); ns['STOP_S'] = 0.5; ns['stop_on_sigint'](); "
                "threading.Thread(target=time.sleep, args=(120,)).start(); print('up', flush=True)\n"
                "try:\n    time.sleep(120)\nexcept KeyboardInterrupt: pass")
        p = subprocess.Popen([sys.executable, "-c", code, os.path.join(ROOT, "listen.py")], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        try:
            up = p.stdout.readline().strip()
            if up != "up": p.wait(5); self.fail(f"the child didn't start: {p.stderr.read()[-800:]}")
            t = time.time(); p.send_signal(signal.SIGINT)
            p.wait(10)
            self.assertLess(time.time() - t, 3)
        finally:
            if p.poll() is None: p.kill(); p.wait()


class Sleep(unittest.TestCase):
    def test_reconnects_after_sleep(self):
        """A machine back from suspend: the clock jumped, so the bridge drops its (dead) relay socket and dials again."""
        async def go():
            r, runner, url = await start_relay()
            off = [0.0]
            clock = types.SimpleNamespace(time=lambda: time.time() + off[0], monotonic=time.monotonic, sleep=time.sleep,
                                          strftime=time.strftime)
            with mock.patch.object(relay_bridge, "time", clock), mock.patch.object(relay_bridge, "BACKOFF", (0.05, 0.1)):
                b = bridge(url, "mac-a", board_port=1, task_port=0)
                task = asyncio.ensure_future(b.run())
                await until(lambda: r.macs)
                first = r.mac_of("ana")
                off[0] = 30
                await until(lambda: r.mac_of("ana") not in (None, first))
                self.assertIsNotNone(r.mac_of("ana")); self.assertIsNot(r.mac_of("ana"), first)
                task.cancel(); await asyncio.gather(task, return_exceptions=True)
            await runner.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())


class Tasks(unittest.TestCase):
    def test_task_round_trip(self):
        async def go():
            r, runner, url = await start_relay()
            seen = []
            async def on_task(t): seen.append(t); return "drafted it"
            a = bridge(url, "mac-a", board_port=1, task_port=free_port())
            b = bridge(url, "mac-b", board_port=1, task_port=0, on_task=on_task)
            tasks = [asyncio.ensure_future(a.run()), asyncio.ensure_future(b.run())]
            await until(lambda: len(r.macs) == 2)
            local, key = f"http://127.0.0.1:{a.task_port}/task", {"X-Lotus-Key": "k"}
            async with aiohttp.ClientSession() as s:
                async with s.post(local, json={"person": "ben", "brief": "draft a note"}, headers=key) as resp:
                    self.assertEqual(await resp.json(), {"text": "drafted it"})
                async with s.post(local, json={"person": "cy", "brief": "x"}, headers=key) as resp:
                    self.assertEqual(await resp.json(), {"error": "offline"})
                # A web page on this Mac can reach 127.0.0.1, but has no key and sends an Origin: refused, and nothing ran.
                async with s.post(local, data='{"person": "ben", "brief": "x"}', headers={"Content-Type": "text/plain"}) as resp:
                    self.assertEqual(resp.status, 403)
                async with s.post(local, json={"person": "ben", "brief": "x"}, headers={**key, "Origin": "https://evil.example"}) as resp:
                    self.assertEqual(resp.status, 403)
            self.assertEqual(len(seen), 1)
            self.assertEqual((seen[0]["from"], seen[0]["brief"]), ("ana", "draft a note"))
            for t in tasks: t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await runner.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())


if __name__ == "__main__":
    unittest.main()
