"""Lotus's own browser: a Chrome signed in to its own Google account (team.py's browser_account), driven over the DevTools protocol (CDP), that a
call can watch as Lotus's screen share (call.py streams its frames to the share page) and Lotus's workers can use like
a person: open a link, look at the screen, click, type, scroll.

    LOTUS_BROWSER_CDP=http://127.0.0.1:9333    # where that Chrome's DevTools listen (started with --remote-debugging-port)

One tab, 1280x720 (the size a Recall screenshare renders), so what the call sees is exactly what the worker sees. Each
screenshot is what's on screen now; a click is at its pixel coordinates. Google Docs draws its page on a canvas, so it
can't be read as text: look at it (screenshot), or edit it through the Docs API and watch the change land.
"""
import asyncio, base64, contextlib, itertools, json, os, time, urllib.parse
import aiohttp
import background

CDP = os.environ.get("LOTUS_BROWSER_CDP", "http://127.0.0.1:9333")
W, H = 1280, 720
# Chrome's own user agent, without "Headless": Google serves some apps a "browser not supported" page otherwise
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{v} Safari/537.36"
KEYS = {"enter": ("Enter", 13, "\r"), "tab": ("Tab", 9, "\t"), "escape": ("Escape", 27, ""), "backspace": ("Backspace", 8, ""),
        "delete": ("Delete", 46, ""), "pagedown": ("PageDown", 34, ""), "pageup": ("PageUp", 33, ""),
        "arrowdown": ("ArrowDown", 40, ""), "arrowup": ("ArrowUp", 38, ""), "arrowleft": ("ArrowLeft", 37, ""),
        "arrowright": ("ArrowRight", 39, ""), "home": ("Home", 36, ""), "end": ("End", 35, "")}
MODS = {"alt": 1, "ctrl": 2, "control": 2, "meta": 4, "cmd": 4, "command": 4, "shift": 8}


class BrowserError(Exception): pass


class Hung(BrowserError):
    """The tab didn't answer: its page has frozen (on Dec 2 a heavy paint app left open overnight froze it, and Lotus
    couldn't open anything in a call). The connection is dropped, and the next connect replaces the tab."""


PING_S = 5   # a tab that can't evaluate "1" in this long has frozen


