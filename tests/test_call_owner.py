"""In a call, a hosted Lotus knows whose it is and what time it is for them, even when its machine
was set up before the person had typed their name, and though Codex tells the model the computer's zone (UTC).

    .venv/bin/python -m unittest discover -s tests -p test_call_owner.py
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import datetime, json, os, sys, tempfile, time, unittest, zoneinfo
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("LOTUS_CALL_KEY", "test-call-key")
import call, calls, listener, service, team, wizard

MAYA = {"id": "p-maya", "name": "Maya Chen", "email": "maya@acme.com"}
PLACEHOLDER = {"company": "Me's Lotus", "folder_name": "Me's Lotus's folder", "people": [{"name": "Me", "partner": True}], "admin": "Me"}


class Machine(unittest.TestCase):
    """A hosted machine's data folder, as cloud/setup.py made it before its person had a name."""
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.ws = os.path.join(self.d, "workspace"); os.makedirs(self.ws)
        self.team = os.path.join(self.d, "team.json")
        for p in (mock.patch.object(wizard, "DATA", self.d), mock.patch.object(service, "DEVICE", os.path.join(self.d, "device.json")),
                  mock.patch.object(wizard, "read_env", lambda *a: {"LOTUS_TEAM": self.team})):
            p.start(); self.addCleanup(p.stop)
        self.put(self.team, json.dumps({**PLACEHOLDER, "folder": self.ws, "vocabulary": "Globex.", "browser_account": "x@acme.com"}))
        self.put(self.md, "# Me's Lotus\n\nMe's Lotus is what I call it.\n\n## People\n\n- Me\n- Mei\n")
        self.put(self.people, json.dumps([{"name": "Me", "role": "founder"}, {"name": "Theo"}]))

    md = property(lambda self: os.path.join(self.ws, "CLAUDE.md"))
    people = property(lambda self: os.path.join(self.ws, "people.json"))
    def put(self, p, text):
        with open(p, "w") as f: f.write(text)
    def get(self, p):
        with open(p) as f: return f.read()


