"""Lotus's own bot leaves a call that's on the calendar: the room stops being quiet for it. Otherwise it
stays quiet until the calendar end and ten minutes more, and an answer given in that time is held and never heard.

    .venv/bin/python -m unittest discover -s tests -p test_call_over.py
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import datetime, os, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import call, calls, listener, test_calls


class OutOfIt(unittest.TestCase):
    def setUp(self):
        test_calls.RoomCalls.setUp(self)   # a room quiet for a calendar call that's on
        self.r.calls.calls["launch"] = self.call
        p = mock.patch.object(call, "LIVE", os.path.join(self.dir.name, "live.json")); p.start(); self.addCleanup(p.stop)

    def bot(self, **kw): call.mark_live("i2", test_calls.MEET, **kw); self.r.tick_bot()
    def later(self): self.call["bot_gone"] -= listener.BOT_GONE_S; self.r.tick_bot()

    def test_the_room_is_back_once_its_bot_is_out(self):
        self.bot(); self.r.held.append("I'll go quiet for your call.")
        self.assertTrue(self.r.calls.live())
        self.bot(over=True); self.assertTrue(self.r.calls.live())   # a restart is back in a moment
        self.later()
        self.assertEqual((self.r.calls.live(), self.r.held, self.r.wake), ([], [], True))
        note = self.r.pending[-1][1]
        self.assertIn("GLOBEX LAUNCH CALL", note); self.assertIn("I'll go quiet for your call.", note)
        self.assertIn("Event launch", note)   # they may have sent it away and stayed on: Lotus judges, and can go quiet again
        n = len(self.r.pending); self.r.tick_bot(); self.assertEqual(len(self.r.pending), n)

    def test_sent_away_and_they_are_still_on_it(self):
        self.bot(); self.bot(over=True); self.later()
        self.assertIn("Quiet for", self.r.quiet_for_call("launch", True, "they only sent me away"))
        for _ in range(3): self.r.tick_bot()
        self.assertEqual(self.r.calls.live(), [self.call])

    def test_a_bot_that_comes_back_changes_nothing(self):
        self.bot(); self.bot(over=True); self.bot(); self.assertFalse(self.call["bot_gone"])
        self.r.tick_bot(); self.assertEqual((self.r.calls.live(), self.r.pending), ([self.call], []))

    def test_a_bot_back_after_a_restart_is_quiet_here_again(self):
        """call.py's restart takes longer than BOT_GONE_S: both would answer once it's back."""
        self.bot(); self.bot(over=True); self.later(); self.assertEqual(self.r.calls.live(), [])
        n = len(self.r.pending); self.bot(); self.assertEqual(self.r.calls.live(), [self.call])
        self.assertEqual(len(self.r.pending), n + 1); self.assertIn("quiet here for it again", self.r.pending[-1][1])
        self.r.tick_bot(); self.assertEqual(len(self.r.pending), n + 1)

    def test_back_in_it_but_lotus_said_the_room_isnt_on_it(self):
        self.bot(); self.bot(over=True); self.later(); self.r.quiet_for_call("launch", False, "they left")
        self.bot(); self.assertEqual(self.r.calls.live(), [])

    def test_what_it_held_waits_for_the_other_call_it_is_quiet_for(self):
        self.bot(); call.mark_live("i9", "https://zoom.us/j/9"); self.r.tick_bot(); self.r.quiet_for_call("i9", True, "they're on both")
        self.r.held.append("The deck is ready."); self.bot(over=True); self.later()
        self.assertEqual(self.r.held, ["The deck is ready."])

    def next_call(self, **kw):
        """The next call on the same link."""
        c = {**self.call, "key": "next", "title": "Next", "quiet": False, "state": "told", **kw}; self.r.calls.calls["next"] = c; return c

    def test_the_next_call_on_its_link_doesnt_keep_the_last_one_on(self):
        self.call["invited"] = self.call["missing"] = True; self.bot(); m = datetime.timedelta(minutes=1)
        self.call["start"] -= 60 * m; self.call["end"] = self.call["start"] + 45 * m   # over 16 minutes ago
        self.next_call(start=self.call["end"], end=self.call["end"] + 45 * m, state="live", invited=True, missing=True)
        self.r.tick_bot(); self.assertEqual(self.step(minutes=61), ["end"]); self.assertEqual(self.r.calls.live(), [])

    def test_out_of_one_call_the_room_still_goes_quiet_for_the_next(self):
        m = datetime.timedelta(minutes=1); nxt = self.next_call(quiet=True, start=self.call["end"], end=self.call["end"] + 45 * m)
        self.bot(); self.bot(over=True); self.call["bot_gone"] -= listener.BOT_GONE_S; self.r.tick_bot()
        self.assertEqual((self.call["quiet"], nxt["quiet"]), (False, True)); self.assertNotIn("Next", self.r.pending[-1][1])

    def shift(self, minutes):
        """As if that much time had passed: every call's times move back."""
        for c in self.r.calls.calls.values():
            for k in ("start", "end"): c[k] -= datetime.timedelta(minutes=minutes)
    def now(self): return [k for k, _ in self.r.calls.step(datetime.datetime.now().astimezone(), [])]

    def test_out_of_a_call_that_ran_into_the_next_one_on_its_link(self):
        self.call["invited"] = self.call["missing"] = True; self.bot()
        self.next_call(start=self.call["end"], end=self.call["end"] + datetime.timedelta(minutes=30), invited=True, missing=True)
        self.shift(45); self.r.tick_bot(); self.now(); self.assertEqual(self.r.calls.live(), [self.call])
        self.bot(over=True); self.later(); self.assertEqual(self.r.calls.live(), [])

    def test_out_of_a_call_just_before_the_next_one_on_its_link(self):
        self.call["invited"] = self.call["missing"] = True
        nxt = self.next_call(quiet=True, start=self.call["end"], end=self.call["end"] + datetime.timedelta(minutes=30), invited=True, missing=True)
        self.bot(); self.shift(40); self.r.tick_bot(); self.assertEqual(self.now(), []); self.assertEqual(nxt["state"], "told")   # the bot is in the one before
        self.bot(over=True); self.later(); self.assertEqual((self.call["quiet"], nxt["quiet"]), (False, True))
        self.shift(5); self.now(); self.assertEqual(self.r.calls.live(), [nxt])

    def test_one_call_on_two_calendars_is_one_call(self):
        c = self.next_call(quiet=True, state="live"); self.bot(); self.bot(over=True)
        c["bot_gone"] -= listener.BOT_GONE_S; self.later(); self.assertEqual(self.r.calls.live(), [])

    def test_a_restart_in_a_call_that_ran_over(self):
        self.call["invited"] = self.call["missing"] = True; self.bot(); self.bot(over=True); self.later()
        self.step(hours=1); self.assertEqual(self.call["state"], "over")
        call.mark_live("i3", test_calls.MEET); call.unmark_live("i2"); self.r.tick_bot(); self.assertEqual(self.r.calls.live(), [])   # another bot: another call
        call.unmark_live("i3"); self.bot(); self.assertEqual(self.r.calls.live(), [self.call])

    def test_back_in_a_call_the_notetaker_got_into_meanwhile(self):
        self.bot(); self.bot(over=True); self.later(); self.call["ff"] = True; self.bot()
        self.assertIn("launch", self.r.muted)   # the recording is paused, as for any call the notetaker is in

    def test_what_it_held_is_handed_back_when_the_room_is_brought_back_by_hand(self):
        self.bot(); call.mark_live("i9", "https://zoom.us/j/9"); self.r.tick_bot(); self.r.quiet_for_call("i9", True, "they're on both")
        self.r.held.append("The deck is ready."); self.bot(over=True); self.later()
        self.assertIn("The deck is ready.", self.r.quiet_for_call("i9", False, "they left")); self.assertEqual(self.r.held, [])

    def test_a_notetaker_still_in_it_says_the_call_goes_on(self):
        self.bot(); self.call["ff"] = True; self.bot(over=True)
        self.later(); self.assertEqual((self.r.calls.live(), self.r.pending), ([self.call], []))

    def test_a_call_its_bot_was_never_in_stays_quiet(self):
        for _ in range(3): self.r.tick_bot()
        self.assertEqual((self.r.calls.live(), self.r.pending), ([self.call], []))

    def step(self, active=(), **at):
        """The calendar's clock, that long after the call's start; Fireflies sees `active`."""
        return [k for k, _ in self.r.calls.step(self.call["start"] + datetime.timedelta(**at), list(active))]

    def test_a_call_that_runs_over_is_on_while_its_bot_is_in_it(self):
        self.call["invited"] = self.call["missing"] = True; self.bot()
        self.assertEqual(self.step(hours=1), []); self.assertEqual(self.step(hours=3), [])   # past the calendar's end, and the hour after it
        self.assertEqual(self.r.calls.live(), [self.call])
        self.bot(over=True); self.later(); self.assertEqual(self.r.calls.live(), [])

    def test_the_other_notetaker_leaving_isnt_the_end_while_its_bot_is_in_it(self):
        self.call.update(ff=True, misses=5); self.bot(); self.assertEqual(self.step(minutes=20), [])
        self.bot(over=True); self.later(); self.assertEqual(self.step(minutes=21), ["end"])

    def test_with_no_notetaker_the_calendar_ends_it(self):
        self.call["invited"] = self.call["missing"] = True; self.r.tick_bot()
        self.assertEqual(self.step(hours=1), ["end"])

    def test_its_bot_in_early_starts_the_call_early(self):
        self.call["state"] = "told"
        self.assertEqual(self.step(minutes=-5), [])
        self.bot(); self.assertEqual(self.step(minutes=-20), [])   # the same link's call before this one
        self.assertEqual(self.step(minutes=-5), ["start"]); self.assertEqual(self.r.calls.live(), [self.call])


