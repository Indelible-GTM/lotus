"""Lotus in an online call: the live half of a Recall bot (recall.py's live_config), so the partners can talk to Lotus
on a call as they do in the room, have it do work, and see what it found on a shared screen.

    python3 call.py serve        # machine/start.sh keeps it running when RECALL_API_KEY is set

One process serves every live call, on 127.0.0.1:LOTUS_CALL_PORT (7870). The board's public server passes /call/* to it
(recall.call_proxy): Fly serves one port, and the room's own process never handles a call. Per call:

  /rt     Recall's realtime socket: finished transcript lines, each named by the meeting itself (no voiceprints: Recall
          knows whose stream it is), and who starts or stops talking, joins, leaves or presents.
  /video  Recall's second realtime socket: each participant's video (H264), only for seeing a screen someone shares. Its
          own socket, so camera frames never delay the lines and speech markers turn-taking times on; nothing is read
          from it while nobody presents, and it never starts a call (404 until /rt has: Recall tries again).
  /audio  Recall's third realtime socket: each participant's audio, kept a few seconds in memory so each of their lines
          can be voiceprint-checked for a second person at their mic (VoiceCheck): a parent speaking through their son's
          laptop is "Theo (with Maya)", not Maya. Lines still default to the participant whose stream they're on.
  /page   the bot's camera (role=camera: Lotus's tile, which plays its voice) and, while it shares one, its screen
          (role=screen: what Lotus put up with `show`). Recall's browser renders both into the call.
  /voice  the page's socket: Lotus's voice to it (16 kHz PCM, "flush" to stop), its status and screen to it.

Every URL carries recall.live_token(intent): the realtime events aren't signed, and a forged line could set a worker going. The
page's is another one, which opens the page and its socket only: what Lotus shows on it may come from anyone.

Off the record: anyone on the call can stop Lotus's notes ("Lotus, off the record", mute.off_record's wordings, in code as it's
said; or the model's off_record tool, for any other wording). From then on nothing is kept: the sockets still come, and are
only listened to for its name, in memory (Call.off). Its name brings it back. It's said aloud and in the call's chat each
time (recall.py has the words). What Recall itself kept of the call is deleted once it's over (calls.off_record).

Each call is its own session, on the brain listener.brain() picks for the room (make_agent): the Agent SDK (CallAgent: an API
key or a portal machine, with the browser), Anthropic's own `claude` program (CallClaude: a Claude sign-in) or `codex
app-server` (CallCodex). All three have the same tools (call_tools) and the room's voice (listener.Voice),
and workers on the same sign-in. Its own files: logs/calls/<intent>.jsonl (every event), logs/calls/workers.json. It
never touches the room's turn.json or workers.json. When the call ends Lotus wraps it up and it's saved to the transcript store (store.call_rows, source 'call').

Who counts: a partner wakes Lotus by saying its name, and their next words for FOLLOW_S after that or after Lotus speaks go
straight to it. Anyone else is context: on a client call Lotus is mostly the subject, not a colleague, and a guest must not
set work going. A meeting only gives us the name whoever joined typed, so a partner is someone who goes by a partner's name
and whose voice shows it, or who tapped "That's me" on their own Lotus page (Call.confirm). Until then they're a guest.
"""
import asyncio, base64, collections, contextlib, datetime, fractions, importlib, itertools, json, os, queue, re, socket, sys, threading, time, unicodedata
import numpy as np
import keys, mute, plan_usage, roomy, team

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.environ.get("LOTUS_CALLS_DIR") or os.path.join(HERE, "logs", "calls")   # set by tests: several run at once
PORT = int(os.environ.get("LOTUS_CALL_PORT", "7870"))
# Its name, also as a possessive ("Lotus's screen"). It answered to "Jarvis" and that name's mishearings until Dec 2026.
NAMED = re.compile(r"\blotus(?:'?s)?\b", re.I)
# What people say while listening: not an interruption, and what Lotus's own voice through a laptop usually comes back as
# ("thank... you" stopped it mid-sentence while it said "Thanks Ana")
BACKCHANNEL = {"yeah", "yes", "yep", "yup", "ok", "okay", "mm", "mhm", "hmm", "uh", "um", "huh", "right", "sure", "cool",
               "nice", "great", "thanks", "thank", "you", "got", "it", "oh", "ah", "aha", "i", "see", "true", "totally", "the", "a"}
FOLLOW_S = 45        # a partner's lines go straight to Lotus this long after they named it or it spoke; after that the
                     # gate (Jev, gate.py) asks whether a partner's line is to Lotus ("did we move this call?", Dec 1)
ADDRESSED = 0.15     # ...and then wakes Lotus when Jev's `addressed` reaches this (its `job`: listener.GATE, as in the room).
                     # It was 0.3 for both. On one call the gate ruled on 562 lines and woke Lotus for 18; three requests to
                     # it scored 0.18, 0.19 and 0.25 on addressed and weren't sent (one a plain question about
                     # the document on screen, 0.19), each followed by someone asking whether Lotus had heard.
                     # At 0.15, 16 more lines would have reached it, 13 of them partners
                     # talking to each other: a turn in which Opus says nothing took 0.8 s. `help` still doesn't wake it
                     # on a call (150 lines at 0.3 or more that day): with guests there, Lotus is mostly the subject
PAUSE_S = 0.5        # Lotus starts once nobody has been talking this long...
# ...or, for a reply someone is waiting on, once no words have arrived for this long, whatever the call's talking marker
# says. On one long call the marker had someone talking 85% of the call against 102
# person-minutes of words in 205, and passed from one person to the next in the same instant 3,011 times of 3,828: 81 of
# 192 replies were held. While someone talks a partial arrives every 0.2-0.4 s
# (logs/eval/recall-spike-20261201), and the last words reach us ~0.5 s after the voice, so this is over a second of real
# silence. It is a bet that the person who asked will let Lotus answer: replayed on that call's lines (logs/eval/
# latency-audit-20261119, scripts/call_built_replay.py), 77 of the 81 held replies found such a gap within seconds, but
# in 69 someone spoke again before a reply of that length (a median 9 s) would have ended, as they did on the day with
# Lotus silent. So: fewer replies held, more cut off; how many of each needs a live call (the say event's `by` and
# `cut_early` count them). LOTUS_WORDS_S=0 turns it off: the marker alone, as before.
WORDS_S = float(os.environ.get("LOTUS_WORDS_S", "0.7"))
ONSET_S = 1.2        # ...but not this soon after the marker comes on out of real quiet: someone has just begun, and their
                     # first words are about a second behind their voice
WAIT_S = 4           # ...waiting at most this long; then it's held and Opus is told
MUST_S = 30          # a reply someone is waiting for (say's `waiting`) waits this long for its pause. It was 10, when the
                     # wait held Lotus's whole turn; now that it doesn't (Reply), waiting costs nothing else
# A finished job's report (Reply.report) is kept until it's heard. One once began twice while the person it was for was
# mid-sentence, 0.7 s after a word (WORDS_S), and was never said again.
REPORT_WORDS_S = 3   # it waits for the marker to clear, or, where that stays lit (a car, an open mic), for this long with no words
REPORT_AGAIN_S = 2   # cut off, it waits for this long a pause: what they said over it has reached Lotus by then, and may be "not now"
REPORT_TRIES = 3     # cut off this often, it isn't begun again: Lotus is told to have it sent instead
# The plain ways to say they don't want it now. Anything less plain is the model's (drop_report).
NOT_NOW = re.compile(r"(?:(?:ok|okay|no|hey|please|sorry|wait)\W+)*(?:lotus\W+(?:please\W+)?(?:stop|not (?:right )?now)\b(?! (?:sharing|the)\b).*"
                     r"|(?:stop|stop talking|not now|not right now)(?:\W+(?:please|thanks|lotus))*\W*)", re.I | re.S)
# The realtime socket gone this long means the bot left: the call is over. Recall retries a dropped socket every 3 s, 30
# times (~90 s), so a stalled machine or relay comes back within it; at 30 s, Dec 5's 46 s stall ended the call and the
# returning socket started a second Call, a second brain on the same session, while the first brain's worker reported
# to the ended one.
END_S = 90
LEFT_DELAYS = (1, 2, 3, 4, 10)   # ask at 1, 3, 6, 10 s, then every 10 s
LEAD = 0.5           # seconds of voice queued ahead on the page (the spike's 0.2 underran once over the internet)
PAGE_BEAT_S = 10     # browser JS needs a message to detect a silent voice socket
CONTEXT = 150        # at most this many lines go to Opus at once (the rest of a long stretch is summarised as a count)
WRAP_S = 180         # Lotus has this long to wrap up a finished call before it's saved without a summary
# A turn with nothing from the model this long (Lotus's own tools running don't count) is stuck: Lotus says HOLD to whoever
# is waiting, the turn is cut (the brain's process restarted on its session) and sent again, once; stuck again, it's
# dropped and Lotus says so. One turn got nothing for 5.7 min while someone waited.
# The room's watchdog waits 180 s (listener.STUCK_S); a call can't: someone is waiting in a meeting. Its
# slowest healthy gaps: a first token in 8.6 s (Opus, Nov 17-18), our slowest tool ~20 s (Lotus ID's screen share), which
# isn't counted. LOTUS_CALL_STUCK_S=0 turns it off.
CALL_STUCK_S = float(os.environ.get("LOTUS_CALL_STUCK_S", "20"))
HOLD = "Give me a second."
STUCK_AGAIN = "Sorry, I'm stuck on that one. Ask me again in a moment."
RESENT = "[automated] Your last turn got nothing back from the model for {s} seconds, so it was stopped and sent again:"
GAVE_UP = ("[automated] Your last turn got nothing back from the model, twice, so it was dropped, and you told them you're "
           "stuck. It had these lines:")
OFF_WAIT_S = 5       # someone's words ask to go off the record and their finished line doesn't come: this long after the last, it counts
CONFIRM_S = 60       # "I've stopped taking notes" waits this long for a pause; the chat has it at once
LATE_S = 120         # a line is finished at most this long after it was begun: since it came back, one may still have words from before
WORDS = ("line", "gate", "echo_line", "echo_ignored", "backchannel_ignored", "talked_over", "relabel", "note")   # the events with words people said
UNLOGGED = ("speech", "echo_ignored", "backchannel_ignored", "talked_over")   # what's logged as people talk, and off the record isn't
BOT_NAME = team.BOT_NAME
VIDEO = "video_separate_h264.data"   # Recall's event for a participant's video (recall.VIDEO_EVENTS), on /video
NOTE = "[automated]"                 # who a line from the call itself is (Call.note)
BOT_NAMES = frozenset((BOT_NAME, re.sub(r"\bLotus\b", "Jarvis", BOT_NAME)))   # bots scheduled before the rename (Dec 2026) join as the second


# Someone's Lotus, by the name it joins with ("Ana's Lotus", "Lotus (Acme)"). Nobody's own words: what it says aloud brings no
# Lotus back on the record and wakes none. Anyone can type such a name, and only loses that by it: they can still stop the notes.
A_LOTUS = re.compile(r"(?:.*['\u2019]s )?Lotus(?: \(.*)?", re.I)


def log(msg): print(f"{datetime.datetime.now():%H:%M:%S} call: {msg}", flush=True)


def partners(mine=()):
    """{email: first name} for the partners (calls.PARTNERS): the people whose words can set Lotus going on a call. A
    hosted Lotus's one person is theirs: their Lotus ID email and calendar address (`mine`, from Lotus ID's record)."""
    import calls
    out = {e: e.split("@")[0].capitalize() for e in calls.PARTNERS}
    if calls.via_id():
        p = calls.me()
        first = first_name(p)
        for e in {*(mine or ()), p.get("email") or ""} - {""}: out[e.lower()] = first
    return out


def first_name(p):
    """What a Lotus ID person goes by on their calls: their first name, else their address's."""
    return ((p.get("name") or (p.get("email") or "").split("@")[0]).split(" ") or [""])[0].capitalize()


# Someone who goes by a partner's name asks for something, and nothing shows it's them yet (Call.ask_who). Each is said once
# to someone in a call, by code. The product owner approves these words, and the card's (screen.CALL_ME): ask before changing one.
WHO_VOICE = "Is that you, {name}? Say a little more and I'll know."   # they have a voiceprint, and weren't heard well enough yet
WHO_TAP = "{name}, I can't tell it's you. Tap That's me on your Lotus page."
WHO_TWO = "Two people here are called {name}, and I can't tell which of you I work for, so I'll leave that for now."
WHO_S = 1.5          # how long after they asked it's said: their next words may show it's them
HELD_S = 120         # what they asked is done once they're confirmed, if it was this recently
TAP_S = 1.0          # how often their card is looked at for the tap
LEFT_S = 5           # a confirmation ends this long after they leave: their last line comes after the leave does

WARN_S = 5 * 60      # a hosted call: "five minutes left" is said once when this little of the month's call time is left
AWAKE_S = 120        # a hosted call keeps its machine awake this far ahead (cloud/sleep.py), renewed every half minute


def plain(name):
    """A typed name as the model may read it, in "Name: words": with no line break, :, [ ] or < >, which could make it pass for someone
    else's line, a mark or a page's HTML, nor a character that only looks like one (a full-width colon) or can't be seen."""
    name = "".join(" " if c in "[]<>:\u2236\ua789\u02d0" or c.isspace() else c for c in unicodedata.normalize("NFKC", name)
                   if c.isspace() or unicodedata.category(c)[0] != "C")
    return " ".join(name.split())[:60].strip()


def who(p, known=None):
    """(name, how) for who a Recall participant says they are: how is "email" or "name" when that's a partner, None for
    anyone else. Neither is proof. No meeting platform gives us an email: Recall fills it in by matching the display name to
    the invite, for bots made through its calendar integration (docs.recall.ai/docs/meeting-participant-emails). So both
    are the name whoever joined typed, and Call.place() and confirm() decide what it's worth."""
    known = known or partners()
    name = plain(p.get("name") or "") or f"Participant {p.get('id')}"
    if name.casefold() == "lotus": name = "Someone called Lotus"
    email = (p.get("email") or "").strip().lower()
    if email in known: return known[email], "email"
    if not email:
        first = name.split()[0].lower() if name.split() else ""
        for n in known.values():
            if first == n.lower(): return n, "name"
    return name, None


class ScreenFeed:
    """Someone else's screen share, as Lotus can see it: Recall sends each participant's video as H264
    (video_separate_h264.data, up to ~1280 px for a share), and one thread decodes the shares only (cameras are dropped
    undecoded), keeping each presenter's latest frame. look() turns it into a JPEG for Lotus's look_at_shared_screen."""
    MAX_W = 1280
    BEHIND = 64   # packets waiting to be decoded; past this the thread is behind and new ones are dropped

    def __init__(self):
        # unbounded, so drop() and stop() never block the loop; feed() keeps the packets to BEHIND itself
        self.q, self.frames, self.decoders = queue.Queue(), {}, {}
        threading.Thread(target=self.run, daemon=True).start()

    def feed(self, pid, b64):
        """A packet as Recall sends it (base64): decoded on the thread, not the loop."""
        if self.q.qsize() < self.BEHIND: self.q.put((pid, b64))   # else dropped: the next keyframe catches up

    def drop(self, pid):
        """Their share ended, or they left: their decoder and frame go."""
        self.q.put((pid, None))

    def stop(self):
        """The call ended: the thread ends and every decoder goes."""
        self.q.put(None)

    def run(self):
        import av
        while (item := self.q.get()) is not None:
            pid, b64 = item
            if b64 is None:
                self.decoders.pop(pid, None); self.frames.pop(pid, None); continue
            dec = self.decoders.get(pid) or self.decoders.setdefault(pid, av.CodecContext.create("h264", "r"))
            try:
                for f in dec.decode(av.Packet(base64.b64decode(b64))): self.frames[pid] = (time.time(), f)
            except Exception: pass   # before the first keyframe, or a damaged packet: the next one may decode
        self.decoders.clear(); self.frames.clear()

    def latest(self, pids):
        """(pid, when, frame) of the freshest frame among `pids`, or None."""
        have = [(self.frames[p][0], p) for p in pids if p in self.frames]
        if not have: return None
        when, pid = max(have)
        return pid, when, self.frames[pid][1]

    @staticmethod
    def jpeg(frame, max_w=MAX_W):
        """A decoded frame as JPEG bytes, at most max_w wide (PyAV's MJPEG encoder: no Pillow on the machine)."""
        import av
        w, h = frame.width, frame.height
        if w > max_w: w, h = max_w, int(h * max_w / w) // 2 * 2
        enc = av.CodecContext.create("mjpeg", "w")
        enc.width, enc.height, enc.pix_fmt, enc.time_base = w, h, "yuvj420p", fractions.Fraction(1, 25)
        enc.options = {"qscale": "6"}
        out = b"".join(bytes(p) for p in enc.encode(frame.reformat(width=w, height=h, format="yuvj420p")))
        return out + b"".join(bytes(p) for p in enc.encode(None))


class CallBoard:
    """Stands in for board.Wifi for listener.Voice: Lotus's voice goes to the call's camera page instead of the board.
    board.Speaker writes into `buf` (16 kHz, int16) and waits on `done`; talk() sends it on, LEAD ahead of real time."""
    SR, FRAME = 16000, 320

    def __init__(self, call):
        self.call, self.lock, self.buf, self.done = call, threading.Lock(), np.zeros(0, np.int16), 0.0

    @property
    def ws(self): return bool(self.call.pages["camera"])   # board.Speaker waits only while something will play it

    def speaker(self, sr, stop):
        import board
        return board.Speaker(self, sr, stop)

    def led(self, addressed=False): self.call.status("speaking")

    def flush(self):
        """The page drops what it has queued. Called from the loop (talk_over) and from the voice's thread (board.Speaker)."""
        self.done = 0.0
        with self.lock: self.buf = np.zeros(0, np.int16)
        self.call.loop.call_soon_threadsafe(self.call.to_pages, "camera", "flush")

    async def talk(self):
        while True:
            with self.lock: x, self.buf = self.buf[:self.FRAME], self.buf[self.FRAME:]
            if not len(x):
                await asyncio.sleep(0.01); continue
            self.done = max(self.done, time.time()) + self.FRAME / self.SR
            for w in list(self.call.pages["camera"]):
                with contextlib.suppress(Exception): await w.send_bytes(np.pad(x, (0, self.FRAME - len(x))).tobytes())
            await asyncio.sleep(max(0, self.done - LEAD - time.time()))


ON_ITS_WAY = "On its way: it's spoken as soon as nobody is talking. If it isn't heard, you'll be told."


class Reply:
    """One thing Lotus is saying or about to say in a call. Speech has its own line (Call.say_reply): the say tool
    returns at once, so Lotus's turn ends and it can take the call's next lines, or start a worker, while the reply waits
    for a pause or is being spoken. On Dec 2 a say held the turn a median 13 s (2,361 s over the call); 168 of 929 turns
    ran over 8 s, and a worker started beside an acknowledgement waited a median 9 s for it."""
    def __init__(self, turn, gen):
        import listener
        self.turn, self.gen, self.parts = turn, gen, listener.Parts()   # the turn it came from; the voice's gen its pieces were made in
        self.text, self.so_far, self.who = None, "", None           # the whole text (once the say call is complete); so far; who is waiting
        self.raw, self.n, self.end = "", 0, False                    # CallAgent.stream: the call's JSON so far, pieces made, closed
        self.ready = asyncio.Event()                                 # the whole text is known
        self.task, self.audible, self.dropped, self.retried = None, False, False, False
        self.instead = "replaced"                                    # speak()'s outcome if it's dropped
        self.floor = {}                                              # its wait for a pause, for the say event
        self.code = False                                            # about the notes or the call itself: said off the record too
        self.played = False                                          # it has begun before: its pieces are used up
        self.report, self.cuts = False, 0                            # it tells a finished job (Call.speak_report); how often it was cut off
        self.why = {}                                                # why it was mute ({"why": ...}), for the say event

    waiting = property(lambda self: bool(self.who) or '"waiting"' in self.raw)
    words = property(lambda self: self.text if self.text is not None else self.so_far)

    def close(self):
        """No more is coming for it, however its say call ended (complete, the turn over, the brain gone): its text is
        what was streamed if the call never completed, and the voice gets its end, once, so play() can't wait forever
        holding Call.lane."""
        if not self.ready.is_set():
            if self.text is None: self.text = self.so_far
            self.ready.set()
        if not self.end: self.parts.put(None); self.end = True

# ---- two people at one microphone -------------------------------------------------------------------------------------
SR = 16000           # Recall's audio: 16 kHz mono 16-bit PCM, a 0.2 s piece five times a second while a mic is on
AUDIO_KEEP_S = 30    # each participant's last seconds of audio, in memory: a line's check needs its own few seconds
CHECK_S = 2.0        # a line waits this long at most for its check (~0.04 s on a Mac): past it, it's its participant's,
                     # and the lines after it don't wait behind a starved machine


