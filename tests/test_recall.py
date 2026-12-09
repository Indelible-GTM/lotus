"""Recall.ai: webhook verification, the Create Bot boundary (intent first, bot id after, no duplicate on a double click or
a lost answer), retries, the calendar opt-in, the worker from bot status to a saved transcript, and the routes on a real
aiohttp server (signed, unsigned, redelivered, the calendar callback). No network: Recall is a stand-in.

    .venv/bin/python -m unittest discover -s tests
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, base64, datetime, json, os, sys, tempfile, time, unittest, urllib.error, urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import recall

SECRET = "whsec_" + base64.b64encode(b"a-test-secret-that-is-long-enough").decode()
CFG = recall.Config("us-west-2", "test-key", SECRET, "https://lotus-test.fly.dev")
UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
MEET = "https://meet.google.com/abc-defg-hij"


def signed(body, mid="msg_1", ts=None, secret=SECRET):
    ts = str(int(time.time())) if ts is None else ts
    return {"webhook-id": mid, "webhook-timestamp": ts, "webhook-signature": recall.sign(secret, mid, ts, body)}


class FakeRecall:
    """Records the calls; answers like Recall."""
    def __init__(self, events=(), fail=None):
        self.calls, self.events, self.fail = [], list(events), fail

    def create_bot(self, body):
        self.calls.append(("create_bot", body))
        if self.fail: raise self.fail
        return {"id": f"bot-{len(self.calls)}"}

    def bots_for_intent(self, intent): self.calls.append(("find", intent)); return []
    def create_transcript(self, rec): self.calls.append(("create_transcript", rec)); return {"id": "tr-1"}
    def transcript(self, tid): return {"id": tid, "data": {"download_url": "https://s3.example/t.json"}}
    def download(self, url): return [{"participant": {"name": "Maya"}, "words": [{"text": "Ship"}, {"text": "it."}]},
                                     {"participant": {"name": "Dana"}, "words": [{"text": "Agreed."}]}]
    def calendar_events(self, cal, since): self.calls.append(("events", cal, since)); return iter(self.events)
    def schedule(self, eid, dedup, cfg):
        self.calls.append(("schedule", eid, dedup, cfg)); return {"id": eid, "bots": [{"bot_id": "bot-cal"}]}
    def unschedule(self, eid): self.calls.append(("unschedule", eid))
    def calendar(self, cid): return {"id": cid, "status": "connected", "platform": "google_calendar", "platform_email": "maya@x"}


class Verify(unittest.TestCase):
    def test_good_signature(self):
        body = b'{"event":"bot.done"}'
        self.assertTrue(recall.verify(SECRET, signed(body), body))

    def test_svix_headers_and_rotation(self):
        body = b"{}"
        h = signed(body)
        h = {"svix-id": h["webhook-id"], "svix-timestamp": h["webhook-timestamp"],
             "svix-signature": "v1,AAAA " + h["webhook-signature"]}   # an old secret's signature first
        self.assertTrue(recall.verify(SECRET, h, body))

    def test_rejects(self):
        body = b'{"event":"bot.done"}'
        self.assertFalse(recall.verify(SECRET, signed(body), body + b" "))                 # body changed
        self.assertFalse(recall.verify(SECRET, signed(body, ts="1000"), body))             # a replay from long ago
        other = "whsec_" + base64.b64encode(b"another-secret-entirely-xxxxxxx").decode()
        self.assertFalse(recall.verify(SECRET, signed(body, secret=other), body))          # someone else's secret
        self.assertFalse(recall.verify(SECRET, {}, body))
        self.assertFalse(recall.verify("", signed(body), body))


class Config(unittest.TestCase):
    def test_from_env(self):
        c = recall.Config.from_env({"RECALL_API_KEY": "k", "RECALL_WEBHOOK_VERIFICATION_SECRET": SECRET, "FLY_APP_NAME": "lotus-x"})
        self.assertEqual((c.base, c.webhook_url), ("https://us-west-2.recall.ai", "https://lotus-x.fly.dev/recall/webhook"))

    def test_missing_names_the_variable(self):
        with self.assertRaises(SystemExit) as e: recall.Config.from_env({"RECALL_REGION": "us-west-2"})
        self.assertIn("RECALL_API_KEY", str(e.exception))


class Client(unittest.TestCase):
    def client(self, answers):
        seen, waits = [], []
        def fetch(req, timeout=30):
            seen.append(req)
            a = answers.pop(0)
            if isinstance(a, Exception): raise a
            return a
        return recall.Recall(CFG, fetch=fetch, sleep=waits.append), seen, waits

    def test_create_bot_waits_out_429_and_sends_the_key(self):
        c, seen, waits = self.client([(429, {"Retry-After": "7"}, b""), (201, {}, b'{"id": "b1"}')])
        self.assertEqual(c.create_bot({"meeting_url": MEET})["id"], "b1")
        self.assertEqual(len(seen), 2); self.assertGreaterEqual(waits[0], 7)
        self.assertEqual(seen[0].full_url, "https://us-west-2.recall.ai/api/v1/bot/")
        self.assertEqual(seen[0].get_header("Authorization"), "Token test-key")

    def test_create_bot_not_resent_after_a_lost_answer(self):
        c, seen, _ = self.client([urllib.error.URLError("reset"), (201, {}, b'{"id": "b2"}')])
        with self.assertRaises(recall.Ambiguous): c.create_bot({"meeting_url": MEET})
        self.assertEqual(len(seen), 1)

    def test_reads_retry_a_lost_answer(self):
        c, seen, _ = self.client([TimeoutError(), (200, {}, b'{"id": "b3"}')])
        self.assertEqual(c.bot("b3")["id"], "b3"); self.assertEqual(len(seen), 2)

    def test_refusal_raises(self):
        c, _, _ = self.client([(400, {}, b'{"meeting_url": ["invalid"]}')])
        with self.assertRaises(recall.RecallError) as e: c.create_bot({})
        self.assertEqual(e.exception.status, 400)

    def test_no_pagination_off_the_region(self):
        c, _, _ = self.client([])
        with self.assertRaises(ValueError): c.request("GET", "https://evil.example/api/v2/calendar-events/")


class Join(unittest.TestCase):
    def setUp(self): self.store = recall.Store(tempfile.mkdtemp())

    def test_intent_then_bot_id(self):
        fake = FakeRecall()
        r = recall.join(fake, self.store, MEET, NOW, source="dashboard")
        body = fake.calls[0][1]
        self.assertEqual((body["meeting_url"], body["join_at"], body["bot_name"]), (MEET, "2026-12-01T18:00:00Z", recall.BOT_NAME))
        self.assertEqual(body["metadata"]["lotus_intent"], r["id"])
        self.assertIn("recording", body["chat"]["on_bot_join"]["message"])
        saved = self.store.all()[r["id"]]
        self.assertEqual((saved["state"], saved["bot_id"], saved["status"]), ("created", "bot-1", "scheduled"))

    def test_double_click_is_one_bot(self):
        fake = FakeRecall()
        a = recall.join(fake, self.store, MEET, NOW)
        b = recall.join(fake, self.store, MEET, NOW + datetime.timedelta(minutes=2))
        self.assertEqual(a["id"], b["id"]); self.assertTrue(b["repeat"]); self.assertEqual(len(fake.calls), 1)

    def test_bad_link_never_reaches_recall(self):
        fake = FakeRecall()
        for url in ("https://example.com/meeting", "http://meet.google.com/abc", "zoom.us/j/1", ""):
            with self.assertRaises(ValueError): recall.join(fake, self.store, url)
        self.assertEqual(fake.calls, []); self.assertEqual(self.store.all(), {})

    def test_refused_is_shown_and_can_be_retried(self):
        r = recall.join(FakeRecall(fail=recall.RecallError(400, {"meeting_url": ["bad"]})), self.store, MEET, NOW)
        self.assertEqual(r["state"], "failed"); self.assertIn("400", r["error"])
        again = recall.join(FakeRecall(), self.store, MEET, NOW)   # a failed intent doesn't block a new try
        self.assertEqual(again["state"], "created")

    def test_lost_answer_reconciles_without_resending(self):
        fake = FakeRecall(fail=recall.Ambiguous("timeout"))
        r = recall.join(fake, self.store, MEET, NOW)
        self.assertEqual(r["state"], "unknown")
        found = FakeRecall(); found.bots_for_intent = lambda i: [{"id": "bot-found"}]
        recall.reconcile(found, self.store)
        self.assertEqual(self.store.all()[r["id"]]["bot_id"], "bot-found")
        self.assertEqual([c for c in found.calls if c[0] == "create_bot"], [])


def cal_event(id, title, start, url=MEET, deleted=False, bots=(), description="", location="", me="accepted"):
    """A Calendar V2 event as Recall returns it, `raw` being the Google event."""
    end = start + datetime.timedelta(hours=1)
    raw = {"id": id, "summary": title, "description": description, "status": "confirmed", "eventType": "default",
           "start": {"dateTime": start.isoformat()}, "end": {"dateTime": end.isoformat()}, "location": location,
           "attendees": [{"email": "maya@acme.com", "self": True, "responseStatus": me}]}
    if url: raw["hangoutLink"] = url
    return {"id": id, "start_time": start.isoformat(), "end_time": end.isoformat(), "meeting_url": url,
            "is_deleted": deleted, "bots": list(bots), "raw": raw}


class Calendar(unittest.TestCase):
    def test_every_call_unless_opted_out(self):
        later = NOW + datetime.timedelta(hours=2)
        self.assertTrue(recall.wanted(cal_event("a", "Globex sync", later), NOW))                        # a call
        self.assertFalse(recall.wanted(cal_event("b", "Globex sync #nolotus", later), NOW))             # opted out
        self.assertFalse(recall.wanted(cal_event("c", "1:1", later, description="private #NoLotus"), NOW))
        self.assertFalse(recall.wanted(cal_event("d", "Standup", NOW - datetime.timedelta(minutes=5)), NOW))   # started
        self.assertFalse(recall.wanted(cal_event("e", "Standup", later, deleted=True), NOW))              # deleted
        self.assertFalse(recall.wanted(cal_event("f", "Lunch", later, url=None), NOW))                    # no link
        self.assertFalse(recall.wanted(cal_event("g", "Board call", later, me="declined"), NOW))          # declined
        self.assertFalse(recall.wanted(cal_event("h", "Shoot", later, location="1 Example Street"), NOW))  # in person
        outlook = {"id": "o", "start_time": later.isoformat(), "end_time": later.isoformat(), "meeting_url": MEET,
                   "is_deleted": False, "raw": {"subject": "Sync", "body": {"content": "join"}}}
        self.assertTrue(recall.wanted(outlook, NOW))

    def test_sync_schedules_calls_and_unschedules_opt_outs(self):
        later = NOW + datetime.timedelta(hours=2)
        events = [cal_event("ev-in", "Launch review", later), cal_event("ev-lunch", "Lunch", later, url=None),
                  cal_event("ev-old", "Retro", NOW - datetime.timedelta(hours=3)),
                  cal_event("ev-gone", "Sync", later, deleted=True, bots=[{"bot_id": "x"}]),
                  cal_event("ev-out", "Board call #nolotus", later, bots=[{"bot_id": "y"}])]
        fake, store = FakeRecall(events), recall.Store(tempfile.mkdtemp())
        done, gone = recall.sync(fake, store, "cal-1", "2026-12-01T17:00:00Z", now=NOW)
        self.assertEqual((done, gone), (["ev-in"], ["ev-out"]))
        sched = [c for c in fake.calls if c[0] == "schedule"][0]
        self.assertEqual(sched[2], f"{later.isoformat()}-{MEET}")   # one bot per meeting across calendars
        self.assertEqual(sched[3]["join_at"], "2026-12-01T19:59:00Z")
        rec = store.all()["cal-ev-in"]
        self.assertEqual((rec["bot_id"], rec["title"], rec["status"]), ("bot-cal", "Launch review", "scheduled"))


class SyncEdges(unittest.TestCase):
    def test_a_call_under_way_keeps_its_bot(self):
        started = cal_event("ev-now", "Launch review", NOW - datetime.timedelta(minutes=5), bots=[{"bot_id": "b"}])
        fake = FakeRecall([started])
        self.assertEqual(recall.sync(fake, recall.Store(tempfile.mkdtemp()), "cal-1", "x", now=NOW), ([], []))
        self.assertEqual([c for c in fake.calls if c[0] == "unschedule"], [])

    def test_one_refused_event_doesnt_stop_the_rest(self):
        later = NOW + datetime.timedelta(hours=2)
        fake = FakeRecall([cal_event("ev-bad", "Odd link", later), cal_event("ev-ok", "Sync", later)])
        real = fake.schedule
        def schedule(eid, dedup, cfg):
            if eid == "ev-bad": raise recall.RecallError(400, {"non_field_errors": ["no valid meeting url"]})
            return real(eid, dedup, cfg)
        fake.schedule = schedule
        with mock.patch.object(recall, "log"):
            done, _ = recall.sync(fake, recall.Store(tempfile.mkdtemp()), "cal-1", "x", now=NOW)
        self.assertEqual(done, ["ev-ok"])

    def test_null_metadata(self):
        store = recall.Store(tempfile.mkdtemp())
        recall.process(FakeRecall(), store, {"event": "bot.in_call_recording", "data": {
            "data": {"code": "in_call_recording"}, "bot": {"id": "b7", "metadata": None}}})
        self.assertEqual(store.all()["b7"]["status"], "in_call_recording")

    def test_reconcile_waits_before_calling_it_failed(self):
        store = recall.Store(tempfile.mkdtemp())
        with mock.patch.object(recall, "log"):
            r = recall.join(FakeRecall(fail=recall.Ambiguous("timeout")), store, MEET, NOW)
            recall.reconcile(FakeRecall(), store)                   # just now: still unknown
            self.assertEqual(store.all()[r["id"]]["state"], "unknown")
            later = recall.now_utc() + datetime.timedelta(seconds=recall.RECONCILE_S + 1)
            with mock.patch.object(recall, "now_utc", return_value=later): recall.reconcile(FakeRecall(), store)
        self.assertEqual(store.all()[r["id"]]["state"], "failed")


class Worker(unittest.TestCase):
    def test_bot_status_to_saved_transcript(self):
        store, fake = recall.Store(tempfile.mkdtemp()), FakeRecall()
        r = recall.join(fake, store, MEET, NOW)
        bot = {"id": "bot-1", "metadata": {"lotus_intent": r["id"]}}
        for i, ev in enumerate([
                {"event": "bot.in_waiting_room", "data": {"data": {"code": "in_waiting_room"}, "bot": bot}},
                {"event": "bot.in_call_recording", "data": {"data": {"code": "in_call_recording"}, "bot": bot}},
                {"event": "bot.done", "data": {"data": {"code": "done"}, "bot": bot}},
                {"event": "recording.done", "data": {"recording": {"id": "rec-1"}, "bot": bot}},
                {"event": "recording.done", "data": {"recording": {"id": "rec-1"}, "bot": bot}},   # redelivered
                {"event": "transcript.done", "data": {"transcript": {"id": "tr-1"}, "bot": bot}}]):
            store.inbox(f"msg_{i}", json.dumps(ev).encode())
            os.utime(os.path.join(store.dir, "inbox", f"msg_{i}.json"), (i, i))
        recall.work_once(fake, store)
        rec = store.all()[r["id"]]
        self.assertEqual(rec["status"], "transcript ready")
        self.assertIn("in_waiting_room", [s for _, s in rec["history"]])
        self.assertEqual(len([c for c in fake.calls if c[0] == "create_transcript"]), 1)
        with open(os.path.join(store.dir, rec["transcript"])) as f: self.assertEqual(f.read(), "Maya: Ship it.\nDana: Agreed.\n")
        self.assertEqual(os.listdir(os.path.join(store.dir, "inbox", "failed")), [])

    def test_fatal_shows_the_reason(self):
        store = recall.Store(tempfile.mkdtemp())
        recall.process(FakeRecall(), store, {"event": "bot.fatal", "data": {
            "data": {"code": "fatal", "sub_code": "meeting_not_found"}, "bot": {"id": "b9", "metadata": {}}}})
        self.assertEqual(store.all()["b9"]["status"], "fatal (meeting_not_found)")

    def test_a_failing_event_is_set_aside(self):
        store = recall.Store(tempfile.mkdtemp())
        store.inbox("bad", b'{"event": "transcript.done", "data": {"transcript": {"id": "t"}, "bot": {"id": "b"}}}')
        broken = FakeRecall(); broken.transcript = lambda tid: {"data": {}}
        with mock.patch.object(recall, "log"):
            for _ in range(recall.WORK_FAILS): recall.work_once(broken, store)
        self.assertEqual(os.listdir(os.path.join(store.dir, "inbox", "failed")), ["bad.json"])


class Routes(unittest.TestCase):
    def test_webhook_and_callback_over_http(self):
        from aiohttp import web, ClientSession
        store = recall.Store(tempfile.mkdtemp())

        async def run():
            app = web.Application(); self.assertTrue(recall.mount(app, CFG, store))
            runner = web.AppRunner(app); await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0); await site.start()
            base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
            body = b'{"event": "bot.done", "data": {"bot": {"id": "b1"}}}'
            out = []
            async with ClientSession() as s:
                for h in (signed(body, "msg_a"), signed(body, "msg_a"), {"webhook-id": "msg_b"}):
                    async with s.post(base + "/recall/webhook", data=body, headers=h) as r: out.append(r.status)
                q = "/recall/calendar/callback?state=s1&code=c1&extra=drop"
                with mock.patch.dict(os.environ, {"RECALL_CALENDAR_CALLBACK_URI": "https://us-west-2.recall.ai/cb/"}):
                    async with s.get(base + q, allow_redirects=False) as r: out.append((r.status, r.headers.get("Location")))
                    async with s.get(base + "/recall/calendar/callback?state=s1&code=c&error=e", allow_redirects=False) as r:
                        out.append(r.status)
                with mock.patch.dict(os.environ, {"RECALL_CALENDAR_CALLBACK_URI": "https://evil.example/cb"}):
                    async with s.get(base + q, allow_redirects=False) as r: out.append(r.status)
            await runner.cleanup()
            return out

        out = asyncio.run(run())
        self.assertEqual(out[:3], [200, 200, 401])   # signed, redelivered (still 200), unsigned
        self.assertEqual(out[3], (302, "https://us-west-2.recall.ai/cb/?state=s1&code=c1"))
        self.assertEqual(out[4:], [400, 400])
        self.assertEqual(sorted(os.listdir(os.path.join(store.dir, "inbox"))), ["done", "failed", "msg_a.json"])

    def test_not_mounted_without_recall(self):
        from aiohttp import web
        with mock.patch.dict(os.environ, {}, clear=True): self.assertFalse(recall.mount(web.Application()))


class Connect(unittest.TestCase):
    """/recall/calendar/connect: a partner connects their own calendar with a link that doesn't expire."""
    ENV = {"RECALL_WEBHOOK_VERIFICATION_SECRET": SECRET, "GOOGLE_CALENDAR_CLIENT_SECRET": "gsecret"}

    def google(self, email="theo@acme.com", refresh="r1", scope="https://www.googleapis.com/auth/calendar.events.readonly"):
        def g(url, form=None, token=None):
            if form: return {"access_token": "a1", "refresh_token": refresh, "scope": scope}
            return {"email": email}
        return g

    def client(self, existing=()):
        c = mock.Mock(); c.calendars.return_value = iter(existing); c.create_calendar.return_value = {"id": "cal-2"}
        return c

    def test_state_is_ours_and_expires(self):
        with mock.patch.dict(os.environ, self.ENV):
            st = recall.connect_state(now=1000)
            self.assertTrue(st.startswith("jv1.")); self.assertTrue(recall.check_connect_state(st, now=1000 + 60))
            self.assertFalse(recall.check_connect_state(st, now=1000 + recall.CONNECT_S + 1))
            self.assertFalse(recall.check_connect_state(st[:-2] + ("11" if st.endswith("00") else "00"), now=1001))   # always a change
            self.assertFalse(recall.check_connect_state("s1", now=1001))

    def test_a_partner_connects(self):
        c = self.client([{"platform_email": "maya@acme.com", "status": "connected"}])
        with mock.patch.dict(os.environ, self.ENV):
            self.assertEqual(recall.connect_calendar(c, "code1", "https://x/cb", self.google()), "theo@acme.com")
        body = c.create_calendar.call_args[0][0]
        self.assertEqual((body["platform"], body["oauth_refresh_token"], body["oauth_email"], body["oauth_client_secret"]),
                         ("google_calendar", "r1", "theo@acme.com", "gsecret"))

    def test_already_connected_is_not_doubled(self):
        c = self.client([{"platform_email": "Theo@acme.com", "status": "connected"}])
        with mock.patch.dict(os.environ, self.ENV): recall.connect_calendar(c, "code1", "https://x/cb", self.google())
        c.create_calendar.assert_not_called()

    def test_refusals(self):
        with mock.patch.dict(os.environ, self.ENV):
            for g in (self.google(email="someone@gmail.com"), self.google(refresh=None), self.google(scope="openid")):
                c = self.client()
                with self.assertRaises(recall.ConnectError): recall.connect_calendar(c, "code1", "https://x/cb", g)
                c.create_calendar.assert_not_called()

    def test_routes(self):
        from aiohttp import web, ClientSession
        store = recall.Store(tempfile.mkdtemp())

        async def run():
            app = web.Application(); recall.mount(app, CFG, store)
            runner = web.AppRunner(app); await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0); await site.start()
            base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
            out = {}
            async with ClientSession() as s:
                with mock.patch.dict(os.environ, self.ENV):
                    async with s.get(base + "/recall/calendar/connect", allow_redirects=False) as r:
                        out["go"] = (r.status, r.headers.get("Location", ""))
                    st = recall.connect_state()
                    with mock.patch.object(recall, "connect_calendar", return_value="theo@acme.com") as cc:
                        async with s.get(base + f"/recall/calendar/callback?state={st}&code=c9", allow_redirects=False) as r:
                            out["ok"] = (r.status, await r.text()); out["called"] = cc.call_args[0][1:]
                    async with s.get(base + "/recall/calendar/callback?state=jv1.1.x.bad&code=c9", allow_redirects=False) as r:
                        out["forged"] = r.status
                with mock.patch.dict(os.environ, {"RECALL_WEBHOOK_VERIFICATION_SECRET": SECRET}, clear=True):
                    async with s.get(base + "/recall/calendar/connect", allow_redirects=False) as r: out["unset"] = r.status
            await runner.cleanup()
            return out

        out = asyncio.run(run())
        status, loc = out["go"]
        self.assertEqual(status, 302); self.assertTrue(loc.startswith("https://accounts.google.com/o/oauth2/v2/auth?"))
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(loc).query)
        self.assertEqual(q["redirect_uri"], ["https://lotus-test.fly.dev/recall/calendar/callback"])
        self.assertEqual(q["access_type"], ["offline"]); self.assertTrue(q["state"][0].startswith("jv1."))
        self.assertEqual(out["ok"][0], 200); self.assertIn("theo@acme.com", out["ok"][1])
        self.assertEqual(out["called"], ("c9", "https://lotus-test.fly.dev/recall/calendar/callback"))
        self.assertEqual(out["forged"], 400); self.assertEqual(out["unset"], 503)


class Resync(unittest.TestCase):
    def test_every_connected_calendar_is_scheduled_again(self):
        fake = mock.Mock(); fake.calendars.return_value = iter([{"id": "c1", "status": "connected", "platform_email": "maya@x"},
                                                                {"id": "c2", "status": "disconnected"}])
        with mock.patch.object(recall, "Recall", return_value=fake), mock.patch.object(recall, "sync") as sy, \
                mock.patch.object(recall, "Store"), mock.patch.dict(os.environ, {"RECALL_API_KEY": "k"}):
            self.assertEqual(recall.main(["resync"]), 0)
        self.assertEqual([c.args[2] for c in sy.call_args_list], ["c1"])


if __name__ == "__main__":
    unittest.main()
