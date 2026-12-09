"""A call bot's sockets through the relay (docs/room.md, "The wire", calls): the ticket, the page served by the relay,
the realtime and page sockets carried to a stand-in call server through a real bridge's legs, waking a sleeping
machine, refusals, and a room running beside a call. No network:

    .venv/bin/python -m unittest tests.test_relay_calls
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, hashlib, hmac, json, os, sys, tempfile, unittest
from unittest import mock

import aiohttp
from aiohttp import WSMsgType, web

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "relay"))
import relay_bridge
try: import relay
except ImportError: raise unittest.SkipTest("relay/ isn't in this tree")
from test_relay import TOKENS, bridge, control, hello, serve, until

SECRET = "w"


def url_for(base, person, path, bot="b1", k="kk", t=None, secret=SECRET, **more):
    t = relay.call_ticket(secret, person, bot) if t is None else t
    q = "&".join(f"{a}={b}" for a, b in {"bot": bot, "k": k, "t": t, **more}.items())
    return f"{base}/call/{person}/{path}?{q}"


class FakeCall:
    """call.py's /rt, /video and /voice: checks k, records what arrives and the query it was opened with, and can send."""
    def __init__(self):
        self.got, self.queries, self.socks = [], [], []

    def app(self):
        async def sock(req):
            if req.query.get("k") != "kk": return web.Response(status=403)
            ws = web.WebSocketResponse(max_msg_size=0); await ws.prepare(req)
            self.queries.append((req.path, dict(req.query))); self.socks.append(ws)
            async for m in ws:
                if m.type in (WSMsgType.TEXT, WSMsgType.BINARY): self.got.append((req.path, m.data))
            self.socks.remove(ws)
            return ws
        a = web.Application(); a.router.add_get("/rt", sock); a.router.add_get("/voice", sock); a.router.add_get("/video", sock)
        return a


async def data(ws, timeout=3):
    """The next text or binary message on ws, or "closed"."""
    m = await ws.receive(timeout=timeout)
    return "closed" if m.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING) else m.data