class Ears:
    """Each participant's audio (Recall's audio_separate_raw on /audio), the last AUDIO_KEEP_S seconds, in memory only.
    Its timestamps are on the transcript words' clock (`relative`, seconds from the recording's start: the Dec 1 spike's
    audio and lines agree to the 0.2 s piece), and a piece arrives ~0.3 s after it's said, a line ~0.7 s after its last
    word: a line's audio is here when the line is."""
    def __init__(self):
        self.parts = {}   # participant id -> deque of (relative start s, int16 samples)

    def feed(self, pid, rel, pcm):
        q = self.parts.setdefault(pid, collections.deque())
        q.append((rel, pcm))
        while q and rel - q[0][0] > AUDIO_KEEP_S: q.popleft()

    def cut(self, pid, s0, s1):
        """A participant's audio from s0 to s1 (relative seconds), or None if under 80% of it is here."""
        q = self.parts.get(pid)
        if not q or s0 is None or s1 is None or s1 <= s0: return None
        out, got = np.zeros(int((s1 - s0) * SR), np.int16), 0
        for rel, x in q:
            a = int(round((rel - s0) * SR)); lo, hi = max(a, 0), min(a + len(x), len(out))
            if hi > lo: out[lo:hi] = x[lo - a:hi - a]; got += hi - lo
        return out if len(out) and got >= 0.8 * len(out) else None

    def drop(self, pid): self.parts.pop(pid, None)


_SID = {}   # the process's speaker.SpeakerID (both models, ~0.2 GB), loaded at the first call audio; None if it can't be


class VoiceCheck:
    """Who else is at a participant's mic (speaker.MicVoices, one per stream). A stream is checked only when its
    participant has a voiceprint: a partner by their name, or someone else whose call name is one person's on the People
    list, and then only once a few of their lines have sounded like them. The voices compared are the participant's and
    the People list's (the synced voiceprints.npz: the owner and their teams, not people here only through a room's
    code). The People lists of other participants aren't on this machine (Lotus ID sends only its owner's), so a second
    voice known only to them is a guest here."""
    def __init__(self, call):
        self.call, self.on = call, False
        self.mics, self.labels, self.n_guests, self.heard = {}, {}, 0, []
        self.job = None     # the last check's future: one that outran CHECK_S and still runs holds the next ones off
        with contextlib.suppress(Exception):
            import speaker
            self.on = speaker.MIC_ON

    def load(self):
        if "sid" in _SID or not self.on: return
        _SID["sid"], _SID["loading"] = None, True
        async def go():
            import speaker
            try: _SID["sid"] = await asyncio.to_thread(speaker.load, 1)   # one thread: it sits beside the call's brain on a
            finally: _SID["loading"] = False                                # hosted machine's two cores
        asyncio.ensure_future(go())

    @property
    def sid(self): return _SID.get("sid")

    def people(self):
        """The voiceprint names lines may be checked against: the People list, less room-code guests."""
        sid = self.sid
        guests = set()
        with contextlib.suppress(Exception):
            import listener
            guests = listener.guest_ids()
        return [sid.names[p] for p in sid.have if sid.ids[p] not in guests]

    def own_print(self, p):
        """The voiceprint that would show a participant is the partner they say they are, or None. A paired machine's owner's is
        theirs by person id, never by the name, which a friend on the People list may share; another partner's is the one
        voiceprint with their name."""
        import calls
        if paired() and p["name"] == first_name(calls.me()): return self.owner()
        with contextlib.suppress(Exception):
            hits = [n for n in self.people() if n.casefold() == p["name"].casefold()]
            return hits[0] if len(hits) == 1 else None
        return None

    def owner(self):
        """The name of a paired machine's owner's own voiceprint, by their person id, or None if they have none."""
        with contextlib.suppress(Exception):
            import listener
            me = (listener.wizard.device().get("person") or {}).get("id")
            return next((n for n, q in listener.people() if me and q == me), None)
        return None

    def hears(self, pid):
        """Whether a participant's voice could yet show who they are: the check is on, their audio comes, and there's a
        voiceprint to hold it to."""
        return bool(self.on and self.sid and pid in self.call.ears.parts and self.print_of(pid))

    def print_of(self, pid):
        """The voiceprint name of a participant, or None: for someone who says they're a partner, that partner's (own_print);
        else the person on the People list whose whole name is theirs, else the one whose first name is the first word of
        theirs."""
        p = self.call.people.get(pid)
        if not p or not self.sid: return None
        names = self.people()
        if p["claims"]: return me if (me := self.own_print(p)) in names else None
        import speaker
        whole = [n for n in names if speaker.same(n) == speaker.same(p["name"]) or speaker.begins(n, p["name"])] if len(p["name"].split()) > 1 else []
        hits = whole or [n for n in names if speaker.first(n) == speaker.first(p["name"])]   # a name two people share is nobody's
        return hits[0] if len(hits) == 1 else None

    def audio_for(self, pid, s0, s1):
        """The audio of a line to check, or None when there's nothing to check it with."""
        import speaker
        if not self.on or not self.sid or s0 is None or s1 is None or s1 - s0 < speaker.MIC_MIN_S: return None
        if self.print_of(pid) is None: return None
        return self.call.ears.cut(pid, s0, min(s1, s0 + speaker.KEEP_S))   # identify matches the first 3 s

    def check(self, pid, pcm, ln, quiet, by=None):
        """(In a thread: the embedding takes ~0.1 s.) speaker.MicVoices' answer for one line, with what apply needs. None
        if it only got a thread after `by`: the line has gone on without it, so the embedding would be wasted."""
        import speaker
        name, t0 = self.print_of(pid), time.time()
        if name is None or (by and t0 > by): return None
        who = self.sid.ids[self.sid.names.index(name)] or name
        r = self.sid.identify(pcm)   # which may load a new file, with other names
        if not r.get("emb"): return None
        if who in self.sid.ids: name = self.sid.names[self.sid.ids.index(who)]
        mv = self.mics.get(pid)
        if mv is None or mv.who != who:
            mv = self.mics[pid] = speaker.MicVoices(name); mv.who = who
            self.labels = {k: l for k, l in self.labels.items() if k[0] != pid}   # its unknown voices are numbered from 1 again
        mv.participant = name   # as they're called now: a namesake may have come
        out = mv.check(r["emb"], len(pcm) / SR, speaker.scores_among(self.sid, r["emb"], self.people()), ref=ln, quiet=quiet)
        # someone not on the partners' list is checked only once their own voice is known on this call: a client whose
        # call name happens to be a teammate's mustn't have their lines renamed by a voice that was never theirs
        if not (self.call.people.get(pid) or {}).get("claims") and mv.n_own < mv.self_n: out = {"as": None, "own": out.get("own")}
        if "name" in out: out["pid"] = self.sid.ids[self.sid.names.index(out["name"])]
        out["print"], out["ms"] = name, round((time.time() - t0) * 1000)
        if out["as"] in (None, "known") and (v := mv.voice(out.get("name"))):   # is it them, well enough to act as them?
            whose = out.get("name") or name
            out["together"] = round(speaker.scores_among(self.sid, v, [whose])[whose], 3)
            out["sure"] = out["together"] >= speaker.MIC_SURE
        if out["as"] == "known" and not out["sure"]: out["as"] = "maybe"
        out["far"] = out.get("own") is not None and out["own"] < speaker.MIC_OWN   # not their voice, as far as this line shows (confirm)
        return out

    def role(self, name, pid):
        """(partner, role) for a known voice at someone else's mic: a partner's (whose own voice may set Lotus going,
        as in the room), a teammate's (on the People list with a Lotus of their own, on a paired machine), else neither.
        On a paired machine by their person id (`pid`), never by a name, which a friend may share with its owner."""
        if not paired(): return any(name.casefold() == n.casefold() for n in self.call.known.values()), None   # the whole name: someone sharing a partner's first name isn't them
        with contextlib.suppress(Exception):
            import listener
            if not pid: return name.casefold() == (self.owner() or "").casefold(), None   # voiceprints with no ids
            if pid == (listener.wizard.device().get("person") or {}).get("id"): return True, None
            if pid in listener.teammates().values(): return False, "teammate"
        return False, None

    def apply(self, pid, p, ln, r):
        """Names the line by the check (on the loop: lines and labels change only here)."""
        if not r: return
        call, kind, at = self.call, r["as"], p["name"]
        nums = {k2: r[k] for k, k2 in (("own", "own"), ("self", "own_on_call"), ("best", "best"), ("best_s", "best_s"), ("ms", "ms"), ("together", "together"))
                if r.get(k) is not None}
        if kind == "known":
            partner, role = self.role(r["name"], r.get("pid"))
            ln.update(who=f"{r['name']} (with {at})", partner=partner, voice=r["name"], at=at, **({"role": role} if role else {}))
            call.heard_as[r.get("pid") or r["name"], r["name"]] = time.time()
            if ln["who"] not in self.heard: self.heard.append(ln["who"])
        elif kind == "guest":
            label = self.labels.get((pid, r["key"]))
            if label is None:
                self.n_guests += 1; label = self.labels[(pid, r["key"])] = f"Guest {self.n_guests} (with {at})"
                self.heard.append(label)
            ln.update(who=label, partner=False, at=at)
            for e in r.get("earlier") or []:   # its earlier lines kept the participant's name until now: theirs no more
                if e.get("gone"): continue   # dropped since (forget)
                was = e["who"]; e.update(who=label, partner=False); e.pop("unsure", None)
                call.event("relabel", t=e["t"], text=e["text"], was=was, who=label)
            if r.get("earlier"):
                call.note(f"{len(r['earlier'])} earlier line{'s' if len(r['earlier']) > 1 else ''} named {json.dumps(at[:60])} "
                          f"were {label}: someone else at {json.dumps(at[:60])}'s microphone, whom no voiceprint knows.")
        elif kind == "maybe":   # nearest someone known, not near enough to act for them
            ln.update(who=f"{r['name']} (with {at})", partner=False, at=at)
        elif r.get("unsure"): ln["unsure"] = True
        elif r.get("sure"): self.theirs(pid, r["print"])
        if r.get("far"): ln["far"] = True
        call.event("voice", who=ln["who"], stream=at, voice=kind or ("unsure" if r.get("unsure") else "theirs"), **nums)

    def late(self, pid, job):
        """A check that outran CHECK_S: its line has gone on as a guest's or its participant's, but whose voice it was still counts."""
        r = None if job.cancelled() or job.exception() else job.result()
        if r and r["as"] is None and r.get("sure") and not self.call.ended: self.theirs(pid, r["print"], late=True)

    def theirs(self, pid, name, late=False):
        """A participant's own line, and their voice is surely the one voiceprint `name` is: the partner they say they are is
        confirmed, and a friend with a Lotus of their own may ask for it here."""
        if self.print_of(pid) != name: return   # they changed their name while it was being checked
        if (self.call.people.get(pid) or {}).get("claims"): return self.call.confirm(pid, "voice", now=late)
        if self.friend(pid) == name: self.call.befriend(pid, name, now=late)

    def friend(self, pid):
        """The friend with a Lotus of their own whom a participant goes by the name of, and whose voice could show it, or None."""
        if (self.call.people.get(pid) or {}).get("claims") or self.call.a_lotus(pid): return None
        with contextlib.suppress(Exception):
            import listener
            name = self.print_of(pid)
            if name and listener.paired() and name in listener.teammates(): return name
        return None

    def drop(self):
        """The call is over: every voice heard in it goes."""
        self.mics.clear()


