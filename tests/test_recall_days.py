"""recall across days (search_today.py): saved transcripts from every earlier day beside today's logs, ranked by match and
age, each passage under its date and title; the Supabase store's office conversations; and what stays out (muted lines,
personal conversations, Fireflies meetings, older logs). Timed on a synthetic year of transcripts.

    .venv/bin/python -m unittest discover -s tests -p test_recall_days.py
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import datetime, json, os, random, sys, tempfile, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import search_today as recall, store

NOW = datetime.datetime(2026, 12, 3, 15, 0)


def write(folder, start, title, lines, summary=None, call=""):
    """A transcript file as store.py writes it: lines are (seconds after the start, who, text). `call`: the end of a call's id."""
    t0 = start.astimezone()
    meeting = {"title": title, "started_at": t0.isoformat(), "duration_sec": (lines[-1][0] if lines else 0) + 10,
               "participants": sorted({w for _, w, _ in lines}), "source_id": f"{start:%Y%m%d-%H%M%S}{call}", "summary_overview": summary}
    utts = [{"start_ms": s * 1000, "speaker_name": w, "text": x} for s, w, x in lines]
    d = os.path.join(folder, f"{start:%Y-%m}")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, f"{start:%Y%m%d-%H%M%S}{call}.md"), "w") as f: f.write(store.markdown(meeting, utts))


MID = "5f0c6a2e-1b7d-4c1e-9a53-2d6e8f1b0c47"
FILLER = ["Did anyone see the game last night", "I'll grab coffee after this", "The printer is jammed again",
          "Can you share your screen", "Let's pick this up tomorrow", "Sounds good to me", "I sent the deck over",
          "Who's handling the onboarding call", "The wifi keeps dropping", "We should hire another engineer"]


