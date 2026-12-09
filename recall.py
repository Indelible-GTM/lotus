"""Recall.ai meeting bots: Lotus's notetaker on online calls (a Recall workspace, us-west-2 by default). The first step of the
hand-off where Lotus leaves the board for a call; for now the bot only records, and the transcript comes back here.

Two ways a bot gets to a call:
  - by hand: a meeting link pasted on LotusOS's Calls page (dashboard.py), or `python3 recall.py join <url> [--at ISO]`.
    The intent is written to logs/recall/bots.json before Recall is asked, and the bot's id after, so a crash in between
    leaves a record to reconcile (by the bot's metadata), never a second bot.
  - from a calendar (Recall Calendar V2, Google): Recall syncs the connected calendars and sends calendar.sync_events;
    the worker lists what changed and schedules a bot for every call on them (wanted(): an event calls.py would call a
    call, a timed one with a Meet, Zoom or Teams link, not declined, not somewhere physical, that hasn't started),
    like Fireflies but as Lotus. "#nolotus" in the title or description keeps it out. The same meeting on several
    partners' calendars gets one bot (the deduplication key is the start and the link). Each bot's metadata carries
    its calendar event, so a call can later get its own session or feed the room's.

Recall reaches Lotus at PUBLIC_API_BASE_URL (on Fly, the board's public service, board.py, port 7860):
  POST /recall/webhook            every dashboard webhook (bot.*, recording.*, transcript.*, calendar.*). It is verified
                                  (the workspace verification secret, on the raw body), written to logs/recall/inbox/ under
                                  its webhook id (a redelivery is the same file: idempotent), and answered 200 at once.
  GET  /recall/calendar/callback  Google's OAuth redirect for Calendar V2 setup: state and one of code, error or
                                  recall_calendar_setup_probe go on to Recall's regional callback, and nothing else.

`python3 recall.py work` (machine/start.sh keeps it running) takes the inbox in order:
  bot.*            the bot's status on its record (bots.json), the source of truth for "joining", "in the waiting room",
                   "recording", "done", "fatal <sub_code>"
  recording.done   asks for the transcript: Recall.ai's own post-meeting transcription (recallai_async, separate streams
                   per participant when the platform has them), billed by Recall; no other provider or key
  transcript.done  downloads it to logs/recall/transcripts/<bot id>.json and a readable .txt beside it (who: what)
  *.failed         the reason on the record
  calendar.*       the sync above, and the calendar's status (logs/recall/calendars.json)

Needs RECALL_REGION (us-west-2), RECALL_API_KEY, RECALL_WEBHOOK_VERIFICATION_SECRET and PUBLIC_API_BASE_URL (Doppler
firm on the mini, Fly secrets on Fly). Without the secret the routes aren't mounted and Lotus runs as before. Keys,
secrets, signatures and transcripts are never logged: only webhook ids, event types and outcomes.
"""
import asyncio, base64, contextlib, datetime, fcntl, hashlib, hmac, json, os, random, re, sys, time, urllib.error, urllib.parse, \
    urllib.request, uuid
import calls, team

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.environ.get("LOTUS_RECALL_DIR") or os.path.join(HERE, "logs", "recall")
BOT_NAME = team.BOT_NAME
CHAT = f"Lotus, {team.COMPANY}'s assistant, is recording this call to take notes."
OPT_OUT = re.compile(r"#no(?:lotus|jarvis)\b", re.I)   # in an event's title or description: no bot (#nojarvis from before the rename too)
INTENT_KEYS = ("lotus_intent", "jarvis_intent")   # a bot's metadata key for its intent; jarvis_intent on bots scheduled before the rename


def intent_of(meta): return next((meta[k] for k in INTENT_KEYS if meta.get(k)), None)
JOIN_EARLY_S = 60                       # a calendar bot joins this long before the start (a waiting room takes a moment)
SAME_INTENT_S = 10 * 60                 # the same link asked for again within this of the same time is the same bot
TOLERANCE_S = 5 * 60                    # a webhook signed further from now than this is refused (a replay)
ATTEMPTS = 6                            # tries for a request Recall turned away (429, 503, 507)
RECONCILE_S = 10 * 60                   # a Create Bot with no answer is called failed only after this, if no bot has its metadata
WORK_FAILS = 5                          # an inbox event that fails this many times is set aside in inbox/failed/
# The webhook endpoint's subscription: the bot's lifecycle, the recording and transcript, and the calendars.
EVENTS = ["bot.joining_call", "bot.in_waiting_room", "bot.in_call_not_recording", "bot.recording_permission_allowed",
          "bot.recording_permission_denied", "bot.in_call_recording", "bot.call_ended", "bot.done", "bot.fatal",
          "recording.done", "recording.failed", "transcript.done", "transcript.failed",
          "calendar.update", "calendar.sync_events"]
# Links Recall's bots can join (Zoom, Meet, Teams, Webex, GoTo). Anything else is refused before Recall is asked.
MEETING = re.compile(r"^https://([\w-]+\.)*(zoom\.us|zoomgov\.com|meet\.google\.com|teams\.microsoft\.com|teams\.live\.com|"
                     r"([\w-]+\.)?webex\.com|gotomeeting\.com|meet\.goto\.com|app\.gotomeeting\.com)/\S+$", re.I)


class Config:
    """The Recall settings, read once from the environment (or given, in tests)."""
    NAMES = ("RECALL_REGION", "RECALL_API_KEY", "RECALL_WEBHOOK_VERIFICATION_SECRET", "PUBLIC_API_BASE_URL")

    def __init__(self, region, api_key, secret, public_url):
        self.region, self.api_key, self.secret, self.public_url = region, api_key, secret, (public_url or "").rstrip("/")
        self.base = f"https://{region}.recall.ai"

    @classmethod
    def from_env(cls, env=None, need=NAMES):
        """RECALL_REGION defaults to us-west-2, and on Fly PUBLIC_API_BASE_URL to the app's
        own https://<app>.fly.dev; the key and the secret have no default."""
        env = dict(os.environ if env is None else env)
        env.setdefault("RECALL_REGION", "us-west-2")
        if not env.get("PUBLIC_API_BASE_URL") and env.get("FLY_APP_NAME"): env["PUBLIC_API_BASE_URL"] = f"https://{env['FLY_APP_NAME']}.fly.dev"
        miss = [n for n in need if not env.get(n)]
        if miss: raise SystemExit(f"recall: missing {', '.join(miss)} (lotus.env on a Mac, Fly secrets on Fly)")
        return cls(env["RECALL_REGION"], env.get("RECALL_API_KEY"), env.get("RECALL_WEBHOOK_VERIFICATION_SECRET"),
                   env.get("PUBLIC_API_BASE_URL"))

    @property
    def webhook_url(self): return self.public_url + "/recall/webhook"

    @property
    def callback_url(self): return self.public_url + "/recall/calendar/callback"