class Call:
    """One live call: its participants, lines, who is talking, the page sockets and Lotus's voice and session."""
    def __init__(self, intent, loop, rec=None):
        """rec: the bot's record (calls.record: its calendar title, link, invite and, hosted, the person's addresses)."""
        import calls
        rec = rec or {}
        self.intent, self.loop, self.bot_id = intent, loop, rec.get("bot_id")
        CALLS[intent] = self
        os.makedirs(DIR, exist_ok=True)
        self.out = log_path(intent)
        self.people, self.raw_seen = {}, set()     # participant id -> {"name", "claims", "partner", "by"} (place); ids whose raw object is logged
        self.sure, self.friends = {}, {}            # participant id -> how we know it's the partner they say ("voice", "tap": confirm); -> a friend's People-list name, by voice
        self.asking_who = set()                     # participant ids ask_who is on
        self.held, self.asked_who = {}, {}          # participant id -> [(when, line)] while nothing shows it's them; -> when they last asked for something
        self.cards, self.who_said = {}, {}          # participant id -> their "That's me" card; (participant id, what ask_who said to them) -> its Reply
        self.known_at = 0.0                         # when someone it works for, or a friend of theirs, was last surely heard
        self.lines, self.pending = [], []           # every line; lines not yet sent to Lotus
        self.talking = {}                           # participant id -> since when (speech_on, no speech_off yet)
        self.presenting = set()                     # participant ids sharing their screen
        self.pages = {"camera": set(), "screen": set()}
        self.board, self.mouth, self.agent = CallBoard(self), None, None
        self.speaking, self.spoke_at, self.named_at, self.quiet_since = False, 0.0, 0.0, time.time()
        self.heard_at, self.onset_at = 0.0, 0.0     # when words last arrived (floor_free); when the marker last came on out of quiet
        self.first_word = {}                        # participant id -> when this utterance's first partial arrived (the line's `heard`)
        self.saying, self.voiced = None, collections.deque(maxlen=10)   # what Lotus is saying now, and said (when, text): echo()
        self.lane = asyncio.Lock()                  # one voice: a reply waits for the one before it to finish
        self.knew, self.woken = {}, None            # {participant: name} we were sure of, here or not (for_nobody); see unheard_report
        self.replies, self.unheard = [], []         # replies not finished, oldest first; (outcome, text) Opus hasn't been told of
        self.jev = None                             # the gate's client (ask_gate), made on first use
        self.screen, self.sharing = None, False     # what's on Lotus's screen; whether its screenshare is on
        self.browser, self.streaming, self.frame = None, False, None   # browser.py, when it's on the screen; its latest frame
        self.their_screens, self.video_seen, self.shown_first = None, False, set()   # ScreenFeed, made at the first share; the video format logged once
        self.rt_open, self.rt_lost, self.ended, self.wrapped = 0, None, False, False
        self.ears, self.voices = Ears(), VoiceCheck(self)   # each participant's audio; who else is at their mic
        self.checking = None                        # the line being voice-checked: the lines after it wait, in order
        self.heard_as = {}                          # (person id, the name the line carried) -> when a line was last theirs
                                                    # by voiceprint (teammate_task: listener.asked_by)
        self.n_teammate = 0
        self.started = datetime.datetime.now().astimezone()
        # Off the record: {"by", "since", "until" (epoch seconds, or None: until its name), "asking": the request still being
        # said ({"pid", "text", "at"}), else None}. Nothing said while it's set is kept, logged or sent on.
        self.off, self.was_off, self.recall_told = None, False, False   # was_off: ever; recall_told: that Recall's copy must go
        self.off_said, self.telling = None, asyncio.Lock()              # the Reply that says it's off; one message to the chat at a time
        self.back_at, self.behind = None, None      # (our clock, the call's: the words' relative seconds) as it last came back; the least a word has been behind ours
        self.called, self.unchecked = {}, []        # participant id -> when they said its name by itself; lines still at their voice check
        self.title, self.link = rec.get("title") or "Call", rec.get("meeting_url")
        self.invited = set(rec["invited"]) if rec.get("invited") else None   # a calendar call's invite; None: sent by hand
        self.names = BOT_NAMES | {rec.get("bot_name") or BOT_NAME}   # what this bot goes by in the call ("Ana's Lotus": Lotus ID's record)
        self.mine = tuple(rec.get("emails") or ())  # a hosted Lotus's person's addresses (Lotus ID's record)
        self.known = partners(self.mine)            # {email: first name}: who can set Lotus going (place)
        self.asked_at = time.time()                 # Lotus ID last asked about the call (hosted_watch): the record, just now
        self.lines, self.resumed = self.earlier(), os.path.exists(self.sidfile)   # a restart mid-call: what was said so far
        if any(l["partner"] and l["who"] != "Lotus" for l in self.lines): self.known_at = time.time()
        self.event("start", title=self.title, resumed=self.resumed)
        self.marked = mark_live(intent, self.link, bool(self.off), self.title)
        self.was_off = self.was_off or bool(self.off)   # a restart as someone was still asking
        self.bg = {asyncio.ensure_future(self.board.talk())}
        if calls.via_id(): self.bg.add(asyncio.ensure_future(self.hosted_watch()))
        if self.off: self.off_for(self.off)          # a restart while off the record
        if self.autoboot: self.bg.add(asyncio.ensure_future(self.boot()))

    autoboot = True   # tests make calls without a voice or a session

    # -- bookkeeping --
    @property
    def sidfile(self): return self.out[:-len(".jsonl")] + ".sid"

    def earlier(self):
        """The call's lines from its log (a restart mid-call keeps the whole call for the transcript store): what people
        said, and what Lotus said aloud."""
        out = []
        with contextlib.suppress(OSError):
            with open(self.out) as f:
                for l in f:
                    with contextlib.suppress(ValueError):
                        e = json.loads(l)
                        if e.get("kind") == "line": out.append({k: e.get(k) for k in ("t", "who", "text", "partner", "dur")})
                        elif e.get("kind") == "say" and e.get("outcome") == "said":
                            out.append({"t": e["at"][:19] + _offset(), "who": "Lotus", "text": e["text"], "partner": True, "dur": None})
                        elif e.get("kind") == "off_record": self.off, self.was_off = {"asking": None, **{k: e.get(k) for k in ("by", "since", "until")}}, self.was_off or bool(e.get("asked"))
                        elif e.get("kind") == "on_record": self.off = None
                        elif e.get("kind") == "relabel":   # a guest found at someone's mic after these lines were logged
                            for l in out:
                                if (l["t"], l["text"]) == (e.get("t"), e.get("text")): l.update(who=e.get("who"), partner=False)
        return out

    def event(self, kind, **kw):
        if self.off and kind in UNLOGGED: return
        with contextlib.suppress(OSError):
            with open(self.out, "a") as f:
                f.write(json.dumps({"at": datetime.datetime.now().isoformat(timespec="milliseconds"), "kind": kind, **kw}) + "\n")

    def status(self, s, said=None):
        """Lotus's tile: listening, thinking, speaking, working; and the words it's saying."""
        def send():   # on the loop: the agent's task list changes there (the voice's thread calls this too)
            msg = json.dumps({"status": "off" if self.off and s != "speaking" else s, **({"said": said} if said else {}), "working": list((self.agent.tasks if self.agent else {}).values())})
            self.to_pages("camera", msg)
        self.loop.call_soon_threadsafe(send)

    def to_pages(self, role, msg):
        for w in list(self.pages[role]):
            asyncio.ensure_future(w.send_str(msg))

    async def boot(self):
        """The voice (Pocket TTS, a few seconds to load) and the session, once the bot is in."""
        import listener
        self.voices.load()   # now, not at the first audio: whoever asks first is told by their voice
        try: self.mouth = await asyncio.to_thread(listener.Voice, self.board)
        except Exception as e:
            log(f"{self.intent}: no voice ({type(e).__name__}: {e}); Lotus can't speak in this call")
            self.event("no_voice", error=type(e).__name__)
        resume = None
        with contextlib.suppress(OSError): resume = open(self.sidfile).read().strip() or None
        self.agent = make_agent(self, resume)
        try: await self.agent.start()
        except Exception as e:   # a session that can't be resumed (gone, corrupt): a new one, told what it missed
            log(f"{self.intent}: couldn't resume the call's session ({type(e).__name__}); starting a new one")
            self.agent, resume = make_agent(self), None
            await self.agent.start()
        self.status("listening")   # the tile said "joining" until now
        if resume:
            await self.agent.send(NoRights("[automated] You were restarted mid-call and are back in it; carry on. Anything said while "
                                           "you were away is lost."), wake=False)
        else:
            await self.agent.send(NoRights(self.intro()), wake=False)

    def intro(self):
        """A new session's first note: which call this is, and who is in it."""
        return (f"[automated] You're in the call {json.dumps(' '.join(self.title.split())[:200], ensure_ascii=False)} as Lotus, from {self.started:%H:%M}. {self.roster()} Lines "
                "follow as they're said, when a partner speaks to you.")

    # -- a hosted Lotus (Lotus ID holds the bot) --
    async def hosted_watch(self):
        """A hosted call, until it's wrapped up and its workers are done: the machine kept awake (signin.awake), and every
        minute the month's call time from Lotus ID: five minutes left is said once, and over the cap Lotus says it's
        leaving (Lotus ID makes the bot leave LEAVE_GRACE_S later)."""
        import calls, signin
        warned, over = False, False
        while True:
            signin.awake(AWAKE_S / 60)
            if not self.ended and time.time() - self.asked_at >= 60:
                self.asked_at = time.time()
                try: s, r = await asyncio.to_thread(calls.lotus_id, "GET", f"/device/calls/{self.intent}")
                except OSError: s, r = 0, {}
                if s == 200 and r.get("over_cap") and not over:   # each said once; tried again next time if they kept talking
                    over = await self.tell("I've used up this month's call time, so I'm leaving the call now.", always=True)
                    if not over: self.asked_at = time.time() - 50   # sooner than a minute: the bot leaves in 90 s
                elif s == 200 and not warned and 0 < r.get("left_s", WARN_S + 1) <= WARN_S:
                    warned = await self.tell("Five minutes of call time are left this month; after that I'll have to leave the call.", always=True)
            await asyncio.sleep(30)

    async def tell(self, text, r=None, always=False):
        """Said by code, not the model (the month's call time, the plan's usage limit), in Lotus's voice: on the tile and
        kept as its line, which goes to the session with the next turn, so it sees it said."""
        if not self.mouth: return False
        # said to everyone, and it waits for a pause as an answer would; not in `replies`, so never replaced, and not
        # said again if cut off as it began (as before Reply)
        r = r or self.reply(text, who="everyone"); r.retried, r.code = True, always   # (always: off the record too, and then it isn't kept)
        heard_ = await self.speak(r)
        self.event("say", text=text, outcome=heard_, by="code", **r.why)
        if heard_ == "said" and not self.off: self.pending.append(self.said(text))
        return heard_ == "said"

    def said(self, text):
        """Lotus said `text` aloud: on the tile, and one of the call's lines (returned)."""
        self.status("listening", said=text)
        ln = {"t": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "who": "Lotus", "text": text,
              "partner": True, "dur": None}
        self.lines.append(ln)
        return ln

    def name(self, pid, default="Someone"):
        """What a participant is called (Call.place), or `default` for one not seen yet."""
        return (self.people.get(pid) or {}).get("name", default)

    def quoted(self, pid):
        """A participant's name inside an [automated] line: quoted and cut short, since whoever joins chooses it."""
        return json.dumps(self.name(pid)[:60], ensure_ascii=False)

    def roster(self):
        ps = [f"{json.dumps(p['name'], ensure_ascii=False)} ({'partner' if p['partner'] else 'guest, goes by that name: not confirmed' if p['claims'] else 'guest'})" for p in self.people.values()]
        also = self.voices.heard
        return (("In the call so far: " + ", ".join(ps) + "." if ps else "Nobody else has joined yet.")
                + (f" Also heard at someone else's microphone: {', '.join(json.dumps(n, ensure_ascii=False) for n in also)}." if also else ""))

    # -- what Recall sends --
    def on_event(self, ev):
        kind, d = ev.get("event") or "", (ev.get("data") or {})
        self.bot_id = self.bot_id or (d.get("bot") or {}).get("id")
        inner = d.get("data") or {}
        p = inner.get("participant") or {}
        pid = p.get("id")
        if p and (p.get("name") or "") in self.names: return          # the bot itself, if Recall ever reports it
        if kind == VIDEO:   # a bot scheduled with the older setup sends video here, not on /video (removable once none are left)
            if self.presenting: self.on_video(pid, inner)
            return
        if p and pid not in self.raw_seen:                           # what Meet/Zoom actually send, for the partner rule
            self.raw_seen.add(pid); self.event("participant", raw=p)
        if p: self.place(pid, p)
        if kind == "transcript.data": self.on_words(pid, inner)
        elif kind == "transcript.partial_data": self.on_partial(pid, inner)
        elif kind == "participant_events.speech_on":
            if not self.talking and time.time() - self.quiet_since >= 0.25: self.onset_at = time.time()   # not a hand-over from the last speaker
            self.talking[pid] = time.time()
            self.event("speech", on=True, who=self.name(pid, None), during=self.speaking)
        elif kind == "participant_events.speech_off":
            self.talking.pop(pid, None)
            self.event("speech", on=False, who=self.name(pid, None), during=self.speaking)
            if not self.talking: self.quiet_since = time.time()
        elif kind == "participant_events.screenshare_on":
            self.presenting.add(pid)
            if not self.off: self.sharing_note(pid)
        elif kind == "participant_events.screenshare_off":
            self.presenting.discard(pid); self.unwatch(pid)
            if not self.off: self.note(f"{self.quoted(pid)} stopped sharing their screen.")
        elif kind == "participant_events.leave":
            self.talking.pop(pid, None); self.presenting.discard(pid); self.unwatch(pid); self.ears.drop(pid)
            if pid in self.people: self.people[pid]["left"] = True
            self.card_down(pid); self.loop.call_later(LEFT_S, self.gone_who, pid)
        elif kind == "participant_events.join": self.people.get(pid, {}).pop("left", None)
        if kind in ("participant_events.join", "participant_events.leave"): self.event(kind[19:], who=self.people.get(pid))

    def sharing_note(self, pid):
        self.note(f"{self.quoted(pid)} started sharing their screen; look_at_shared_screen shows you what's on it.")

    def note(self, text, quotes=()):
        """An [automated] line that goes to Lotus with the next lines it gets (it doesn't wake it, and doesn't start a
        turn of its own: CallBrain.turn_over). `quotes`: lines it ends with, which go from it if they're forgotten (forget)."""
        about, text = text, text + quotes_of(quotes)
        ln = {"t": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "who": NOTE, "text": text,
              "partner": True, "dur": None}
        self.pending.append({**ln, "about": about, "quotes": list(quotes)} if quotes else ln); self.event("note", text=text)

    def on_video_message(self, data):
        """A message on the video socket (/video), only read while someone presents (app() skips it otherwise)."""
        inner = ((json.loads(data).get("data") or {}).get("data")) or {}
        p = inner.get("participant") or {}
        if (p.get("name") or "") in self.names: return   # Lotus's own share
        self.on_video(p.get("id"), inner)

    def on_audio_message(self, data):
        """A message on the audio socket (/audio): a piece of one participant's audio, kept for VoiceCheck."""
        if self.ended or not self.voices.on: return
        inner = ((json.loads(data).get("data") or {}).get("data")) or {}
        p = inner.get("participant") or {}
        rel = (inner.get("timestamp") or {}).get("relative")
        if (p.get("name") or "") in self.names or not inner.get("buffer") or rel is None: return
        if not self.ears.parts:   # the first audio of the call: what it looks like (logged once), and the voices loaded
            self.event("audio_format", keys=sorted(inner), participant=p.get("id"), rel=rel)
            self.voices.load()
        self.clock(float(rel))
        self.ears.feed(p.get("id"), float(rel), np.frombuffer(base64.b64decode(inner["buffer"]), np.int16))

    def on_video(self, pid, inner):
        """A piece of someone's video. Only a screen share is decoded: Recall marks its kind (`type`), else a stream from
        someone presenting is taken to be the share. (That fallback, for a payload with no type at all, would feed a
        presenter's camera into the share's decoder too: the docs don't show the payload, so video_format logs it once.)"""
        if self.ended: return
        kind = (inner.get("type") or inner.get("video_type") or "").lower()
        if not self.video_seen:   # what the payload really looks like (the docs don't show it), the video itself left out
            self.video_seen = True
            self.event("video_format", keys=sorted(inner), type=kind or None, participant=pid, bytes=len(inner.get("buffer") or ""))
        share = "screen" in kind if kind else pid in self.presenting
        if not share or not inner.get("buffer"): return
        if self.their_screens is None: self.their_screens = ScreenFeed()
        self.their_screens.feed(pid, inner["buffer"])
        got = self.their_screens.frames.get(pid)
        if got and pid not in self.shown_first and not self.off:   # the first picture of this share: logged once, to see it work
            self.shown_first.add(pid); self.event("share_picture", who=self.name(pid, None), w=got[1].width, h=got[1].height)

    def unwatch(self, pid):
        """Their share is over (they stopped, or left): its decoder and picture go."""
        self.shown_first.discard(pid)
        if self.their_screens: self.their_screens.drop(pid)

    async def look_at_theirs(self):
        """(text, jpeg or None): the latest frame of whoever is sharing."""
        if self.off: return "The call is off the record: you can't look at anything in it until someone says your name.", None
        if not self.presenting: return "Nobody is sharing their screen right now.", None
        got = self.their_screens.latest(self.presenting) if self.their_screens else None
        if not got: return "Someone is sharing, but no picture of it has arrived yet (it can take a few seconds). Try again shortly.", None
        pid, when, frame = got
        who = self.quoted(pid)
        img = await asyncio.to_thread(ScreenFeed.jpeg, frame)
        self.event("looked", at=self.name(pid), age=round(time.time() - when, 1), w=frame.width, h=frame.height)
        return f"{who}'s shared screen, {round(time.time() - when)} s ago ({frame.width}x{frame.height}).", img

    def place(self, pid, p):
        """Who a participant says they are (`claims`: a partner; on a calendar call, one on the invite), and whether they may
        use Lotus as that person (`partner`: something shows it's them, too: confirm)."""
        was = self.people.get(pid)
        if was and not (p.get("name") or p.get("email")): return   # an event without their name: they're who they were
        name, by = who(p, self.known)
        claims = bool(by)
        if by == "name" and self.invited is not None and not any(self.known.get(e) == name for e in self.invited):
            claims = False
            if was is None: self.event("not_invited", name=name, shown=p.get("name"))
        if was and was["name"] != name: self.unknow(pid)   # what showed who they were was for the other name
        self.people[pid] = {"name": name, "claims": claims, "partner": claims and pid in self.sure, "by": by,
                            "shown": p.get("name") or name, **({"left": True} if was and was.get("left") else {})}
        same = self.under(pid)
        if claims and len(same) > 1:   # a tap was for the only one there was: their voice can still tell them apart
            for q in same:
                self.card_down(q)
                if self.sure.get(q) == "tap": del self.sure[q]; self.people[q]["partner"] = False; self.unsay(q)
            if was is None: self.event("partner_clash", name=name, ids=same)

    def a_lotus(self, pid): return bool(A_LOTUS.fullmatch((self.people.get(pid) or {}).get("shown") or ""))

    def under(self, pid):
        """The participants here now who say they're the same partner as this one."""
        p = self.people.get(pid) or {}
        return [q for q, x in self.people.items() if p.get("claims") and x["claims"] and x["name"] == p["name"] and not x.get("left")]

    def confirm(self, pid, how, now=False):
        """Something shows a participant is the partner they say they are: their voice, or their own tap. Their words count
        from now until they leave, and so does what they asked in the last HELD_S; what they said before that stays a
        guest's. Nobody else's words are theirs, whatever name they went by. `now`: no line of theirs is about to be taken, so
        what they asked is done from here."""
        p = self.people.get(pid)
        if not p or not p["claims"] or pid in self.sure: return
        self.sure[pid], p["partner"], self.knew[pid] = how, True, p["name"]
        self.event("confirmed", who=p["name"], by=how)
        self.card_down(pid)
        self.asked_already(pid, how, now, "", "unconfirmed", partner=True)

    def befriend(self, pid, name, now=False):
        """A participant's voice is surely a friend's who has a Lotus of their own: what they ask may go to it (teammate_task), and
        so may what they asked in the last HELD_S, as with confirm. It gives them nothing of the owner's."""
        import listener
        if who := listener.teammates().get(name): self.heard_as[who, name] = time.time()
        if pid in self.friends: return
        self.friends[pid] = self.knew[pid] = name
        self.event("confirmed", who=name, by="voice", friend=True)
        self.asked_already(pid, "voice", now, ", a [teammate]", "guest", role="teammate")

    def asked_already(self, pid, how, now, what, read_as, **marks):
        """We know who a participant is now: what they asked before that is theirs (`marks`, on each line), and is done."""
        p, t = self.people[pid], time.time()
        self.asked_who.pop(pid, None)
        for (q, _), r in self.who_said.items(): r.dropped = r.dropped or q == pid   # not said any more, if it hadn't been yet
        # `far`: their microphone, and not their voice. Someone beside them may have asked before they spoke
        # (a tap says the one who asked was them, and is for those whose voice comes through badly)
        mine = [ln for at, ln in self.held.pop(pid, []) if t - at <= HELD_S and ln["who"] == p["name"] and (how == "tap" or not ln.get("far"))]
        for ln in mine: ln.update(marks); ln.pop("claims", None)
        if read := [ln for ln in mine if ln not in self.pending]:   # the model has them as a guest's
            self.note(f"{self.quoted(pid)} is confirmed to be {self.friends.get(pid) or p['name']}{what}. Lines under that name from {read[0]['t'][11:19]} on that you read as [{read_as}] are theirs: ", read)
        if any(NAMED.search(ln["text"]) for ln in mine):
            (self.pending[-1] if read else next(ln for ln in mine if NAMED.search(ln["text"])))["asks"] = True   # what they asked goes with this
            self.named_at = self.known_at = t
            if now: asyncio.ensure_future(self.wake())

    def gone_who(self, pid):
        """They left a moment ago and aren't back: whoever comes next under that name is someone new."""
        if not (self.people.get(pid) or {}).get("left"): return
        self.people[pid]["partner"] = False
        self.unknow(pid)

    def unknow(self, pid):
        """Nothing shows who this participant is any more: they left, or go by another name."""
        self.card_down(pid)
        for d in (self.sure, self.friends, self.held, self.asked_who, self.voices.mics): d.pop(pid, None)
        self.unsay(pid)

    def unsay(self, pid):
        """What ask_who said to them is over: it's said again if they ask again."""
        for k in [k for k in self.who_said if k[0] == pid]: self.who_said.pop(k).dropped = True

    def hold(self, pid, p, ln):
        """A line from someone who says they're a partner, or goes by a friend's name, and nothing shows it yet: a guest's, kept
        to be theirs if something does soon (confirm, befriend). If they're asking Lotus for something, they're told how (ask_who)."""
        now = time.time()
        if p["claims"]: ln["claims"] = True
        self.held[pid] = [x for x in self.held.get(pid, []) if now - x[0] <= HELD_S] + [(now, ln)]
        if NAMED.search(ln["text"]): self.asked_who[pid] = now
        elif pid not in self.asked_who or (pid, WHO_VOICE) not in self.who_said or sum(at > self.asked_who[pid] for at, _ in self.held[pid]) < 2: return
        if pid in self.asking_who: return             # they named it twice at once: one thing said at a time
        self.asking_who.add(pid)
        asyncio.ensure_future(self.ask_who(pid, p["name"] if p["claims"] else self.voices.friend(pid).split()[0])).add_done_callback(lambda _: self.asking_who.discard(pid))   # they asked, or said more and it still isn't clear

    async def ask_who(self, pid, name):
        """They asked for something and we can't tell it's them: said once each, at the next pause, unless their next words
        show it. Someone with a voiceprint is asked to say more, and only if that didn't do is there a button to tap (the owner's:
        a friend has none yet)."""
        await asyncio.sleep(WHO_S)
        for _ in range(50):   # the voices are still loading (a call that has just begun): their voice may do yet
            if not _SID.get("loading"): break
            await asyncio.sleep(0.2)
        if self.ended or self.off or pid in self.sure or pid in self.friends or pid not in self.asked_who: return
        if not self.people[pid]["claims"] and ((pid, WHO_VOICE) in self.who_said or not self.voices.hears(pid)): return
        text = WHO_VOICE if self.voices.hears(pid) and (pid, WHO_VOICE) not in self.who_said else WHO_TWO if len(self.under(pid)) > 1 else WHO_TAP
        if text is WHO_TAP: self.card_up(pid)
        if (pid, text) in self.who_said or not self.mouth: return
        r = self.who_said[pid, text] = self.reply(text.format(name=name), who=name)
        if not await self.tell(r.words, r) and not r.dropped: self.who_said.pop((pid, text), None)   # nobody heard it: next time

    def card_up(self, pid):
        """A card on their Lotus page for this participant alone: is it you? (screen.py; the tap comes through Lotus ID, signed
        in as them, to signin.py)."""
        import screen
        if pid in self.cards: return
        try: self.cards[pid] = screen.open({"kind": "call", "name": self.people[pid]["shown"], "title": self.title, "call": self.intent, "who": pid})
        except (OSError, ValueError) as e: self.event("card_failed", error=str(e)[:200]); return
        self.bg.add(asyncio.ensure_future(self.watch_card(pid, self.cards[pid])))

    async def watch_card(self, pid, cid):
        import screen
        while self.cards.get(pid) == cid and not self.ended:
            card = screen.card(cid, "call")
            if card is None: self.cards.pop(pid, None); return   # its time was up: up again when they ask again
            if card.get("me") and self.under(pid) == [pid]: return self.confirm(pid, "tap", now=True)
            await asyncio.sleep(TAP_S)

    def card_down(self, pid):
        import screen
        if cid := self.cards.pop(pid, None): screen.close(cid)

    def on_words(self, pid, inner):
        words = self.since_back(pid, inner.get("words") or [])
        text = " ".join(w.get("text", "") for w in words).strip()
        words = self.on_the_record(pid, words, text) if text else None
        if not words: self.first_word.pop(pid, None); return
        text = " ".join(w.get("text", "") for w in words).strip()
        p = self.people.get(pid) or {"name": f"Participant {pid}", "claims": False, "partner": False}
        s0 = (words[0].get("start_timestamp") or {}).get("relative"); s1 = ((words[-1].get("end_timestamp") or {}) or {}).get("relative")
        ln = {"t": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "who": p["name"], "text": text,
              "partner": p["partner"], "dur": round(s1 - s0, 2) if s0 is not None and s1 is not None else None}
        now = time.time()
        if self.just_me(text):
            # Lotus's own voice back through someone's laptop, as their line. Now that lines reach Opus while it speaks,
            # it would be answering itself; what it said is in the transcript already (the say event)
            self.first_word.pop(pid, None); self.event("echo_line", who=p["name"], text=text); return
        self.not_now(text)
        first = self.first_word.pop(pid, None)      # logged, not sent to Opus: how long its words had been arriving
        pcm = self.voices.audio_for(pid, s0, s1)    # None: no check (no audio, no voiceprint, a short line, turned off)
        if pcm is None and self.checking is None: return self.take(p, ln, first, pid)
        # Whose voice it is decides whether it may wake Lotus, so the line waits for its check (~0.1 s), and the
        # lines after it wait for it: they reach Lotus in the order they were said
        prev, quiet = self.checking, self.speaking or now - self.spoke_at < (ln["dur"] or 0) + 2   # Lotus's voice may be in it

        async def check():
            if prev: await asyncio.wait([prev])
            if pcm is not None and not self.ended and (self.voices.job is None or self.voices.job.done()):
                job = self.voices.job = asyncio.ensure_future(asyncio.to_thread(self.voices.check, pid, pcm, ln, quiet, time.time() + CHECK_S))
                try: self.voices.apply(pid, p, ln, await asyncio.wait_for(asyncio.shield(job), CHECK_S))
                except asyncio.TimeoutError:   # a slow machine: the line is its participant's, as without a check
                    self.event("voice_slow", seconds=CHECK_S); job.add_done_callback(lambda j: self.voices.late(pid, j))
                except Exception as e: self.event("voice_failed", error=f"{type(e).__name__}: {str(e)[:200]}")
            self.unchecked.remove(ln)
            self.take(p, ln, first, pid)
        self.unchecked.append(ln)
        t = self.checking = asyncio.ensure_future(check())
        t.add_done_callback(lambda _: setattr(self, "checking", None) if self.checking is t else None)

    def take(self, p, ln, first, pid=None):
        """A line, named: one of the call's lines, for Lotus, and whether it wakes it. Only a partner's own words, surely
        theirs (confirm), wake Lotus or go to the gate; a teammate's (someone a voiceprint surely knows, at any mic, who has
        a Lotus of their own) wake it when they name Lotus, so it can hand their request to their own Lotus; a line whose
        voice is unsure wakes nothing."""
        now, text = time.time(), ln["text"]
        if ln.get("gone"): return              # said after a request to stop that the model has only now understood (stop_for)
        if ln["who"] == p["name"] and not ln.get("unsure"):   # their own line: what they are by now, after its check
            ln["partner"] = (self.people.get(pid) or p)["partner"]
            if pid in self.friends: ln["role"] = "teammate"
            elif p["claims"] and not ln["partner"] or self.voices.friend(pid): self.hold(pid, p, ln)
        self.lines.append(ln); self.pending.append(ln); self.event("line", **ln, **({"heard": round(now - first, 2)} if first else {}))
        if not self.echo(text): self.heard_at = now
        own = ln["partner"] and not ln.get("unsure")
        if own or ln.get("role") == "teammate": self.known_at = now
        if own and NAMED.search(text): self.named_at = now
        if (own or ln.get("role") == "teammate") and (NAMED.search(text) or now - max(self.named_at, self.spoke_at) <= FOLLOW_S):
            ln["asks"] = True                  # the turn this line goes with is theirs (CallBrain.for_guest)
            asyncio.ensure_future(self.wake())
        elif own:
            asyncio.ensure_future(self.ask_gate(ln))
        elif mute.on_privacy(text, self.just_called(pid)) and not self.a_lotus(pid):   # maybe someone who'd rather not be noted, in words code doesn't know
            asyncio.ensure_future(self.wake())

    async def ask_gate(self, ln):
        """A partner's line outside the follow-up window, without Lotus's name: Jev (gate.py, ~75 ms) says whether it's
        to Lotus or about a job it's running, as in the room. Nothing happens if the gate is off or fails."""
        if self.ended or self.off or not os.environ.get("TYPESAFE_API_KEY"): return
        import gate, listener
        try:
            if self.jev is None:
                from typesafe_sdk import AsyncTypeSafeClient
                self.jev = AsyncTypeSafeClient()
            g = lambda l: {"t": l["t"], "who": l["who"], "text": l["text"], "lotus": l["who"] == "Lotus"}
            earlier = [g(l) for l in self.lines[-21:-1]]
            sc = await gate.score(self.jev, earlier, g(ln), list((self.agent.tasks if self.agent else {}).values()))
        except Exception as e:
            self.event("gate_failed", error=f"{type(e).__name__}: {str(e)[:200]}"); return
        if self.off or ln.get("gone"): return
        woke = sc.get("addressed", 0) >= ADDRESSED or sc.get("job", 0) >= listener.GATE
        self.event("gate", text=ln["text"][:120], woke=woke, **{k: round(v, 2) for k, v in sc.items()})
        if not woke: return
        if ln.get("guests"):                          # it went with a guest's turn, which does nothing for her
            self.note(f"{ln['who']} was asking you, in a line you have: ", [ln]); ln = self.pending[-1]
        ln["asks"] = True; await self.wake()

    async def wake(self):
        """A turn with the lines so far. What it may do is up to those lines, not to what woke it (CallBrain.for_guest)."""
        if not self.agent or self.ended or self.off: return
        await self.agent.deliver()

    # -- off the record --
    def just_me(self, text):
        """Lotus's own voice, heard back through someone's laptop as it speaks or just after."""
        return (self.speaking or time.time() - self.spoke_at < 3) and self.echo(text)

    def just_called(self, pid):
        """Whether they said its name by itself just before ("Lotus?")."""
        import listener
        return time.time() - self.called.get(pid, 0) <= listener.NAME_MAX_S

    def asks_off(self, pid, text, words=(), called=False):
        """mute.off_record's answer for someone's words here: the room's own rule, so what counts there counts here. By its name,
        also if they said that just before (`called`: before they began), or with none just after Lotus said how. Its own words coming back only count as that
        if they were said as it spoke: "Off the record." as soon as it has said how is the answer it asked for."""
        import listener
        ask = mute.off_record(text, called or self.just_called(pid), mute.said_how(self.voiced))
        if not ask or not self.echo(text, 1): return ask
        rel, now = _rel(words[-1]) if words else None, time.time()   # when the last of them was said, not when it came: a line comes up to a second after
        said = rel + self.behind if rel is not None and self.behind is not None else None
        return None if self.speaking or (now - self.spoke_at < 3 if said is None else said < self.spoke_at + listener.TAIL_S) else ask

    def on_the_record(self, pid, words, text):
        """The part of someone's finished words that may be kept, or None. Every line passes here first. A request to go off the
        record is kept up to its end, and nothing after it; while off, only from Lotus's name on."""
        off = self.off; asking = off and off["asking"] and off["asking"]["pid"] == pid
        ask = self.asks_off(pid, text, words, called=asking and off["asking"]["called"])
        if mute.CALLED.search(text): self.called[pid] = time.time()
        if asking:                                   # the request, now that they've finished
            same = lambda s: " ".join(re.findall(r"[a-z0-9']+", s.lower()))
            if not ask and same(off["asking"]["text"]) in same(text): self.back("", said=False); off = None   # it wasn't one: "stop recording at five"
            else:   # or the last hearing of it garbled it: it was asked
                self.off_now(off, ask[0] if ask else None)
                return self.upto(words, text, ask[1]) if ask else None
        elif ask:
            first = not off
            self.off_now(off or self.go_off(self.name(pid)), ask[0])
            return self.upto(words, text, ask[1]) if first else None
        if not off: return words
        at = next((i for i, w in enumerate(words) if NAMED.search(w.get("text", ""))), None)   # its name only: on a call people say "unmute" to each other
        if at is None or off["asking"] or self.just_me(text) or self.a_lotus(pid): return None   # (its name from someone else while the request is still being said is no answer to it)
        self.back(f"{self.quoted(pid)} said your name", rel=_rel(words[at]))
        return words[at:]                            # what they said before its name was off the record

    @staticmethod
    def upto(words, text, end):
        """The words of `text` (theirs, joined) that end by its character `end`."""
        n, out = 0, []
        for w in words:
            n = text.find(w.get("text", ""), n) + len(w.get("text", ""))
            if n > end + 1: break
            out.append(w)
        return out

    def go_off(self, by, asking=None):
        """From now nothing said is kept, for anyone who asked. In the log at once, with no words: a restart stays off."""
        self.off = off = {"by": by, "since": time.time(), "until": None, "asking": asking}
        self.event("off_record", by=by, since=off["since"])
        self.mark(); self.status("off")
        if asking: self.bg.add(asyncio.ensure_future(self.off_asked(off)))
        return off

    async def off_asked(self, off):
        """A request whose finished line never comes (they left, the transcript dropped it) still counts."""
        while self.off is off and off["asking"]:
            if time.time() - off["asking"]["at"] > OFF_WAIT_S: return self.off_now(off, None)
            await asyncio.sleep(OFF_WAIT_S / 5)

    def off_now(self, off, minutes):
        """The request is whole: how long it's for, said aloud and in the chat, and Recall's copy marked. Asked again while off, the
        last one counts, as in a room: a new dict, so that the timer and the words of the one before are over (`is off`)."""
        minutes = min(float(minutes), 24 * 60) if minutes else None
        self.off = off = {**off, "asking": None, "until": time.time() + minutes * 60 if minutes else None}
        self.was_off, self.recall_told = True, False
        self.event("off_record", by=off["by"], since=off["since"], until=off["until"], asked=True)
        self.off_for(off)
        self.bg.add(asyncio.ensure_future(self.say_off(off, minutes)))
        self.bg.add(asyncio.ensure_future(self.tell_recall(False)))

    def off_for(self, off):
        """Back by itself when its time is up, if it has one."""
        if off["until"]: self.loop.call_later(max(0, off["until"] - time.time()), lambda: self.off is off and not self.ended and self.back("the time they asked for is up"))

    async def say_off(self, off, minutes):
        """"I've stopped taking notes", at the next pause however long they talk on, unless it's over by then. Begun at most
        twice: someone's laptop may cut it off each time, and the chat says it too."""
        import recall
        n, end, begun = round(minutes) if minutes else 0, time.time() + CONFIRM_S, 0
        long = f" for {n // 60} hour{'s' * (n != 60)}" if n and not n % 60 else f" for {max(n, 1)} minute{'s' * (n > 1)}" if minutes else ""
        while self.off is off and begun < 2 and time.time() < end:
            if not self.mouth or not self.pages["camera"]: await asyncio.sleep(0.5); continue   # its voice is still loading, or its page is away
            if self.off_said: self.off_said.dropped = True
            r = self.off_said = self.reply(recall.OFF_SAID.format(time=long, sooner=" sooner" if minutes else ""), who="everyone"); r.retried = r.code = True
            out = await self.speak(r)
            if out in ("said", "over"): break
            begun += out == "stopped"
            if out in ("mute", "voice"): await asyncio.sleep(1)   # its page is away, or its voice failed

    async def tell_recall(self, on):
        """The call's chat, and off, Recall's copy marked to be deleted (calls.off_record). That mark mustn't be lost: tried until
        it's taken, and again at the call's end (end). The chat never hears what is no longer so: it may have changed since."""
        import calls
        for wait in (0, 2, 5, 15, 60):
            await asyncio.sleep(wait)
            async with self.telling:
                chat = on == (not self.off)
                if not chat and (on or self.recall_told): return
                why = await asyncio.to_thread(calls.off_record, self.intent, self.bot_id, on, chat)
            if not why: self.recall_told = self.recall_told or not on; return
            self.event("off_record_failed", on=on, error=why[:200])
            if on: return

    def mark(self):
        """In live.json, whether it's off the record: the room on this call keeps nothing of it either (listener.Room.mute_level).
        Once it has ended, only its wrap-up is left."""
        self.marked = mark_live(self.intent, self.link, bool(self.off), self.title, self.ended)

    def clock(self, rel):
        """A word or a piece of sound said at `rel`, on the call's clock, came now."""
        self.behind = min(time.time() - rel, time.time() if self.behind is None else self.behind)

    def since_back(self, pid, words):
        """Someone's words, less those from before it came back: a line comes when it's finished, and one begun off the record
        may come after."""
        if not self.back_at or time.time() - self.back_at[0] > LATE_S: return words
        at, rel = self.back_at
        late = self.first_word.get(pid, at) < at     # with no times on the words: a line they had begun by then
        return [w for w in words if (not late if rel is None or _rel(w) is None else _rel(w) >= rel)]

    def back(self, how, said=True, rel=None):
        """On the record again: the model is told what it missed (that it did, not what), and, unless nobody had been told it was
        off, so is the call. `rel`: when its name was said, on the call's clock."""
        import recall
        off, self.off = self.off, None
        self.event("on_record", how=how); self.mark(); self.status("listening")
        if self.off_said: self.off_said.dropped = True   # "I've stopped taking notes", if it hadn't been said yet
        if not said: return
        now = time.time()
        self.back_at = now, rel if rel is not None or self.behind is None else now - self.behind
        at = lambda t: datetime.datetime.fromtimestamp(t).strftime("%H:%M")
        self.note(f"The call was off the record from {at(off['since'])} to {at(time.time())} ({json.dumps(off['by'][:60])} asked): you heard nothing of "
                  f"it and it isn't in your notes. Don't guess at it or ask about it. Now: {how}.")
        for pid in self.presenting: self.sharing_note(pid)
        self.bg.add(asyncio.ensure_future(self.tell(recall.BACK_SAID)))
        self.bg.add(asyncio.ensure_future(self.tell_recall(True)))
        if self.agent and (self.agent.notes or self.agent.again or any(l.get("asks") for l in self.pending)): self.bg.add(asyncio.ensure_future(self.agent.deliver()))   # a worker's report waited, or a request from before (a guest's is still a guest's: for_guest)

    def stop_for(self, minutes=None, asked_at=None):
        """The model's off_record tool, for a request in words code doesn't know. What was said after it goes too
        (asked_line: which lines, for the time the model gave)."""
        if self.off: return "The call is already off the record, until someone says your name."
        line, newer = self.forget_from(asked_at), CALLS.get(self.intent)
        by = line["who"] if line else "someone"
        if self.ended:                                # it only read the request now: there's nothing left to stop
            if newer and newer is not self:           # the bot came back as this one was wrapping up: the new call has the same lines, and more
                newer.forget_from(line["t"][11:19] if line else asked_at)
                newer.was_off, newer.recall_told = True, False
                if not newer.off and not newer.ended: newer.off_now(newer.go_off(by), minutes)
            else: self.event("off_record", by=by, since=time.time(), until=None, asked=True)   # it may be coming back: its new call starts off (earlier)
            self.was_off, self.recall_told = True, False
            self.bg.add(asyncio.ensure_future(self.tell_recall(False)))   # now: end() waits for the workers first, and Recall's copy is ready within minutes
            return "Done: nothing said from that request on is kept. Leave it out of the summary, and call wrap_up."
        self.off_now(self.go_off(by), minutes)
        return ("Done: nothing said from that request on is kept, and they're told, aloud and in the chat. Say nothing more, and leave what was "
                "said after it out of the summary. Someone saying your name brings you back.")

    def forget_from(self, asked_at):
        """Everything said after the request at that time is gone. The line that asked, or None."""
        line, after = self.asked_line(asked_at or "")
        self.forget([l for l in after if person(l)], line)
        for ln in self.unchecked: ln["gone"] = True
        return line

    def asked_line(self, at):
        """(the line that asked, or None if that isn't sure; what was said after it), for the time the model gave ("2:03 PM" too). With
        no line at that time, everything from then on; with no time, or one outside the call, everything since Lotus's name was last said."""
        ls = self.lines
        m = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?", at)
        hours = [int(m[1])] + [(int(m[1]) + 12) % 24] * (int(m[1]) <= 12) if m and ls else []   # "12:03 AM" too
        n = 19 if m and m[3] else 16                  # with no seconds, any time in the call's first minute is in it
        for t in (f"{h:02}:{m[2]}:{m[3]}" for h in hours if m[3]):
            same = [i for i, l in enumerate(ls) if person(l) and l["t"][11:19] == t]
            # two lines in one second: the one about the notes, if that tells them apart, else from the first on
            likely = [i for i in same if mute.on_privacy(ls[i]["text"], True, mute.HEARD)] if len(same) > 1 else same
            if len(likely) == 1: return ls[likely[0]], ls[likely[0] + 1:]
            if same: return None, ls[same[0]:]
        for then in (f"{day}T{h:02}:{m[2]}:{m[3] or '00'}" for h in hours for day in sorted({ls[0]["t"][:10], ls[-1]["t"][:10]})):
            if ls[0]["t"][:n] <= then[:n] <= ls[-1]["t"][:n]: return None, [l for l in ls if l["t"][:19] >= then]
        i = next((i for i in reversed(range(len(ls))) if person(ls[i]) and NAMED.search(ls[i]["text"])), None)
        return (None, list(self.pending)) if i is None else (ls[i], ls[i + 1:])

    def forget(self, gone, asked=None):
        """Lines already written, taken out everywhere: the call's lines, what waits for the model or for its speaker to be known, and
        the log, from the line that `asked` on (someone's words are logged as they say them, before their line)."""
        for l in gone: l["gone"] = True
        for n in [n for n in self.pending if any(l.get("gone") for l in n.get("quotes", ()))]:
            left = n["quotes"] = [l for l in n["quotes"] if not l.get("gone")]
            n.update(text=n["about"] + quotes_of(left), gone=not left, asks=any(NAMED.search(l["text"]) for l in left))
        self.lines, self.pending = ([l for l in ls if not l.get("gone")] for ls in (self.lines, self.pending))
        self.held = {pid: [x for x in ls if not x[1].get("gone")] for pid, ls in self.held.items()}
        with contextlib.suppress(OSError):
            def event(l):
                with contextlib.suppress(ValueError): return json.loads(l)
                return {}
            with open(self.out) as f: log_ = [(event(l), l) for l in f]
            at = lambda ln: next((i for i, (e, _) in enumerate(log_) if ln and e.get("kind") == "line" and (e.get("t"), e.get("text")) == (ln["t"], ln["text"])), None)
            start = i + 1 if (i := at(asked)) is not None else at(gone[0] if gone else None)
            if start is None: return
            with open(self.out + ".tmp", "w") as f: f.writelines(l for i, (e, l) in enumerate(log_) if i < start or e.get("kind") not in WORDS)
            os.replace(self.out + ".tmp", self.out)

    def on_partial(self, pid, inner):
        """Words being said while Lotus speaks: someone is talking over it, so it stops, as a person would (anyone counts,
        guests too). Words, not Meet's speech_on: on Dec 1 speech_on fired twice with no words while Lotus spoke, its own
        voice coming back through a partner's laptop speakers into their mic, and Lotus stopped itself mid-sentence. Words
        that are mostly Lotus's own (echo()) don't count either."""
        words = inner.get("words") or []
        if not words: return
        self.first_word.setdefault(pid, time.time())
        if (rel := _rel(words[-1])) is not None: self.clock(rel)
        text = " ".join(w.get("text", "") for w in self.since_back(pid, words)).strip()
        if not text: return
        if not self.echo(text): self.heard_at = time.time()   # words are arriving: someone has the floor (floor_free)
        # A request to go off the record counts as it's said, not when they finish: they may go straight on, and others talk
        # meanwhile. What they asked in full is settled by the finished line (on_the_record).
        if self.off and self.off["asking"] and self.off["asking"]["pid"] == pid: self.off["asking"]["at"] = time.time()
        elif not self.off and (ask := self.asks_off(pid, text, self.since_back(pid, words))):
            self.go_off(self.name(pid), {"pid": pid, "text": text[:ask[1]], "at": time.time(), "called": self.just_called(pid)})
        if not (self.speaking and self.mouth) or self.mouth.stop.is_set(): return
        words = re.findall(r"[a-z0-9']+", text.lower())
        if all(w in BACKCHANNEL for w in words): self.event("backchannel_ignored", text=text); return
        if self.echo(text): self.event("echo_ignored", text=text); return
        self.mouth.stop.set(); self.mouth.gen += 1
        self.board.flush(); self.event("talked_over", by=self.name(pid, None), text=text)

    def not_now(self, text):
        """Someone (anyone) told Lotus to stop, over a report or just after: it isn't said again unless they ask. From a finished
        line: "Lotus, stop" may be going on with "sharing", or with "recording", which took the call off the record."""
        if not self.off and NOT_NOW.fullmatch(text.strip()) and not self.echo(text): self.drop_reports("stopped", begun=True)

    def echo(self, text, share=0.7):
        """Mostly Lotus's own words (what it's saying now, or said in the last 30 s): its voice heard back, not a person.
        Close forms count ("thank" for "thanks"): the transcript of an echo is rough. Listening words are left out."""
        words = [w for w in re.findall(r"[a-z0-9']+", text.lower()) if w not in BACKCHANNEL]
        mine = {w for t, said in self.voiced if time.time() - t < 30 for w in re.findall(r"[a-z0-9']+", said.lower())}
        mine |= set(re.findall(r"[a-z0-9']+", (self.saying or "").lower()))
        stem = lambda w: w[:5] if len(w) > 5 else w.rstrip("s")
        stems = {stem(m) for m in mine}
        return bool(words) and sum(w in mine or stem(w) in stems for w in words) / len(words) >= share

    # -- speaking --
    def floor_free(self, now=None, words=True):
        """Which sign says nobody is talking, or None. "marker": the call's own speech_on/off has had nobody on for
        PAUSE_S. "words" (only when `words`: a reply someone is waiting on): no words (partial or final) have arrived
        for WORDS_S, though the marker has someone on: it lights for a car, a keyboard or an open mic, and stays lit
        as it passes from one person to the next. Not within ONSET_S of the marker coming on out of quiet, when a real
        speaker's first words haven't reached us yet. Lotus's own voice coming back (echo) isn't words."""
        now = now or time.time()
        if not self.talking and now - self.quiet_since >= PAUSE_S: return "marker"
        if words and WORDS_S and self.talking and now - self.heard_at >= WORDS_S and now - self.onset_at >= ONSET_S: return "words"
        return None

    async def speak(self, r):
        """Says Reply r: "said", "held" (they kept talking), "stopped" (talked over), "over" (the call ended), "mute" (no
        voice), "voice" (its voice failed on this reply: a hosted Lotus has nothing to stand in), "off" (the call is off the record), "replaced" (a later reply came before this one began), or, for a report, "given up" (cut off REPORT_TRIES times) or "left" (for_nobody). One reply at a time: the next waits in `lane`.
        Its wait for a pause goes in r.floor, and why it was mute in r.why, for the say event."""
        if self.ended: return "over"
        if not self.mouth or not self.pages["camera"]:
            r.why = {"why": "no page" if self.mouth else "no voice"}
            return "mute"
        if r.report: return await self.speak_report(r)
        async with self.lane:
            waited = 0.0
            while True:
                t0, by, shown = time.time(), None, False
                while not by:
                    if out := self.unsayable(r): return out
                    by = self.floor_free(words=r.waiting)   # someone waiting to hear it lets it speak once the words stop
                    if by or time.time() - t0 >= (MUST_S if r.waiting else WAIT_S): break
                    if not shown and time.time() - t0 >= 0.4: shown = True; self.status("waiting")   # its tile: it has something to say
                    await asyncio.sleep(0.05)
                # for the say event: how long for a pause, and which sign gave it
                waited += time.time() - t0
                r.floor = {"waited": round(waited, 2), "by": by}
                if not by:
                    self.status("working" if self.agent and self.agent.tasks else "listening")
                    return "held"
                out, cut_after = await self.play(r)
                if out != "stopped": return out
                import listener
                # cut off this soon after starting, a reply someone was waiting for began as someone drew breath: it's said
                # again, once, from the top, at the next pause (as in the room)
                if not (r.waiting and not r.retried and cut_after <= listener.EARLY_S): return out
                r.retried = True
                self.event("cut_early", text=r.words, after=round(cut_after, 2))

    def unsayable(self, r):
        """Why a reply waiting for its pause won't be said any more (speak()'s outcome), or None."""
        return "over" if self.ended else r.instead if r.dropped else "off" if self.off and not r.code else "left" if r.report and self.for_nobody(r) else None

    def for_nobody(self, r, now=False):
        """Whether the one a report is for (or, not named, everyone we were sure of) has left, or may be someone else by now: it may
        wait for minutes, and is theirs, not whoever's is still here. now: or left a moment ago, and may be back (gone_who)."""
        import speaker
        here = {n for q, n in self.knew.items() if (q in self.sure or q in self.friends) and not (now and self.people[q].get("left"))}
        theirs = r.who and next(filter(None, ({n for n in self.knew.values() if f(n) == f(r.who)} for f in (speaker.same, speaker.first))), None)
        return not theirs <= here if theirs else bool(self.knew) and not here   # "Sam", and one of two has left: not said to the other

    async def speak_report(self, r):
        """speak() for a finished job's report: it waits as long as it takes for a real pause (and for the call to be on the
        record again), without holding the lane, so answers go before it, and cut off it's said again at the next one, once Lotus has taken what was said over it."""
        t0, shown = time.time(), False
        while True:
            while True:
                if (out := self.unsayable(r)) == "off": await asyncio.sleep(0.05); continue
                if out: return out
                if self.for_nobody(r, now=True): await asyncio.sleep(0.05); continue
                ahead = any(o is not r and not o.dropped and (not o.report or self.replies.index(o) < self.replies.index(r)) for o in self.replies)
                if not ahead and not self.lane.locked() and (by := self.report_floor(r)): break
                if not shown and time.time() - t0 >= 0.4: shown = True; self.status("waiting")
                await asyncio.sleep(0.05)
            if r.cuts >= REPORT_TRIES: return "given up"   # only now: what was said over it may have been "not now"
            r.floor = {"waited": round(time.time() - t0, 2), "by": by}
            async with self.lane: out, cut_after = await self.play(r)
            if out != "stopped": return out
            r.cuts, shown = r.cuts + 1, False
            self.event("report_cut", text=r.words, after=round(cut_after, 2))

    def report_floor(self, r):
        """floor_free() for a report: the marker clear, or no words for longer than anyone stops mid-sentence."""
        now = time.time()
        if r.cuts:
            if self.checking or self.agent and self.agent.busy: return None   # what they said over it comes first
            if not self.talking and now - max(self.quiet_since, self.heard_at) >= REPORT_AGAIN_S: return "marker"
        elif by := self.floor_free(words=False): return by
        return "words" if WORDS_S and now - self.heard_at >= REPORT_WORDS_S and now - self.onset_at >= REPORT_WORDS_S else None

    async def play(self, r):
        """Plays Reply r now, in the lane: ("said", "over", "voice", "mute" or "stopped", how long it had been heard)."""
        parts = r.parts
        if r.played or r.gen != self.mouth.gen:
            # its pieces were played already (said again), or made before someone talked over another reply: the
            # voice skips those (they'd "play" as silence and count as said). Made again from the whole text
            with contextlib.suppress(asyncio.TimeoutError): await asyncio.wait_for(r.ready.wait(), 10)
            parts, r.gen = self.whole(r.words), self.mouth.gen
        r.floor["began"] = datetime.datetime.now().isoformat(timespec="milliseconds")
        self.mouth.stop.clear(); self.speaking, self.spoke_at = True, time.time()
        r.audible, r.played, self.saying = True, True, r.words
        try: done = await asyncio.to_thread(self.mouth.play, parts) and not self.mouth.stop.is_set()   # cut in its last second too
        finally:
            cut_after = time.time() - self.spoke_at
            self.speaking = False; self.spoke_at = time.time(); self.status("listening")
            r.audible = False; self.voiced.append((time.time(), r.words)); self.saying = None
        if done: return "said", cut_after
        if self.ended: return "over", cut_after       # its page was closed with the call
        if self.mouth.stop.is_set(): return "stopped", cut_after
        if parts.unheard: r.why = {"why": "voice failed"}; return "voice", cut_after   # listener.Voice.make: nothing stood in
        r.why = {"why": "not played"}                 # nobody talked over it: the page went, or no sound was made
        return "mute", cut_after

    def say_reply(self, r):
        """Puts a reply in line to be spoken and returns at once."""
        if r.task: return
        self.replies.append(r)
        r.task = asyncio.ensure_future(self.run_reply(r))

    def drop_reports(self, outcome, begun=False, before=None, who=None):
        """Reports still to be said won't be (begun: only those someone has heard begin; before: only those from turns before that
        one; who: only those for them). Returns their texts."""
        import speaker
        gone = [o for o in self.replies if o.report and not o.dropped and (not begun or o.audible or o.cuts) and (before is None or o.turn < before)]
        if who: gone = next(filter(None, ([o for o in gone if f(o.who or "") == f(who)] for f in (speaker.same, speaker.first))), [])
        for o in gone: o.dropped, o.instead = True, outcome
        if any(o.audible for o in gone) and not self.mouth.stop.is_set(): self.mouth.stop.set(); self.mouth.gen += 1; self.board.flush()
        return [o.words for o in gone]

    def replace_waiting(self, r):
        """A newer reply to the same person takes the place of one from an earlier turn that is still waiting for its
        pause ("On it" by the result, an answer by a better one): the texts dropped, for say's result. A reply waiting
        for someone else stays in line: Theo's news mustn't cost Maya her answer. So does a report: an answer to something else
        mustn't cost anyone the result of a job."""
        gone = [o for o in self.replies if o is not r and not o.report and not o.audible and not o.dropped and o.turn < r.turn and o.who in (None, r.who)]
        for o in gone: o.dropped = True
        return [o.words for o in gone]

    async def run_reply(self, r):
        out = await self.speak(r)
        with contextlib.suppress(ValueError): self.replies.remove(r)
        self.event("say", text=r.words, outcome=out, waiting=r.who, **r.floor, **r.why)
        if out == "said": self.said(r.words)
        elif out != "replaced":
            self.unheard.append((out, r.words))
            if r.report and out in ("given up", "left", "mute"): self.bg.add(asyncio.ensure_future(self.unheard_report()))
        return out

    async def unheard_report(self):
        """A report won't be said: Lotus is told now, to have it sent, not when someone next speaks to it. Once for each time
        someone we know named it: "I've sent it", unheard too, would have it sent again, and again."""
        if self.woken == self.named_at or not self.agent: return
        self.woken = self.named_at
        await asyncio.sleep(0.2)   # others that go unheard at the same moment are told with it (speech_notes)
        if not self.ended: await self.agent.send("[automated] A finished job's result won't be heard in the call. Once it's sent, say nothing about it.", wake=True)

    NOT_HEARD = {"held": "wasn't said: they kept talking. Say it again, shorter, only if it still matters",
                 "stopped": "was cut off: someone talked over you. Answer what they say; don't repeat it unless they ask",
                 "given up": f"was cut off {REPORT_TRIES} times, so it won't be said again. Have a worker send it in Slack to whoever asked for it",
                 "left": "wasn't said: whoever it's for isn't surely in the call any more. Have a worker send it to them in Slack, and don't tell the others",
                 "off": "wasn't said: the call went off the record first. Say it only if it still matters",
                 "over": "wasn't said: the call is over. If someone is waiting on it, have a worker send it to them in Slack",
                 "mute": "wasn't said: your voice isn't connected in this call. Have a worker post it in Slack",
                 "voice": "wasn't said: your voice service failed on it just now. Say it again in a moment if it still matters"}

    def not_heard(self, outcome, text=None):
        """What Opus is told of a reply that wasn't heard (NOT_HEARD)."""
        return "Your reply " + (f'"{text}" ' if text else "") + self.NOT_HEARD[outcome] + "."

    def speech_notes(self, but=None):
        """What Opus should know about its own voice: replies that weren't heard (told once), and any still waiting for
        a pause or being said now, so it doesn't say them twice. Goes with the call's next lines (CallAgent.send) and
        in say's own result, which is how a turn a worker's report started learns it. `but`: the reply being made."""
        out = [f"{NOTE} {self.not_heard(o, t)}" for o, t in self.unheard]
        self.unheard = []
        for r in self.replies:
            if r.dropped or r is but: continue
            out.append(f'{NOTE} Your reply "{r.words}" ' + ("is being said now." if r.audible else
                       f"was cut off {REPORT_TRIES} times, so it won't be begun again. If they ask for it, call drop_report and tell them." if r.cuts >= REPORT_TRIES else
                       ("was cut off" if r.cuts else "is still waiting for a pause in the talk") + ". It's a finished job's result, so it's kept and said at the next "
                       "real pause, whatever else you say. Don't say it again; if they don't want it now or have heard enough of it, call drop_report." if r.report else
                       "is still waiting for a pause in the talk; it will be said then. A new reply from you replaces it."))
        return out

    def whole(self, text):
        import listener
        parts = listener.Parts()
        for s in listener.sentences(text): parts.put(self.mouth.make(s, parts))
        parts.put(None)
        return parts

    def reply(self, text, turn=0, who=None):
        """A Reply whose whole text is known at once (a say that wasn't streamed, tell()): its pieces all made now."""
        r = Reply(turn, self.mouth.gen)
        r.parts, r.text, r.who, r.end = self.whole(text), text, who, True
        r.ready.set()
        return r

    # -- the screen --
    def blocked(self):
        """Why Lotus can't share now (the call is over, a person is presenting), or None."""
        if self.ended: return "the call is over"
        if self.presenting:
            return ", ".join(self.quoted(p) for p in self.presenting) + " is presenting"
        return None

    def share_url(self):
        """The share page (role=screen) for Recall to show. A hosted Lotus's is built by Lotus ID, which ignores this."""
        import calls, recall
        if calls.via_id(): return "lotusid"
        base = recall.Config.from_env(need=("PUBLIC_API_BASE_URL",)).public_url
        return f"{base}/call/page?bot={self.intent}&k={recall.live_token(self.intent, page=True)}&role=screen"

    async def screen_share(self, on):
        """Lotus's screenshare on or off (calls.screen: through Lotus ID on a hosted Lotus, else this install's Recall
        key). None, or why it didn't happen."""
        import calls
        try: why = await asyncio.to_thread(calls.screen, self.intent, self.bot_id, self.share_url() if on else None)
        except (Exception, SystemExit) as e: why = str(e) or type(e).__name__   # recall.Config's missing setting is a SystemExit
        if why: self.event("share_failed" if on else "unshow_failed", error=why[:300])
        return why

    async def share(self):
        """Starts Lotus's screenshare (the share page) if it isn't on. None, or why it didn't start."""
        if self.sharing: return None
        if why := await self.screen_share(True): return f"the screen share didn't start ({why[:120]})"
        self.sharing = True
        return None

    async def show(self, title, markdown):
        """Puts `markdown` on Lotus's shared screen, starting the share if it isn't on. Not over a person presenting."""
        if why := self.blocked(): return f"Not shown: {why}. Say it instead, or ask them to stop sharing first."
        await self.unstream()
        self.screen = {"title": title, "markdown": markdown}
        self.to_pages("screen", json.dumps({"show": self.screen}))
        self.event("show", title=title)
        if why := await self.share(): return f"Not shown: {why}. Say it instead."
        return "Shown on your screen in the call."

    # Lotus's browser (browser.py, on the office mini): the share shows it live, frames at most every FRAME_S
    FRAME_S = 0.1

    async def browse(self, action, **kw):
        """browse_once, again once if the tab had frozen (browser.Hung: the next connect replaces it). Typing, clicking
        and keys aren't repeated: the first may have landed. Only the last failure is the model's to hear."""
        import browser
        again = action in ("open", "share", "look", "scroll")
        while True:
            try: return await self.browse_once(action, **kw)
            except browser.Hung as e:
                self.event("browse_failed", action=action, error=str(e)[:300], hung=True)
                if not again: return f"Your browser's tab had frozen ({e}); it's being replaced with a fresh one.", None
            again = False
            self.event("browse_retry", action=action)

    async def browse_once(self, action, **kw):
        """A browser action from Lotus or a worker. Opening a page (or `share`) puts the browser on Lotus's screen in the
        call. Returns (text, jpeg or None): every action answers with what the screen looks like after it."""
        import browser
        if BROWSER_OWNER.get("intent") not in (None, self.intent):   # one Chrome tab on the mini: one call at a time
            return "Not on screen: your browser is in use in another call. Use show for this one.", None
        if self.browser is None: self.browser = browser.Browser()
        BROWSER_OWNER["intent"] = self.intent
        b = self.browser
        try:
            if action in ("open", "share"):
                if why := self.blocked(): return f"Not on screen: {why}. Tell them instead, or ask them to stop sharing.", None
                if action == "open": where = await b.open(kw.get("url") or "")
                await self.stream()
                if why := await self.share(): return f"The browser isn't on screen: {why}.", None
            elif action == "click": await b.click(int(kw["x"]), int(kw["y"]), double=bool(kw.get("double")))
            elif action == "type": await b.type(kw.get("text") or "")
            elif action == "key": await b.key(kw.get("keys") or "enter")
            elif action == "scroll": await b.scroll(int(kw.get("dy") or 600))
            elif action == "stop": await self.unstream(); return await self.unshow(), None
            elif action != "look": return f"Unknown action {action}.", None
            where, shot = await b.where(), await b.screenshot()
            self.event("browse", action=action, url=where["url"][:200])
            note = "On screen in the call. " if self.streaming else ""
            return f"{note}{where['title']} ({where['url'][:150]})", shot
        except browser.Hung: raise   # browse() tries again
        except (browser.BrowserError, KeyError, ValueError) as e:
            self.event("browse_failed", action=action, error=str(e)[:300])
            return f"The browser didn't do that: {e}", None
        except Exception as e:   # anything else is logged, never lost (Dec 2: a frozen tab left no trace in the call's log)
            self.event("browse_failed", action=action, error=f"{type(e).__name__}: {str(e)[:300]}")
            return f"The browser didn't do that ({type(e).__name__}).", None

    async def stream(self):
        """The browser's frames to the share page: the latest one, at most every FRAME_S (a page scrolling paints ~60 a s)."""
        if self.streaming: return
        self.streaming, self.frame = True, None
        self.to_pages("screen", json.dumps({"mode": "browser"}))
        await self.browser.stream(lambda data: setattr(self, "frame", data))

        async def send():
            last, at = None, 0.0
            while self.streaming:   # a new frame at once; the same one again every second, for a page that just connected
                if self.frame is not None and (self.frame is not last or time.time() - at >= 1):
                    last, at = self.frame, time.time(); self.to_pages("screen", json.dumps({"frame": last}))
                await asyncio.sleep(self.FRAME_S)
        self.bg.add(asyncio.ensure_future(send()))

    async def unstream(self):
        if not self.streaming: return
        self.streaming, self.frame = False, None
        with contextlib.suppress(Exception): await self.browser.unstream()

    async def unshow(self):
        """Stops the share. Asked of Recall even if this process doesn't know of one: after a restart it may still be on."""
        if not self.bot_id: return "Nothing was on screen."
        await self.unstream()
        if why := await self.screen_share(False): return f"The screen share didn't stop ({why[:120]})."
        self.sharing, self.screen = False, None
        return "Screen share stopped."

    # -- the end --
    async def end(self):
        if self.ended: return
        self.ended = True
        self.off = None                              # what's kept is what was said on the record: that's wrapped up
        self.mark()                         # now, not after the wrap-up: the room that was quiet for it answers again
        self.event("end", lines=len(self.lines))
        # the bot's pages look for a call again only once their sockets close: a returning bot's new call needs them now, not
        # after the wrap-up. Not waited for: a dead socket takes 10 s to close
        asyncio.gather(*(w.close() for ws in self.pages.values() for w in ws), return_exceptions=True)
        self.ears = Ears(); self.voices.drop()   # their audio and voices go with the call
        if self.their_screens: self.their_screens.stop()   # its thread and decoders (on_video makes no new one now)
        for pid in list(self.cards): self.card_down(pid)
        if tasks := [r.task for r in self.replies if r.task]: await asyncio.wait(tasks, timeout=2)   # what wasn't said is known, and told with the end
        if self.agent:
            t0 = time.time()
            while self.agent.busy and time.time() - t0 < 60: await asyncio.sleep(1)   # one turn at a time
            await self.agent.send("[automated] The call is over: the bot has left. " + ("Hand any Linear items to a worker, then "
                                  "call" if self.known_at else "Nobody you know was surely heard on it, so start no work from it: "
                                  "put what needs doing in the summary, and call") + " wrap_up for it, without speaking.", wake=True)
            t0 = time.time()
            while not self.wrapped and time.time() - t0 < WRAP_S: await asyncio.sleep(1)
        if not self.wrapped: self.save({"title": self.title, "summary": None, "work": True, "reason": "not wrapped up in time"})
        await self.release_browser()
        unmark_live(self.intent, self.marked)
        if self.agent: await self.agent.finish()
        if CALLS.get(self.intent) is self:           # not a returned bot's new call, whose session that file is by now
            del CALLS[self.intent]
            with contextlib.suppress(OSError): os.remove(self.sidfile)
        if self.was_off and not self.recall_told: await self.tell_recall(False)   # the mark may have been lost (a restart, no network)
        for t in self.bg: t.cancel()

    async def release_browser(self):
        """The call is over: its stream stops, the tab goes blank (the next call mustn't open on this one's document) and
        the browser is free for another call."""
        if self.browser is None: return
        await self.unstream()
        with contextlib.suppress(Exception): await self.browser.open("about:blank")
        with contextlib.suppress(Exception): await self.browser.close()
        self.browser = None
        if BROWSER_OWNER.get("intent") == self.intent: BROWSER_OWNER.clear()

    def hand_to_teammate(self, person, brief):
        """teammate_task: a teammate's request (someone at a partner's mic whose voiceprint named them on this call) to
        their own Lotus, through the relay bridge as from the room (listener.send_to_teammate: Lotus ID's People list and
        consent decide there); the answer, or why there's none, comes back as an [automated] message."""
        import listener
        if not listener.paired(): return "Not sent: this Lotus isn't paired with Lotus ID, so it has no teammates' Lotus to send to."
        brief = brief.strip()
        if not brief: return "Not sent: the brief is empty."
        name, pid, why = listener.asked_by(person, self.heard_as, "on this call")   # who the voiceprint named, not who the model says
        if why: return why
        self.n_teammate += 1
        tid = f"t{self.n_teammate}"
        if self.agent: self.agent.tasks[tid] = f"{name}'s request, on their own Lotus"; _workers(self.intent, self.agent.tasks)
        self.event("teammate_task", person=name, person_id=pid, brief=brief, task=tid)
        asyncio.ensure_future(self.teammate_answer(tid, name, pid, listener.brief_for(name, brief)))
        return f"Sent to {name}'s own Lotus ({tid}). Its answer comes back here."

    async def teammate_answer(self, tid, name, pid, brief):
        import listener, visits
        r = await asyncio.get_running_loop().run_in_executor(listener.TEAMMATE_POOL, listener.send_to_teammate, pid, brief,
                                                             f"call: {self.title}")
        self.event("teammate_result", task=tid, person=name, **{k: v for k, v in r.items() if k in ("text", "error")})
        if "text" in r: note = f"[automated] {name}'s Lotus ({tid}) did it: {visits.flat(r['text'])}"
        else: note = f"[automated] {name}'s request ({tid}) wasn't done: " + listener.teammate_error(name, r.get("error"))
        if self.agent:
            await self.agent.send(Report(note), wake=True)
            self.agent.tasks.pop(tid, None); _workers(self.intent, self.agent.tasks)
            if not self.agent.busy: self.agent.idle()

    def save(self, args):
        """The call into the transcript store (store.call_rows), unless Lotus said it wasn't work."""
        self.wrapped = True
        self.event("wrap_up", **{k: args.get(k) for k in ("title", "summary", "work", "reason")})
        if not args.get("work", True) or not self.lines: return
        import store
        w = {"kind": "call", "conversation": f"{self.started:%Y%m%d-%H%M%S}-{(self.bot_id or self.intent)[:8]}",
             "title": args.get("title") or self.title, "summary": args.get("summary"), "bot_id": self.bot_id,
             "intent": self.intent, "lines": self.lines}
        try: where, n = store.save(w); log(f"{self.intent}: saved to the transcript store ({n} lines)")
        except Exception as e: log(f"{self.intent}: not saved ({type(e).__name__}: {e}); kept in logs/unsent/")


