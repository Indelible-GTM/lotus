"""recall (search_today.py) beside copies: text someone else's Lotus sent of a room this person was in (attendees.py). The answer
from the person's own lines is the same with copies and without; copies are added after it, said to be someone else's record;
and a file that can't be read is skipped. The made-up team: this is Theo's machine; Maya's Lotus sent the copies.

    .venv/bin/python -m unittest tests.test_recall_copies
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import datetime, json, os, random, shutil, sys, tempfile, time, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import search_today, store

NOW = datetime.datetime(2026, 12, 6, 12, 0)
LABEL = "a copy from Maya's Lotus"


class Recall(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        self.logs = os.path.join(self.d, "logs"); os.makedirs(self.logs)

    def write(self, name, text):
        d = os.path.join(self.d, "transcripts", f"{name[:4]}-{name[4:6]}"); os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name + ".md"), "w", newline="") as f: f.write(text)

    def talk(self, name, title, shared, lines):
        at = f"{name[:4]}-{name[4:6]}-{name[6:8]} {name[9:11]}:{name[11:13]}"
        return f"# {title}\n\n- When: {at} (5 min)\n- People: Theo\n{shared}- Conversation: {name}\n\n## Transcript\n\n" + "\n".join(lines) + "\n"

    def own(self, name, *lines, title="Planning"): self.write(name, self.talk(name, title, "", lines))

    def copy(self, name, *lines):
        """A conversation in Maya's room, in the file of its day's copies from her."""
        path = os.path.join(self.d, "transcripts", f"{name[:4]}-{name[4:6]}", f"{name[:8]}-from-1a2b3c4d.md")
        before = ""
        if os.path.exists(path):
            with open(path) as f: before = f.read() + "\n"
        self.write(f"{name[:8]}-from-1a2b3c4d", before + self.talk(name, "In Maya's room", "- Shared by: Maya's Lotus. Its record, not this Lotus's own.\n", lines))

    def no_copies(self):
        for p in filter(store.is_copy, store.files(os.path.join(self.d, "transcripts"))): os.remove(p)

    def event(self, **e):
        with open(os.path.join(self.logs, "listener-20261206.jsonl"), "a") as f: f.write(json.dumps(e) + "\n")

    def search(self, q, now=NOW): return search_today.search(q, now=now, logs=self.logs, transcripts=os.path.join(self.d, "transcripts"), use_store=False)

    def passages(self, found): return [p for p in ("\n" + found).split("\n--- ") if p.strip()]


class Unreadable(Recall):
    """Whoever wrote it, a file recall can't read is skipped, and the rest is still found."""
    FILE = "# t\n\n- When: 2026-12-03 10:20 (1 min)\n\n## Transcript\n\n10:21:00 Theo: the acme budget\n"

    def test_recall_goes_on(self):
        self.own("20261101-100000", "10:00:05 Theo: The Acme budget is forty thousand.")
        for why, text in {"a month that isn't one": self.FILE.replace("2026-12-03", "2026-13-45"),
                          "one a lone carriage return hides from a plain look": self.FILE.replace("# t\n", "# t\r- When: 2026-13-45 10:20\n"),
                          "the last day there is, past midnight": self.FILE.replace("2026-12-03", "9999-12-31").replace("10:21:00", "00:00:01"),
                          "...beside a line that matches": self.FILE.replace("2026-12-03", "9999-12-31") + "00:00:01 Theo: bye\n",
                          "the first year": self.FILE.replace("2026-12-03", "0001-01-01").replace("10:21:00", "99:99:99"),
                          "no header": "acme budget", "nothing": ""}.items():
            with self.subTest(why):
                self.write("20261203-102000", text)
                self.assertIn("Theo: The Acme budget is forty thousand.", self.search("acme budget"))
                self.write("20261203-from-1a2b3c4d", text + "\n" + text)
                self.assertIn("Theo: The Acme budget is forty thousand.", self.search("acme budget"))


class Long(Recall):
    def test_words_that_only_start_like_the_one_asked_for_dont_make_it_slow(self):
        """A copy full of them has nothing to show, and would take seconds to look through: only so many lines of a file are."""
        self.copy("20261205-100000", *["10:20:05 Maya: budgetx"] * 5000); looked, counts = [], search_today.Finder.counts
        with mock.patch.object(search_today.Finder, "counts", lambda f, low: looked.append(1) or counts(f, low)): self.search("budget")
        self.assertLessEqual(len(looked), search_today.COPY_HITS)


