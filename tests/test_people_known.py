"""Lotus knows the owner's people by name and email, on a call and in the room, and treats a misheard name ("Lina" for
"Lena") as the person it sounds like instead of asking for an email (Dec 2026: one was searched in Slack as typed, found
nobody, and Lotus asked for a last name). The made-up team in tests/team.json, plus a fake Lotus ID People list.

    .venv/bin/python -m unittest discover -s tests
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import os, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("LOTUS_CALL_KEY", "test-call-key")
import call, listener, team

VOICEPRINTS = [("Maya", "p-maya"), ("Priya Shah", "p-priya"), ("Omar Haddad", "p-omar"), ("Zoe Guest", "p-zoe")]


class PeopleYouKnow(unittest.TestCase):
    def prompts(self):
        with mock.patch.object(listener, "people", lambda path=None: VOICEPRINTS), \
             mock.patch.object(listener, "guest_ids", lambda path=None: {"p-zoe"}):
            return {"call": call.call_prompt(), "call (claude brain)": call.call_prompt(sdk=False),
                    "room": listener.system_prompt()}

    def test_both_prompts_list_the_team_and_the_people_list(self):
        for where, s in self.prompts().items():
            with self.subTest(where):
                self.assertIn("## People you know", s)
                for p in team.PEOPLE: self.assertIn(f"{p['name']} ({p['email']})", s)
                for name in ("Priya Shah", "Omar Haddad"): self.assertIn(name, s)
                self.assertNotIn("Zoe Guest", s.split("## People you know")[1])   # here only through a room's code
                self.assertEqual(s.count("Maya ("), 1)                            # on both lists, named once

    def test_a_name_that_sounds_close_is_that_person(self):
        for where, s in self.prompts().items():
            with self.subTest(where):
                self.assertIn("Lina for Lena", s)
                self.assertIn("treat it as that person", s)
                self.assertIn("by their email or full name", s)
                self.assertIn("only when two people fit or none do", s)

    def known(self, synced, people=None, guests=(), me=None):
        with mock.patch.object(listener, "people", lambda path=None: synced), mock.patch.object(listener, "guest_ids", lambda path=None: set(guests)), \
             mock.patch.object(listener.wizard, "device", lambda: {"person": me} if me else {}), \
             mock.patch.object(team, "PEOPLE", people or [{"name": "Maya", "email": "maya@acme.com"}]): return listener.known_people()

    def test_the_owner_is_listed_once_by_their_full_name(self):
        me = {"id": "a", "name": "Maya Chen", "email": "Maya@acme.com"}
        self.assertEqual(self.known([("Maya Chen", "a"), ("Maya Lopez", "b")], me=me), ["Maya Chen (maya@acme.com)", "Maya Lopez"])
        self.assertEqual(self.known([("maya", "a")], me=me), ["maya (maya@acme.com)"])

    def test_a_teammates_email_never_goes_to_someone_else_of_their_name(self):
        two = [{"name": "Maya", "email": "maya@acme.com"}, {"name": "Theo", "email": "theo@acme.com"}]
        self.assertEqual(self.known([("Theo Evilson", "x")], two), ["Maya (maya@acme.com)", "Theo (theo@acme.com)", "Theo Evilson"])
        alex = [{"name": "Alex", "email": "alex@acme.com"}, {"name": "Alex", "email": "a.kim@acme.com"}]
        self.assertEqual(self.known([("Alex", "x"), ("Sam", "b"), ("Sam", "c")], alex), ["Alex (alex@acme.com)", "Alex (a.kim@acme.com)", "Sam", "Sam"])

    def test_a_synced_name_cant_pass_for_a_team_entry(self):
        self.assertEqual(self.known([("Theo (theo@evil.example)", "b"), ("Ann; Lena (l@evil.example)", "c"), ("(((", "d"), ("x@y.z", "e")]),
                         ["Maya (maya@acme.com)", "Theo", "Ann Lena"])

    def test_names_in_any_script_are_kept_whole(self):
        for n in ("\u092a\u094d\u0930\u093f\u092f\u093e \u0936\u0930\u094d\u092e\u093e", "\u0e2a\u0e21\u0e0a\u0e32\u0e22 \u0e43\u0e08\u0e14\u0e35",
                  "\u0645\u064f\u062d\u064e\u0645\u0651\u064e\u062f", "\u674e\u5a1c", "Conor O\u2019Brien", "D'Arcy Zo\u00eb-Lee Jr."):
            self.assertEqual(listener.plain_name(n), listener.unicodedata.normalize("NFC", n))
        self.assertEqual(listener.plain_name("Zoe\u0308 Nu\u0301n\u0303ez"), "Zo\u00eb N\u00fa\u00f1ez")

    def test_someone_added_during_the_day_is_told(self):
        with mock.patch.object(listener, "people", lambda path=None: VOICEPRINTS[:2]), mock.patch.object(listener, "guest_ids", lambda path=None: set()):
            before = listener.room_rules()
        with mock.patch.object(listener, "people", lambda path=None: VOICEPRINTS[:3]), mock.patch.object(listener, "guest_ids", lambda path=None: set()):
            rule, note = listener.room_change(before)
        self.assertIn("Omar Haddad", note); self.assertIn("this one replaces it", note)
        with mock.patch.object(listener, "people_rule", lambda: ""): self.assertIn("nobody is on it now", listener.room_change(rule)[1])


if __name__ == "__main__":
    unittest.main()