CALLS = {}           # intent -> its newest Call: a bot that comes back as its call is wrapping up gets a new one
OWED_S = 6           # at most this long, what was sent behind a worker's report has to begin its turn before more is sent (CallBrain.owed)
BROWSER_OWNER = {}   # {"intent": the call using Lotus's browser}: its one tab can't be shown in two calls


def _rel(w):
    """When a word of the transcript was said: seconds on the call's clock, or None."""
    return (w.get("start_timestamp") or {}).get("relative")


def _offset():
    """This machine's UTC offset, as isoformat writes it (-08:00), for times logged without one."""
    return datetime.datetime.now().astimezone().isoformat()[-6:]


LIVE = None   # logs/calls/live.json unless set (tests)
TAIL_BYTES = 65536   # the end of a call's log, as said_lately reads it: many minutes of talk


def log_path(intent): return os.path.join(DIR, re.sub(r"[^\w-]", "_", intent) + ".jsonl")


def _live(): return LIVE or os.path.join(DIR, "live.json")


def _live_edit(fn):
    with contextlib.suppress(OSError, ValueError):
        os.makedirs(DIR, exist_ok=True)
        try:
            with open(_live()) as f: data = json.load(f)
        except (OSError, ValueError): data = {}
        fn(data)
        with open(_live() + ".tmp", "w") as f: json.dump(data, f)
        os.replace(_live() + ".tmp", _live())