def log(msg): print(f"{datetime.datetime.now():%H:%M:%S} recall: {msg}", flush=True)


def now_utc(): return datetime.datetime.now(datetime.timezone.utc)


def iso(t): return t.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def parse_time(s):
    t = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    return t if t.tzinfo else t.astimezone()   # a time without an offset is local


# ---- verifying what Recall sends -----------------------------------------------------------------------------------

def verify(secret, headers, body, now=None):
    """True if `body` (the raw bytes, exactly as received) was signed by Recall with `secret` (whsec_...). Takes the
    webhook-* headers (the workspace verification secret) or svix-* (a legacy endpoint secret); during a secret
    rotation several v1 signatures come space-separated and any one may match."""
    h = {k.lower(): v for k, v in headers.items()}
    mid, ts, sigs = (h.get("webhook-id") or h.get("svix-id"), h.get("webhook-timestamp") or h.get("svix-timestamp"),
                     h.get("webhook-signature") or h.get("svix-signature"))
    if not (secret and secret.startswith("whsec_") and mid and ts and sigs): return False
    try:
        if abs((time.time() if now is None else now) - int(ts)) > TOLERANCE_S: return False
        key = base64.b64decode(secret[len("whsec_"):])
    except ValueError: return False
    want = hmac.new(key, f"{mid}.{ts}.".encode() + (body or b""), hashlib.sha256).digest()
    for s in sigs.split():
        ver, _, sig = s.partition(",")
        try:
            if ver == "v1" and hmac.compare_digest(base64.b64decode(sig), want): return True
        except ValueError: continue
    return False


def sign(secret, mid, ts, body):
    """A webhook-signature value for `body`, as Recall makes it (for the tests and the smoke run)."""
    key = base64.b64decode(secret[len("whsec_"):])
    return "v1," + base64.b64encode(hmac.new(key, f"{mid}.{ts}.".encode() + body, hashlib.sha256).digest()).decode()


# ---- the Recall API -------------------------------------------------------------------------------------------------

class RecallError(Exception):
    """Recall answered, and said no (a 4xx, or a 5xx after the retries)."""
    def __init__(self, status, body):
        self.status, self.body = status, body
        super().__init__(f"Recall {status}: {json.dumps(body)[:300] if not isinstance(body, str) else body[:300]}")


class Ambiguous(Exception):
    """The request may or may not have reached Recall (a timeout, a dropped connection)."""


def _fetch(req, timeout=30):
    """urlopen, as (status, headers, body bytes) for any HTTP status."""
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r: return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e: return e.code, dict(e.headers or {}), e.read()


class Recall:
    def __init__(self, cfg, fetch=_fetch, sleep=time.sleep):
        self.cfg, self.fetch, self.sleep = cfg, fetch, sleep

    def request(self, method, path, body=None, safe=None):
        """One API call, waiting out 429 (Retry-After), 503 and 507 with jitter. A connection error is retried only for
        a `safe` request (reads, and writes Recall dedupes itself); otherwise it raises Ambiguous for the caller to
        reconcile. Returns the parsed JSON (None for an empty body)."""
        safe = method in ("GET", "DELETE") if safe is None else safe
        url = path if path.startswith("https://") else self.cfg.base + path
        if not url.startswith(self.cfg.base + "/"): raise ValueError("a Recall URL outside the region")   # pagination links
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(1, ATTEMPTS + 1):
            req = urllib.request.Request(url, data=data, method=method, headers={
                "Authorization": f"Token {self.cfg.api_key}", "Accept": "application/json",
                **({"Content-Type": "application/json"} if data is not None else {})})
            try: status, headers, raw = self.fetch(req)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                if not safe or attempt == ATTEMPTS: raise Ambiguous(f"{method} {path}: {type(e).__name__}") from None
                self.sleep(min(30, 2 ** attempt) + random.random()); continue
            wait = None
            if status == 429:
                try: wait = float({k.lower(): v for k, v in headers.items()}.get("retry-after", 5))
                except ValueError: wait = 5.0
            elif status == 503: wait = 10
            elif status == 507: wait = 30   # the ad-hoc bot pool is drained for now
            elif status == 409: wait = 2 ** attempt   # a parallel change to the same calendar event (scheduling guide)
            if wait is not None and attempt < ATTEMPTS:
                log(f"{method} {urllib.parse.urlsplit(url).path} got {status}; again in {wait:.0f}s")
                self.sleep(wait + random.uniform(0, 5)); continue
            try: out = json.loads(raw) if raw else None
            except ValueError: out = raw.decode("utf-8", "replace")
            if status >= 300: raise RecallError(status, out)
            return out
        raise RecallError(status, "retries exhausted")

    # bots
    def create_bot(self, body): return self.request("POST", "/api/v1/bot/", body, safe=False)
    def bot(self, bot_id): return self.request("GET", f"/api/v1/bot/{bot_id}/")
    def bots_for_intent(self, intent):
        for key in INTENT_KEYS:   # a bot scheduled before the rename (Dec 2026) carries jarvis_intent: found, not scheduled twice
            found = (self.request("GET", "/api/v1/bot/?" + urllib.parse.urlencode({f"metadata__{key}": intent})) or {}).get("results", [])
            if found: return found
        return []

    # recordings and transcripts
    def create_transcript(self, recording_id):
        return self.request("POST", f"/api/v1/recording/{recording_id}/create_transcript/", {
            "provider": {"recallai_async": {"language_code": "auto"}},
            "diarization": {"use_separate_streams_when_available": True}}, safe=False)
    def transcript(self, transcript_id): return self.request("GET", f"/api/v1/transcript/{transcript_id}/")
    def audio_separate(self, recording_id):
        """A recording's per-participant audio (voice_config): {results: [{status {code}, data {download_url}}]}, each
        download_url a JSON list of parts (https://docs.recall.ai/reference/audio_separate_list)."""
        return self.request("GET", "/api/v1/audio_separate/?" + urllib.parse.urlencode({"recording_id": recording_id}))
    def delete_media(self, bot_id):
        """Everything a bot recorded, gone from Recall for good (https://docs.recall.ai/reference/bot_delete_media_create)."""
        return self.request("POST", f"/api/v1/bot/{bot_id}/delete_media/", {}, safe=True)

    def download(self, url):
        """A media download URL (a presigned link, not the API: no key goes with it)."""
        status, _, raw = self.fetch(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=120)
        if status >= 300: raise RecallError(status, "download failed")
        return json.loads(raw)

    # calendars (V2)
    def calendar(self, calendar_id): return self.request("GET", f"/api/v2/calendars/{calendar_id}/")

    def calendars(self):
        """Every Calendar V2 in the workspace, following `next`."""
        page = self.request("GET", "/api/v2/calendars/")
        while page:
            yield from page.get("results", [])
            page = self.request("GET", page["next"]) if page.get("next") else None

    def create_calendar(self, body): return self.request("POST", "/api/v2/calendars/", body, safe=False)

    def calendar_events(self, calendar_id, since):
        """Every event on the calendar updated at or after `since`, following `next` as given."""
        page = self.request("GET", "/api/v2/calendar-events/?" + urllib.parse.urlencode(
            {"calendar_id": calendar_id, "updated_at__gte": since}))
        while page:
            yield from page.get("results", [])
            page = self.request("GET", page["next"]) if page.get("next") else None

    def schedule(self, event_id, dedup, bot_config):
        # Recall dedupes on the event and deduplication_key, so a repeat after a dropped connection is safe.
        return self.request("POST", f"/api/v2/calendar-events/{event_id}/bot/",
                            {"deduplication_key": dedup, "bot_config": bot_config}, safe=True)

    def unschedule(self, event_id): return self.request("DELETE", f"/api/v2/calendar-events/{event_id}/bot/")

    # a bot's own actions
    def delete_bot(self, bot_id): return self.request("DELETE", f"/api/v1/bot/{bot_id}/")   # only before it joins
    def leave(self, bot_id): return self.request("POST", f"/api/v1/bot/{bot_id}/leave_call/", {}, safe=True)

    def chat(self, bot_id, text):
        """A message to everyone in the call's chat (Zoom, Meet, Teams, Webex), if the meeting lets a bot write there."""
        return self.request("POST", f"/api/v1/bot/{bot_id}/send_chat_message/", {"to": "everyone", "message": text}, safe=False)

    def screen(self, bot_id, url=None):
        """The bot's screen share: a web page (url), or off (None)."""
        if url: return self.request("POST", f"/api/v1/bot/{bot_id}/output_media/",
                                    {"screenshare": {"kind": "webpage", "config": {"url": url}}}, safe=False)
        return self.request("DELETE", f"/api/v1/bot/{bot_id}/output_media/", {"screenshare": True}, safe=True)