class Days(unittest.TestCase):
    def setUp(self):
        self.logs, self.tr = tempfile.mkdtemp(), tempfile.mkdtemp()
        with open(f"{self.logs}/lines-20261203.jsonl", "w") as f:
            for t, who, text in [("10:00:00", "Maya", "the price of lunch went up again"), ("10:00:10", "Theo", "sandwiches are fine")]:
                f.write(json.dumps({"t": f"2026-12-03T{t}", "who": who, "text": text}) + "\n")
            f.write(json.dumps({"t": "2026-12-03T11:00:00", "who": "Maya", "text": "zebra pricing is secret", "muted": True}) + "\n")
        with open(f"{self.logs}/lines-20261120.jsonl", "w") as f:   # an old day's log: a personal chat, never saved
            f.write(json.dumps({"t": "2026-11-20T09:00:00", "who": "Theo", "text": "my divorce lawyer called about pricing"}) + "\n")
        write(self.tr, datetime.datetime(2026, 11, 26, 14, 5), "Pricing review",
              [(i * 20, "Theo", FILLER[i % len(FILLER)]) for i in range(10)]
              + [(220, "Maya", "So for pricing, we decided on 70 a month per desk, annual billing only."),
                 (240, "Theo", "And early customers keep the 35 rate through March.")]
              + [(260 + i * 20, "Theo", FILLER[i % len(FILLER)]) for i in range(10)],
              summary="Settled desk pricing: 70 a month per desk, early customers at 35 until March.")
        write(self.tr, datetime.datetime(2026, 7, 2, 10, 0), "Pricing brainstorm",
              [(0, "Maya", "We could think about pricing per seat or per room someday"), (20, "Theo", "no decision yet")])
        write(self.tr, datetime.datetime(2026, 1, 8, 9, 0), "Supplier call",
              [(0, "Theo", "Northwind quoted the standing desks at 120 dollars each"), (20, "Maya", "order ten")])
        write(self.tr, datetime.datetime(2026, 11, 30, 23, 58), "Late night",
              [(0, "Maya", "the kettle is on"), (150, "Theo", "the yak shaving finished after midnight"), (180, "Maya", "bed")])

    def search(self, q, transcripts=None):
        return recall.search(q, now=NOW, logs=self.logs, transcripts=transcripts or self.tr, use_store=False)

    def test_what_we_decided_about_pricing_last_week(self):
        t = time.time()
        out = self.search("what did we decide about pricing last week?")
        self.assertLess(time.time() - t, 0.5)
        top = out.split("--- ")[1]
        self.assertTrue(top.startswith('2026-11-26 14:0') and '"Pricing review"' in top, top)
        self.assertIn("we decided on 70 a month per desk", top)
        self.assertIn("Theo: And early customers keep the 35 rate", top)   # the lines around it

    def test_a_topic_only_from_eleven_months_ago_is_found(self):
        out = self.search("standing desk quote")
        self.assertIn('2026-01-08 09:00, "Supplier call"', out)
        self.assertIn("120 dollars", out)

    def test_a_title_is_searched_too(self):
        self.assertIn('"Supplier call"', self.search("supplier"))

    def test_word_forms_across_days(self):
        self.assertIn("we decided on 70", self.search("decide price"))

    def test_today_is_still_searched_and_labelled(self):
        self.assertIn(", today ---\n10:00:00 Maya: the price of lunch", self.search("lunch price"))

    def test_a_passage_stays_inside_its_conversation(self):
        out = self.search("yak shaving")
        top = out.split("--- ")[1]
        self.assertIn('"Late night"', top)
        self.assertIn("00:00:30 Theo: the yak shaving", top)   # dated the next day: it ran past midnight
        self.assertTrue(top.startswith("2026-11-30 23:58"), top)
        self.assertNotIn("Pricing", top)

    def test_muted_personal_and_old_logs_stay_out(self):
        self.assertIn("Nothing heard today", self.search("zebra"))
        self.assertNotIn("divorce", self.search("lawyer divorce pricing"))

    def test_a_conversation_from_today_is_not_shown_twice(self):
        write(self.tr, datetime.datetime(2026, 12, 3, 10, 0), "Lunch", [(0, "Maya", "the price of lunch went up again")])
        self.assertEqual(self.search("lunch price").count("price of lunch"), 1)

    def test_a_call_is_found_as_soon_as_it_is_saved(self):
        """"What did I ask you on the call?", asked just after it. A call's lines are in no
        room log, so its transcript is the only place they are."""
        write(self.tr, datetime.datetime(2026, 12, 3, 14, 40), "Quick check", [(0, "Maya", "Lotus, what paint did we order for the shelves"),
              (9, "Lotus", "Two tins of green.")], summary="Maya tried Lotus.", call="-d5e9afcc")
        out = self.search("paint shelves")
        self.assertIn('--- 2026-12-03 14:40, "Quick check" (a call) ---', out)
        self.assertEqual(out.count("what paint did we order for the shelves"), 1)
        self.assertIn("what paint did we order", self.search("What did I ask you on the call?"))   # whatever its title

    def test_a_call_is_found_by_the_word_call_though_nobody_said_it(self):
        write(self.tr, datetime.datetime(2026, 12, 3, 14, 40), "Budget review", [(0, "Maya", "the walrus is approved")], summary="They approved it.", call="-d5e9afcc")
        self.assertIn('"Budget review" (a call)', self.search("call"))

    def test_a_call_that_began_before_the_last_24_hours_is_found_whole(self):
        write(self.tr, datetime.datetime(2026, 12, 2, 14, 50), "Long one", [(0, "Maya", "the walrus budget"), (1200, "Theo", "the walrus is approved")], call="-d5e9afcc")
        out = self.search("walrus")
        self.assertIn("walrus budget", out); self.assertIn("walrus is approved", out)

    def test_no_transcripts_folder_is_today_only(self):
        out = self.search("pricing", os.path.join(self.tr, "nope"))
        self.assertNotIn("Pricing review", out)