def mark_live(intent, link, off=False, title=None, over=False):
    """logs/calls/live.json: the calls Lotus is in right now, by meeting link, and which are off the record, for the room
    (listener.Room.bot_call). One that's `over` stays until it's wrapped up: the machine isn't restarted under it
    (cloud/people.py). Returns the entry, so the call that wrote it is the one that removes it."""
    e = {"link": link, "since": time.time(), "pid": os.getpid(), "off": off, "title": title, **({"over": True} if over else {})}
    _live_edit(lambda d: d.__setitem__(intent, e))
    return e


def unmark_live(intent, mine=None):
    """Removes the call's entry; with `mine`, only if it's still that one (a rejoined bot's new call may have replaced it)."""
    _live_edit(lambda d: d.pop(intent, None) if mine is None or d.get(intent) == mine else None)


def live_calls(path=None):
    """{intent: entry} for the calls Lotus's bot is in now (mark_live). Entries from a process that's gone (killed mid-call,
    never ended) don't count."""
    try:
        with open(path or _live()) as f: data = json.load(f)
    except (OSError, ValueError): return {}
    out = {}
    for k, e in data.items():
        if e.get("over"): continue
        with contextlib.suppress(OSError, TypeError): os.kill(e.get("pid") or 0, 0); out[k] = e
    return out


