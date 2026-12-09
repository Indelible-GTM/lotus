"""Did the person invite Lotus (invitecheck.py): decided from the raw events on their own primary calendar, never a model's words.

    cd tests && python -m unittest test_invitecheck
"""
import _env  # noqa: F401
import json, os, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import invitecheck as ic

LOTUS, ME = "lotus@example.org", "ana@example.com"
START = "2026-12-09T10:00:00-08:00"
WANT = {"id": "e1", "uid": "e1@google.com", "start": "2026-12-09T18:00:00+00:00"}
TOOL = "mcp__claude_ai_Google_Calendar__list_events"


def chatgpts(**kw):
    """An event as ChatGPT's connector gives it (seen Dec 8)."""
    return {"id": "e1", "i_cal_uid": "e1@google.com", "status": "confirmed", "summary": "Plan", "event_type": "default", "start": START,
            "organizer": {"is_self": True, "email": ME}, "hangout_link": "https://meet.google.com/abc-defg-hij", "location": None,
            "description": None, "attendees": [{"email": ME, "is_self": True, "response_status": "accepted"}, {"email": "Lotus@example.org"}], **kw}


def claudes(**kw):
    return {"id": "e1", "iCalUID": "e1@google.com", "status": "confirmed", "summary": "Plan", "start": {"dateTime": START},
            "organizer": {"self": True, "email": ME}, "hangoutLink": "https://meet.google.com/abc-defg-hij",
            "attendees": [{"email": ME, "self": True}, {"email": LOTUS}], **kw}


class Verdict(unittest.TestCase):
    def test_yes_is_their_copys_link_and_guests(self):
        for e in (chatgpts(), claudes(), claudes(id="another-copy")):
            v = ic.verdict([e], WANT, LOTUS, ME)
            self.assertEqual(v, {"is": "yes", "event": {"start": START, "link": "https://meet.google.com/abc-defg-hij", "title": "Plan",
                                                        "guests": [ME, LOTUS]}})

    def test_no(self):
        for why, e in {"someone else organises it": chatgpts(organizer={"is_self": None, "email": ME}),
                       "the mark isn't a real true": claudes(organizer={"self": "true", "email": ME}),
                       "no organizer": claudes(organizer=None), "Lotus isn't a guest": claudes(attendees=[{"email": ME}]),
                       "no guests": chatgpts(attendees=None), "another start": chatgpts(start="2026-12-09T10:05:00-08:00"),
                       "all day": claudes(start={"date": "2026-12-09"}), "no zone": chatgpts(start="2026-12-09T18:00:00"),
                       "cancelled": claudes(status="cancelled"), "cancelled, no link": claudes(status="cancelled", hangoutLink=None),
                       "opted out on their own copy": chatgpts(description="Please, #nolotus"), "in person": claudes(location="12 Main St"),
                       "another event": claudes(id="e2", iCalUID="e2@google.com")}.items():
            with self.subTest(why): self.assertEqual(ic.verdict([e], WANT, LOTUS, ME), {"is": "no"})
        self.assertEqual(ic.verdict([claudes(id=None, iCalUID=None)], {"start": WANT["start"]}, LOTUS, ME), {"is": "no"})   # no ids never match

    def test_no_link_on_their_copy_cant_say(self):
        for e in (chatgpts(hangout_link=None), claudes(hangoutLink=None)): self.assertEqual(ic.verdict([e], WANT, LOTUS, ME), {"is": "unknown"})

    def test_another_accounts_calendar_cant_say(self):
        boss = [{"email": "boss@example.com", "self": True}, {"email": LOTUS}]
        for e in (claudes(organizer={"self": True, "email": "boss@example.com"}, attendees=boss),        # the boss organises it, not them
                  claudes(organizer={"email": ME}, attendees=[{"email": ME}, *boss])):                   # theirs, seen on the boss's calendar
            self.assertEqual(ic.verdict([e], WANT, LOTUS, ME), {"is": "unknown"})


class ChatGPT(unittest.TestCase):
    def ask(self, events, email=ME, account=ME, fail=()):
        test = self; self.calls = []
        class Server:
            def __init__(self, h=None, over=()): test.over = over
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def call(self, method, p, timeout=60):
                if method == "thread/start": return {"thread": {"id": "t"}}
                tool, a = p["tool"].removeprefix("google_calendar."), p["arguments"]; test.calls.append(tool)
                if tool in fail: return {"isError": True, "structuredContent": {"error": "500"}}
                if tool != "get_profile": test.assertEqual(a["calendar_id"], "primary")
                if tool == "get_profile": return {"structuredContent": {"email": account}}
                if tool == "search_events": return {"structuredContent": {"events": [{**e, "attendees": None} for e in events]}}
                e = next((e for e in events if e["id"] == a["event_id"]), None)
                return {"structuredContent": e} if e else {"isError": True, "structuredContent": {"error": "HTTPError: 404: not found"}}
        with mock.patch.object(ic.codex_worker, "AppServer", Server): return [v["is"] for v in ic.chatgpt([WANT], LOTUS, email)]

    def test_found_by_either_id(self):
        self.assertEqual(self.ask([chatgpts()]), ["yes"]); self.assertEqual(self.calls, ["get_profile", "read_event"])
        self.assertEqual(self.ask([chatgpts(id="other-copy")]), ["yes"])

    def test_not_there(self):
        self.assertEqual(self.ask([]), ["no"])                                        # a made-up invite
        self.assertEqual(self.ask([], account="ana@home.example"), ["unknown"])       # that calendar can't say
        self.assertEqual(self.ask([chatgpts(organizer={"email": "x@example.com"})], account="ana@home.example"), ["no"])

    def test_a_failed_read_is_neither(self):
        self.assertEqual(self.ask([chatgpts()], fail=("read_event",)), ["unknown"])
        self.assertEqual(self.ask([], fail=("search_events",)), ["unknown"])