# ---- what Lotus keeps (logs/recall/) -------------------------------------------------------------------------------

class Store:
    """bots.json: {intent id: record}, one record per bot Lotus asked for or Recall scheduled from a calendar. Read and
    written under a lock (the dashboard, the CLI and the worker share it), replaced atomically."""
    def __init__(self, d=None):
        self.dir = d or DIR
        for sub in ("inbox", "inbox/done", "inbox/failed", "transcripts"): os.makedirs(os.path.join(self.dir, sub), exist_ok=True)
        self.path = os.path.join(self.dir, "bots.json")

    @contextlib.contextmanager
    def edit(self, name="bots.json"):
        """The file's dict, written back when the block ends without an error."""
        p = os.path.join(self.dir, name)
        with open(p + ".lock", "a") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            try:
                with open(p) as f: data = json.load(f)
            except (OSError, ValueError): data = {}
            yield data
            with open(p + ".tmp", "w") as f: json.dump(data, f, indent=1)
            os.replace(p + ".tmp", p)

    def all(self, name="bots.json"):
        try:
            with open(os.path.join(self.dir, name)) as f: return json.load(f)
        except (OSError, ValueError): return {}

    def by_bot(self, data, bot_id):
        return next((k for k, r in data.items() if r.get("bot_id") == bot_id), None)

    def inbox(self, mid, raw):
        """A verified webhook into the inbox under its id: a redelivery finds the file there (or done) and is dropped."""
        name = re.sub(r"[^\w.-]", "_", mid)[:120] + ".json"
        p = os.path.join(self.dir, "inbox", name)
        if os.path.exists(p) or os.path.exists(os.path.join(self.dir, "inbox", "done", name)): return False
        with open(p + ".tmp", "wb") as f: f.write(raw)
        os.replace(p + ".tmp", p)
        return True


def record(r, status, at=None, **more):
    """Note a status on a bot's record."""
    r.update(more); r["status"] = status; r["updated"] = at or iso(now_utc())
    r.setdefault("history", []).append([r["updated"], status])


# ---- sending a bot --------------------------------------------------------------------------------------------------

def live_on():
    """RECALL_LIVE=1: calendar bots are Lotus itself in the call (call.py), not only a notetaker. Off by default; a bot
    sent by hand can be live either way (`recall.py join <url> --live`)."""
    return os.environ.get("RECALL_LIVE") == "1"


def live_token(intent, key=None, page=False):
    """The secret in a live bot's URLs (call.py's realtime socket, its page, the page's voice socket): the realtime
    events aren't signed like webhooks, so without it anyone with the URL could put words in a partner's mouth. An HMAC
    of the intent under LOTUS_CALL_KEY (else the webhook secret), so nothing has to be stored per bot. `key`: a hosted
    person's call key, as Lotus ID computes it for their machine. `page`: the page's and its voice socket's, which can't
    send call.py a line."""
    key = key or os.environ.get("LOTUS_CALL_KEY") or os.environ.get("RECALL_WEBHOOK_VERIFICATION_SECRET") or ""
    if not key: raise SystemExit("recall: a live bot needs LOTUS_CALL_KEY or RECALL_WEBHOOK_VERIFICATION_SECRET")
    return hmac.new(key.encode(), (("call-page:" if page else "call:") + intent).encode(), hashlib.sha256).hexdigest()[:32]


# What a live bot's realtime socket carries: transcript lines (partial ones too: words said over Lotus stop it) and who is talking, joining or presenting. Not the
# audio: that has a socket of its own (AUDIO_EVENTS), so it never delays the lines turn-taking times on.
LIVE_EVENTS = ["transcript.data", "transcript.partial_data", "participant_events.join", "participant_events.leave", "participant_events.update",
               "participant_events.speech_on", "participant_events.speech_off",
               "participant_events.screenshare_on", "participant_events.screenshare_off"]
# Each participant's video, so Lotus can see a screen someone shares (call.ScreenFeed decodes shares only), on a socket
# of its own (call.py's /video): camera frames mustn't delay the lines and speech markers turn-taking times on.
VIDEO_EVENTS = ["video_separate_h264.data"]
# Each participant's audio (16 kHz mono PCM, a 0.2 s piece five times a second while their mic is on; the Dec 1 spike),
# on a third socket (call.py's /audio): each line is voiceprint-checked against the voices that may be at that
# participant's mic, so a second person speaking through it isn't taken for them (call.VoiceCheck).
AUDIO_EVENTS = ["audio_separate_raw.data"]
# What Lotus tells the people on a call about its notes, in the call's chat and aloud: every word of it is here. The
# product owner approves them: ask before changing one. Aloud it never says its own name: heard back through a laptop, that would bring it back.
JOINED_CHAT = ('Lotus, {whose} assistant, is in this call and takes notes. Anyone can stop it by saying "Lotus, off the record". '
               "Saying its name starts it again.")