def said_lately(intent, since):
    """What people and Lotus said in the call since then (epoch seconds), as texts in order: from the call's log, which has nothing said off the record."""
    out = []
    with contextlib.suppress(OSError), open(log_path(intent), "rb") as f:
        f.seek(max(0, f.seek(0, os.SEEK_END) - TAIL_BYTES))
        for l in f.read().splitlines():
            with contextlib.suppress(ValueError, KeyError, TypeError):   # the first may be cut
                e = json.loads(l)
                if (e["kind"] == "line" or e["kind"] == "say" and e["outcome"] == "said") and isinstance(e["text"], str) and datetime.datetime.fromisoformat(e["at"]).timestamp() >= since: out.append(e["text"])
    return out


def in_call(link, path=None, off=False):
    """Whether Lotus's live bot is in the call at `link` (calls.norm: a calendar's link and Recall's match), and with `off`,
    whether that call is off the record now."""
    import calls
    want = calls.norm(link)
    return bool(want) and any(calls.norm(e.get("link")) == want and (e.get("off") or not off) for e in live_calls(path).values())


def record(intent):
    """The bot's record for a new Call (calls.record), noting when a hosted Lotus has none: no title or invite."""
    import calls
    rec = calls.record(intent)
    if rec is None and calls.via_id(): log(f"{intent}: no record of this call from Lotus ID: no title or invite")
    return rec


def person(l):
    """Whether someone on the call said this line: not a note, nor Lotus's own."""
    return l["who"] not in (NOTE, "Lotus")


def quotes_of(lines): return " / ".join(json.dumps(l["text"][:200]) for l in lines)


def asked(lines):
    """Whether a partner said any of these lines (not a note, nor Lotus's own line): someone is waiting on Lotus."""
    return any(l["partner"] and person(l) for l in lines)


def heard(ln):
    tag = (" [voice unsure]" if ln.get("unsure") else " [teammate]" if ln.get("role") == "teammate"
           else "" if ln["partner"] else " [unconfirmed]" if ln.get("claims") else " [guest]")
    return f"{ln['t'][11:19]} {ln['who']}{tag}: {ln['text']}"


# The call's tools, as data (name, description, input schema): call_tools() makes them every brain's.
SAY = ("say", "Speak in the call. Only what you pass here is heard. Your turn ends after it unless last is false.",
       {"type": "object", "required": ["text"], "properties": {"text": {"type": "string"}, "last": {"type": "boolean"},
        "waiting": {"type": "string", "description": "The name of the person waiting to hear this (they asked). It then "
                    "waits longer for a pause instead of being held."}}})
DROP = ("drop_report", "A finished job's result that was cut off or is still waiting for a pause won't be said. Only when they don't want "
        "it now (\"later\", \"we're in the middle of something\"), have plainly heard enough of it, or you told them in another "
        "reply. Results you say in this same turn stay.", {"type": "object", "properties": {"who": {"type": "string",
        "description": "Only the ones for this person: the name you gave say as `waiting`. Left out, all of them."}}})
SHOW = ("show", "Put something on your shared screen in the call, as a short titled page of markdown (a table, a few "
        "bullets, numbers, a link). Use it for what people should see rather than hear; say a sentence about it too. "
        "Calling it again replaces the page. Set stop to true to stop sharing.", {"type": "object", "properties": {
            "title": {"type": "string"}, "markdown": {"type": "string"}, "stop": {"type": "boolean"}}})
WRAP_UP = ("wrap_up", "Call once when an [automated] message says the call is over.", {"type": "object",
           "required": ["title", "summary", "work", "reason"], "properties": {
               "title": {"type": "string", "description": "A short meeting title: what it was about."},
               "summary": {"type": "string", "description": "What was discussed and decided, and what you were asked and did."},
               "work": {"type": "boolean", "description": "Kept in the transcript store: true unless it was clearly personal."},
               "reason": {"type": "string"}}})
OFF = ("off_record", "Stop taking notes: nothing said from the request on is kept, for you or anyone, until someone says your name. Anyone "
       "on the call may ask, a guest too, however they put it. The plain ways (\"Lotus, off the record\", \"stop recording\") are "
       "done before they reach you; this is for the others. Call it at once and say nothing: the call is told, aloud and in its "
       "chat.", {"type": "object", "required": ["asked_at"], "properties": {
           "asked_at": {"type": "string", "description": "The time on the line that asked, as written there (HH:MM:SS): what was said after it is dropped too."},
           "minutes": {"type": "number", "description": "Only if they said how long."}}})
LOOK = ("look_at_shared_screen", "See what someone in the call is sharing on their screen right now (their slides, doc, "
        "sheet or app): the latest picture of it. Use it when what's on their screen matters to what you're asked or "
        "about to say; it's not needed otherwise.", {"type": "object", "properties": {}})


def browser_tool():
    """Lotus's browser (browser.py): the Agent SDK brain's only (team.BROWSER_ACCOUNT is read when the session is made)."""
    return ("browser", "Your own browser (Chrome" + (f", signed in as {team.BROWSER_ACCOUNT}" if team.BROWSER_ACCOUNT else "") + "), shown live as your screen share "
            "in the call: open puts a page on screen; look, click, type, key and scroll work it like a person would. Every "
            "action answers with a screenshot of the 1280x720 screen; click at its pixel coordinates. stop takes it off "
            "screen. Google Docs draws on a canvas: read it by looking, find text with key cmd+f, and make real edits "
            "through the Docs API as the partner who asked, so they land live on the open page.", {"type": "object",
            "required": ["action"], "properties": {
                "action": {"type": "string", "enum": ["open", "look", "click", "type", "key", "scroll", "share", "stop"]},
                "url": {"type": "string"}, "x": {"type": "integer"}, "y": {"type": "integer"}, "double": {"type": "boolean"},
                "text": {"type": "string"}, "keys": {"type": "string", "description": "e.g. enter, cmd+f, shift+arrowdown"},
                "dy": {"type": "integer", "description": "pixels to scroll; negative is up"}}})


TEAMMATE = ("teammate_task", "Hand a teammate's own request to their own Lotus: it runs there with their sign-in and their "
            "apps, never with this Lotus's owner's, and the answer comes back here as an [automated] message. For anything "
            "a line marked [teammate] asks for that needs their own accounts (their email, calendar, documents). It doesn't "
            "end your turn.", {"type": "object", "required": ["person", "brief"], "properties": {
                "person": {"type": "string", "description": "Who asked, by the name on their line (before \"(with ...)\", if it has that)."},
                "brief": {"type": "string", "description": "Self-contained, since their Lotus heard nothing of the call: what "
                          "they asked, the context it needs, what done looks like, and to report back in a sentence or two "
                          "you can say aloud."}}})


def paired():
    """This machine is paired with Lotus ID (listener.paired): teammates' requests can go to their own Lotus."""
    try:
        import listener
        return listener.paired()
    except Exception: return False


def call_tools(browser=False, teammates=None):
    """The call's own tools, the one table each brain's are made from (CallBrain.tool's dispatch, specs() for the claude
    program's MCP server and codex's dynamic tools, the Agent SDK brain's @tool wrappers and allowed_tools, the addenda's
    list): (name, description, input schema, the CallBrain method that answers it). Only the Agent SDK brain has the
    browser. The claude and codex brains add their workers' delegate and stop_worker."""
    teammates = paired() if teammates is None else teammates
    return ([SAY + ("say",), DROP + ("drop_report",), SHOW + ("show",)] + ([browser_tool() + ("browse",)] if browser else [])
            + [LOOK + ("look",), OFF + ("stop_notes",), WRAP_UP + ("wrap_up",)] + ([TEAMMATE + ("teammate",)] if teammates else []))


BRIEF = ("Self-contained, since the worker hears nothing of the call: what was asked and by whom, the context from the "
         "conversation it needs, what done looks like, and to report back in a sentence or two you can say aloud, plus "
         "anything worth showing.")


def for_call(delegate):
    """claude_brain's or codex_brain's delegate spec, its brief about the call rather than the room."""
    d = json.loads(json.dumps(delegate))
    d["inputSchema"]["properties"]["brief"]["description"] = BRIEF
    return d


class NoSession(Exception):
    """The session to resume is gone: Call.boot starts a new one."""


def make_agent(call, resume=None):
    """The call's brain, as listener.brain() picks the room's: the Agent SDK (an API key, a portal machine), Anthropic's
    own `claude` program (a Claude sign-in) or `codex app-server` (LOTUS_BRAIN=codex)."""
    import listener
    return {"opus": CallAgent, "claude": CallClaude, "codex": CallCodex}[listener.brain()](call, resume)


class NoRights(str):
    """A note that gives the turn it goes with no rights of its own: a guest's turn sent again, or which call this is."""


class Report(str):
    """A note that a job is finished: what Lotus says in its turn is the job's report (Reply.report)."""


class CallBrain:
    """What every call brain shares: the tools (call_tools(); workers), one turn at a time with the lines that
    arrive meanwhile going with the next one, and the turn's end. Call uses start(), send(note, wake), deliver(), busy,
    tasks (id -> description, on the tile and in logs/calls/workers.json), stream() and finish(). A driver adds start(),
    ask(text) (the turn's message to its model), a client to disconnect() and, for workers of its own, run_worker()."""
    QUEUES = False   # True: the model's client holds a message sent mid-turn itself (the Agent SDK). Else it waits here.
    KEEPS_WORKERS = True   # its workers outlive a restart of its process (the claude and codex brains': their own processes)
    BROWSER = False  # True: Lotus's browser is one of its tools (the Agent SDK brain)

    def __init__(self, call, resume=None):
        import listener
        self.call, self.L, self.sid = call, listener, resume
        self.own_tools = call_tools(self.BROWSER)   # made now: browser_tool() reads the team's browser account
        self.busy, self.again, self.tasks, self.speech, self.saying, self.closing = False, False, {}, [], False, False
        self.notes, self.workers, self.n_workers, self.dead, self.pump = [], {}, 0, False, None
        self.unsent = None   # the last turn's message, put back by dropped() if the model didn't take it
        self.turn_n = 0      # counts turns, so a reply knows which one it came from (Call.say_reply)
        self.lock = asyncio.Lock()
        # the stuck-turn watch: the model's last sign of life; our own tools running; the turn was sent again already; a
        # person waits on it; what it has done (unstick names it); when HOLD was last said for a turn it can't cut
        self.alive, self.in_tools, self.retried, self.waited, self.did, self.held_at = 0.0, 0, False, False, [], 0.0
        self.watcher = None
        # for_guest: nothing in this turn is from someone who may ask for things (a line that `asks`: Call.take, confirm, ask_gate, turn_over; a worker's report): it
        # may answer a guest and stop the notes, and nothing else
        self.for_guest = False
        self.report = self.report_next = False   # a job's result is in this turn (Report); one was sent during it, and may have the next
        # The Agent SDK's own turns (CallAgent.came). due: workers' reports whose turn hasn't begun, as far as we know; began: something
        # of this turn came; behind_one: a report was due then, so this may be its turn, and what we sent has the next; queued: something
        # was sent during this turn, and may have the next; after_guest, kept: the next one is a guest's, or has what was last sent
        self.due, self.began, self.behind_one, self.queued, self.after_guest, self.kept = 0, False, False, False, False, False
        self.owed = 0.0            # until when what we sent is expected to begin its turn: whose that is would be lost if more were sent first

    GUEST_MAY = ("say", "off_record")

    def refused(self, name):
        """Why a tool may not be used in this turn, or None."""
        return ("Not done: nobody you work for asked for anything in this turn, only a guest may have. Answer them in a sentence, or use "
                "off_record. Nothing else is done for a guest.") if self.for_guest and name not in self.GUEST_MAY else (
                "Not started: nobody you know was surely heard on this call. Put what needs doing in the summary."   # at its end: only someone known starts a turn during it
                ) if name in ("delegate", "Agent", "Task") and not self.call.known_at else None

    # -- the tools --
    # Each answers with MCP content (picture()), as CallBrain.tool returns it.
    async def say(self, args):
        """Returns at once (Reply): the reply is spoken on its own line, at the next pause in the talk, so the turn ends
        and Lotus can take the call's next lines, or start a worker, while it waits or is being spoken."""
        if not self.call.mouth:
            self.call.event("say", text=args["text"], outcome="mute", waiting=args.get("waiting") or None, why="no voice")
            return picture(self.call.not_heard("mute"))
        if self.call.ended: return picture(self.call.not_heard("over"))
        r = self.speech.pop(0) if self.speech else None
        if r is None or not r.task:                # nothing was streamed (codex, or no sentence had finished): say it whole
            r = self.call.reply(args["text"], self.turn_n); r.report = self.report
        r.text, r.who = args["text"], (args.get("waiting") or None)
        r.ready.set()                              # (a streamed reply's pieces end with its stream: stream())
        gone = self.call.replace_waiting(r)
        self.call.say_reply(r)
        # what became of earlier replies goes in say's own result too: a turn a worker's report started never went through send()
        return picture(" ".join([ON_ITS_WAY] + [f'It takes the place of your reply still waiting: "{t}".' for t in gone]
                                + self.call.speech_notes(but=r)))

    async def drop_report(self, args):
        gone = self.call.drop_reports("replaced", before=self.turn_n, who=args.get("who"))
        return picture("Dropped: " + " / ".join(json.dumps(t) for t in gone) if gone else "No report is waiting to be said.")

    async def show(self, args):
        if args.get("stop"): return picture(await self.call.unshow())
        return picture(await self.call.show(args.get("title") or "", args.get("markdown") or ""))

    async def browse(self, args):
        return picture(*await self.call.browse(args.get("action", "look"), **{k: v for k, v in args.items() if k != "action"}))

    async def look(self, args):
        return picture(*await self.call.look_at_theirs())

    async def stop_notes(self, args):
        m = args.get("minutes")
        if self.call.ended and not self.call.wrapped:   # its turn ends here
            self.notes.append("[automated] The call is over, and what was said off the record is gone from it. Call wrap_up, if you haven't.")
        return picture(self.call.stop_for(m if isinstance(m, (int, float)) and m > 0 else None, str(args.get("asked_at") or "")))

    async def wrap_up(self, args):
        await asyncio.to_thread(self.call.save, args)
        return picture("ok")

    async def teammate(self, args):
        person = str(args.get("person") or "").strip()   # a friend on their own laptop goes by the name they joined with
        person = next((n for q, n in self.call.friends.items() if self.call.name(q, "").casefold() == person.casefold()), person)
        return picture(self.call.hand_to_teammate(person, args.get("brief", "")))

    async def tool(self, name, args):
        """One of this brain's tools, from any driver (the SDK brain's @tool wrappers, the claude program's MCP server,
        codex's dynamic tools): (MCP content, ok). A failure is logged and answered, never raised."""
        if why := self.refused(name): self.lively(); return picture(why), False
        self.in_tools += 1
        try:
            own = next((m for n, _, _, m in self.own_tools if n == name), None)
            if own: out = await getattr(self, own)(args)
            elif name == "delegate": out = picture(self.delegate(args))
            elif name == "stop_worker": out = picture(self.stop_worker(args.get("id", "")))
            else: raise ValueError(f"no tool {name}")
            if name == "say": self.did.append(f"said \"{str(args.get('text', ''))[:100]}\"")
            elif name == "delegate": self.did.append(f"started worker w{self.n_workers} ({str(args.get('description', ''))[:80]})")
            elif name == "teammate_task": self.did.append(f"sent {str(args.get('person', ''))[:40]}'s request to their Lotus")
            else: self.did.append(f"called {name}")
            return out, True
        except Exception as e:
            self.call.event("tool_failed", tool=name, error=f"{type(e).__name__}: {str(e)[:200]}")
            return picture(f"Failed: {e}"), False
        finally:
            self.in_tools -= 1; self.lively()

    # -- workers (the claude and codex brains; the Agent SDK's are its own Task tool) --
    def delegate(self, args):
        self.n_workers += 1
        wid, desc = f"w{self.n_workers}", args.get("description") or "a task"
        self.tasks[wid] = desc; _workers(self.call.intent, self.tasks)
        self.call.status("working")
        self.call.event("delegate", description=desc, brief=args.get("brief"), worker=wid, **self.choice(args))
        self.workers[wid] = asyncio.ensure_future(self.work(wid, desc, args))
        return f"Worker {wid} started. It reports back here when it's done."

    def stop_worker(self, wid):
        t = self.workers.get(wid)
        if not t or t.done(): return f"No running worker {wid}."
        t.cancel(); self.call.event("stop", worker=wid)
        return f"Worker {wid} stopped."

    async def work(self, wid, desc, args):
        try:
            r = await self.run_worker(args.get("brief", ""), self.choice(args))
            status, summary = r["status"], r["summary"]
            self.call.event("worker_tools", worker=wid, tools=r["tools"], usage=r["usage"])
        except asyncio.CancelledError:
            status, summary = "stopped", "Stopped."
        except Exception as e:
            status, summary = "failed", f"{type(e).__name__}: {str(e)[:300]}"
        self.call.event("worker", status=status, summary=summary[:500], worker=wid)
        if status != "stopped":   # sent (or held for the turn's end) before it's off the list, so finish() waits for it
            await self.send(Report(f"[automated] Worker {wid} ({desc}) {status}: {summary}"), wake=True)
        self.tasks.pop(wid, None); _workers(self.call.intent, self.tasks)
        if not self.busy: self.idle()

    def choice(self, args): return {}
    async def run_worker(self, brief, choice): raise NotImplementedError

    # -- turns --
    async def deliver(self):
        """The lines that came in since the last turn, as the next one; if a turn is running they go when it ends."""
        if self.busy: self.again = True; return
        await self.send(None, wake=True)

    async def send(self, note, wake=True):
        async with self.lock:
            if (self.busy and not self.QUEUES) or (not self.busy and time.time() < self.owed) or self.call.off:   # a worker's report, the call's end: with the next turn. Off the record: once it's back
                if note: self.notes.append(note)
                self.again = True; return
            notes, self.notes = self.notes + ([note] if note else []), []
            lines, self.call.pending = self.call.pending, []
            skipped = max(0, len(lines) - CONTEXT)
            body = notes + ([f"[{skipped} earlier lines not shown]"] if skipped else []) + [heard(l) for l in lines[-CONTEXT:]]
            if not body: return
            body = self.call.speech_notes() + body     # what became of its own replies, before the lines said since
            if not self.busy:   # a new turn (the SDK's client also takes lines mid-turn: those don't restart the clock)
                self.begin(guest=True); self.report_next = False   # (the SDK took that one into the turn before)
            else: self.queued = True
            if any(l.get("asks") for l in lines[-CONTEXT:]) or not all(isinstance(n, NoRights) for n in notes): self.for_guest = False
            if any(isinstance(n, Report) for n in notes): self.report, self.report_next = True, self.queued
            for l in lines: l["guests"] = self.for_guest   # (ask_gate)
            self.again = False
            if wake: self.call.status("thinking")
            self.call.event("sent", lines=len(lines), note=bool(notes))
            self.unsent = "\n".join(body)
            self.waited = self.waited or asked(lines)
            await self.ask(self.unsent)

    def begin(self, guest):
        """A new turn, and the watch for one that gets stuck. guest: it's only a guest's (for_guest), until something in it says otherwise."""
        self.lively(); self.retried, self.did, self.waited, self.report = False, [], False, False
        self.busy, self.for_guest, self.began, self.behind_one, self.queued, self.owed = True, guest, False, False, False, 0.0
        if CALL_STUCK_S and (self.watcher is None or self.watcher.done()): self.watcher = asyncio.ensure_future(self.watch())

    def put_back(self, text, guest=None):
        """A turn the model didn't take goes with the next one, and a guest's is still only a guest's (`guest`: this turn's, if not given)."""
        self.notes.insert(0, (NoRights if (self.for_guest if guest is None else guest) else Report if self.report else str)(text)); self.unsent = None

    def end_speech(self):
        """The say calls of the turn are over, whether or not they completed: what was streamed is all of each."""
        for r in self.speech: r.close()
        self.speech, self.saying = [], False

    def lively(self):
        """Something came from the model (a token, a message, a tool call): the turn isn't stuck."""
        self.alive = time.time()

    async def watch(self):
        """While a sent turn is open: CALL_STUCK_S with nothing from the model (not counting our own tools) unsticks it."""
        while self.busy:   # a wrap-up turn after the call ended too; not `closing`, which a cut or revive sets for a moment
            await asyncio.sleep(max(min(1.0, CALL_STUCK_S / 4), self.alive + CALL_STUCK_S - time.time()))
            if self.busy and not self.in_tools and time.time() - self.alive >= CALL_STUCK_S: await self.unstick()

    async def unstick(self):
        """The turn is stuck: whoever is waiting hears HOLD, the turn is cut and sent again once (the brain's process
        restarted on its session: a stalled request or process doesn't carry over); stuck a second time, it's dropped,
        Lotus says it's stuck, and its lines go with the next turn. Workers carry on (the claude and codex brains' are
        their own processes)."""
        quiet, text, guest = round(time.time() - self.alive), self.unsent, self.for_guest   # (the turn's end, as it's cut, clears for_guest)
        import telemetry
        if self.tasks and not self.KEEPS_WORKERS:   # cutting would end the workers too: they hear we're on it, now and then
            if time.time() - self.held_at > 120:
                self.held_at = time.time()
                self.call.event("stuck", seconds=quiet, retry=False, workers=list(self.tasks.values()), cut=False)
                if self.waited and self.call.mouth: self.call.bg.add(asyncio.ensure_future(self.call.tell(HOLD)))
            self.lively()
            return
        again, self.retried = not self.retried and bool(text), True
        log(f"{self.call.intent}: nothing from the call's brain for {quiet} s: " + ("cutting the turn and sending it again" if again else "dropping the turn"))
        self.call.event("stuck", seconds=quiet, retry=again, workers=list(self.tasks.values()))
        telemetry.note("freeze", what="brain_stuck", seconds=telemetry.within(quiet, telemetry.SECS), workers=len(self.tasks))
        if self.waited and self.call.mouth: self.call.bg.add(asyncio.ensure_future(self.call.tell(HOLD if again else STUCK_AGAIN)))
        self.end_speech()
        try: await asyncio.wait_for(self.cut(), 15)
        except Exception as e: self.call.event("stuck_cut_failed", error=f"{type(e).__name__}: {str(e)[:200]}")
        self.lively()
        done = (" In it you had already " + "; ".join(self.did) + ": don't do those again." if self.did else "")
        if not self.KEEPS_WORKERS:   # the Agent SDK's interrupted turn ends itself (turn_over): its lines go with the next one
            if text: self.put_back((RESENT.format(s=quiet) + done if again else GAVE_UP) + "\n" + text, guest)
            self.again = True        # (for_guest is left alone: another turn may have begun as this one was cut)
            if not self.busy: asyncio.ensure_future(self.deliver())   # it ended before the interrupt was answered
        elif again:
            self.for_guest = guest
            self.unsent = RESENT.format(s=quiet) + done + "\n" + text
            await self.ask(self.unsent)   # the process is gone: ask() starts it again on this session
        else:   # with the next turn: Lotus just said to ask again
            self.for_guest, self.unsent = guest, GAVE_UP + "\n" + text if text else None
            self.dropped(TimeoutError(f"nothing from the model for {quiet} s, twice"), "stuck_dropped", "unstick")
            self.turn_n += 1

    async def cut(self):
        """Stops the turn the model is on: the process (the claude program, codex app-server) is ended at once, not asked
        to finish first as disconnect does; the next ask() starts it again on the session."""
        self.dead = True
        p = getattr(self.client, "p", None)
        if p and p.returncode is None:
            with contextlib.suppress(ProcessLookupError): p.terminate()
        await self.disconnect()

    def turn_over(self, sid, **kw):
        """The turn ended: the session's id kept for a restart (Call.boot), and whatever came in meanwhile goes next."""
        self.end_speech()
        self.after_guest, self.kept = self.for_guest and self.behind_one, self.behind_one or self.queued
        if self.behind_one: self.owed = time.time() + OWED_S; asyncio.get_running_loop().call_later(OWED_S, self.not_owed, self.owed)
        self.busy = self.for_guest = False   # (the Agent SDK starts a turn of its own when a worker reports: came)
        self.turn_n += 1
        if sid:
            self.sid = sid
            with contextlib.suppress(OSError):   # so a restart mid-call resumes this session (Call.boot)
                with open(self.call.sidfile, "w") as f: f.write(sid)
        self.call.event("turn", **kw)
        self.idle()
        follows = asked(self.call.pending) and time.time() - max(self.call.named_at, self.call.spoke_at) <= FOLLOW_S   # a person's line: not a note, nor its own line (tell)
        if follows:
            for l in self.call.pending: l.update({"asks": True} if asked([l]) and not l.get("unsure") else {})   # said before Lotus spoke, and a follow-up now
        if self.again or self.notes or follows: asyncio.ensure_future(self.deliver())

    def not_owed(self, owed):
        """No turn came for what was sent: the report had none of its own, and this was answered. What waited goes now."""
        if self.owed != owed: return
        self.due, self.owed = 0, 0.0
        if self.again or self.notes: asyncio.ensure_future(self.deliver())

    def gone(self):
        """The brain's process ended by itself: the turn it was on is over, and the next send starts it again. (Not a
        pump that was replaced: revive() cancels the old one, and its end comes after the new one has started.)"""
        if self.closing or asyncio.current_task() is not self.pump: return
        self.dead = True
        log(f"{self.call.intent}: the call's brain stopped; it starts again with the next line")
        self.call.event("brain_gone")
        self.end_speech()   # a say it was making when it died: else its reply waits forever for its end, holding the voice
        if self.busy:
            self.busy = self.for_guest = False
            self.idle()

    def stream(self, e):
        """say's text as it's written: each finished sentence to the voice at once (listener.Session.stream)."""
        L, t = self.L, e.get("type")
        if t == "content_block_start":
            self.saying = e.get("content_block", {}).get("name") == "mcp__lotus__say"
            if self.saying and self.call.mouth and not self.call.ended and not self.report: self.speech.append(Reply(self.turn_n, self.call.mouth.gen))
            elif self.saying: self.saying = False     # (a report isn't begun until say has the whole of it: whom it's for may come last, for_nobody)
            return
        if not self.saying: return
        r, done = self.speech[-1], t == "content_block_stop"
        if t == "content_block_delta" and e["delta"].get("type") == "input_json_delta": r.raw += e["delta"]["partial_json"]
        text, closed = L.said_so_far(r.raw)
        if text:
            r.so_far = text
            if r.audible: self.call.saying = text      # echo(): the words of the reply being heard, not of one still in line
        pieces = L.sentences(text) if closed or done else L.sentences(text)[:-1]
        cut = self.call.mouth.gen != r.gen                # made again when it starts (Call.speak)
        for p in pieces[r.n:]:
            if not cut: r.parts.put(self.call.mouth.make(p, r.parts))
        r.n = max(r.n, len(pieces))
        if pieces: self.call.say_reply(r)                 # it starts on its first sentence; say's handler gives it the rest
        if closed or done: r.close()
        if done: self.saying = False

    async def finish(self):
        """Disconnect once the turn and the workers are done (disconnecting kills workers), at most an hour after the call."""
        t0 = time.time()
        while (self.busy or self.tasks or self.notes) and time.time() - t0 < 3600: await asyncio.sleep(2)
        self.closing = True
        with contextlib.suppress(Exception): await self.disconnect()
        if self.pump: self.pump.cancel()
        for t in self.workers.values(): t.cancel()

    async def disconnect(self):
        """The model's client closed. Its pump's end, coming later, isn't taken for the brain stopping (gone)."""
        self.closing = True
        await self.client.disconnect()
        if self.pump: self.pump.cancel(); self.pump = None

    async def revive(self):
        """The brain's process ended (the claude and codex brains): it starts again on this call's session, or a new one
        if that's gone."""
        log(f"{self.call.intent}: starting the call's brain again")
        await self.disconnect()
        self.closing = False
        try: await self.start()
        except NoSession:   # a new session: it's told which call it's in, ahead of what comes next
            self.sid, self.closing = None, False; await self.start()
            self.notes.insert(0, NoRights(self.call.intro()))

    def idle(self):
        """The tile, between turns: working while workers run, else listening (not while Lotus speaks)."""
        if not self.call.speaking: self.call.status("working" if self.tasks else "listening")

    def dropped(self, err, kind, step):
        """The model didn't take the turn (a usage limit, its process gone): nothing would end it, so it's over here."""
        log(f"{self.call.intent}: the call's brain didn't take the turn ({type(err).__name__}: {str(err)[:160]})")
        self.call.event(kind, error=f"{step}: {err}")
        self.busy = False
        if self.unsent: self.put_back(self.unsent)   # tried again with the next turn
        self.for_guest = False
        self.idle()


