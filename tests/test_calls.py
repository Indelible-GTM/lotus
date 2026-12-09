"""Calls: which calendar events are calls, the Tracker's timeline (heads-up, start, Fireflies in, missing, end), and
what Room does with each. Event dicts are shaped like the partners' real events of 2026-11-10. No network:

    .venv/bin/python -m unittest discover -s tests
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, datetime, json, os, sys, tempfile, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import calls

TZ = datetime.timezone(datetime.timedelta(hours=-8))
T = lambda h, m=0, s=0: datetime.datetime(2026, 11, 10, h, m, s, tzinfo=TZ)
MEET = "https://meet.google.com/abc-defg-hij"


def ev(id, title, start, end, meet=True, location="", me="needsAction", **kw):
    e = {"id": id, "summary": title, "status": "confirmed", "eventType": "default",
         "start": {"dateTime": start.isoformat()}, "end": {"dateTime": end.isoformat()}, "location": location,
         "attendees": [{"email": "maya@acme.com", "self": True, "responseStatus": me},
                       {"email": "dana@globex.com", "responseStatus": "accepted"}]}
    if meet: e["hangoutLink"] = MEET
    return {**e, **kw}


LAUNCH = ev("launch", "GLOBEX LAUNCH CALL", T(8, 15), T(9, 0))
SHOOT = ev("shoot", "Globex content shoot", T(14), T(15), location="1 Example Street, Springfield")   # Meet auto-added
JAKE = ev("jake", "Globex video shoot with Dana Lee", T(13), T(14), meet=False, location="2 Example Street")


class IsCall(unittest.TestCase):
    def test_real_events(self):
        self.assertTrue(calls.is_call(LAUNCH))
        self.assertFalse(calls.is_call(SHOOT))     # an address: in person, whatever the Meet link says
        self.assertFalse(calls.is_call(JAKE))      # no link

    def test_zoom_in_location_or_description(self):
        self.assertTrue(calls.is_call(ev("z", "Northwind", T(10), T(11), meet=False, location="https://us06web.zoom.us/j/8123?pwd=x")))
        self.assertTrue(calls.is_call(ev("z", "Northwind", T(10), T(11), meet=False, description="Join: https://zoom.us/j/8123")))
        self.assertEqual(calls.link(ev("z", "F", T(10), T(11), meet=False, description="<a href=\"https://zoom.us/j/8123\">")), "https://zoom.us/j/8123")

    def test_online_locations(self):
        self.assertTrue(calls.is_call(ev("t", "Northwind", T(10), T(11), location="Microsoft Teams Meeting")))
        self.assertTrue(calls.is_call(ev("t", "Northwind", T(10), T(11), location="https://meet.google.com/abc-defg-hij (dial-in below)")))
        self.assertTrue(calls.is_call(ev("t", "Northwind", T(10), T(11), location="Zoom")))

    def test_not_calls(self):
        self.assertFalse(calls.is_call(ev("d", "Declined", T(10), T(11), me="declined")))
        self.assertFalse(calls.is_call({**LAUNCH, "start": {"date": "2026-11-10"}, "end": {"date": "2026-11-11"}}))   # all day
        self.assertFalse(calls.is_call({**LAUNCH, "status": "cancelled"}))
        self.assertFalse(calls.is_call({**LAUNCH, "eventType": "outOfOffice"}))

    def test_one_call_across_calendars(self):
        found = calls.calls({"maya@acme.com": [LAUNCH, SHOOT], "theo@acme.com": [LAUNCH],
                             "lena@acme.com": [LAUNCH, JAKE]})
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["title"], found[0]["partners"], found[0]["link"]), ("GLOBEX LAUNCH CALL", ["Maya", "Theo", "Lena"], MEET))

    def test_guests(self):
        people = [{"email": "maya@acme.com", "self": True}, {"email": "room@resource.calendar.google.com", "resource": True},
                  {"email": "dana@globex.com", "displayName": "Dana Lee"}, {"email": "x@globex.com", "responseStatus": "declined"}]
        self.assertEqual(calls.guests({"attendees": people}), "Dana Lee")
        many = people + [{"email": f"p{i}@globex.com"} for i in range(24)] + [{"email": "sam@initech.com"}]
        self.assertEqual(calls.guests({"attendees": many}), "Dana Lee, p0@globex.com, p1@globex.com and 23 others (globex.com, initech.com)")
        self.assertEqual(calls.guests({"attendees": people[:2]}), "")

    def test_fireflies_matching(self):
        c = calls.calls({"maya@acme.com": [LAUNCH]})[0]
        self.assertTrue(calls.in_meeting(c, [{"title": "x", "meeting_link": "meet.google.com/abc-defg-hij/"}]))
        self.assertTrue(calls.in_meeting(c, [{"title": "globex launch call", "meeting_link": None}]))
        self.assertFalse(calls.in_meeting(c, [{"title": "Theo <> Marc", "meeting_link": "https://meet.google.com/zzz-zzzz-zzz"}]))


def tracker(now, *events):
    t = calls.Tracker(); t.update(calls.calls({"maya@acme.com": list(events)}), now); return t


class Timeline(unittest.TestCase):
    def kinds(self, t, now, active):
        return [k for k, _ in t.step(now, active)]

    def test_heads_up_then_start(self):
        t = tracker(T(8, 0), LAUNCH)
        self.assertEqual(self.kinds(t, T(8, 10), []), [])
        self.assertEqual(self.kinds(t, T(8, 13), []), ["told"])
        self.assertEqual(self.kinds(t, T(8, 14), []), [])
        self.assertEqual(self.kinds(t, T(8, 15), []), ["start"])

    def test_fireflies_in_then_leaving_early(self):
        t = tracker(T(8, 0), LAUNCH); ff = [{"title": "GLOBEX LAUNCH CALL", "meeting_link": MEET}]
        self.kinds(t, T(8, 13), [])
        self.assertEqual(self.kinds(t, T(8, 15, 30), ff), ["start", "fireflies"])
        self.assertEqual(self.kinds(t, T(8, 40), []), [])          # one miss is a blip
        self.assertEqual(self.kinds(t, T(8, 40, 30), ff), [])      # and resets
        self.assertEqual(self.kinds(t, T(8, 41), []), [])
        self.assertEqual(self.kinds(t, T(8, 41, 30), []), ["end"])  # ended 19 min early
        self.assertEqual(t.calls["launch"]["how"], "the notetaker leaving")
        self.assertEqual(self.kinds(t, T(8, 42), ff), [])          # over is over

    def test_running_long_follows_fireflies(self):
        t = tracker(T(8, 0), LAUNCH); ff = [{"title": "", "meeting_link": MEET}]
        self.kinds(t, T(8, 13), ff); self.kinds(t, T(8, 15), ff)
        self.assertEqual(self.kinds(t, T(9, 30), ff), [])          # 30 min past the calendar end, still on
        self.assertEqual(self.kinds(t, T(9, 30, 30), None), [])    # Fireflies unreachable: not counted as a miss
        self.assertEqual(self.kinds(t, T(10, 0), ff), ["end"])     # but never past the cap
        self.assertEqual(t.calls["launch"]["how"], "running an hour past its calendar end")

    def test_early_start_when_fireflies_joins_first(self):
        t = tracker(T(8, 0), LAUNCH)
        ff = [{"title": "GLOBEX LAUNCH CALL"}]
        self.assertEqual(self.kinds(t, T(8, 8), ff), ["told"])                     # announced first,
        self.assertEqual(self.kinds(t, T(8, 8, 30), ff), ["start", "fireflies"])  # quiet a tick later

    def test_no_fireflies(self):
        t = tracker(T(8, 0), LAUNCH)
        self.assertEqual(self.kinds(t, T(8, 15), []), ["told"])
        self.assertEqual(self.kinds(t, T(8, 15, 30), []), ["start"])
        self.assertEqual(self.kinds(t, T(8, 16, 30), []), [])
        self.assertEqual(self.kinds(t, T(8, 17), None), [])          # Fireflies unreachable: no invite yet
        self.assertEqual(self.kinds(t, T(8, 17, 30), []), ["invite"])
        self.assertEqual(self.kinds(t, T(8, 19), []), [])
        self.assertEqual(self.kinds(t, T(8, 20), []), ["missing"])
        self.assertEqual(self.kinds(t, T(9, 9), []), [])
        self.assertEqual(self.kinds(t, T(9, 10), []), ["end"])
        self.assertEqual(t.calls["launch"]["how"], "its calendar end, with no notetaker")

    def test_restart_mid_call_skips_heads_up(self):
        t = tracker(T(8, 30), LAUNCH)
        self.assertEqual(self.kinds(t, T(8, 30), [{"title": "GLOBEX LAUNCH CALL"}]), ["start", "fireflies"])

    def test_added_late_still_announced(self):
        t = tracker(T(8, 14), LAUNCH)
        self.assertEqual(self.kinds(t, T(8, 14), []), ["told"])
        self.assertEqual(self.kinds(t, T(8, 15), []), ["start"])

    def test_cancelled_before_start(self):
        t = tracker(T(8, 0), LAUNCH)
        t.update([], T(8, 5))
        self.assertEqual(t.calls, {})
        self.assertFalse(t.watching(T(8, 10)))

    def test_ended_call_not_restarted_by_the_next_read(self):
        t = tracker(T(8, 0), LAUNCH); t.step(T(8, 15), []); t.step(T(9, 10), [])
        t.update(calls.calls({"maya@acme.com": [LAUNCH]}), T(9, 15))
        self.assertEqual(self.kinds(t, T(9, 15, 30), []), [])

    def test_watching(self):
        t = tracker(T(7, 0), LAUNCH)
        self.assertEqual(t.watching(T(8, 0)), [])
        self.assertEqual(t.watching(T(8, 6)), ["maya@acme.com"])   # only the partners on it are asked about


try:
    import listener, mute
    from test_mute import room, line, run
except ImportError:                      # no Agent SDK: only the Tracker tests run
    listener = None


@unittest.skipIf(listener is None, "needs the Lotus venv")
class RoomCalls(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.addCleanup(self.dir.cleanup)
        p = mock.patch.object(mute, "PATH", os.path.join(self.dir.name, "logs", "mute.json")); p.start(); self.addCleanup(p.stop)
        self.r = r = room()
        r.calls, r.named_at, r.ff_asked = calls.Tracker(), 0.0, 0.0
        now = datetime.datetime.now().astimezone()
        self.call = {"key": "launch", "title": "GLOBEX LAUNCH CALL", "link": MEET, "partners": ["Maya", "Lena"], "guests": "Dana Lee", "calendar": "maya@acme.com",
                     "start": now - datetime.timedelta(minutes=1), "end": now + datetime.timedelta(minutes=44), "state": "live",
                     "ff": False, "misses": 0, "invited": False, "missing": False, "quiet": True}

    def live(self): self.r.calls.calls["launch"] = self.call

    def bot(self, live, title="Lotus catch-up"):
        """Its own bot in a call the calendar doesn't have: logs/calls/live.json, as call.py writes it."""
        import call
        call.mark_live("i1", "https://meet.google.com/new-call-now", title=title) if live else call.unmark_live("i1")
        self.r.tick_bot()

    def test_the_room_is_quiet_for_a_call_its_own_bot_is_in(self):
        """A call that isn't on a calendar Lotus reads: the board and the Lotus in the call must not both answer."""
        import call
        r, ask = self.r, line("Lotus, what's on tomorrow?", who="Maya")
        with mock.patch.object(call, "LIVE", os.path.join(self.dir.name, "live.json")):
            self.bot(True); self.assertTrue(r.wake)
            self.assertIn("You're in the call \"Lotus catch-up\" now, as a bot", r.pending[-1][1]); self.assertIn("Event i1.", r.pending[-1][1])
            n = len(r.pending); r.tick_bot(); self.assertEqual(len(r.pending), n)                  # told once
            self.assertFalse(r.bot_call())                                                         # Lotus judges: family may be by the puck
            self.assertIn("Quiet here", r.quiet_for_call("i1", True, "Maya is on it here"))
            run(r.on_line(ask)); self.assertEqual((r.dropped, len(r.pending)), (1, n))             # even its name: it's answered in the call
            r.named_at = time.time(); self.assertEqual(run(r.speak(None)), "on_call")              # nor is a result said into the call from here
            self.assertNotEqual(r.mute_level(), "recording")
            call.mark_live("i1", "https://meet.google.com/new-call-now", off=True); self.assertEqual(r.mute_level(), "recording")   # off the record there is off here
            call.mark_live("i1", "https://meet.google.com/new-call-now", over=True)                # hung up: not only once it's wrapped up
            self.assertFalse(r.bot_call()); r.held.append("The deck is ready.")
            r.tick_bot(); self.assertEqual(r.bot_on, "i1")                                         # a restart is back in a moment
            r.bot_gone -= listener.BOT_GONE_S; r.tick_bot()
            self.assertIsNone(r.bot_on); self.assertIn("you hear the room again. What you tried to say during it, which nobody heard: The deck is ready.", r.pending[-1][1])
            n = r.dropped; run(r.on_line(ask)); self.assertEqual(r.dropped, n)

    def test_the_room_carries_on_when_they_took_the_call_elsewhere(self):
        import call
        with mock.patch.object(call, "LIVE", os.path.join(self.dir.name, "live.json")):
            self.bot(True); self.r.quiet_for_call("i1", True, "Maya is on it"); self.assertTrue(self.r.bot_call())
            self.assertIn("Not quiet here", self.r.quiet_for_call("i1", False, "she left")); self.assertFalse(self.r.bot_call())
            n = len(self.r.pending); self.bot(False); self.assertEqual(len(self.r.pending), n)     # it never was quiet: nothing to tell
            self.assertIn("No call", self.r.quiet_for_call("i1", True, ""))

    def test_a_calendar_call_its_bot_is_in_is_told_once(self):
        import call
        with mock.patch.object(call, "LIVE", os.path.join(self.dir.name, "live.json")):
            self.live(); call.mark_live("i2", MEET); self.r.tick_bot(); self.assertEqual(self.r.pending, [])

    def test_a_calendar_call_the_room_isnt_quiet_for_is_told_when_its_bot_gets_in(self):
        """Lotus restarted mid-call, or was asked into it after all: nothing else says it's in, and both would answer."""
        import call
        with mock.patch.object(call, "LIVE", os.path.join(self.dir.name, "live.json")):
            self.live(); self.call["quiet"] = False; call.mark_live("i2", MEET); self.r.tick_bot()
            self.assertIn("Event i2.", self.r.pending[-1][1])

    def test_not_quiet_for_one_call_is_still_quiet_for_another(self):
        import call
        with mock.patch.object(call, "LIVE", os.path.join(self.dir.name, "live.json")):
            self.bot(True); call.mark_live("i2", "https://zoom.us/j/2"); self.r.quiet_for_call("i1", True, "Maya is on it")
            self.r.quiet_for_call("i2", False, "nobody here is"); self.assertEqual(self.r.bot_on, "i1")

    def both(self, *call_lines, here, after=0.0, who="Maya"):
        """`here` is heard in the room, `call_lines` in the call its bot is in (call.py's log), `after` seconds later."""
        import call
        end = time.time()
        async def go():
            async def there():
                await asyncio.sleep(after)
                with open(os.path.join(self.dir.name, "i1.jsonl"), "a") as f:
                    for t in call_lines: f.write(json.dumps({"at": datetime.datetime.now().isoformat(timespec="milliseconds"), "kind": "line", "who": "Maya", "text": t}) + "\n")
            t = asyncio.ensure_future(there())
            await self.r.hear(line(here, who=who), end); await t
        n = len(self.r.pending); run(go())
        return [t for _, t in self.r.pending[n:]]

    def silent_room(self):
        """Dec 8: its bot got into a call from a pasted link, nobody had spoken here for minutes, and Lotus answered the note with "Quiet."."""
        import call
        for k, v in (("LIVE", os.path.join(self.dir.name, "live.json")), ("DIR", self.dir.name)):
            p = mock.patch.object(call, k, v); p.start(); self.addCleanup(p.stop)
        self.bot(True, "Call"); self.r.pending, self.r.wake = [], False

    def test_a_question_heard_in_the_call_too_is_the_calls_to_answer(self):
        for there, after in ((["Hey, Lotus. What time is it?"], 0), (["Hey Lotus,", "what time is it?"], 0), (["Hey Lotus, what time is it?"], 0.4)):
            with self.subTest(there=there, after=after):
                self.setUp(); self.silent_room()
                new = self.both(*there, here="hey lotus what time is it", after=after)
                self.assertNotIn("what time", "".join(new))                # the room's Lotus never has the question, not even the first
                self.assertEqual(len(new), 1); self.assertIn("heard in the call \"Call\" too", new[0]); self.assertIn("Event i1.", new[0]); self.assertTrue(self.r.wake)
                self.assertEqual(self.both("What's on my calendar tomorrow?", here="what's on my calendar tomorrow"), [])   # told once; left to the call each time

    def test_a_question_only_the_room_heard_is_the_rooms(self):
        self.silent_room()
        new = self.both("So the launch moves to Thursday, yes?", here="Lotus, what time is it?", who="Lena")
        self.assertIn("Lotus, what time is it?", "".join(new)); self.assertNotIn("heard in the call", "".join(new))

    def test_a_word_both_happen_to_hear_shows_nothing(self):
        self.silent_room(); self.assertIn("Yeah.", "".join(self.both("Yeah.", here="Yeah.")))

    def test_words_from_earlier_in_the_call_dont_count(self):
        self.silent_room()
        with open(os.path.join(self.dir.name, "i1.jsonl"), "w") as f:
            f.write(json.dumps({"at": (datetime.datetime.now() - datetime.timedelta(minutes=2)).isoformat(), "kind": "line", "text": "Lotus, what time is it?"}) + "\n")
        self.assertIn("what time", "".join(self.both(here="Lotus, what time is it?", who="Lena")))

    def test_off_the_record_waits_for_no_call_and_stays(self):
        """A line still waiting for the call's copy never comes after the request: its "Lotus" would end what they asked for."""
        self.silent_room(); r = self.r
        async def go():
            first = asyncio.ensure_future(r.hear(line("Lotus, is it raining?", who="Lena"), time.time())); await asyncio.sleep(0.05)
            ask = line("Lotus, off the record.", who="Lena"); ask["off_record"] = r.asks_off_record(ask); self.assertTrue(ask["off_record"])
            t, r.off_until = time.time(), time.time() + listener.OFF_S                     # as Room.line has it
            await asyncio.gather(first, r.hear(ask, time.time())); return time.time() - t
        with mock.patch.object(r, "later"), mock.patch("builtins.print"), mock.patch.object(r, "to_wait", side_effect=r.to_wait) as kept: took = run(go())
        self.assertEqual(r.mute_level(), "recording"); self.assertLess(took, 1); self.assertIn("raining", str(kept.call_args_list))

    def test_told_again_once_they_had_left_and_are_back(self):
        self.silent_room(); ask = "Lotus, what's on tomorrow?"
        self.assertEqual(len(self.both(ask, here=ask)), 1); self.r.quiet_for_call("i1", True, "Maya is on it here")
        self.r.quiet_for_call("i1", False, "she left"); self.assertEqual(len(self.both(ask, here=ask)), 1)

    def test_told_again_once_its_bot_was_out_and_is_back(self):
        self.silent_room(); ask = "Lotus, what's on tomorrow?"
        self.assertEqual(len(self.both(ask, here=ask)), 1); self.bot(False); self.r.tick_bot(); self.bot(True, "Call"); self.r.pending = []
        self.assertEqual(len(self.both(ask, here=ask)), 1)

    def test_another_request_at_the_same_moment_is_the_rooms(self):
        for there, here in (("Lotus, sum that up.", "Lotus?"), ("Lotus, what's the time?", "Lotus, what's the weather?")):
            with self.subTest(here=here):
                self.setUp(); self.silent_room(); self.assertNotIn("heard in the call", "".join(self.both(there, here=here, who="Lena")))
        self.setUp(); self.silent_room(); self.assertIn("heard in the call", "".join(self.both("Lotus.", here="Lotus?")))

    def test_a_question_early_in_a_long_utterance_is_the_calls_too(self):
        self.silent_room(); now = datetime.datetime.now(); ago = lambda s: (now - datetime.timedelta(seconds=s)).isoformat()
        with open(os.path.join(self.dir.name, "i1.jsonl"), "w") as f: f.write(json.dumps({"at": ago(21), "kind": "line", "text": "Lotus, what time is it?"}) + "\n")
        run(self.r.hear({**line("Lotus, what time is it?", who="Maya"), "t": ago(24), "dur": 2.0}, time.time()))
        self.assertIn("heard in the call", "".join(t for _, t in self.r.pending)); self.assertNotIn("what time", "".join(t for _, t in self.r.pending))

    def test_its_name_ends_a_mute_in_a_call_too(self):
        self.silent_room(); self.r.keep_muted({None: {"level": "agent", "reason": "asked", "since": datetime.datetime.now().isoformat(), "until": (datetime.datetime.now() + datetime.timedelta(hours=1)).isoformat()}})
        self.assertTrue(self.r.mute); self.both("Lotus, we're back now.", here="Lotus, we're back now."); self.assertIsNone(self.r.mute)

    def test_lotus_waits_for_a_line_that_waits_for_the_call(self):
        """"Never mind, Lotus" isn't with it yet: it doesn't speak past it."""
        self.silent_room(); r = self.r; r.transcribing = False
        async def go():
            t = asyncio.ensure_future(r.hear(line("Never mind, Lotus, I found it.", who="Lena"), time.time())); await asyncio.sleep(0.05)
            held = r.transcribing; await t; return held
        self.assertTrue(run(go())); self.assertFalse(r.transcribing)

    def test_a_mute_set_while_a_line_waits_stands(self):
        for level in ("recording", "agent"):
            with self.subTest(level=level):
                self.setUp(); self.silent_room(); r = self.r
                async def go():
                    t = asyncio.ensure_future(r.hear(line("Lotus, thanks, that was great.", who="Lena"), time.time())); await asyncio.sleep(0.05)
                    with mock.patch.object(r, "expire_later"): r.set_mute(30, level, "asked")
                    await t
                run(go()); self.assertEqual(r.mute_level(), level)

    def test_a_request_for_privacy_in_other_words_reaches_the_room_too(self):
        self.silent_room(); ask = "Lotus, I'd like the next part to be private."
        self.assertIsNone(self.r.asks_off_record(line(ask))); self.assertIn("private", "".join(self.both(ask, here=ask)))

    def test_a_short_request_the_call_has_in_two_pieces_is_the_calls(self):
        self.silent_room(); self.assertIn("heard in the call", "".join(self.both("Lotus.", "What time?", here="Lotus, what time?")))

    def test_what_the_calls_lotus_never_said_wasnt_heard_there(self):
        self.silent_room(); now = datetime.datetime.now().isoformat()
        with open(os.path.join(self.dir.name, "i1.jsonl"), "w") as f:
            for e in ({"outcome": "mute", "text": "What time is it?"}, {"outcome": "said", "text": None}): f.write(json.dumps({"at": now, "kind": "say", **e}) + "\n")
        self.assertIn("what time", "".join(self.both(here="Lotus, what time is it?", who="Lena")))

    def order(self, *texts):
        """What Room does, in order, with these lines handed over at once and then the conversation's end."""
        r, did = self.r, []
        async def on_line(ln, end=None): did.append(ln["text"]); await asyncio.sleep(0.05)
        async def on_end(): did.append("end")
        async def go():
            r.loop, r.heard_t = asyncio.get_running_loop(), {}
            with mock.patch.object(r, "on_line", on_line), mock.patch.object(r, "on_end", on_end):
                for t in texts: r.line(line(t, who="Lena"))
                r.end(); await asyncio.sleep(0.3 if not self.waits else listener.IN_CALL_S + 0.5)
        run(go()); return did

    def test_a_conversation_ends_after_its_last_line(self):
        said = ["Let's move the launch.", "To Thursday then, yes?"]; self.waits = False
        self.assertEqual(self.order(*said), [*said, "end"])          # no call is on
        self.setUp(); self.silent_room(); self.waits = True; self.assertEqual(self.order(*said), [*said, "end"])

    def test_a_line_that_couldnt_be_compared_keeps_its_place(self):
        import call
        self.silent_room(); self.waits = False
        with mock.patch.object(call, "said_lately", side_effect=TypeError), mock.patch("builtins.print"):
            self.assertEqual(self.order("Let's move the launch.", "To Thursday then, yes?"), ["Let's move the launch.", "To Thursday then, yes?", "end"])

    def test_heads_up_wakes_lotus(self):
        self.r.on_call("told", self.call)
        self.assertTrue(self.r.wake)
        self.assertIn('"GLOBEX LAUNCH CALL" (Maya, Lena) starts at', self.r.pending[0][1])
        self.assertIn("with Dana Lee", self.r.pending[0][1])

    def test_speaks_only_when_named(self):
        self.live()
        with mock.patch.object(self.r, "clear", mock.AsyncMock(return_value=False)):   # the room isn't clear: "held"
            self.assertEqual(run(self.r.speak(None)), "on_call")
            run(self.r.on_line(line("Lotus, what's our sign-up count?", who="Lena")))
            self.assertEqual(run(self.r.speak(None)), "held")      # named: past the call check, on to turn-taking
            self.r.named_at = time.time() - listener.NAMED_S - 1
            self.assertEqual(run(self.r.speak(None)), "on_call")

    def test_fireflies_pauses_recording_then_its_leaving_ends_it(self):
        self.live(); self.r.on_call("fireflies", self.call)
        self.assertEqual(self.r.mute_level(), "recording")
        self.assertEqual(mute.read()["call"], "launch")
        self.r.held.append("Sign-ups are at 51.")
        self.call["how"] = "the notetaker leaving"; self.call["state"] = "over"
        self.r.wake = False
        self.r.on_call("end", self.call)
        self.assertIsNone(self.r.mute); self.assertIsNone(mute.read()); self.assertTrue(self.r.wake)
        text = "\n".join(t for _, t in self.r.pending)
        self.assertIn("Sign-ups are at 51.", text)
        self.assertIn('The call "GLOBEX LAUNCH CALL" is over (the notetaker leaving)', text)

    def test_own_mute_is_left_alone(self):
        self.r.set_mute(30, "agent", "golf on the TV")
        self.live(); self.r.on_call("fireflies", self.call)
        self.assertEqual((self.r.mute["call"], self.r.mute_level()), ("launch", "recording"))   # the stricter of the two, for as long as the call
        self.call["how"] = "the notetaker leaving"; self.r.on_call("end", self.call)
        self.assertEqual(self.r.mute["reason"], "golf on the TV")

    def test_named_during_a_paused_call_is_one_exchange(self):
        self.live(); self.r.on_call("fireflies", self.call)
        run(self.r.on_line(line("Lotus, quick one", who="Maya")))
        self.assertEqual(mute.read()["call"], "launch")               # the call's pause stands: only the call's end lifts it
        self.assertEqual(self.r.mute_level(), "recording")         # and nothing is recorded during the exchange
        self.assertTrue(self.r.answering())                        # but Lotus hears the room
        self.assertTrue(self.r.wake); self.assertIn("said your name during the call", self.r.pending[-2][1])
        with mock.patch.object(self.r, "clear", mock.AsyncMock(return_value=False)):
            self.assertEqual(run(self.r.speak(None)), "held")      # and it may answer
            run(self.r.on_line(line("how many sign-ups since this morning?")))   # the request, in an Unknown voice
            self.assertEqual(self.r.dropped, 0)
            self.assertIn("how many sign-ups", self.r.pending[-1][1])
            self.r.named_at = time.time() - listener.NAMED_S - 1   # the exchange is over
            self.assertFalse(self.r.answering())                   # quiet again, by itself
            self.assertEqual(run(self.r.speak(None)), "muted")
        run(self.r.on_line(line("back to the launch plan", who="Lena")))
        self.assertEqual(self.r.dropped, 1)

    def test_invented_lotus_on_a_paused_call(self):
        """Whisper once turned quiet speech on the Umbrella call into "Lotus. Lotus. Lotus. Lotus."; one
        of those, given to Theo on a weak voiceprint, ended the call's mute and Lotus answered the next one too."""
        self.live(); self.r.on_call("fireflies", self.call)
        for text in ("Lotus.", "Lotus. Lotus.", "Lotus. Lotus. Lotus. Lotus."):
            run(self.r.on_line(line(text)))                        # Unknown: the other side, or nobody
        self.assertEqual((self.r.mute_level(), self.r.named_at, self.r.dropped), ("recording", 0.0, 3))
        run(self.r.on_line(line("Lotus. Lotus. Lotus. Lotus.", who="Theo")))   # a partner's voice: one exchange
        self.r.named_at = time.time() - listener.NAMED_S - 1
        run(self.r.on_line(line("Lotus. Lotus. Lotus. Lotus. Lotus.")))
        self.assertFalse(self.r.answering())                       # not woken for the rest of the call
        self.assertEqual(mute.read()["call"], "launch")

    def test_name_before_the_pause_is_no_exchange(self):
        self.live()
        run(self.r.on_line(line("Lotus, go quiet for the call", who="Maya")))   # named, then Fireflies joins
        self.r.named_at -= 5
        self.r.on_call("fireflies", self.call)
        self.assertFalse(self.r.answering())
        run(self.r.on_line(line("let's start with the numbers", who="Lena")))
        self.assertEqual(self.r.dropped, 1)

    def test_unknown_voice_saying_lotus_on_a_call(self):
        self.live()
        run(self.r.on_line(line("so Lotus would sit in our office?")))       # the client, through the laptop
        self.assertEqual(self.r.named_at, 0.0)
        self.r.on_call("fireflies", self.call)
        run(self.r.on_line(line("Lotus is the product we're piloting")))
        self.assertEqual(self.r.mute_level(), "recording")                  # still paused for the call
        run(self.r.on_line(line("Lotus, sign-ups?", who="Lena")))          # a partner: an exchange
        self.assertTrue(self.r.answering()); self.assertGreater(self.r.named_at, 0)
        self.assertEqual(self.r.mute["call"], "launch")

    def test_off_the_record_on_a_call_is_a_partners_to_ask(self):
        self.live()
        with mock.patch.object(self.r, "later") as later, mock.patch("builtins.print"):
            run(self.r.on_line(line("Lotus, off the record.")))                 # the other side, through the laptop
            self.assertIsNone(self.r.mute); later.assert_not_called()
            with mock.patch.object(self.r, "bot_call", return_value=True):      # Lotus's own bot is in the call: it's being asked there
                run(self.r.on_line(line("Lotus, off the record.", who="Lena")))
            self.assertIsNone(self.r.mute)
            run(self.r.on_line(line("Lotus, off the record.", who="Lena")))
            self.assertEqual(self.r.mute_level(), "recording"); self.assertNotIn("call", self.r.mute)
            later.assert_called_once()                                          # and it may say so, on a call too
            with mock.patch.object(self.r, "clear", mock.AsyncMock(return_value=False)):
                self.assertEqual(run(self.r.speak(None, confirms=self.r.mute)), "held")

    def test_the_room_on_a_call_that_went_off_the_record_keeps_nothing_either(self):
        """Its own bot is in the call and was asked to stop: the board beside the laptop went on writing what it heard."""
        import call
        self.live(); self.call["link"] = "https://meet.google.com/abc-defg-hij"
        with tempfile.TemporaryDirectory() as d, mock.patch.object(call, "LIVE", os.path.join(d, "live.json")):
            call.mark_live("i1", self.call["link"]); self.assertIsNone(self.r.mute_level())
            call.mark_live("i1", self.call["link"], True); self.assertEqual(self.r.mute_level(), "recording")
            self.assertFalse(self.r.names_lotus(line("The salary is ninety. Lotus, come back.", who="Lena")))   # said to the one on the call, which says when it's back
            call.mark_live("i1", "https://meet.google.com/zzz-zzzz-zzz", True); self.assertIsNone(self.r.mute_level())   # some other call

    def asked(self, text="Lotus, off the record for ten minutes."):
        """A partner asks to go off the record while the recording is already paused for the call."""
        self.live(); self.r.on_call("fireflies", self.call)
        with mock.patch.object(self.r, "later"), mock.patch("builtins.print"): run(self.r.on_line(line(text, who="Lena")))

    def later(self, minutes):
        """The room's clock, this many minutes on."""
        real, dt = time.time, datetime.datetime
        class Later(dt):
            @classmethod
            def now(cls, tz=None): return dt.now(tz) + datetime.timedelta(minutes=minutes)
        for p in (mock.patch.object(listener.time, "time", lambda: real() + 60 * minutes), mock.patch.object(mute.datetime, "datetime", Later)):
            p.start(); self.addCleanup(p.stop)

    def test_off_the_record_on_a_paused_call_never_ends_its_pause(self):
        for text in ("Lotus, off the record for ten minutes.", "Lotus, off the record."):
            with self.subTest(text):
                self.setUp(); self.asked(text)
                self.assertFalse(self.r.answering())                            # nothing more reaches Lotus either
                run(self.r.on_line(line("The offer is two million.", who="Lena"))); self.assertEqual(self.r.pending, [])
                run(self.r.on_line(line("Lotus, what's the price?", who="Lena")))
                self.assertTrue(self.r.answering())                             # an exchange, as ever on a paused call
                self.assertEqual((self.r.mute_level(), self.r.mute["call"], mute.read()["call"]), ("recording", "launch", "launch"))
                self.r.on_call("end", {**self.call, "how": "the notetaker leaving"})
                self.assertIsNone(self.r.mute_level())                          # its name had ended what they asked for

    def test_its_time_running_out_leaves_the_calls_pause(self):
        self.asked(); self.later(11)
        run(self.r.on_line(line("So, the offer.", who="Lena")))
        self.assertEqual((self.r.mute_level(), self.r.pending), ("recording", []))
        self.r.on_call("end", {**self.call, "how": "the notetaker leaving"}); self.assertIsNone(self.r.mute_level())

    def test_the_call_ending_first_leaves_what_they_asked_for(self):
        with mock.patch.object(mute, "day_end", lambda now: now + datetime.timedelta(hours=20)):
            for how in ("end", "undone", "time"):
                with self.subTest(how):
                    self.setUp(); self.asked("Lotus, off the record for three hours.")
                    if how == "end": self.r.on_call("end", {**self.call, "how": "the notetaker leaving"})
                    elif how == "undone": self.r.quiet_for_call("launch", False, "they left")
                    else:                                                       # its end was never seen (a restart)
                        self.later(120); self.assertIn("Lena asked", mute.read()["reason"]); self.assertEqual(self.r.mute_level(), "recording")
                    run(self.r.on_line(line("My salary is ninety thousand.", who="Lena")))
                    self.assertEqual(self.r.mute_level(), "recording"); self.assertNotIn("call", self.r.mute)
                    self.assertNotIn("ninety", str(self.r.pending)); self.assertEqual(mute.read(), self.r.mute)
                    run(self.r.on_line(line("Lotus?", who="Lena"))); self.assertIsNone(self.r.mute_level())

    def test_lotuss_own_mute_on_a_paused_call_doesnt_start_the_recording(self):
        self.live(); self.r.on_call("fireflies", self.call); self.r.named_at = time.time()
        self.r.mute_for({"level": "agent", "minutes": 10, "reason": "asked"})
        self.assertEqual((self.r.mute_level(), self.r.mute["call"], self.r.answering()), ("recording", "launch", False))
        self.setUp(); self.asked("Lotus, off the record.")                      # nor, late, take the place of someone's "off the record"
        self.r.mute_for({"level": "agent", "minutes": 10, "reason": "quiet"})
        self.r.on_call("end", {**self.call, "how": "the notetaker leaving"}); self.assertEqual(self.r.mute_level(), "recording")

    def test_a_second_call_keeps_the_first_ones_pause_and_what_was_asked_for(self):
        self.asked("Lotus, off the record."); self.r.calls.calls["two"] = two = {**self.call, "key": "two"}
        self.r.on_call("fireflies", two); self.r.on_call("end", {**two, "how": "the notetaker leaving"})
        self.assertEqual((self.r.mute_level(), self.r.mute["call"]), ("recording", "launch"))
        self.assertEqual([m.get("call") for m in mute.read_all()], ["launch", None])          # and a restart finds both
        self.r.on_call("end", {**self.call, "how": "the notetaker leaving"})
        self.assertEqual((self.r.mute_level(), self.r.mute["reason"]), ("recording", "Lena asked to go off the record"))

    def test_a_call_starting_while_off_the_record_is_paused_for_too(self):
        self.r.set_mute(10, "recording", "Lena asked to go off the record")
        self.live(); self.r.on_call("fireflies", self.call); self.later(11)
        self.assertEqual((self.r.mute_level(), self.r.mute["call"]), ("recording", "launch"))

    def test_missing_when_fireflies_could_not_be_asked(self):
        with mock.patch.object(calls, "post") as post, self.sync():
            self.r.on_call("missing", self.call)
        self.assertIn("couldn't be asked", post.call_args[0][0])

    def test_watch_survives_an_error(self):
        ticks = []
        async def tick(fail, failed):
            ticks.append(1)
            if len(ticks) == 1: raise KeyError("summary")
            raise asyncio.CancelledError
        self.r.tick_calls = tick
        with mock.patch.object(calls, "TICK_S", 0):
            with self.assertRaises(asyncio.CancelledError): run(self.r.watch_calls())
        self.assertEqual(len(ticks), 2)

    def test_nothing_changes_unless_lotus_goes_quiet(self):
        self.call["quiet"] = False; self.live()
        with mock.patch.object(self.r, "clear", mock.AsyncMock(return_value=False)):
            self.assertEqual(run(self.r.speak(None)), "held")          # not "on_call": the room carries on
        self.r.on_call("fireflies", self.call)
        self.assertIsNone(self.r.mute)                              # and the recording isn't paused
        self.call.update(state="over", how="the notetaker leaving"); self.r.on_call("end", self.call)
        self.assertEqual(self.r.pending, [])                        # nor is Lotus told it's over

    def test_going_quiet_after_fireflies_joined_pauses_then_undo_lifts(self):
        self.call.update(quiet=False, ff=True); self.live()
        self.assertIn("Quiet for", self.r.quiet_for_call("launch", True, "Maya and Lena are here"))
        self.assertEqual(self.r.mute_level(), "recording")
        self.assertIn("Not quiet", self.r.quiet_for_call("launch", False, "they went to the other room"))
        self.assertIsNone(self.r.mute)

    def test_restart_while_paused_stays_quiet(self):
        self.call["quiet"] = False; self.live()
        self.r.set_mute(60, "recording", "on a call", call="launch")       # mute.json survived the restart
        self.r.on_call("fireflies", self.call)
        self.assertTrue(self.call["quiet"]); self.assertEqual(self.r.mute["call"], "launch")

    def test_unknown_event(self):
        self.assertIn("No call", self.r.quiet_for_call("nope", True, ""))

    def test_held_without_fireflies_handed_back(self):
        self.live(); self.r.held.append("Maya, Garry replied.")
        self.call.update(state="over", how="its calendar end, with no notetaker")
        self.r.on_call("end", self.call)
        self.assertIn("Maya, Garry replied.", self.r.pending[-1][1]); self.assertEqual(self.r.held, [])

    def sync(self):   # threads run inline
        return mock.patch.object(listener.threading, "Thread", side_effect=lambda target, daemon: mock.Mock(start=target))

    def test_invite_then_missing_posts_to_slack(self):
        with mock.patch.object(calls, "invite") as invite, mock.patch.object(calls, "post") as post, self.sync():
            self.call["invited"] = True; self.r.on_call("invite", self.call)
            self.r.on_call("missing", self.call)
        self.assertEqual(invite.call_args[0][0]["link"], MEET)
        self.assertIn("Fireflies isn't in", post.call_args[0][0]); self.assertIn("hasn't joined", post.call_args[0][0])

    def test_failed_invite_named_in_the_post(self):
        with mock.patch.object(calls, "invite", side_effect=RuntimeError("too_many_requests")), mock.patch.object(calls, "post") as post, self.sync():
            self.r.on_call("invite", self.call); self.r.on_call("missing", self.call)
        self.assertIn("sending it in failed (RuntimeError: too_many_requests)", post.call_args[0][0])

    def test_invite_duration(self):
        with mock.patch.object(calls.urllib.request, "urlopen") as op, mock.patch.dict(os.environ, {"FIREFLIES_API_KEY": "k"}):
            op.return_value = mock.Mock(read=lambda *a: b'{"data": {"addToLiveMeeting": {"success": true}}}')
            calls.invite(self.call, self.call["start"])
            import json; v = json.loads(op.call_args[0][0].data)["variables"]
        self.assertEqual((v["l"], v["d"]), (MEET, 75))   # 45 min on the calendar + 30