class Store(unittest.TestCase):
    """The Supabase store: Postgres's full-text search finds the lines, then one request fetches their neighbours."""
    def setUp(self):
        self.logs = tempfile.mkdtemp()
        self.asked = []
        m = {"id": MID, "title": "Pricing review", "started_at": "2026-11-26T22:05:00+00:00"}
        lines = [{"meeting_id": MID, "position": p, "speaker_name": "Maya" if p % 2 else "Theo", "start_ms": p * 20000,
                  "text": FILLER[p % len(FILLER)]} for p in range(20)]
        lines[11]["text"] = "So for pricing, we decided on 70 a month per desk."

        def call(method, path, body=None, prefer=None, timeout=30):
            self.asked.append((method, path, timeout))
            if path.startswith("meetings?"): return [m]
            if "text_tsv=fts" in path: return [lines[11]]
            return [l for l in lines if 8 <= l["position"] < 16]
        self.call = call

    def test_finds_and_shows_the_lines_around(self):
        with mock.patch.object(store, "call", self.call):
            out = recall.search("what did we decide about pricing; 'drop table", now=NOW, logs=self.logs, transcripts="", use_store=True)
        self.assertIn('"Pricing review"', out)
        self.assertIn("we decided on 70", out)
        self.assertIn(FILLER[8 % len(FILLER)], out)   # a neighbour fetched for the passage
        (m1, convs, t1), (m2, lines, t2) = self.asked[:2]
        self.assertEqual((m1, t1, m2, t2), ("GET", recall.STORE_TIMEOUT, "GET", recall.STORE_TIMEOUT))
        self.assertIn("source=in.(office,call)", convs)   # Lotus's own conversations, not Fireflies
        self.assertIn("order=started_at.desc", convs)
        self.assertIn("fts(english).decide%7Cpricing%7Cdrop%7Ctable", convs)   # words only: no quote or semicolon gets in
        self.assertIn(f"meeting_id=in.({MID})", lines)

    def test_todays_calls_are_asked_for_and_shown(self):
        m = {"id": MID, "title": "Quick check", "source": "call", "started_at": "2026-12-03T14:40:00" + NOW.astimezone().isoformat()[-6:]}
        u = {"meeting_id": MID, "position": 0, "speaker_name": "Maya", "start_ms": 0, "text": "the walrus budget"}
        for source, found in (("call", True), ("office", False)):   # a room's is in today's logs
            asked = []
            def call(method, path, body=None, prefer=None, timeout=30): asked.append(path); return [{**m, "source": source}] if path.startswith("meetings?") else [u]
            with self.subTest(source), mock.patch.object(store, "call", call):
                out = recall.search("walrus", now=NOW, logs=self.logs, transcripts="", use_store=True)
                self.assertEqual("the walrus budget" in out, found, out)
                self.assertIn("or=(source.eq.call,started_at.lt.", asked[0])

    def test_a_meeting_without_a_start_is_left_out(self):
        bad = lambda method, path, body=None, prefer=None, timeout=30: [{"id": MID, "title": "x", "started_at": None}]
        with mock.patch.object(store, "call", bad):
            self.assertEqual(recall.from_store(["pricing"], "2026-12-02T15:00:00"), ([], 0))

    def test_a_store_that_doesnt_answer_still_leaves_today(self):
        with open(f"{self.logs}/lines-20261203.jsonl", "w") as f:
            f.write(json.dumps({"t": "2026-12-03T10:00:00", "who": "Maya", "text": "pricing for lunch"}) + "\n")
        with mock.patch.object(store, "call", side_effect=TimeoutError()):
            out = recall.search("pricing", now=NOW, logs=self.logs, transcripts="", use_store=True)
        self.assertIn("pricing for lunch", out)
        self.assertIn("transcript store didn't answer", out)

    def test_only_when_set_up(self):
        with mock.patch.dict(os.environ, {"TRANSCRIPTS_SUPABASE_URL": "", "TRANSCRIPTS_SUPABASE_KEY": ""}):
            self.assertFalse(recall.store_ready())
        with mock.patch.dict(os.environ, {"TRANSCRIPTS_SUPABASE_URL": "https://x.supabase.co", "TRANSCRIPTS_SUPABASE_KEY": "k"}):
            with mock.patch.object(store, "FILES", True): self.assertFalse(recall.store_ready())
            with mock.patch.object(store, "FILES", False): self.assertTrue(recall.store_ready())


def synthetic_year(folder, days=365, convs=8, lines=340):
    """About 2,700 lines a day (the busiest office day, docs/architecture.md), as 8 conversations a day."""
    rnd = random.Random(7)
    vocab = ("customer board firmware roadmap hiring deck invoice launch partner demo budget meeting email calendar "
             "speaker voice office room design sprint release bug ticket travel lunch coffee review contract").split()
    for d in range(1, days + 1):
        day = NOW - datetime.timedelta(days=d)
        for c in range(convs):
            ls = [(i * 15, rnd.choice(["Maya", "Theo", "Ana", "Unknown"]),
                   " ".join(rnd.choice(vocab) for _ in range(rnd.randint(6, 16)))) for i in range(lines)]
            write(folder, day.replace(hour=8 + c, minute=0, second=0), f"Conversation {c}", ls, summary="A day at the office.")


class Year(unittest.TestCase):
    def test_a_year_of_transcripts_well_under_a_second(self):
        tr, logs = tempfile.mkdtemp(), tempfile.mkdtemp()
        synthetic_year(tr)
        write(tr, datetime.datetime(2026, 11, 26, 14, 5), "Pricing review",
              [(0, "Maya", "So for pricing, we decided on 70 a month per desk.")])
        times = {}
        for q in ["what did we decide about pricing last week?", "firmware release bug", "customer"]:
            t = time.time(); out = recall.search(q, now=NOW, logs=logs, transcripts=tr, use_store=False)
            times[q] = time.time() - t
            if "pricing" in q: self.assertIn('"Pricing review"', out.split("--- ")[1])
        print(f"\n         (a synthetic year, {365 * 8} transcripts: " + ", ".join(f"{q!r} {s * 1000:.0f} ms" for q, s in times.items()) + ")")
        self.assertLess(times["what did we decide about pricing last week?"], 1.0)


if __name__ == "__main__":
    unittest.main()
