"""The Mac's way into the relay: the Mac is behind NAT and only dials out, while board.Wifi is a server a board dials in
to. So this holds an outbound socket to the relay (relay/relay.py) and, while a room page is open, a local one to
ws://127.0.0.1:7860/board?key=LOTUS_BOARD_KEY, passing frames and text both ways: to listen.py the page is a board.
docs/room.md, "The wire", is the protocol.

    LOTUS_DEVICE_TOKEN=... LOTUS_BOARD_KEY=... python relay_bridge.py

One room at a time. A new page takes over from the last one (the relay tells that one it moved). A real board wins:
while one is on board.Wifi, or was within BOARD_HOLD_S, pages are refused; a board that connects mid-room ends the
room. board.Wifi marks in logs/board-wifi.json (board.status) whether the socket on it is this bridge's (the bridge
always names the device) or a board dialled in, and keeps rewriting it while one is on: only a board, live, counts. Each
"open" names the device (Lotus ID's name and kind), which the bridge
passes to board.Wifi on the local socket's URL, so Lotus knows what it's hearing through.

Tasks for this Mac's person from a teammate's room arrive from the relay and go to on_task (in process) or
LOTUS_TASK_URL; this Mac's own Lotus sends one to a teammate with POST http://127.0.0.1:7863/task, carrying the board
key in an X-Lotus-Key header (a web page in a browser on this Mac can reach 127.0.0.1 too, but can't know the key).

Copies (attendees.py): this Mac's Lotus sends a teammate their part of a conversation it heard with POST
http://127.0.0.1:7863/copy, under the same rule. One for this Mac's person is saved here by attendees.receive, and never
handed to Lotus, a worker or LOTUS_TASK_URL.

Links (a teammate's own Lotus answering in a room on another machine, docs/room.md "Links"): this Mac's Lotus holds a
WebSocket to ws://127.0.0.1:7863/link (the same key and rule), and the bridge passes visit, visiting, link and unlink
messages between it and the relay as they are.

A call bot's sockets (its realtime socket and its page's) reach call.py on 127.0.0.1:LOTUS_CALL_PORT the same way:
the relay asks for each one with a "call" message, and the bridge dials a separate leg to the relay's /chan for it,
beside the room and independent of the main socket.
"""
import asyncio, contextlib, hmac, json, os, shutil, signal, socket, subprocess, time, uuid
import aiohttp
from aiohttp import WSMsgType, web
import attendees, telemetry

HERE = os.path.dirname(os.path.abspath(__file__))
RELAY = os.environ.get("LOTUS_RELAY", "wss://lotus-relay.fly.dev")
BOARD_HOLD_S = 60          # pages wait this long after a real board leaves (relay.BOARD_HOLD_S: the same rule at the relay)
STATUS_STALE_S = 15        # a "connected" board-wifi.json not rewritten for this long (board.STATUS_EVERY_S) is left
                           # over from a Lotus that froze or was killed, not a board
DEAF_S = 60                # rooms failing to reach a running listen.py for this long: it's hung, restart it
RESTART_EVERY_S = 300      # ...but not more often than this
KILL_AFTER_S = 10          # SIGINT first (listen.py exits within its STOP_S); still there after this long, SIGKILL
STACK_LINES = 120          # of a hung listen.py's stacks, copied into this log
TASK_PORT = 7863
TASK_WAIT_S = 30 * 60      # a teammate's task can take a while; past this the host's Lotus is told it didn't come back
COPY_WAIT_S = 180          # a copy: their machine woken (relay.WAKE_S) and the file written; past this it's sent again later
COPIES_MAX = 8             # copies taken one at a time, and this many at most, that one included: the rest are told "busy", and
                           # come again later. A flood takes neither this process's threads nor its memory.
BACKOFF = (1, 30)
LOCAL_S = 8                # Lotus's own port answers at once, a busy one within seconds; under relay.OPEN_S (10), when the relay asks again
SLEPT_S = 5                # the wall clock gaining this much on the monotonic one means this machine was asleep
CALL_PATHS = ("rt", "voice", "video", "audio")   # call.py's sockets a leg may reach (relay.CALL_PATHS)
CALL_DOWN = 503            # call_refused's status when call.py isn't up (it gives its own 403 or 404 otherwise)
LOTUS_WAIT_S = 60          # a link asked for while this machine's Lotus isn't connected yet (it's starting) waits this long
LINK_TYPES = ("visit", "visiting", "link", "unlink")
GONE_S = 900              # a visit that ended can't come back by its rejoin ticket for this long (relay.REJOIN_S)
KICKED_S = 12 * 3600       # how long a guest this room's Lotus removed stays refused here (relay.JAM_MAX_S)
JAM_TYPES = ("jam_in", "jam_out", "jam_code")   # someone in this room through its code (docs/room.md, "Joining a room"):
                                                # from the relay to Lotus; Lotus sends only jam_code (asking for the code)