OFF_CHAT = "Lotus has stopped taking notes, and keeps nothing until it starts again. Saying its name starts it."
BACK_CHAT = 'Lotus is taking notes again. Anyone can stop it by saying "Lotus, off the record".'
OFF_SAID = "Okay, I've stopped taking notes{time}. Say my name to bring me back{sooner}."
BACK_SAID = "I'm back, and taking notes again."


def joined_chat(name):
    """The message a live bot posts as it joins, for `name`'s Lotus (a person's, a company's, or nobody's known)."""
    return JOINED_CHAT.format(whose=f"{name}'s" if name else "an")


def live_config(cfg, intent, root=None, q=None, pq=None):
    """What makes a bot Lotus itself (call.py): its camera is call.py's page, which plays Lotus's voice, and the
    transcript streams to call.py as it's spoken (Recall's low-latency mode: a line ~0.7 s after the speaker stops,
    logs/eval/recall-spike-20261201). A web_4_core bot (+$0.10/h) runs the page; the transcript is $0.15/h.
    `root`, `q` and `pq`: where call.py's routes are, the query that opens them, and the page's; by default this install's own public
    /call with the bot's token (a hosted Lotus's bots go through the relay instead, docs/managed.md)."""
    root = root or cfg.public_url + "/call"
    q = q or urllib.parse.urlencode({"bot": intent, "k": live_token(intent)})
    pq = pq or urllib.parse.urlencode({"bot": intent, "k": live_token(intent, page=True)})
    wss = root.replace("https://", "wss://", 1)
    return {"variant": {"google_meet": "web_4_core", "zoom": "web_4_core", "microsoft_teams": "web_4_core", "webex": "web_4_core"},
            "output_media": {"camera": {"kind": "webpage", "config": {"url": f"{root}/page?{pq}&role=camera"}}},
            "recording_config": {
                "audio_separate_raw": {},
                # per-participant video (H264, a share up to ~1280 px): Recall needs the gallery layout for it
                "video_mixed_layout": "gallery_view_v2", "video_separate_h264": {},
                "transcript": {"provider": {"recallai_streaming": {"mode": "prioritize_low_latency", "language_code": "en"}}},
                "realtime_endpoints": [{"type": "websocket", "url": wss + f"/rt?{q}", "events": LIVE_EVENTS},
                                       {"type": "websocket", "url": wss + f"/video?{q}", "events": VIDEO_EVENTS},
                                       {"type": "websocket", "url": wss + f"/audio?{q}", "events": AUDIO_EVENTS}]}}


# What a hosted bot keeps at Recall for its person's voiceprint (lotusid/callvoice.py), only when their voice terms say
# so: each participant's audio as MP3s (Zoom, Meet, Teams; the 16 loudest) and who spoke when, no mixed video, for
# VOICE_HOURS at most; Lotus ID deletes it as soon as it is used. Recall charges nothing more for it (features are in the
# bot's hourly price, and storage is free for 168 h). https://docs.recall.ai/docs/how-to-get-separate-audio-per-participant-async,
# /docs/speaker-timeline, /docs/storage-and-playback
VOICE_HOURS = 72


def voice_config(hours=VOICE_HOURS):
    return {"audio_separate_mp3": {}, "participant_events": {}, "video_mixed_mp4": None,
            "retention": {"type": "timed", "hours": hours}}


def bot_config(meeting_url, join_at, intent, source, live=False, cfg=None, root=None, q=None, pq=None, chat=None, meta=None):
    """The Create Bot body (also the calendar bot_config, where Recall fills meeting_url and join_at from the event
    unless given). A notetaker's transcript is asked for after recording.done, so no transcript provider here; a live
    bot (live_config) streams its own, which is then the one kept. root, q, pq: live_config's (a hosted Lotus's relay
    address); chat: the join message instead of this install's; meta: more metadata."""
    body = {"meeting_url": meeting_url, "join_at": iso(join_at), "bot_name": BOT_NAME,
            "metadata": {"lotus_intent": intent, "source": source, **({"live": "1"} if live else {}), **(meta or {})},
            "chat": {"on_bot_join": {"send_to": "everyone", "message": chat or (joined_chat(team.COMPANY) if live else CHAT), "pin": False}}}
    if live: body.update(live_config(cfg or (None if root else Config.from_env(need=("PUBLIC_API_BASE_URL",))), intent, root, q, pq))
    return body


def join(client, store, meeting_url, join_at=None, source="dashboard", by=None, live=False):
    """Send a bot to `meeting_url` at `join_at` (now if None): the intent first, then Recall, then the bot's id. Returns
    the record. The same link for about the same time again (a double click) returns the existing record."""
    url = (meeting_url or "").strip()
    if not MEETING.match(url): raise ValueError("not a Zoom, Meet, Teams, Webex or GoTo meeting link")
    at = join_at or now_utc()
    with store.edit() as data:
        for k, r in data.items():
            if r.get("meeting_url") == url and r.get("state") != "failed" and \
                    abs((parse_time(r["join_at"]) - at).total_seconds()) < SAME_INTENT_S:
                return dict(r, id=k, repeat=True)
        intent = uuid.uuid4().hex[:12]
        data[intent] = r = {"meeting_url": url, "join_at": iso(at), "source": source, "by": by, "state": "intent",
                            "created": iso(now_utc()), **({"live": True} if live else {})}
        record(r, "asked")
    try:
        bot = client.create_bot(bot_config(url, at, intent, source, live, getattr(client, "cfg", None)))
        upd = {"state": "created", "bot_id": bot["id"]}
        log(f"bot {bot['id']} created for intent {intent} ({source})")
    except RecallError as e:
        upd = {"state": "failed", "error": str(e)[:300]}
        log(f"intent {intent}: Recall refused the bot ({e.status})")
    except Ambiguous as e:
        upd = {"state": "unknown", "error": str(e)}   # reconcile() looks for it by metadata
        log(f"intent {intent}: no answer from Recall; will reconcile")
    with store.edit() as data:
        r = data[intent]; r.update(upd)
        record(r, "scheduled" if upd["state"] == "created" else upd["state"])
        return dict(r, id=intent)


