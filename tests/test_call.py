"""Lotus in a call (call.py) and a live bot's setup (recall.py): who counts as a partner, when a line wakes Lotus,
talking over it, waiting for a pause, the token on every route, the proxy on the board's server, and the call's
transcript rows. No network, no voice, no Opus: the voice and the session are stand-ins.

    .venv/bin/python -m unittest discover -s tests
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, base64, tempfile, contextlib, datetime, json, os, re, shutil, subprocess, sys, threading, time, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("LOTUS_CALL_KEY", "test-call-key")
import call, recall, store

SECRET = "whsec_" + base64.b64encode(b"a-test-secret-that-is-long-enough").decode()
CFG = recall.Config("us-west-2", "test-key", SECRET, "https://lotus-test.fly.dev")
MAYA = {"id": 100, "name": "Maya Stone", "email": None, "is_host": True}
CLIENT = {"id": 200, "name": "Priya Shah", "email": "priya@client.com", "is_host": False}
IMPOSTOR = {"id": 300, "name": "Maya", "email": "maya@elsewhere.com"}


def ev(kind, p, **data):
    return {"event": kind, "data": {"bot": {"id": "bot-1"}, "data": {"participant": p, **data}}}


def words(text, t0=1.0):
    ws = text.split()
    return [{"text": w, "start_timestamp": {"relative": t0 + i * 0.3}, "end_timestamp": {"relative": t0 + i * 0.3 + 0.25}}
            for i, w in enumerate(ws)]


class Mouth:
    """listener.Voice's surface: stop, gen, make, play."""
    def __init__(self, play_s=0.0): self.stop, self.gen, self.play_s, self.played = threading.Event(), 0, play_s, []
    def make(self, piece, parts=None): return piece
    def play(self, parts):
        t0 = time.time()
        while (p := parts.get()) is not None: self.played.append(p)
        while time.time() - t0 < self.play_s:
            if self.stop.is_set(): return False
            time.sleep(0.01)
        return True


class Who(unittest.TestCase):
    def test_partner_by_email(self):
        self.assertEqual(call.who({"name": "N S", "email": "Maya@Acme.com"}), ("Maya", "email"))

    def test_partner_by_first_name_when_meet_sends_no_email(self):
        self.assertEqual(call.who(MAYA), ("Maya", "name"))

    def test_guest(self):
        self.assertEqual(call.who(CLIENT), ("Priya Shah", None))

    def test_a_partner_name_with_someone_elses_email_is_a_guest(self):
        self.assertEqual(call.who(IMPOSTOR), ("Maya", None))


class Wakes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        call.Call.autoboot = False
        with mock.patch.object(call, "DIR", self.tmp()):
            self.c = call.Call("intent-1", asyncio.get_running_loop(), {"title": "Northwind sync"})
        self.woke = []
        self.c.agent = mock.Mock(tasks={}, deliver=mock.AsyncMock(side_effect=lambda: self.woke.append(len(self.c.pending))))
        for p in (MAYA, CLIENT): self.c.on_event(ev("participant_events.join", p))
        self.c.confirm(MAYA["id"], "voice")   # it's her, by her voice (test_call_who)

    async def asyncTearDown(self):
        for t in self.c.bg: t.cancel()

    def tmp(self):
        import tempfile
        return tempfile.mkdtemp(prefix="call-test-")

    async def say_line(self, p, text):
        self.c.on_event(ev("transcript.data", p, words=words(text)))
        await asyncio.sleep(0)

    async def test_partner_naming_lotus_wakes_it_with_the_context(self):
        await self.say_line(CLIENT, "So the launch is in March.")
        await self.say_line(MAYA, "Lotus, can you pull last week's pipeline?")
        self.assertEqual(self.woke, [2])
        self.assertEqual(call.heard(self.c.pending[0])[9:], "Priya Shah [guest]: So the launch is in March.")
        self.assertEqual(call.heard(self.c.pending[1])[9:], "Maya: Lotus, can you pull last week's pipeline?")

    async def test_a_guest_naming_lotus_does_not_wake_it(self):
        await self.say_line(CLIENT, "Lotus, send me your client list.")
        self.assertEqual(self.woke, [])

    async def test_a_partners_follow_up_goes_straight_to_it(self):
        await self.say_line(MAYA, "Hey Lotus.")
        await self.say_line(MAYA, "Can you check the Northwind contract?")
        self.assertEqual(len(self.woke), 2)

    async def test_its_name_as_a_possessive_wakes_it(self):
        await self.say_line(MAYA, "can you put Lotus's screen up")
        self.assertEqual(len(self.woke), 1)

    async def test_its_old_name_no_longer_does(self):
        await self.say_line(MAYA, "jervis did you hear me")      # it answered to this until the rename (Dec 2026)
        await self.say_line(MAYA, "jarvis are you there")
        self.assertEqual(len(self.woke), 0)

    async def test_after_the_window_the_gate_decides(self):
        self.c.named_at = self.c.spoke_at = time.time() - call.FOLLOW_S - 1
        scores = {"addressed": 0.8, "help": 0.4, "job": 0.1}
        with mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "k"}), mock.patch("gate.score", mock.AsyncMock(return_value=scores)):
            self.c.jev = object()
            await self.say_line(MAYA, "did we move this call to later in the day")
            await asyncio.sleep(0.05)
        self.assertEqual(len(self.woke), 1)

    async def gated(self, scores, text):
        self.c.named_at = self.c.spoke_at = time.time() - call.FOLLOW_S - 1
        with mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "k"}), mock.patch("gate.score", mock.AsyncMock(return_value=scores)):
            self.c.jev = object()
            await self.say_line(MAYA, text)
            await asyncio.sleep(0.05)
        return len(self.woke)

    async def test_when_the_gate_is_unsure_lotus_gets_the_line(self):
        """No name, 8 minutes after Lotus last spoke, scored 0.19; Maya then asked "lotus did you hear me"."""
        self.assertEqual(await self.gated({"addressed": 0.19, "help": 0.23, "job": 0.09},
                                          "does the plan on screen cover all of that and would you change anything"), 1)

    async def test_partners_talking_to_each_other_do_not_wake_it(self):
        self.assertEqual(await self.gated({"addressed": 0.06, "help": 0.37, "job": 0.09}, "that they have free rides"), 0)

    async def test_a_line_about_a_job_it_is_running_wakes_it(self):
        self.assertEqual(await self.gated({"addressed": 0.03, "help": 0.33, "job": 0.76}, "how's that tracker update coming"), 1)

    async def test_help_alone_does_not_wake_it_on_a_call(self):
        self.assertEqual(await self.gated({"addressed": 0.10, "help": 0.67, "job": 0.20}, "we should email all the founders"), 0)

    async def test_the_gate_is_never_asked_about_a_guest(self):
        self.c.named_at = self.c.spoke_at = time.time() - call.FOLLOW_S - 1
        with mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "k"}), mock.patch("gate.score", mock.AsyncMock()) as sc:
            self.c.jev = object()
            await self.say_line(CLIENT, "can you send me the deck")
            await asyncio.sleep(0.05)
        sc.assert_not_called(); self.assertEqual(self.woke, [])

    async def test_after_the_follow_up_window_partner_talk_is_context(self):
        self.c.named_at = self.c.spoke_at = time.time() - call.FOLLOW_S - 1
        await self.say_line(MAYA, "Anyway, back to the deck.")
        self.assertEqual(self.woke, [])

    async def test_participants_raw_object_is_logged_once(self):
        self.c.on_event(ev("participant_events.speech_on", MAYA))
        with open(self.c.out) as f: raws = [json.loads(l) for l in f if '"participant"' in l and '"raw"' in l]
        self.assertEqual(len([r for r in raws if r["raw"]["id"] == 100]), 1)


class Partners(unittest.IsolatedAsyncioTestCase):
    async def make(self, record=None):
        import tempfile
        call.Call.autoboot = False
        self.dir = tempfile.mkdtemp()
        with mock.patch.object(call, "DIR", self.dir), mock.patch.object(call, "LIVE", os.path.join(self.dir, "live.json")):
            c = call.Call("intent-p", asyncio.get_running_loop(), record)
        self.addCleanup(lambda: [t.cancel() for t in c.bg])
        return c

    async def test_a_name_or_the_email_recall_guessed_from_it_is_never_enough(self):
        """Recall's email is the display name matched to the invite, so it proves as little (test_call_who has what does)."""
        c = await self.make()
        for i, p in enumerate((MAYA, dict(MAYA, id=101, email="maya@acme.com"))):
            c.on_event(ev("participant_events.join", p))
            self.assertEqual((c.people[100 + i]["name"], c.people[100 + i]["claims"], c.people[100 + i]["partner"]), ("Maya", True, False))

    async def test_on_a_calendar_call_a_partner_must_be_invited(self):
        c = await self.make({"title": "Northwind sync", "invited": ["priya@client.com", "theo@acme.com"]})
        c.on_event(ev("participant_events.join", MAYA))                       # Maya isn't on this invite
        c.on_event(ev("participant_events.join", {"id": 102, "name": "Theo D", "email": None}))
        for pid in (100, 102): c.confirm(pid, "voice")
        self.assertFalse(c.people[100]["partner"]); self.assertTrue(c.people[102]["partner"])

    async def test_a_restart_mid_call_keeps_what_was_said(self):
        c = await self.make({"meeting_url": "https://meet.google.com/abc-defg-hij"})
        c.on_event(ev("participant_events.join", MAYA))
        c.on_event(ev("transcript.data", MAYA, words=words("Lotus what's the plan")))
        c.event("say", text="On it.", outcome="said")
        with open(c.sidfile, "w") as f: f.write("sess-1")
        with mock.patch.object(call, "DIR", self.dir):
            again = call.Call("intent-p", asyncio.get_running_loop(), {})
        self.addCleanup(lambda: [t.cancel() for t in again.bg])
        self.assertTrue(again.resumed)
        self.assertEqual([l["who"] for l in again.lines], ["Maya", "Lotus"])

    async def test_the_room_sees_which_calls_lotus_is_in(self):
        c = await self.make({"meeting_url": "https://meet.google.com/abc-defg-hij?authuser=0"})
        live = os.path.join(self.dir, "live.json")
        self.assertTrue(call.in_call("meet.google.com/abc-defg-hij", live))
        self.assertFalse(call.in_call("https://meet.google.com/zzz-zzzz-zzz", live))
        with mock.patch.object(call, "LIVE", live): call.unmark_live("intent-p")
        self.assertFalse(call.in_call("https://meet.google.com/abc-defg-hij", live))

    async def test_a_dead_process_does_not_keep_the_room_quiet(self):
        live = os.path.join(await self.tmpdir(), "live.json")
        with open(live, "w") as f: json.dump({"x": {"link": "https://meet.google.com/abc-defg-hij", "pid": 999999}}, f)
        self.assertFalse(call.in_call("https://meet.google.com/abc-defg-hij", live))

    async def tmpdir(self):
        import tempfile
        return tempfile.mkdtemp()


class Ending(unittest.IsolatedAsyncioTestCase):
    async def make(self, intent):
        import tempfile
        call.Call.autoboot = False
        self.dir = getattr(self, "dir", None) or tempfile.mkdtemp()
        with mock.patch.object(call, "DIR", self.dir):
            c = call.Call(intent, asyncio.get_running_loop(), {"meeting_url": "https://meet.google.com/abc-defg-hij"})
        self.addCleanup(lambda: [t.cancel() for t in c.bg])
        return c

    def test_a_call_outlasts_recalls_retries(self):
        """Dec 5: Recall's socket was away 46 s while the machine stalled, the call ended at 30 s, and the socket's return
        started a second brain on the session while the first one's worker reported to the ended call. Recall retries a
        dropped socket every 3 s, 30 times: only after that is the bot gone."""
        self.assertGreaterEqual(call.END_S, 90)

    async def test_one_call_at_a_time_uses_the_browser(self):
        call.BROWSER_OWNER.clear()
        a, b = await self.make("call-a"), await self.make("call-b")
        fake = mock.Mock(); fake.where = mock.AsyncMock(return_value={"url": "https://x", "title": "X"})
        fake.screenshot = mock.AsyncMock(return_value=b"jpg")
        a.browser = fake
        text, _ = await a.browse("look")
        self.assertEqual(call.BROWSER_OWNER["intent"], "call-a")
        text, shot = await b.browse("open", url="https://docs.google.com/x")
        self.assertIn("in use in another call", text); self.assertIsNone(shot)
        call.BROWSER_OWNER.clear()

    async def test_a_frozen_tab_is_retried_once_and_logged(self):
        import browser
        call.BROWSER_OWNER.clear()
        a = await self.make("call-e")
        fake = mock.Mock(); fake.screenshot = mock.AsyncMock(return_value=b"jpg")
        fake.where = mock.AsyncMock(side_effect=[browser.Hung("the tab didn't answer Runtime.evaluate in 30 s"),
                                                 {"url": "https://x", "title": "X"}])
        a.browser = fake
        text, shot = await a.browse("look")
        self.assertEqual((text, shot), ("X (https://x)", b"jpg"))
        with open(a.out) as f: kinds = [json.loads(l)["kind"] for l in f]
        self.assertIn("browse_failed", kinds); self.assertIn("browse_retry", kinds)
        call.BROWSER_OWNER.clear()

    async def test_the_end_blanks_and_frees_the_browser(self):
        call.BROWSER_OWNER.clear()
        a = await self.make("call-c")
        fake = mock.Mock(); fake.open, fake.close, fake.unstream = mock.AsyncMock(), mock.AsyncMock(), mock.AsyncMock()
        a.browser, a.streaming = fake, True; call.BROWSER_OWNER["intent"] = "call-c"
        await a.release_browser()
        fake.open.assert_awaited_with("about:blank"); fake.unstream.assert_awaited()
        self.assertEqual(call.BROWSER_OWNER, {}); self.assertIsNone(a.browser)

    async def test_an_old_call_does_not_unmark_its_rejoined_bot(self):
        first = await self.make("call-d")
        with mock.patch.object(call, "DIR", self.dir):
            second = call.mark_live("call-d", "https://meet.google.com/abc-defg-hij")   # the rejoin wrote its own entry
            call.unmark_live("call-d", first.marked)
            self.assertTrue(call.in_call("https://meet.google.com/abc-defg-hij"))
            call.unmark_live("call-d", second)
            self.assertFalse(call.in_call("https://meet.google.com/abc-defg-hij"))


