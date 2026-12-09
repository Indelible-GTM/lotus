"""Lotus-decided, hot-swapped compaction and recall: the size it's told, the background compaction starting from the
turn that asked, what happened meanwhile riding into the swapped-in session, and the search. Needs the Lotus venv
(listener imports the Agent SDK); no model or network:

    .venv/bin/python -m unittest tests.test_compact
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, datetime, json, os, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import listener, search_today as recall
SESSION = listener.Session   # the real one: the Swap tests swap in a fake


def session(size=0, tasks=None):
    """A Session with no client: the state the size, compaction and swap notes work with."""
    s = object.__new__(SESSION)
    d = tempfile.mkdtemp()
    s.out, s.events, s.sidfile = os.path.join(d, "listener-20261130.jsonl"), [], os.path.join(d, "sid")
    s.size, s.tasks = size, tasks or {}
    s.event = lambda kind, **kw: s.events.append((kind, kw))
    return s


class Size(unittest.TestCase):
    def test_context_size_is_the_last_call(self):
        u = {"input_tokens": 2, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 5,
             "iterations": [{"input_tokens": 1, "cache_read_input_tokens": 10, "cache_creation_input_tokens": 0},
                            {"input_tokens": 2, "cache_read_input_tokens": 300_000, "cache_creation_input_tokens": 1_000}]}
        self.assertEqual(listener.context_size(u), 301_002)
        self.assertEqual(listener.context_size({"cache_read_input_tokens": 50}), 50)
        self.assertEqual(listener.context_size(None), 0)

    def test_quiet_below_the_note_size(self):
        self.assertEqual(session(listener.SIZE_NOTE - 1).size_note(force=True), "")

    def test_told_once_per_step(self):
        s = session(listener.SIZE_NOTE + 1_000)
        self.assertIn("201k", s.size_note())
        self.assertEqual(s.size_note(), "")
        s.size += listener.SIZE_STEP
        self.assertIn("251k", s.size_note())

    def test_conversation_end_always_says_the_size(self):
        s = session(listener.SIZE_NOTE + 1_000)
        s.size_note()
        self.assertIn("201k", s.size_note(force=True))


class Since(unittest.TestCase):
    def test_kept_only_while_compacting(self):
        s = session()
        s.note_since("Lotus said: hi")
        self.assertIsNone(s.since)
        s.since = []
        s.note_since("Lotus said: hi")
        self.assertTrue(s.since[0].endswith("Lotus said: hi"))

    def test_the_swap_note_carries_what_happened_meanwhile_and_the_workers(self):
        s = session(tasks={"a94163a551d0f4235": "Five longest wiki pages (started 23:11)"})
        note = s.after_compact(since=["20:06:01 You were sent: 20:06:00 Maya: Lotus, are you there?", "20:06:03 Lotus said: Yes."])
        self.assertIn("don't act on it again", note)
        self.assertIn("Lotus, are you there?", note)
        self.assertIn("a94163a551d0f4235: Five longest wiki pages", note)
        self.assertIn("recall", note)

    def test_the_ceiling_says_it_was_automatic(self):
        note = session().after_compact(auto=True)
        self.assertIn("by itself", note)
        self.assertIn("No workers are running", note)

    def test_notes_go_first_and_only_once(self):
        s = session(listener.SIZE_NOTE + 1_000)
        s.compacted, s.since = "[automated] Your session was compacted at 20:05.", None
        sent = []
        async def query(text): sent.append(text)
        s.client, s.speak = type("C", (), {"query": staticmethod(query)})(), type("R", (), {})()
        s.speak.heard_t, s.speak.gate_ms = {}, None
        s.speak.mouth = type("M", (), {"t_audio": None})()
        asyncio.run(s.send("20:06:01 Maya: Lotus, are you there?"))
        lines = sent[0].split("\n")
        self.assertTrue(lines[0].startswith("[automated] Your session was compacted"))
        self.assertIn("201k", lines[1])
        self.assertEqual(lines[2], "20:06:01 Maya: Lotus, are you there?")
        self.assertIsNone(s.compacted)


class Pump(unittest.TestCase):
    """The message pump: the turn that asked starts a background compaction, and Lotus is free again at once."""
    def run_pump(self, s, msgs):
        async def gen():
            for m in msgs: yield m
        s.client = type("C", (), {"receive_messages": staticmethod(gen)})()
        flushed, started = [], []
        async def flush(): flushed.append(1)
        async def compact(sess, keep): started.append(keep)
        s.speak = type("R", (), {"flush": staticmethod(flush), "compact": staticmethod(compact),
                                 "lights": staticmethod(lambda addressed: None)})()
        s.sid, s.ours, s.t, s.cost, s.speech, s.saying, s.sent_text = "x", False, {}, 0.0, [], False, None
        async def go():
            await s.messages(); await asyncio.sleep(0)
        asyncio.run(go())
        return flushed, started

    def result(self, ctx):
        return listener.ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                                      session_id="x", total_cost_usd=0.0, usage={"cache_read_input_tokens": ctx})

    def test_asked_compaction_runs_in_the_background(self):
        s = session(); s.keep = "the deck"
        flushed, started = self.run_pump(s, [self.result(220_000), self.result(221_000)])
        self.assertEqual(started, ["the deck"])                 # once, though two turns ended
        self.assertEqual(len(flushed), 2)                       # Lotus isn't held up
        self.assertTrue(s.compacting)
        self.assertIsNone(s.since)                              # starts when the copy is taken (Room.compact)
        self.assertIsNone(s.keep)

    def test_code_starts_it_past_the_threshold(self):
        s = session()
        flushed, started = self.run_pump(s, [self.result(listener.AUTO_HOT - 1), self.result(listener.AUTO_HOT + 1)])
        self.assertEqual(started, [None])

    def test_not_again_soon_after_one_that_failed(self):
        s = session(); s.tried = listener.time.time() - 60
        flushed, started = self.run_pump(s, [self.result(listener.AUTO_HOT + 1)])
        self.assertEqual(started, [])

    def test_the_ceiling_tells_lotus(self):
        s = session(340_000)
        boundary = listener.SystemMessage(subtype="compact_boundary", data={"compact_metadata": {"trigger": "auto", "pre_tokens": 340_000}})
        self.run_pump(s, [boundary, self.result(60_000)])
        self.assertIn("by itself", s.compacted)


class FakeSession:
    """Stands in for listener.Session where Room.compact and swap create one (the copy and the swapped-in session)."""
    made = []
    def __init__(self, out, speak, resume, sidfile, fork=False):
        self.out, self.resume, self.sidfile, self.fork, self.started, self.compacted, self.conv = out, resume, sidfile, fork, False, None, None
        FakeSession.made.append(self)
    async def start(self): self.started = True


class Swappable(listener.Session):
    """The old session's class in these tests: Room.swap makes the swapped-in session of the old one's own class."""
    def __init__(self, *a, **kw): FakeSession.__init__(self, *a, **kw)
    async def start(self): self.started = True


class Swap(unittest.TestCase):
    """Room.compact and swap with no model: the copy is faked, the old session is the test's own."""
    def room(self, old):
        r = object.__new__(listener.Room)
        r.session, r.lock, r.swapping, r.flushed = old, asyncio.Lock(), False, []
        async def flush(): r.flushed.append(listener.time.time())
        r.flush = flush
        return r

    def old(self):
        s = session(250_000)
        s.sid, s.conv, s.idle_turn, s.dead, s.keep, s.compacting, s.since = "old-sid", "c1", True, False, None, 1.0, None
        s.finished = False
        async def finish(): s.finished = True
        s.finish = finish
        s.reports_since = lambda t0: ["Found it: the deck is in Drive."]
        s.__class__ = Swappable
        return s

    def setUp(self):
        self.real = listener.Session
        listener.Session, FakeSession.made = FakeSession, []
        self.addCleanup(setattr, listener, "Session", self.real)

    def test_swaps_in_the_copy_with_what_happened_meanwhile(self):
        old = self.old(); r = self.room(old)
        async def copy(o, keep):
            o.note_since("Lotus said: the number was 12345678901")   # said while the copy was compacting
            return "new-sid", {"pre_tokens": 250_000, "post_tokens": 12_000}
        old.compacted_copy = lambda keep: copy(old, keep)
        asyncio.run(r.compact(old, "the deck"))
        new = r.session
        self.assertIsNot(new, old)
        self.assertEqual((new.resume, new.started, new.conv), ("new-sid", True, "c1"))
        self.assertIn("12345678901", new.compacted)
        self.assertIn("A worker reported: Found it", new.compacted)
        self.assertEqual(open(old.sidfile).read(), "new-sid")
        self.assertTrue(old.finished)
        self.assertIsNone(old.compacting); self.assertIsNone(old.since)
        self.assertFalse(r.swapping)
        self.assertEqual(old.events[-1][0], "compact")

    def test_a_turn_under_way_holds_new_lines_then_swaps(self):
        old = self.old(); r = self.room(old)
        async def copy(o, keep):
            o.idle_turn = False                                 # a turn started while the copy was compacting
            return "new-sid", {}
        old.compacted_copy = lambda keep: copy(old, keep)
        held = []
        async def go():
            task = asyncio.create_task(r.compact(old, None))
            await asyncio.sleep(0.3)
            held.append(r.swapping)                             # the turn hasn't ended: lines are held for the swap
            old.idle_turn = True
            await task
        asyncio.run(go())
        self.assertEqual(held, [True])
        self.assertIsNot(r.session, old)

    def test_lines_held_for_a_swap_that_must_wait_for_a_worker_go_at_once(self):
        """The turn it held them for started a worker: nothing else sends them, and what's owed waits behind them (Room.pay)."""
        old = self.old(); r = self.room(old)
        async def go():
            old.idle_turn = False; task = asyncio.create_task(r.swap(old, "new-sid"))
            await asyncio.sleep(0.15); self.assertTrue(r.swapping); self.assertEqual(r.flushed, [])
            old.tasks, old.idle_turn = {"w1": "a job"}, True
            await asyncio.sleep(0.3); self.assertEqual((r.swapping, len(r.flushed)), (False, 1))
            await asyncio.sleep(0.6); self.assertEqual(len(r.flushed), 1)      # once, not each time it looks
            task.cancel()
        asyncio.run(go())

    def test_a_worker_that_never_ends_keeps_lotus_on_the_full_session(self):
        old = self.old(); r = self.room(old)
        old.tasks = {"w1": "long research"}
        listener.WORKERS_WAIT_S, real = 1, listener.WORKERS_WAIT_S
        self.addCleanup(setattr, listener, "WORKERS_WAIT_S", real)
        called = []
        async def copy(o, keep): called.append(1); return "new-sid", {}
        old.compacted_copy = lambda keep: copy(old, keep)
        asyncio.run(r.compact(old, "the deck"))
        self.assertEqual(called, [])                            # no copy taken while a worker runs
        self.assertIs(r.session, old)
        self.assertIsNone(old.compacting)
        self.assertIn("didn't go through", old.compacted)
        self.assertEqual(len(r.flushed), 1)
        self.assertFalse(r.swapping)

    def test_a_failed_copy_leaves_the_session_and_lines_moving(self):
        old = self.old(); r = self.room(old)
        async def copy(o, keep): raise RuntimeError("the copy didn't compact")
        old.compacted_copy = lambda keep: copy(old, keep)
        asyncio.run(r.compact(old, None))
        self.assertIs(r.session, old)
        self.assertIsNone(old.compacted)                        # code started it: Lotus isn't told
        self.assertEqual(old.events[-1][0], "compact_failed")
        self.assertEqual(len(r.flushed), 1)

    def test_flush_waits_while_swapping(self):
        r = object.__new__(listener.Room); r.swapping, r.session = True, None
        asyncio.run(listener.Room.flush(r))                     # returns before touching the (missing) lock or session