class Browser:
    """One CDP connection to Lotus's tab. Call methods from one event loop."""
    def __init__(self, cdp=CDP):
        self.cdp, self.ws, self.session, self.ids, self.waiting, self.frames = cdp.rstrip("/"), None, None, itertools.count(1), {}, []
        self.reader, self.on_frame = None, None

    async def connect(self, fresh=False):
        """To the browser's first tab. A tab that doesn't answer a ping is replaced by a new blank one (once)."""
        if self.ws and not self.ws.closed: return
        self.session = self.session or aiohttp.ClientSession()
        try:
            async with self.session.get(self.cdp + "/json/list", timeout=aiohttp.ClientTimeout(total=5)) as r: tabs = await r.json()
            async with self.session.get(self.cdp + "/json/version", timeout=aiohttp.ClientTimeout(total=5)) as r: ver = await r.json()
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise BrowserError(f"Lotus's browser isn't running ({type(e).__name__} at {self.cdp})") from None
        pages = [t for t in tabs if t.get("type") == "page"]
        if not pages:
            async with self.session.put(self.cdp + "/json/new?about:blank") as r: pages = [await r.json()]
        # Chrome names its own host in the socket URL (127.0.0.1 behind the mini's relay): reach it the way we reached /json
        u = urllib.parse.urlsplit(pages[0]["webSocketDebuggerUrl"])
        ws_url = urllib.parse.urlunsplit((u.scheme, urllib.parse.urlsplit(self.cdp).netloc, u.path, u.query, ""))
        self.ws = await self.session.ws_connect(ws_url, max_msg_size=0)
        self.reader = asyncio.ensure_future(self.read())
        try: await self.send("Runtime.evaluate", _timeout=PING_S, expression="1", returnByValue=True)
        except Hung:
            if fresh: raise
            await self.replace(pages[0])
            return await self.connect(fresh=True)
        major = (ver.get("Browser", "Chrome/0").split("/")[-1])
        await self.send("Network.setUserAgentOverride", userAgent=UA.format(v=major))
        await self.send("Emulation.setDeviceMetricsOverride", width=W, height=H, deviceScaleFactor=1, mobile=False)
        await self.send("Page.enable")
        if self.on_frame:   # a reconnect while the call is watching: the stream belonged to the old connection
            await self.send("Page.startScreencast", format="jpeg", quality=70, maxWidth=W, maxHeight=H, everyNthFrame=1)

    async def replace(self, page):
        """A new blank tab, and the frozen one closed, through Chrome's DevTools HTTP endpoints: the browser answers them
        when a tab doesn't (Chrome 158, a tab spinning in a loop: the new tab is listed first at once, the frozen one
        gone within a second)."""
        try:
            async with self.session.put(self.cdp + "/json/new?about:blank", timeout=aiohttp.ClientTimeout(total=10)) as r:
                r.raise_for_status()
            async with self.session.get(f"{self.cdp}/json/close/{page['id']}", timeout=aiohttp.ClientTimeout(total=10)) as r:
                r.raise_for_status()
        except (asyncio.TimeoutError, aiohttp.ClientError) as e:
            raise BrowserError(f"Lotus's browser has a frozen tab and couldn't replace it ({type(e).__name__})") from None

    async def read(self):
        async for m in self.ws:
            if m.type != aiohttp.WSMsgType.TEXT: break
            d = json.loads(m.data)
            if "id" in d and d["id"] in self.waiting:
                f = self.waiting.pop(d["id"])
                if not f.done(): f.set_result(d)   # a late answer to a command given up on mustn't kill the reader (Dec 2)
            elif d.get("method") == "Page.screencastFrame":
                p = d["params"]
                background.start(self.send("Page.screencastFrameAck", sessionId=p["sessionId"]))
                if self.on_frame: self.on_frame(p["data"])
        for f in self.waiting.values():
            if not f.done(): f.set_exception(BrowserError("the browser connection closed"))
        self.waiting.clear()
        if self.on_frame: background.start(self.revive())   # on the call's screen: get the picture back on its own

    async def revive(self):
        """The connection dropped while the call was watching (the mini rebooted, the tailnet blinked): reconnect every
        few seconds and start the stream again, so the call doesn't sit on a frozen picture."""
        while self.on_frame and (not self.ws or self.ws.closed):
            await asyncio.sleep(3)
            with contextlib.suppress(BrowserError, aiohttp.ClientError, asyncio.TimeoutError, OSError):
                await self.connect()

    async def send(self, method, _timeout=30, **params):
        if not self.ws or self.ws.closed: raise BrowserError("not connected")
        i = next(self.ids)
        f = self.waiting[i] = asyncio.get_running_loop().create_future()
        await self.ws.send_str(json.dumps({"id": i, "method": method, "params": params}))
        try: d = await asyncio.wait_for(f, _timeout)
        except asyncio.TimeoutError:   # a frozen tab: drop the connection, so the next connect replaces it
            self.waiting.pop(i, None)
            with contextlib.suppress(Exception): await self.ws.close()
            raise Hung(f"the tab didn't answer {method} in {_timeout} s") from None
        if "error" in d: raise BrowserError(f"{method}: {d['error'].get('message')}")
        return d.get("result", {})

    # -- what a worker does --
    async def open(self, url):
        await self.connect()
        if not url.startswith(("https://", "http://", "about:")): url = "https://" + url
        await self.send("Page.navigate", url=url)
        await self.settle()
        return await self.where()

    async def settle(self, timeout=8):
        """Until the page has loaded and stopped changing for a moment (best effort)."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            r = await self.send("Runtime.evaluate", expression="document.readyState", returnByValue=True)
            if r.get("result", {}).get("value") == "complete": break
            await asyncio.sleep(0.25)
        await asyncio.sleep(0.8)

    async def where(self):
        r = await self.send("Runtime.evaluate", expression="JSON.stringify([location.href, document.title])", returnByValue=True)
        url, title = json.loads(r["result"]["value"])
        return {"url": url, "title": title}

    async def screenshot(self, quality=70):
        await self.connect()
        r = await self.send("Page.captureScreenshot", format="jpeg", quality=quality)
        return base64.b64decode(r["data"])

    async def click(self, x, y, double=False):
        await self.connect()
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            await self.send("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left" if kind != "mouseMoved" else "none",
                            clickCount=2 if double else 1)
        await asyncio.sleep(0.4)

    async def type(self, text):
        await self.connect()
        await self.send("Input.insertText", text=text)
        await asyncio.sleep(0.3)

    async def key(self, combo):
        """A key or chord, e.g. "Enter", "cmd+f", "shift+arrowdown"."""
        await self.connect()
        *mods, k = [p.strip().lower() for p in combo.split("+")]
        mask = sum(MODS.get(m, 0) for m in mods)
        name, code, text = KEYS.get(k, (k.upper() if len(k) == 1 else k, ord(k.upper()) if len(k) == 1 else 0, k if len(k) == 1 and not mask else ""))
        base = {"key": name if len(k) > 1 else k, "code": ("Key" + k.upper()) if len(k) == 1 and k.isalpha() else name,
                "windowsVirtualKeyCode": code, "modifiers": mask}
        await self.send("Input.dispatchKeyEvent", type="keyDown" if text else "rawKeyDown", **({"text": text} if text else {}), **base)
        await self.send("Input.dispatchKeyEvent", type="keyUp", **base)
        await asyncio.sleep(0.3)

    async def scroll(self, dy, x=W // 2, y=H // 2):
        await self.connect()
        await self.send("Input.dispatchMouseEvent", type="mouseWheel", x=x, y=y, deltaX=0, deltaY=dy)
        await asyncio.sleep(0.4)

    # -- what the call sees --
    async def stream(self, on_frame):
        """Calls on_frame(base64 jpeg) for every frame the tab paints, until unstream()."""
        await self.connect()
        self.on_frame = on_frame
        await self.send("Page.startScreencast", format="jpeg", quality=70, maxWidth=W, maxHeight=H, everyNthFrame=1)
        with contextlib.suppress(Exception):   # one frame now, so a page that isn't changing still shows
            on_frame(base64.b64encode(await self.screenshot()).decode())

    async def unstream(self):
        self.on_frame = None
        with contextlib.suppress(BrowserError): await self.send("Page.stopScreencast")

    async def close(self):
        with contextlib.suppress(Exception):
            if self.ws: await self.ws.close()
            if self.session: await self.session.close()
