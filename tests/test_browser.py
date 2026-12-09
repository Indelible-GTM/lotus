"""browser.py against a stand-in for Chrome's DevTools: commands and answers, the screencast, and getting the call's
picture back by itself after the connection drops. No Chrome.

    .venv/bin/python -m unittest discover -s tests
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, json, os, sys, unittest, unittest.mock
from aiohttp import web, WSMsgType

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import browser


class FakeChrome:
    """Tabs by id; a hung tab takes commands and never answers (its page froze). /json/new and /json/close/<id> make
    and close tabs, as Chrome's do (they answer while a tab is frozen)."""
    def __init__(self, hung=False): self.methods, self.sockets, self.tabs, self.next = [], [], {"1": hung}, 2

    def app(self):
        a = web.Application()
        async def lst(req):
            return web.json_response([{"type": "page", "id": i, "webSocketDebuggerUrl": f"ws://127.0.0.1:1/devtools/page/{i}"} for i in self.tabs])
        async def ver(req): return web.json_response({"Browser": "Chrome/158.0"})
        async def page(req):
            tab = req.match_info["id"]
            ws = web.WebSocketResponse(); await ws.prepare(req); self.sockets.append(ws)
            async for m in ws:
                d = json.loads(m.data); self.methods.append(d["method"])
                if self.tabs.get(tab): continue   # frozen: never answers
                res = {"data": "AAAA"} if d["method"] == "Page.captureScreenshot" else {}
                if d["method"] == "Runtime.evaluate":
                    res = {"result": {"value": "complete" if "readyState" in d["params"]["expression"] else json.dumps(["https://x", "X"])}}
                await ws.send_str(json.dumps({"id": d["id"], "result": res}))
                if d["method"] == "Page.startScreencast":
                    await ws.send_str(json.dumps({"method": "Page.screencastFrame", "params": {"data": "FRAME", "sessionId": 1}}))
            return ws
        async def new(req):
            i = str(self.next); self.next += 1; self.tabs = {i: False, **self.tabs}   # the new tab is listed first
            self.methods.append("new")
            return web.json_response({"type": "page", "id": i, "webSocketDebuggerUrl": f"ws://127.0.0.1:1/devtools/page/{i}"})
        async def close(req):
            self.tabs.pop(req.match_info["id"], None); self.methods.append("close")
            return web.Response(text="Target is closing")
        a.router.add_get("/json/list", lst); a.router.add_get("/json/version", ver)
        a.router.add_put("/json/new", new); a.router.add_get("/json/close/{id}", close)
        a.router.add_get("/devtools/page/{id}", page)
        return a


class Browse(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.chrome = FakeChrome()
        self.runner = web.AppRunner(self.chrome.app()); await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0); await site.start()
        self.b = browser.Browser(f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}")

    async def asyncTearDown(self):
        self.b.on_frame = None; await self.b.close(); await self.runner.cleanup()

    async def test_open_reaches_chrome_on_the_address_we_used_not_the_one_it_names(self):
        self.assertEqual(await self.b.open("example.com"), {"url": "https://x", "title": "X"})
        self.assertIn("Page.navigate", self.chrome.methods)

    async def test_the_stream_comes_back_after_the_connection_drops(self):
        frames = []
        await self.b.stream(frames.append)
        await asyncio.sleep(0.1)
        n = len(frames)
        for ws in self.chrome.sockets: await ws.close()   # the tailnet blinked
        await asyncio.sleep(4)
        self.assertGreaterEqual(self.chrome.methods.count("Page.startScreencast"), 2)
        self.assertGreater(len(frames), n)

    async def test_a_frozen_tab_is_replaced_and_the_page_opens(self):
        """Dec 2: a paint app left open overnight froze the tab, and Lotus couldn't open anything in a call."""
        self.chrome.tabs = {"1": True}
        with unittest.mock.patch.object(browser, "PING_S", 0.3):
            self.assertEqual(await self.b.open("https://docs.google.com/document/u/0/"), {"url": "https://x", "title": "X"})
        self.assertEqual(list(self.chrome.tabs), ["2"])
        self.assertEqual([m for m in self.chrome.methods if m in ("new", "close")], ["new", "close"])

    async def test_a_command_the_tab_never_answers_is_hung_not_a_hang(self):
        await self.b.connect()
        self.chrome.tabs["1"] = True   # freezes while connected
        with self.assertRaises(browser.Hung): await self.b.send("Page.navigate", _timeout=0.3, url="https://x")

    async def test_not_running_is_a_plain_error(self):
        b = browser.Browser("http://127.0.0.1:1")
        with self.assertRaises(browser.BrowserError): await b.open("https://example.com")
        await b.close()


if __name__ == "__main__":
    unittest.main()