class CallAgent(CallBrain):
    """The call's brain on the Agent SDK (an API key, or a portal machine, like the original office's): say (into the call), show
    (on Lotus's shared screen), browser and wrap_up, plus the room's workers (listener.AGENTS, its Task tool) and guard
    (listener.guard)."""
    QUEUES, BROWSER, KEEPS_WORKERS = True, True, False   # an interrupt ends its Task workers with the turn

    def __init__(self, call, resume=None):
        super().__init__(call, resume)
        listener = self.L
        from claude_agent_sdk import ClaudeSDKClient, ClaudeAgentOptions, HookMatcher, create_sdk_mcp_server, tool

        def wrapped(name, desc, schema):   # each through CallBrain.tool, as the other brains' are (its tool_failed too)
            async def handler(args):
                content, ok = await self.tool(name, args)
                return {"content": content, **({} if ok else {"is_error": True})}
            return tool(name, desc, schema)(handler)

        async def end_turn(inp, tool_use_id, context):
            name, args = inp.get("tool_name", ""), inp.get("tool_input") or {}
            if inp.get("agent_id"): return {}
            if (name == "mcp__lotus__say" and args.get("last", True)) or name in ("mcp__lotus__wrap_up", "mcp__lotus__off_record", "Agent", "Task"):
                return {"continue": False, "stopReason": "Turn over."}
            return {}

        async def guests_turn(inp, tool_use_id, context):   # a guest's turn does nothing but answer them or stop the notes
            why = not inp.get("agent_id") and self.refused(inp.get("tool_name", "").removeprefix("mcp__lotus__"))
            return listener.deny(why) if why else {}

        self.client = ClaudeSDKClient(ClaudeAgentOptions(
            model=listener.MODEL, effort="low", cwd=listener.KB, system_prompt=call_prompt(),
            include_partial_messages=True, agents=listener.AGENTS, permission_mode="auto",
            allowed_tools=[f"mcp__lotus__{n}" for n, *_ in self.own_tools],
            env={"ENABLE_TOOL_SEARCH": "true", "ENABLE_PROMPT_CACHING_1H": "1"},
            hooks={"PreToolUse": [HookMatcher(hooks=[guests_turn, listener.guard])], "PostToolUse": [HookMatcher(hooks=[end_turn])]},
            mcp_servers={"lotus": {**create_sdk_mcp_server("lotus", tools=[wrapped(n, d, s) for n, d, s, _ in self.own_tools]),
                                   "alwaysLoad": True}},
            resume=resume))

    async def start(self):
        await self.client.connect()
        self.pump = asyncio.ensure_future(self.read())

    async def ask(self, text): await self.client.query(text)

    async def cut(self):
        """The SDK's interrupt: the turn ends itself (its ResultMessage), its Task workers with it (KEEPS_WORKERS)."""
        await self.client.interrupt()

    def came(self):
        """Something of a turn came. With none open, the SDK began it: for a worker's report, or for what was sent just as such a turn
        began, which runs after it. If a guest's lines may be what it's for, it's a guest's."""
        if not self.busy:
            report = self.due > 0 and not (self.due == 1 and self.behind_one and self.unsent)   # the last one due had the turn before: this is for what was sent
            self.due, waited = max(0, self.due - 1), self.waited and self.kept
            if not self.kept: self.unsent = None       # it was answered: nothing to send again if this one gets stuck
            self.begin(self.after_guest); self.waited, self.report, self.report_next = waited, report or self.report_next, False
        if not self.began: self.began, self.behind_one = True, self.due > 0; self.report = self.report or self.behind_one

    async def read(self):
        from claude_agent_sdk import (StreamEvent, AssistantMessage, ResultMessage, TextBlock, ToolUseBlock, TaskStartedMessage,
                                      TaskNotificationMessage, TaskUpdatedMessage, TERMINAL_TASK_STATUSES)
        try:
            async for m in self.client.receive_messages():
                self.lively()
                if isinstance(m, StreamEvent):
                    if not m.parent_tool_use_id: self.came(); self.stream(m.event)
                    continue
                if isinstance(m, AssistantMessage) and getattr(m, "parent_tool_use_id", None): continue
                if isinstance(m, AssistantMessage):
                    self.came()
                    for b in m.content:
                        if isinstance(b, ToolUseBlock) and b.name in ("Agent", "Task"):
                            self.call.event("delegate", description=b.input.get("description"), brief=b.input.get("prompt"))
                        elif isinstance(b, TextBlock) and b.text.strip() and b.text.strip() != "Quiet.":
                            self.call.event("text", text=b.text.strip())
                elif isinstance(m, ResultMessage):
                    self.turn_over(m.session_id, cost=m.total_cost_usd, ms=m.duration_ms)
                elif isinstance(m, TaskStartedMessage):
                    self.tasks[m.task_id] = m.description; _workers(self.call.intent, self.tasks)
                    self.call.status("working")
                elif isinstance(m, (TaskUpdatedMessage, TaskNotificationMessage)):
                    if str(getattr(m, "status", "")) in TERMINAL_TASK_STATUSES:
                        self.tasks.pop(m.task_id, None); _workers(self.call.intent, self.tasks)
                    if isinstance(m, TaskNotificationMessage):
                        self.due += 1
                        self.call.event("worker", status=str(getattr(m, "status", "")), summary=str(getattr(m, "summary", "") or "")[:500])
        except Exception as e:
            log(f"{self.call.intent}: session error {type(e).__name__}: {str(e)[:200]}")
        finally: self.end_speech()   # a say it was making: its reply mustn't wait forever for its end


TOOL_NAMES = ", ".join(n for n, *_ in call_tools(teammates=False)) + ", delegate and stop_worker"   # the claude and codex brains'
CLAUDE_ADDENDUM = f"""

## Your tools here

Your tools are {TOOL_NAMES}. You have no browser in this call: to put something in front
of people, have a worker find it and `show` what matters (a few lines, a table, its link). You never read files or run
commands yourself, not even to check something: a worker does that. To hand a task to a worker, call delegate with the
brief and its model: haiku for quick lookups, sonnet for routine checks and drafts, opus for research, client work and
anything that needs judgment. You can't message a running worker: to change its task, stop it with stop_worker and
delegate again with the new brief. A worker's report reaches you as an [automated] message. After say (unless you set
last to false), off_record, wrap_up or delegate, your turn is over: write nothing more.

Workers use the connectors this person added at claude.ai (email, calendar, documents, chat, notes, CRM, tasks). If a
task needs one that isn't connected, the worker says so; tell whoever asked, once, that it needs connecting in Claude's
settings."""
CODEX_ADDENDUM = f"""

## Your tools here

Your tools are {TOOL_NAMES}. You have no browser in this call: to put something in front
of people, have a worker find it and `show` what matters (a few lines, a table, its link). You never read files or run
commands yourself, not even to check something: a worker does that. To hand a task to a worker, call delegate with the
brief and how hard it should think (effort): low for quick lookups and arithmetic, medium for routine checks and
drafts, high for research, client work and anything that needs judgment. You can't message a running worker: to change
its task, stop it with stop_worker and delegate again with the new brief. A worker's report reaches you as an
[automated] message. After say (unless you set last to false), off_record, wrap_up or delegate, your turn is over: write nothing more.

Workers run on Codex with the account's own connected apps (email, calendar, documents, chat, notes, CRM, tasks: the
ones its owner connected in ChatGPT). If a task needs an app that isn't connected, the worker says so; tell whoever
asked, once, that it needs connecting in ChatGPT's settings."""


def call_instructions(kb, addendum):
    """The claude and codex call brains' prompt: the call prompt without the SDK's slots, the team folder's CLAUDE.md (their
    lock-down keeps the program from loading it) and the tools as they are there."""
    md = ""
    with contextlib.suppress(OSError):
        md = f"\n\n# {os.path.basename(kb)}/CLAUDE.md\n\n" + keys.read_text(os.path.join(kb, "CLAUDE.md"))
    names = ", ".join(n for n, *_ in call_tools()) + ", delegate and stop_worker"   # teammate_task too, on a paired machine
    import calls, listener
    now = datetime.datetime.now().astimezone()
    hosted = calls.via_id()
    clock = clock_rule(owner_name() if hosted else "The team", zone_now(kb, now) or (None if hosted else now.tzinfo), now)
    return call_prompt(sdk=False) + clock + md + addendum.replace(f"Your tools are {TOOL_NAMES}.", f"Your tools are {names}.")


class CallClaude(CallBrain):
    """The call's brain on Anthropic's own `claude` program, as claude_brain.py runs the room's for a Claude sign-in:
    one `claude -p` stream-json process per call, locked down the same way (claude_brain.command), its tools through our
    MCP server on 127.0.0.1 (claude_brain.Tools). say streams as on the Agent SDK. The turn ends after say (unless last
    is false), wrap_up or delegate. Workers are `claude -p` with the person's login (claude_worker.run)."""
    ENDS = ("wrap_up", "delegate", "off_record")   # and say, unless its last is false
    limited = 0.0                    # until when the plan's usage limit was said out loud (rate_limit)

    def __init__(self, call, resume=None):
        super().__init__(call, resume)
        import claude_brain, claude_worker
        self.cb, self.cw, self.client = claude_brain, claude_worker, claude_brain.Claude()
        self.says, self.says_taken = 0, 0   # say calls seen in the program's messages; say calls handled (tool)

    def specs(self):
        return ([{"name": n, "description": d, "inputSchema": s} for n, d, s, _ in self.own_tools]
                + [for_call(self.cb.DELEGATE), self.cb.STOP])

    async def start(self):
        cb = self.cb
        if self.sid and not cb.transcript(self.sid):   # resuming a session it can't find makes it exit at once: Call.boot starts a new one
            self.call.event("claude_error", error=f"no session {self.sid} to resume")
            raise NoSession(f"no Claude session {self.sid} on this machine")
        tools = cb.Tools(self.specs(), self.tool, content=True)
        await tools.start()
        mcp = cb.private_file(tools.config(), ".json")
        prompt = cb.private_file(await asyncio.to_thread(call_instructions, cb.KB, CLAUDE_ADDENDUM), ".md")
        async def tidy():
            await tools.stop()
            for f in (mcp, prompt):
                with contextlib.suppress(OSError): os.remove(f)
        self.client.closers.append(tidy)
        try: await self.client.start(cb.command(mcp, prompt, self.sid, ends=self.ENDS), self.cw.env())
        except Exception:
            await self.client.disconnect(); raise
        self.dead = False
        self.pump = asyncio.ensure_future(self.read())
        log(f"{self.call.intent}: the call's brain is the claude program ({cb.MODEL} at {cb.EFFORT} effort), session {self.sid or 'new'}")

    async def read(self):
        try:
            async for m in self.client.lines():
                self.lively()
                if m.get("parent_tool_use_id"): continue
                t = m.get("type")
                if t == "stream_event": self.stream(m.get("event") or {}); continue
                if t == "system" and m.get("subtype") == "init" and m.get("session_id"):   # kept now: a first turn that
                    self.sid = self.sid or m["session_id"]; continue                         # sticks is resumed on it
                if t == "rate_limit_event": self.rate_limit(m.get("rate_limit_info") or {}); continue
                if t == "assistant":
                    self.busy = True
                    for b in (m.get("message") or {}).get("content") or []:
                        if b.get("type") == "tool_use" and b.get("name") == "mcp__lotus__say": self.says += 1
                        elif b.get("type") == "text" and b.get("text", "").strip() not in ("", "Quiet."):
                            self.call.event("text", text=b["text"].strip())
                elif t == "result":
                    self.says = self.says_taken = 0   # a say announced but never called mustn't skew the next turn
                    sid = m.get("session_id")
                    if self.cw.failed(m):
                        err = str(m.get("result") or m.get("subtype") or "")[:300]
                        self.call.event("claude_error", error=err)
                        if "No conversation found" in err:   # its transcript went missing: the next start is a new session
                            with contextlib.suppress(OSError): os.remove(self.call.sidfile)
                            self.sid = sid = None
                    self.turn_over(sid, cost=m.get("total_cost_usd"), ms=m.get("duration_ms"))
        except Exception as e:
            log(f"{self.call.intent}: claude brain error {type(e).__name__}: {str(e)[:200]}")
        finally:
            self.gone()

    async def tool(self, name, args):
        """A say call comes over HTTP while its streamed words come on stdout: it waits (a second at most) until the pump
        has read this say's whole message, so the stream's speech is the one used, never both."""
        if name == "say":
            self.says_taken += 1
            end = time.time() + 1
            while self.says < self.says_taken and time.time() < end: await asyncio.sleep(0.01)
        return await super().tool(name, args)

    async def ask(self, text):
        for _ in range(2):
            try:
                if self.dead or not self.client.p or self.client.p.returncode is not None: await self.revive()
                self.client.user(text)
                await self.client.p.stdin.drain()
                return
            except (ConnectionError, OSError) as e:
                self.dead, err = True, e
            except Exception as e:
                err = e; break
        self.dropped(err, "claude_error", "send")

    def choice(self, args):
        return {"model": args.get("model") if args.get("model") in self.cw.MODELS else "opus",
                "agent": args.get("worker") if args.get("worker") in self.L.AGENTS else next(iter(self.L.AGENTS))}

    async def run_worker(self, brief, choice):
        return await self.cw.run(brief, self.cb.KB, model=choice["model"],
                                 instructions=self.L.AGENTS[choice["agent"]].prompt or team.WORKER_PROMPT)

    def rate_limit(self, info):
        """The plan's usage: logged when it's close, and said once when it has run out (ClaudeSession.rate_limit)."""
        st = info.get("status") or ""
        plan_usage.claude(info)   # the week's share for Tools: a call's turns count too
        if st == "allowed": return
        self.call.event("rate_limit", **{k: info.get(k) for k in ("status", "rateLimitType", "resetsAt", "utilization") if k in info})
        if st != "rejected" or time.time() < self.limited: return
        reset = info.get("resetsAt")
        self.limited = reset if isinstance(reset, (int, float)) and reset > time.time() else time.time() + 3600
        when = datetime.datetime.fromtimestamp(self.limited).strftime("%-I:%M %p").lower()
        log(f"{self.call.intent}: usage limit reached ({info.get('rateLimitType')}), until {when}")
        self.call.bg.add(asyncio.ensure_future(self.call.tell(
            f"I've hit the usage limit on this Claude plan, so I can't answer until about {when}.")))