GUEST_TYPES = ("guest_jobs", "guest_out")   # this machine's person in someone else's room through its code (guest.py): what
                                          # they chose on their phone, its Stop, and that they left; Lotus sends guest_did


def log(*a): print(time.strftime("%H:%M:%S"), "bridge:", *a, flush=True)


def is_listen(pid):
    """Whether pid is a running listen.py now (a pid the system has since given to something else is not)."""
    try:
        if os.path.isdir("/proc"):   # Linux (a hosted machine)
            with open(f"/proc/{pid}/cmdline", "rb") as f: cmd = f.read().replace(b"\0", b" ").decode(errors="replace")
        else:                        # a Mac
            cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError): return False
    return "listen.py" in cmd


class Bridge:
    def __init__(self, token=None, relay=None, board_key=None, board_port=None, on_task=None, task_port=TASK_PORT,
                 status=None, name=None, call_port=None):
        self.token = token or os.environ["LOTUS_DEVICE_TOKEN"]
        self.relay = (relay or RELAY).rstrip("/")
        self.board_key = board_key or os.environ["LOTUS_BOARD_KEY"]
        self.board_port = int(board_port or os.environ.get("LOTUS_BOARD_PORT", 7860))
        self.on_task, self.task_port = on_task, task_port
        self.status = status or os.path.join(HERE, "logs", "board-wifi.json")
        self.name = name or socket.gethostname()
        self.call_port = int(call_port or os.environ.get("LOTUS_CALL_PORT", 7870))
        self.legs = set()          # call legs running (each its own pair of sockets)
        self.up = None             # the socket to the relay
        self.local = None          # the socket to board.Wifi, while a room is open
        self.room = None           # its room id
        self.deaf_since = None     # when rooms started failing to reach listen.py's board port (None: they reach it)
        self.restarted = 0.0       # when this bridge last restarted a hung listen.py
        self.board_seen = 0.0      # when a real board was last on board.Wifi
        self.lotus_pid = None      # the listen.py board-wifi.json was last written by (a new one: no board seen yet)
        self.waiting = {}          # task id -> future, tasks this Mac sent
        self.slept = False         # the last session ended because this machine had been asleep
        self.guest = {}            # (host, visit): the last guest_jobs or guest_out of it, for a Lotus that connects later
        self.lotus = None          # this machine's Lotus's link socket (/link on the task port)
        self.lotus_here = asyncio.Event()
        self.links = set()         # the open links this machine's Lotus is an end of (track)
        self.jam = {}              # guest person id -> the relay's jam_in for them, while they're in the room
        self.gone = {}             # guest person id -> when they left: a restarted relay offering the same visit back is refused
        self.kicked = {}           # guest person id -> when this room's Lotus removed them: refused if they come back
                                   # (a relay that restarted has forgotten), and the removal re-sent to a relay that was away
        self.http = None
        self.copies, self.saving = 0, asyncio.Lock()   # copies here now, and the one being saved

    # A real board ------------------------------------------------------------------------------------------------------

    def read_status(self):
        try:
            with open(self.status) as f: st = json.load(f)
            return st if isinstance(st, dict) else {}
        except (OSError, ValueError): return {}

    def a_board(self, st):
        """A board dialled straight into board.Wifi is on it now: board-wifi.json says a socket is connected that isn't
        this bridge's (board.Wifi marks the bridge's, which always names its device), written by a listen.py still
        running (it's rewritten every few seconds while one is on). Never guessed from timing: on 2026-12-05 a hosted
        Lotus, with no board at all, refused every room as a board's for 14 minutes after a restart."""
        return (bool(st.get("connected")) and st.get("bridge") is False
                and time.time() - (st.get("at") or 0) < STATUS_STALE_S)

    def board_busy(self):
        """A real board is on board.Wifi now, or left less than BOARD_HOLD_S ago (under the listen.py running now: a
        restarted one has had no board yet)."""
        now, st = time.time(), self.read_status()
        if st.get("pid") != self.lotus_pid: self.lotus_pid, self.board_seen = st.get("pid"), 0.0
        if self.a_board(st): self.board_seen = now
        return now - self.board_seen < BOARD_HOLD_S

    async def watch_board(self):
        """Keeps board_seen current while no room is open, so a board that came and went between pages counts."""
        while True:
            self.board_busy(); await asyncio.sleep(1)

    async def watch_sleep(self):
        """A machine back from being suspended (a cloud machine, or a Mac that slept) holds a relay socket that died
        while it was away, which the heartbeat would find only within 20 s: it reconnects now. Suspended, the wall
        clock moves on and the monotonic one doesn't (a busy moment moves both, and isn't sleep)."""
        wall, mono = time.time(), time.monotonic()
        while True:
            await asyncio.sleep(1)
            w, m = time.time(), time.monotonic()
            if (w - wall) - (m - mono) > SLEPT_S and self.up:
                log("back from sleep; reconnecting to the relay")
                self.slept = True
                asyncio.ensure_future(self.up.close())
            wall, mono = w, m

    # Rooms -------------------------------------------------------------------------------------------------------------

    async def open(self, rid, device=None, kind=None):
        asyncio.ensure_future(self.sync("room"))   # someone may have just recorded their voice: known on their next sentence
        if rid == self.room and self.local:   # asked again for the room already open here (the relay waited too long)
            return await self.say({"type": "accept", "room": rid})
        if self.board_busy():
            log(f"room {rid} refused: a board is on this Lotus, or left it under {BOARD_HOLD_S} s ago")
            return await self.refuse(rid, "board", kind)
        await self.close_local()
        try:
            q = {"key": self.board_key, "device": str(device or ""), "kind": str(kind or "")}   # board.Wifi.device
            ws = await asyncio.wait_for(
                self.http.ws_connect(f"http://127.0.0.1:{self.board_port}/board", params=q, heartbeat=20), LOCAL_S)
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
            log(f"room {rid} refused: Lotus isn't answering on port {self.board_port} ({type(e).__name__}): restarting, hung, "
                "or not running with LOTUS_BOARD=wifi")
            if isinstance(e, aiohttp.WSServerHandshakeError):   # it answered: alive, not deaf
                return await self.refuse(rid, "lotus", kind)
            if self.beating():   # its main loop is running: busy (long turns, a slow machine), not hung
                self.deaf_since = None
                log(f"room {rid}: Lotus is busy (its main loop is running); not restarting it")
                return await self.refuse(rid, "busy", kind)
            self.deaf_since = self.deaf_since or time.time()
            if time.time() - self.deaf_since >= DEAF_S and time.time() - self.restarted >= RESTART_EVERY_S:
                self.restarted = time.time()   # now, before the thread runs: the next refused room doesn't start another
                asyncio.ensure_future(asyncio.to_thread(self.restart_lotus))
            return await self.refuse(rid, "lotus", kind)
        self.deaf_since = None
        self.local, self.room = ws, rid
        await self.say({"type": "accept", "room": rid})
        log(f"room {rid} open")
        telemetry.note("room_opened", room=telemetry.room_kind(kind))   # summed into the day's use (telemetry.take)
        await self.to_lotus({"type": "room", "device": device or ""})   # the device this room hears through (visits.Team)
        asyncio.ensure_future(self.pump(ws, rid))

    async def refuse(self, rid, reason, kind):
        """A room this Lotus can't take now: the relay is told why, and telemetry counts it by reason and device kind."""
        telemetry.note("room_failed", reason=reason, room=telemetry.room_kind(kind))
        return await self.say({"type": "refuse", "room": rid, "reason": reason})

    async def pump(self, ws, rid):
        """Lotus's side of the room to the relay, until the local socket ends."""
        try:
            async for m in ws:
                if self.local is not ws or not self.up: continue
                if m.type == WSMsgType.BINARY: await self.up.send_bytes(m.data)
                elif m.type == WSMsgType.TEXT: await self.up.send_str(m.data)
        except (ConnectionError, RuntimeError): pass
        if self.local is ws:       # not closed by the bridge: board.Wifi replaced it (a board came) or Lotus stopped
            self.local, self.room = None, None
            took = await asyncio.to_thread(self.wait_for_board)
            if took: self.board_seen = time.time()
            log(f"room {rid} ended: {'a board took over' if took else 'Lotus went away'}")
            await self.say({"type": "end", "room": rid, "reason": "board" if took else "lotus"})

    def wait_for_board(self):
        """After board.Wifi dropped the bridge: whether a board is on it now (board.status writes on every connect)."""
        for _ in range(40):   # up to 2 s: board.Wifi writes it as the board's socket opens, later on a busy machine
            if self.a_board(self.read_status()): return True
            time.sleep(0.05)
        return False

    async def close_local(self):
        """The room's local socket goes, without waiting for board.Wifi's answer: a new room (another device taking over)
        doesn't wait on a busy Lotus's close handshake (up to 10 s) before it can connect."""
        ws, self.local, self.room = self.local, None, None
        if ws: asyncio.ensure_future(ws.close())

    # The relay ---------------------------------------------------------------------------------------------------------

    async def say(self, obj):
        if self.up:
            with contextlib.suppress(ConnectionError, RuntimeError): await self.up.send_str(json.dumps(obj))

    async def heard(self, m):
        if m.type == WSMsgType.BINARY or m.type == WSMsgType.TEXT and not m.data.startswith("{"):   # the board protocol
            if self.local: await (self.local.send_bytes if m.type == WSMsgType.BINARY else self.local.send_str)(m.data)
        elif m.type == WSMsgType.TEXT:
            try: msg = json.loads(m.data)
            except ValueError: return
            t = msg.get("type")
            if t == "open":   # an older relay sends no kind: its board flag says enough
                await self.open(msg.get("room"), msg.get("device"), msg.get("kind") or ("board" if msg.get("board") else "phone"))
            elif t == "close" and msg.get("room") == self.room:
                log(f"room {self.room} closed"); await self.close_local()
            elif t == "task": asyncio.ensure_future(self.run_task(msg))
            elif t == "copy": asyncio.ensure_future(self.take_copy(msg))
            elif t == "call":
                leg = asyncio.ensure_future(self.call_leg(msg)); self.legs.add(leg); leg.add_done_callback(self.legs.discard)
            elif t == "visit": asyncio.ensure_future(self.to_lotus(msg))   # it may wait for this machine's Lotus to start
            elif t in (*LINK_TYPES, *GUEST_TYPES): await self.to_lotus(msg)   # in order
            elif t == "result" and (f := self.waiting.get(msg.get("id"))) and not f.done(): f.set_result(msg)
            elif t == "denied": log("the relay refused this Mac's device token")
            elif t == "voiceprints_changed": asyncio.ensure_future(self.sync("changed"))
            elif t in JAM_TYPES: await self.jam_says(msg)
            elif t == "unavailable": log("the relay couldn't check this Mac's device token (Lotus ID); trying again")

    async def connect(self):
        """One session with the relay, until either side closes it."""
        try:
            # a socket that died while this machine slept can't answer a close: don't wait the default 10 s for it
            async with self.http.ws_connect(self.relay + "/mac", heartbeat=20, max_msg_size=1 << 20,
                                            timeout=aiohttp.ClientWSTimeout(ws_close=2)) as up:
                await up.send_str(json.dumps({"type": "hello", "token": self.token, "name": self.name, "seals": True}))
                self.up = up
                self.jam, self.guest = {}, {}   # the relay says both again, right after this
                now = time.time()
                self.kicked = {p: t for p, t in self.kicked.items() if now - t < KICKED_S}
                self.gone = {p: t for p, t in self.gone.items() if now - t < GONE_S}
                for p in self.kicked: await up.send_str(json.dumps({"type": "jam_kick", "person": p}))   # a removal it missed
                log(f"connected to {self.relay}")
                asyncio.ensure_future(self.sync("connect"))   # a push sent while this Mac was away from the relay isn't lost
                async for m in up:
                    with contextlib.suppress(ConnectionError, RuntimeError): await self.heard(m)
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
            log(f"can't reach the relay: {type(e).__name__}")
        finally:
            self.up = None
            await self.close_local()
            await self.to_lotus({"type": "relay", "up": False})   # its links are gone with the socket
            for f in self.waiting.values():
                if not f.done(): f.set_result({"error": "relay"})

    async def run(self):
        self.http = aiohttp.ClientSession()
        watch = [asyncio.ensure_future(self.watch_board()), asyncio.ensure_future(self.watch_sleep())]
        runner = await self.task_server()
        wait = BACKOFF[0]
        try:
            while True:
                t = time.time()
                await self.connect()
                if time.time() - t > 60: wait = BACKOFF[0]
                if self.slept: self.slept = False; continue   # the relay was fine; only this machine was away
                await asyncio.sleep(wait); wait = min(wait * 2, BACKOFF[1])
        finally:
            for w in watch: w.cancel()
            for leg in list(self.legs): leg.cancel()
            await asyncio.gather(*self.legs, return_exceptions=True)
            if runner: await runner.cleanup()
            await self.http.close()

    # Calls -------------------------------------------------------------------------------------------------------------

    async def call_leg(self, msg):
        """One of a call bot's sockets, from the relay: a local socket to call.py (which checks the bot and its key
        itself) and a leg to the relay's /chan, spliced until either ends. call.py refusing, or not up, is told to the
        relay as call_refused, and the relay closes the bot's socket (it tries again)."""
        chan, path, query = msg.get("chan"), msg.get("path"), msg.get("query")
        if not isinstance(chan, str): return
        if path not in CALL_PATHS or not isinstance(query, str):
            return await self.say({"type": "call_refused", "chan": chan, "status": 404})
        try:
            local = await asyncio.wait_for(self.http.ws_connect(f"http://127.0.0.1:{self.call_port}/{path}?{query}",
                                                                max_msg_size=0), LOCAL_S)
        except aiohttp.WSServerHandshakeError as e:
            log(f"call.py refused a call {path} socket ({e.status})")
            return await self.say({"type": "call_refused", "chan": chan, "status": e.status})
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
            log(f"call.py isn't listening on port {self.call_port} ({type(e).__name__})")
            return await self.say({"type": "call_refused", "chan": chan, "status": CALL_DOWN})
        up = None
        try:
            up = await asyncio.wait_for(self.http.ws_connect(self.relay + "/chan", heartbeat=20, max_msg_size=0,
                                                             timeout=aiohttp.ClientWSTimeout(ws_close=2)), LOCAL_S * 2)
            await up.send_str(json.dumps({"type": "hello", "token": self.token, "chan": chan}))
            ends = [asyncio.ensure_future(self.splice(local, up)), asyncio.ensure_future(self.splice(up, local))]
            try: await asyncio.wait(ends, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for e in ends: e.cancel()
                await asyncio.gather(*ends, return_exceptions=True)
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
            log(f"can't open a call leg to the relay: {type(e).__name__}")
        finally:   # a local /rt left open would keep call.py's call from ever ending
            for ws in (local, up):
                if ws is not None:
                    with contextlib.suppress(Exception): await ws.close()

    @staticmethod
    async def splice(a, b):
        """Everything from a to b, text and binary, until a ends."""
        with contextlib.suppress(ConnectionError, RuntimeError):
            async for m in a:
                if m.type == WSMsgType.BINARY: await b.send_bytes(m.data)
                elif m.type == WSMsgType.TEXT: await b.send_str(m.data)

    def beating(self):
        """listen.py is running, however busy: its main loop touched logs/listen-beat (listen.BEAT_S) and board.Wifi's
        loop, the one that answers the port, rewrote board-wifi.json (board.STATUS_EVERY_S), both within DEAF_S. Either
        stopped (or a listen.py from before these): not known to be running."""
        try: main = time.time() - os.path.getmtime(os.path.join(os.path.dirname(self.status), "listen-beat")) < DEAF_S
        except OSError: main = False
        return main and time.time() - (self.read_status().get("at") or 0) < DEAF_S

    def restart_lotus(self):
        """listen.py is running but rooms haven't reached its board port for DEAF_S: it's hung (2026-12-04, a hosted
        Lotus alive but deaf for minutes). Ask it to stop (SIGINT), kill it if it's still there after KILL_AFTER_S; what
        keeps it running (cloud/start.sh's loop, launchd on a Mac) starts it again. Only the listen.py that wrote
        board-wifi.json, so one still starting (it hasn't opened its port yet) is left alone."""
        pid = self.read_status().get("pid")
        if type(pid) is not int or pid <= 1 or not is_listen(pid):
            return log(f"rooms can't reach Lotus for {DEAF_S} s, and listen.py isn't running: waiting for it to start")
        if self.beating(): return log("Lotus's main loop is running after all: not restarting it")   # never a busy one
        log(f"rooms haven't reached Lotus for {DEAF_S} s though listen.py (pid {pid}) is running: it's hung; restarting it")
        self.dump_stacks(pid)
        telemetry.note("freeze", what="listener_hung", seconds=telemetry.within(round(time.time() - (self.deaf_since or time.time())), telemetry.SECS),
                       workers=self.running_workers())
        with contextlib.suppress(ProcessLookupError): os.kill(pid, signal.SIGINT)
        end = time.time() + KILL_AFTER_S
        while time.time() < end and is_listen(pid): time.sleep(0.2)
        if is_listen(pid):
            log(f"listen.py (pid {pid}) didn't stop within {KILL_AFTER_S} s; killing it")
            with contextlib.suppress(ProcessLookupError): os.kill(pid, signal.SIGKILL)
        self.deaf_since, self.board_seen = None, 0.0   # the new listen.py starts with no board, and says so itself
        telemetry.note("restart", why="hung")

    def running_workers(self):
        """How many workers the hung listen.py had running (its logs/workers.json), which its restart ends; None unknown."""
        try:
            with open(os.path.join(os.path.dirname(self.status), "workers.json")) as f: return len(json.load(f).get("workers") or {})
        except (OSError, ValueError, AttributeError, TypeError): return None

    def dump_stacks(self, pid):
        """Where the hung listen.py is stuck, for finding out why: SIGUSR1 has it write every thread's stack to
        logs/listen-stacks.log (listen.stacks_on_sigusr1), and py-spy adds its own view where it's installed. What was
        written is logged here too (code locations only, nothing anyone said), so it reaches the machine's log stream."""
        path = os.path.join(os.path.dirname(self.status), "listen-stacks.log")
        start = os.path.getsize(path) if os.path.exists(path) else 0
        with contextlib.suppress(ProcessLookupError): os.kill(pid, signal.SIGUSR1)
        time.sleep(1)
        if spy := shutil.which("py-spy"):
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                r = subprocess.run([spy, "dump", "--pid", str(pid)], capture_output=True, text=True, timeout=20)
                with open(path, "a") as f: f.write(f"py-spy dump of {pid}:\n{r.stdout}{r.stderr}\n")
        try:
            with open(path) as f: f.seek(start); lines = f.read().splitlines()
        except OSError: lines = []
        log(f"listen.py's stacks ({len(lines)} lines, in logs/listen-stacks.log):" if lines else
            "listen.py wrote no stacks (it may predate SIGUSR1's dump)")
        for ln in lines[:STACK_LINES]: log("  " + ln)

    # Tasks -------------------------------------------------------------------------------------------------------------

    async def jam_says(self, msg):
        """Someone came into this room with its code, or left: their voiceprint is synced in (with the relay's ticket) or
        out now, and Lotus is told. The room's code goes to Lotus as it is."""
        p = msg.get("person")
        if msg["type"] == "jam_in" and self.kicked.get(p, 0) > time.time() - KICKED_S:
            return await self.say({"type": "jam_kick", "person": p})   # removed here: out again, whatever the relay thinks
        if msg["type"] == "jam_in" and msg.get("again") and self.gone.get(p, 0) > time.time() - GONE_S:
            return await self.say({"type": "jam_kick", "person": p, "why": "left"})   # a visit that ended isn't back by ticket
        if msg["type"] == "jam_in" and isinstance(p, str) and isinstance(msg.get("ticket"), str):
            self.jam[p] = msg; asyncio.ensure_future(self.sync("jam"))
        elif msg["type"] == "jam_out" and self.jam.pop(p, None) is not None:
            self.gone[p] = time.time()
            asyncio.ensure_future(self.sync("jam"))
        await self.to_lotus(msg)

    async def sync(self, why="changed"):
        """Someone in this Mac's teams changed their voiceprint ("changed"), a room is opening ("room"), or the bridge has
        just (re)connected to the relay ("connect"): the Mac service syncs now, not within the hour. It skips "room" and
        "connect" if it synced in the last minute. Nothing without LOTUS_SYNC_URL."""
        if not (url := os.environ.get("LOTUS_SYNC_URL")): return
        try:
            async with self.http.post(url, json={"why": why, "jam": [m["ticket"] for m in self.jam.values()]}, timeout=aiohttp.ClientTimeout(total=30)) as r: log(f"voiceprint sync asked ({why}, {r.status})")
        except (aiohttp.ClientError, asyncio.TimeoutError) as e: log(f"voiceprint sync not asked: {type(e).__name__}")

    async def run_task(self, msg):
        """A teammate's room asked this Mac's person for something: run it with this Mac's own login, send the result."""
        out = {"type": "result", "id": msg.get("id")}
        task = {k: msg.get(k) for k in ("id", "room", "person", "brief", "from")}
        log(f"task {str(task['id'])[:8]} from {task['from']}")
        try:
            if self.on_task:
                out["text"] = str(await self.on_task(task))
            elif url := os.environ.get("LOTUS_TASK_URL"):
                async with self.http.post(url, json=task, timeout=aiohttp.ClientTimeout(total=TASK_WAIT_S)) as r:
                    body = await r.json()
                    if r.status == 200 and "text" in body: out["text"] = str(body["text"])
                    else: out["error"] = str(body.get("error") or f"http {r.status}")
            else:
                out["error"] = "unavailable"
        except Exception as e:   # whatever went wrong, the teammate's room hears it didn't happen
            log(f"task failed: {type(e).__name__}: {e}")
            out["error"] = "failed"
        await self.say(out)

    async def take_copy(self, msg):
        """This Mac's person's part of a conversation in a teammate's room, or that it's taken back: saved here, or not ("refused",
        "full"), which is final for the sender; "failed" (the disk, or no answer from Lotus ID) and "busy" are sent again later."""
        out, room = {"type": "result", "id": msg.get("id")}, self.copies < COPIES_MAX
        self.copies += room
        try:
            if not room: out["error"] = "busy"
            else:
                async with self.saving: how = await asyncio.to_thread(attendees.receive, *map(msg.get, ("from", "conversation", "entries", "made")), msg.get("team") is True)
                out["text" if how == "saved" else "error"] = how
        except Exception as e:
            log(f"copy not saved: {type(e).__name__}"); out["error"] = "failed"
        finally: self.copies -= room
        log(f"copy {str(msg.get('id'))[:8]}: {out.get('text') or out.get('error')}")
        await self.say(out)

    async def ask(self, msg, wait):
        """Sends a task or a copy to a teammate's Mac and waits for its result: {"text"} or {"error"}."""
        if not self.up: return {"error": "relay"}
        tid = uuid.uuid4().hex
        f = self.waiting[tid] = asyncio.get_running_loop().create_future()
        try:
            await self.say({**msg, "id": tid})
            got = await asyncio.wait_for(f, wait)
        except asyncio.TimeoutError:
            return {"error": "timeout"}
        finally:
            self.waiting.pop(tid, None)
        return {"error": got["error"]} if "error" in got else {"text": got.get("text", "")}

    async def send_task(self, person, brief, room=None):
        """Asks a teammate's Mac to do something; returns {"text"} or {"error"}."""
        return await self.ask({"type": "task", "room": room or self.room, "person": person, "brief": brief}, TASK_WAIT_S)

    # Links -------------------------------------------------------------------------------------------------------------

    async def to_lotus(self, msg):
        """A link message from the relay on to this machine's Lotus. A visit while Lotus is still starting waits for it
        (LOTUS_WAIT_S); if it never comes, the room is told no."""
        self.track(msg)
        if msg.get("type") in GUEST_TYPES: self.guest[(msg.get("host"), msg.get("visit"))] = msg
        out = [msg]
        if self.lotus is None and msg.get("type") == "visit":
            with contextlib.suppress(asyncio.TimeoutError): await asyncio.wait_for(self.lotus_here.wait(), LOTUS_WAIT_S)
            if msg.get("id") not in self.links: return   # closed while it waited
            if now := self.guest.get((msg.get("from"), msg.get("visit"))): out.append(now)   # what it says they allow may be old by now
        if self.lotus is not None:
            with contextlib.suppress(ConnectionError, RuntimeError):
                for m in out: await self.lotus.send_str(json.dumps(m))
                return
        if msg.get("type") == "visit": await self.say({"type": "unlink", "id": msg.get("id"), "reason": "lotus"})

    def track(self, msg):
        """Keeps self.links by a link message going either way."""
        t = msg.get("type")
        if t == "visit": self.links.add(msg.get("id"))
        elif t == "unlink" or t == "visiting" and msg.get("state") != "waking": self.links.discard(msg.get("id"))
        elif t == "relay" and not msg.get("up"): self.links.clear()

    async def lotus_left(self):
        """This machine's Lotus went (a switch of model restarts it, and not this bridge): its links go too, so the machines at
        their other ends open new ones. Left open, they went on sending someone's words to a Lotus that didn't know the link, and
        nobody answered (2026-12-06)."""
        links, self.links = self.links, set()
        for lid in links: await self.say({"type": "unlink", "id": lid, "reason": "lotus"})

    async def lotus_socket(self, req):
        """This machine's Lotus: the newest socket wins. What it sends goes to the relay; a visit with no relay is
        answered here."""
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 22); await ws.prepare(req)
        old, self.lotus = self.lotus, ws
        self.lotus_here.set()
        if old is not None: await self.lotus_left(); await old.close()
        for m in [{**m, "again": True} for m in self.jam.values()] + list(self.guest.values()):   # a Lotus that (re)started meanwhile still hears who's in the room, and what its person allows in others'
            with contextlib.suppress(ConnectionError, RuntimeError): await ws.send_str(json.dumps(m))
        try:
            async for m in ws:
                if m.type != WSMsgType.TEXT: continue
                try: msg = json.loads(m.data)
                except ValueError: continue
                if not isinstance(msg, dict) or msg.get("type") not in (*LINK_TYPES, "jam_code", "jam_kick", "guest_did"): continue
                if msg["type"] == "jam_kick" and isinstance(msg.get("person"), str):
                    self.kicked[msg["person"]] = time.time()
                    if self.jam.pop(msg["person"], None) is not None:
                        asyncio.ensure_future(self.sync("jam"))   # their voiceprint leaves this machine now, relay or not
                if self.up: self.track(msg); await self.say(msg)
                elif msg["type"] == "visit":
                    await ws.send_str(json.dumps({"type": "visiting", "id": msg.get("id"), "state": "relay"}))
        finally:
            if self.lotus is ws: self.lotus = None; self.lotus_here.clear(); await self.lotus_left()
        return ws

    async def task_server(self):
        if not self.task_port: return None
        def ours(req):
            # Only this Mac's own Lotus: it knows the board key. A browser page can POST to 127.0.0.1 without asking
            # (text/plain needs no preflight), so a request from a page (it has an Origin) is refused outright.
            return "Origin" not in req.headers and hmac.compare_digest(req.headers.get("X-Lotus-Key", ""), self.board_key)
        async def read(req):
            """(the JSON object this Mac's Lotus sent, None), or (None, the refusal)."""
            if not ours(req): return None, web.json_response({"error": "forbidden"}, status=403)
            with contextlib.suppress(ValueError):
                if isinstance(body := await req.json(), dict): return body, None
            return None, web.json_response({"error": "bad json"}, status=400)
        async def post(req):
            body, no = await read(req)
            if no is not None: return no
            if not body.get("person") or not body.get("brief"):
                return web.json_response({"error": "person and brief are needed"}, status=400)
            return web.json_response(await self.send_task(body["person"], body["brief"], body.get("room")))
        async def copy(req):
            body, no = await read(req)
            if no is not None: return no
            msg = {**{k: body.get(k) for k in ("person", "conversation", "entries", "made")}, **({"team": True} if body.get("team") is True else {})}
            if not (msg["person"] and msg["conversation"] and isinstance(msg["entries"], list) and type(msg["made"]) is int):   # no entries: it's taken back
                return web.json_response({"error": "person, conversation, entries and made are needed"}, status=400)
            if len(json.dumps(msg["entries"])) > attendees.MAX_COPY:   # a frame past the relay's limit would close this Mac's socket, and its room
                return web.json_response({"error": "too big"}, status=400)
            return web.json_response(await self.ask({"type": "copy", **msg}, COPY_WAIT_S))
        async def link(req):
            if not ours(req): return web.json_response({"error": "forbidden"}, status=403)
            return await self.lotus_socket(req)
        app = web.Application(); app.router.add_post("/task", post); app.router.add_post("/copy", copy); app.router.add_get("/link", link)
        runner = web.AppRunner(app, access_log=None); await runner.setup()
        try: await web.TCPSite(runner, "127.0.0.1", self.task_port).start()
        except OSError as e:
            log(f"task port {self.task_port} not open: {e}"); await runner.cleanup(); return None
        return runner


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt): asyncio.run(Bridge().run())
