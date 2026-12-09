"""The relay: joins a room page (a phone or a Mac browser tab, room/) or a board to its host's Mac or cloud machine,
which only dials out (relay_bridge.py), waking a cloud machine that sleeps, carries tasks, copies (a teammate's part of a
room's conversation, for their own Lotus) and links (a teammate's own Lotus answering in a room it isn't hosting) between
teammates' machines, and carries a call bot's sockets to its person's call server (call.py). docs/room.md, "The wire", is the protocol.

    python relay/relay.py            # port 8080 (PORT), LOTUS_ID_URL or RELAY_DEV_TOKENS for tokens

It keeps who is connected in memory and nothing else: no audio, no task text, no copy and no link message is stored or
logged, and neither is a token. One process holds every socket, so the Fly app runs exactly one machine.
"""
import asyncio, collections, contextlib, hashlib, hmac, json, os, re, secrets, time, uuid, weakref
from urllib.parse import urlencode
import aiohttp
from aiohttp import WSMsgType, web

HERE = os.path.dirname(os.path.abspath(__file__))
ROOM = next((p for p in (os.path.join(HERE, "room"), os.path.join(os.path.dirname(HERE), "room")) if os.path.isdir(p)), None)
CALL_PAGE = next((p for p in (os.path.join(HERE, "call_page.html"), os.path.join(os.path.dirname(HERE), "call_page.html"))
                  if os.path.isfile(p)), None)
RECHECK_S = 60      # a revoked device is dropped within this
HELLO_S = 10        # the first message (the token) must come within this
HEARTBEAT_S = 20    # pings keep an idle socket open through Fly's proxy
MAC_HEARTBEAT_S = 15  # a machine's socket left dead (it lost its network, or froze) is dropped within 1.5x this. The
                      # pong may wait half of it, longer than a bridge can be busy opening a room (about 5.5 s)
MAX_MSG = 1 << 20
TASK_S = 30 * 60    # a task nobody answered is forgotten after this (the bridge stops waiting then too)
LINKS_MAX = 32      # links one machine may hold open at once (a room has a few teammates)
PAGE_KINDS = ("phone", "browser", "mac")   # devices that may open a room; only a "mac" may be a Mac
NOTE_TEXT, NOTE_ITEMS = 2000, 20   # the most a page note carries (owed's text, working's lines)
NOTE_CARDS = NOTE_ITEMS + 12       # ...and screen's cards: the day's finished jobs (screen.py's DONE) never push a live one off
HTTPS = re.compile(r"https://[^\s\"'<>\\]+")   # a screen card's links: https only, never cut short (screen.link)
WAKE_S = 120        # how long a page or task waits for a woken cloud machine's bridge
WAKE_AGAIN_S = 20   # a machine that is coming isn't woken again within this (the hook answers within 10 s)
NONE_S = 600        # someone with no machine to wake (the hook said "none" or "off") isn't asked about again within
                    # this, unless a machine of theirs connects (turning a Lotus on starts it)
AWAKE = ("starting", "running")
OPEN_S = 10         # a machine that hasn't answered an open in this long is asked again
LOTUS_AGAIN_S = 2   # a just-woken machine refusing "lotus" (listen.py still starting) is asked again this often
BOARD_AGAIN_S = (5, 60)   # a board that was refused asks again after this, doubling up to the second
BOARD_HOLD_S = 60   # pages stay out this long after a board leaves a room (relay_bridge.BOARD_HOLD_S: the same rule
                    # for a board dialled straight into a Mac)
TAKE_KINDS = ("phone", "browser")   # pages a person can tap "Use this device instead" on (never a machine's own token: its workers can read it)
TAKE_GRACE_S = 30   # a page they tapped it on keeps the room from their board this long after its connection drops
PARKED_S = 10       # a board that is kept off, or waits for its Lotus, is told its light this often (it forgets one after 30 s)
TROUBLE_S = 60      # ...one that has waited this long blinks red, not as if its Lotus were on its way
BOARD_LIVE_S = 5    # ...and is there if its mic was heard within this (50 frames a second): an unplugged one isn't
REFUSED_S = 300     # a board token Lotus ID refused isn't asked about again for this long
UNSURE_S = 5        # nor, for this long, one it couldn't answer about (a board retries every 2 s)
CALL_PATHS = ("rt", "voice", "video", "audio")   # a call's sockets, carried to the machine; "page" the relay serves itself
CALL_HOLD = (1000, 2 << 20)    # what a call socket sends before its machine's leg is up: messages, bytes (oldest dropped)
CALL_HOLDS = {"video": (0, 0), # ...by path, if not that: video is big, and stale by the time the machine is up;
              "audio": (150, 1 << 20)}   # audio ~30 s of one voice, so the first lines a waking machine gets can be checked
CALL_MAX_MSG = 8 << 20         # call.py takes any size on /rt; the relay's own sockets stop at MAX_MSG
CALL_MAC = "Lotus cloud"       # the device name a hosted machine has in Lotus ID: only it holds its person's call key, so
                               # a call goes to it and never to another Mac they paired
# Joining someone else's room with its code (the Jam, docs/room.md "Joining a room"): a guest's phone holds a /jam socket
# (no audio: it only says they're there), their voice is known in the host's room and their requests go to their own Lotus
JAM_DIGITS = 6      # a code Lotus says out loud; one per host, made when their Lotus asks for it
JAM_CODE_S = 1800   # a code works this long after it was last asked for
JAM_GRACE_S = 600   # a guest whose phone locked or lost signal stays in the room this long, so it can come back
JAM_MAX_S = 12 * 3600   # a join lasts at most this long (the voiceprint ticket and the rejoin ticket run out with it)
JAM_TRIES = (10, 600)   # a person may try this many codes per this many seconds
JAM_GUESTS = 8      # guests one room may have at once
CLOSED_S = 10       # a guest's page that said it's closing may be reloading: back within this, it's the same visit
DID_CHARS, DID_MAX = 1000, 20   # what a guest's own Lotus was asked to do there, on their phone (guest.py): each one's length, how many
DID = ("waiting", "running", "done", "failed", "stopped")
TEAMS_S = 300       # teams Lotus ID hasn't confirmed for this long (it can't be asked) don't make a new link a friend's
SEND_MAX = 700_000  # bytes to one machine at once, well under the 1 MiB its bridge takes: one more would knock it off the relay
TEXT_MAX = 50_000   # characters of a task's brief or its answer (a room's whole day, on a link, is 100,000: visits.CATCHUP_CHARS)
REJOIN_S = JAM_GRACE_S + 300   # a rejoin ticket runs out this soon; a connected phone gets a fresh one every REFRESH_S,
REFRESH_S = 240                # so one kept after leaving is worth little, and a left one is refused outright (left)


def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)


def call_ticket(secret, person, intent):
    """The `t` on a call URL (/call/<person>/<path>?bot=<intent>&...): hex HMAC-SHA256 of "call:<person>:<intent>"
    under RELAY_WAKE_SECRET, first 32. Lotus ID, which builds the URLs, holds the same secret."""
    return hmac.new(secret.encode(), f"call:{person}:{intent}".encode(), hashlib.sha256).hexdigest()[:32]


def jam_sig(secret, what, host, guest, exp):
    """A signature on a room join: hex HMAC-SHA256 of "<what>:<host>:<guest>:<exp>" under RELAY_WAKE_SECRET, first 32.
    what "jam" is the host machine's ticket for the guest's voiceprint (Lotus ID checks it: lotusid.app.jam_sig, the same
    function); "rejoin" is the guest's own, to come back after a locked phone or a relay restart."""
    return hmac.new(secret.encode(), f"{what}:{host}:{guest}:{exp}".encode(), hashlib.sha256).hexdigest()[:32]


def call_page():
    """call_page.html as call.py's _page() makes it for a team with no mark, branded Lotus."""
    if not CALL_PAGE: return None
    import sys

    root = os.path.dirname(CALL_PAGE)
    if root not in sys.path:
        sys.path.insert(0, root)  # running relay/relay.py directly from a checkout
    from call_look import fill

    with open(CALL_PAGE, encoding="utf-8") as f: html = fill(f.read(), root)
    return html.replace("BRAND_LABEL", "Lotus").replace("MARK_PATH", "")


UNSURE = "unsure"   # Tokens.who: Lotus ID couldn't be asked (down, slow, 5xx); not the same as a refused token


def identity(d):
    """Lotus ID's GET /device answer ({"device": {id, kind, name}, "person": {id, ...}, "teams": [{id, ...}]}) as the
    relay keeps it: {device_id, person_id, kind, name, teams: [team ids]}. None if it isn't that shape."""
    if not isinstance(d, dict) or not isinstance(d.get("device"), dict) or not isinstance(d.get("person"), dict): return None
    dev, person = d["device"], d["person"]
    if not person.get("id"): return None
    return {"device_id": dev.get("id"), "person_id": person["id"], "kind": dev.get("kind"), "name": dev.get("name") or "",
            "person_name": " ".join(str(person.get("name") or (person.get("email") or "").split("@")[0] or "").split())[:60],
            "teams": [t["id"] for t in d.get("teams") or [] if isinstance(t, dict) and t.get("id")]}