class ThroughLotusID(unittest.TestCase):
    """A hosted Lotus (LOTUS_CALLS=lotusid): its calendar and its bots come from Lotus ID, with its device token."""
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"LOTUS_CALLS": "lotusid", "LOTUS_ID_URL": "https://id.example"})
        self.env.start(); self.addCleanup(self.env.stop)
        self.asked = []
        def fake(method, path, body=None, timeout=20):
            self.asked.append((method, path, body))
            if path.startswith("/device/calendar"):
                return 200, {"events": [ev("e1", "Acme sync", T(15), T(15, 30), lotus_bot="scheduled"),
                                        ev("e2", "Globex", T(16), T(16, 30))], "calendar": {"status": "ok"}}
            if path == "/device/calls": return self.answer
            raise AssertionError(path)
        p = mock.patch.object(calls, "lotus_id", fake); p.start(); self.addCleanup(p.stop)
        m = mock.patch.object(calls, "me", lambda: {"name": "Maya Lopez", "email": "maya@acme.com"}); m.start(); self.addCleanup(m.stop)
        self.answer = (200, {"id": "i1", "state": "scheduled"})

    def test_the_calendar_and_its_bots(self):
        found = calls.fetch("/nowhere", T(14, 50))
        self.assertEqual([(c["title"], c["partners"], c["bot"]) for c in found], [("Acme sync", ["Maya"], "scheduled"), ("Globex", ["Maya"], None)])
        self.assertEqual(self.asked[0][:2], ("GET", "/device/calendar?hours=0.5"))
        self.assertTrue(calls.joinable())

    def test_join_my_3pm(self):
        now = T(14, 50)
        self.assertEqual(calls.join("/nowhere", start="3pm", now=now), "Joining Acme sync at 14:59.")
        meth, path, body = self.asked[-1]
        self.assertEqual((meth, path, body["meeting_url"], body["title"]), ("POST", "/device/calls", MEET, "Acme sync"))
        self.assertEqual(body["event_key"], "e1|2026-11-10T23:00:00Z")                    # Lotus ID's event_key for it
        self.assertEqual(datetime.datetime.fromisoformat(body["join_at"]), T(14, 59))
        self.assertEqual(calls.join("/nowhere", start="4", now=now), "Joining Globex at 15:59.")   # "my 4" in the afternoon
        self.assertIn("No call", calls.join("/nowhere", start="9am", now=now))
        self.assertEqual(calls.join("/nowhere", event="e2", now=now), "Joining Globex at 15:59.")
        self.answer = (403, {"error": "This month's 10 hours of calls are used up, so Lotus can't join until next month.", "cap": True})
        self.assertEqual(calls.join("/nowhere", link_="https://zoom.us/j/1", now=now),
                         "Not sent: This month's 10 hours of calls are used up, so Lotus can't join until next month.")
        self.answer = (200, {"id": "i2", "state": "scheduled"})
        self.assertEqual(calls.join("/nowhere", link_="https://zoom.us/j/1", now=now), "Joining the call now.")

    def test_a_moved_calls_old_join_is_told(self):
        self.answer = (200, {"id": "i3", "state": "scheduled", "replaced": ["2026-11-10T23:29:00+00:00"]})
        self.assertIn("Joining Acme sync at 14:59. Your join on the same link at 15:29 is cancelled", calls.join("/nowhere", start="3pm", now=T(14, 50)))

    def test_cancelling_a_join(self):
        bot = lambda i, at, state="scheduled", url=MEET, title=None: {"id": i, "join_at": at.isoformat(), "state": state, "meeting_url": url, "title": title}
        bots, asked = [bot("on", T(14), "in_call"), bot("b1", T(15, 29), title="Acme sync"), bot("b2", T(16, 59), url="https://zoom.us/j/1")], []
        def fake(method, path, body=None, timeout=20):
            asked.append((method, path))
            return 200, {"bots": bots} if method == "GET" else {"state": "cancelled"}
        go = lambda **kw: calls.cancel(now=T(14, 30), **kw)
        with mock.patch.object(calls, "lotus_id", fake):
            self.assertIn("more than one fits. Scheduled: \"Acme sync\" at Tue 15:29; \"a call\" at Tue 16:59.", go())
            self.assertIn("none fits", go(start="2026-11-10T14:00"))                       # the one it's in stays in it
            self.assertNotIn("DELETE", [m for m, _ in asked])
            self.assertEqual(go(start="2026-11-10T15:30"), "Cancelled: you won't join \"Acme sync\" at Tue 15:29.")
            self.assertEqual(asked[-1], ("DELETE", "/device/calls/b1"))
            self.assertIn("16:59", go(link_="https://zoom.us/j/1?pwd=x")); self.assertEqual(asked[-1], ("DELETE", "/device/calls/b2"))
            self.assertIn("like 2026", go(start="half three"))
            del bots[1:]; self.assertIn("no join is scheduled yet", go()); self.assertIn("#nolotus", go())   # "my 5pm", said at noon

    def test_cancelling_is_on_their_clock(self):
        """A New Yorker's 3:30 on a machine on Pacific time; their 6:30, which is its 3:30, stays."""
        ny = datetime.timezone(datetime.timedelta(hours=-5)); t = lambda h, m: datetime.datetime(2026, 11, 10, h, m, tzinfo=ny)
        e = {"id": "ny1", "summary": "NY sync", "status": "confirmed", "eventType": "default", "hangoutLink": MEET,
             "start": {"dateTime": t(15, 30).isoformat()}, "end": {"dateTime": t(16, 0).isoformat()}}
        utc = lambda x: x.astimezone(datetime.timezone.utc).isoformat()
        bots = [{"id": "b1", "join_at": utc(t(15, 29)), "state": "scheduled", "meeting_url": MEET, "title": "NY sync", "event_key": calls.event_key("ny1", t(15, 30))},
                {"id": "b2", "join_at": utc(t(18, 29)), "state": "scheduled", "meeting_url": "https://zoom.us/j/1", "title": None, "event_key": None}]
        with mock.patch.object(calls, "lotus_id", lambda m, p, body=None, timeout=20: (200, {"bots": bots} if m == "GET" else {"state": "cancelled"})), \
             mock.patch.object(calls, "fetch", lambda kb, now, ahead: calls.calls({"maya@": [e]})), mock.patch("routines.tz", lambda s: None):
            self.assertEqual(calls.cancel(start="2026-11-10T15:30", now=T(8)), "Cancelled: you won't join \"NY sync\" at Tue 15:29.")
            self.assertEqual(calls.cancel(start="2026-11-10T18:30", now=T(8)), "Cancelled: you won't join \"a call\" at Tue 18:29.")

    def test_cancelling_a_feeds_event_is_on_their_clock_not_its_organizers(self):
        """A London client's 16:30, 8:30 for them, from an iCal feed."""
        s = datetime.datetime(2026, 11, 10, 16, 30, tzinfo=datetime.timezone.utc); la = datetime.timezone(datetime.timedelta(hours=-8))
        e = {"id": "lon", "summary": "London", "status": "confirmed", "eventType": "default", "hangoutLink": MEET, "source": "ics",
             "start": {"dateTime": s.isoformat()}, "end": {"dateTime": (s + datetime.timedelta(minutes=30)).isoformat()}}
        bots = [{"id": "b1", "join_at": (s - datetime.timedelta(minutes=1)).isoformat(), "state": "scheduled", "meeting_url": MEET, "title": "London", "event_key": calls.event_key("lon", s)}]
        for tz in (la, None):   # the zone they gave, or the machine's
            with self.subTest(tz=tz), mock.patch.object(calls, "lotus_id", lambda m, p, body=None, timeout=20: (200, {"bots": bots} if m == "GET" else {"state": "cancelled"})), \
                 mock.patch.object(calls, "fetch", lambda kb, now, ahead: calls.calls({"maya@": [e]})), mock.patch("routines.tz", lambda s: tz):
                self.assertEqual(calls.cancel(start="2026-11-10T08:30", now=datetime.datetime(2026, 11, 10, 6, tzinfo=la)), "Cancelled: you won't join \"London\" at Tue 08:29.")

    def test_my_3pm_is_on_their_clock(self):
        """A New Yorker's 3pm on a machine that runs on Pacific time: the 15:00 -05:00 call, said back in their time."""
        ny = datetime.timezone(datetime.timedelta(hours=-5))
        e = {"id": "ny1", "summary": "NY sync", "status": "confirmed", "eventType": "default", "hangoutLink": MEET,
             "start": {"dateTime": datetime.datetime(2026, 11, 10, 15, 0, tzinfo=ny).isoformat()},
             "end": {"dateTime": datetime.datetime(2026, 11, 10, 15, 30, tzinfo=ny).isoformat()}}
        with mock.patch.object(calls, "id_calendar", lambda ahead=calls.AHEAD_S: {"maya@": [e]}):
            self.assertEqual(calls.join("/nowhere", start="3pm", now=T(8)), "Joining NY sync at 14:59.")
        self.assertIsNone(calls.pick(calls.calls({"maya@": [e]}), start="12pm", now=T(8)))   # not the machine's 12:00

    def test_pick(self):
        found = calls.calls({"maya@": [ev("a", "A", T(9), T(9, 30)), ev("b", "B", T(15, 30), T(16)), ev("c", "C", T(12), T(13))]})
        now = T(8)
        self.assertEqual(calls.pick(found, start="15:30", now=now)["key"], "b")
        self.assertEqual(calls.pick(found, start="3:30 pm", now=now)["key"], "b")
        self.assertEqual(calls.pick(found, start="12pm", now=now)["key"], "c")
        self.assertEqual(calls.pick(found, start="9", now=now)["key"], "a")
        self.assertIsNone(calls.pick(found, start="noonish", now=now))
        self.assertEqual(calls.pick(found, event="c")["key"], "c")


if __name__ == "__main__":
    unittest.main()