class Name(Machine):
    def test_the_placeholder_becomes_their_name_and_nothing_else_changes(self):
        self.assertTrue(wizard.name_owner("Maya Chen"))
        t = json.loads(self.get(self.team))
        self.assertEqual(t, {"company": "Maya's Lotus", "folder_name": "Maya's Lotus's folder", "people": [{"name": "Maya", "partner": True}], "admin": "Maya",
                             "folder": self.ws, "vocabulary": "Globex.", "browser_account": "x@acme.com"})
        self.assertEqual(self.get(self.md), "# Maya's Lotus\n\nMe's Lotus is what I call it.\n\n## People\n\n- Maya\n- Mei\n")   # their own words stay
        self.assertEqual(json.loads(self.get(self.people)), [{"name": "Maya", "role": "founder"}, {"name": "Theo"}])
        self.assertFalse(wizard.name_owner("Maya Chen"))

    def test_what_someone_set_themselves_is_left_alone(self):
        mine = {"company": "Acme", "folder_name": "acme", "people": [{"name": "Me", "partner": True}, {"name": "Maya", "email": "maya@acme.com"}], "admin": "Theo"}
        self.put(self.team, json.dumps(mine))
        wizard.name_owner("Maya Chen")
        self.assertEqual(json.loads(self.get(self.team)), {**mine, "people": [{"name": "Maya", "email": "maya@acme.com", "partner": True}]})   # once, with both's
        self.put(self.team, json.dumps({**mine, "people": [{"name": "Theo"}]}))
        self.assertFalse(wizard.name_owner("Maya Chen"))

    def test_no_name_yet_or_no_team_file(self):
        before = self.get(self.team)
        for none in ("", None, "  "): self.assertFalse(wizard.name_owner(none))
        self.assertEqual(self.get(self.team), before)
        os.remove(self.team)
        self.assertFalse(wizard.name_owner("Maya")); self.assertFalse(os.path.exists(self.team))

    def test_a_folder_it_couldnt_read_is_tried_again(self):
        good = self.get(self.people); self.put(self.people, "[{")
        self.assertTrue(wizard.name_owner("Maya")); self.assertEqual(json.loads(self.get(self.team))["admin"], "Maya")   # the name isn't held up by it
        self.put(self.people, good); wizard.name_owner("Maya")
        self.assertEqual(json.loads(self.get(self.people))[0]["name"], "Maya")

    def test_a_folder_without_those_files_is_fine(self):
        os.remove(self.people); os.remove(self.md)
        self.assertTrue(wizard.name_owner("Maya")); self.assertEqual(json.loads(self.get(self.team))["admin"], "Maya")

    def test_notes_that_arent_plain_text_are_left_as_they_are(self):
        with open(self.md, "wb") as f: f.write(b"# Me's Lotus\n\nCaf\xe9\n")
        with mock.patch.object(wizard.keys, "hosted", lambda: True): self.assertTrue(wizard.name_owner("Maya"))
        with open(self.md, "rb") as f: self.assertEqual(f.read(), b"# Me's Lotus\n\nCaf\xe9\n")

    def sync(self, person):
        def lotus_id(method, path, *a, **k): return (200, json.dumps({"person": person}).encode()) if path == "/device" else (204, b"")
        import improve
        with mock.patch.object(service, "lotus_id", lotus_id), mock.patch.object(improve, "set_consent"), \
             mock.patch.object(service, "SPK", self.d), mock.patch.object(service, "VOICEPRINTS", os.path.join(self.d, "v.npz")), \
             mock.patch.object(service, "DATA", self.d): service.sync()

    def test_a_name_given_after_the_machine_was_made_arrives_with_the_next_sync(self):
        service.save_device("tok", {"id": "d1"}, {**MAYA, "name": ""}, "2026-12-08T10:00:00")
        self.sync({**MAYA, "name": ""})
        self.assertEqual(json.loads(self.get(self.team))["admin"], "Me")
        self.sync(MAYA)
        dev = wizard.device()
        self.assertEqual((dev["person"]["name"], dev["token"], dev["device"], dev["paired_at"]), ("Maya Chen", "tok", {"id": "d1"}, "2026-12-08T10:00:00"))
        self.assertEqual(json.loads(self.get(self.team))["admin"], "Maya")

    def test_every_boot_corrects_a_machine_made_before_this(self):
        try: from cloud import setup
        except ImportError: self.skipTest("cloud/ isn't in the public copy")
        token = os.path.join(self.d, "token"); self.put(token, "tok")
        with mock.patch.object(setup, "TOKEN", token), mock.patch.object(setup, "whoami", lambda *a: {"device": {"id": "d1"}, "person": MAYA}), \
             mock.patch.object(setup, "shared_keys", lambda w: {}), mock.patch.object(setup, "call_settings", lambda *a: {}), \
             mock.patch.object(wizard, "write_env", lambda *a: None): setup.main(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.assertEqual(json.loads(self.get(self.team))["company"], "Maya's Lotus")


class InTheCall(unittest.TestCase):
    def setUp(self): call.ZONE.clear(); self.addCleanup(call.ZONE.clear)

    def said(self, person=MAYA, zone=None, hosted=True, look=None):
        with mock.patch.object(calls, "via_id", lambda: hosted), mock.patch.object(listener.wizard, "device", lambda: {"token": "t", "person": person}), \
             mock.patch.object(listener, "people", lambda path=None: []), mock.patch.object(team, "T", PLACEHOLDER if hosted else team.T), \
             mock.patch.object(calls, "their_zone", look or (lambda kb, now: zone)):
            return call.call_instructions(tempfile.mkdtemp(), call.CODEX_ADDENDUM)

    def test_it_is_its_owners_lotus_and_can_reach_their_accounts(self):
        s = self.said()
        self.assertIn("You are Maya's assistant", s)
        self.assertIn("You work out of Maya's folder", s)
        self.assertIn("Maya's own calendar", s)
        for wrong in ("Me's", "partners are Me", "Acme's assistant", "{{"): self.assertNotIn(wrong, s)

    def test_without_a_name_it_still_isnt_someone_called_me(self):
        s = self.said({"id": "p-maya", "name": "", "email": "maya@acme.com"})
        self.assertNotIn("Me's", s); self.assertNotIn("You are Me", s); self.assertNotIn("Me is", s)

    def test_a_teams_own_lotus_is_the_teams(self):
        s = self.said(hosted=False)
        self.assertIn("You are Acme's assistant", s); self.assertIn("The partners are Maya, Theo and Lena", s)

    def test_times_are_the_owners_not_the_computers(self):
        self.assertIn("America/New_York", self.said(zone=zoneinfo.ZoneInfo("America/New_York")))
        la, ny = zoneinfo.ZoneInfo("America/Los_Angeles"), zoneinfo.ZoneInfo("America/New_York")
        now = datetime.datetime(2026, 12, 8, 22, 5, tzinfo=la)
        s = call.clock_rule("Maya", ny, now)
        self.assertIn("Wednesday, December 9, 2026, 1:05 AM", s)   # their day, not the machine's
        self.assertIn("3 hours behind", s)
        same = call.clock_rule("Maya", la, now)
        self.assertIn("Tuesday, December 8, 2026, 10:05 PM", same); self.assertNotIn("behind", same); self.assertIn("UTC", same)

    def test_a_zone_nobody_gave_isnt_stated_as_theirs(self):
        s = self.said()
        self.assertIn("You don't know Maya's time zone", s); self.assertNotIn("Maya is on", s)
        self.assertIn("The team is on", self.said(hosted=False))   # its own computer's is theirs

    def test_a_slow_calendar_doesnt_keep_the_call_waiting_and_the_next_one_knows(self):
        ny = zoneinfo.ZoneInfo("America/New_York")
        def slow(kb, now): time.sleep(0.4); return ny
        with mock.patch.object(call, "ZONE_S", 0.05):
            t = time.time(); s = self.said(look=slow); self.assertLess(time.time() - t, 0.35); self.assertIn("You don't know", s)
            end = time.time() + 5
            while not call.ZONE and time.time() < end: time.sleep(0.02)
            self.assertIn("America/New_York", self.said(look=lambda kb, now: None))

    def test_a_corrected_team_file_is_read_without_a_restart(self):
        """call.py runs from the machine's first boot, before the person has typed their name."""
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f: json.dump(PLACEHOLDER, f)
        real = team.FILE
        def back(): os.environ["LOTUS_TEAM"] = team.FILE = real; call.renew_team()
        self.addCleanup(back)
        os.environ["LOTUS_TEAM"] = team.FILE = f.name; call.renew_team()
        self.assertIn("Me's Lotus", call.PAGE); self.assertEqual(team.NAMES, ["Me"])
        with open(f.name, "w") as g: json.dump({**PLACEHOLDER, "company": "Maya's Lotus", "people": [{"name": "Maya"}]}, g)
        os.utime(f.name, (1, 1)); call.renew_team()
        self.assertEqual(team.NAMES, ["Maya"]); self.assertIn("Maya's Lotus", call.PAGE); self.assertNotIn("Me's", call.PAGE)


if __name__ == "__main__":
    unittest.main()