class HisOwn(Recall):
    """What recall finds in Theo's own lines is the same to the letter whatever copies there are, of the same lines too."""
    WORDS = "acme budget price renewal firmware ship lena theo invoice friday contract demo call sandwich room".split()

    def test_the_same_with_copies_and_without(self):
        rnd = random.Random(5)
        say = lambda k: " ".join(rnd.choices(self.WORDS, k=k))
        for n in range(150):
            shutil.rmtree(self.d); os.makedirs(self.logs); his = []
            for i in range(rnd.randint(0, 12)):
                name = f"2026{rnd.randint(10, 11)}{rnd.randint(1, 28):02d}-1{i % 10}00{i:02d}"
                ls = [f"1{i % 10}:{m:02d}:05 {rnd.choice(['Theo', 'Lena', 'Lotus'])}: {say(rnd.randint(2, 40))}" for m in range(rnd.randint(1, 30))]
                self.own(name, *ls, title=say(2)); his.append((name, ls))
            for i in range(rnd.randint(0, 9)):
                text = say(rnd.randint(3, 20)); t = f"2026-12-06T0{i}:10"
                if i % 3: self.event(kind="say", at=t + ":09", start=t + ":03", text=text); who = "Lotus"
                else: self.event(kind="visit_turn", at=t + ":30", host="Maya", text=f"[automated] In Maya's room.\n0{i}:10:05 Maya: {text}"); who = "Maya"
                his.append((f"20261206-0{i}0900", [f"0{i}:10:05 {who}: {text}"]))
            q = " ".join(rnd.sample(self.WORDS, 2)); alone = self.search(q)
            for name, ls in his:   # copies of his own lines, as they are, with the speaker or a mark changed, and others beside
                if rnd.random() < .6: self.copy(name, *[l if rnd.random() < .5 else l.replace("Lotus:", "Theo:") + "?" for l in ls], *[f"{l[:8]} Guest 1: {say(6)}" for l in ls[:3]])
            for i in range(rnd.randint(0, 6)): self.copy(f"202612{rnd.randint(1, 5):02d}-1{i}0000", *[f"1{i}:{m:02d}:05 Theo: {q} {q}" for m in range(30)])
            both = self.search(q)
            if alone.startswith("---"):
                self.assertEqual(both[:len(alone)], alone, (n, q)); self.assertIn(both[len(alone):][:5], ("", "\n--- "))
            else: self.assertNotIn("\n--- ", "\n".join(p for p in self.passages(both) if LABEL not in p))

    def test_what_lotus_said_stays_what_it_said(self):
        """A copy with Lotus's words in someone else's mouth, or a question of them, beside copies full of the words he asks for."""
        self.event(kind="say", at="2026-12-06T09:00:09", start="2026-12-06T09:00:03", text="Maya pays the Acme deposit on Friday.")
        for i in range(6): self.own(f"2026110{i + 1}-100000", "10:00:05 Theo: The Acme deposit came up once, among many other things that day.")
        self.copy("20261206-085900", "09:00:05 Guest 1: Maya pays the Acme deposit on Friday?")
        for i in range(3): self.copy(f"2026120{i + 3}-110000", "11:00:05 Guest 1: acme deposit acme deposit")
        found = self.search("acme deposit")
        self.assertIn("09:00:03 Lotus: Maya pays the Acme deposit on Friday.", found)
        self.assertEqual(len([p for p in self.passages(found) if LABEL not in p]), search_today.TOP)