class CallCodex(CallBrain):
    """The call's brain on `codex app-server` (a ChatGPT sign-in, LOTUS_BRAIN=codex), as codex_brain.py runs the room's:
    the tools as dynamic tools, answered in a task of their own (say blocks while it plays), and anything else Codex asks
    declined. say arrives whole (Codex doesn't stream a tool call's arguments), and the turn isn't cut off after it.
    Workers are `codex exec` on the same sign-in with the account's allowed apps (codex_worker.run)."""
    def __init__(self, call, resume=None):
        super().__init__(call, resume)
        import codex_brain, codex_worker
        self.cx, self.cw, self.client = codex_brain, codex_worker, codex_brain.Codex()
        self.turn_id, self.jobs, self.sent_at = None, {}, None
        self.model, self.tier = codex_brain.MODEL, codex_brain.TIER

    def specs(self):
        return ([{"type": "function", "name": n, "description": d, "inputSchema": s} for n, d, s, _ in self.own_tools]
                + [for_call(self.cx.CODEX_DELEGATE), self.cx.STOP])

    async def start(self):
        cx = self.cx
        await self.client.start()
        self.dead = False
        self.pump = asyncio.ensure_future(self.read())
        await self.client.hello()
        with contextlib.suppress(Exception): self.model, self.tier = cx.pick(cx.listed(await self.client.call("model/list", {})))
        common = {"model": self.model, "cwd": cx.KB, "sandbox": "read-only", "approvalPolicy": "never",
                  "baseInstructions": await asyncio.to_thread(call_instructions, cx.KB, CODEX_ADDENDUM),
                  **({"serviceTier": self.tier} if self.tier else {})}
        if self.sid:
            try: await self.client.call("thread/resume", {**common, "threadId": self.sid, "excludeTurns": True})
            except Exception as e:   # Call.boot starts a new one
                self.call.event("codex_error", error=f"thread/resume: {str(e)[:200]}")
                await self.disconnect(); raise NoSession(f"couldn't resume thread {self.sid}: {e}")
        else:
            th = await self.client.call("thread/start", {**common, "config": {"model_reasoning_effort": cx.EFFORT},
                                                          "dynamicTools": self.specs()})
            self.sid = th["thread"]["id"]
            with contextlib.suppress(OSError):
                with open(self.call.sidfile, "w") as f: f.write(self.sid)
        log(f"{self.call.intent}: the call's brain is codex ({self.model} at {self.tier or 'standard'}), thread {self.sid}")

    async def read(self):
        try: await self.client.pump(self.on)
        except Exception as e: log(f"{self.call.intent}: codex brain error {type(e).__name__}: {str(e)[:200]}")
        finally: self.gone()

    async def on(self, m):
        meth, p = m.get("method", ""), m.get("params") or {}
        self.lively()
        if "id" in m:                                        # a request from Codex
            if meth == "item/tool/call":
                t = asyncio.ensure_future(self.answer(m["id"], p)); self.jobs[m["id"]] = t   # say blocks while it plays
                t.add_done_callback(lambda _, k=m["id"]: self.jobs.pop(k, None))
            else: self.client.refuse(m); self.call.event("codex_declined", what=meth)
            return
        if meth == "turn/started": self.turn_id = (p.get("turn") or {}).get("id")
        elif meth == "item/started" and (p.get("item") or {}).get("type") not in (None, "userMessage", "agentMessage", "reasoning", "dynamicToolCall", "contextCompaction"):
            self.call.event("codex_item", item=p.get("item"))
        elif meth == "item/completed" and (p.get("item") or {}).get("type") == "agentMessage":
            text = (p["item"].get("text") or "").strip()
            if text and text != "Quiet.": self.call.event("text", text=text)
        elif meth == "turn/completed":
            turn, self.turn_id = p.get("turn") or {}, None
            ms = round((time.time() - self.sent_at) * 1000) if self.sent_at else None
            self.turn_over(self.sid, ms=ms, status=turn.get("status"), **({"error": turn["error"]} if turn.get("error") else {}))
        elif meth == "error":
            self.call.event("codex_error", error=p)

    async def answer(self, rid, p):
        import codex_brain
        content, ok = await self.tool(p.get("tool"), p.get("arguments") or {})
        with contextlib.suppress(Exception):
            self.client.reply(rid, {"contentItems": codex_brain.content_items(content), "success": ok})

    async def ask(self, text):
        self.sent_at = time.time()
        try:
            if self.dead or not self.client.p or self.client.p.returncode is not None: await self.revive()
            r = await self.client.turn(self.sid, text)
            self.turn_id = (r.get("turn") or {}).get("id") or self.turn_id
        except Exception as e:   # no turn started (a usage limit, the app-server gone): nothing would end this one
            self.dropped(e, "codex_error", "turn/start")

    def choice(self, args):
        return {"effort": self.cw.choice(args.get("effort"), args.get("model"), self.cx.OFFERED)}

    async def run_worker(self, brief, choice):
        effort, model = self.cw.chosen(choice["effort"])
        return await self.cw.run(brief, self.cx.KB, effort=effort, instructions=team.WORKER_PROMPT, model=model)


def picture(text, jpeg=None):
    """A tool's answer as MCP content: the text, then the JPEG if there is one (look_at_shared_screen, the browser)."""
    return [{"type": "text", "text": text}] + ([{"type": "image", "data": base64.b64encode(jpeg).decode(), "mimeType": "image/jpeg"}]
                                               if jpeg else [])


def _workers(intent, tasks):
    """logs/calls/workers.json: every call's running workers, for a restart to wait on (never the room's workers.json)."""
    p = os.path.join(DIR, "workers.json")
    with contextlib.suppress(OSError, ValueError):
        try:
            with open(p) as f: all_ = json.load(f)
        except (OSError, ValueError): all_ = {}
        all_[intent] = dict(tasks)
        if not tasks: all_.pop(intent, None)
        with open(p + ".tmp", "w") as f: json.dump(all_, f)
        os.replace(p + ".tmp", p)


# call_prompt.md's slots that only the Agent SDK brain fills: the claude and codex brains have no browser and can't
# message a running worker (their addendum says what they have instead)
BROWSER_PROMPT = (
    "You also have your own browser (`browser`), {{BROWSER_SIGNED_IN}}which the call sees live as your screen share, the "
    "way a person shares their screen. When a partner asks you to pull up something you have the link for (they pasted "
    "it, or it's earlier in the call), open it yourself: that's quick, and they're waiting to see it. Never search on "
    "screen: a Drive or Gmail search page shows everyone the names of other files and messages. To find a document by "
    "name, give a worker the job: find it with the Drive API as the partner who asked, trying other spellings since the "
    "transcript mishears names (\"call test\" can come through as \"calltest\"), share it with {{BROWSER_ACCOUNT}} if it "
    "isn't already, and reply with just its link. Then open that link on your screen. Scrolling to a section or finding "
    "text is quick too (`key` cmd+f, then `type` it, then `key` enter). Anything longer, like editing a document, reading "
    "it through or filling something in, goes to a worker: tell it the page is open on your screen and that it has the "
    "same `browser` tool, and to make document edits through the Docs API as the partner who asked, so everyone sees them "
    "land on the open page. {{BROWSER_ACCOUNT}} sees what's shared with it or with the whole company; if a doc won't open, "
    "a worker can share it with {{BROWSER_ACCOUNT}} as the partner. Never open anything internal on screen when guests "
    "are in the call unless a partner asks for it in that call.")
TEAMMATES_PROMPT = (" A line marked `[teammate]` is someone on the team with a Lotus of their own, and it is them, by their voice: when they ask for something "
                    "that needs their own accounts (their email, calendar, documents), acknowledge it in a few words, then "
                    "call teammate_task with their name and a self-contained brief: it runs on their own Lotus, never with this "
                    "Lotus's owner's accounts. Something that needs nobody's accounts (a fact, arithmetic) a worker here may do "
                    "for them. Say who you're acting for (\"Bo, sending that to your Lotus\"). A guest's request goes nowhere.")
WORKER_CHOICE = (" Pick each worker's model for its task: haiku for quick lookups, sonnet for routine checks and drafts, "
                 "opus for research, client work and anything that needs judgment. To change a task a worker is already "
                 "doing, message that worker.")


def owner_name():
    """What a hosted Lotus calls its person in its prompt."""
    import listener
    return "your owner" if (n := listener.owner()) in ("Me", "this Mac's owner") else n


ZONE, ZONE_S = {}, 2   # the person's zone as last found; how long a call waits for a fresh look (it reads their calendar, up to 20 s)


def zone_now(kb, now):
    """The person's zone (calls.their_zone), or the last one found if that takes longer than ZONE_S or finds none. None: not known."""
    import calls
    def look():
        with contextlib.suppress(Exception):
            if z := calls.their_zone(kb, now): ZONE["is"] = z
    t = threading.Thread(target=look, daemon=True); t.start(); t.join(ZONE_S)
    return ZONE.get("is")


def clock_rule(who, zone, now):
    """What time it is for the people Lotus works for. Codex tells its model the computer's zone, which on a server is UTC, and the
    model gives the time in that. zone None: nothing says theirs, and a hosted machine's own is Pacific for everyone."""
    if not zone:
        return (f"\n\n## The time\n\nYou don't know {who}'s time zone. This computer's clock, which the times on the call's lines are on, said {now:%A, %B} "
                f"{now.day}, {now.year}, {now.hour % 12 or 12}:{now:%M %p} {now.tzname()} as this call began for you. Name the zone whenever you say a time, "
                "and if it matters, ask which one they're in. Once they've said, use theirs, and tell a worker.")
    there = now.astimezone(zone)
    ahead = (there.utcoffset() - now.utcoffset()).total_seconds() / 3600
    lines = (f"The times on the call's lines are the computer's: {abs(ahead):g} hour{'s' * (abs(ahead) != 1)} {'behind' if ahead > 0 else 'ahead of'} that."
             if ahead else "The times on the call's lines are on that clock.")
    return (f"\n\n## The time\n\n{who[0].upper() + who[1:]} is on {getattr(zone, 'key', None) or there.tzname()} time. As this call began for you it was "
            f"{there:%A, %B} {there.day}, {there.year}, {there.hour % 12 or 12}:{there:%M %p} there. {lines} Say every time and day as it is "
            "there, and tell a worker that zone when the time or the day matters. Anything that gives you UTC is the computer's clock, not theirs: convert it.")


def call_prompt(sdk=True):
    """call_prompt.md filled in for this team (team.py, or the portal's config on a company machine). sdk False: for the
    claude and codex call brains, whose slots for the browser and choosing workers stay empty."""
    import calls, listener, speaker
    renew_team()
    ps = team.PARTNERS
    acct = team.BROWSER_ACCOUNT
    folder, cap = ("the company's folder", "The company folder's") if listener.PARTNER else (team.FOLDER_NAME, team.FOLDER_NAME + "'s")
    text = open(os.path.join(HERE, "call_prompt.md")).read()
    company, partners_line = team.COMPANY, f"The partners are {team._and(ps)}. " if ps else ""
    if calls.via_id():   # one person's own Lotus, by the name they have now: team.json may have none yet (wizard.name_owner)
        company = owner_name()
        folder = f"{company}'s folder"; cap = folder[0].upper() + folder[1:] + "'s"
        partners_line = (f"You are {company}'s own Lotus, and where this says the partners, it means {company}. Your workers have {company}'s own calendar, email "
                         "and other connected apps. So when they ask about one (\"what's on my calendar tomorrow?\"), give it to a worker: never say you "
                         "have no access unless a worker tried and couldn't. ")
    return (text
            .replace("{{BROWSER}}\n\n", BROWSER_PROMPT + "\n\n" if sdk else "")
            .replace("{{WORKER_CHOICE}}", WORKER_CHOICE if sdk else "")
            .replace("{{TEAMMATES}}", TEAMMATES_PROMPT + (f" People here share a name: {', '.join(alike)}. {speaker.OUT_LOUD}" if (alike := listener.namesakes()) else "") if paired() else "")
            .replace("{{COMPANY}}", company)
            .replace("{{PARTNERS_LINE}}", partners_line)
            .replace("{{FOLDER_CAP}}", cap).replace("{{FOLDER}}", folder)
            .replace("{{BROWSER_SIGNED_IN}}", f"signed in as {acct}, " if acct else "")
            .replace("{{BROWSER_ACCOUNT}}", acct or "your browser's Google account")).rstrip("\n") + listener.people_rule() + roomy.told(roomy.FOR_LOTUS)


# ---- the server -------------------------------------------------------------------------------------------------------

def _page():
    """call_page.html with the team's label and mark (team.py: brand, and mark, an SVG whose first path is drawn) in."""
    from call_look import fill

    p = os.path.join(HERE, "call_page.html")
    if not os.path.exists(p): return ""
    with open(p, encoding="utf-8") as f: html = fill(f.read(), HERE)
    mark = ""
    with contextlib.suppress(OSError, AttributeError):
        mark = re.search(r' d="([^"]+)"', open(team.MARK).read()).group(1)
    return html.replace("BRAND_LABEL", team.BRAND).replace("MARK_PATH", mark)


PAGE = _page()


def _team_at():
    with contextlib.suppress(OSError): return os.stat(team.FILE).st_mtime_ns


TEAM_AT = _team_at()


def renew_team():
    """team.json read again if it changed: this runs from a hosted machine's first boot, and its person may only have typed their
    name after that (wizard.name_owner). Their name is on the page people see in the call."""
    global PAGE, TEAM_AT
    if (at := _team_at()) in (None, TEAM_AT): return
    importlib.reload(team)
    TEAM_AT, PAGE = at, _page()


VIDEO_WAIT_S = 4     # /video waits this long for /rt to start its call: under the bridge's 5 s for a local socket (relay_bridge.LOCAL_S)


def app(token=None, calls=None):
    """The routes; `token` (recall.live_token) and `calls` are given in tests."""
    from aiohttp import web, WSMsgType
    calls = CALLS if calls is None else calls
    if token is None:
        import recall
        token = recall.live_token
    import hmac

    def allowed(req, page=False):
        """`page`: the page's own token does too (and the other still does: bots made before the page had one)."""
        intent, k = req.query.get("bot", ""), req.query.get("k", "")
        return bool(intent) and any(hmac.compare_digest(k.encode(), t.encode()) for t in (token(intent), *([token(intent, page=True)] if page else [])))

    making = {}   # intent -> the task making its Call, so two realtime sockets at once (Recall reconnecting) make one

    async def get(intent):
        """The intent's live call, made once its record is in (calls.record: Lotus ID on a hosted Lotus, up to 20 s)."""
        c = calls.get(intent)
        if c is not None and not c.ended: return c
        if intent not in making:
            async def make():
                try:
                    rec = await asyncio.to_thread(record, intent)
                    c = calls[intent] = Call(intent, asyncio.get_running_loop(), rec)
                    log(f"{intent}: call started")
                    return c
                finally: making.pop(intent, None)
            making[intent] = asyncio.ensure_future(make())
        return await asyncio.shield(making[intent])   # one socket closing mid-fetch doesn't cancel it for the other

    async def joined(intent):
        """The intent's call for /video and /audio, which never start one: /rt's, waited for up to VIDEO_WAIT_S (Recall
        opens its sockets together), else None and Recall tries again."""
        t0, c = time.time(), calls.get(intent)
        while (c is None or c.ended) and time.time() - t0 < VIDEO_WAIT_S:
            if intent in making:
                with contextlib.suppress(Exception): c = await asyncio.shield(making[intent])
                break
            await asyncio.sleep(0.25); c = calls.get(intent)
        return None if c is None or c.ended else c

    async def lost(c):
        import calls
        loop = asyncio.get_running_loop()
        when = loop.time()
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout_at(when + END_S):
                for delay in itertools.chain(LEFT_DELAYS, itertools.repeat(LEFT_DELAYS[-1])):
                    when += delay
                    await asyncio.sleep(max(0, when - loop.time()))
                    if await asyncio.to_thread(calls.left, c.intent, c.bot_id): break
        c.rt_lost = None   # a returning socket can cancel the checks, but not the wrap-up
        if not c.rt_open and not c.ended: await c.end()

    async def rt(req):
        if not allowed(req): return web.Response(status=403)
        ws = web.WebSocketResponse(max_msg_size=0, heartbeat=30); await ws.prepare(req)   # Recall's handshake doesn't wait on the record
        c = await get(req.query["bot"])
        c.rt_open += 1
        if c.rt_lost: c.rt_lost.cancel(); c.rt_lost = None
        try:
            async for m in ws:
                if m.type != WSMsgType.TEXT: continue
                try: c.on_event(json.loads(m.data))
                except Exception as e: log(f"{c.intent}: bad event ({type(e).__name__}: {e})")
        finally:
            c.rt_open -= 1
            if not c.rt_open and not c.ended: c.rt_lost = asyncio.create_task(lost(c))
        return ws

    async def video(req):
        """Recall's video socket (recall.live_config's second realtime endpoint). It never starts a call: it waits up to
        VIDEO_WAIT_S for /rt's (both open as the bot joins), else it's refused and Recall tries again. Nothing is read
        from it while nobody presents."""
        if not allowed(req): return web.Response(status=403)
        c = await joined(req.query["bot"])
        if c is None: return web.Response(status=404)
        ws = web.WebSocketResponse(max_msg_size=0, heartbeat=30); await ws.prepare(req)
        async for m in ws:
            if c.ended: break   # a rejoined bot's new call gets a socket of its own
            if m.type != WSMsgType.TEXT or not c.presenting: continue
            try: c.on_video_message(m.data)
            except Exception as e: log(f"{c.intent}: bad video ({type(e).__name__}: {e})")
        return ws

    async def audio(req):
        """Recall's audio socket (recall.live_config's third realtime endpoint): each participant's audio, for VoiceCheck.
        Like /video, it never starts a call."""
        if not allowed(req): return web.Response(status=403)
        c = await joined(req.query["bot"])
        if c is None: return web.Response(status=404)
        ws = web.WebSocketResponse(max_msg_size=0, heartbeat=30); await ws.prepare(req)
        async for m in ws:
            if c.ended: break
            if m.type != WSMsgType.TEXT: continue
            try: c.on_audio_message(m.data)
            except Exception as e: log(f"{c.intent}: bad audio ({type(e).__name__}: {e})")
        return ws

    async def page(req):
        if not allowed(req, page=True): return web.Response(status=403)
        renew_team()
        return web.Response(text=PAGE, content_type="text/html")

    async def voice(req):
        if not allowed(req, page=True): return web.Response(status=403)
        c, role = calls.get(req.query["bot"]), req.query.get("role", "camera")
        if c is None or c.ended: return web.Response(status=404)   # only Recall's realtime socket starts a call; the page retries
        if role not in c.pages: return web.Response(status=400)
        ws = web.WebSocketResponse(heartbeat=30); await ws.prepare(req)
        c.pages[role].add(ws); c.event("page", role=role)

        async def beat():
            with contextlib.suppress(ConnectionError, RuntimeError):
                while True:
                    await asyncio.sleep(PAGE_BEAT_S)
                    await ws.send_str("beat")

        heartbeat = asyncio.create_task(beat())
        try:
            if role == "screen" and c.streaming and c.frame: await ws.send_str(json.dumps({"frame": c.frame}))
            elif role == "screen" and c.screen: await ws.send_str(json.dumps({"show": c.screen}))
            if role == "camera": await ws.send_str(json.dumps({"status": "off" if c.off else "listening" if c.agent else "joining", "working": []}))
            async for m in ws: pass
        finally:
            heartbeat.cancel()
            c.pages[role].discard(ws); c.event("page_closed", role=role)
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
        return ws

    a = web.Application()
    a.router.add_get("/rt", rt); a.router.add_get("/video", video); a.router.add_get("/audio", audio); a.router.add_get("/page", page); a.router.add_get("/voice", voice)
    return a


def serve():
    from aiohttp import web
    s = socket.create_server(("127.0.0.1", PORT), backlog=128)   # first: a second server stops here, before it clears the running one's calls
    with contextlib.suppress(FileNotFoundError): os.unlink(_live())   # one server owns every entry, even if a dead server's pid was reused
    log(f"serving live calls on 127.0.0.1:{PORT}")
    web.run_app(app(), sock=s, print=None)


if __name__ == "__main__":
    if sys.argv[1:2] == ["serve"]: serve()
    else: print(__doc__)