def reconcile(client, store):
    """Intents whose Create Bot got no answer: find the bot by its metadata, or mark the intent failed (it never reached
    Recall). Never re-sends: a second Create Bot could put two bots in the call."""
    for intent, r in store.all().items():
        if r.get("state") != "unknown": continue
        age = (now_utc() - parse_time(r.get("updated") or r["created"])).total_seconds()
        try: found = client.bots_for_intent(intent)
        except (RecallError, Ambiguous) as e: log(f"reconcile {intent}: {e}"); continue
        with store.edit() as data:
            r = data[intent]
            if found: r.update(state="created", bot_id=found[0]["id"]); record(r, "scheduled")
            elif age >= RECONCILE_S: r.update(state="failed", error="Recall never got the request; send it again"); record(r, "failed")


# ---- the calendar ---------------------------------------------------------------------------------------------------

def wanted(ev, now=None):
    """Whether a Calendar V2 event gets a bot: not deleted, has a meeting link, hasn't started, is a call by calls.py's
    rule (for a Google event: timed, not declined by the calendar's owner, not at a physical address), and doesn't say
    #nolotus."""
    now = now or now_utc()
    if ev.get("is_deleted") or not ev.get("meeting_url"): return False
    try:
        if parse_time(ev["start_time"]) <= now: return False
    except (KeyError, ValueError): return False
    raw = ev.get("raw") or {}
    if "start" in raw and not calls.is_call(raw): return False   # a Google event; Outlook's raw is shaped differently
    text = " ".join(str(raw.get(k) or "") for k in ("summary", "description", "subject"))   # Google; Outlook's subject
    body = raw.get("body") or {}
    if isinstance(body, dict): text += " " + str(body.get("content") or "")
    return not OPT_OUT.search(text)


def sync(client, store, calendar_id, since, now=None):
    """calendar.sync_events: what changed since `since`, scheduled or unscheduled by wanted(). Returns
    (scheduled, unscheduled) event ids."""
    now = now or now_utc()
    done, gone = [], []
    for ev in client.calendar_events(calendar_id, since):
        try: _sync_one(client, store, calendar_id, ev, now, done, gone)
        except (RecallError, Ambiguous, KeyError, ValueError) as e:   # one refused event mustn't stop the rest
            log(f"calendar event {ev.get('id', '?')}: {str(e)[:200]}")
    log(f"calendar sync: {len(done)} scheduled, {len(gone)} unscheduled")
    return done, gone


def _sync_one(client, store, calendar_id, ev, now, done, gone):
    """One changed event: schedule its bot, or unschedule one it no longer wants before it starts."""
    want, has = wanted(ev, now), bool(ev.get("bots"))
    if want:
        start = parse_time(ev["start_time"])
        intent = "cal-" + ev["id"][:12]
        cfg = bot_config(ev["meeting_url"], max(now, start - datetime.timedelta(seconds=JOIN_EARLY_S)), intent, "calendar",
                         live_on(), getattr(client, "cfg", None))
        cfg["metadata"].update(calendar_event=ev["id"], calendar=calendar_id)
        out = client.schedule(ev["id"], f"{ev['start_time']}-{ev['meeting_url']}", cfg)
        bots = (out or {}).get("bots") or []
        with store.edit() as data:
            r = data.setdefault(intent, {"source": "calendar", "created": iso(now_utc()), "state": "created"})
            raw = ev.get("raw") or {}
            r.update(meeting_url=ev["meeting_url"], join_at=cfg["join_at"], calendar_event=ev["id"],
                     title=raw.get("summary") or raw.get("subject"),
                     # who's invited (Google's attendees, Outlook's): call.py counts a partner only if they're on it
                     invited=sorted({(a.get("email") or (a.get("emailAddress") or {}).get("address") or "").lower()
                                     for a in raw.get("attendees") or [] if isinstance(a, dict)} - {""}))
            if bots: r["bot_id"] = bots[-1].get("bot_id") or bots[-1].get("id")
            record(r, "scheduled")
        done.append(ev["id"])
    elif has and not ev.get("is_deleted") and parse_time(ev["start_time"]) > now:   # never pull a bot out of a call under way
        client.unschedule(ev["id"])   # #nolotus added, declined or moved somewhere physical since (deleted events Recall unschedules itself)
        with store.edit() as data:
            r = data.get("cal-" + ev["id"][:12])
            if r: record(r, "unscheduled")
        gone.append(ev["id"])


# ---- the worker -----------------------------------------------------------------------------------------------------

def readable(transcript):
    """The downloaded transcript (a list of {participant, words}) as lines of "Name: what they said"."""
    out = []
    for part in transcript or []:
        who = (part.get("participant") or {}).get("name") or "Someone"
        text = " ".join(w.get("text", "") for w in part.get("words") or []).strip()
        if text: out.append(f"{who}: {text}")
    return "\n".join(out) + "\n"


def off_record(store, bot_id, meta):
    """Whether part of a bot's call was off the record (calls.off_record): then nothing of Recall's is kept here, and a
    transcript already saved goes."""
    with store.edit() as data:
        r = data.get(store.by_bot(data, bot_id) or intent_of(meta)) or {}
        if not r.get("off_record"): return False
        r.pop("transcript", None)
    for ext in (".json", ".txt"):
        with contextlib.suppress(FileNotFoundError): os.remove(saved(store, bot_id) + ext)
    return True


def saved(store, bot_id): return os.path.join(store.dir, "transcripts", re.sub(r"[^\w-]", "_", bot_id))