def run(events, args=None, name=TOOL, error=False, words="Yes, they organise it and invited Lotus."):
    use = {"type": "tool_use", "id": "u1", "name": name, "input": {"startTime": "a", "endTime": "b"} if args is None else args}
    res = {"type": "tool_result", "tool_use_id": "u1", "is_error": error, "content": [{"type": "text", "text": json.dumps({"events": events})}]}
    return [json.dumps(m) for m in ({"type": "system"}, {"type": "assistant", "message": {"content": [use]}},
                                    {"type": "user", "message": {"content": [res]}},
                                    {"type": "assistant", "message": {"content": [{"type": "text", "text": words}]}})] + ["not json"]


class Claude(unittest.TestCase):
    def ask(self, lines):
        out = mock.Mock(stdout="\n".join(lines))
        with mock.patch.object(ic.subprocess, "run", return_value=out), mock.patch.object(ic.claude_worker, "apart", return_value={}), \
             mock.patch.object(ic.claude_worker, "configured", return_value={"apps": []}):
            return [v["is"] for v in ic.claude([WANT], LOTUS, ME, "claude_ai_Google_Calendar")]

    def test_the_raw_result_decides(self):
        self.assertEqual(self.ask(run([claudes()], words="No.")), ["yes"])
        self.assertEqual(self.ask(run([claudes(organizer={"email": ME})])), ["no"])
        self.assertEqual(self.ask(run([])), ["unknown"])                   # whatever it says, nothing was found

    def test_only_their_own_primary_calendar_counts(self):
        self.assertEqual(self.ask(run([claudes()], {"startTime": "a", "calendarId": "primary"})), ["yes"])
        for lines in (run([claudes()], {"startTime": "a", "calendarId": "boss@example.com"}), run([claudes()], {"calendar": "x"}),
                      run([claudes()], name="mcp__other__list_events"), run([claudes()], error=True),
                      [l for l in run([claudes()]) if "tool_result" not in l]):
            with self.assertRaises(ic.CantTell): self.ask(lines)

    def test_its_command_has_one_tool(self):
        seen = {"apps": [{"name": "claude.ai Google Calendar"}, {"name": "claude.ai Gmail"}], "denied": ["claude.ai Ramp"]}
        cmd = ic.command("claude_ai_Google_Calendar", seen); s = json.loads(cmd[cmd.index("--settings") + 1])
        self.assertEqual(s["permissions"]["allow"], ["ToolSearch", TOOL])
        self.assertEqual([x["serverName"] for x in s["deniedMcpServers"]], ["claude.ai Gmail", "claude.ai Ramp"])
        guard = s["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        for tool, ok in ((TOOL, True), (TOOL.replace("list_events", "create_event"), False), ("Bash", False)):
            r = ic.subprocess.run(guard, shell=True, input=json.dumps({"tool_name": tool}), capture_output=True, text=True)
            self.assertEqual((r.returncode, "deny" in r.stdout), (0, not ok), tool)


class Job(unittest.TestCase):
    JOB = {"events": [WANT], "lotus": LOTUS, "email": ME}

    def test_which_calendar(self):
        unknown = {"answers": [{"is": "unknown"}]}
        cal = {"name": "claude.ai Google Calendar", "url": "https://calendarmcp.googleapis.com/mcp", "status": "connected"}
        with mock.patch.object(ic.codex_worker, "configured", return_value={"apps": [{"id": ic.GOOGLE}]}), \
             mock.patch.object(ic.claude_worker, "configured", return_value={"apps": [cal], "found": [cal]}), \
             mock.patch.object(ic, "chatgpt", return_value=["g"]) as g, mock.patch.object(ic, "claude", return_value=["c"]) as c:
            self.assertEqual(ic.check(self.JOB, "codex"), {"answers": ["g"]}); self.assertEqual(ic.check(self.JOB, "claude"), {"answers": ["c"]})
            self.assertEqual(c.call_args.args[3], "claude_ai_Google_Calendar")
            self.assertEqual(ic.check(self.JOB, None), unknown)
            g.side_effect = OSError; self.assertEqual(ic.check(self.JOB, "codex"), unknown)
            c.side_effect = ic.CantTell; self.assertEqual(ic.check(self.JOB, "claude"), unknown)
        with mock.patch.object(ic.codex_worker, "configured", return_value=None), mock.patch.object(ic.claude_worker, "configured", return_value=None):
            self.assertEqual([ic.check(self.JOB, u) for u in ("codex", "claude")], [unknown, unknown])

    def test_lotus_ids_job_reaches_it(self):
        import signin
        with mock.patch.object(signin, "using", return_value="codex"), mock.patch.object(ic, "check", return_value={"answers": ["x"]}) as c:
            self.assertEqual(signin.handle({"kind": "invite", **self.JOB}), {"ok": True, "answers": ["x"]}); self.assertEqual(c.call_args.args[1], "codex")


if __name__ == "__main__": unittest.main()
