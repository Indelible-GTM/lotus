"""The board over Wi-Fi (LOTUS_BOARD=wifi): the board's ESP32 (the `lotus` branch of the pipecat-esp32-xvf3800 firmware,
sound chip on Seeed's I2S image) holds one WebSocket to /board?key=LOTUS_BOARD_KEY on port 7860. Each binary message
is one 20 ms Opus frame at 16 kHz: the board's mic up (mono, or the ASR and processed lanes as stereo), Lotus's voice down (mono). On the
mini, Tailscale Funnel puts port 7860 on a public https address, so the board reaches Lotus from any network.

A room page (room/, a phone or a Mac browser tab, through relay/ and relay_bridge.py) speaks the same protocol. A browser
without WebCodecs Opus first sends the text message "codec:pcm"; from then on that socket carries 640-byte frames of
16-bit mono PCM both ways (docs/room.md). A page also says "aec:1" or "aec:0", whether the browser cancels Lotus's
echo itself (canceller), "echo:<reply dBFS>:<room dBFS>" after each reply, for the log, "played:<ms>", how much of Lotus's
voice its speaker has played so far (Speaker.played), "card:<id>" once a card is on its screen (has_card), "link:<url>", a
link someone gave Lotus there (links), and "tap:<card id>:<close|summarize|keep>", a card's button (taps). A board never
sends any of these, so its path is unchanged.
"""
import asyncio, collections, contextlib, json, os, queue, re, threading, time
import av, numpy as np
from aiohttp import WSMsgType, web
import mute as mutes, ownvoice, screen, telemetry

SR, FRAME = 16000, 320   # 20 ms
LEAD = 1.0                # s of Lotus's voice queued on the board: the internet path delivers in bursts, and with
                          # frames sent just in time the board's 80 ms buffer ran dry ~6 times a second (choppy speech)
LOGS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
# The LED ring (docs/led-ring-ideas.md): the board shows speaking and offline by itself; the rest is sent as "led:<state>".
LED_RESEND_S = 10         # sent on every change and at least this often (the board forgets a state after 30 s)
ADDRESSED_S = 60          # an "addressed" nobody cleared (a turn that never ended) goes out after this
GROQ_FAILS = 3            # Whisper on Groq failing this many times in a row is trouble
HEARTBEAT_S = 10          # ping the board this often; no answer and its socket is dropped
STATUS_EVERY_S = 5        # board-wifi.json's "at" is rewritten this often while a socket is on: a Lotus that froze or
                          # was killed stops, so its last "connected" goes stale (relay_bridge.STATUS_STALE_S)
TURN_S = 5 * 60           # no answer from Opus for this long is trouble (launchd/watchdog.py's TURN_S)
CARD = re.compile(f"card:({screen.ID.pattern})")   # a page has put this card (screen.py) on its screen
GIVEN = re.compile(f"link:({screen.HTTPS.pattern})")   # a link someone gave Lotus on a page
TAP = re.compile(f"tap:({screen.ID.pattern}):(close|summarize|keep)")   # a button on a card there
ECHO = re.compile(r"echo:(-?\d+(?:\.\d+)?):(-?\d+(?:\.\d+)?)")   # a page's mic level during Lotus's last reply, and the room's (dBFS)
PLAYED = re.compile(r"played:(\d{1,12})")   # how much of Lotus's voice a page's speaker has played, in ms, since it started
PLAYED_S = 2.5            # a reply's time is up and the page's count hasn't moved for this long: it isn't playing the rest
SILENT_S = 8              # none of a reply played this long after it began: given up on mid-reply (a phone's uplink can freeze for seconds)
END_S = 12                # the longest a reply's end is waited for, however the count moves (play-worklet.js holds MAX = 12 s)
LATE_MS = 200             # a reply given up on is paid by late counts only if they cover all but this: the rest was dropped (Speaker.late)
STOP_S = 0.5              # someone spoke once it was all sent: this long for a count still on its way


def _json(name):
    try:
        with open(os.path.join(LOGS, name)) as f: return json.load(f)
    except (OSError, ValueError): return None