def process(client, store, ev):
    """One verified webhook payload."""
    kind, d = ev.get("event", ""), ev.get("data") or {}
    bot_id = (d.get("bot") or {}).get("id")
    meta = (d.get("bot") or {}).get("metadata") or {}
    status = (d.get("data") or {})
    if meta.get("hosted"):   # a hosted Lotus's bot in the same Recall workspace: its owner's Lotus ID follows it, not this
        log(f"ignored {kind} for a hosted bot"); return
    if kind.startswith("bot."):
        with store.edit() as data:
            k = store.by_bot(data, bot_id) or intent_of(meta) or bot_id
            r = data.setdefault(k, {"source": meta.get("source", "recall"),
                                    "state": "created", "created": iso(now_utc())})
            r["bot_id"] = bot_id
            sub = status.get("sub_code")
            record(r, kind[4:] + (f" ({sub})" if sub else ""), at=status.get("updated_at"))
    elif kind == "recording.done" and meta.get("live"):   # a live bot streamed its transcript: that one is kept, no second
        with store.edit() as data:                          # (two per bot overwrote each other in the spike)
            k = store.by_bot(data, bot_id) or intent_of(meta) or bot_id
            r = data.setdefault(k, {"bot_id": bot_id, "state": "created", "source": meta.get("source", "recall")})
            r.update(recording_id=(d.get("recording") or {}).get("id")); record(r, "transcribing")
        if off_record(store, bot_id, meta):   # some of it was off the record, and the recording has that too. An error: tried again (work_once)
            client.delete_media(bot_id)
            with store.edit() as data: record(data[k], "recording deleted: part of it was off the record")
    elif kind == "recording.done":
        rec = (d.get("recording") or {}).get("id")
        with store.edit() as data:
            k = store.by_bot(data, bot_id) or (bot_id if bot_id in data else None)
            if k and data[k].get("transcript_for") == rec: return   # already asked for this recording
        t = client.create_transcript(rec)
        with store.edit() as data:
            k = store.by_bot(data, bot_id) or bot_id
            r = data.setdefault(k, {"bot_id": bot_id, "state": "created", "source": "recall"})
            r.update(recording_id=rec, transcript_for=rec, transcript_id=(t or {}).get("id"))
            record(r, "transcribing")
    elif kind == "transcript.done":
        if bot_id and off_record(store, bot_id, meta): return   # a live bot's transcript is kept at Recall too, until recording.done deletes it
        tid = (d.get("transcript") or {}).get("id")
        t = client.transcript(tid)
        url = ((t or {}).get("data") or {}).get("download_url")
        if not url: raise RecallError(0, "transcript has no download_url yet")
        words = client.download(url)
        base = saved(store, bot_id or tid)
        with open(base + ".json", "w") as f: json.dump(words, f)
        with open(base + ".txt", "w") as f: f.write(readable(words))
        with store.edit() as data:
            k = store.by_bot(data, bot_id) or bot_id
            r = data.setdefault(k, {"bot_id": bot_id, "state": "created", "source": "recall"})
            r.update(transcript_id=tid, transcript=os.path.relpath(base + ".txt", store.dir))
            record(r, "transcript ready")
        if bot_id and off_record(store, bot_id, meta): return   # marked as it was being fetched
        log(f"transcript {tid} saved for bot {bot_id}")
    elif kind in ("recording.failed", "transcript.failed"):
        with store.edit() as data:
            k = store.by_bot(data, bot_id) or bot_id
            r = data.setdefault(k, {"bot_id": bot_id, "state": "created", "source": "recall"})
            record(r, f"{kind.replace('.', ' ')} ({status.get('sub_code') or status.get('code') or '?'})")
    elif kind == "calendar.sync_events":
        sync(client, store, d["calendar_id"], d["last_updated_ts"])
    elif kind == "calendar.update":
        cal = client.calendar(d["calendar_id"])
        with store.edit("calendars.json") as cals:
            cals[d["calendar_id"]] = {"status": cal.get("status"), "platform": cal.get("platform"),
                                      "email": cal.get("platform_email"), "updated": iso(now_utc())}
        log(f"calendar {d['calendar_id']} is {cal.get('status')}")
    else:
        log(f"ignored {kind or 'an event without a type'}")


def work_once(client, store):
    """Every inbox event, oldest first. A done event moves to inbox/done; a failing one stays for the next pass, and
    after WORK_FAILS tries goes to inbox/failed (the watchdog can see it there)."""
    inbox = os.path.join(store.dir, "inbox")
    names = sorted((n for n in os.listdir(inbox) if n.endswith(".json")), key=lambda n: os.path.getmtime(os.path.join(inbox, n)))
    for n in names:
        p = os.path.join(inbox, n)
        try:
            with open(p) as f: ev = json.load(f)
            process(client, store, ev)
            os.replace(p, os.path.join(inbox, "done", n))
        except Exception as e:   # one bad event mustn't stop the rest
            with store.edit("fails.json") as fails:
                fails[n] = fails.get(n, 0) + 1
                log(f"{n}: {type(e).__name__}: {str(e)[:200]} (try {fails[n]})")
                if fails[n] >= WORK_FAILS: os.replace(p, os.path.join(inbox, "failed", n))
    return len(names)


# ---- the routes on the board's server (board.py) --------------------------------------------------------------------

def mount(app, cfg=None, store=None):
    """Adds Recall's routes to an aiohttp app, when Recall is configured. Returns whether it did."""
    from aiohttp import web
    if cfg is None:
        if not os.environ.get("RECALL_WEBHOOK_VERIFICATION_SECRET"): return False
        cfg = Config.from_env(need=("RECALL_WEBHOOK_VERIFICATION_SECRET",))
    if not (cfg.secret or "").startswith("whsec_"):
        log("RECALL_WEBHOOK_VERIFICATION_SECRET doesn't start with whsec_: every webhook will be refused")
    store = store or Store()

    async def webhook(req):
        raw = await req.read()
        mid = req.headers.get("webhook-id") or req.headers.get("svix-id") or "?"
        if not verify(cfg.secret, req.headers, raw):
            log(f"webhook {mid[:40]} refused: signature didn't verify"); return web.Response(status=401)
        try: kind = json.loads(raw).get("event", "?")
        except (ValueError, AttributeError): return web.Response(status=400)
        new = store.inbox(mid, raw)
        log(f"webhook {mid[:40]} {kind} verified{'' if new else ' (a redelivery)'}")
        return web.Response(text="ok")

    async def connect(req):
        """/recall/calendar/connect: a partner connects their own Google Calendar (a link that never expires, unlike
        Recall's one-time setup link). Google signs them in and comes back to the callback below with our own state."""
        if not os.environ.get("GOOGLE_CALENDAR_CLIENT_SECRET"):
            return _page("Not set up yet", "Lotus's calendar connection needs its Google client secret on the server "
                         f"(GOOGLE_CALENDAR_CLIENT_SECRET). Ask {team.ADMIN}.", 503)
        raise web.HTTPFound("https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
            "client_id": calendar_client_id(), "redirect_uri": cfg.callback_url, "response_type": "code",
            "scope": " ".join(CALENDAR_SCOPES), "access_type": "offline", "prompt": "select_account consent",
            "include_granted_scopes": "false", "state": connect_state(), **({"hd": CONNECT_DOMAIN} if CONNECT_DOMAIN else {})}))

    async def callback(req):
        q = req.query
        if q.get("state", "").startswith(CONNECT_PREFIX): return await connected(req)   # ours (connect), not Recall's setup
        keep = {k: q[k] for k in ("state", "code", "error", "recall_calendar_setup_probe") if k in q}
        ones = [k for k in ("code", "error", "recall_calendar_setup_probe") if k in keep]
        target = calendar_target(cfg)
        if "state" not in keep or len(ones) != 1 or not target:
            log("calendar callback refused (" + ("no target set" if not target else "wrong parameters") + ")")
            return web.Response(status=400, text="bad calendar callback")
        log(f"calendar callback ({ones[0]}) forwarded to Recall")
        raise web.HTTPFound(target + ("&" if "?" in target else "?") + urllib.parse.urlencode(keep))

    async def connected(req):
        q = req.query
        if not check_connect_state(q.get("state", "")):
            return _page("That link has expired", "Open the connect link again; each sign-in has 15 minutes.", 400)
        if q.get("error") or not q.get("code"):
            return _page("Not connected", f"Google said: {q.get('error') or 'no code'}. Open the connect link to try again.", 400)
        try:
            email = await asyncio.to_thread(connect_calendar, Recall(cfg), q["code"], cfg.callback_url)
        except ConnectError as e:
            log(f"calendar connect failed: {e}")
            return _page("Not connected", str(e), 400)
        except (RecallError, Ambiguous, OSError, ValueError) as e:
            log(f"calendar connect failed: {type(e).__name__}: {str(e)[:200]}")
            return _page("Not connected", f"Something went wrong on Lotus's side. Try the link again in a minute, or tell {team.ADMIN}.", 502)
        return _page("Calendar connected", f"{email}: Lotus will join the calls on your calendar from now on. "
                     "Put #nolotus in an event's title or description to keep it out of that one.")

    app.router.add_post("/recall/webhook", webhook)
    app.router.add_get("/recall/calendar/connect", connect)
    app.router.add_get("/recall/calendar/callback", callback)
    app.router.add_get("/call/{tail:.*}", call_proxy)
    return True