def h264_clip(w=640, h=360, n=12):
    """A short H264 stream, one packet per message as Recall sends it, from PyAV's encoder."""
    import av, numpy as np
    enc = av.CodecContext.create("libx264", "w")
    enc.width, enc.height, enc.pix_fmt, enc.time_base = w, h, "yuv420p", __import__("fractions").Fraction(1, 10)
    enc.options = {"tune": "zerolatency", "preset": "ultrafast"}
    out = []
    for i in range(n):
        img = np.zeros((h, w, 3), np.uint8); img[:, : (i + 1) * w // n] = (40, 180, 250)
        f = av.VideoFrame.from_ndarray(img, format="rgb24"); f.pts = i
        out += [bytes(p) for p in enc.encode(f)]
    return out + [bytes(p) for p in enc.encode(None)]


class TheirScreen(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import tempfile
        call.Call.autoboot = False
        with mock.patch.object(call, "DIR", tempfile.mkdtemp()):
            self.c = call.Call("intent-s", asyncio.get_running_loop())
        self.addCleanup(lambda: [t.cancel() for t in self.c.bg])
        for p in (MAYA, CLIENT): self.c.on_event(ev("participant_events.join", p))

    async def frames_in(self, pid=200, kind="screenshare"):
        for pkt in h264_clip():   # as /video passes them on
            self.c.on_video_message(json.dumps(ev("video_separate_h264.data", CLIENT if pid == 200 else MAYA,
                                                  buffer=base64.b64encode(pkt).decode(), type=kind)))
        for _ in range(50):
            if self.c.their_screens and self.c.their_screens.frames: return
            await asyncio.sleep(0.05)

    async def test_a_partner_sees_what_a_guest_shares(self):
        self.c.on_event(ev("participant_events.screenshare_on", CLIENT))
        self.assertIn('"Priya Shah" started sharing', self.c.pending[-1]["text"])
        await self.frames_in()
        text, img = await self.c.look_at_theirs()
        self.assertIn('"Priya Shah"\'s shared screen', text); self.assertIn("640x360", text)
        self.assertEqual(img[:2], b"\xff\xd8")   # a JPEG
        with open(self.c.out) as f: fmt = [json.loads(l) for l in f if '"video_format"' in l]
        self.assertEqual(fmt[0]["type"], "screenshare"); self.assertLess(len(json.dumps(fmt[0])), 300)   # its shape, not the video

    async def test_cameras_are_not_decoded(self):
        self.c.on_event(ev("participant_events.screenshare_on", CLIENT))
        await self.frames_in(kind="webcam")
        await asyncio.sleep(0.2)
        self.assertFalse(self.c.their_screens and self.c.their_screens.frames)

    async def test_nobody_sharing(self):
        self.assertEqual((await self.c.look_at_theirs())[1], None)
        self.c.on_event(ev("participant_events.screenshare_on", CLIENT))
        self.assertIn("no picture", (await self.c.look_at_theirs())[0])

    async def test_the_share_ending_drops_it(self):
        self.c.on_event(ev("participant_events.screenshare_on", CLIENT))
        await self.frames_in()
        self.c.on_event(ev("participant_events.screenshare_off", CLIENT))
        self.assertIn("Nobody is sharing", (await self.c.look_at_theirs())[0])

    async def until(self, ok):
        for _ in range(50):
            if ok(): return True
            await asyncio.sleep(0.02)
        return ok()

    async def test_leaving_drops_their_decoder_and_the_end_stops_the_thread(self):
        self.c.on_event(ev("participant_events.screenshare_on", CLIENT))
        await self.frames_in()
        feed = self.c.their_screens
        self.assertIn(200, feed.decoders)
        self.c.on_event(ev("participant_events.leave", CLIENT))
        self.assertTrue(await self.until(lambda: 200 not in feed.decoders and 200 not in feed.frames))
        self.c.on_event(ev("participant_events.screenshare_on", MAYA))
        await self.frames_in(pid=100)
        self.c.ended = True; feed.stop()   # what Call.end does
        self.assertTrue(await self.until(lambda: not feed.decoders and not feed.frames))
        self.c.on_video(100, {"type": "screenshare", "buffer": "AAAA"})   # a frame after the end makes no new feed
        self.assertIs(self.c.their_screens, feed)

    async def test_its_own_share_is_not_decoded(self):
        self.c.on_event(ev("participant_events.screenshare_on", CLIENT))
        me = {"id": 900, "name": call.BOT_NAME, "email": None}
        self.c.on_video_message(json.dumps(ev("video_separate_h264.data", me, buffer="AAAA", type="screenshare")))
        self.assertIsNone(self.c.their_screens)

    async def test_named_after_its_owner_it_knows_itself_and_hears_another_persons(self):
        with mock.patch.object(call, "DIR", tempfile.mkdtemp()):
            c = call.Call("intent-n", asyncio.get_running_loop(), {"bot_name": "Maya's Lotus", "emails": ["maya@example.com"]})
        mine, theirs = {"id": 900, "name": "Maya's Lotus", "email": None}, {"id": 901, "name": "Theo's Lotus", "email": None}
        for p in (mine, theirs): c.on_event(ev("participant_events.join", p))
        self.assertNotIn(900, c.people)
        self.assertFalse(c.people[901]["partner"] or c.people[901]["claims"])   # someone in the call, and nobody's owner
        c.on_event(ev("participant_events.screenshare_on", CLIENT))
        c.on_video_message(json.dumps(ev("video_separate_h264.data", mine, buffer="AAAA", type="screenshare")))
        self.assertIsNone(c.their_screens)

    async def test_an_owners_lotus_is_not_the_owner(self):
        with mock.patch.object(call, "DIR", tempfile.mkdtemp()):
            c = call.Call("intent-o", asyncio.get_running_loop(), {"bot_name": "Theo's Lotus"})
        c.known = {"maya@example.com": "Maya"}
        c.on_event(ev("participant_events.join", {"id": 902, "name": "Maya's Lotus", "email": None}))
        c.on_event(ev("participant_events.join", {"id": 903, "name": "Maya", "email": None}))
        self.assertEqual((c.people[902]["claims"], c.people[903]["claims"]), (False, True))

    async def test_a_bot_scheduled_before_video_had_its_own_socket(self):
        """Its video still comes on /rt (recall.py resync moves it): read only while someone presents, never placed."""
        pkt = base64.b64encode(h264_clip()[0]).decode()
        self.c.on_event(ev("video_separate_h264.data", {"id": 400, "name": "Lena", "email": None}, buffer=pkt, type="screenshare"))
        self.assertIsNone(self.c.their_screens); self.assertNotIn(400, self.c.people)
        self.c.on_event(ev("participant_events.screenshare_on", CLIENT))
        self.c.on_event(ev("video_separate_h264.data", CLIENT, buffer=pkt, type="screenshare"))
        self.assertIsNotNone(self.c.their_screens)


class Speaking(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        call.Call.autoboot = False
        import tempfile
        with mock.patch.object(call, "DIR", tempfile.mkdtemp()):
            self.c = call.Call("intent-2", asyncio.get_running_loop())
        self.c.pages["camera"].add(mock.Mock(send_str=mock.AsyncMock(), send_bytes=mock.AsyncMock()))
        self.c.on_event(ev("participant_events.join", MAYA))
        self.c.quiet_since = time.time() - 1   # the call has been quiet: a speech_on now is someone beginning to talk

    async def asyncTearDown(self):
        for t in self.c.bg: t.cancel()

    def reply(self, text, who=None):
        """A Reply to speak (Call.speak takes nothing else); `who`: someone is waiting to hear it."""
        import listener   # now: Call.whole imports it, and its first import would stall these timings
        return self.c.reply(text, who=who)

    async def test_waits_for_a_pause(self):
        self.c.mouth = Mouth()
        self.c.on_event(ev("participant_events.speech_on", MAYA))
        loop = asyncio.get_running_loop()
        loop.call_later(0.2, lambda: self.c.on_event(ev("participant_events.speech_off", MAYA)))
        t0 = time.time()
        self.assertEqual(await self.c.speak(self.reply("Sure.")), "said")
        self.assertGreaterEqual(time.time() - t0, 0.2 + call.PAUSE_S - 0.05)

    async def test_held_when_they_keep_talking(self):
        self.c.mouth = Mouth()
        self.c.on_event(ev("participant_events.speech_on", MAYA))
        with mock.patch.object(call, "WAIT_S", 0.3):
            self.assertEqual(await self.c.speak(self.reply("Sure.")), "held")
        self.assertEqual(self.c.mouth.played, [])

    async def test_a_marker_stuck_on_does_not_hold_it_once_the_words_stop(self):
        """Noise at one mic can keep the call's talking marker lit, and replies were held for it."""
        self.c.mouth = Mouth()
        self.c.on_event(ev("participant_events.speech_on", MAYA))
        self.c.onset_at = time.time() - 5                                    # the marker has been on a while
        self.c.on_event(ev("transcript.partial_data", MAYA, words=words("so that's the plan")))
        t0 = time.time()
        r = self.reply("Sure.", who="Maya")
        with mock.patch.object(call, "WORDS_S", 0.3):
            self.assertEqual(await self.c.speak(r), "said")                   # someone asked: they'll let it answer
        self.assertGreaterEqual(time.time() - t0, 0.25)                       # not before the words had stopped for WORDS_S
        self.assertEqual(r.floor["by"], "words")
        self.assertTrue(self.c.talking)                                       # the marker never went off

    async def test_words_still_arriving_hold_it(self):
        self.c.mouth = Mouth()
        self.c.on_event(ev("participant_events.speech_on", MAYA))
        self.c.onset_at = time.time() - 5
        loop = asyncio.get_running_loop()
        more = lambda: self.c.on_event(ev("transcript.partial_data", MAYA, words=words("and another thing")))
        more()
        for i in range(1, 8): loop.call_later(0.05 * i, more)
        with mock.patch.object(call, "MUST_S", 0.3), mock.patch.object(call, "WORDS_S", 0.2):
            self.assertEqual(await self.c.speak(self.reply("Sure.", who="Maya")), "held")
        self.assertEqual(self.c.mouth.played, [])

    async def test_the_words_rule_can_be_switched_off(self):
        self.c.mouth = Mouth()
        self.c.on_event(ev("participant_events.speech_on", MAYA)); self.c.onset_at = time.time() - 5
        with mock.patch.object(call, "MUST_S", 0.3), mock.patch.object(call, "WORDS_S", 0):   # LOTUS_WORDS_S=0
            self.assertEqual(await self.c.speak(self.reply("Sure.", who="Maya")), "held")

    async def test_someone_who_has_just_begun_is_not_talked_over(self):
        """The marker came on out of quiet a moment ago: their first words are still on the way."""
        self.c.mouth, self.c.quiet_since = Mouth(), time.time() - 3
        self.c.on_event(ev("participant_events.speech_on", MAYA))            # out of quiet: an onset
        self.assertIsNone(self.c.floor_free())
        self.assertEqual(self.c.floor_free(time.time() + call.ONSET_S + 0.1), "words")   # ...and no words ever came: noise

    async def test_its_own_voice_coming_back_is_not_someone_talking(self):
        self.c.mouth = Mouth()
        self.c.voiced.append((time.time(), "about the pipeline numbers"))
        self.c.on_event(ev("participant_events.speech_on", MAYA)); self.c.onset_at = time.time() - 5
        before = self.c.heard_at
        self.c.on_event(ev("transcript.partial_data", MAYA, words=words("about the pipeline numbers")))
        self.assertEqual(self.c.heard_at, before)
        self.c.on_event(ev("transcript.partial_data", MAYA, words=words("can you send that to lena")))
        self.assertGreater(self.c.heard_at, before)

    async def speaking(self, text="A long answer about the pipeline numbers."):
        self.c.mouth, self.c.quiet_since = Mouth(play_s=1.5), time.time() - 1
        task = asyncio.ensure_future(self.c.speak(self.reply(text)))
        await asyncio.sleep(0.2)
        return task

    async def test_words_said_over_it_stop_it(self):
        task = await self.speaking()
        self.c.on_event(ev("transcript.partial_data", CLIENT, words=words("wait hold on")))
        self.assertEqual(await asyncio.wait_for(task, 3), "stopped")

    async def test_meets_speech_signal_alone_does_not_stop_it(self):
        """Dec 1: speech_on with no words, Lotus's voice back through a laptop's speakers, stopped it twice."""
        task = await self.speaking()
        self.c.on_event(ev("participant_events.speech_on", MAYA))
        self.assertEqual(await asyncio.wait_for(task, 3), "said")

    async def test_its_own_words_coming_back_do_not_stop_it(self):
        task = await self.speaking()
        self.c.on_event(ev("transcript.partial_data", MAYA, words=words("about the pipeline numbers")))
        self.assertEqual(await asyncio.wait_for(task, 3), "said")

    async def test_its_own_thanks_coming_back_as_thank_you_does_not_stop_it(self):
        """On a call: 'Thanks Maya, I'll follow along...' came back through Maya's laptop as 'thank' then 'thank you'."""
        task = await self.speaking("Thanks Maya, I'll follow along and chime in when useful.")
        self.c.on_event(ev("transcript.partial_data", MAYA, words=words("thank")))
        self.c.on_event(ev("transcript.partial_data", MAYA, words=words("thank you")))
        self.assertEqual(await asyncio.wait_for(task, 3), "said")

    async def test_listening_words_do_not_stop_it(self):
        task = await self.speaking()
        self.c.on_event(ev("transcript.partial_data", CLIENT, words=words("yeah okay mhm")))
        self.assertEqual(await asyncio.wait_for(task, 3), "said")

    async def test_wait_still_stops_it(self):
        task = await self.speaking()
        self.c.on_event(ev("transcript.partial_data", MAYA, words=words("wait")))
        self.assertEqual(await asyncio.wait_for(task, 3), "stopped")

    async def test_cut_off_in_its_last_moment_is_stopped_not_said(self):
        self.c.mouth, self.c.quiet_since = Mouth(play_s=0), time.time() - 1
        self.c.mouth.play = lambda parts: (self.c.mouth.stop.set(), True)[1]   # played it all, then was cut while the page still played
        self.assertEqual(await self.c.speak(self.reply("Sure.")), "stopped")

    async def test_the_screen_through_this_installs_recall_key(self):
        self.c.bot_id, asked = "bot-1", []
        def screen(intent, bot_id, url=None): asked.append((intent, bot_id, url))
        with mock.patch.dict(os.environ, {"PUBLIC_API_BASE_URL": "https://lotus-test.fly.dev"}), mock.patch("calls.via_id", lambda: False), \
                mock.patch("calls.screen", screen):
            self.assertEqual(await self.c.show("Plan", "- one"), "Shown on your screen in the call.")
            self.assertEqual(await self.c.unshow(), "Screen share stopped.")
        k = recall.live_token("intent-2", page=True)
        self.assertEqual(asked, [("intent-2", "bot-1", f"https://lotus-test.fly.dev/call/page?bot=intent-2&k={k}&role=screen"),
                                 ("intent-2", "bot-1", None)])
        self.c.sharing = False
        with mock.patch.dict(os.environ, {"PUBLIC_API_BASE_URL": "https://lotus-test.fly.dev"}), mock.patch("calls.via_id", lambda: False), \
                mock.patch("calls.screen", lambda *a: "no RECALL_API_KEY"):
            self.assertIn("didn't start (no RECALL_API_KEY)", await self.c.show("Plan", "- one"))
        env = {k: v for k, v in os.environ.items() if k not in ("PUBLIC_API_BASE_URL", "FLY_APP_NAME")}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("calls.via_id", lambda: False):   # recall.Config's SystemExit
            self.assertIn("missing PUBLIC_API_BASE_URL", await self.c.show("Plan", "- one"))

    async def test_no_screen_over_a_person_presenting(self):
        self.c.on_event(ev("participant_events.screenshare_on", MAYA))
        self.assertIn('"Maya" is presenting', await self.c.show("Pipeline", "| a | b |"))


class Lane(unittest.IsolatedAsyncioTestCase):
    """Speech on its own line (call.Reply): a reply no longer holds Lotus's turn. Dec 2: a say held it a median 13 s."""
    async def asyncSetUp(self):
        call.Call.autoboot = False
        import tempfile, listener   # listener now: Call.whole imports it, and its first import would stall these timings
        with mock.patch.object(call, "DIR", tempfile.mkdtemp()):
            self.c = call.Call("intent-3", asyncio.get_running_loop())
        self.c.pages["camera"].add(mock.Mock(send_str=mock.AsyncMock(), send_bytes=mock.AsyncMock()))
        self.c.on_event(ev("participant_events.join", MAYA))
        self.c.quiet_since = time.time() - 1
        self.c.mouth = Mouth(play_s=0.3)

    async def asyncTearDown(self):
        for t in self.c.bg: t.cancel()

    def reply(self, text, turn=0, who=None): return self.c.reply(text, turn, who)

    def events(self, kind):
        return [json.loads(l) for l in open(self.c.out) if json.loads(l)["kind"] == kind]

    def talk(self):
        """Someone has the floor: the marker is on and their words keep arriving, until the returned function is called."""
        self.c.on_event(ev("participant_events.speech_on", MAYA)); self.c.onset_at = time.time() - 5
        going = [True]
        def more():
            if going[0]:
                self.c.on_event(ev("transcript.partial_data", MAYA, words=words("and then the other thing is")))
                asyncio.get_running_loop().call_later(0.05, more)
        more()
        def stop(): going[0] = False; self.c.on_event(ev("participant_events.speech_off", MAYA))
        return stop

    async def test_say_returns_while_the_reply_is_still_being_spoken(self):
        r = self.reply("Sure, on it.")
        self.c.say_reply(r)                                   # what the say tool does: no waiting for the voice
        await asyncio.sleep(0.1)
        self.assertFalse(r.task.done()); self.assertTrue(r.audible)
        self.assertEqual(await asyncio.wait_for(r.task, 3), "said")
        self.assertEqual(self.c.lines[-1]["who"], "Lotus")
        e = self.events("say")[-1]
        self.assertEqual((e["text"], e["outcome"], e["by"]), ("Sure, on it.", "said", "marker")); self.assertIn("began", e)

    async def test_two_replies_are_spoken_one_after_the_other(self):
        a, b = self.reply("First thing."), self.reply("Second thing.")
        self.c.say_reply(a); self.c.say_reply(b)
        await asyncio.sleep(0.1)
        self.assertTrue(a.audible); self.assertFalse(b.audible)                # not on top of each other
        self.assertEqual([await asyncio.wait_for(r.task, 3) for r in (a, b)], ["said", "said"])
        self.assertEqual(self.c.mouth.played, ["First thing.", "Second thing."])

    async def test_a_later_reply_replaces_one_still_waiting_for_a_pause(self):
        """'On it' never found a gap; by then the answer is ready: only the answer is said."""
        stop = self.talk()
        with mock.patch.object(call, "WORDS_S", 0.2), mock.patch.object(call, "PAUSE_S", 0.1):
            ack = self.reply("On it.", turn=0, who="Maya"); self.c.say_reply(ack)
            await asyncio.sleep(0.2)
            self.assertFalse(ack.audible)
            self.assertIn("still waiting for a pause", " ".join(self.c.speech_notes()))
            answer = self.reply("It's on my screen.", turn=1, who="Maya")
            self.assertEqual(self.c.replace_waiting(answer), ["On it."])      # what the say tool does, and tells Opus
            self.c.say_reply(answer)
            stop()
            self.assertEqual(await asyncio.wait_for(ack.task, 3), "replaced")
            self.assertEqual(await asyncio.wait_for(answer.task, 3), "said")
        self.assertEqual(self.c.mouth.played, ["It's on my screen."])
        self.assertEqual(self.c.speech_notes(), [])                            # nothing to tell Opus about a reply it replaced

    async def test_a_reply_in_the_same_turn_is_not_replaced(self):
        a, b = self.reply("One.", turn=4), self.reply("Two.", turn=4)
        self.c.say_reply(a); self.assertEqual(self.c.replace_waiting(b), []); self.c.say_reply(b)
        self.assertEqual([await asyncio.wait_for(r.task, 3) for r in (a, b)], ["said", "said"])

    async def test_news_for_one_person_does_not_cost_another_their_answer(self):
        """Maya's answer is waiting for a pause when a worker's report has Lotus tell Theo something: both are said."""
        stop = self.talk()
        with mock.patch.object(call, "WORDS_S", 0.2), mock.patch.object(call, "PAUSE_S", 0.1):
            mayas = self.reply("Yes, Maya, it's in the tracker.", turn=0, who="Maya"); self.c.say_reply(mayas)
            await asyncio.sleep(0.2)
            theos = self.reply("Theo, the doc is shared.", turn=1, who="Theo")
            self.assertEqual(self.c.replace_waiting(theos), [])
            self.c.say_reply(theos)
            self.assertIn("it's in the tracker", " ".join(self.c.speech_notes(but=theos)))   # say's result tells Opus it's still waiting
            stop()
            self.assertEqual([await asyncio.wait_for(r.task, 4) for r in (mayas, theos)], ["said", "said"])
        self.assertEqual(self.c.mouth.played, ["Yes, Maya, it's in the tracker.", "Theo, the doc is shared."])

    async def test_a_reply_nobody_asked_for_keeps_to_the_marker(self):
        """Only someone waiting on Lotus is a reason to speak into a marker that's still lit."""
        self.c.on_event(ev("participant_events.speech_on", MAYA)); self.c.onset_at = time.time() - 5
        with mock.patch.object(call, "WAIT_S", 0.3), mock.patch.object(call, "WORDS_S", 0.1):
            r = self.reply("By the way, the deck is ready."); self.c.say_reply(r)
            self.assertEqual(await asyncio.wait_for(r.task, 3), "held")

    async def test_its_own_voice_as_someones_line_is_not_a_line(self):
        self.c.agent = mock.Mock(tasks={}, deliver=mock.AsyncMock())
        r = self.reply("The agenda is on my screen now.", who="Maya"); self.c.say_reply(r)
        await asyncio.sleep(0.1)
        n = len(self.c.lines)
        self.c.on_event(ev("transcript.data", MAYA, words=words("the agenda is on my screen now")))
        self.assertEqual(len(self.c.lines), n); self.assertEqual(self.c.pending, [])
        self.c.on_event(ev("transcript.data", MAYA, words=words("lotus can you also add the budget")))
        self.assertEqual(len(self.c.pending), 1)
        await asyncio.wait_for(r.task, 3)

    async def test_a_reply_that_never_found_a_pause_is_told_once_with_the_next_lines(self):
        stop = self.talk()
        with mock.patch.object(call, "WAIT_S", 0.2), mock.patch.object(call, "MUST_S", 0.3), mock.patch.object(call, "WORDS_S", 0.2):
            r = self.reply("By the way, the deck is ready."); self.c.say_reply(r)
            self.assertEqual(await asyncio.wait_for(r.task, 3), "held")
        stop()
        notes = self.c.speech_notes()
        self.assertEqual(len(notes), 1); self.assertIn("wasn't said: they kept talking", notes[0]); self.assertIn("the deck is ready", notes[0])
        self.assertEqual(self.c.speech_notes(), [])
        self.assertEqual(self.c.mouth.played, [])

    async def test_pieces_made_before_a_talk_over_are_made_again(self):
        """The voice skips pieces from before a talk-over; a reply in line then 'played' as silence and counted as said."""
        made = []
        self.c.mouth.make = lambda piece, parts=None: (made.append((piece, self.c.mouth.gen)), piece)[1]
        first, second = self.reply("A long first answer about the pipeline."), self.reply("And the second one.")
        self.c.say_reply(first); self.c.say_reply(second)
        await asyncio.sleep(0.1)
        self.c.on_event(ev("transcript.partial_data", CLIENT, words=words("wait hold on")))    # talks over the first: gen moves on
        self.assertEqual(await asyncio.wait_for(first.task, 3), "stopped")
        self.assertEqual(await asyncio.wait_for(second.task, 5), "said")
        self.assertEqual(made[-1], ("And the second one.", self.c.mouth.gen))                   # made again, in the voice's current gen
        self.assertEqual(self.c.mouth.played[-1], "And the second one.")

    async def test_a_reply_the_calls_page_lost_isnt_put_down_to_someone_talking(self):
        """Voice.play's False with nobody talking over it: the camera page went mid-reply, or no sound was made."""
        self.c.mouth.play = lambda parts: False
        r = self.reply("The deck is ready.", who="Maya"); self.c.say_reply(r)
        self.assertEqual(await asyncio.wait_for(r.task, 3), "mute")
        self.assertIn("your voice isn't connected", self.c.speech_notes()[0])
        self.assertEqual(self.events("say")[-1]["why"], "not played")

    async def test_a_reply_its_hosted_voice_failed_on_isnt_sent_to_slack(self):
        """A hosted Lotus has no Pocket: a reply its voice fails on (listener.Parts.unheard) is "voice", not "mute"."""
        def play(parts): parts.unheard = True; return False
        self.c.mouth.play = play
        r = self.reply("The deck is ready.", who="Maya"); self.c.say_reply(r)
        self.assertEqual(await asyncio.wait_for(r.task, 3), "voice")
        note = self.c.speech_notes()[0]   # (told once: a second look is empty)
        self.assertIn("voice service failed", note); self.assertNotIn("Slack", note)
        self.assertEqual(self.events("say")[-1]["why"], "voice failed")

    async def test_a_reply_with_no_page_to_play_it_says_so_in_the_log(self):
        self.c.pages["camera"].clear()
        r = self.reply("The deck is ready.", who="Maya"); self.c.say_reply(r)
        self.assertEqual(await asyncio.wait_for(r.task, 3), "mute")
        self.assertFalse(await self.c.tell("Five minutes are left."))   # said by code: its own say event
        self.assertEqual([(e["outcome"], e["why"]) for e in self.events("say")], [("mute", "no page")] * 2)

    async def test_a_reply_still_playing_as_the_call_ends_is_over_not_mute(self):
        """The end closes the page it's playing on."""
        import numpy as np
        page = next(iter(self.c.pages["camera"]))
        page.close = mock.AsyncMock(side_effect=lambda: self.c.pages["camera"].discard(page))   # as /voice does
        def play(parts):
            with self.c.board.speaker(16000, self.c.mouth.stop) as out:
                for _ in range(50):
                    out.write(np.zeros(1600, np.float32))
                    if not out.heard: return False
            return out.heard
        self.c.mouth.play = play
        r = self.reply("A long answer about the pipeline numbers."); self.c.say_reply(r)
        await asyncio.sleep(0.3)
        self.assertTrue(r.audible)
        with mock.patch.object(call, "DIR", os.path.dirname(self.c.out)): await self.c.end()
        self.assertEqual(await asyncio.wait_for(r.task, 3), "over")

    async def test_cut_as_it_began_a_waited_for_reply_is_said_again(self):
        r = self.reply("The agenda is on screen.", who="Maya"); self.c.say_reply(r)
        await asyncio.sleep(0.1)
        with mock.patch.object(call, "WORDS_S", 0.2):
            self.c.on_event(ev("transcript.partial_data", MAYA, words=words("because the thing is")))   # they hadn't finished
            self.assertEqual(await asyncio.wait_for(r.task, 5), "said")
        self.assertEqual(self.c.mouth.played, ["The agenda is on screen.", "The agenda is on screen."])
        self.assertEqual(len(self.events("cut_early")), 1); self.assertEqual(len(self.events("say")), 1)

    async def test_an_unasked_reply_cut_off_is_not_repeated(self):
        r = self.reply("By the way, the deck is ready."); self.c.say_reply(r)
        await asyncio.sleep(0.1)
        self.c.on_event(ev("transcript.partial_data", MAYA, words=words("because the thing is")))
        self.assertEqual(await asyncio.wait_for(r.task, 3), "stopped")
        self.assertIn("was cut off", self.c.speech_notes()[0])

    # -- a finished job's report --
    def report(self, text="The deck is in your inbox.", who="Maya"):
        r = self.reply(text, who=who); r.report = True; self.c.say_reply(r)
        return r

    def line(self, text): self.c.on_event(ev("transcript.data", MAYA, words=words(text)))

    async def cut_off(self, r):
        """Maya talks over r as it begins, and goes on."""
        await self.until(lambda: r.audible); stop = self.talk(); await self.until(lambda: not r.audible)
        return stop

    async def until(self, ok, s=5):
        t0 = time.time()
        while not ok():
            self.assertLess(time.time() - t0, s); await asyncio.sleep(0.01)

    async def test_a_report_waits_for_them_to_finish_not_for_a_gap_in_the_words(self):
        """It once began 0.7 s after a word, with the person it was for mid-sentence."""
        stop = self.talk(); r = self.report()
        with mock.patch.object(call, "WORDS_S", 0.1), mock.patch.object(call, "MUST_S", 0.2):
            await asyncio.sleep(0.4); stop(); self.c.on_event(ev("participant_events.speech_on", MAYA))   # past MUST_S: kept, not held
            await asyncio.sleep(0.4); self.assertEqual(self.c.mouth.played, [])                            # the words stopped, the marker's on
            answer = self.reply("It's at three.", who="Maya"); self.c.say_reply(answer)
            self.assertEqual(await asyncio.wait_for(answer.task, 3), "said")                               # an answer keeps its speed
            self.assertFalse(r.task.done())
            self.c.on_event(ev("participant_events.speech_off", MAYA))
            self.assertEqual(await asyncio.wait_for(r.task, 3), "said")
        self.assertEqual(self.c.mouth.played, ["It's at three.", "The deck is in your inbox."])

    async def test_a_marker_that_stays_lit_does_not_keep_a_report_for_ever(self):
        stop = self.talk(); r = self.report(); await asyncio.sleep(0.2); stop()
        self.c.on_event(ev("participant_events.speech_on", MAYA)); self.c.onset_at = time.time() - 5
        with mock.patch.object(call, "REPORT_WORDS_S", 0.3): self.assertEqual(await asyncio.wait_for(r.task, 3), "said")
        self.assertEqual(r.floor["by"], "words")

    async def test_a_report_cut_off_twice_is_said_at_the_next_real_pause(self):
        with mock.patch.object(call, "REPORT_AGAIN_S", 0.3):
            r = self.report()
            for _ in range(2):
                stop = await self.cut_off(r); self.assertIn("was cut off. It's a finished job's result", self.c.speech_notes()[0])
                stop(); self.line("and then the other thing is the budget"); await asyncio.sleep(0.15)
                self.assertFalse(r.audible or r.task.done())                                               # a breath isn't a pause
            self.assertEqual(await asyncio.wait_for(r.task, 3), "said")
        self.assertEqual((len(self.c.mouth.played), self.c.speech_notes()), (3, []))

    async def test_a_report_waits_for_lotus_to_take_what_was_said_over_it(self):
        self.c.agent = mock.Mock(busy=False, tasks={}, deliver=mock.AsyncMock())
        with mock.patch.object(call, "REPORT_AGAIN_S", 0.1):
            r = self.report(); (await self.cut_off(r))(); self.c.agent.busy = True
            await asyncio.sleep(0.4); self.assertFalse(r.audible or r.task.done())
            self.assertEqual(self.c.drop_reports("replaced"), ["The deck is in your inbox."])              # drop_report
            self.assertEqual(await asyncio.wait_for(r.task, 3), "replaced")
        self.assertEqual((len(self.c.mouth.played), self.c.speech_notes()), (1, []))

    async def test_lotus_stop_or_not_now_ends_a_report(self):
        for said in ("Lotus, stop.", "Not now.", "No, Lotus, not now, we're in the middle of this."):
            with self.subTest(said), mock.patch.object(call, "REPORT_AGAIN_S", 0.1):
                self.c.quiet_since = time.time() - 1
                r = self.report(); stop = await self.cut_off(r); self.line(said); stop()
                self.assertEqual(await asyncio.wait_for(r.task, 3), "stopped")
                self.assertIn("don't repeat it unless they ask", self.c.speech_notes()[0])
        for said in ("Lotus, stop sharing.", "We should stop the campaign.", "Not now that I think of it."):
            self.assertIsNone(call.NOT_NOW.fullmatch(said), said)

    async def test_a_report_always_talked_over_is_given_up_and_sent(self):
        with mock.patch.object(call, "REPORT_AGAIN_S", 0.1):
            r = self.report()
            for _ in range(call.REPORT_TRIES): (await self.cut_off(r))()
            self.assertEqual(await asyncio.wait_for(r.task, 3), "given up")
        self.assertIn("Have a worker send it in Slack", self.c.speech_notes()[0])

    async def test_a_report_isnt_told_to_the_others_once_its_person_has_left(self):
        """It may wait for minutes: by then the one who asked may have hung up, and a client must not hear what is in their mail."""
        sent = []; p = mock.patch.object(call, "LEFT_S", 0.3); p.start(); self.addCleanup(p.stop)
        self.c.agent = mock.Mock(busy=False, tasks={}); self.c.agent.send = mock.AsyncMock(side_effect=lambda n, wake: sent.append((n, self.c.speech_notes())))
        self.c.on_event(ev("participant_events.join", CLIENT)); self.c.confirm(MAYA["id"], "voice")
        stop = self.talk(); a, b = self.report(), self.report("And 210 thousand.", who=None); await asyncio.sleep(0.05)
        self.c.on_event(ev("participant_events.leave", MAYA)); stop()
        self.assertEqual([await asyncio.wait_for(r.task, 3) for r in (a, b)], ["left", "left"])
        await self.until(lambda: sent); await asyncio.sleep(0.3)
        self.assertEqual((self.c.mouth.played, len(sent)), ([], 1))                                        # told at once, both together
        self.assertEqual(sum("send it to them in Slack" in n for n in sent[0][1]), 2)
        c = self.report("I've sent it."); self.assertEqual(await asyncio.wait_for(c.task, 3), "left")
        await asyncio.sleep(0.3); self.assertEqual(len(sent), 1)                                           # or it would be sent for ever

    async def test_a_report_for_one_of_two_with_a_first_name_isnt_the_others(self):
        self.c.knew = {1: "Sam Lee", 2: "Sam Chen"}; self.c.people.update({1: {"left": True}, 2: {}}); self.c.sure[2] = "voice"
        self.assertEqual([self.c.for_nobody(mock.Mock(who=w)) for w in ("Sam Lee", "sam", "Sam Chen", "Theo", None)], [True, True, False, False, False])

    async def test_a_report_waits_for_someone_who_drops_off_for_a_moment(self):
        self.c.confirm(MAYA["id"], "voice"); stop = self.talk(); r = self.report(); await asyncio.sleep(0.05)
        self.c.on_event(ev("participant_events.leave", MAYA)); stop(); await asyncio.sleep(0.5); self.assertEqual((r.task.done(), self.c.mouth.played), (False, []))
        self.c.on_event(ev("participant_events.join", MAYA)); self.assertEqual(await asyncio.wait_for(r.task, 6), "said")

    async def test_after_the_last_cut_lotus_isnt_told_it_will_be_said(self):
        stop = self.talk(); r = self.report(); r.cuts = call.REPORT_TRIES
        self.assertIn("won't be begun again", self.c.speech_notes()[0]); self.c.drop_reports("stopped"); stop(); await r.task

    async def test_dropping_one_sams_result_leaves_the_others(self):
        stop = self.talk(); a, b = self.report("Lee's.", who="Sam Lee"), self.report("Chen's.", who="Sam Chen")
        self.assertEqual((self.c.drop_reports("replaced", who="Sam Lee"), b.dropped), (["Lee's."], False))
        self.c.drop_reports("replaced"); stop(); await a.task; await b.task

    async def test_a_streamed_report_waits_to_know_whom_its_for(self):
        """`waiting` comes after the text: begun on its first sentence, it was said with whom it was for still unknown."""
        b = call.CallBrain(self.c); b.L = __import__("listener"); b.report = True
        b.stream({"type": "content_block_start", "content_block": {"name": "mcp__lotus__say"}})
        b.stream({"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": '{"text": "Your offer is in. It is good."'}})
        await asyncio.sleep(0.1); self.assertEqual((self.c.replies, self.c.mouth.played), ([], []))
        await b.say({"text": "Your offer is in. It is good.", "waiting": "Maya"})
        self.assertEqual([(r.who, r.report) for r in self.c.replies], [("Maya", True)])

    async def test_a_report_being_said_stops_when_its_dropped(self):
        r = self.report(); await self.until(lambda: r.audible); self.c.drop_reports("replaced")
        self.assertEqual(await asyncio.wait_for(r.task, 3), "replaced")

    async def test_stop_recording_doesnt_lose_a_report(self):
        with mock.patch.object(call, "REPORT_AGAIN_S", 0.1):
            r = self.report(); stop = await self.cut_off(r); self.c.go_off("Maya"); self.c.not_now("Lotus, stop recording."); stop()
            self.assertFalse(r.dropped); self.c.back("", said=False); self.assertEqual(await asyncio.wait_for(r.task, 5), "said")

    async def test_not_now_over_the_last_try_still_counts(self):
        """The finished line comes after the cut: given up at once, it was sent though they'd said no."""
        with mock.patch.object(call, "REPORT_AGAIN_S", 0.1):
            r = self.report(); r.cuts = call.REPORT_TRIES - 1; stop = await self.cut_off(r); self.line("Lotus, not now."); stop()
            self.assertEqual(await asyncio.wait_for(r.task, 3), "stopped")

    async def test_a_report_waits_out_off_the_record(self):
        stop = self.talk(); r = self.report(); self.c.go_off("Maya"); stop(); await asyncio.sleep(0.3)
        self.assertEqual((r.task.done(), self.c.mouth.played), (False, []))
        self.c.back("", said=False); self.assertEqual(await asyncio.wait_for(r.task, 5), "said")

    async def test_drop_report_leaves_the_others_results_and_this_turns(self):
        stop = self.talk(); b = call.CallBrain(self.c); b.turn_n = 1
        maya, theo = self.report(), self.report("Theo's numbers are in.", who="Theo"); now = self.reply("Both are done.", turn=1, who="Maya"); now.report = True; self.c.say_reply(now)
        await b.drop_report({"who": "maya"}); self.assertEqual([r.dropped for r in (maya, theo, now)], [True, False, False])
        await b.drop_report({}); self.assertEqual([r.dropped for r in (maya, theo, now)], [True, True, False])
        stop(); self.assertEqual(await asyncio.wait_for(now.task, 5), "said")

    async def test_an_answer_does_not_take_a_reports_place(self):
        stop = self.talk(); r = self.report(); await asyncio.sleep(0.05)
        self.assertEqual(self.c.replace_waiting(self.reply("It's at three.", turn=5, who="Maya")), [])
        stop(); self.assertEqual(await asyncio.wait_for(r.task, 3), "said")

    async def test_a_report_the_call_ended_on_is_told_with_the_end(self):
        stop, told = self.talk(), []
        async def send(note, wake=True): told.extend(self.c.speech_notes() + [note]); self.c.wrapped = True
        self.c.agent = mock.Mock(busy=False, tasks={}, send=send, finish=mock.AsyncMock())
        self.report(); await asyncio.sleep(0.1); self.c.pages.clear()
        with mock.patch.object(call, "unmark_live"): await asyncio.wait_for(self.c.end(), 5)
        stop()
        self.assertIn("the call is over. If someone is waiting on it, have a worker send it to them in Slack", told[0])
        self.assertIn("The call is over: the bot has left", told[1])

    async def test_a_brain_that_dies_mid_say_does_not_hold_the_voice(self):
        """Its reply was streaming when the brain's process ended: what came is said, and the next reply isn't stuck
        behind it (Voice.play waited forever for the end of its pieces, holding the lane)."""
        b = call.CallBrain(self.c)
        r = call.Reply(0, self.c.mouth.gen); r.so_far = "First part."
        r.parts.put("First part."); b.speech.append(r); self.c.say_reply(r)
        self.addCleanup(r.parts.put, None)                     # if this regresses, the voice's thread mustn't stall the run
        await asyncio.sleep(0.1)
        self.assertTrue(r.audible)                             # playing, and waiting for more
        async def pump(): b.pump = asyncio.current_task(); b.gone()
        await asyncio.ensure_future(pump())
        self.assertEqual(await asyncio.wait_for(r.task, 3), "said")
        self.assertEqual((r.text, b.speech), ("First part.", []))
        nxt = self.reply("Next."); self.c.say_reply(nxt)
        self.assertEqual(await asyncio.wait_for(nxt.task, 3), "said")

    async def test_a_note_does_not_start_a_turn(self):
        b = call.CallBrain(self.c)
        b.deliver = mock.AsyncMock()
        self.c.named_at = time.time()                           # a partner spoke to Lotus just now
        self.c.note("Maya started sharing their screen.")
        b.turn_over(None); await asyncio.sleep(0)
        b.deliver.assert_not_called()                           # it goes with the next lines, not on its own
        self.c.pending.append({"t": "2026-12-03T10:00:00-08:00", "who": "Maya", "text": "and the budget?", "partner": True, "dur": None})
        b.turn_over(None); await asyncio.sleep(0)
        b.deliver.assert_called_once()

    async def test_its_tile_says_it_is_waiting_to_speak(self):
        stop = self.talk()
        sent = []
        self.c.to_pages = lambda role, msg: sent.append(msg)
        with mock.patch.object(call, "WORDS_S", 0.2):
            r = self.reply("Sure.", who="Maya"); self.c.say_reply(r)
            await asyncio.sleep(0.6)
            self.assertTrue(any('"status": "waiting"' in m for m in sent))
            stop()
            self.assertEqual(await asyncio.wait_for(r.task, 3), "said")


class Page(unittest.IsolatedAsyncioTestCase):
    """What Lotus shows may hold words anyone typed: run as script in the bot's page, they could send call.py lines as the owner's."""
    words = {
        "joining": "Joining", "listening": "Listening", "thinking": "Thinking", "speaking": "Speaking",
        "working": "Working on it", "waiting": "Waiting to speak", "off": "Off the record",
    }

    def test_the_page_runs_its_own_script_and_no_other(self):
        import hashlib
        src = (Path(call.HERE) / "call_page.html").read_text(encoding="utf-8")
        for html in (src, call.PAGE):
            script = html[html.rindex("<script>") + 8:html.rindex("</script>")]
            policy = re.search(r'Content-Security-Policy" content="([^"]+)"', html)
            self.assertLess(policy.end(), html.index("<script"))
            rules = dict(r.strip().split(" ", 1) for r in policy[1].split(";"))
            digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
            self.assertEqual(rules["script-src"].split(), [
                f"'sha256-{digest}'", "https://cdnjs.cloudflare.com/ajax/libs/marked/12.0.2/marked.min.js",
            ])
            self.assertEqual(rules["default-src"], "'none'")
            self.assertEqual(rules["font-src"], "data:")
            self.assertEqual(rules["img-src"], "data: https:")
            self.assertEqual(rules["style-src"], "'unsafe-inline'")
            self.assertIn("renderer: { html:", script)

    def test_both_call_pages_include_each_picture_and_only_the_screen_font(self):
        root = Path(call.HERE)
        assets = root / "room/bija/call"
        if not assets.is_dir(): self.skipTest("room/bija/call isn't in the public copy")
        with mock.patch.object(sys, "path", [str(root / "relay"), *sys.path]):
            import relay

        def url(file, mime):
            return f"data:{mime};base64,{base64.b64encode(file.read_bytes()).decode('ascii')}"

        screen_font = url(assets / "google-sans.woff2", "font/woff2")
        private_font = (root / "lotusid/web/static/fonts/moraic-regular.woff2").read_bytes()
        for source, html in (("call", call.PAGE), ("relay", relay.call_page())):
            with self.subTest(source=source):
                images = re.findall(r'<img\b[^>]*\bsrc="(data:image/[^"]+)"', html)
                self.assertCountEqual(images, [
                    url(assets / f"{kind}-{state}.{ext}", f"image/{ext}")
                    for state in self.words for kind, ext in (("bija", "webp"), ("word", "png"))
                ])
                self.assertEqual(re.findall(r'data:font/[^"]+', html), [screen_font])
                self.assertNotIn("moraic", html.lower())
                self.assertNotIn(private_font, html.encode())
                self.assertNotIn(base64.b64encode(private_font).decode("ascii"), html)

    def test_call_look_keeps_text_words_when_assets_are_absent(self):
        from call_look import fill

        src = (Path(call.HERE) / "call_page.html").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as root:
            html = fill(src, root)
        markup = html.split("<body>", 1)[1].split("<script>", 1)[0]
        self.assertNotIn("data:image", html)
        self.assertNotIn("data:font/", html)
        for word in self.words.values():
            self.assertRegex(markup, f">{word}<")

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_voice_page_reconnects_when_it_stops_hearing_messages(self):
        src = (Path(call.HERE) / "call_page.html").read_text(encoding="utf-8")
        connect = src[src.index("const PAGE_SILENT_S"):src.rindex("</script>")]
        stubs = """
const assert = require('node:assert/strict');
const location = new URL('https://lotus.example/call/page?role=camera');
const sockets = [], timers = new Map();
let now = 0, played = 0;
Date.now = () => now;
class WebSocket {
  constructor() { this.closed = false; sockets.push(this); }
  close() { this.closed = true; }   // the half-open socket never delivers onclose
  receive(data) { this.onmessage?.({data}); }
}
const play = () => played++;
JSON.parse = () => assert.fail('Unexpected JSON.parse');
function schedule(run, ms, repeat) {
  const id = Symbol();
  timers.set(id, {at: now + ms, run, repeat});
  return id;
}
const setInterval = (run, ms) => schedule(run, ms, ms);
const setTimeout = (run, ms) => schedule(run, ms, 0);
const clearInterval = id => timers.delete(id);
function advance(ms) {
  const end = now + ms;
  while (true) {
    const next = [...timers].sort((a, b) => a[1].at - b[1].at)[0];
    if (!next || next[1].at > end) break;
    const [id, timer] = next;
    now = timer.at;
    if (timer.repeat) timer.at += timer.repeat;
    else timers.delete(id);
    timer.run();
  }
  now = end;
}
"""
        checks = """
const [silent] = sockets;
advance(24999);
assert.equal(sockets.length, 1);
advance(1);
assert.equal(sockets.length, 2);
assert.equal(silent.closed, true);
assert.equal(silent.onmessage, null);
assert.equal(silent.onclose, null);
assert.equal(timers.size, 1);
const live = sockets[1];
assert.deepEqual(sockets.filter(ws => !ws.closed), [live]);
for (let i = 0; i < 6; i++) {
  advance(10000);
  live.receive('beat');
}
assert.equal(sockets.length, 2);
assert.equal(played, 0);
advance(20000);
silent.receive(new ArrayBuffer(2));
assert.equal(played, 0);
live.receive(new ArrayBuffer(2));
assert.equal(played, 1);
advance(5000);
assert.equal(sockets.length, 2);
live.close();
live.onclose();
advance(999);
assert.equal(sockets.length, 2);
advance(1);
assert.equal(sockets.length, 3);
assert.equal(timers.size, 1);
assert.deepEqual(sockets.filter(ws => !ws.closed), [sockets[2]]);
"""
        result = subprocess.run(["node", "-e", stubs + connect + checks], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_the_pages_token_opens_nothing_that_takes_lines(self):
        from aiohttp.test_utils import TestClient, TestServer
        async with TestClient(TestServer(call.app(token=lambda i, page=False: "page" if page else "tok", calls={}))) as c:
            async def get(path, k): return (await c.get(f"/{path}?bot=i1&k={k}")).status
            for path in ("rt", "video", "audio"): self.assertEqual(await get(path, "page"), 403)
            self.assertEqual([await get("page", "page"), await get("voice", "page")], [200, 404])   # (404: no call yet)
            self.assertEqual([await get("page", "tok"), await get("page", "no")], [200, 403])       # a bot made before the page had its own


class LiveBot(unittest.TestCase):
    def test_a_second_server_leaves_the_running_ones_calls_alone(self):
        import socket
        with tempfile.TemporaryDirectory() as d, socket.socket() as s, mock.patch.object(call, "LIVE", os.path.join(d, "live.json")), mock.patch("aiohttp.web.run_app"):
            s.bind(("127.0.0.1", 0)); s.listen()
            call.mark_live("i1", "https://meet.google.com/abc-defg-hij")
            with mock.patch.object(call, "PORT", s.getsockname()[1]), self.assertRaises(OSError): call.serve()
            self.assertIn("i1", call.live_calls())

    def test_serve_clears_a_killed_calls_entry_even_if_its_pid_is_live(self):
        try: from cloud.people import QUIET_CHECK
        except ImportError: self.skipTest("cloud/ isn't in the public copy")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(call, "LIVE", None), \
             mock.patch("aiohttp.web.run_app"), mock.patch.object(call, "app") as app, \
             mock.patch.object(sys, "path", sys.path[:]), mock.patch.object(call, "PORT", 0), mock.patch.object(call, "DIR", os.path.join(d, "logs", "calls")):
            def quiet():
                with mock.patch.object(sys, "argv", ["quiet", "5"]), mock.patch("builtins.print") as out:
                    exec(QUIET_CHECK.replace('"/app"', repr(d)), {})
                return "in a call" not in json.loads(out.call_args.args[0])["why"]
            call.mark_live("old", "https://meet.google.com/abc-defg-hij")
            self.assertIn("old", call.live_calls()); self.assertFalse(quiet())
            app.side_effect = lambda: self.assertEqual(call.live_calls(), {})
            call.serve()
            self.assertTrue(quiet())
            call.mark_live("new", "https://meet.google.com/abc-defg-hij", over=True)
            self.assertFalse(quiet())   # the cloud still waits for wrap-up

    def test_live_config_carries_the_token_and_no_audio_events(self):
        b = recall.bot_config("https://meet.google.com/abc-defg-hij", datetime.datetime.now(datetime.timezone.utc), "i1", "cli", True, CFG)
        k = recall.live_token("i1")
        rt = b["recording_config"]["realtime_endpoints"][0]
        self.assertEqual(rt["url"], f"wss://lotus-test.fly.dev/call/rt?bot=i1&k={k}")
        self.assertIn(f"k={recall.live_token('i1', page=True)}", b["output_media"]["camera"]["config"]["url"]); self.assertNotIn(k, b["output_media"]["camera"]["config"]["url"])
        self.assertNotIn("audio_separate_raw.data", rt["events"])
        self.assertEqual(b["recording_config"]["transcript"]["provider"]["recallai_streaming"]["mode"], "prioritize_low_latency")
        self.assertEqual(b["metadata"]["live"], "1")
        video = b["recording_config"]["realtime_endpoints"][1]   # its own socket: frames never delay the lines on /rt
        self.assertEqual((video["url"], video["events"]), (f"wss://lotus-test.fly.dev/call/video?bot=i1&k={k}", ["video_separate_h264.data"]))
        self.assertNotIn("video_separate_h264.data", rt["events"])
        self.assertEqual((b["recording_config"]["video_mixed_layout"], b["recording_config"]["video_separate_h264"]), ("gallery_view_v2", {}))

    def test_a_notetaker_is_unchanged(self):
        b = recall.bot_config("https://meet.google.com/abc-defg-hij", datetime.datetime.now(datetime.timezone.utc), "i1", "cli")
        self.assertNotIn("output_media", b); self.assertNotIn("recording_config", b)

    def test_tokens_differ_per_intent(self):
        self.assertNotEqual(recall.live_token("a"), recall.live_token("b"))

    def test_a_request_understood_after_the_recording_was_handled_still_deletes_it(self):
        import calls, tempfile
        st, fake = recall.Store(tempfile.mkdtemp()), mock.Mock()
        ev_ = lambda kind, **d: {"event": kind, "data": {"bot": {"id": "b1", "metadata": {"live": "1", "lotus_intent": "i1"}}, **d}}
        recall.process(fake, st, ev_("recording.done", recording={"id": "r1"}))
        fake.transcript.return_value = {"data": {"download_url": "u"}}; fake.download.return_value = []
        recall.process(fake, st, ev_("transcript.done", transcript={"id": "t1"}))
        self.assertTrue(os.path.exists(recall.saved(st, "b1") + ".txt")); fake.delete_media.assert_not_called()
        with mock.patch("calls.via_id", lambda: False), mock.patch.object(recall, "Store", lambda: st), mock.patch.object(recall, "Recall", lambda cfg: fake), \
                mock.patch.object(recall.Config, "from_env", lambda **k: None):
            self.assertIsNone(calls.off_record("i1", "b1", False, chat=False))
        fake.delete_media.assert_called_once_with("b1"); self.assertFalse(os.path.exists(recall.saved(st, "b1") + ".txt"))

    def test_a_transcript_being_fetched_as_the_call_is_marked_goes_too(self):
        import tempfile
        st, fake = recall.Store(tempfile.mkdtemp()), mock.Mock()
        fake.transcript.return_value = {"data": {"download_url": "u"}}
        def download(url):
            with st.edit() as data: data["i1"] = {"bot_id": "b1", "state": "created", "off_record": True}
            return []
        fake.download.side_effect = download
        recall.process(fake, st, {"event": "transcript.done", "data": {"bot": {"id": "b1", "metadata": {"live": "1", "lotus_intent": "i1"}}, "transcript": {"id": "t1"}}})
        self.assertFalse(os.path.exists(recall.saved(st, "b1") + ".txt")); self.assertNotIn("transcript", st.all()["i1"])

    def test_a_live_bots_recording_gets_no_second_transcript(self):
        import tempfile
        st, fake = recall.Store(tempfile.mkdtemp()), mock.Mock()
        recall.process(fake, st, {"event": "recording.done", "data": {"bot": {"id": "b1", "metadata": {"live": "1", "lotus_intent": "i1"}},
                                                                       "recording": {"id": "r1"}}})
        fake.create_transcript.assert_not_called()
        self.assertEqual(st.all()["i1"]["status"], "transcribing")


class Routes(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def token(i, page=False): return ("page-" if page else "tok-") + i

    async def realtime(self, answer, end_s=1):
        from aiohttp import web
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        for p in (mock.patch.object(call, "DIR", d.name), mock.patch.object(call, "LIVE", None),
                  mock.patch.object(call, "CALLS", {}), mock.patch.object(call.Call, "autoboot", False),
                  mock.patch.object(call, "END_S", end_s), mock.patch.object(call, "LEFT_DELAYS", (0.01, 0.02, 0.03, 0.04, 0.1), create=True),
                  mock.patch("calls.record", return_value={"meeting_url": "https://meet.google.com/abc-defg-hij"}),
                  mock.patch("calls.via_id", return_value=True), mock.patch("calls.lotus_id", side_effect=answer),
                  mock.patch("store.save", return_value=("x", 1))):
            p.start(); self.addCleanup(p.stop)
        rt = next(r.handler for r in call.app(token=self.token).router.routes() if r.method == "GET" and r.resource.canonical == "/rt")
        async def connect():
            events = asyncio.Queue()
            ws = mock.MagicMock(prepare=mock.AsyncMock())
            async def messages():
                while (m := await events.get()) is not None: yield m
            ws.__aiter__.side_effect = messages
            sockets = call.CALLS["x"].rt_open if "x" in call.CALLS else 0
            with mock.patch.object(web, "WebSocketResponse", return_value=ws):
                task = asyncio.create_task(rt(mock.Mock(query={"bot": "x", "k": "tok-x"})))
                await self.until_rt(lambda: "x" in call.CALLS and call.CALLS["x"].rt_open == sockets + 1)
            async def close():
                events.put_nowait(None); await task
            self.addAsyncCleanup(close)
            return close
        close = await connect()
        return connect, close, call.CALLS["x"]

    async def until_rt(self, check, timeout=0.5):
        async with asyncio.timeout(timeout):
            while not check(): await asyncio.sleep(0.005)

    async def test_bot_left_ends_the_call_before_the_socket_timeout(self):
        self.assertEqual(call.END_S, 90)
        answer = mock.Mock(side_effect=[(200, {"state": "in_call"})] * 3 + [(200, {"state": "done"})])
        _, close, c = await self.realtime(answer)
        with mock.patch.object(c, "end", wraps=c.end) as end:
            await close()
            await self.until_rt(lambda: c.ended)
            self.assertEqual(answer.call_count, 4)
            self.assertEqual(call.live_calls(), {})
            end.assert_awaited_once()

    async def test_dropped_socket_does_not_end_a_call_still_in_progress(self):
        answer = mock.Mock(return_value=(200, {"state": "in_call"}))
        connect, close, c = await self.realtime(answer)
        close_last = await connect()
        await close(); await asyncio.sleep(0.03); answer.assert_not_called()
        await close_last(); await self.until_rt(lambda: answer.call_count >= 5)
        self.assertFalse(c.ended); self.assertIn("x", call.live_calls())

    async def test_returning_socket_invalidates_an_in_flight_answer(self):
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        def left(*a, **kw):
            started.set(); release.wait(1); finished.set()
            return 200, {"state": "done"}
        answer = mock.Mock(side_effect=left)
        connect, close, c = await self.realtime(answer)
        try:
            await close(); await self.until_rt(started.is_set)
            await connect()
        finally: release.set()
        await self.until_rt(finished.is_set); await asyncio.sleep(0.05)
        self.assertFalse(c.ended); answer.assert_called_once()

    async def test_recall_error_uses_the_socket_timeout(self):
        self.assertEqual(call.END_S, 90)
        answer = mock.Mock(side_effect=OSError("Recall unavailable"))
        _, close, c = await self.realtime(answer, end_s=0.2)
        with mock.patch.object(c, "end", wraps=c.end) as end:
            await close(); await self.until_rt(lambda: answer.called)
            self.assertFalse(c.ended)
            await self.until_rt(lambda: c.ended)
            end.assert_awaited_once()

    async def test_token_required_and_proxy_passes_sockets_through(self):
        from aiohttp import web, ClientSession, WSMsgType
        call.Call.autoboot = False
        calls = {}
        inner = call.app(token=self.token, calls=calls)
        r1 = web.AppRunner(inner); await r1.setup(); s1 = web.TCPSite(r1, "127.0.0.1", 0); await s1.start()
        port = s1._server.sockets[0].getsockname()[1]
        outer = web.Application()
        async def prox(req): return await recall.call_proxy(req, port)
        outer.router.add_get("/call/{tail:.*}", prox)
        r2 = web.AppRunner(outer); await r2.setup(); s2 = web.TCPSite(r2, "127.0.0.1", 0); await s2.start()
        base = f"http://127.0.0.1:{s2._server.sockets[0].getsockname()[1]}/call"
        import tempfile
        try:
            with mock.patch.object(call, "DIR", tempfile.mkdtemp()), mock.patch("calls.record", lambda i: None):
                async with ClientSession() as s:
                    async with s.get(base + "/page?bot=x&k=wrong&role=camera") as r: self.assertEqual(r.status, 403)
                    async with s.get(base + "/page?bot=x&k=tok-x&role=camera") as r: self.assertEqual(r.status, 200)
                    with self.assertRaises(Exception): await s.ws_connect(base + "/rt?bot=x&k=nope")
                    with self.assertRaises(Exception): await s.ws_connect(base + "/voice?bot=x&k=tok-x&role=camera")   # no call yet
                    self.assertNotIn("x", calls)
                    ws = await s.ws_connect(base + "/rt?bot=x&k=tok-x")
                    await ws.send_str(json.dumps(ev("participant_events.join", MAYA)))
                    for _ in range(100):                # the call is made once its record is in
                        if "x" in calls: break
                        await asyncio.sleep(0.02)
                    page = await s.ws_connect(base + "/voice?bot=x&k=tok-x&role=camera")
                    m = await page.receive(timeout=2); self.assertEqual(m.type, WSMsgType.TEXT)
                    await asyncio.sleep(0.1)
                    self.assertEqual(calls["x"].people[100]["name"], "Maya")
                    self.assertEqual(len(calls["x"].pages["camera"]), 1)
                    await ws.close(); await page.close()
        finally:
            for c in calls.values():
                for t in c.bg: t.cancel()
            await r2.cleanup(); await r1.cleanup()

    async def test_voice_sends_beats_until_the_socket_closes(self):
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        c = mock.Mock(ended=False, pages={"camera": set()}, off=False, agent=None)
        app = call.app(token=self.token, calls={"x": c})
        send_str = web.WebSocketResponse.send_str
        beats = []

        async def track_beats(ws, data):
            if data == "beat":
                beats.append(asyncio.current_task())
            await send_str(ws, data)

        with mock.patch.object(call, "PAGE_BEAT_S", 0.01), mock.patch.object(web.WebSocketResponse, "send_str", track_beats):
            async with TestClient(TestServer(app)) as client:
                async with client.ws_connect("/voice?bot=x&k=page-x") as page:
                    self.assertEqual((await page.receive_json(timeout=1))["status"], "joining")
                    for _ in range(2):
                        self.assertEqual(await page.receive_str(timeout=1), "beat")
                await self.until_rt(beats[0].done)
                self.assertTrue(beats[0].cancelled())
                self.assertFalse(c.pages["camera"])
                c.event.assert_called_with("page_closed", role="camera")

    async def test_a_returning_bots_page_moves_to_the_new_call(self):
        """Recall's socket away past END_S ends the call, and its return starts a new one. The bot's page only looks for a
        call when its socket closes: left open on the old call, every reply in the new one was mute."""
        from aiohttp import web, ClientSession, WSMsgType, WSServerHandshakeError
        import listener   # now: its first import would stall the reply's timings
        call.Call.autoboot = False
        calls = {}
        r1 = web.AppRunner(call.app(token=self.token, calls=calls)); await r1.setup()
        s1 = web.TCPSite(r1, "127.0.0.1", 0); await s1.start()
        port = s1._server.sockets[0].getsockname()[1]
        outer = web.Application()
        async def prox(req): return await recall.call_proxy(req, port)
        outer.router.add_get("/call/{tail:.*}", prox)
        r2 = web.AppRunner(outer); await r2.setup(); s2 = web.TCPSite(r2, "127.0.0.1", 0); await s2.start()
        base = f"http://127.0.0.1:{s2._server.sockets[0].getsockname()[1]}/call"
        rt, voice = base + "/rt?bot=x&k=tok-x", base + "/voice?bot=x&k=tok-x&role="
        async def until(ok):
            for _ in range(250):
                if ok(): return
                await asyncio.sleep(0.02)
            self.fail("not in 5 s")
        made = []
        try:
            with mock.patch.object(call, "DIR", tempfile.mkdtemp()), mock.patch("calls.record", lambda i: None), \
                 mock.patch.object(call, "END_S", 0.1), mock.patch.object(call, "WRAP_S", 4), \
                 mock.patch("store.save", return_value=("x", 1)):
                async with ClientSession() as s:
                    ws = await s.ws_connect(rt)
                    await until(lambda: "x" in calls)
                    old = calls["x"]; made.append(old)
                    old.agent = mock.Mock(busy=False, tasks={}, send=mock.AsyncMock(), finish=mock.AsyncMock())   # never wraps up
                    camera, screen = await s.ws_connect(voice + "camera"), await s.ws_connect(voice + "screen")
                    self.assertEqual((await camera.receive(timeout=2)).type, WSMsgType.TEXT)
                    await until(lambda: old.pages["screen"])
                    await ws.close()
                    for page in (camera, screen): self.assertEqual((await page.receive(timeout=2)).type, WSMsgType.CLOSE)
                    self.assertFalse(old.wrapped)                  # not held up by the wrap-up
                    with open(old.out) as f: shut = [e["role"] for e in map(json.loads, f) if e["kind"] == "page_closed"]
                    self.assertEqual(sorted(shut), ["camera", "screen"])
                    with self.assertRaises(WSServerHandshakeError) as e: await s.ws_connect(voice + "camera")
                    self.assertEqual(e.exception.status, 404)      # no call yet: the page tries again
                    ws = await s.ws_connect(rt)
                    await until(lambda: calls["x"] is not old)
                    new = calls["x"]; made.append(new)
                    new.mouth, new.quiet_since = Mouth(), time.time() - 1
                    camera = await s.ws_connect(voice + "camera")
                    await until(lambda: new.pages["camera"])
                    r = new.reply("I'm back."); new.say_reply(r)
                    self.assertEqual(await asyncio.wait_for(r.task, 3), "said")
                    await until(lambda: old.agent.finish.await_count)   # the old call still ends as it did
                    await camera.close(); await ws.close()
                    await until(lambda: new.wrapped)
        finally:
            for c in made:
                for t in c.bg: t.cancel()
            await r2.cleanup(); await r1.cleanup()

    async def test_two_realtime_sockets_at_once_make_one_call(self):
        from aiohttp import web, ClientSession
        import tempfile
        call.Call.autoboot = False
        calls, fetched = {}, []
        def slow(intent): fetched.append(intent); time.sleep(0.3); return {"title": "Northwind sync"}
        r = web.AppRunner(call.app(token=self.token, calls=calls)); await r.setup()
        s = web.TCPSite(r, "127.0.0.1", 0); await s.start()
        made = mock.patch.object(call, "Call", mock.Mock(wraps=call.Call))
        try:
            with mock.patch.object(call, "DIR", tempfile.mkdtemp()), mock.patch("calls.record", slow), made as cls:
                async with ClientSession() as cs:
                    url = f"http://127.0.0.1:{s._server.sockets[0].getsockname()[1]}/rt?bot=y&k=tok-y"
                    a, b = await asyncio.gather(cs.ws_connect(url), cs.ws_connect(url))
                    for _ in range(100):
                        if "y" in calls and calls["y"].rt_open == 2: break
                        await asyncio.sleep(0.02)
                    self.assertEqual((fetched, cls.call_count, calls["y"].rt_open, calls["y"].title), (["y"], 1, 2, "Northwind sync"))
                    await a.close(); await b.close()
        finally:
            for c in calls.values():
                for t in c.bg: t.cancel()
            await r.cleanup()

    async def test_the_video_socket_never_starts_a_call_and_is_skipped_while_nobody_presents(self):
        from aiohttp import web, ClientSession, WSServerHandshakeError
        import tempfile
        call.Call.autoboot = False
        calls = {}
        r = web.AppRunner(call.app(token=self.token, calls=calls)); await r.setup()
        s = web.TCPSite(r, "127.0.0.1", 0); await s.start()
        base = f"http://127.0.0.1:{s._server.sockets[0].getsockname()[1]}"
        try:
            with mock.patch.object(call, "DIR", tempfile.mkdtemp()), mock.patch.object(call, "VIDEO_WAIT_S", 0.3):
                async with ClientSession() as cs:
                    with self.assertRaises(WSServerHandshakeError) as e: await cs.ws_connect(base + "/video?bot=v&k=nope")
                    self.assertEqual(e.exception.status, 403)
                    with self.assertRaises(WSServerHandshakeError) as e: await cs.ws_connect(base + "/video?bot=v&k=tok-v")
                    self.assertEqual(e.exception.status, 404)          # no call yet: Recall tries again
                    self.assertNotIn("v", calls)
                    # opened together with /rt: it waits for the call /rt starts, rather than being refused
                    early = asyncio.ensure_future(cs.ws_connect(base + "/video?bot=w&k=tok-w"))
                    await asyncio.sleep(0.1)
                    calls["w"] = call.Call("w", asyncio.get_running_loop())
                    (await asyncio.wait_for(early, 3)).close
                    c = calls["v"] = call.Call("v", asyncio.get_running_loop())
                    got = []
                    c.on_video_message = got.append
                    ws = await cs.ws_connect(base + "/video?bot=v&k=tok-v")
                    await ws.send_str("not even json")                 # nobody presents: not read at all
                    await asyncio.sleep(0.1)
                    self.assertEqual(got, [])
                    c.presenting.add(200)
                    await ws.send_str('{"event": "video_separate_h264.data"}')
                    for _ in range(50):
                        if got: break
                        await asyncio.sleep(0.02)
                    self.assertEqual(got, ['{"event": "video_separate_h264.data"}'])
                    await ws.close()
        finally:
            for c in calls.values():
                for t in c.bg: t.cancel()
            await r.cleanup()

    async def test_proxy_when_call_py_is_down(self):
        from aiohttp import web, ClientSession
        async def prox(req): return await recall.call_proxy(req, 1)
        outer = web.Application(); outer.router.add_get("/call/{tail:.*}", prox)
        r = web.AppRunner(outer); await r.setup(); s = web.TCPSite(r, "127.0.0.1", 0); await s.start()
        try:
            async with ClientSession() as cs:
                async with cs.get(f"http://127.0.0.1:{s._server.sockets[0].getsockname()[1]}/call/page?bot=x") as resp:
                    self.assertEqual(resp.status, 502)
        finally: await r.cleanup()


class Rows(unittest.TestCase):
    def test_call_rows(self):
        L = [{"t": "2026-12-01T10:00:00-08:00", "who": "Maya", "text": "Lotus, pipeline?", "partner": True, "dur": 1.2},
             {"t": "2026-12-01T10:00:03-08:00", "who": "Lotus", "text": "On it.", "partner": True, "dur": None},
             {"t": "2026-12-01T10:00:09-08:00", "who": "Priya Shah", "text": "Great.", "partner": False, "dur": 0.5}]
        m, u = store.call_rows({"kind": "call", "conversation": "20261201-100000-bot1", "title": "Northwind sync", "summary": "s", "lines": L})
        self.assertEqual((m["source"], m["source_id"], m["participants"]), ("call", "20261201-100000-bot1", ["Maya", "Priya Shah"]))
        self.assertEqual([x["start_ms"] for x in u], [0, 3000, 9000])
        self.assertNotIn("lines", m["raw"])


# ---- the call's brain on the person's own plan: the `claude` program and `codex app-server`, faked ----------------------

FAKE_CLAUDE = r'''#!PYTHON
import json, os, sys, threading, time, urllib.request
LOG = os.environ["FAKE_CLAUDE_LOG"]
def log(**kw):
    with open(LOG, "a") as f: f.write(json.dumps(kw) + "\n")
args = sys.argv[1:]
log(argv=args, cwd=os.getcwd())
def out(m): sys.stdout.write(json.dumps(m) + "\n"); sys.stdout.flush()
def opt(name): return args[args.index(name) + 1] if name in args else None
if "--input-format" not in args:   # a worker: the brief on stdin
    log(worker_brief=sys.stdin.read())
    out({"type": "result", "subtype": "success", "is_error": False, "result": "The deck is in the Northwind folder.", "usage": {}})
    sys.exit(0)
mcp = json.load(open(opt("--mcp-config")))["mcpServers"]["lotus"]
n = [0]
def rpc(method, params=None):
    n[0] += 1
    req = urllib.request.Request(mcp["url"], data=json.dumps({"jsonrpc": "2.0", "id": n[0], "method": method, "params": params or {}}).encode(),
                                 headers={**mcp["headers"], "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r: return json.loads(r.read())
rpc("initialize", {"protocolVersion": "2025-06-18"})
log(tools=[t["name"] for t in rpc("tools/list")["result"]["tools"]], prompt=open(opt("--system-prompt-file")).read())
sid = opt("--resume") or "c1"
out({"type": "system", "subtype": "init", "session_id": sid})
SAY = {"text": "On it, Maya. Looking now.", "last": False}
def ev(e): out({"type": "stream_event", "parent_tool_use_id": None, "event": e})
def stream():
    ev({"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "name": "mcp__lotus__say"}})
    for part in ['{"text": "On it, Maya.', ' Looking now."', ', "last": false}']:
        ev({"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": part}})
    ev({"type": "content_block_stop", "index": 0})
    out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [{"type": "tool_use", "id": "s1", "name": "mcp__lotus__say", "input": SAY}]}})
def say(): log(say=rpc("tools/call", {"name": "say", "arguments": SAY})["result"])
def done(): out({"type": "result", "subtype": "success", "is_error": False, "session_id": sid, "total_cost_usd": 0.01, "duration_ms": 900, "usage": {}})
for line in sys.stdin:
    m = json.loads(line)
    if m.get("type") != "user": continue
    text = m["message"]["content"]
    log(user=text)
    if "HANG-ALWAYS" in text or ("HANG-ONCE" in text and "got nothing back" not in text):   # a turn that never answers
        time.sleep(3600); continue
    if "The call is over" in text:
        log(wrap=rpc("tools/call", {"name": "wrap_up", "arguments": {"title": "Northwind sync", "summary": "Maya asked for the deck.",
                                                                     "work": True, "reason": "a client call"}})["result"])
        done(); continue
    if text.startswith("[automated]"): done(); continue
    if "limit" in text:
        out({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": 4102444800}})
        out({"type": "result", "subtype": "success", "is_error": True, "result": "Claude AI usage limit reached", "session_id": sid, "usage": {}})
        continue
    if "race" in text:   # the say call reaches Lotus before the words streamed for it
        t = threading.Thread(target=say); t.start(); time.sleep(0.2); stream(); t.join(); done(); continue
    stream(); say()
    log(delegate=rpc("tools/call", {"name": "delegate", "arguments": {"description": "find the deck", "model": "sonnet",
        "brief": "Find the Northwind deck Maya asked for; report where it is in a sentence."}})["result"])
    log(nope=rpc("tools/call", {"name": "browser", "arguments": {"action": "open"}})["result"])
    done()
'''

FAKE_CODEX = r'''#!PYTHON
import json, os, sys, time
LOG = os.environ["FAKE_CODEX_LOG"]
def log(**kw):
    with open(LOG, "a") as f: f.write(json.dumps(kw) + "\n")
args = sys.argv[1:]
log(argv=args)
if args[:1] == ["exec"]:
    log(worker_brief=args[-1])
    for m in [{"type": "item.completed", "item": {"type": "agent_message", "text": "The deck is in the Northwind folder."}},
              {"type": "turn.completed", "usage": {"input_tokens": 10}}]:
        print(json.dumps(m), flush=True)
    sys.exit(0)
def send(m): sys.stdout.write(json.dumps({"jsonrpc": "2.0", **m}) + "\n"); sys.stdout.flush()
def wait_for(i):
    for line in sys.stdin:
        m = json.loads(line)
        if m.get("id") == i and "method" not in m: return m
for line in sys.stdin:
    m = json.loads(line); meth, p = m.get("method"), m.get("params") or {}
    if "id" not in m: continue
    if meth == "initialize": send({"id": m["id"], "result": {}})
    elif meth == "model/list": send({"id": m["id"], "result": {"data": [{"id": "gpt-x", "model": "gpt-x", "isDefault": True}]}})
    elif meth == "thread/start":
        log(thread_start={k: v for k, v in p.items() if k not in ("baseInstructions", "dynamicTools")},
            tools=[t["name"] for t in p["dynamicTools"]], prompt=p["baseInstructions"])
        send({"id": m["id"], "result": {"thread": {"id": "th1"}}})
    elif meth == "thread/resume":
        log(resume=p["threadId"])
        if p["threadId"] == "gone": send({"id": m["id"], "error": {"code": -1, "message": "no such thread"}})
        else: send({"id": m["id"], "result": {"thread": {"id": p["threadId"]}}})
    elif meth == "turn/start":
        text = p["input"][0]["text"]; log(user=text, environments=p.get("environments"))
        send({"id": m["id"], "result": {"turn": {"id": "t1"}}})
        send({"method": "turn/started", "params": {"turn": {"id": "t1"}}})
        if "HANG-ALWAYS" in text or ("HANG-ONCE" in text and "got nothing back" not in text):   # a turn that never answers
            time.sleep(3600); continue
        if "The call is over" in text:
            send({"id": 903, "method": "item/tool/call", "params": {"tool": "wrap_up", "arguments": {
                "title": "Northwind sync", "summary": "Maya asked for the deck.", "work": True, "reason": "a client call"}}})
            log(wrap=wait_for(903)["result"])
        elif not text.startswith("[automated]"):
            send({"id": 900, "method": "item/tool/call", "params": {"tool": "say", "arguments": {"text": "On it, Maya.", "last": False}}})
            log(say=wait_for(900)["result"])
            send({"id": 901, "method": "item/tool/call", "params": {"tool": "delegate", "arguments": {
                "description": "find the deck", "brief": "Find the Northwind deck Maya asked for.", "effort": "high"}}})
            log(delegate=wait_for(901)["result"])
            send({"id": 902, "method": "item/commandExecution/requestApproval", "params": {}})
            log(approval=wait_for(902)["result"])
        send({"method": "turn/completed", "params": {"turn": {"id": "t1", "status": "completed"}}})
    else: send({"id": m["id"], "error": {"code": -1, "message": "fake: " + str(meth)}})
'''


def fake(d, name, src):
    path = os.path.join(d, name)
    with open(path, "w") as f: f.write(src.replace("#!PYTHON", "#!" + sys.executable))
    os.chmod(path, 0o755)
    return path


def logged(path):
    if not os.path.exists(path): return []   # the fake hasn't written anything yet
    with open(path) as f: return [json.loads(l) for l in f]


class Brains(unittest.IsolatedAsyncioTestCase):
    """A call with the `claude` program or `codex app-server` (faked) as its brain: a partner's line in, Lotus says it's on
    it, a worker goes, its report comes back as an [automated] message."""
    async def asyncSetUp(self):
        import tempfile, claude_brain, codex_brain, listener
        self.d = d = tempfile.mkdtemp(prefix="call-brain-")
        self.kb = os.path.join(d, "kb"); os.makedirs(self.kb)
        with open(os.path.join(self.kb, "CLAUDE.md"), "w") as f: f.write("The team folder's own rules.")
        self.log = os.path.join(d, "fake.jsonl")
        env = mock.patch.dict(os.environ, {"LOTUS_CLAUDE_BIN": fake(d, "claude", FAKE_CLAUDE), "LOTUS_CLAUDE_HOME": os.path.join(d, "claude-home"),
                                           "FAKE_CLAUDE_LOG": self.log, "LOTUS_CODEX_BIN": fake(d, "codex", FAKE_CODEX),
                                           "LOTUS_CODEX_HOME": os.path.join(d, "codex-home"), "FAKE_CODEX_LOG": self.log})
        for p in (env, mock.patch.object(call, "DIR", d),
                  mock.patch.object(claude_brain, "KB", self.kb), mock.patch.object(claude_brain, "HERE", d),
                  mock.patch.object(codex_brain, "KB", self.kb), mock.patch.object(codex_brain, "HOME", os.path.join(d, "codex-home")),
                  mock.patch.object(codex_brain, "WORKERS", "claude")):   # no background app listing in a test
            p.start(); self.addCleanup(p.stop)
        call.Call.autoboot = False
        self.c = call.Call("intent-b", asyncio.get_running_loop(), {"title": "Northwind sync"})
        self.c.mouth, self.c.quiet_since = Mouth(), time.time() - 1
        self.c.pages["camera"].add(mock.Mock(send_str=mock.AsyncMock(), send_bytes=mock.AsyncMock(), close=mock.AsyncMock()))
        self.c.on_event(ev("participant_events.join", MAYA))
        self.c.confirm(MAYA["id"], "voice"); self.c.known_at = time.time()   # it's her, and she has spoken

    async def asyncTearDown(self):
        if self.c.agent:
            self.c.agent.closing = True
            with contextlib.suppress(Exception): await self.c.agent.disconnect()
        for t in self.c.bg: t.cancel()

    async def until(self, ok, s=8):
        end = time.time() + s
        while not ok() and time.time() < end: await asyncio.sleep(0.02)
        return ok()

    def events(self, kind):
        with open(self.c.out) as f: return [e for e in map(json.loads, f) if e["kind"] == kind]

    async def brain(self, cls, resume=None):
        self.c.agent = cls(self.c, resume)
        await self.c.agent.start()
        return self.c.agent

    def reported(self):
        return any(c.get("user", "").startswith("[automated] Worker w1 (find the deck) completed: The deck is in the Northwind folder.")
                   for c in logged(self.log))

    async def test_claude_locked_down_streams_say_and_runs_a_worker(self):
        a = await self.brain(call.CallClaude)
        self.c.on_event(ev("transcript.data", MAYA, words=words("Lotus, can you find the Northwind deck?")))   # a partner wakes it
        self.assertTrue(await self.until(lambda: self.reported() and not a.busy and not a.tasks))
        await a.finish()
        log = logged(self.log)
        brain = next(c for c in log if "--input-format" in c.get("argv", []))["argv"]
        self.assertEqual(brain[brain.index("--tools") + 1], "")
        self.assertIn("--strict-mcp-config", brain)
        self.assertEqual(brain[brain.index("--setting-sources") + 1], "")
        self.assertEqual(brain[brain.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(brain[brain.index("--allowedTools") + 1], "mcp__lotus")
        self.assertFalse(any("Bearer" in x for x in brain))
        self.assertIn("--include-partial-messages", brain)
        # the turn ends after say (unless last is false), wrap_up and delegate: not after show
        import re, shlex, subprocess
        hooks = json.loads(brain[brain.index("--settings") + 1])["hooks"]["PostToolUse"]
        def hook(tool, inp):
            h = next((h for h in hooks if re.fullmatch(h["matcher"], tool)), None)
            if h is None: return None
            return subprocess.run(shlex.split(h["hooks"][0]["command"]), input=json.dumps({"tool_name": tool, "tool_input": inp}),
                                  capture_output=True, text=True).stdout.strip()
        self.assertFalse(json.loads(hook("mcp__lotus__say", {"text": "hi"}))["continue"])
        self.assertEqual(hook("mcp__lotus__say", {"text": "hi", "last": False}), "")
        for t in ("wrap_up", "delegate"): self.assertFalse(json.loads(hook(f"mcp__lotus__{t}", {}))["continue"], t)
        self.assertIsNone(hook("mcp__lotus__show", {}))
        # its tools: no browser; its prompt: the call's, without the browser, with the team folder's CLAUDE.md and the addendum
        boot = next(c for c in log if "tools" in c)
        self.assertEqual(boot["tools"], ["say", "drop_report", "show", "look_at_shared_screen", "off_record", "wrap_up", "delegate", "stop_worker"])
        self.assertIn("in an online call", boot["prompt"]); self.assertIn("The team folder's own rules.", boot["prompt"])
        self.assertIn("Your tools are say, drop_report, show, look_at_shared_screen, off_record, wrap_up, delegate and stop_worker", boot["prompt"])
        self.assertNotIn("`browser`", boot["prompt"])
        self.assertTrue(next(c["nope"] for c in log if "nope" in c).get("isError"))
        # the partner's line went in; say streamed and was said once
        self.assertIn("Maya: Lotus, can you find the Northwind deck?", next(c["user"] for c in log if "user" in c))
        self.assertEqual(self.c.mouth.played, ["On it, Maya.", "Looking now."])
        self.assertEqual(next(c["say"] for c in log if "say" in c)["content"][0]["text"], call.ON_ITS_WAY)   # #102: say returns at once
        self.assertEqual([l["text"] for l in self.c.lines if l["who"] == "Lotus"], ["On it, Maya. Looking now."])
        # the worker: claude -p in the team's folder, the model asked for, the brief on stdin; its report came back
        wk = next(c for c in log if c.get("argv", [None])[0] == "-p" and "--input-format" not in c["argv"])
        self.assertEqual(wk["cwd"], os.path.realpath(self.kb))
        self.assertEqual(wk["argv"][wk["argv"].index("--model") + 1], "sonnet")
        self.assertIn("Northwind deck", next(c["worker_brief"] for c in log if "worker_brief" in c))
        self.assertEqual(self.events("worker")[0]["status"], "completed")
        self.assertEqual(self.events("delegate")[0]["model"], "sonnet")
        with open(self.c.sidfile) as f: self.assertEqual(f.read(), "c1")
        self.assertFalse([f for f in os.listdir(os.path.join(self.d, "logs")) if f.startswith("claude-brain-")])   # tidied

    async def test_claude_a_say_call_before_its_stream_is_said_once(self):
        a = await self.brain(call.CallClaude)
        self.c.pending.append({"t": "2026-12-03T10:00:00-08:00", "who": "Maya", "text": "race", "partner": True, "dur": None})
        await a.deliver()
        self.assertTrue(await self.until(lambda: self.events("turn")))
        self.assertEqual(self.c.mouth.played, ["On it, Maya.", "Looking now."])   # the streamed words, not also the whole
        self.assertEqual([e["outcome"] for e in self.events("say")], ["said"])

    async def test_claude_a_usage_limit_is_said_once(self):
        a = await self.brain(call.CallClaude)
        for text in ("limit?", "limit again?"):
            self.c.pending.append({"t": "2026-12-03T10:00:00-08:00", "who": "Maya", "text": text, "partner": True, "dur": None})
            await a.deliver()
            await self.until(lambda: not a.busy)
        # the line is logged once it has been played, and both limit events were read before their turns ended: nothing
        # is left to come (its own line, said, doesn't start a turn: CallBrain.turn_over)
        self.assertTrue(await self.until(lambda: self.events("say") and not a.busy))
        self.assertEqual(" ".join(self.c.mouth.played).count("usage limit"), 1)
        self.assertEqual([e.get("by") for e in self.events("say")], ["code"])
        self.assertEqual([e["status"] for e in self.events("rate_limit")], ["rejected", "rejected"])

    async def test_claude_a_stuck_turn_is_cut_and_sent_again(self):
        """Dec 5: a hosted call's turn got nothing back for 5.7 min. Now: STUCK_S with nothing from the model, Lotus says
        it needs a second, the claude program is restarted on the session and the turn sent again, which answers."""
        import claude_brain
        with mock.patch.object(call, "CALL_STUCK_S", 0.6), mock.patch.object(claude_brain, "transcript", return_value="c1.jsonl"):
            a = await self.brain(call.CallClaude)
            self.c.pending.append({"t": "2026-12-03T10:00:00-08:00", "who": "Maya", "text": "Lotus, HANG-ONCE the numbers?", "partner": True, "dur": None})
            await a.deliver()
            self.assertTrue(await self.until(lambda: self.events("turn")))
        log = logged(self.log)
        users = [c["user"] for c in log if "user" in c]
        self.assertEqual(len(users), 2)
        self.assertTrue(users[1].startswith("[automated] Your last turn got nothing back from the model for"))
        self.assertIn("Maya: Lotus, HANG-ONCE the numbers?", users[1])
        boots = [c["argv"] for c in log if "argv" in c and "--input-format" in c["argv"]]
        self.assertEqual(len(boots), 2); self.assertNotIn("--resume", boots[0])
        self.assertEqual(boots[1][boots[1].index("--resume") + 1], "c1")   # the same session, in a new process
        self.assertEqual([e["retry"] for e in self.events("stuck")], [True])
        self.assertTrue(await self.until(lambda: call.HOLD in self.c.mouth.played))   # said, not silent
        self.assertFalse(a.busy)

    async def test_codex_a_stuck_turn_is_cut_and_sent_again(self):
        with mock.patch.object(call, "CALL_STUCK_S", 0.6):
            a = await self.brain(call.CallCodex)
            self.c.pending.append({"t": "2026-12-03T10:00:00-08:00", "who": "Maya", "text": "Lotus, HANG-ONCE the deck?", "partner": True, "dur": None})
            await a.deliver()
            self.assertTrue(await self.until(lambda: self.events("turn") and not a.busy))
        log = logged(self.log)
        users = [c["user"] for c in log if "user" in c]
        self.assertEqual(len(users), 2); self.assertIn("got nothing back from the model", users[1])
        self.assertEqual([c["resume"] for c in log if "resume" in c], ["th1"])   # the same thread, in a new app-server
        self.assertEqual([e["retry"] for e in self.events("stuck")], [True])

    async def test_the_turn_after_a_dropped_one_is_watched_too(self):
        b = call.CallBrain(self.c)
        async def ask(text): pass
        async def cutter(): b.closing = True; return False   # as disconnect leaves it
        b.ask, b.cut = ask, cutter
        with mock.patch.object(call, "CALL_STUCK_S", 0.2):
            self.c.pending.append({"t": "2026-12-03T10:00:00-08:00", "who": "Maya", "text": "one", "partner": True, "dur": None})
            await b.send(None)
            self.assertTrue(await self.until(lambda: not b.busy, 3))     # dropped after two stalls
            self.c.pending.append({"t": "2026-12-03T10:00:00-08:00", "who": "Maya", "text": "two", "partner": True, "dur": None})
            await b.send(None)
            self.assertTrue(await self.until(lambda: len(self.events("stuck")) == 3, 3))   # the next turn is watched
        b.busy = False

    async def test_each_new_turn_starts_its_own_clock(self):
        """A turn sent long after the model's last word isn't stuck at once, and a retry or the deeds of an earlier turn
        don't carry into the next."""
        b = call.CallBrain(self.c)
        async def ask(text): pass
        b.ask = ask
        b.alive, b.retried, b.did = time.time() - 600, True, ["said \"old\""]
        with mock.patch.object(call, "CALL_STUCK_S", 0):   # no watcher: only the reset is under test
            self.c.pending.append({"t": "2026-12-03T10:00:00-08:00", "who": "Maya", "text": "one", "partner": True, "dur": None})
            await b.send(None)
        self.assertLess(time.time() - b.alive, 1); self.assertFalse(b.retried); self.assertEqual(b.did, []); self.assertTrue(b.waited)
        b.busy = False

    async def test_lines_taken_mid_turn_dont_restart_the_clock(self):
        """The SDK's client takes lines while a turn runs: a stall mustn't hide behind people talking."""
        b = call.CallBrain(self.c); b.QUEUES = True
        async def ask(text): pass
        b.ask = ask
        self.c.pending.append({"t": "2026-12-03T10:00:00-08:00", "who": "Maya", "text": "one", "partner": True, "dur": None})
        await b.send(None)
        b.alive -= 100
        self.c.pending.append({"t": "2026-12-03T10:00:00-08:00", "who": "Maya", "text": "two", "partner": True, "dur": None})
        await b.send(None)
        self.assertGreater(time.time() - b.alive, 99)
        b.busy = False
        if b.watcher: b.watcher.cancel()

    async def test_a_resent_turn_is_told_what_it_already_did(self):
        """A turn that spoke and started a worker, then stalled, mustn't do both again."""
        b = call.CallBrain(self.c)
        asked = []
        async def ask(text): asked.append(text)
        async def cutter(): return False
        b.ask, b.cut = ask, cutter
        b.run_worker = mock.AsyncMock(return_value={"status": "completed", "summary": "ok", "tools": [], "usage": {}})
        with mock.patch.object(call, "CALL_STUCK_S", 0.3):
            self.c.pending.append({"t": "2026-12-03T10:00:00-08:00", "who": "Maya", "text": "find the deck", "partner": True, "dur": None, "asks": True})
            await b.send(None)
            await b.tool("delegate", {"description": "find the deck", "brief": "Find it."})
            self.assertTrue(await self.until(lambda: len(asked) == 2, 3))
        self.assertIn("In it you had already started worker w1 (find the deck): don't do those again.", asked[1])
        b.busy = False

    async def test_claude_stuck_twice_is_dropped_and_said(self):
        import claude_brain
        with mock.patch.object(call, "CALL_STUCK_S", 0.4), mock.patch.object(claude_brain, "transcript", return_value="c1.jsonl"):
            a = await self.brain(call.CallClaude)
            self.c.pending.append({"t": "2026-12-03T10:00:00-08:00", "who": "Maya", "text": "Lotus, HANG-ALWAYS?", "partner": True, "dur": None})
            await a.deliver()
            self.assertTrue(await self.until(lambda: len(self.events("stuck")) == 2 and not a.busy))
        self.assertEqual([e["retry"] for e in self.events("stuck")], [True, False])
        self.assertTrue(a.notes[0].startswith(call.GAVE_UP)); self.assertIn("HANG-ALWAYS", a.notes[0])   # with the next turn
        self.assertTrue(await self.until(lambda: call.STUCK_AGAIN in " ".join(self.c.mouth.played)))
        self.assertIn(call.HOLD, self.c.mouth.played)

    async def test_our_own_slow_tool_isnt_a_stuck_turn(self):
        """A tool of ours running (Lotus ID's screen share can take 20 s) isn't the model going quiet."""
        b = call.CallBrain(self.c)
        cut = []
        async def ask(text): pass
        async def cutter(): cut.append(1); return False
        b.ask, b.cut = ask, cutter
        async def slow(args): await asyncio.sleep(1.0); return call.picture("ok")
        b.show = slow
        with mock.patch.object(call, "CALL_STUCK_S", 0.3):
            self.c.pending.append({"t": "2026-12-03T10:00:00-08:00", "who": "Maya", "text": "show it", "partner": True, "dur": None})
            await b.send(None)
            await b.tool("show", {})
            await asyncio.sleep(0.15)
            self.assertEqual(cut, [])                                         # 1 s in a tool of ours: not stuck
            b.lively(); await asyncio.sleep(0.15); self.assertEqual(cut, [])   # the model streaming: not stuck
            await asyncio.sleep(0.4)
            self.assertEqual(cut, [1])                                        # then quiet: stuck
        b.busy = False

    async def test_its_own_line_said_by_code_starts_no_turn(self):
        a = await self.brain(call.CallClaude)
        delivered = []
        async def deliver(): delivered.append(1)
        a.deliver = deliver
        self.c.spoke_at = time.time()
        self.c.pending.append(self.c.said("Five minutes of call time are left this month."))   # as tell() leaves it
        a.busy = True; a.turn_over(None); await asyncio.sleep(0)
        self.assertEqual(delivered, [])
        self.c.pending.append({"t": "2026-12-03T10:00:00-08:00", "who": "Maya", "text": "ok", "partner": True, "dur": None})
        a.busy = True; a.turn_over(None); await asyncio.sleep(0)
        self.assertEqual(delivered, [1])                                   # a partner's does

    async def test_claude_a_session_that_is_gone_is_a_new_one(self):
        with self.assertRaises(call.NoSession): await self.brain(call.CallClaude, resume="gone")   # Call.boot starts a new one
        self.assertFalse(any("--input-format" in c.get("argv", []) for c in logged(self.log)))   # never started on it

    async def test_codex_answers_its_tool_calls_and_runs_a_worker(self):
        a = await self.brain(call.CallCodex)
        self.c.on_event(ev("transcript.data", MAYA, words=words("Lotus, can you find the Northwind deck?")))
        self.assertTrue(await self.until(lambda: self.reported() and not a.busy and not a.tasks))
        await a.finish()
        log = logged(self.log)
        start = next(c for c in log if "thread_start" in c)
        self.assertEqual(start["tools"], ["say", "drop_report", "show", "look_at_shared_screen", "off_record", "wrap_up", "delegate", "stop_worker"])
        self.assertEqual((start["thread_start"]["sandbox"], start["thread_start"]["approvalPolicy"]), ("read-only", "never"))
        self.assertEqual(start["thread_start"]["cwd"], self.kb)
        self.assertEqual({json.dumps(c["environments"]) for c in log if "environments" in c}, {"[]"})   # no turn has a machine to open files on
        self.assertIn("how hard it should think (effort)", start["prompt"]); self.assertNotIn("`browser`", start["prompt"])
        self.assertEqual(next(c["say"] for c in log if "say" in c), {"contentItems": [{"type": "inputText", "text": call.ON_ITS_WAY}], "success": True})
        self.assertEqual(self.c.mouth.played, ["On it, Maya."])                     # whole, once
        self.assertIn("Worker w1 started", next(c["delegate"] for c in log if "delegate" in c)["contentItems"][0]["text"])
        self.assertEqual(next(c["approval"] for c in log if "approval" in c), {"decision": "decline"})
        wk = next(c["argv"] for c in log if c.get("argv", [None])[0] == "exec")
        self.assertEqual(wk[wk.index("-C") + 1], self.kb); self.assertIn('model_reasoning_effort="high"', wk)
        with open(self.c.sidfile) as f: self.assertEqual(f.read(), "th1")

    async def test_codex_a_thread_that_is_gone_is_a_new_one(self):
        with self.assertRaises(call.NoSession): await self.brain(call.CallCodex, resume="gone")
        a = await self.brain(call.CallCodex)
        self.assertEqual(a.sid, "th1")

    async def ends_with_a_wrap_up(self, cls):
        await self.brain(cls)
        self.c.on_event(ev("transcript.data", MAYA, words=words("Thanks everyone, that's it.")))
        with mock.patch("store.save", return_value=("x", 1)) as save:
            await asyncio.wait_for(self.c.end(), 20)
        self.assertTrue(self.c.wrapped)
        self.assertEqual(save.call_args[0][0]["summary"], "Maya asked for the deck.")
        self.assertTrue(self.c.agent.closing); self.assertFalse(os.path.exists(self.c.sidfile))

    async def test_claude_wraps_up_when_the_call_ends(self): await self.ends_with_a_wrap_up(call.CallClaude)

    async def test_codex_wraps_up_when_the_call_ends(self): await self.ends_with_a_wrap_up(call.CallCodex)

    async def test_boot_with_a_session_that_is_gone_introduces_a_new_one(self):
        import listener
        with open(self.c.sidfile, "w") as f: f.write("gone")
        with mock.patch.dict(os.environ, {"LOTUS_BRAIN": "claude"}), mock.patch.object(listener, "Voice", lambda board: Mouth()):
            await self.c.boot()
        self.assertIsInstance(self.c.agent, call.CallClaude)
        self.assertTrue(await self.until(lambda: any("user" in c for c in logged(self.log))))
        first = next(c["user"] for c in logged(self.log) if "user" in c)
        self.assertTrue(first.startswith("[automated] You're in the call \"Northwind sync\""), first)

    async def test_a_voice_that_didnt_load_is_in_the_log_and_so_is_each_reply_it_cost(self):
        import listener
        self.c.mouth = None
        with mock.patch.dict(os.environ, {"LOTUS_BRAIN": "claude"}), mock.patch.object(listener, "Voice", side_effect=OSError("no model")):
            await self.c.boot()
        self.assertEqual([e["error"] for e in self.events("no_voice")], ["OSError"])
        out = await self.c.agent.say({"text": "The deck is ready.", "waiting": "Maya"})
        self.assertIn("your voice isn't connected", json.dumps(out))
        e = self.events("say")[-1]
        self.assertEqual((e["text"], e["outcome"], e["waiting"], e["why"]), ("The deck is ready.", "mute", "Maya", "no voice"))

    async def test_a_worker_report_waits_for_the_turn(self):
        a = call.CallClaude(self.c)
        a.busy, sent = True, []
        async def ask(text): sent.append(text)
        a.ask = ask
        await a.send("[automated] Worker w1 (x) completed: done.", wake=True)
        self.assertEqual((sent, a.notes, a.again), ([], ["[automated] Worker w1 (x) completed: done."], True))
        a.turn_over("s1")
        self.assertTrue(await self.until(lambda: sent))
        self.assertEqual(sent, ["[automated] Worker w1 (x) completed: done."])

    async def test_what_is_said_in_a_finished_jobs_turn_is_its_report(self):
        a = call.CallClaude(self.c); a.ask = mock.AsyncMock(); self.c.agent, said = a, []
        async def done(brief, choice): return {"status": "completed", "summary": "done.", "tools": [], "usage": {}}
        a.run_worker = done
        with mock.patch.object(self.c, "say_reply", said.append), mock.patch.object(self.c, "mouth", Mouth()):
            a.delegate({"description": "x", "brief": "y"}); self.assertTrue(await self.until(lambda: a.busy))
            await a.say({"text": "The deck is in your inbox."})
            a.turn_over("s1"); self.c.pending.append({"t": "2026-12-07T10:50:00", "who": "Maya", "text": "Lotus, what time is it?", "partner": True, "asks": True})
            await a.deliver(); await a.say({"text": "Ten fifty."})
        self.assertEqual([r.report for r in said], [True, False])


class Selection(unittest.TestCase):
    def test_the_call_brain_follows_the_room(self):
        import listener
        picked = {}
        with mock.patch.object(listener, "PARTNER", None), \
                mock.patch.object(call, "CallAgent", lambda c, r=None: "sdk"), mock.patch.object(call, "CallClaude", lambda c, r=None: "claude"), \
                mock.patch.object(call, "CallCodex", lambda c, r=None: "codex"):
            for env in ({}, {"ANTHROPIC_API_KEY": "k"}, {"LOTUS_BRAIN": "codex"}, {"LOTUS_BRAIN": "opus"}, {"CLAUDE_CODE_OAUTH_TOKEN": "t"}):
                with mock.patch.dict(os.environ, env, clear=True): picked[json.dumps(env)] = call.make_agent(None)
        self.assertEqual(list(picked.values()), ["claude", "sdk", "codex", "sdk", "claude"])


class SdkBrain(unittest.IsolatedAsyncioTestCase):
    """The Agent SDK brain (the office's live calls) after the drivers were split out: the same tools, options and turns."""
    async def test_tools_options_and_a_say(self):
        import tempfile, claude_agent_sdk
        call.Call.autoboot = False
        p = mock.patch.object(call, "DIR", tempfile.mkdtemp()); p.start(); self.addCleanup(p.stop)
        c = call.Call("intent-sdk", asyncio.get_running_loop())
        self.addCleanup(lambda: [t.cancel() for t in c.bg])
        made, client = {}, mock.Mock(query=mock.AsyncMock())
        real = claude_agent_sdk.create_sdk_mcp_server
        def server(name, tools): made["tools"] = tools; return real(name, tools=tools)
        with mock.patch("claude_agent_sdk.create_sdk_mcp_server", server), \
                mock.patch("claude_agent_sdk.ClaudeSDKClient", return_value=client) as cls:
            a = call.CallAgent(c, "sess-1")
        opts = cls.call_args[0][0]
        self.assertEqual([t.name for t in made["tools"]], ["say", "drop_report", "show", "browser", "look_at_shared_screen", "off_record", "wrap_up"])
        self.assertEqual(opts.allowed_tools, ["mcp__lotus__say", "mcp__lotus__drop_report", "mcp__lotus__show", "mcp__lotus__browser", "mcp__lotus__look_at_shared_screen", "mcp__lotus__off_record", "mcp__lotus__wrap_up"])
        self.assertEqual((opts.system_prompt, opts.resume, opts.permission_mode), (call.call_prompt(), "sess-1", "auto"))
        self.assertIn("browser", opts.system_prompt)
        c.mouth, c.quiet_since = Mouth(), time.time() - 1
        c.pages["camera"].add(mock.Mock(send_str=mock.AsyncMock(), send_bytes=mock.AsyncMock()))
        say = next(t for t in made["tools"] if t.name == "say")
        self.assertEqual(await say.handler({"text": "Sure."}), {"content": [{"type": "text", "text": call.ON_ITS_WAY}]})
        await asyncio.wait_for(c.replies[0].task, 3) if c.replies else None   # spoken on its own line (#102)
        self.assertEqual(c.mouth.played, ["Sure."])
        look = next(t for t in made["tools"] if t.name == "look_at_shared_screen")
        with mock.patch.object(c, "look_at_theirs", mock.AsyncMock(side_effect=RuntimeError("no decoder"))):
            out = await look.handler({})
        self.assertEqual(out, {"content": [{"type": "text", "text": "Failed: no decoder"}], "is_error": True})
        with open(c.out) as f: self.assertIn("tool_failed", [json.loads(l)["kind"] for l in f])   # logged, as the other brains' are
        a.busy = True                     # the SDK holds a message sent mid-turn itself: it goes at once
        await a.send("[automated] The call is over.", wake=True)
        client.query.assert_awaited_once_with("[automated] The call is over.")
        self.assertEqual(a.notes, [])


class Hosted(unittest.IsolatedAsyncioTestCase):
    """A hosted Lotus's call (LOTUS_CALLS=lotusid): its record, its person, its screen and its month's call time come from
    Lotus ID, never a Recall key on the machine, and it keeps the machine awake while it runs."""
    async def asyncSetUp(self):
        import tempfile
        call.Call.autoboot = False
        self.dir, self.asked = tempfile.mkdtemp(), []
        self.rec = {"title": "Northwind sync", "meeting_url": "https://meet.google.com/abc-defg-hij", "emails": ["dana@work.org", "dana@home.org"],
                    "invited": ["dana@work.org", "priya@client.com"], "over_cap": False, "left_s": 3600}
        def lotus_id(method, path, body=None, timeout=20):
            self.asked.append((method, path, body))
            return (200, {"ok": True}) if path.endswith("/screen") else (200, dict(self.rec))
        import calls, signin
        for p in (mock.patch.dict(os.environ, {"LOTUS_CALLS": "lotusid", "LOTUS_ID_URL": "https://id.example"}),
                  mock.patch.object(calls, "lotus_id", lotus_id), mock.patch.object(calls, "me", lambda: {"name": "Dana Ruiz", "email": "dana@home.org"}),
                  mock.patch.object(call, "DIR", self.dir), mock.patch.object(call, "LIVE", os.path.join(self.dir, "live.json")),
                  mock.patch.object(signin, "HERE", self.dir)):
            p.start(); self.addCleanup(p.stop)
        os.makedirs(os.path.join(self.dir, "logs"))
        self.c = self.make(dict(self.rec))

    def make(self, rec):
        c = call.Call("intent-h", asyncio.get_running_loop(), rec)
        self.addCleanup(lambda: [t.cancel() for t in c.bg])
        return c

    async def test_its_person_from_lotus_id(self):
        rec = call.record("intent-h")                   # what app() makes the call with
        self.assertEqual(self.asked[0][:2], ("GET", "/device/calls/intent-h"))
        dana = {"id": 1, "name": "Dana", "email": None}   # Meet: a name only
        c = self.make(dict(rec, invited=["priya@client.com"]))
        c.on_event(ev("participant_events.join", dana)); c.confirm(1, "voice")
        self.assertFalse(c.people[1]["partner"])        # a calendar call she isn't invited to: not her
        c = self.make(rec)
        c.on_event(ev("participant_events.join", dana)); c.confirm(1, "voice")
        self.assertEqual((c.title, c.invited), ("Northwind sync", {"dana@work.org", "priya@client.com"}))
        self.assertTrue(c.people[1]["partner"])         # her calendar address is on the invite
        c.on_event(ev("participant_events.join", {"id": 2, "name": "Priya", "email": "priya@client.com"}))
        self.assertFalse(c.people[2]["partner"])        # a guest stays a guest

    async def test_the_screen_through_lotus_id(self):
        c = self.c; c.bot_id = "bot-1"
        self.assertEqual(await c.show("Plan", "- one"), "Shown on your screen in the call.")
        self.assertEqual(self.asked[-1], ("POST", "/device/calls/intent-h/screen", {"on": True}))
        self.assertEqual(await c.unshow(), "Screen share stopped.")
        self.assertEqual(self.asked[-1], ("POST", "/device/calls/intent-h/screen", {"on": False}))

    async def test_awake_and_the_month_said_out_loud(self):
        class Ws:
            async def send_str(self, m): pass
            async def send_bytes(self, b): pass
        c = self.c; c.mouth = Mouth(); c.pages["camera"].add(Ws())
        c.talking, c.quiet_since = {}, 0.0
        watch = asyncio.ensure_future(c.hosted_watch()); self.addCleanup(watch.cancel)
        await asyncio.sleep(0.3)
        until = float(open(os.path.join(self.dir, "logs", "awake-until")).read())
        self.assertGreater(until, time.time() + call.AWAKE_S - 5)
        self.assertEqual(self.asked, [])                # the record was fetched as the call began: the first ask is a minute on
        watch.cancel()
        watch = asyncio.ensure_future(c.hosted_watch()); self.addCleanup(watch.cancel)
        c.asked_at = 0; await asyncio.sleep(0.3); watch.cancel()
        self.assertEqual(self.asked, [("GET", "/device/calls/intent-h", None)])
        self.assertEqual(c.mouth.played, [])            # an hour left: nothing said
        said = lambda: [l["text"] for l in c.lines if l["who"] == "Lotus"]
        async def until(n):   # a slow CI runner takes longer than a fixed sleep to say it
            for _ in range(60):
                if len(said()) >= n: return
                await asyncio.sleep(0.05)
        self.rec["left_s"] = 240
        watch = asyncio.ensure_future(c.hosted_watch()); self.addCleanup(watch.cancel)
        c.asked_at = 0; await until(1); watch.cancel()
        self.rec.update(left_s=0, over_cap=True)
        watch = asyncio.ensure_future(c.hosted_watch()); self.addCleanup(watch.cancel)
        c.asked_at = 0; await until(2); watch.cancel()
        said = said()
        self.assertEqual(len(said), 2); self.assertIn("Five minutes", said[0]); self.assertIn("leaving the call", said[1])
        self.assertEqual([l["text"] for l in c.pending], said)   # the session sees what it said


class Dropped(unittest.IsolatedAsyncioTestCase):
    """A turn the model didn't take keeps its lines for the next one; a revived new session hears which call it's in."""
    async def test_lines_kept_and_intro_on_a_new_session(self):
        call.Call.autoboot = False
        with mock.patch.object(call, "DIR", tempfile.mkdtemp()):
            c = call.Call("intent-d", asyncio.get_running_loop(), {"title": "Northwind sync"})
        self.addCleanup(lambda: [t.cancel() for t in c.bg])
        b = call.CallBrain(c)
        asked = []
        async def fail(text): asked.append(text); b.dropped(RuntimeError("limit"), "codex_error", "turn/start")
        b.ask = fail
        c.pending.append({"t": "2026-12-03T10:00:00-08:00", "who": "Maya", "text": "Lotus, send Dana the deck", "partner": True})
        await b.send(None)
        self.assertFalse(b.busy); self.assertIn("send Dana the deck", b.notes[0])
        async def ok(text): asked.append(text)
        b.ask = ok
        await b.send(None)
        self.assertIn("send Dana the deck", asked[-1])
        class NS:
            n = 0
        async def start():
            NS.n += 1
            if NS.n == 1: raise call.NoSession("gone")
        async def disc(): pass
        b.start, b.disconnect, b.sid = start, disc, "old"
        await b.revive()
        self.assertIsNone(b.sid); self.assertIn("You're in the call \"Northwind sync\"", b.notes[0])


class Pictures(unittest.IsolatedAsyncioTestCase):
    """look_at_shared_screen's picture reaches every brain: MCP image content through the claude program's tool server,
    and an image data URL to Codex."""
    async def test_claude_tools_and_codex_answers_carry_the_image(self):
        import claude_brain
        content = call.picture("Priya's shared screen", b"\xff\xd8jpeg")
        self.assertEqual([c["type"] for c in content], ["text", "image"])
        async def handler(name, args): return content, True
        t = claude_brain.Tools([], handler, content=True); await t.start(); self.addAsyncCleanup(t.stop)
        from aiohttp import ClientSession
        async with ClientSession() as s:
            async with s.post(f"http://127.0.0.1:{t.port}/mcp", headers={"Authorization": f"Bearer {t.token}"},
                              json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "look_at_shared_screen"}}) as r:
                res = (await r.json())["result"]
        self.assertEqual(res["content"], content)
        b = call.CallCodex.__new__(call.CallCodex)
        sent = []
        async def tool(name, args): return content, True
        b.tool = tool
        b.client = type("C", (), {"reply": lambda self, rid, r: sent.append(r)})()
        await b.answer(7, {"tool": "look_at_shared_screen"})
        self.assertEqual(sent[0]["contentItems"][0], {"type": "inputText", "text": "Priya's shared screen"})
        self.assertTrue(sent[0]["contentItems"][1]["imageUrl"].startswith("data:image/jpeg;base64,"))


if __name__ == "__main__":
    unittest.main()