class Tokens:
    """Who a device token belongs to: Lotus ID's GET /device, or RELAY_DEV_TOKENS (a JSON map of token to
    {person_id, kind, name, teams}) before Lotus ID is up. Neither set: nobody gets in. Only a 401 or 403 refuses a
    token; when Lotus ID can't answer, who() says UNSURE and the device is asked to try again, never un-paired."""
    def __init__(self, url=None, dev=None):
        self.url = (url if url is not None else os.environ.get("LOTUS_ID_URL", "")).rstrip("/")
        raw = dev if dev is not None else os.environ.get("RELAY_DEV_TOKENS", "")
        self.dev = json.loads(raw) if isinstance(raw, str) and raw.strip() else (raw or {})
        self.http = None

    def session(self):
        """The relay's one HTTP client (Lotus ID, and the wake hook)."""
        self.http = self.http or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        return self.http

    async def who(self, token):
        if not token or not isinstance(token, str): return None
        if token in self.dev:
            d = dict(self.dev[token]); d.setdefault("device_id", "dev-" + str(d.get("name") or d["person_id"]))
            d.setdefault("teams", []); return d
        if not self.url: return None
        try:
            async with self.session().get(self.url + "/device", headers={"Authorization": "Bearer " + token}) as r:
                if r.status in (401, 403): return None
                if r.status != 200: log(f"Lotus ID answered {r.status}"); return UNSURE
                return identity(await r.json()) or UNSURE
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            log(f"Lotus ID unreachable: {type(e).__name__}")
            return UNSURE


def until(m, *keys):
    """{"until": its end in epoch seconds} when a note or card has a finite one (the page drops it then), else {}. The same for
    its other times, by name."""
    return {k: float(m[k]) for k in keys or ("until",) if isinstance(m.get(k), (int, float)) and not isinstance(m[k], bool) and abs(m[k]) < 1e12}


def page_note(msg):
    """A note from a machine for its room page, rebuilt with only its own fields (strings, capped; until a number): "owed"
    (an answer the room talked over, said at the next pause: to, text, until), "working" (the jobs running now: what),
    "screen" (the cards on the person's screen, screen.py: each rebuilt by its kind) or "people" (who is here, visits.Team.here)."""
    if msg["type"] == "owed":
        return {"type": "owed", "to": str(msg.get("to") or "")[:100], "text": str(msg.get("text") or "")[:NOTE_TEXT], **until(msg)}
    if msg["type"] == "screen":
        cards = msg.get("cards") if isinstance(msg.get("cards"), list) else []
        return {"type": "screen", "cards": [c for c in map(screen_card, cards[-NOTE_CARDS:]) if c]}   # oldest first: the newest are kept
    if msg["type"] == "people":
        some = [p for p in msg["people"][:NOTE_ITEMS] if isinstance(p, dict)] if isinstance(msg.get("people"), list) else []
        return {"type": "people", "alone": msg.get("alone") is True,
                "people": [{"name": str(p.get("name") or "")[:60], "code": p.get("code") is True, "at": until(p, "at").get("at", 0)} for p in some]}
    what = msg.get("what") if isinstance(msg.get("what"), list) else []
    return {"type": "working", "what": [str(w)[:200] for w in what[:NOTE_ITEMS]]}


def link(u): return u if isinstance(u, str) and len(u) <= NOTE_TEXT and HTTPS.fullmatch(u) else None


def screen_card(c):
    """One card for the page, field by field in screen.py's shapes (connect, signin, show, done, given, finished, add, call), or None for
    anything else. A card never holds a value: a connect card names the fields the person fills in."""
    if not isinstance(c, dict) or not isinstance(c.get("id"), str): return None
    s = lambda k, n=300: str(c.get(k) or "")[:n]
    card, kind = {"id": s("id", 40), "kind": c.get("kind"), **until(c)}, c.get("kind")
    if kind == "connect":
        fields = [{"env": str(f.get("env") or "")[:64], "label": str(f.get("label") or "")[:80], "secret": bool(f.get("secret"))}
                  for f in (c["fields"] if isinstance(c.get("fields"), list) else [])[:NOTE_ITEMS] if isinstance(f, dict)]
        return {**card, "name": s("name", 40), "why": s("why"), "where": link(c.get("where")), "fields": fields}
    if kind == "signin" and link(c.get("url")):
        return {**card, "tool": s("tool", 60), "url": link(c.get("url")), "code": s("code", 80)}
    if kind == "show":
        steps = c["steps"] if isinstance(c.get("steps"), list) else []
        return {**card, "title": s("title", 120), "text": s("text", NOTE_TEXT), "link": link(c.get("link")), "steps": [str(x)[:300] for x in steps[:12]], **until(c, "at")}
    if kind == "done" and link(c.get("link")): return {**card, "title": s("title", 120), "link": link(c["link"]), **until(c, "at", "pop")}
    if kind == "given" and link(c.get("link")): return {**card, "link": link(c["link"]), **until(c, "at")}
    if kind == "finished": return card
    if kind == "add": return {**card, "name": s("name", 60), "email": s("email", 280)}
    if kind == "call": return {**card, "title": s("title", 60), "text": s("text", 400), "button": s("button", 30)}
    return None


class Conn:
    def __init__(self, ws, who, token):
        self.ws, self.who, self.token = ws, who, token
        self.person = who["person_id"]
        self.sure = time.time()       # when Lotus ID last said who this is (recheck)
        self.poke = asyncio.Event()   # set by a notice from Lotus ID (notify): recheck the token now, not in RECHECK_S

    async def send(self, obj):
        await say(self.ws, obj)

    async def bye(self, obj):
        await self.send(obj); await self.ws.close()


async def say(ws, obj):
    """A control message (an object, as JSON) or a board-protocol text (a string) to ws, if it is still there."""
    with contextlib.suppress(ConnectionError, RuntimeError): await ws.send_str(obj if isinstance(obj, str) else json.dumps(obj))


async def forward(m, ws):
    """A board-protocol message (audio, or text like led:idle) on to the other side. A side that is going away
    mustn't take the sender's socket down with it."""
    with contextlib.suppress(ConnectionError, RuntimeError):
        if m.type == WSMsgType.BINARY: await ws.send_bytes(m.data)
        else: await ws.send_str(m.data)