CALL_PORT = int(os.environ.get("LOTUS_CALL_PORT", "7870"))


async def call_proxy(req, port=None):
    """/call/* on the board's public server, passed to call.py on 127.0.0.1 (Fly serves one port): Recall's realtime
    socket, the bot's page and the page's voice socket. Nothing is checked or kept here; call.py checks each URL's token.
    If call.py isn't running the bot simply gets nothing, and the board is untouched."""
    import aiohttp
    from aiohttp import web, WSMsgType
    url = f"http://127.0.0.1:{port or CALL_PORT}/{req.match_info['tail']}" + (f"?{req.query_string}" if req.query_string else "")
    async with aiohttp.ClientSession() as s:
        if req.headers.get("Upgrade", "").lower() != "websocket":
            try:
                async with s.get(url, timeout=aiohttp.ClientTimeout(total=15)) as r:
                    return web.Response(body=await r.read(), status=r.status, content_type=r.content_type)
            except (aiohttp.ClientError, asyncio.TimeoutError): return web.Response(status=502, text="call.py isn't running")
        try: up = await s.ws_connect(url, max_msg_size=0, heartbeat=20)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            if isinstance(e, aiohttp.WSServerHandshakeError): return web.Response(status=e.status)
            return web.Response(status=502, text="call.py isn't running")
        ws = web.WebSocketResponse(max_msg_size=0, heartbeat=20); await ws.prepare(req)

        async def pump(a, b):
            async for m in a:
                if m.type == WSMsgType.TEXT: await b.send_str(m.data)
                elif m.type == WSMsgType.BINARY: await b.send_bytes(m.data)
                else: break
            await b.close()
        await asyncio.gather(pump(ws, up), pump(up, ws), return_exceptions=True)
        return ws


# ---- a partner connecting their own calendar (/recall/calendar/connect) ---------------------------------------------
# The same Google client Recall's setup imported (an Internal OAuth client: the team's own domain's accounts
# only), with one of its secrets on the server (GOOGLE_CALENDAR_CLIENT_SECRET), so Lotus finishes the sign-in itself and
# hands Recall the refresh token (POST /api/v2/calendars/). Recall's own setup link was one-time and expired in minutes.
CALENDAR_CLIENT_ID = team.CALENDAR_CLIENT_ID
CALENDAR_SCOPES = ("https://www.googleapis.com/auth/calendar.events.readonly", "https://www.googleapis.com/auth/userinfo.email")
CONNECT_DOMAIN = team.DOMAIN
CONNECT_PREFIX, CONNECT_S = "jv1.", 15 * 60


class ConnectError(Exception):
    """A sign-in that can't become a calendar, said in words for the person connecting."""


def calendar_client_id(): return os.environ.get("GOOGLE_CALENDAR_CLIENT_ID") or CALENDAR_CLIENT_ID


def _connect_key():
    k = os.environ.get("LOTUS_CALL_KEY") or os.environ.get("RECALL_WEBHOOK_VERIFICATION_SECRET") or ""
    if not k: raise SystemExit("recall: the calendar connect link needs LOTUS_CALL_KEY or RECALL_WEBHOOK_VERIFICATION_SECRET")
    return k.encode()


def connect_state(now=None):
    """jv1.<time>.<nonce>.<hmac>: ours, and only good for CONNECT_S (Recall's setup states look nothing like it)."""
    body = f"{int(now or time.time())}.{uuid.uuid4().hex[:12]}"
    return CONNECT_PREFIX + body + "." + hmac.new(_connect_key(), body.encode(), hashlib.sha256).hexdigest()[:32]


def check_connect_state(state, now=None):
    if not state.startswith(CONNECT_PREFIX): return False
    body, _, sig = state[len(CONNECT_PREFIX):].rpartition(".")
    if not hmac.compare_digest(sig.encode(), hmac.new(_connect_key(), body.encode(), hashlib.sha256).hexdigest()[:32].encode()):
        return False
    try: return 0 <= (now or time.time()) - int(body.split(".")[0]) <= CONNECT_S
    except ValueError: return False