class Reports(unittest.TestCase):
    def test_reports_after_the_fork_from_the_transcript(self):
        home = tempfile.mkdtemp(); os.makedirs(f"{home}/projects/-x")
        frame = ("Another Claude session sent a message:\n<agent-message from=\"a1\">\n[Subagent hand-back] blah. The report follows:\n"
                 "  Deck is in Drive.\n  Two slides changed.\n</agent-message>")
        with open(f"{home}/projects/-x/sid1.jsonl", "w") as f:
            for ts, c in (("2026-12-01T18:00:00.000Z", frame.replace("Deck", "Old")), ("2026-12-01T18:10:00.000Z", frame),
                          ("2026-12-01T18:11:00.000Z", "a person's line")):
                f.write(json.dumps({"type": "user", "timestamp": ts, "message": {"content": c}}) + "\n")
        s = session(); s.sid = "sid1"
        os.environ["CLAUDE_CONFIG_DIR"] = home
        self.addCleanup(os.environ.pop, "CLAUDE_CONFIG_DIR")
        t0 = datetime.datetime(2026, 12, 1, 18, 5, tzinfo=datetime.timezone.utc).timestamp()
        self.assertEqual(s.reports_since(t0), ["Deck is in Drive.\nTwo slides changed."])
        self.assertEqual(s.events[-1][0], "worker_report")

    def test_no_transcript_is_no_reports(self):
        s = session(); s.sid = "missing"
        self.assertEqual(s.reports_since(0), [])