class BotLeft(unittest.TestCase):
    def test_hosted_uses_the_state_even_on_an_older_lotus_id(self):
        with mock.patch.object(calls, "via_id", return_value=True), mock.patch.object(calls, "lotus_id") as get:
            for state in ("done", "failed", "cancelled", "in_call", "unknown"):
                with self.subTest(state=state):
                    get.return_value = 200, {"state": state}
                    self.assertEqual(calls.left("i1", None), state in ("done", "failed", "cancelled"))
                    self.assertEqual(get.call_args.args, ("GET", "/device/calls/i1?fresh=1"))
            get.return_value = 404, {"state": "done"}
            self.assertFalse(calls.left("i1", "b1"))

    def test_local_uses_its_own_recall_key_and_bot_history(self):
        import recall
        with mock.patch.object(calls, "via_id", return_value=False), mock.patch.object(recall.Config, "from_env") as cfg, \
             mock.patch.object(recall, "Recall") as client:
            self.assertFalse(calls.left("i1", None)); client.assert_not_called()
            bot = client.return_value.bot
            for code in ("call_ended", "done", "fatal", "in_waiting_room", "in_call_recording", "analysis_done"):
                with self.subTest(code=code):
                    bot.return_value = {"status_changes": [{"code": code}, {"code": "other"}]}
                    self.assertEqual(calls.left("i1", "b1"), code in ("call_ended", "done", "fatal"))
                    cfg.assert_called_with(need=("RECALL_API_KEY",)); bot.assert_called_with("b1")
            cfg.side_effect = SystemExit("no key")
            self.assertFalse(calls.left("i1", "b1"))


if __name__ == "__main__":
    unittest.main()
