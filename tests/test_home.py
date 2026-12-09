"""The dashboard's Home page (home.py): what's on it, and above all what never is.

    .venv/bin/python -m unittest tests.test_home
"""
import datetime, json, os, shutil, sys, tempfile, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import home, signin, store

NOW = datetime.datetime(2026, 12, 8, 14, 47)
SINCE = datetime.datetime(2026, 12, 8, 4).timestamp()


class Home(unittest.TestCase):
    def setUp(self):
        self.logs, self.tr = tempfile.mkdtemp(), tempfile.mkdtemp()
        for d in (self.logs, self.tr): self.addCleanup(shutil.rmtree, d)

    def lines(self, *rows, day="2026-12-08"):
        with open(f"{self.logs}/lines-{day.replace('-', '')}.jsonl", "a") as f:
            for t, who, text, *more in rows: f.write(json.dumps({"t": f"{day}T{t}", "who": who, "text": text, **(more[0] if more else {})}) + "\n")

    def events(self, *rows, day="2026-12-08"):
        with open(f"{self.logs}/listener-{day.replace('-', '')}.jsonl", "a") as f:
            for t, kind, kw in rows: f.write(json.dumps({"conv": "c", "at": f"{day}T{t}", "kind": kind, **kw}) + "\n")

    def running(self, *ids):
        with open(f"{self.logs}/workers.json", "w") as f: json.dump({"pid": 1, "workers": {w: "x" for w in ids}}, f)

    def keep(self, cid, title, people, secs, text="hello there"):
        t0 = datetime.datetime.strptime(cid[:15], "%Y%m%d-%H%M%S").astimezone()
        with mock.patch.object(store, "TRANSCRIPTS", self.tr):
            store.save_file({"source_id": cid, "title": title, "started_at": t0.isoformat(), "duration_sec": secs, "participants": people, "summary_overview": "In short."},
                            [{"start_ms": 0, "speaker_name": people[0], "text": text}, {"start_ms": 5000, "speaker_name": "Lotus", "text": "Done."}])

    def copy(self, text, sender="1a2b3c4d", day="20261208"):
        os.makedirs(f"{self.tr}/2026-12", exist_ok=True)
        with open(f"{self.tr}/2026-12/{day}-from-{sender}.md", "w") as f: f.write(text)

    def view(self, since=SINCE): return home.view(since, NOW, self.logs, self.tr)
    def talk(self, which=""): return home.talk(which, SINCE, NOW, self.logs, self.tr)

    def test_an_empty_day(self):
        v = self.view()
        self.assertEqual((v["lines"], v["replies"], v["call_minutes"], v["heard"], v["recent"], v["talks"], v["jobs"]), (0, 0, 0, None, [], [], []))

    def test_the_numbers_the_latest_lines_and_who_is_talking(self):
        self.lines(("09:00:00", "Rosa", "Morning."), ("14:45:00", "Dev", "Can it go after revenue?"), ("14:46:00", None, "Hm."))
        self.events(("14:46:30", "say", {"text": "Done.", "start": "2026-12-08T14:46:28"}))
        v = self.view()
        self.assertEqual((v["lines"], v["replies"]), (3, 1))
        self.assertEqual([l["who"] for l in v["recent"]], ["Rosa", "Dev", "Someone", "Lotus"])
        self.assertEqual(v["speaking"], ["Lotus", "Someone", "Dev"])
        self.assertEqual(datetime.datetime.fromisoformat(v["heard"]), NOW.replace(minute=46).astimezone())
        self.assertIsNotNone(datetime.datetime.fromisoformat(v["heard"]).tzinfo)

    def test_what_was_said_while_muted_is_nowhere(self):
        self.lines(("10:00:00", "Maya", "the secret plan", {"muted": True}), ("10:05:00", "Maya", "Lotus, come back."))
        for x in (self.view(), self.talk()): self.assertNotIn("secret", json.dumps(x))
        self.assertEqual(self.view()["lines"], 1)

    def test_yesterday_is_not_today_whatever_the_page_asks_for(self):
        self.lines(("02:00:00", "Maya", "late night"), ("05:00:00", "Maya", "early"))
        self.lines(("10:00:00", "Maya", "long ago"), day="2026-12-07")
        self.keep("20261206-100000", "Old one", ["Maya"], 600)
        self.assertEqual([l["text"] for l in self.talk()["lines"]], ["early"])
        for since in ("0", "", "nan", "inf", "x", None, "-1e99"):
            v = self.view(since)
            self.assertNotIn("long ago", json.dumps(v)); self.assertEqual(v["talks"], [])

    def test_todays_conversations_and_call_time(self):
        self.keep("20261208-093000", "Standup", ["Dev", "Rosa"], 1080)
        self.keep("20261208-131500-ab12cd34", "Venue call", ["Maya"], 5400)
        v = self.view()
        self.assertEqual([(t["title"], t["people"], t["minutes"], t["call"]) for t in v["talks"]],
                         [("Venue call", ["Maya"], 90, True), ("Standup", ["Dev", "Rosa"], 18, False)])
        self.assertEqual(v["call_minutes"], 90)
        self.assertEqual([(l["who"], l["text"]) for l in self.talk("20261208-093000")["lines"]], [("Dev", "hello there"), ("Lotus", "Done.")])

    def test_a_copy_says_whose_it_is_and_one_taken_back_is_gone(self):
        self.copy("# In Dev's room\n\n- When: 2026-12-08 11:00 (20 min)\n- People: Dev, Maya\n- Shared by: Dev's Lotus. Its record of the part you were there for, not this Lotus's own.\n"
                  "- Conversation: 20261208-110000-from-1a2b3c4d\n- Made: 5\n\n## Transcript\n\n11:00:00 Dev: Hello\n\n"
                  "# Taken back\n\n- Conversation: 20261208-120000-from-1a2b3c4d\n- Made: 6\n")
        v = self.view()
        self.assertEqual([(t["title"], t["from"], t["call"]) for t in v["talks"]], [("In Dev's room", "Dev", False)])
        self.assertEqual(v["call_minutes"], 0)
        self.assertEqual([l["text"] for l in self.talk("20261208-110000-from-1a2b3c4d")["lines"]], ["Hello"])
        self.assertIsNone(self.talk("20261208-120000-from-1a2b3c4d"))

    def test_a_teams_copy_says_so_and_whose_it_is(self):
        import attendees
        t = datetime.datetime(2026, 12, 8, 11).astimezone()
        for team in (True, False):
            self.copy(attendees.transcript("20261208-110000-from-1a2b3c4d", "Dev", [(t, "Dev", "Hello")], 5, team))
            for got in (self.view()["talks"][0], self.talk("20261208-110000-from-1a2b3c4d")): self.assertEqual((got["from"], got["team"]), ("Dev", team))

    def test_an_id_is_never_a_path(self):
        self.keep("20261201-100000", "Last week", ["Maya"], 60)
        for x in ("../../lotus.env", "/etc/passwd", "20261201-100000", "2026-12/20261208-093000.md"): self.assertIsNone(self.talk(x))

    def test_jobs(self):
        self.events(("09:00:00", "delegate", {"worker": "w1", "description": "Venues"}), ("09:10:00", "worker", {"worker": "w1", "status": "completed", "summary": "3 venues,\n1 hold"}),
                    ("10:00:00", "delegate", {"worker": "w2", "description": "Slides"}), ("10:10:00", "worker", {"worker": "w2", "status": "failed", "summary": "KeyError: /data/x"}),
                    ("11:00:00", "delegate", {"worker": "w3", "description": "Lost to a restart"}),
                    ("12:00:00", "delegate", {"worker": "w1", "description": "A new first job"}))
        self.running("w1")
        self.assertEqual([(j["what"], j["state"], j["note"]) for j in self.view()["jobs"]],
                         [("A new first job", "running", ""), ("Lost to a restart", "stopped", ""), ("Slides", "failed", ""), ("Venues", "done", "3 venues, 1 hold")])

    def test_a_finished_job_picked_up_again_is_running(self):
        self.events(("09:00:00", "delegate", {"worker": "w1", "description": "Venues"}), ("09:10:00", "worker", {"worker": "w1", "status": "completed", "summary": "3"}),
                    ("09:20:00", "message", {"to": "w1", "text": "one more"}))
        self.running("w1")
        self.assertEqual([(j["state"], j["at"][11:16]) for j in self.view()["jobs"]], [("running", "09:20")])

    def test_a_job_that_reported_and_went_on_with_a_message_is_running(self):      # listener.worked: the message came first, so nothing is logged after the report
        self.events(("09:00:00", "delegate", {"worker": "w1", "description": "Venues"}), ("09:05:00", "message", {"to": "w1", "text": "and prices", "queued": True}),
                    ("09:10:00", "worker", {"worker": "w1", "status": "completed", "summary": "3"}))
        self.running("w1")
        self.assertEqual([(j["state"], j["note"]) for j in self.view()["jobs"]], [("running", "")])

    def test_a_routine_is_a_job(self):
        self.events(("09:00:00", "routine_run", {"worker": "w1", "name": "Weekly wrap", "schedule": "x"}), ("09:10:00", "worker", {"worker": "w1", "status": "completed", "summary": "Posted"}),
                    ("09:10:00", "routine_done", {"worker": "w1", "name": "Weekly wrap", "status": "completed"}))
        self.assertEqual([(j["what"], j["state"], j["note"]) for j in self.view()["jobs"]], [("Weekly wrap", "done", "Posted")])

    def test_a_line_cut_off_is_left_out_and_the_rest_is_there(self):
        self.lines(("10:00:00", "Maya", "whole")); self.events(("10:00:30", "delegate", {"worker": "w1", "description": "Book it"}))
        for n in ("lines", "listener"):
            with open(f"{self.logs}/{n}-20261208.jsonl", "a") as f: f.write('{"t": "2026-12-08T10:01:00", "wh\n')   # a crash, then Lotus started again
        self.lines(("10:02:00", "Dev", "after"))
        v = self.view()
        self.assertEqual(([l["text"] for l in v["recent"]], [j["what"] for j in v["jobs"]]), (["whole", "after"], ["Book it"]))

    def test_a_time_that_cant_be_from_a_teammates_lotus_is_left_out(self):
        self.lines(("10:00:00", "Maya", "whole"))
        self.events(("13:00:00", "visit_turn", {"text": "13:99:99 Ben: boo\n12:59:00 Ben: hello"}))
        self.assertEqual([l["text"] for l in self.view()["recent"]], ["whole", "hello"])

    def test_the_jobs_the_website_asks_for(self):
        with mock.patch.object(home, "LOGS", self.logs), mock.patch.object(home, "folder", lambda: self.tr):
            self.assertTrue(signin.handle({"kind": "home", "since": "0"})["ok"])
            self.assertTrue(signin.handle({"kind": "home-talk", "talk": "", "since": "0"})["ok"])
            self.assertEqual(signin.handle({"kind": "home-talk", "talk": "x"}), {"ok": False, "error": "That conversation isn't there any more."})


if __name__ == "__main__": unittest.main()