class Recall(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        lines = [("17:33:51", "Maya", "It's the API in what project?"), ("17:52:10", "Lena", "which plant likes a shady corner"),
                 ("18:10:00", "Theo", "lunch was good"), ("20:03:05", "Unknown", "garden path")]
        lines += [(f"19:{m:02d}:00", "Unknown", "filler talk about nothing much") for m in range(40)]
        with open(f"{self.d}/lines-20261130.jsonl", "w") as f:
            for t, who, text in lines: f.write(json.dumps({"t": f"2026-11-30T{t}", "who": who, "text": text}) + "\n")
            f.write(json.dumps({"t": "2026-11-30T18:00:00", "who": "Maya", "text": "secret shady corner", "muted": True}) + "\n")
        with open(f"{self.d}/listener-20261130.jsonl", "w") as f:
            for e in [{"at": "2026-11-30T17:34:06", "kind": "say", "text": "It's the Example Maps API, in project 12345678901."},
                      {"at": "2026-11-30T17:52:30", "kind": "say", "text": "The best match is the cast-iron aspidistra, a slow grower."},
                      {"at": "2026-11-30T21:59:00", "kind": "wrap_up", "title": "Evening", "summary": "Maps API project corner plant "
                       "aspidistra shady Gardenpath and everything else, " + "words " * 200}]:
                f.write(json.dumps(e) + "\n")
        self.now = datetime.datetime(2026, 11, 30, 23, 0)

    def search(self, q, now=None):
        return recall.search(q, now=now or self.now, logs=self.d, transcripts="", use_store=False)

    def top(self, q):
        return self.search(q).split("--- ")[1]

    def test_the_line_that_says_it_beats_a_long_summary(self):
        self.assertIn("12345678901", self.top("Maps API project"))
        self.assertNotIn("Wrap-up", self.top("Maps API project"))

    def test_lotus_words_and_context_around_them(self):
        p = self.top("shady corner plant")
        self.assertIn("aspidistra", p)
        self.assertIn("Lena: which plant", p)

    def test_muted_lines_are_left_out(self):
        self.assertIn("Nothing heard today", self.search("secret"))

    def test_word_forms_and_nothing_found(self):
        self.assertIn("garden path", self.search("paths"))
        self.assertIn("Nothing heard today", self.search("zeppelin"))

    def test_no_line_twice(self):
        out = self.search("filler talk")
        shown = [l for l in out.splitlines() if not l.startswith("---")]
        self.assertEqual(len(shown), len(set(shown)))

    def test_worker_reports_are_searched(self):
        with open(f"{self.d}/listener-20261130.jsonl", "a") as f:
            f.write(json.dumps({"at": "2026-11-30T21:00:00", "kind": "worker_report", "text": "Springfield Example Store has none"}) + "\n")
        self.assertIn("A worker reported: Springfield", self.search("Springfield Example Store"))

    def test_older_than_a_day_is_out(self):
        self.assertIn("Nothing heard", self.search("project", self.now + datetime.timedelta(days=2)))


if __name__ == "__main__":
    unittest.main()