class Mac(Conn):
    """A Mac's bridge, or a cloud machine's (the same program)."""
    def __init__(self, *a):
        super().__init__(*a)
        self.room = None        # the page (or board) whose audio this machine's Lotus hears now
        self.pending = {}       # room id -> page, asked to open, not answered yet
        self.seals = False      # its Lotus keeps a stranger's room apart (guest.py), as its bridge's hello says

    async def send(self, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8", "replace")   # as it came in, not six bytes for one letter; half an emoji is a "?"
        if len(raw) > SEND_MAX: return log(f"a {obj.get('type')} of {len(raw)} bytes for {self.person} dropped: too big")
        await say(self.ws, raw.decode())


class Page(Conn):
    board = False

    def __init__(self, *a):
        super().__init__(*a)
        self.id = uuid.uuid4().hex[:12]
        self.mac = None         # the machine it was last offered to
        self.answer = None      # that machine's accept or refuse
        self.seated = False     # it has been in a room
        self.joining = None     # its Relay.join
        self.since = self.heard = time.time()   # when it connected; when it last sent anything
        self.key = None         # which page load this is, from its hello (an older page says none, and can't take over)
        self.again = False      # it came back by itself, not because someone opened it
        self.told = False       # it knows a board is waiting for its room

    async def waking(self):
        await self.send({"type": "waking"})

    def board_has(self, **kw):
        """What a page is told with "busy" or "ended" when a board has its room: `take`, a tap there can have it."""
        return {"reason": "board", **(kw if self.key else {})}


class Board(Page):
    """A board through the relay: it speaks only the board protocol, so it is sent no JSON (closing is all a bye can
    tell it), and its ring turns while its machine wakes."""
    board = True
    parked = False              # kept off by a page its person tapped (Relay.park)

    def drop(self):
        """Cuts its connection with no close frame. Its firmware dials again after a lost connection, and stops for good
        after a close (docs/room.md, "A board")."""
        if t := self.ws._req and self.ws._req.transport: t.abort()

    async def send(self, obj): pass

    async def waking(self):
        await say(self.ws, "led:work")


class Guest:
    """Someone in another person's room through its code, and the one timeline of that visit: it ends at `until` (the
    join's end, JAM_MAX_S after the code) or JAM_GRACE_S after the phone went (`away`), whichever comes first, and
    `timer` is the only thing that ends it on time (Relay.jam_arm). Also what Lotus ID said about the two of them."""
    def __init__(self, person, name, until, info):
        self.person, self.name, self.until, self.info = person, name, until, info
        self.conn, self.away, self.timer = None, None, None   # the phone's socket; when it went; the end's task
        self.jobs = False       # they let their own Lotus do things here: their tap as they joined, or the switch since (Relay.jam_socket)
        self.stopped = 0.0      # when they last tapped Stop
        self.closed = 0.0       # when their page said it was closing, till it's back: its socket may outlive it (a browser keeps a page it left)

    @property
    def visit(self):
        """This visit, as the guest's own machine knows it: kept over a locked phone and a relay restart (the rejoin ticket
        carries the end), new with each join by code."""
        return str(int(self.until))

    def allows(self):
        """What the guest's own machines are told of it, on a link to that room and by itself (Relay.guest_jobs). It's how things
        stand, never what just happened: told twice it changes nothing, and told late it still counts."""
        return {"jobs": self.jobs, "closing": bool(self.closed), "stopped": self.stopped}

    def deadline(self):
        """(when this visit ends, why) as things stand."""
        if self.closed and self.closed + CLOSED_S < self.until: return self.closed + CLOSED_S, "left"
        if self.conn is None and self.away is not None and self.away + JAM_GRACE_S < self.until:
            return self.away + JAM_GRACE_S, "away"
        return self.until, "expired"


class Chan:
    """A call socket (a bot's realtime socket, or its page's) waiting for, then spliced to, a leg its person's machine
    dials in on /chan. What it sends before the leg is up is held, oldest dropped past CALL_HOLD."""
    def __init__(self, person, path, ws):
        self.id = uuid.uuid4().hex
        self.person, self.path, self.ws = person, path, ws
        self.mac = None         # the machine asked to open it
        self.came = asyncio.get_running_loop().create_future()   # the leg's socket, or None (refused, timed out, gone)
        self.leg = None         # set once the held messages have gone down the leg: from then on, straight through
        self.held, self.size = collections.deque(), 0

    def hold(self, m):
        """Holds m for the leg, as much as its path's hold allows (CALL_HOLDS, else CALL_HOLD)."""
        n, size = CALL_HOLDS.get(self.path, CALL_HOLD)
        self.held.append(m); self.size += len(m.data)
        while self.held and (len(self.held) > n or self.size > size):
            self.size -= len(self.held.popleft().data)

    def fail(self):
        if not self.came.done(): self.came.set_result(None)


class Relay:
    def __init__(self, tokens=None, wake_url=None, wake_secret=None):
        self.tokens = tokens or Tokens()
        self.wake_url = wake_url if wake_url is not None else os.environ.get("RELAY_WAKE_URL", "")
        self.wake_secret = wake_secret if wake_secret is not None else os.environ.get("RELAY_WAKE_SECRET", "")
        self.macs = {}          # person id -> [Mac], newest last
        self.tasks = {}         # task id -> (from Mac, to Mac or None while its machine wakes, when)
        self.links = {}         # link id -> [the room's Mac, the teammate's Mac or None while it wakes]
        self.team_links = set() # ...the ones the person's machine was told are a teammate's room ("with": "team")
        self.connected = asyncio.Condition()   # told whenever a Mac or machine connects
        self.asked = {}         # person id -> (until when, the hook's answer): not asked again before then
        self.board_left = {}    # person id -> when their board last left a room
        self.held = {}          # person id -> the Page they tapped "Use this device instead" on: their board stays off
        self.refused = {}       # sha256 of a board token -> (until when, 403 or 503): answered without asking Lotus ID
        self.chans = {}         # chan id -> Chan, a call socket whose machine hasn't dialled its leg in yet
        self.page = None        # call_page(), once read
        self.sockets = weakref.WeakSet()   # every open socket, closed at once when the relay stops (shutdown)
        self.conns = weakref.WeakSet()     # every Mac, page and board, for the notices from Lotus ID (notify)
        self.codes = {}         # room code -> (host person id, until when)
        self.jams = {}          # host person id -> {guest person id: Guest}
        self.tries = {}         # person id -> deque of when they tried a code
        self.outs = {}          # (guest, host, visit): (when that visit would have ended anyway, put_out), visits that are over

    def app(self):
        app = web.Application()
        app.router.add_get("/mac", self.mac_socket)
        app.router.add_get("/room", self.page_socket)
        app.router.add_get("/board", self.board_socket)
        app.router.add_get("/jam", self.jam_socket)
        app.router.add_get("/healthz", lambda r: web.Response(text="ok"))
        app.router.add_post("/notify", self.notify)
        app.router.add_get("/call/{person}/{path}", self.call)
        app.router.add_get("/chan", self.chan_socket)
        if ROOM:
            app.router.add_get("/", lambda r: web.HTTPFound("/room/"))
            app.router.add_get("/room/", lambda r: web.FileResponse(os.path.join(ROOM, "index.html")))
            app.router.add_static("/room/", ROOM)
            async def fresh(req, resp):   # a browser asks again each time it opens the page, or it may show last week's
                if req.path.startswith("/room/"): resp.headers.setdefault("Cache-Control", "no-cache")
            app.on_response_prepare.append(fresh)
        async def close(app):
            if self.tokens.http: await self.tokens.http.close()
        app.on_shutdown.append(self.shutdown)
        app.on_cleanup.append(close)
        return app

    async def shutdown(self, app):
        """The relay is stopping (a restart or a deploy): every socket is closed now, as going away, so pages
        and bridges reconnect at once. Left open, they hung on a process that no longer served them until their
        heartbeat gave up, 15-25 s later (2026-12-03, the restart test). A board is cut off instead (Board.drop), first,
        so that nothing here says goodbye to it."""
        for c in list(self.conns):
            if isinstance(c, Board): c.drop()
        closing = [asyncio.ensure_future(ws.close(code=aiohttp.WSCloseCode.GOING_AWAY, message=b"restart")) for ws in list(self.sockets)]
        if closing:   # the close frame goes out at once; a peer that never answers isn't waited on
            _, late = await asyncio.wait(closing, timeout=1)
            for t in late: t.cancel()

    async def socket(self, req, heartbeat=HEARTBEAT_S, max_msg=MAX_MSG):
        """A WebSocket for this request, open, and closed by shutdown."""
        ws = web.WebSocketResponse(heartbeat=heartbeat, max_msg_size=max_msg); await ws.prepare(req)
        self.sockets.add(ws)
        return ws

    async def notify(self, req):
        """Lotus ID tells the relay something changed (POST, Bearer RELAY_NOTIFY_SECRET):
        - "voiceprints_changed" (person_id, team_ids): someone's voiceprint, name or team changed, or they deleted
          their Lotus ID. Every connected Mac of that person or of those teams is told to sync now (the bridge passes
          it to the Mac service).
        - "devices_changed" (person_id): one of that person's devices was removed.
        Either way, each socket of the person (and, for voiceprints_changed, of those teams) has its token checked again
        now (recheck), not up to RECHECK_S later: a removed device or a deleted person is dropped, and someone who
        left a team stops reaching it."""
        secret = os.environ.get("RELAY_NOTIFY_SECRET", "")
        if not secret or not hmac.compare_digest(req.headers.get("Authorization", ""), "Bearer " + secret):
            return web.Response(status=403)
        try: body = await req.json()
        except ValueError: return web.Response(status=400)
        if not isinstance(body, dict): return web.Response(status=400)
        t = body.get("type")
        if t not in ("voiceprints_changed", "devices_changed"): return web.Response(status=400)
        teams = set(x for x in body.get("team_ids") or [] if isinstance(x, str)) if t == "voiceprints_changed" else set()
        hosts = {h for h, gs in self.jams.items() if body.get("person_id") in gs}   # rooms they're a guest in: their print may be gone
        hit = [c for c in list(self.conns) if c.person == body.get("person_id") or teams & set(c.who.get("teams") or [])
               or (t == "voiceprints_changed" and isinstance(c, Mac) and c.person in hosts)]
        for c in hit: c.poke.set()
        if t == "devices_changed": return web.json_response({"checking": len(hit)})
        macs = [c for c in hit if isinstance(c, Mac)]
        for mac in macs: await mac.send({"type": "voiceprints_changed"})
        log(f"notice: voiceprints of {body.get('person_id')} changed ({len(teams)} team(s)): {len(macs)} machine(s) told")
        return web.json_response({"told": len(macs)})

    def mac_of(self, person):
        return (self.macs.get(person) or [None])[-1]

    async def check(self, token, kinds):
        """Who a token is, or None if refused (including a device of a kind that doesn't belong on this socket)."""
        who = await self.tokens.who(token)
        if who and who != UNSURE and who.get("kind") not in kinds: who = None
        return who

    async def first(self, req, heartbeat=HEARTBEAT_S, max_msg=MAX_MSG):
        """Opens the socket and reads its first message, a hello: (ws, the message as a dict, {} if it isn't one)."""
        ws = await self.socket(req, heartbeat, max_msg)
        try:
            m = await ws.receive(timeout=HELLO_S)
            msg = json.loads(m.data) if m.type == WSMsgType.TEXT else {}
        except (asyncio.TimeoutError, ValueError):
            msg = {}
        return ws, msg if isinstance(msg, dict) and msg.get("type") == "hello" else {}

    async def hello(self, req, kinds, heartbeat=HEARTBEAT_S):
        """Opens the socket and reads the token from the first message: (ws, who, token), or who None if refused."""
        ws, msg = await self.first(req, heartbeat)
        token = msg.get("token")
        ws["hello"] = msg
        who = await self.check(token, kinds)
        if not who or who == UNSURE:
            await say(ws, {"type": "denied" if not who else "unavailable"}); await ws.close()
            who = None
        return ws, who, token

    async def recheck(self, c):
        """Drops the socket once its token stops working (revoked device, deleted person), and keeps its teams current
        (someone who left a team stops reaching it)."""
        while True:
            with contextlib.suppress(asyncio.TimeoutError): await asyncio.wait_for(c.poke.wait(), RECHECK_S)
            c.poke.clear()
            who = await self.tokens.who(c.token)
            if who == UNSURE: continue   # Lotus ID is down: keep the socket and what we knew
            if who is None or who.get("person_id") != c.person or who.get("kind") != c.who.get("kind"):
                log(f"{type(c).__name__.lower()} of {c.person}: token no longer valid")
                await self.free(c); await c.bye({"type": "denied"}); return
            moved = set(c.who.get("teams") or []) ^ set(who.get("teams") or [])
            c.who, c.sure = who, time.time()
            if moved: await self.teams_moved(c, moved)
            await self.friends_again(c)

    async def teams_moved(self, c, moved):
        """c's person joined or left the teams in `moved`, seen on a recheck: their machines, and the machines of
        everyone in those teams, sync voiceprints now. Lotus ID's notice says the same, but on 2026-12-04 the one for
        someone joining a team never arrived, and nothing healed it until a room page reloaded; this heals it within
        RECHECK_S from what the relay reads anyway."""
        macs = [m for m in list(self.conns) if isinstance(m, Mac) and (m.person == c.person or moved & set(m.who.get("teams") or []))]
        log(f"teams of {c.person} changed ({len(moved)}): {len(macs)} machine(s) told to sync")
        for m in macs: await m.send({"type": "voiceprints_changed"})
        # links between two people who no longer share a team close, as on leaving a room: not a room's to its guest, unless
        # the guest's machine was told it's a teammate's (it trusts those: the next link says what it is now)
        for lid, ends in list(self.links.items()):
            if c not in ends or None in ends or lid not in self.links: continue
            a, b = ends
            if self.teammates(a, b) or (self.hosting(a.person, b.person) and lid not in self.team_links): continue
            log(f"link {lid[:8]} closed: {a.person} and {b.person} no longer share a team")
            await self.unlink(lid, "left")

    async def unlink(self, lid, reason):
        for e in self.links.pop(lid, ()): await e.send({"type": "unlink", "id": lid, "reason": reason})

    async def friends_again(self, c):
        """Lotus ID says c shares a team with someone it has a link with that was made as a stranger's (it couldn't be asked then,
        or they became friends since): it closes, and the room opens a friend's."""
        for lid, ends in list(self.links.items()):
            if c not in ends or None in ends or lid in self.team_links or lid not in self.links or not self.friends(*ends): continue
            log(f"link {lid[:8]} closed: {ends[0].person} and {ends[1].person} share a team")
            await self.unlink(lid, "friends")

    # Waking a cloud machine (docs/room.md, "The wire") -----------------------------------------------------------------

    async def wake(self, person, why, asker=None):
        """Asks the wake hook to start this person's cloud machine: "starting" or "running" (it's coming), "none" (they
        have none), "off" (they turned it off: nothing starts it until they turn it on), "not-a-teammate" (a task from
        someone outside their teams), "error", or "no-hook" (a relay that wakes nothing). "off" is kept like "none":
        turning it on starts the machine, and its bridge connecting forgets the answer. A room's or board's answer is kept a while (WAKE_AGAIN_S, or NONE_S for "none"), so pages
        and boards waiting together, or a board left on with its Mac off, don't call it over and over. A task always
        asks, since the hook checks the asker's team."""
        if not self.wake_url: return "no-hook"
        until, state = self.asked.get(person, (0, None))
        if asker is None and time.time() < until: return state
        body = {"person_id": person, "why": why}
        if asker: body["from"] = asker
        try:
            async with self.tokens.session().post(self.wake_url, json=body, headers={"Authorization": "Bearer " + self.wake_secret}) as r:
                if r.status in (403, 404, 409): state = {403: "not-a-teammate", 404: "none", 409: "off"}[r.status]
                elif r.status != 200: log(f"wake hook answered {r.status}"); return "error"
                else:
                    ans = await r.json(content_type=None)
                    state = ans.get("state") if isinstance(ans, dict) and ans.get("state") in AWAKE else "starting"
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            log(f"wake hook unreachable: {type(e).__name__}"); return "error"
        if asker is None and state in (*AWAKE, "none", "off"):
            self.asked[person] = (time.time() + (WAKE_AGAIN_S if state in AWAKE else NONE_S), state)
        log(f"woke the machine of {person} for a {why} ({state})")
        return state

    async def arrival(self, person, timeout, pick=None):
        """This person's newest Mac or machine (pick's, if given), waiting up to timeout for one to connect; None if none did."""
        pick = pick or self.mac_of
        async with self.connected:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.connected.wait_for(lambda: pick(person)), timeout)
        return pick(person)

    def call_mac(self, person):
        """This person's hosted machine, if its bridge is connected (CALL_MAC)."""
        return next((m for m in reversed(self.macs.get(person) or []) if m.who.get("name") == CALL_MAC), None)

    # The Mac side -----------------------------------------------------------------------------------------------------

    async def mac_socket(self, req):
        ws, who, token = await self.hello(req, ("mac",), MAC_HEARTBEAT_S)
        if not who: return ws
        mac = Mac(ws, who, token); mac.seals = ws["hello"].get("seals") is True
        self.conns.add(mac)
        self.macs.setdefault(mac.person, []).append(mac)
        self.asked.pop(mac.person, None)
        async with self.connected: self.connected.notify_all()
        log(f"mac of {mac.person} connected ({who.get('name', '')})")
        for g in list(self.jams.get(mac.person, {}).values()): await mac.send(self.jam_in(mac.person, g, again=True))
        for host, g in [(h, gs[mac.person]) for h, gs in self.jams.items() if mac.person in gs]: await mac.send(self.guest_jobs(host, g))
        for (p, host, visit), (until, put_out) in list(self.outs.items()):   # it may have been away for a Stop, or for the end
            if p == mac.person and until > time.time(): await mac.send({"type": "guest_out", "host": host, "visit": visit, "put_out": put_out})
        check = asyncio.ensure_future(self.recheck(mac))
        try:
            async for m in ws:
                if m.type == WSMsgType.TEXT and m.data.startswith("{"): await self.mac_says(mac, m.data)
                elif mac.room and m.type in (WSMsgType.BINARY, WSMsgType.TEXT): await forward(m, mac.room.ws)
        except (ConnectionError, RuntimeError): pass
        finally:
            check.cancel()
            self.forget(mac); self.conns.discard(mac)
            log(f"mac of {mac.person} disconnected")
            for p in list(mac.pending.values()):
                if not p.answer.done(): p.answer.set_result({"type": "gone"})
            for c in [c for c in self.chans.values() if c.mac is mac]:   # legs already spliced carry on without it
                c.fail()
            if mac.room and not await self.board_waits(mac):
                page, mac.room = mac.room, None
                await page.bye({"type": "ended", "reason": "mac"})
            for tid, (src, dst, _) in list(self.tasks.items()):
                if dst is mac:
                    del self.tasks[tid]; await src.send({"type": "result", "id": tid, "error": "offline"})
                elif src is mac: del self.tasks[tid]
            for lid, ends in list(self.links.items()):
                if mac in ends:
                    del self.links[lid]
                    if other := ends[ends[0] is mac]: await other.send({"type": "unlink", "id": lid, "reason": "offline"})
        return ws

    def forget(self, mac):
        macs = self.macs.get(mac.person) or []
        if mac in macs: macs.remove(mac)
        if not macs: self.macs.pop(mac.person, None)

    async def mac_says(self, mac, raw):
        try: msg = json.loads(raw)
        except ValueError: return
        if not isinstance(msg, dict): return
        t, rid, tid, cid = msg.get("type"), msg.get("room"), msg.get("id"), msg.get("chan")
        if not isinstance(rid, str): rid = None   # ids are looked up in dicts: nothing unhashable gets that far
        if not isinstance(tid, str): tid = None
        if not isinstance(cid, str): cid = None
        if t == "accept" and rid in mac.pending:
            page, held = mac.pending.pop(rid), self.held.get(mac.person)
            if page not in self.conns or page.board and held:   # it just went, or someone tapped a page while this board was being let in
                page.answer.set_result({"type": "gone"})
                return await mac.send({"type": "close", "room": rid})
            if mac.room and mac.room.board and not page.board: self.put_off(mac)   # it was let in after this page was offered
            old, mac.room, page.seated = mac.room, page, True
            await page.send({"type": "ready"})
            page.answer.set_result(msg)
            if old and old is not page:   # not waited for: one that lost its network answers a close only after 10 s
                asyncio.ensure_future(old.bye({"type": "ended", **old.board_has(**self.can_take(old))} if page.board and not old.board
                                              else {"type": "moved", **({"take": True} if old.key and held is page else {})}))
            log(f"{'board' if page.board else 'room'} {page.id} of {mac.person} open ({page.who.get('name', '')})")
            if not page.board and held is not page: await self.free(held)   # a newer page they opened: it has the room as any page does
            await self.tell(mac.person)
        elif t == "accept" and (mac.room is None or mac.room.id != rid):   # the page left before the Mac answered
            await mac.send({"type": "close", "room": rid})
        elif t == "refuse" and rid in mac.pending:
            mac.pending.pop(rid).answer.set_result(msg)
        elif t == "end" and mac.room and mac.room.id == rid:
            if await self.board_waits(mac): return
            page, mac.room = mac.room, None
            if msg.get("reason") == "board":   # one dialled straight into the Mac, which the relay can't keep off
                await self.free(page); return await page.bye({"type": "ended", **page.board_has(take=False)})
            await page.bye({"type": "ended", "reason": msg.get("reason", "")})
        elif t in ("owed", "working", "screen", "people"):   # notes from Lotus for the page in its room (board.Wifi.note); never to a board
            if mac.room and not mac.room.board: await mac.room.send(page_note(msg))
        elif t in ("task", "copy"):
            await self.task(mac, msg)
        elif t == "jam_code":   # its Lotus will tell the room how to join it ("" where joins are off: no secret to sign with)
            await mac.send({"type": "jam_code", "code": self.jam_code(mac.person) if self.wake_secret else ""})
        elif t == "jam_kick" and isinstance(msg.get("person"), str):   # the room's Lotus removed a guest, or its bridge
            await self.jam_leave(mac.person, msg["person"], "left" if msg.get("why") == "left" else "removed", put_out=True)   # refused one back
        elif t == "guest_did": await self.guest_did(mac, msg)
        elif t == "call_refused" and (c := self.chans.get(cid)) and c.mac is mac:
            log(f"call {c.path} of {mac.person}: refused by the machine ({str(msg.get('status', ''))[:8]})")
            c.fail()
        elif t == "visit" and tid:   # it may wait for a machine to wake: this Mac's other messages mustn't
            asyncio.ensure_future(self.visit(mac, tid, msg.get("person"), msg.get("room")))
        elif t in ("link", "unlink") and tid:
            await self.link(mac, tid, msg)
        elif t == "result":
            src, dst, _ = self.tasks.get(tid, (None, None, 0))
            if dst is mac:
                del self.tasks[tid]
                out = {"type": "result", "id": tid}
                if "error" in msg: out["error"] = str(msg["error"])[:200]
                else: out["text"] = str(msg.get("text", ""))[:TEXT_MAX]
                await src.send(out)

    async def task(self, mac, msg):
        tid, person = msg.get("id"), msg.get("person")
        if not tid or not isinstance(tid, str) or not isinstance(person, str): return
        now = time.time()
        for old in [k for k, v in self.tasks.items() if now - v[2] > TASK_S]: del self.tasks[old]
        if tid in self.tasks: return await mac.send({"type": "result", "id": tid, "error": "duplicate"})
        self.tasks[tid] = (mac, None, now)   # in flight while their machine wakes
        asyncio.ensure_future(self.deliver(mac, tid, person, msg))

    async def deliver(self, src, tid, person, msg):
        dst, error = await self.reach(src, person, lambda: self.tasks.get(tid, (None,))[0] is src)
        if error == "gone": return
        if error:
            self.tasks.pop(tid, None)
            return await src.send({"type": "result", "id": tid, "error": error})
        self.tasks[tid] = (src, dst, time.time())
        if msg["type"] == "copy":   # their part of this room's conversation (attendees.py, whose receive checks it all)
            entries = msg.get("entries")
            out = {"type": "copy", "id": tid, "from": src.person, "conversation": msg.get("conversation"), "entries": entries, "made": msg.get("made"),
                   **({"team": True} if msg.get("team") is True else {})}   # it has lines shared with their team
            if len(json.dumps(out)) >= MAX_MSG:  # letters sent raw grow as they're written out again: at the limit it would
                self.tasks.pop(tid, None)        # close the other machine's socket, and end its room
                return await src.send({"type": "result", "id": tid, "error": "refused"})
            log(f"copy {tid[:8]}: {len(entries) if isinstance(entries, list) else 0} lines")
            return await dst.send(out)
        log(f"task {tid[:8]} from {src.person} to {person}")
        await dst.send({"type": "task", "id": tid, "room": str(msg.get("room") or "")[:200], "person": person,
                        "brief": str(msg.get("brief", ""))[:TEXT_MAX], "from": src.person})

    async def reach(self, src, person, still, waking=None, jam_ok=False):
        """A teammate's machine for src's task, copy or link: connected, or woken (`why: task`, so the hook checks the team
        first) and waited for. (machine, None), or (None, "offline" | "off" | "not-a-teammate" | "failed": Lotus ID hasn't said lately that they share a team), or (None, "gone") when `still()`
        says the asker went away meanwhile. `waking`: told once their machine is coming. `jam_ok`: a link from a room to a
        guest in it through its code needs no team; a task or a copy always does (a guest's Lotus runs it with the guest's accounts,
        and the host's machine, whoever runs it, says what it is)."""
        dst = self.mac_of(person)
        jam = jam_ok and self.hosting(src.person, person)
        if dst is None:
            state = await self.wake(person, "jam" if jam else "task", src.person)
            if state in AWAKE and waking and still(): await waking()
            dst = await self.arrival(person, WAKE_S) if state in AWAKE else None
            if not still(): return None, "gone"
            if dst is None: return None, state if state in ("not-a-teammate", "off") else "offline"
        if not jam and not self.teammates(src, dst): return None, "not-a-teammate"
        if not jam_ok and not self.friends(src, dst): return None, "failed"   # a task runs with their accounts, as a friend's link does (visit); a word every Lotus knows
        return dst, None

    @staticmethod
    def teammates(a, b): return bool(set(a.who.get("teams") or []) & set(b.who.get("teams") or []))

    def friends(self, a, b):
        """They share a team, as Lotus ID said lately, not as it once did."""
        return self.teammates(a, b) and time.time() - min(a.sure, b.sure) < TEAMS_S

    # Links: a teammate's own Lotus answering in a room on another machine (docs/room.md, "Links") -----------------

    async def visit(self, src, lid, person, room):
        """The room's machine asks for a link to a teammate's machine (their voice was just recognised in its room). Their
        machine asleep: woken as for a task, and the room is told it's waking. Their machine is told what the link is, which
        nothing the room's machine sends can change: "with" "team" (the two share one), or "code" (they're in the room only
        through its code), with which visit, and whether they let their Lotus do things there (Guest.allows). A link that isn't "team"
        goes to a Lotus with nothing of theirs (guest.py), so a machine too old to have one gets none."""
        if not isinstance(person, str) or person == src.person: return
        if lid in self.links or sum(src in e for e in self.links.values()) >= LINKS_MAX:
            return await src.send({"type": "visiting", "id": lid, "state": "refused"})
        self.links[lid] = [src, None]
        dst, error = await self.reach(src, person, lambda: self.links.get(lid, [None])[0] is src,
                                      lambda: src.send({"type": "visiting", "id": lid, "state": "waking"}), jam_ok=True)
        if error == "gone": return
        team = not error and self.friends(src, dst)
        if not error and not self.teammates(src, dst) and not self.hosting(src.person, person): error = "not-a-teammate"   # left while it woke
        if not error and not team and not dst.seals: error = "offline"   # an older host knows the word: "I can't reach your Lotus right now"
        if error:
            del self.links[lid]
            return await src.send({"type": "visiting", "id": lid, "state": error})
        self.links[lid] = [src, dst]
        self.team_links = (self.team_links | {lid} if team else self.team_links) & self.links.keys()
        log(f"link {lid[:8]} from {src.person} to {person}")
        g = self.jams.get(src.person, {}).get(person)
        mark = {"with": "team"} if team else {"with": "code", "visit": g.visit if g else "", **(g.allows() if g else {})}
        await dst.send({"type": "visit", "id": lid, "room": room[:200] if isinstance(room, str) else "", "from": src.person, **mark})

    async def link(self, mac, lid, msg):
        """A message on a link, on to its other end as it is (the relay reads no body); unlink closes it."""
        ends = self.links.get(lid)
        if not ends or mac not in ends: return
        if None in ends:   # still waking the teammate's machine: the room may give up on it, nothing else
            if msg["type"] == "unlink": del self.links[lid]
            return
        other = ends[ends[0] is mac]
        if msg["type"] == "unlink":
            del self.links[lid]
            return await other.send({"type": "unlink", "id": lid, "reason": str(msg.get("reason") or "")[:40]})
        await other.send({"type": "link", "id": lid, "body": msg.get("body")})

    # Joining someone else's room with its code (docs/room.md, "Joining a room") ---------------------------------------

    def hosting(self, host, guest):
        """guest is in host's room through its code. One way only: the host's room reaches the guest's own Lotus by a
        link (never a task); the guest's machine never reaches the host's, which only a team allows."""
        return guest in self.jams.get(host, {})

    def jam_code(self, host):
        """The host's room code: the one they have if it's still good (asked again, it lasts JAM_CODE_S more), else a new one."""
        now = time.time()
        self.codes = {c: v for c, v in self.codes.items() if v[1] > now}
        code = next((c for c, (h, _) in self.codes.items() if h == host), None)
        while code is None or (code in self.codes and self.codes[code][0] != host):
            code = f"{secrets.randbelow(10 ** JAM_DIGITS):0{JAM_DIGITS}d}"
        self.codes[code] = (host, now + JAM_CODE_S)
        return code

    def jam_try(self, person):
        """A code tried by this person: False past JAM_TRIES (a guess at codes is slow)."""
        q, now = self.tries.setdefault(person, collections.deque()), time.time()
        while q and now - q[0] > JAM_TRIES[1]: q.popleft()
        if len(q) >= JAM_TRIES[0]: return False
        q.append(now); return True

    def jam_host(self, code):
        """(host person id, their newest machine) for a live code, else (None, None)."""
        host, until = self.codes.get(str(code or "").strip(), (None, 0))
        if not host or until < time.time(): return None, None
        return host, self.mac_of(host)

    def jam_in(self, host, g, again=False):
        """What the host's machine is told of a guest: who, the ticket its sync shows Lotus ID for their voiceprint, and
        whether to suggest a team. `again`: the same visit, told again (the machine reconnected, the phone came back)."""
        exp = str(int(g.until))
        return {"type": "jam_in", "person": g.person, "name": g.name, "days": g.info.get("days", 0), "again": again,
                "teammates": bool(g.info.get("teammates")), "suggest_team": bool(g.info.get("suggest_team")),
                "voiceprint": bool(g.info.get("voiceprint", True)),
                "ticket": f"{g.person}.{exp}.{jam_sig(self.wake_secret, 'jam', host, g.person, exp)}"}

    async def jam_told(self, host, guest):
        """Lotus ID records the join and says their names, their days together and whether they share a team
        (POST /cloud/jam, beside the wake hook). {} if it can't be asked: the join still works."""
        if not self.wake_url: return {}
        url = self.wake_url.rsplit("/", 1)[0] + "/jam"
        try:
            async with self.tokens.session().post(url, json={"host": host, "guest": guest},
                                                  headers={"Authorization": "Bearer " + self.wake_secret}) as r:
                if r.status != 200: log(f"Lotus ID didn't record a join ({r.status})"); return {}
                ans = await r.json(content_type=None)
                return ans if isinstance(ans, dict) else {}
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            log(f"Lotus ID unreachable for a join: {type(e).__name__}"); return {}

    async def jam_join(self, host, c, until=None, jobs=False):
        """c's person joins host's room (until None: with the code) or comes back to it (until: the visit's end, from
        their rejoin ticket), with what they chose (`jobs`; a visit already going keeps what it has, unless it's a new join by code): recorded with Lotus ID the first time, the host's machines told, the phone given a rejoin
        ticket. A visit already going is the same visit: told again, never announced again."""
        guests = self.jams.setdefault(host, {})
        g = guests.get(c.person)
        if g is None:
            if len(guests) >= JAM_GUESTS: return await c.send({"type": "full"})
            info = await self.jam_told(host, c.person) if until is None else {}
            guests = self.jams.setdefault(host, {})   # others may have come, gone or joined from another device of theirs meanwhile
            g = guests.get(c.person)
        if g is None:
            if len(guests) >= JAM_GUESTS: return await c.send({"type": "full"})
            g = guests[c.person] = Guest(c.person, " ".join(str(info.get("guest_name") or c.who.get("person_name") or "").split())[:60] or "a guest",
                                         until or time.time() + JAM_MAX_S, info)
            if until is None: self.outs.pop((c.person, host, g.visit), None)   # left and joined anew within a second: the same name for the visit
            g.jobs = jobs   # before anything is waited for: another device of theirs may join, and choose, meanwhile
            for mac in list(self.macs.get(host, [])): await mac.send(self.jam_in(host, g, again=until is not None))
            log(f"{c.person} {'came back to' if until else 'joined'} the room of {host}")
        elif until is None: g.jobs = jobs
        old, g.conn, g.away, g.closed = g.conn, c, None, 0.0
        self.jam_arm(host, g)
        if old is not None and old is not c: await old.bye({"type": "moved"})
        hm = self.mac_of(host)
        await c.send({"type": "in", "host": (hm.who.get("person_name") if hm else "") or g.info.get("host_name") or "",
                      "voiceprint": g.info.get("voiceprint", True), "rejoin": self.rejoin_ticket(host, g),
                      "jobs": g.jobs, "friends": bool(hm and self.teammates(c, hm))})
        await self.guest_told(host, g)

    # Whether a guest's own Lotus may do things in the room (guest.py) is theirs to say, from their own phone: as they join, and
    # with the page's switch after. It goes to their own machines, and what's done there comes back to their phone. The room's
    # machine is on neither leg: who may say it, and who is told, is whose token the socket has.

    def guest_jobs(self, host, g): return {"type": "guest_jobs", "host": host, "visit": g.visit, **g.allows()}

    async def guest_told(self, host, g):
        """The guest's own machines: what they let their Lotus do there now. A machine answers with its list, for their phone."""
        for mac in list(self.macs.get(g.person, [])): await mac.send(self.guest_jobs(host, g))

    async def guest_did(self, mac, msg):
        """What mac's Lotus was asked to do in a room its person is in through the code, whole each time, for their own phone."""
        host, did = msg.get("host"), msg.get("jobs")
        g = self.jams.get(host, {}).get(mac.person) if isinstance(host, str) else None
        if g is None or g.visit != msg.get("visit") or g.conn is None or not isinstance(did, list): return
        await g.conn.send({"type": "did", "jobs": [{"what": j["what"], "state": j["state"]} for j in did[-DID_MAX:] if isinstance(j, dict)
                                                   and isinstance(j.get("what"), str) and len(j["what"]) <= DID_CHARS and j.get("state") in DID]})

    def jam_arm(self, host, g):
        """(Re)sets the visit's one end timer to Guest.deadline: a second lock of the phone can't cut the grace short,
        and a phone that stays connected is still out at the join's end."""
        if g.timer: g.timer.cancel()
        at, why = g.deadline()
        async def end():
            await asyncio.sleep(max(0.0, at - time.time()))
            if self.jams.get(host, {}).get(g.person) is g: await self.jam_leave(host, g.person, why)
        g.timer = asyncio.ensure_future(end())

    def rejoin_ticket(self, host, g):
        """"<host>.<exp>.<end>.<sig>": good until exp (REJOIN_S, refreshed while connected), and it carries the visit's
        own end, so coming back after a relay restart keeps the visit as long as it was."""
        exp, end = str(int(min(g.until, time.time() + REJOIN_S))), str(int(g.until))
        return f"{host}.{exp}.{end}.{jam_sig(self.wake_secret, 'rejoin-' + end, host, g.person, exp)}"

    async def jam_leave(self, host, guest, why, put_out=False):
        """The guest is out of the host's room: the host's machines told, links between the two of them closed (an unnamed
        line mustn't keep going to a Lotus whose person has left), the phone told if it's still there.
        `put_out`: by the room's machine, whatever `why` it gives: their phone loses its Stop, so what their Lotus is doing stops (guest.py)."""
        g = self.jams.get(host, {}).pop(guest, None)
        if g is None: return
        if g.timer and g.timer is not asyncio.current_task(): g.timer.cancel()
        now = time.time()
        self.outs = {k: v for k, v in self.outs.items() if v[0] > now}
        self.outs[(guest, host, g.visit)] = (g.until, put_out)   # for a machine of theirs that's away from the relay now (mac_socket), and its rejoin tickets are no good (jam_rejoin)
        if why == "removed":   # removed means out: the code they have stops working (the room asks for a new one)
            self.codes = {c: v for c, v in self.codes.items() if v[0] != host}
        if not self.jams.get(host): self.jams.pop(host, None)
        log(f"{guest} left the room of {host} ({why})")
        for mac in list(self.macs.get(host, [])): await mac.send({"type": "jam_out", "person": guest, "why": why})
        for lid, ends in list(self.links.items()):
            if None not in ends and {e.person for e in ends} == {host, guest} and not (lid in self.team_links and self.teammates(*ends)):
                await self.unlink(lid, "left")
        for mac in list(self.macs.get(guest, [])): await mac.send({"type": "guest_out", "host": host, "visit": g.visit, "put_out": put_out})   # what they allowed there ends
        if g.conn is not None: await g.conn.bye({"type": "out", "why": why})

    def jam_rejoin(self, ticket, guest):
        """(host, the visit's end) for a rejoin ticket this relay signed for `guest` that hasn't run out and wasn't
        revoked by leaving, else (None, 0). (A revocation is kept in memory: a ticket kept by a client after it was told
        "out" works again only across a relay restart, and only until it runs out, REJOIN_S at most.)"""
        parts = str(ticket or "").split(".")
        if len(parts) != 4: return None, 0
        host, exp, end, sig = parts
        if not (self.wake_secret and host and exp.isdigit() and end.isdigit() and int(exp) > time.time() and host != guest):
            return None, 0
        if (guest, host, end) in self.outs: return None, 0
        ok = hmac.compare_digest(sig, jam_sig(self.wake_secret, "rejoin-" + end, host, guest, exp))
        return (host, int(end)) if ok and int(end) > time.time() else (None, 0)

    async def jam_socket(self, req):
        """A guest's phone (any page device of theirs): {"type": "hello", "token"}, then
        - {"type": "check", "code"}: whose room it is, before joining ({"type": "host", "name", "friends"}, "wrong", "slow", "offline");
        - {"type": "join", "code", "jobs"} / {"type": "rejoin", "ticket", "jobs"}: in ({"type": "in", "host", "rejoin", "jobs", "friends"});
        - {"type": "jobs", "on"}: the page's switch, "Let my Lotus do things here"; {"type": "stop"}: stop what it's doing;
        - {"type": "closing"}: the page is going. It may be a reload, so the visit ends in CLOSED_S, but nothing starts from now;
        - {"type": "leave"}: out at once. A socket that just closes leaves after JAM_GRACE_S."""
        ws, who, token = await self.hello(req, PAGE_KINDS)
        if not who: return ws
        if not self.wake_secret:   # nothing to sign tickets with (a relay set up without RELAY_WAKE_SECRET): no joins
            await say(ws, {"type": "unavailable"}); await ws.close(); return ws
        c = Conn(ws, who, token); self.conns.add(c)
        # Never from a machine's own token, which its workers can read
        yes = lambda m: m is True and who.get("kind") in TAKE_KINDS
        check = asyncio.ensure_future(self.recheck(c))
        host = None
        async def refresh():   # a fresh rejoin ticket while connected, so a kept one runs out soon after leaving
            while True:
                await asyncio.sleep(REFRESH_S)
                g = self.jams.get(host, {}).get(c.person) if host else None
                if g is not None and g.conn is c: await c.send({"type": "ticket", "rejoin": self.rejoin_ticket(host, g)})
        fresh = asyncio.ensure_future(refresh())
        try:
            async for m in ws:
                if m.type != WSMsgType.TEXT: continue
                try: msg = json.loads(m.data)
                except ValueError: continue
                t = msg.get("type") if isinstance(msg, dict) else None
                if t in ("check", "join"):
                    if not self.jam_try(c.person): await c.send({"type": "slow"}); continue
                    h, mac = self.jam_host(msg.get("code"))
                    if h is None or h == c.person: await c.send({"type": "wrong"}); continue
                    if mac is None: await c.send({"type": "offline"}); continue
                    if t == "check": await c.send({"type": "host", "name": mac.who.get("person_name") or "", "friends": self.teammates(c, mac)}); continue
                    if host and host != h: await self.jam_leave(host, c.person, "moved")
                    host = h; await self.jam_join(h, c, jobs=yes(msg.get("jobs")))
                elif t == "rejoin":
                    h, until = self.jam_rejoin(msg.get("ticket"), c.person)
                    if h is None: await c.send({"type": "out", "why": "expired"}); continue
                    host = h; await self.jam_join(h, c, until, yes(msg.get("jobs")))
                elif t in ("jobs", "stop", "closing") and host:
                    if not (g := self.jams.get(host, {}).get(c.person)) or g.conn is not c: continue
                    if t == "jobs": g.jobs = yes(msg.get("on")); await c.send({"type": "jobs", "on": g.jobs})
                    if t == "stop": g.stopped = time.time()
                    if t == "closing": g.closed = time.time(); self.jam_arm(host, g)
                    await self.guest_told(host, g)
                elif t == "leave" and host:
                    h, host = host, None; await self.jam_leave(h, c.person, "left")
        except (ConnectionError, RuntimeError): pass
        finally:
            check.cancel(); fresh.cancel(); self.conns.discard(c)
            g = self.jams.get(host, {}).get(c.person) if host else None
            if g is not None and g.conn is c:
                g.conn, g.away = None, time.time()
                self.jam_arm(host, g)
        return ws

    # The page and board side ------------------------------------------------------------------------------------------

    async def page_socket(self, req):
        ws, who, token = await self.hello(req, PAGE_KINDS)
        if who:
            page, h = Page(ws, who, token), ws["hello"]
            if who.get("kind") in TAKE_KINDS and isinstance(h.get("page"), str) and 8 <= len(h["page"]) <= 64:
                held, page.key, page.again = self.held.get(page.person), h["page"], h.get("again") is True
                if h.get("take") is True or (held and held.key == page.key):   # a tap, or the page that has it, back from a blink
                    self.held[page.person] = page
                    if h.get("take") is True: log(f"room {page.id} of {page.person}: they chose this device over their board")
            await self.serve(page)
        return ws

    async def board_socket(self, req):
        """A board dials wss://<relay>/board?key=<its device token>, the one URL its firmware is built with (it can't
        send a first message). A token Lotus ID refused, or couldn't answer about, gets the same answer for a while
        without asking again, since a board retries every 2 s."""
        auth = req.headers.get("Authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else req.query.get("key", "")
        if not token: return web.Response(status=403)
        h, now = hashlib.sha256(token.encode()).hexdigest(), time.time()
        until, status = self.refused.get(h, (0, 0))
        if now < until: return web.Response(status=status)
        who = await self.check(token, ("board",))
        if not who or who == UNSURE:
            if len(self.refused) > 10000: self.refused = {k: v for k, v in self.refused.items() if v[0] > now}
            self.refused[h] = (now + REFUSED_S, 403) if not who else (now + UNSURE_S, 503)
            return web.Response(status=self.refused[h][1])
        ws = await self.socket(req)
        await self.serve(Board(ws, who, token))
        return ws

    async def serve(self, page):
        """A page or board until it goes: its person's machine is found (or woken) beside this, and once that machine
        has taken it, its board protocol goes to the machine."""
        self.conns.add(page)
        page.joining = asyncio.ensure_future(self.join(page))
        check = asyncio.ensure_future(self.recheck(page))
        light = asyncio.ensure_future(self.light(page)) if page.board else None
        try:
            async for m in page.ws:
                mac = page.mac
                if m.type != WSMsgType.ERROR: page.heard = time.time()   # a heartbeat nobody answered comes as one
                if mac and mac.room is page and (m.type == WSMsgType.BINARY or m.type == WSMsgType.TEXT and not m.data.startswith("{")):
                    await forward(m, mac.ws)
                elif m.type == WSMsgType.TEXT and self.held.get(page.person) is page:
                    with contextlib.suppress(ValueError, AttributeError):
                        if json.loads(m.data).get("type") == "give": await self.free(page)
        except (ConnectionError, RuntimeError): pass
        finally:
            page.joining.cancel(); check.cancel(); self.conns.discard(page)
            if light: light.cancel()
            if self.held.get(page.person) is page: asyncio.ensure_future(self.grace(page))
            if page.board and page.seated: self.board_left[page.person] = time.time()
            mac = page.mac
            if mac and mac.room is page:
                mac.room = None
                await mac.send({"type": "close", "room": page.id})
                log(f"{'board' if page.board else 'room'} {page.id} of {page.person} closed")

    def board_here(self, person):
        """Their board is in a room, or left one less than BOARD_HOLD_S ago: a page stays out."""
        if any(m.room and m.room.board for m in self.macs.get(person, [])): return True
        return time.time() - self.board_left.get(person, 0) < BOARD_HOLD_S

    # A page they tapped "Use this device instead" on (docs/room.md, "A board") has the room until it gives it up ("give",
    # also sent as it ends), or TAKE_GRACE_S after its connection dropped. Their boards wait meanwhile, connected.

    def can_take(self, page):
        """For a page told a board has the room: a tap gets it, and whether their Lotus is a hosted one (its open sign-ins
        are on the account page)."""
        return {"take": True, "hosted": self.call_mac(page.person) is not None}

    async def free(self, page):
        """This page's hold on its person's room ends, if it has it: their waiting board is let in."""
        if page is None or self.held.get(page.person) is not page: return
        del self.held[page.person]
        log(f"room {page.id} of {page.person}: their board may have the room again")
        async with self.connected: self.connected.notify_all()

    def put_off(self, mac, woke=0.0):
        """The board in this machine's room leaves it and joins again: for a page, where it waits (park) or has it back, or as
        its Lotus went (board_waits). It isn't closed, which its firmware takes as "stop for good" (docs/room.md)."""
        b, mac.room = mac.room, None
        b.seated, b.joining = False, asyncio.ensure_future(self.join(b, woke))
        return b

    async def board_waits(self, mac):
        """This machine, or the Lotus on it, went away (a restart, an update) with a board in its room: the board stays
        connected and is let in again when one is back, with pages kept out as if it had just left. False: no board here."""
        if not (mac.room and mac.room.board): return False
        b = self.put_off(mac, time.time())   # as one just woken: asked again every LOTUS_AGAIN_S while Lotus starts
        self.board_left[b.person] = time.time()
        log(f"board {b.id} of {b.person} waits: its machine or Lotus went away")
        await b.waking()
        return True

    async def light(self, b):
        """A board that waits for its Lotus doesn't look as if it listened: its ring turns, then blinks red (TROUBLE_S)."""
        since = None
        while True:
            await asyncio.sleep(PARKED_S)
            if b.seated or b.parked: since = None; continue
            since = since or time.time()
            await say(b.ws, "led:work" if time.time() - since < TROUBLE_S else "led:trouble")

    async def grace(self, page):
        """Its connection went: it has TAKE_GRACE_S from when it was last heard (a lost network shows only at the next
        heartbeat) to come back by itself, as a new Page with the same key."""
        now = time.time()
        await asyncio.sleep((page.heard if page.seated else now) + TAKE_GRACE_S - now)
        await self.free(page)

    async def park(self, b):
        """A board stays connected and off while a page has its room. Its ring is steady amber (muted): it isn't listening,
        and nothing is wrong. Its mic goes nowhere: only the room's own device is passed on (serve)."""
        b.parked = True
        try:
            while b.person in self.held:
                await say(b.ws, "led:muted"); await self.tell(b.person)
                async with self.connected:
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(self.connected.wait_for(lambda: b.person not in self.held), PARKED_S)
        finally:
            b.parked = False; await self.tell(b.person)

    def waiting(self, person):
        """A board of theirs is parked and there."""
        return any(isinstance(c, Board) and c.person == person and c.parked and time.time() - c.heard < BOARD_LIVE_S for c in list(self.conns))

    async def tell(self, person):
        """The page that has the room hears when a board starts or stops waiting for it ("Give it back to the board")."""
        page = self.held.get(person)
        if page and page.seated and page.told != (waits := self.waiting(person)):
            page.told = waits; await page.send({"type": "board", "waiting": waits})

    async def join(self, page, woke=0.0):
        """Gets a page (or board) into its person's room: their newest Mac or machine, woken if none is connected, is
        asked to open. A board keeps trying for as long as it is connected; a page is told why not and retries itself.
        `woke`: when its machine was woken, or its Lotus went to start again."""
        again = BOARD_AGAIN_S[0]   # a refused board's next wait
        while True:
            held = self.held.get(page.person)
            if page.board and held:
                await self.park(page)
            elif held and held is not page and (page.again or self.waiting(page.person)):   # nobody tapped this one
                return await page.bye({"type": "busy", **page.board_has(**self.can_take(page), other=True)})
            elif not page.board and held is not page and self.board_here(page.person):
                log(f"room {page.id} of {page.person} kept out: their board is in a room, or left one under {BOARD_HOLD_S} s ago")
                return await page.bye({"type": "busy", **page.board_has(**self.can_take(page))})
            mac = self.mac_of(page.person)
            if mac is None:
                state = await self.wake(page.person, "board" if page.board else "room")
                if state in AWAKE and not woke:
                    woke = time.time(); await page.waking()
                # a board waits for its machine whatever the hook said; a page with nothing coming is told at once
                mac = await self.arrival(page.person, WAKE_S if state in AWAKE else WAKE_AGAIN_S if page.board else 0)
                if mac is None:
                    if page.board: continue   # a board turned off waits too, asking the hook every WAKE_AGAIN_S
                    return await page.bye({"type": "off" if state == "off" else "offline"})
            if page.board and page.person in self.held: continue   # tapped while its machine woke
            # The same board's newer socket (plugged in again, or a blink, while it waited; this one hasn't timed out) has the
            # room, not both: the second one let in would close the first, and a close stops a board for good.
            if page.board and any(isinstance(c, Board) and c.token == page.token and c.since > page.since for c in self.conns): return
            # Their board is out from here, not once the machine answers: it drops the board's room to open this one, so a
            # page that then goes, or is refused, would leave a board in a room nobody hears.
            for m, b in [(m, self.put_off(m)) for m in self.macs.get(page.person, []) if not page.board and m.room and m.room.board]:
                if m is not mac: await m.send({"type": "close", "room": b.id})
            page.mac, page.answer = mac, (asked := asyncio.get_running_loop().create_future())
            mac.pending[page.id] = page
            await mac.send({"type": "open", "room": page.id, "device": page.who.get("name", ""), "kind": page.who.get("kind"),
                            "board": page.board})
            try: answer = await asyncio.wait_for(asyncio.shield(page.answer), OPEN_S)
            except asyncio.TimeoutError: answer = {"type": "gone"}   # asked again; a dead socket goes with the heartbeat
            finally:
                if page.answer is asked: mac.pending.pop(page.id, None)   # not the next join's (put_off as this one was let in)
            t, reason = answer.get("type"), answer.get("reason", "")
            if t == "accept": return
            if t == "gone": continue
            if reason == "lotus" and woke and time.time() - woke < WAKE_S:   # just woken: Lotus is still starting
                await asyncio.sleep(LOTUS_AGAIN_S); continue
            log(f"{'board' if page.board else 'room'} {page.id} of {page.person} refused by its machine ({str(reason or 'no reason')[:40]!r})")
            if not page.board and reason == "board":   # one dialled straight into the Mac (as in mac_says, "end")
                await self.free(page); return await page.bye({"type": "busy", **page.board_has(take=False)})
            if not page.board: return await page.bye({"type": "busy", "reason": reason})
            await asyncio.sleep(again); again = min(again * 2, BOARD_AGAIN_S[1])


    # Calls (docs/room.md, "The wire") -------------------------------------------------------------------------------

    async def call(self, req):
        """/call/<person>/<path>?bot=<intent>&k=<k>&t=<t>[&role=]: a call bot's page (served here, so it never waits on a
        wake), or its realtime or page socket, carried to the person's call server through a leg their machine dials in
        on /chan. The ticket comes first: no secret, or a wrong t, is 403 and nothing else happens. No URL, k or t is
        ever logged."""
        person, path, q = req.match_info["person"], req.match_info["path"], req.query
        t, bot = q.get("t", ""), q.get("bot", "")
        if not self.wake_secret or not bot or not hmac.compare_digest(t.encode(), call_ticket(self.wake_secret, person, bot).encode()):
            log("call: refused a bad ticket")
            return web.Response(status=403)
        if path == "page":
            self.page = self.page or call_page()
            if not self.page: return web.Response(status=404)
            return web.Response(text=self.page, content_type="text/html", headers={"Cache-Control": "no-store"})
        if path not in CALL_PATHS: return web.Response(status=404)
        ws = await self.socket(req, max_msg=CALL_MAX_MSG)
        c = Chan(person, path, ws)
        query = urlencode([(k, v) for k, v in q.items() if k != "t"])
        find = asyncio.ensure_future(self.call_leg(c, query))
        try:
            async for m in ws:
                if m.type not in (WSMsgType.TEXT, WSMsgType.BINARY): continue
                if c.leg: await forward(m, c.leg)
                else: c.hold(m)
        except (ConnectionError, RuntimeError): pass
        finally:
            find.cancel(); c.fail()
            self.chans.pop(c.id, None)
            leg = c.came.result()
            if leg is not None: await leg.close()
        return ws

    async def call_leg(self, c, query):
        """Finds (or wakes) the person's machine and asks its bridge to dial a leg for c; closes c if none comes."""
        mac = self.call_mac(c.person)
        if mac is None:
            state = await self.wake(c.person, "call")
            mac = await self.arrival(c.person, WAKE_S, self.call_mac) if state in AWAKE else None
            if mac is None:
                log(f"call {c.path} of {c.person}: no machine ({state})")
                return await c.ws.close()
        c.mac, self.chans[c.id] = mac, c
        await mac.send({"type": "call", "chan": c.id, "path": c.path, "query": query})
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(c.came), OPEN_S)
        self.chans.pop(c.id, None)
        c.fail()
        if c.came.result() is None:
            log(f"call {c.path} of {c.person}: no leg")
            await c.ws.close()

    async def chan_socket(self, req):
        """A machine's leg for a call socket: its first message is {"type": "hello", "token", "chan"}. Only the machine
        that was asked to open the chan may take it (its token, compared here: the chan id went only to that machine's
        checked socket, so Lotus ID needn't be asked again), once; anything else is closed (4403) without a word, since
        the bridge passes whatever comes down a leg straight to its call server."""
        ws, msg = await self.first(req, MAC_HEARTBEAT_S, CALL_MAX_MSG)
        cid, token = msg.get("chan"), msg.get("token")
        c = self.chans.get(cid) if isinstance(cid, str) else None
        if c is None or c.came.done() or not c.mac or not isinstance(token, str) or \
                not hmac.compare_digest(token.encode(), (c.mac.token or "").encode()):
            await ws.close(code=4403); return ws
        self.chans.pop(c.id, None)
        c.came.set_result(ws)
        log(f"call {c.path} of {c.person}: leg open")
        try:
            while c.held:   # what the call socket sent meanwhile, in order; then straight through
                m = c.held.popleft(); c.size -= len(m.data); await forward(m, ws)
            c.leg = ws
            async for m in ws:
                if m.type in (WSMsgType.TEXT, WSMsgType.BINARY): await forward(m, c.ws)
        except (ConnectionError, RuntimeError): pass
        finally:
            await c.ws.close()
            log(f"call {c.path} of {c.person}: leg closed")
        return ws


def main():
    port = int(os.environ.get("PORT", 8080))
    relay = Relay()
    if not relay.tokens.url and not relay.tokens.dev: log("no LOTUS_ID_URL and no RELAY_DEV_TOKENS: every token is refused")
    if relay.wake_url: log("waking cloud machines through RELAY_WAKE_URL")
    web.run_app(relay.app(), port=port, print=lambda *_: log(f"relay on port {port}"), access_log=None)


if __name__ == "__main__":
    main()