def led_inputs(now=None):
    """The slow-changing parts of what the ring shows, from the files Lotus already keeps: the mute (logs/mute.json),
    the workers (logs/workers.json), and trouble (logs/groq.json, logs/turn.json, as machine/fly_watchdog.py reads them)."""
    now = time.time() if now is None else now
    m = mutes.read(os.path.join(LOGS, "mute.json"))
    groq, turn = _json("groq.json") or {}, _json("turn.json") or {}
    return {"mute": m and m.get("level"), "work": bool((_json("workers.json") or {}).get("workers")),
            "trouble": groq.get("fails", 0) >= GROQ_FAILS or ("sent" in turn and now - turn["sent"] >= TURN_S)}


def led_state(trouble=False, mute=None, addressed=False, work=False):
    """The one state the ring shows, highest first."""
    if trouble: return "trouble"
    if mute: return "private" if mute == "recording" else "muted"
    if addressed: return "addressed"
    return "work" if work else "idle"


def status(connected, since=None, bridge=False):
    """logs/board-wifi.json: whether the board is on its socket and since when, for machine/fly_watchdog.py (listen.py keeps
    writing silence while the board is away, so the recordings can't tell) and relay_bridge.py; "at" is when this
    listen.py last said so (STATUS_EVERY_S while connected), "pid" which listen.py (the bridge restarts a hung one),
    "bridge" whether the socket is relay_bridge.py's (a room from a phone or browser) rather than a board dialled in."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "board-wifi.json")
    try:
        with open(p + ".tmp", "w") as f: json.dump({"connected": connected, "since": since or time.time(), "at": time.time(), "pid": os.getpid(),
                       "bridge": bool(connected and bridge)}, f)
        os.replace(p + ".tmp", p)
    except OSError: pass


def encoder(board):
    """Opus for Lotus's voice. To a board, speech packets only (SILK): decoding the other kind (CELT) overflows the stack of
    its firmware's websocket task, and it restarts. libopus picks CELT for a new encoder's first packets when a voice starts
    at once, as Cartesia's do: a board that had just connected crashed on its first reply, again and again (2026-12-06).
    Expecting lost packets (fec, packet_loss) is what keeps it to SILK whatever the sound; "voip" alone doesn't."""
    enc = av.CodecContext.create("libopus", "w"); enc.sample_rate, enc.layout, enc.format, enc.bit_rate = SR, "mono", "s16", 32000
    if board: enc.options = {"application": "voip", "fec": "1", "packet_loss": "10"}
    return enc


def source(q):
    """Which device a connection is: relay_bridge.py says (the name and kind Lotus ID has for the phone, board or Mac a
    room is open on); a board dialled straight in says nothing, and is a board."""
    if "device" not in q: return {"name": "Board", "kind": "board"}
    kind = " ".join(q.get("kind", "").split())[:20] or "phone"
    return {"name": " ".join(q["device"].split())[:60] or kind.capitalize(), "kind": kind}


