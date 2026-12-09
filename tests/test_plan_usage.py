"""How much of this week's Claude or ChatGPT plan is used: the brains save what the programs report (claude's
rate_limit_event, Codex's account/rateLimits/read), and the machine's status gives it to the account page.

    .venv/bin/python -m unittest tests.test_plan_usage
"""
import _env  # noqa: F401
import json, os, sys, tempfile, time, types, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import call, claude_brain, codex_brain, plan_usage, signin

WEEK = time.time() + 3 * 86400
# what claude 2.1.340 printed on Dec 9, with the reset moved into the future
CLAUDE = {"status": "allowed", "resetsAt": WEEK, "rateLimitType": "seven_day", "overageStatus": "rejected", "isUsingOverage": False,
          "unifiedWindows": {"seven_day": {"utilization": 0.73, "resetsAt": WEEK, "status": "allowed"}}}
# what codex-cli 0.174.0's account/rateLimits/read answered on Dec 9 (a Pro plan: the week only), and a plan with 5 hours first
PRO = {"limitId": "codex", "primary": {"usedPercent": 38, "windowDurationMins": 10080, "resetsAt": WEEK}, "secondary": None, "planType": "pro"}
PLUS = {"primary": {"usedPercent": 90, "windowDurationMins": 300, "resetsAt": WEEK}, "secondary": {"usedPercent": 12, "windowDurationMins": 10080, "resetsAt": WEEK}}


class PlanUsage(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        p = mock.patch.object(plan_usage, "PLAN", os.path.join(self.d, "plan-usage.json")); p.start(); self.addCleanup(p.stop)

    def test_claude_turn_saves_the_week(self):
        claude_brain.ClaudeSession.rate_limit(types.SimpleNamespace(), CLAUDE)   # "allowed": saved, nothing logged or said
        self.assertEqual(plan_usage.get("claude"), {"used": 73, "resets": WEEK})
        self.assertIsNone(plan_usage.get("codex"))

    def test_claude_without_a_week_saves_nothing(self):
        claude_brain.ClaudeSession.rate_limit(types.SimpleNamespace(), {"status": "allowed", "rateLimitType": "five_hour", "utilization": 0.5})
        self.assertIsNone(plan_usage.get("claude"))

    def test_codex_weekly_window(self):
        plan_usage.codex(PLUS); self.assertEqual(plan_usage.get("codex")["used"], 12)   # the week, never the 5 hours
        plan_usage.codex(PRO); self.assertEqual(plan_usage.get("codex"), {"used": 38, "resets": WEEK})
        plan_usage.save("codex", None)
        for snap in ({"primary": {"usedPercent": 5}}, None): plan_usage.codex(snap)   # can't tell which window
        self.assertIsNone(plan_usage.get("codex"))

    def test_a_call_saves_it_too(self):
        call.CallClaude.rate_limit(types.SimpleNamespace(), CLAUDE)
        self.assertEqual(plan_usage.get("claude"), {"used": 73, "resets": WEEK})

    def test_unchanged_is_not_written(self):
        plan_usage.save("claude", 73, WEEK); t = os.stat(plan_usage.PLAN).st_mtime_ns
        time.sleep(0.01); plan_usage.save("claude", 73.2, WEEK); plan_usage.save("claude", 73, None)
        self.assertEqual(os.stat(plan_usage.PLAN).st_mtime_ns, t)

    def test_both_plans_kept_and_last_week_dropped(self):
        plan_usage.codex(PRO)
        plan_usage.save("claude", 140, time.time() - 60)   # clamped, and its week is over
        self.assertEqual(plan_usage.get("codex")["used"], 38)
        self.assertIsNone(plan_usage.get("claude"))
        with open(plan_usage.PLAN) as f: self.assertEqual(json.load(f)["claude"]["used"], 100)

    def test_a_broken_file_is_nothing(self):
        with open(plan_usage.PLAN, "w") as f: f.write("[1, 2")
        self.assertIsNone(plan_usage.get("claude"))
        plan_usage.save("claude", 10.4, None)   # no reset said: a week at most
        p = plan_usage.get("claude")
        self.assertEqual(p["used"], 10); self.assertAlmostEqual(p["resets"], time.time() + 7 * 86400, delta=5)

    def test_a_new_sign_in_forgets_it(self):
        plan_usage.save("claude", 92, WEEK); plan_usage.save("codex", 40, WEEK)
        plan_usage.save("claude", None)
        self.assertIsNone(plan_usage.get("claude")); self.assertEqual(plan_usage.get("codex")["used"], 40)

    def test_claude_odd_events_never_break_the_reader(self):
        for info in ({"status": "allowed", "unifiedWindows": []}, {"status": "allowed", "unifiedWindows": {"seven_day": "x"}},
                     {"status": "allowed", "unifiedWindows": {"seven_day": {"utilization": True}}}):
            claude_brain.ClaudeSession.rate_limit(types.SimpleNamespace(), info)
        self.assertIsNone(plan_usage.get("claude"))
        # the window without its share: the top-level one
        claude_brain.ClaudeSession.rate_limit(types.SimpleNamespace(), {"status": "allowed", "rateLimitType": "seven_day", "utilization": 0.8,
                                                                         "resetsAt": WEEK, "unifiedWindows": {"seven_day": {"status": "allowed"}}})
        self.assertEqual(plan_usage.get("claude"), {"used": 80, "resets": WEEK})

    def test_a_failed_codex_read_is_tried_again(self):
        import asyncio
        class Client:
            calls = 0
            async def call(self, *a, **k):
                Client.calls += 1
                if Client.calls == 1: raise TimeoutError
                return {"rateLimits": PRO}
        s = types.SimpleNamespace(plan_read=0.0, client=Client())
        asyncio.run(codex_brain.CodexSession.read_plan(s)); self.assertIsNone(plan_usage.get("codex"))
        asyncio.run(codex_brain.CodexSession.read_plan(s)); self.assertEqual(plan_usage.get("codex")["used"], 38)
        asyncio.run(codex_brain.CodexSession.read_plan(s)); self.assertEqual(Client.calls, 2)   # then not for 5 minutes

    def test_status_carries_it(self):
        plan_usage.save("claude", 73, WEEK)
        with mock.patch.object(signin.claude_worker, "status", lambda h=None: {"signed_in": True}), \
             mock.patch.object(signin, "connectors", lambda: {}), mock.patch.dict(signin.LAST, clear=True):
            st = signin.status()
        self.assertEqual(st["claude"]["plan"], {"used": 73, "resets": WEEK})
        self.assertIsNone(st["codex"]["plan"])


if __name__ == "__main__": unittest.main()