class Calls(unittest.TestCase):
    def run_async(self, f, secret=SECRET):
        async def go():
            calls = []
            async def wake(req):
                calls.append(await req.json())
                return web.json_response({"state": "starting"})
            hook_app = web.Application(); hook_app.router.add_post("/wake", wake)
            hr, hook = await serve(hook_app)
            fake = FakeCall(); fr, furl = await serve(fake.app())
            call_port = fake.port = int(furl.rsplit(":", 1)[1])
            dev = json.loads(json.dumps(TOKENS))
            dev["mac-a"]["name"] = relay.CALL_MAC        # Ana's hosted machine: the one calls go to
            dev["home-a"] = {"person_id": "ana", "kind": "mac", "name": "Ana's Mac", "teams": ["t1"]}   # a Mac she paired too
            r = relay.Relay(relay.Tokens(url="", dev=dev), wake_url=hook + "/wake", wake_secret=secret)
            runner, url = await serve(r.app())
            bridges = []
            def start(token="mac-a", **kw):
                b = bridge(url, token, board_port=1, task_port=0, call_port=call_port, **kw)
                bridges.append((b, asyncio.ensure_future(b.run())))
                return b
            async with aiohttp.ClientSession() as s:
                try: await f(r, s, url, fake, start, calls)
                finally:
                    for _, t in bridges: t.cancel()
                    await asyncio.gather(*(t for _, t in bridges), return_exceptions=True)
                    await runner.cleanup(); await fr.cleanup(); await hr.cleanup()
        with mock.patch("builtins.print"), mock.patch.object(relay_bridge, "BACKOFF", (0.05, 0.1)): asyncio.run(go())

    def test_ticket(self):
        want = hmac.new(b"sec", b"call:ana:b1", hashlib.sha256).hexdigest()[:32]
        self.assertEqual(relay.call_ticket("sec", "ana", "b1"), want)

    def test_bad_ticket_is_403_and_wakes_nothing(self):
        async def f(r, s, url, fake, start, calls):
            for u in (url_for(url, "ana", "rt", t=""), url_for(url, "ana", "rt", t="0" * 32),
                      url_for(url, "ben", "rt", t=relay.call_ticket(SECRET, "ana", "b1")),   # Ana's ticket on Ben's URL
                      url_for(url, "ana", "rt", t="é"), url_for(url, "ana", "voice", t="x"),
                      url_for(url, "ana", "page", t="x"), url_for(url, "ana", "rt", bot="")):
                async with s.get(u) as resp: self.assertEqual(resp.status, 403, u)
            with self.assertRaises(aiohttp.WSServerHandshakeError) as e: await s.ws_connect(url_for(url, "ana", "rt", t="x"))
            self.assertEqual(e.exception.status, 403)
            async with s.get(url_for(url, "ana", "other")) as resp: self.assertEqual(resp.status, 404)   # a good ticket
            await asyncio.sleep(0.1)
            self.assertEqual(calls, []); self.assertEqual(r.chans, {})
        self.run_async(f)

    def test_no_secret_serves_no_calls(self):
        async def f(r, s, url, fake, start, calls):
            for path in ("rt", "page"):
                async with s.get(url_for(url, "ana", path, secret="")) as resp: self.assertEqual(resp.status, 403)
            self.assertEqual(calls, [])
        self.run_async(f, secret="")

    def test_page_without_a_machine(self):
        async def f(r, s, url, fake, start, calls):
            async with s.get(url_for(url, "ana", "page", role="camera")) as resp:
                self.assertEqual(resp.status, 200)
                html = await resp.text()
            self.assertIn("<div class=\"kicker\">Lotus</div>", html)
            self.assertNotIn("BRAND_LABEL", html); self.assertNotIn("COMPANY_NAME", html)
            self.assertNotIn("MARK_PATH", html)
            self.assertIn("Shared by Lotus", html)
            self.assertEqual(calls, []); self.assertEqual(r.macs, {})
        self.run_async(f)

    def test_rt_and_voice_through_a_bridge(self):
        async def f(r, s, url, fake, start, calls):
            b = start(); await until(lambda: r.macs)
            rt = await s.ws_connect(url_for(url, "ana", "rt"))
            await rt.send_str('{"event": "1"}'); await rt.send_bytes(b"\x01\x02"); await rt.send_str('{"event": "2"}')
            await until(lambda: len(fake.got) == 3)
            self.assertEqual(fake.got, [("/rt", '{"event": "1"}'), ("/rt", b"\x01\x02"), ("/rt", '{"event": "2"}')])
            self.assertEqual(fake.queries, [("/rt", {"bot": "b1", "k": "kk"})])   # t stays at the relay
            # A second socket at once: the page's voice socket.
            voice = await s.ws_connect(url_for(url, "ana", "voice", role="camera"))
            await until(lambda: len(fake.socks) == 2)
            self.assertEqual(fake.queries[1], ("/voice", {"bot": "b1", "k": "kk", "role": "camera"}))
            self.assertEqual(len(b.legs), 2)
            rt_srv, voice_srv = fake.socks
            await rt_srv.send_str("from call"); await rt_srv.send_bytes(b"\x09" * 3000)
            await voice_srv.send_str('{"status": "listening"}')
            self.assertEqual([await data(rt), await data(rt)], ["from call", b"\x09" * 3000])
            self.assertEqual(await data(voice), '{"status": "listening"}')
            await voice.send_bytes(b"up")
            await until(lambda: ("/voice", b"up") in fake.got)
            self.assertIn(("/voice", b"up"), fake.got)
            # The bot's socket closing closes the call server's, and the leg is gone on both machines.
            await rt.close()
            await until(lambda: len(fake.socks) == 1)
            self.assertEqual(fake.socks, [voice_srv]); await until(lambda: len(b.legs) == 1)
            self.assertEqual(len(b.legs), 1)
            # The call server ending closes the bot's socket.
            await voice_srv.close()
            self.assertEqual(await data(voice), "closed")
            await until(lambda: not b.legs)
            self.assertEqual(b.legs, set()); self.assertEqual(r.chans, {})
        self.run_async(f)

    def test_video_has_its_own_socket_and_isnt_held_while_the_machine_wakes(self):
        """Recall's video comes on its own socket (call.py's /video): nothing of it is held while the machine wakes
        (big, and stale by then), the realtime socket's lines are; once the leg is up it goes through."""
        async def f(r, s, url, fake, start, calls):
            rt = await s.ws_connect(url_for(url, "ana", "rt"))
            video = await s.ws_connect(url_for(url, "ana", "video"))
            await rt.send_str('{"event": "transcript.data"}')
            for _ in range(3): await video.send_str('{"event": "video_separate_h264.data", "data": "' + "A" * 1000 + '"}')
            await until(lambda: calls); await asyncio.sleep(0.1)
            start()
            await until(lambda: ("/rt", '{"event": "transcript.data"}') in fake.got)
            for _ in range(100):   # a stream: what comes before its leg is up is dropped, not held
                await video.send_str("frame")
                if ("/video", "frame") in fake.got: break
                await asyncio.sleep(0.02)
            self.assertEqual(fake.got[0], ("/rt", '{"event": "transcript.data"}'))
            self.assertEqual({d for p, d in fake.got if p == "/video"}, {"frame"})   # none of what was sent while it woke
        self.run_async(f)

    def test_only_the_hosted_machine_takes_a_call(self):
        """Another Mac Ana paired doesn't hold her call key (and mustn't hear her calls): the hosted machine is woken
        and the call goes to it, even with her Mac connected."""
        async def f(r, s, url, fake, start, calls):
            start("home-a")
            await until(lambda: r.macs.get("ana"))
            rt = await s.ws_connect(url_for(url, "ana", "rt"))
            await rt.send_str("hello")
            await until(lambda: calls)
            self.assertEqual(calls, [{"person_id": "ana", "why": "call"}])
            await asyncio.sleep(0.2)
            self.assertEqual(fake.queries, [])                 # nothing reached call.py through her Mac
            start()                                            # the hosted machine comes up
            await until(lambda: fake.got == [("/rt", "hello")])
        self.run_async(f)

    def test_wakes_a_sleeping_machine(self):
        async def f(r, s, url, fake, start, calls):
            rt = await s.ws_connect(url_for(url, "ana", "rt"))
            sent = ['{"event": "a"}', b"\x00" * 10, '{"event": "b"}', b"\x01", '{"event": "c"}']
            for m in sent: await (rt.send_bytes if isinstance(m, bytes) else rt.send_str)(m)
            await until(lambda: calls)
            self.assertEqual(calls, [{"person_id": "ana", "why": "call"}])
            await asyncio.sleep(0.2)
            start()   # the machine's bridge, up after the wake
            await until(lambda: len(fake.got) == len(sent))
            self.assertEqual([d for _, d in fake.got], sent)   # held while it woke, delivered in order
            await rt.send_str("after"); await until(lambda: len(fake.got) == len(sent) + 1)
            self.assertEqual(fake.got[-1], ("/rt", "after"))
            self.assertEqual(len(calls), 1)
        self.run_async(f)

    def test_hold_is_bounded(self):
        async def f(r, s, url, fake, start, calls):
            with mock.patch.object(relay, "CALL_HOLD", (3, 1 << 20)):
                rt = await s.ws_connect(url_for(url, "ana", "rt"))
                for i in range(6): await rt.send_str(str(i))
                await until(lambda: calls); await asyncio.sleep(0.1)
                start()
                await until(lambda: len(fake.got) == 3)
                await asyncio.sleep(0.1)
                self.assertEqual([d for _, d in fake.got], ["3", "4", "5"])   # the oldest dropped
        self.run_async(f)

    def test_machine_that_never_comes(self):
        async def f(r, s, url, fake, start, calls):
            with mock.patch.object(relay, "WAKE_S", 0.2):
                rt = await s.ws_connect(url_for(url, "ana", "rt"))
                self.assertEqual(await data(rt), "closed")
                self.assertEqual(r.chans, {})
        self.run_async(f)

    def test_call_server_refuses(self):
        async def f(r, s, url, fake, start, calls):
            b = start(); await until(lambda: r.macs)
            rt = await s.ws_connect(url_for(url, "ana", "rt", k="wrong"))   # call.py says 403
            self.assertEqual(await data(rt), "closed")
            await until(lambda: not b.legs)
            self.assertEqual(r.chans, {}); self.assertEqual(b.legs, set()); self.assertEqual(fake.socks, [])
            b.call_port = 1   # call.py not up: refused too
            rt = await s.ws_connect(url_for(url, "ana", "rt"))
            self.assertEqual(await data(rt), "closed")
        self.run_async(f)

    def test_leg_checks(self):
        """With a stand-in machine: only a machine of the call's person may take a chan, once; a chan the machine never
        answers, or whose machine leaves, closes the bot's socket."""
        async def f(r, s, url, fake, start, calls):
            mac = await hello(s, url + "/mac", "mac-a"); await asyncio.sleep(0.05)
            rt = await s.ws_connect(url_for(url, "ana", "rt"))
            await rt.send_str("early")
            ask = await control(mac)
            self.assertEqual((ask["type"], ask["path"], ask["query"]), ("call", "rt", "bot=b1&k=kk"))
            chan = ask["chan"]
            async def leg(token, cid=chan):
                ws = await s.ws_connect(url + "/chan")
                await ws.send_str(json.dumps({"type": "hello", "token": token, "chan": cid}))
                return ws
            for token, cid in (("mac-b", chan), ("phone-a", chan), ("nope", chan), ("mac-a", "unknown")):
                ws = await leg(token, cid)
                self.assertEqual(await data(ws), "closed", token)
                self.assertEqual(ws.close_code, 4403)
            self.assertIn(chan, r.chans)   # still waiting for the right machine
            good = await leg("mac-a")
            self.assertEqual(await data(good), "early")
            self.assertEqual(await data(await leg("mac-a")), "closed")   # taken
            await good.send_bytes(b"down"); self.assertEqual(await data(rt), b"down")
            await rt.send_str("up"); self.assertEqual(await data(good), "up")
            await good.close(); self.assertEqual(await data(rt), "closed")
            # The machine says nothing within OPEN_S, or leaves: the bot's socket is closed.
            with mock.patch.object(relay, "OPEN_S", 0.2):
                rt = await s.ws_connect(url_for(url, "ana", "rt")); await control(mac)
                self.assertEqual(await data(rt), "closed")
                rt = await s.ws_connect(url_for(url, "ana", "rt")); ask = await control(mac)
                await mac.send_str(json.dumps({"type": "call_refused", "chan": ask["chan"], "status": 403}))
                self.assertEqual(await data(rt), "closed")
            rt = await s.ws_connect(url_for(url, "ana", "rt")); await control(mac)
            await mac.close()
            self.assertEqual(await data(rt), "closed")
            self.assertEqual(r.chans, {})
        self.run_async(f)

    def test_spliced_leg_outlives_the_main_socket(self):
        async def f(r, s, url, fake, start, calls):
            b = start(); await until(lambda: r.macs)
            rt = await s.ws_connect(url_for(url, "ana", "rt"))
            await until(lambda: fake.socks)
            first = r.mac_of("ana")
            await b.up.close()   # the main socket drops and the bridge dials again
            await until(lambda: r.mac_of("ana") not in (None, first))
            self.assertIsNotNone(r.mac_of("ana")); self.assertIsNot(r.mac_of("ana"), first)
            self.assertEqual(len(b.legs), 1)
            await rt.send_str("still here"); await until(lambda: fake.got)
            self.assertEqual(fake.got, [("/rt", "still here")])
        self.run_async(f)

    def test_room_beside_a_call(self):
        """A room's audio and a call's events at once, through one bridge, neither disturbing the other."""
        async def f(r, s, url, fake, start, calls):
            heard = []
            async def board_sock(req):
                ws = web.WebSocketResponse(); await ws.prepare(req)
                async for m in ws:
                    heard.append(m.data)
                    if m.type == WSMsgType.BINARY: await ws.send_bytes(b"voice:" + m.data)
                return ws
            ba = web.Application(); ba.router.add_get("/board", board_sock)
            br_runner, burl = await serve(ba)
            status = os.path.join(tempfile.mkdtemp(), "board-wifi.json")
            b = bridge(url, "mac-a", board_port=int(burl.rsplit(":", 1)[1]), task_port=0, status=status,
                       call_port=fake.port)
            task = asyncio.ensure_future(b.run())
            try:
                await until(lambda: r.macs)
                page = await hello(s, url + "/room", "phone-a")
                self.assertEqual(await control(page), {"type": "ready"})
                rid = b.room
                rt = await s.ws_connect(url_for(url, "ana", "rt"))
                await rt.send_str('{"event": "x"}'); await until(lambda: fake.got)
                await page.send_bytes(b"mic")
                self.assertEqual(await data(page), b"voice:mic")
                self.assertEqual((b.room, b.local is not None), (rid, True))
                await fake.socks[0].send_str("to bot"); self.assertEqual(await data(rt), "to bot")
                await rt.close(); await until(lambda: not b.legs)
                await page.send_bytes(b"mic2")
                self.assertEqual(await data(page), b"voice:mic2")   # the room carries on
                self.assertEqual(b.room, rid)
                self.assertEqual(heard, [b"mic", b"mic2"])
            finally:
                task.cancel(); await asyncio.gather(task, return_exceptions=True); await br_runner.cleanup()
        self.run_async(f)


if __name__ == "__main__":
    unittest.main()