class Wifi:
    def __init__(self, port=7860):
        self.mic, self.buf, self.lock, self.ws, self.req = queue.Queue(), np.zeros(0, np.int16), threading.Lock(), None, None
        self.notes = {}   # the room page's notes by type (note): sent again to a page that connects
        self.done = 0.0   # when the board will have played everything sent so far
        self.addressed_at = 0.0   # when Lotus was handed lines to answer (led), 0 once it's answering or done
        self.lit = asyncio.Event()  # led() was called: lights() looks again now
        self.key = os.environ["LOTUS_BOARD_KEY"]
        self.device = None   # what Lotus hears through now: {"name": "Office board", "kind": "board"} (listen.py's lines)
        self.since = None    # when the socket on now connected (board-wifi.json's "since")
        self.bridged = False # it is relay_bridge.py's (which always names the device), not a board dialled in
        self.canceller = None  # this socket's page cancels Lotus's echo: True ("aec:1"), False ("aec:0"), None not said (a board)
        self.own = None        # this socket's page: whether what it hears is Lotus's own voice (ownvoice.OwnVoice); None on a board
        self.drawn = collections.deque(maxlen=50)   # the cards this socket's page says are on its screen ("card:<id>")
        self.links, self.taps = collections.deque(maxlen=10), collections.deque(maxlen=20)   # given and tapped on a page, until
                               # handover.take has them (another thread: append and popleft only). Kept when the socket is replaced
        self.private = lambda: False   # whether nothing is recorded now (Room.mute_level): a link given then isn't kept, even for the next look
        self.sound_at = 0.0    # when a device last connected, or its page said its sound is back (listener.Room.pay)
        self.played = None     # this socket's page: the ms of Lotus's voice it has played; None not said (a board, an older page)
        self.raw = None        # ...its last count as it said it (page_says)
        self.last = None       # the newest reply's Speaker (Speaker.late)
        app = web.Application(); app.router.add_get("/board", self.board)
        try:   # Recall.ai's webhook and calendar callback, when configured (recall.py); never at the board's expense
            import recall; recall.mount(app)
        except Exception as e: print(f"Recall's routes not mounted: {type(e).__name__}: {e}")
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        async def serve():
            runner = web.AppRunner(app); await runner.setup(); await web.TCPSite(runner, "0.0.0.0", port).start()
        asyncio.run_coroutine_threadsafe(serve(), self.loop).result()
        # Nothing is on it yet, whatever the file says: a Lotus that froze or was killed mid-room left "connected", and
        # the bridge refused every room as a board's (2026-12-04, a hosted Lotus restarted after a freeze).
        status(False)
        asyncio.run_coroutine_threadsafe(self.keep_status(), self.loop)
        print(f"waiting for the board on Wi-Fi (port {port})")

    async def keep_status(self):
        """board-wifi.json is said again every STATUS_EVERY_S, socket or not: a stale one can be told apart, and a fresh
        "at" shows this event loop (the one that answers the board port) is running."""
        while True:
            await asyncio.sleep(STATUS_EVERY_S)
            if self.ws is not None: status(True, self.since, self.bridged)
            else: status(False, self.since)

    async def board(self, req):
        if req.query.get("key") != self.key: return web.Response(status=403)
        # heartbeat: a ping every HEARTBEAT_S, and the socket is dropped if the board doesn't answer. Without it a board that
        # vanished (Wi-Fi dropped, power pulled) kept its dead socket open on this side for hours (2026-11-30).
        ws = web.WebSocketResponse(heartbeat=HEARTBEAT_S); await ws.prepare(req)
        # One board for now: a reconnect replaces the old socket. The new one is taken at once and the old one cut off,
        # not closed politely: a dead socket never answers the close, and waiting on it kept the board's reconnects out
        # (it blinked red, offline, while this side still said connected).
        with self.lock:   # what's left of a reply to the old one goes with it (Speaker.write): it's owed, whole, not its second half here
            old, old_req, self.ws, self.req, self.device = self.ws, self.req, ws, req, source(req.query)
            self.buf, self.done = np.zeros(0, np.int16), 0.0
            self.own = ownvoice.OwnVoice() if self.has_page() else None
        self.canceller, self.played, self.raw, self.sound_at = None, None, None, time.time()
        self.drawn.clear()
        if old:
            if old_req is not None and old_req.transport is not None: old_req.transport.abort()
            asyncio.ensure_future(old.close())   # ends that handler's loop; nothing waits on it
        print(f"         (board connected from {req.headers.get('X-Forwarded-For', req.remote)})")
        self.since, self.bridged = time.time(), "device" in req.query
        status(True, self.since, self.bridged)
        if self.has_page():
            for m in list(self.notes.values()): await ws.send_str(json.dumps(m))   # what's owed, worked on, before it left
        # Decoded as stereo either way: the dual-stream firmware (PIPECAT_DUAL_STREAM=1) sends the ASR lane left and the
        # echo-suppressed (processed) lane right; a mono stream comes out the same on both. The channels are then put in
        # the USB board's order (listen.py's ch0 and ch1): ch0 the processed lane, which Whisper, the VAD and talk-over
        # read, ch1 the ASR lane for the voiceprints. Over USB, Lotus heard itself in ~3% of replies; on the single ASR
        # lane over Wi-Fi, which skips the chip's echo suppression, in 21 of 23 (2026-11-17), and stopped itself.
        dec = av.CodecContext.create("libopus", "r"); dec.sample_rate, dec.layout = SR, "stereo"   # decodes at 48 kHz
        down = av.AudioResampler(format="s16", layout="stereo", rate=SR)
        codec = {"pcm": False}   # this socket's: talk() reads it on every frame, since it starts before any message
        talk, lights = asyncio.ensure_future(self.talk(ws, codec, self.own)), asyncio.ensure_future(self.lights(ws))
        try:
            async for m in ws:
                if m.type == WSMsgType.BINARY:
                    if codec["pcm"]:   # a room page without Opus: mono int16, one channel for both roles
                        x = np.frombuffer(m.data[: len(m.data) // 2 * 2], "<i2")
                        self.mic.put(np.stack([x, x], 1))
                        continue
                    # A packet that isn't Opus (PCM that arrived before this socket's "codec:pcm") is skipped, not fatal.
                    try: frames = dec.decode(av.Packet(m.data))
                    except av.error.FFmpegError: continue
                    for f in frames:
                        for g in down.resample(f): self.mic.put(g.to_ndarray().reshape(-1, 2)[:, ::-1].copy())
                elif m.type == WSMsgType.TEXT and m.data == "codec:pcm":
                    codec["pcm"] = True
                elif m.type == WSMsgType.TEXT and self.ws is ws:   # not a replaced socket's last words
                    self.page_says(m.data)
        finally:
            talk.cancel(); lights.cancel(); print("         (board disconnected; it reconnects on its own)")
            if self.ws is ws:
                status(False)
                with self.lock: self.ws, self.buf = None, np.zeros(0, np.int16)
        return ws

    def page_says(self, text):
        """What a room page says (room/room.js): whether its browser cancels echo, sent once per socket; how much of Lotus's
        voice it has played; how loud Lotus's last reply was on its mic, against the room; a card it has drawn; a link for
        Lotus, or a tap on a card (never printed: a link can open a private page). Anything else is ignored."""
        if text in ("aec:0", "aec:1"):
            self.canceller = text == "aec:1"
            print(f"         (room page: its browser {'cancels' if self.canceller else 'does not cancel'} Lotus's echo)")
        elif m := CARD.fullmatch(text): self.drawn.append(m[1])
        elif m := GIVEN.fullmatch(text):   # too long is ignored, not cut: that would be another link
            if len(m[1]) > screen.LINK or not self.has_page(): return
            if self.private(): self.send("link:off")   # the page says why
            else: self.links.append(m[1])
        elif m := TAP.fullmatch(text):
            if self.has_page(): self.taps.append((m[1], m[2]))
        elif m := PLAYED.fullmatch(text):
            # The same count again is room.js's sound(), its sound back. A higher one may be a late count of the last reply.
            # A lower one starts again from there: a device taking over can first get the last one's count on its socket.
            n = int(m[1])
            if n == self.raw: self.sound_at = time.time()
            # The first one, after a reply to this page began (Lotus tries again as it reconnects): what that reply is measured from.
            if self.raw is None and self.last and self.last.ws is self.ws and self.last.began is None: self.last.began = n
            self.played = n if self.raw is None else self.played + max(0, n - self.raw)
            self.raw = n
        elif m := ECHO.fullmatch(text):
            print(f"         (echo level: reply {m[1]} dBFS, room {m[2]} dBFS)")
            telemetry.quietly(lambda: telemetry.note("echo_level", reply_db=telemetry.within(round(float(m[1])), (int, -120, 0)),
                                                     room_db=telemetry.within(round(float(m[2])), (int, -120, 0)), aec=self.canceller,
                                                     room=telemetry.room_kind((self.device or {}).get("kind"))))

    async def talk(self, ws, codec, own=None):
        """Lotus's voice to the board: 20 ms Opus frames (raw 16-bit PCM once a room page asked for "codec:pcm"), sent
        up to LEAD ahead of what the board is playing. `own`: this page's OwnVoice, told what it's sent and when that plays."""
        enc, pts = encoder(board=not self.has_page()), 0
        while True:
            with self.lock: x, self.buf = self.buf[:FRAME], self.buf[FRAME:]
            if not len(x):
                await asyncio.sleep(0.01); continue
            self.done = max(self.done, time.time()) + FRAME / SR
            x = np.pad(x, (0, FRAME - len(x)))
            if own: own.sent(x, self.done - FRAME / SR)
            if codec["pcm"]: out = [x.astype("<i2", copy=False).tobytes()]
            else:
                f = av.AudioFrame.from_ndarray(x[None], format="s16", layout="mono")
                f.sample_rate, f.pts = SR, pts; pts += FRAME
                out = [bytes(p) for p in enc.encode(f)]
            for p in out: await ws.send_bytes(p)
            await asyncio.sleep(max(0, self.done - LEAD - time.time()))

    def led(self, addressed):
        """Lotus is on what someone said (Room.flush), or no longer (it started speaking, or the turn ended). Called from
        the listener's thread."""
        self.addressed_at = time.time() if addressed else 0.0
        self.loop.call_soon_threadsafe(self.lit.set)

    async def lights(self, ws):
        """The LED ring's state to the board: at once on connecting, then on every change and every LED_RESEND_S. It looks
        again at once when led() is called, so the arc shows as Lotus starts thinking, and every 2 s for the files."""
        shown, sent, read, slow = None, 0.0, 0.0, {}
        while True:
            self.lit.clear()
            now = time.time()
            if now - read >= 2: slow, read = await asyncio.to_thread(led_inputs, now), now
            state = led_state(addressed=0 < now - self.addressed_at < ADDRESSED_S, **slow)
            if state != shown or now - sent >= LED_RESEND_S:
                try: await ws.send_str("led:" + state); shown, sent = state, now
                except (ConnectionError, RuntimeError) as e:   # the socket is going: board() ends this; else retried in 2 s
                    print(f"         (couldn't send the LED state: {type(e).__name__})")
            with contextlib.suppress(asyncio.TimeoutError): await asyncio.wait_for(self.lit.wait(), 2)

    def send(self, text):
        """A text message to whoever is connected, from the listener's thread."""
        if self.ws: asyncio.run_coroutine_threadsafe(self.ws.send_str(text), self.loop)

    def has_page(self):
        """A room page is connected now (not a board, which has no screen)."""
        return self.ws is not None and (self.device or {}).get("kind") not in (None, "board")

    async def has_card(self, cid, seconds):
        """Whether the page connected says this card is on its screen, waiting up to `seconds` for it. A page or a relay
        from before this kind of card drops it and never says so."""
        end = time.time() + seconds
        while self.has_page() and cid not in self.drawn and time.time() < end: await asyncio.sleep(0.05)
        return self.has_page() and cid in self.drawn

    def note(self, m):
        """A note for a room page (JSON over the same socket: what Lotus owes someone, what it's working on; room/room.js
        shows them, the relay passes only these). Kept by type and sent again when a page connects. Never to a board,
        whose firmware reads only "led:" and "flush"."""
        self.notes[m["type"]] = m
        if self.has_page(): self.send(json.dumps(m))

    def flush(self):
        """Talked over: the board drops what it has queued."""
        self.done = 0.0
        if own := self.own: own.cut(time.time())
        self.send("flush")

    def speaker(self, sr, stop):
        return Speaker(self, sr, stop)


class Speaker:
    """Stands in for sounddevice's OutputStream in Voice.play: write() blocks to real time (~0.2 s + LEAD ahead), and
    leaving the `with` waits for the reply to finish playing, or drops the rest if Lotus was talked over (`stop` set).
    `heard` is False once the socket it began on has gone, or another has replaced it: the room didn't hear it all. Nor did
    it when the page says it played less than was sent (`played`): a suspended output, a decoder that failed, or a phone
    that lost its network, whose socket looks open for up to 30 s more."""
    def __init__(self, board, sr, stop):
        self.board, self.sr, self.stop, self.ws = board, sr, stop, board.ws
        self.heard, self.began, self.sent = bool(self.ws), getattr(board, "played", None), 0   # what the page had played; samples written
        self.t0, self.whole = None, False   # when the first went; it was all sent, and given up on only then (late)
        self.at, before = time.time(), getattr(board, "last", None)
        # What the count must pass before any of it is this reply's: the one before may yet be counted, talked over or not. Only
        # that one, from where it began: added up, tries nobody's page played would put off one that was.
        self.floor = before.began + before.sent * 1000 / SR if before and before.ws is self.ws and before.began is not None else 0
        board.last = self
        self.down = av.AudioResampler(format="s16", layout="mono", rate=SR)

    def __enter__(self): return self

    def write(self, c):
        f = av.AudioFrame.from_ndarray((np.clip(c, -1, 1) * 32767).astype(np.int16)[None], format="s16", layout="mono")
        f.sample_rate = self.sr
        self.t0 = self.t0 or time.time()
        for g in self.down.resample(f):
            with self.board.lock:
                if self.on(): self.board.buf = np.concatenate([self.board.buf, g.to_ndarray().reshape(-1)]); self.sent += g.samples
        while len(self.board.buf) > 0.2 * SR and self.on(): time.sleep(0.01)
        if self.on() and self.began is not None and self.board.played == self.began and time.time() - self.t0 > SILENT_S:
            self.unplayed()   # none of it yet: a long reply isn't said to the end to a silent page

    def played(self):
        """The page has played this reply but for its last second (half of a short one: what it says is up to 0.25 s and
        the trip here behind). True where nothing says (a board, an older page): what was sent in time was played."""
        ms = self.sent * 1000 / SR
        return self.began is None or self.board.played is None or self.board.played - self.began >= ms - min(1000, ms / 2)

    def end(self):
        """The page's count once it has played all that was sent of this."""
        return max(self.began, self.floor) + self.sent * 1000 / SR

    def late(self):
        """The page played it after all: its counts landed once it had been given up on (a slow connection). Only for a reply
        that was all sent, on the same socket, with none begun since: the counts could be that one's. Asked on another thread than
        the one that replaces the socket: the count is read once, and the socket looked at last."""
        n = self.board.played
        return self.whole and n is not None and n >= self.end() - LATE_MS and self.board.last is self and self.board.ws is self.ws

    def unplayed(self):
        """The page isn't playing it: the rest is dropped, here and on its way, since it's said again."""
        self.heard = False
        print(f"         (the page played {(self.board.played or 0) - self.began} ms of the {round(self.sent * 1000 / SR)} ms sent)")
        with self.board.lock: self.board.buf = np.zeros(0, np.int16)
        self.board.flush()

    def on(self):
        if self.board.ws is not self.ws: self.heard = False
        return self.heard

    def __exit__(self, *exc):
        cut = self.stop.is_set()
        if cut:
            with self.board.lock: self.board.buf = np.zeros(0, np.int16)
            self.board.flush()
        while self.on() and len(self.board.buf): time.sleep(0.01)   # no board: nothing will play it
        while self.on() and self.board.done > time.time(): time.sleep(0.01)
        # Waited for while the page's count climbs: after a stutter on the way down it plays behind Lotus's clock, to the end.
        missing = lambda: not cut and self.on() and not self.played()
        last, moved, stopped, end = getattr(self.board, "played", None), time.time(), None, time.time() + END_S
        while missing():
            now = time.time()
            if self.board.played != last: last, moved = self.board.played, now
            if self.stop.is_set(): stopped = stopped or now   # they're talking already ("hello?" to a silent page)
            if now > end or now - moved > PLAYED_S or (stopped and now - stopped > STOP_S): break
            time.sleep(0.01)
        if missing(): self.whole = True; self.unplayed()