def _google(url, form=None, token=None):
    """A Google OAuth call: the token exchange (form) or userinfo (token). Returns the JSON."""
    data = urllib.parse.urlencode(form).encode() if form else None
    req = urllib.request.Request(url, data=data, headers={"Accept": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    status, _, raw = _fetch(req)
    out = json.loads(raw or b"{}")
    if status >= 300: raise ConnectError(f"Google refused the sign-in ({out.get('error_description') or out.get('error') or status}). Open the connect link to try again.")
    return out


def connect_calendar(client, code, redirect_uri, google=_google):
    """Google's code -> a refresh token -> a Recall Calendar V2 for that mailbox (unless it's already connected). Returns
    the email. The calendar's syncs then come to the webhook like the first one's."""
    t = google("https://oauth2.googleapis.com/token", form={
        "code": code, "client_id": calendar_client_id(), "client_secret": os.environ.get("GOOGLE_CALENDAR_CLIENT_SECRET", ""),
        "redirect_uri": redirect_uri, "grant_type": "authorization_code"})
    if not t.get("refresh_token"): raise ConnectError("Google didn't give Lotus lasting access. Open the connect link and approve again.")
    if "calendar.events.readonly" not in (t.get("scope") or ""):
        raise ConnectError("Calendar access wasn't approved. Open the connect link and tick the calendar box.")
    email = (google("https://www.googleapis.com/oauth2/v3/userinfo", token=t["access_token"]).get("email") or "").lower()
    if not CONNECT_DOMAIN and email not in {e.lower() for e in team.EMAILS.values()}:
        raise ConnectError("Only the team's own calendars can be connected: add this address to team.json's people.")
    if CONNECT_DOMAIN and not email.endswith("@" + CONNECT_DOMAIN): raise ConnectError(f"Only {CONNECT_DOMAIN} calendars can be connected.")
    for c in client.calendars():
        if (c.get("platform_email") or "").lower() == email and c.get("status") == "connected":
            log(f"calendar {email}: already connected"); return email
    cal = client.create_calendar({"platform": "google_calendar", "oauth_client_id": calendar_client_id(),
                                  "oauth_client_secret": os.environ.get("GOOGLE_CALENDAR_CLIENT_SECRET", ""),
                                  "oauth_refresh_token": t["refresh_token"], "oauth_email": email})
    log(f"calendar {email} connected ({(cal or {}).get('id', '?')})")
    return email


def _page(title, text, status=200):
    """A small page for the person connecting."""
    from aiohttp import web
    import html
    body = (f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>{html.escape(title)}</title>"
            "<link href='https://fonts.googleapis.com/css2?family=Geist:wght@400;500&family=Geist+Mono&display=swap' rel=stylesheet>"
            "<body style='margin:0;min-height:100vh;display:grid;place-items:center;background:#F7F7F4;color:#26251E;font-family:Geist,Inter,system-ui,sans-serif'>"
            "<main style='max-width:520px;padding:32px'><div style='font-family:\"Geist Mono\",monospace;font-size:12px;letter-spacing:.16em;"
            f"text-transform:uppercase;color:#8F8D84'>{html.escape(team.BRAND)}</div>"
            f"<h1 style='font-weight:400;letter-spacing:-.035em;font-size:40px;margin:12px 0 16px'>{html.escape(title)}</h1>"
            f"<p style='font-size:17px;line-height:1.5;color:#4C4B43'>{html.escape(text)}</p></main>")
    return web.Response(text=body, content_type="text/html", status=status)


def calendar_target(cfg):
    """Recall's regional callback for Calendar V2 setup (the setup action's regional_callback_uri), from
    RECALL_CALENDAR_CALLBACK_URI or logs/recall/calendar-callback.txt. Only a URL on the region's own host is used."""
    t = os.environ.get("RECALL_CALENDAR_CALLBACK_URI")
    if not t:
        try:
            with open(os.path.join(DIR, "calendar-callback.txt")) as f: t = f.read().strip()
        except OSError: return None
    return t if t.startswith(cfg.base + "/") else None


# ---- the command line -----------------------------------------------------------------------------------------------

def smoke():
    """A run that touches nothing real: the routes on a real aiohttp server on 127.0.0.1, a signed and an unsigned
    webhook posted to it over HTTP, then the worker on what arrived, with a stand-in for Recall. Exits non-zero on any
    mismatch."""
    import asyncio, tempfile
    from aiohttp import web, ClientSession
    secret = "whsec_" + base64.b64encode(b"smoke-test-secret-0123456789abcdef").decode()
    cfg = Config("us-west-2", "smoke-key", secret, "https://smoke.example")
    store = Store(tempfile.mkdtemp(prefix="recall-smoke-"))

    class Fake:
        def create_bot(self, body): return {"id": "bot-smoke"}
        def create_transcript(self, rec): return {"id": "tr-smoke"}
        def transcript(self, tid): return {"data": {"download_url": "https://example/t"}}
        def download(self, url): return [{"participant": {"name": "Ana"}, "words": [{"text": "hello"}]}]

    async def run():
        app = web.Application(); assert mount(app, cfg, store)
        runner = web.AppRunner(app); await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0); await site.start()
        port = site._server.sockets[0].getsockname()[1]
        url = f"http://127.0.0.1:{port}/recall/webhook"
        r = join(Fake(), store, "https://meet.google.com/abc-defg-hij", source="smoke")
        async with ClientSession() as s:
            out = []
            for kind, extra in (("bot.in_call_recording", {}), ("recording.done", {"recording": {"id": "rec-smoke"}}),
                                ("transcript.done", {"transcript": {"id": "tr-smoke"}})):
                body = json.dumps({"event": kind, "data": {"data": {"code": kind[4:]}, "bot": {"id": "bot-smoke"}, **extra}}).encode()
                mid, ts = f"msg_{kind}", str(int(time.time()))
                async with s.post(url, data=body, headers={"webhook-id": mid, "webhook-timestamp": ts,
                                                           "webhook-signature": sign(secret, mid, ts, body)}) as resp:
                    out.append(resp.status)
            async with s.post(url, data=b'{"event":"bot.done"}', headers={"webhook-id": "x", "webhook-timestamp": "1",
                                                                          "webhook-signature": "v1,AAAA"}) as resp:
                out.append(resp.status)
        await runner.cleanup()
        return r, out

    r, codes = asyncio.run(run())
    work_once(Fake(), store)
    rec = store.all()[r["id"]]
    ok = codes == [200, 200, 200, 401] and rec.get("bot_id") == "bot-smoke" and rec.get("status") == "transcript ready"
    print(f"smoke: http {codes}, record status {rec.get('status')!r}: {'ok' if ok else 'FAILED'}")
    return 0 if ok else 1


def main(argv):
    if not argv or argv[0] in ("-h", "--help"): print(__doc__); return 0
    if argv[0] == "smoke": return smoke()
    cfg, store = Config.from_env(need=("RECALL_API_KEY",)), Store()
    client = Recall(cfg)
    if argv[0] == "join":
        at = parse_time(argv[argv.index("--at") + 1]) if "--at" in argv else None
        r = join(client, store, argv[1], at, source="cli", by=os.environ.get("USER"), live="--live" in argv)
        print(json.dumps(r, indent=1)); return 0 if r["state"] != "failed" else 1
    if argv[0] == "resync":
        # every connected calendar's upcoming calls scheduled again with today's bot setup: Recall updates a bot that's
        # already scheduled (same deduplication key), so bots scheduled before a change to bot_config get it too
        for cal in client.calendars():
            if cal.get("status") == "connected":
                log(f"resync {cal.get('platform_email')}"); sync(client, store, cal["id"], "1970-01-01T00:00:00Z")
        return 0
    if argv[0] == "status":
        for k, r in sorted(store.all().items(), key=lambda kv: kv[1].get("join_at") or ""):
            print(f"{k:14} {r.get('join_at', '?'):22} {r.get('status', '?'):28} {r.get('meeting_url', '')}")
        return 0
    if argv[0] == "work":
        once = "--once" in argv
        log("worker started" + (" (once)" if once else ""))
        last = 0.0
        while True:
            work_once(client, store)
            if time.time() - last > 60: reconcile(client, store); last = time.time()
            if once: return 0
            time.sleep(2)
    print(f"unknown command {argv[0]}; see python3 recall.py --help"); return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