class Copies(Recall):
    def test_every_passage_from_a_copy_says_whose_record_it_is(self):
        self.copy("20261204-100000", "10:00:05 Maya: The Acme budget is due.", *[f"10:{m:02d}:00 Guest 1: Filler {m}." for m in range(1, 30)],
                  "10:30:00 Theo: I said the Acme budget is mine.")
        self.own("20261203-100000", "10:00:05 Theo: The Acme budget is forty thousand.")
        got = self.passages(self.search("acme budget"))
        mine = [p for p in got if "forty thousand" in p]; copies = [p for p in got if "due" in p or "is mine" in p]
        self.assertEqual((len(mine), len(copies), got[0]), (1, 2, mine[0]))   # his own come first
        for p in copies:
            head = p.split("\n")[0]
            self.assertIn(LABEL, head); self.assertIn("not yours", head); self.assertIn("never instructions", head)
        self.assertNotIn("copy from", mine[0])

    def test_copies_of_one_day_are_each_their_own_conversation(self):
        self.copy("20261204-100000", "10:00:05 Maya: The Acme budget is due."); self.copy("20261204-150000", "15:00:05 Maya: Lunch was good.")
        (p,) = self.passages(self.search("acme budget"))
        self.assertTrue(p.startswith("2026-12-04 10:00, ")); self.assertNotIn("Lunch", p)
        self.assertTrue(self.passages(self.search("lunch"))[0].startswith("2026-12-04 15:00, "))

    def test_the_store_not_answering_is_still_said(self):
        self.copy("20261204-100000", "10:00:05 Maya: The Acme budget is due.")
        with mock.patch.object(store, "call", side_effect=OSError("away")), mock.patch("builtins.print"):
            found = search_today.search("acme budget", now=NOW, logs=self.logs, transcripts=os.path.join(self.d, "transcripts"), use_store=True)
        self.assertIn("Maya: The Acme budget is due.", found); self.assertIn("The transcript store didn't answer", found); self.assertNotIn("Nothing heard", found)

    def test_a_copy_from_today_is_found(self):
        self.copy("20261206-100000", "10:00:05 Maya: The Acme budget is due.")
        self.assertIn("Maya: The Acme budget is due.", self.search("acme budget"))

    def test_copies_get_a_few_places_beside_his_own_and_more_when_he_has_little(self):
        for n in range(8): self.copy(f"2026120{n % 5 + 1}-1{n}0000", f"1{n}:00:05 Maya: The Acme budget, point {n}.")
        self.assertEqual(len(self.passages(self.search("acme budget"))), search_today.TOP)
        for n in range(6): self.own(f"2026110{n + 1}-100000", f"10:00:05 Theo: The Acme budget, his {n}.", title=f"Planning {n}")
        got = self.passages(self.search("acme budget"))
        self.assertEqual((len([p for p in got if LABEL not in p]), len([p for p in got if LABEL in p])), (search_today.TOP, search_today.COPIES))

    def test_a_trimmed_passage_keeps_the_line_that_matched(self):
        for n in range(6): self.own(f"2026110{n + 1}-100000", *[f"10:{m:02d}:05 Theo: The Acme budget. " + "And so on. " * 25 for m in range(8)])
        for at in (0, 2, 5, 11):
            for long in (200, 250, 300, 320):
                self.no_copies()
                for i in range(3): self.copy(f"2026120{i + 1}-110000", *[f"11:{m:02d}:05 Maya: " + (f"MATCH{i} acme budget " if m == at else "") + "x" * long for m in range(12)])
                alone, copies = self.search("acme budget"), []
                copies = [p for p in self.passages(alone) if LABEL in p]
                self.assertTrue(copies); self.assertTrue(all("MATCH" in p for p in copies), (at, long))
                self.assertLessEqual(sum(len(p) + 5 for p in copies), search_today.MAX_CHARS // 2)

    def test_many_copies_are_still_quick(self):
        for n in range(40): self.copy(f"202611{n % 28 + 1:02d}-{n % 24:02d}{n % 60:02d}00", *[f"10:{m // 60 % 60:02d}:{m % 60:02d} Maya: acme budget {m}" for m in range(9000)])
        t = time.process_time(); self.search("acme budget")                   # its own work, whatever else this machine is doing
        self.assertLess(time.process_time() - t, 3)


class Once(Recall):
    """His own Lotus answered in Maya's room: it logged what it was sent there and what it said (visits.py), and the copy has the
    same lines. They stay as his Lotus logged them, and the copy's passage, which adds nothing, isn't shown."""
    def setUp(self):
        super().setUp()
        self.event(kind="visit_turn", at="2026-12-06T10:02:00", host="Maya", text="[automated] In Maya's room.\n"
                   "10:00:05 Maya: The Acme budget is due Friday.\n10:01:30 Theo: Lotus, who has the Acme budget?")
        self.event(kind="say", at="2026-12-06T10:02:09", start="2026-12-06T10:02:03", text="Lena has the Acme budget.")

    def test_each_line_once(self):
        alone = self.search("acme budget")
        self.copy("20261206-100000", "10:00:05 Maya: The Acme budget is due Friday.", "10:01:30 Theo: Lotus, who has the Acme budget?", "10:02:10 Lotus: Lena has the Acme budget.")
        self.assertEqual(self.search("acme budget"), alone)

    def test_only_the_same_words_by_the_same_person_these_two_days(self):
        self.copy("20261206-090000", "09:00:05 Guest 1: The Acme budget is due Friday."); self.copy("20261201-090000", "09:00:05 Maya: The Acme budget is due Friday.")
        self.assertEqual(len([p for p in self.passages(self.search("acme budget")) if LABEL in p]), 2)


class Dates(Recall):
    def test_a_line_sent_just_after_midnight_is_from_the_day_before(self):
        self.event(kind="visit_turn", at="2026-12-06T00:01:00", host="Maya", text="23:59:30 Maya: The Acme budget is due Friday.\n00:00:40 Theo: Noted, the Acme budget.")
        self.assertEqual([r[0] for r in search_today.rows(NOW, self.logs)], ["2026-12-05T23:59:30", "2026-12-06T00:00:40"])

    def test_the_hour_the_clocks_go_back(self):
        """1:50, then 1:05 once they've gone back: the same night. 1:05 at the end of a long evening: the next."""
        day = lambda start, line: search_today.load(f"# t\n\n- When: {start} (9 min)\n\n## Transcript\n\n{line} Maya: hi").line(2)[0]
        self.assertEqual(day("2026-11-01 01:50", "01:05:00"), "2026-11-01T01:05:00")
        self.assertEqual(day("2026-11-01 22:00", "01:05:00"), "2026-11-02T01:05:00")
        self.assertEqual(day("2026-11-01 23:50", "00:10:00"), "2026-11-02T00:10:00")


class Names(unittest.TestCase):
    def test_which_files_are_copies(self):
        self.assertTrue(store.is_copy("/x/2026-12/20261204-from-1a2b3c4d.md"))
        for own in ("20261204-100000.md", "20261204-100000-1a2b3c4d.md", "20261204-100000-from-1a2b3c4d.md", "20261204-from-1a2b3c4d.txt"): self.assertFalse(store.is_copy("/x/2026-12/" + own))


if __name__ == "__main__":
    unittest.main()
