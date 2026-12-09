"""service.py against a fake Lotus ID on localhost: pairing by code, the device token kept private, the voiceprint sync
(a person missing is deleted, a revoked Mac keeps nobody's voice, a voiceprints file built before pairing is kept), the
setup page's guards against other web pages, and the relay bridge's environment. No network beyond localhost:

    .venv/bin/python -m unittest tests.test_service
"""
import _env  # noqa: F401
import contextlib, http.server, io, json, os, stat, sys, tempfile, threading, time, unittest, urllib.error, urllib.request
from unittest import mock
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import service, wizard


def npz(names, rows=3):
    b = io.BytesIO()
    who = np.concatenate([np.full(rows, i) for i in range(len(names))]) if names else np.zeros(0, int)
    np.savez(b, names=np.array(names), who=who, kind=np.array(["v1"] * len(who)),
             emb_resnet34=np.ones((len(who), 256), np.float32), emb_campp=np.ones((len(who), 512), np.float32))
    return b.getvalue()


class FakeLotusID(http.server.BaseHTTPRequestHandler):
    polls, answer, seen = 0, None, []
    def log_message(self, *a): pass
    def reply(self, code, body=b"", ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(data))); self.end_headers()
        self.wfile.write(data)
    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        FakeLotusID.seen.append((self.path, b, self.headers.get("Authorization")))
        if self.path == "/devices/pair/start":
            return self.reply(200, {"code": "K7Q2-M9XD", "url": "https://lotus.example/pair?code=K7Q2-M9XD", "poll": "secret-poll", "expires_at": "x"})
        if self.path == "/devices/pair/poll":
            FakeLotusID.polls += 1
            if b.get("poll") != "secret-poll": return self.reply(400, {})
            if FakeLotusID.polls < 2: return self.reply(202, {"status": "waiting"})
            return self.reply(200, {"token": "lotus_dev_abc", "device": {"id": "d1"}, "person": {"id": "p1", "name": "Ana", "email": "n@x"}})
        self.reply(404, {})
    def do_GET(self):
        FakeLotusID.seen.append((self.path, None, self.headers.get("Authorization")))
        if self.path.startswith("/device/voiceprints"):
            code, body = FakeLotusID.answer
            return self.reply(code, body, "application/octet-stream")
        self.reply(404, {})


class Base(unittest.TestCase):
    def setUp(self):
        self.d = d = tempfile.mkdtemp()
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeLotusID)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        FakeLotusID.polls, FakeLotusID.seen = 0, []
        spk, data, logs = os.path.join(d, "spk"), os.path.join(d, "data"), os.path.join(d, "logs")
        os.makedirs(logs)
        self.patches = [mock.patch.object(service, "LOTUS_ID", f"http://127.0.0.1:{self.srv.server_port}"),
                        mock.patch.object(service, "DATA", data), mock.patch.object(service, "LOGS", logs),
                        mock.patch.object(service, "DEVICE", os.path.join(data, "device.json")),
                        mock.patch.object(service, "STATE", os.path.join(logs, "service.json")),
                        mock.patch.object(service, "SPK", spk), mock.patch.object(service, "VOICEPRINTS", os.path.join(spk, "voiceprints.npz")),
                        mock.patch.object(service, "LOCAL_COPY", os.path.join(spk, "voiceprints.local.npz")),
                        mock.patch.object(service, "HERE", d),
                        mock.patch.object(wizard, "DATA", data), mock.patch.object(wizard, "HERE", d),
                        mock.patch.object(wizard, "ENV", os.path.join(d, "lotus.env"))]
        for p in self.patches: p.start()
        wizard.write_env({"LOTUS_BOARD": "wifi", "LOTUS_BOARD_KEY": "boardkey", "LOTUS_SETUP_PORT": "0"})

    def tearDown(self):
        for p in self.patches: p.stop()
        self.srv.shutdown()

    def pair(self):
        svc = mock.Mock()
        p = service.Pairing(svc)
        with mock.patch.object(service, "POLL_S", 0.01):
            r = p.start()
            for _ in range(300):
                if p.cur.get("status") != "waiting": break
                time.sleep(0.02)
        return p, r, svc


class Pairing(Base):
    def test_the_phone_claims_the_code_and_the_mac_gets_its_token(self):
        p, r, svc = self.pair()
        self.assertEqual(r["url"], "https://lotus.example/pair?code=K7Q2-M9XD")
        self.assertNotIn("poll", r)                                   # the poll secret never reaches the page
        self.assertEqual(p.cur["status"], "paired")
        dev = wizard.device()
        self.assertEqual((dev["token"], dev["person"]["name"]), ("lotus_dev_abc", "Ana"))
        self.assertEqual(stat.S_IMODE(os.stat(service.DEVICE).st_mode), 0o600)
        self.assertNotIn("token", json.dumps(p.public()))
        svc.on_paired.assert_called_once()
        self.assertEqual(FakeLotusID.seen[0][1]["kind"], "mac")


class Sync(Base):
    def paired(self):
        service.save_json(service.DEVICE, {"token": "lotus_dev_abc", "person": {"name": "Ana"}}, private=True)

    def test_not_paired_does_nothing(self):
        self.assertIsNone(service.sync()["ok"])

    def test_writes_the_file_and_names_the_people(self):
        self.paired(); FakeLotusID.answer = (200, npz(["Ana", "Ben"]))
        r = service.sync()
        self.assertEqual(r["people"], ["Ana", "Ben"])
        with open(service.VOICEPRINTS, "rb") as f: self.assertEqual(wizard.voiceprint_names(f.read()), ["Ana", "Ben"])
        self.assertEqual(FakeLotusID.seen[-1][2], "Bearer lotus_dev_abc")
        FakeLotusID.answer = (200, npz(["Ana"]))                     # Ben deleted at Lotus ID: gone here too
        self.assertEqual(service.sync()["people"], ["Ana"])

    def test_whom_it_recognised_is_told_and_forgotten_once_stored(self):
        pid = "0b8f8a52-7d1c-4a51-9a53-1f0f5f0c2a11"; folder = os.path.join(service.SPK, "heard"); f = os.path.join(folder, pid + ".2026-12-08")
        def note(): os.makedirs(folder, exist_ok=True); open(f, "w").close()
        real, code = service.lotus_id, 500
        def li(m, path, body=None, **kw): said.append(body); return (code, b"{}") if path == "/device/heard" else real(m, path, body, **kw)
        self.paired(); note(); said = []; FakeLotusID.answer = (200, npz(["Ana"]))
        with mock.patch.object(service, "lotus_id", li):
            service.sync(); self.assertTrue(os.path.exists(f))                       # not stored: told again next time
            code = 200; service.sync(); self.assertFalse(os.path.exists(f))
            self.assertEqual([b for b in said if b], [{"heard": {pid: "2026-12-08"}}] * 2)
            self.assertTrue(FakeLotusID.seen[-1][0].endswith("&heard=1"))
            code = 401; note(); FakeLotusID.answer = (401, b""); service.sync(); self.assertFalse(os.path.exists(folder))   # unpaired

    def test_a_file_built_before_pairing_is_kept(self):
        os.makedirs(service.SPK)
        with open(service.VOICEPRINTS, "wb") as f: f.write(npz(["Local"]))
        self.paired(); FakeLotusID.answer = (200, npz(["Ana"]))
        service.sync()
        with open(service.LOCAL_COPY, "rb") as f: self.assertEqual(wizard.voiceprint_names(f.read()), ["Local"])

    def test_a_pickle_in_the_answer_is_refused(self):
        b = io.BytesIO()
        np.savez(b, names=np.array([object()], dtype=object), who=np.zeros(3, int), emb_resnet34=np.ones((3, 256), np.float32),
                 emb_campp=np.ones((3, 512), np.float32))
        self.paired(); FakeLotusID.answer = (200, b.getvalue())
        self.assertFalse(service.sync()["ok"]); self.assertFalse(os.path.exists(service.VOICEPRINTS))

    def test_an_unchanged_answer_leaves_the_file_alone(self):
        self.paired(); FakeLotusID.answer = (200, npz(["Ana"])); service.sync()
        os.utime(service.VOICEPRINTS, (1, 1))
        self.assertIn("up to date", service.sync()["message"])
        self.assertEqual(os.path.getmtime(service.VOICEPRINTS), 1)           # not rewritten: speaker ID doesn't reload

    def test_a_bad_answer_keeps_what_is_there(self):
        self.paired(); FakeLotusID.answer = (200, npz(["Ana"])); service.sync()
        FakeLotusID.answer = (200, b"not a zip")
        self.assertFalse(service.sync()["ok"])
        self.assertTrue(os.path.exists(service.VOICEPRINTS))
        FakeLotusID.answer = (500, b"")
        self.assertFalse(service.sync()["ok"]); self.assertTrue(os.path.exists(service.VOICEPRINTS))

    def test_a_revoked_mac_stops_its_bridge(self):
        self.paired(); FakeLotusID.answer = (401, b"")
        svc = object.__new__(service.Service); svc.vp, svc.lock, svc.bridge_state = {}, threading.Lock(), "running"
        svc.restart_bridge = mock.Mock()
        self.assertTrue(svc.sync_now()["unpaired"]); svc.restart_bridge.assert_called_once()

    def test_restart_waits_for_workers_only_when_there_is_a_list(self):
        with mock.patch.object(service.wizard, "MAC", True), mock.patch.object(service.subprocess, "Popen") as p:
            service.restart_listener()
            self.assertEqual(p.call_args[0][0][-1], "--now")                  # no workers.json: nothing to wait for
            with open(os.path.join(service.LOGS, "workers.json"), "w") as f: f.write("{}")
            service.restart_listener()
            self.assertTrue(p.call_args[0][0][-1].endswith("restart.sh"))

    def test_a_revoked_mac_keeps_nobodys_voice(self):
        self.paired(); FakeLotusID.answer = (200, npz(["Ana"])); service.sync()
        FakeLotusID.answer = (401, b"")
        r = service.sync()
        self.assertFalse(r["ok"]); self.assertIn("pair it again", r["message"])
        self.assertFalse(os.path.exists(service.VOICEPRINTS)); self.assertFalse(os.path.exists(service.DEVICE))

    def test_nobody_recorded_yet(self):
        self.paired(); FakeLotusID.answer = (200, npz(["Ana"])); service.sync()
        FakeLotusID.answer = (204, b"")
        self.assertEqual(service.sync()["people"], [])
        self.assertFalse(os.path.exists(service.VOICEPRINTS))


class Page(Base):
    def setUp(self):
        super().setUp()
        self.svc = service.Service()
        self.servers = service.serve(self.svc)
        self.port = self.servers[0].server_address[1]
        wizard.write_env({"LOTUS_SETUP_PORT": str(self.port)})

    def tearDown(self):
        for s in self.servers: s.shutdown()
        super().tearDown()

    def req(self, path, body=None, headers=None, host=None):
        h = {"Host": host or f"localhost:{self.port}", **(headers or {})}
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=None if body is None else json.dumps(body).encode(),
                                   headers=h, method="GET" if body is None else "POST")
        try:
            with urllib.request.urlopen(r, timeout=10) as resp: return resp.status, resp.read()
        except urllib.error.HTTPError as e: return e.code, e.read()

    def test_the_page_and_its_status(self):
        s, b = self.req("/setup")
        self.assertEqual(s, 200); self.assertIn(b"Sign in with ChatGPT", b)
        with mock.patch.object(wizard, "checks", lambda a, opener=None: [{"id": "signin", "ok": False, "message": "not signed in to ChatGPT", "fix": "x", "person": True}]):
            s, b = self.req("/api/status")
        st = json.loads(b)
        self.assertEqual(st["signin"]["ok"], False); self.assertIn("room", st)

    def test_other_web_pages_cant_drive_it(self):
        self.assertEqual(self.req("/api/pair", {})[0], 403)                                   # no header: a cross-site form
        self.assertEqual(self.req("/api/pair", {}, {"X-Lotus-Setup": "1"}, host="evil.example")[0], 403)   # DNS rebinding
        self.assertEqual(self.req("/setup", host="evil.example:80")[0], 403)
        self.assertEqual(self.req("/task/wrong", {"brief": "send an email"})[0], 403)
        s, b = self.req("/api/pair", {}, {"X-Lotus-Setup": "1"})
        self.assertEqual(s, 200); self.assertEqual(json.loads(b)["status"], "waiting")

    def test_asking_chatgpt_again_is_a_guarded_post(self):
        with mock.patch.object(service.Apps, "refresh") as r:
            self.req("/api/connectors")                                             # GET: the last answer only
            wizard.write_env({"LOTUS_SIGN_IN": "codex", "LOTUS_CODEX_HOME": os.path.join(self.d, "ch")})
            os.makedirs(os.path.join(self.d, "ch"))
            with open(os.path.join(self.d, "ch", "lotus-apps.json"), "w") as f: json.dump({"at": 1, "apps": [], "other": []}, f)
            self.req("/api/connectors"); r.assert_not_called()
            self.assertEqual(self.req("/api/connectors", {})[0], 403)               # no header: another site
            self.assertEqual(self.req("/api/connectors", {}, {"X-Lotus-Setup": "1"})[0], 200); r.assert_called_once()

    def test_the_bridge_can_ask_for_a_sync(self):
        self.svc.wake.clear()
        self.assertEqual(self.req(f"/sync/{self.svc.key}", {})[0], 200)
        self.assertTrue(self.svc.wake.is_set())

    def test_a_room_opening_syncs_at_most_once_a_minute(self):
        self.svc.wake.clear(); self.svc.vp = {"at": time.time()}                # synced a moment ago
        r = json.loads(self.req(f"/sync/{self.svc.key}", {"why": "room"})[1])
        self.assertEqual(r["skipped"], "synced just now"); self.assertFalse(self.svc.wake.is_set())
        self.req(f"/sync/{self.svc.key}", {"why": "connect"}); self.assertFalse(self.svc.wake.is_set())
        self.req(f"/sync/{self.svc.key}", {"why": "changed"}); self.assertTrue(self.svc.wake.is_set())   # Lotus ID's push: always
        self.svc.wake.clear(); self.req(f"/sync/{self.svc.key}", {}); self.assertTrue(self.svc.wake.is_set())   # an older bridge's push
        self.svc.wake.clear(); self.svc.vp = {"at": time.time() - 120}
        self.req(f"/sync/{self.svc.key}", {"why": "room"}); self.assertTrue(self.svc.wake.is_set())

    def test_a_guest_in_the_room_is_synced_with_the_relays_ticket(self):
        """Someone joined the room with its code: the bridge's ask carries the relay's ticket, every sync shows it to
        Lotus ID (an hourly one too) until the guest leaves, and nothing that isn't a ticket goes into the URL."""
        self.addCleanup(setattr, service, "JAM", [])
        t = "0e6c1a2b-3c4d-4e5f-8a9b-0c1d2e3f4a5b.1999999999." + "a" * 32
        self.svc.wake.clear(); self.svc.vp = {"at": time.time()}
        self.req(f"/sync/{self.svc.key}", {"why": "jam", "jam": [t, "x&evil=1"]})
        self.assertTrue(self.svc.wake.is_set())   # a join always syncs, however recent the last one
        with mock.patch.object(service, "lotus_id", return_value=(304, b"")) as li, mock.patch.object(wizard, "device", return_value={"token": "tok"}), \
                mock.patch.object(service, "sync_improve"):
            service.sync()
            self.assertEqual(li.call_args[0][1], f"/device/voiceprints?format=npz&jam={t}&heard=1")
            self.req(f"/sync/{self.svc.key}", {"why": "jam", "jam": []}); service.sync()
            self.assertEqual(li.call_args[0][1], "/device/voiceprints?format=npz&heard=1")

    def test_the_bridges_environment(self):
        self.assertEqual(self.svc.bridge_cmd()[1], "missing")
        with open(os.path.join(self.d, "relay_bridge.py"), "w"): pass
        self.assertEqual(self.svc.bridge_cmd()[1], "not paired")
        service.save_json(service.DEVICE, {"token": "lotus_dev_abc"}, private=True)
        (cmd, env), why = self.svc.bridge_cmd()
        self.assertEqual(cmd[-1], os.path.join(self.d, "relay_bridge.py"))
        self.assertEqual((env["LOTUS_DEVICE_TOKEN"], env["LOTUS_BOARD_KEY"], env["LOTUS_BOARD_PORT"]), ("lotus_dev_abc", "boardkey", "7860"))
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-stale"}):
            self.assertNotIn("ANTHROPIC_API_KEY", self.svc.bridge_cmd()[0][1])       # only lotus.env as it is now
        self.assertTrue(env["LOTUS_TASK_URL"].endswith(f"/task/{self.svc.key}"))
        self.assertTrue(env["LOTUS_SYNC_URL"].startswith("http://127.0.0.1:"))
        wizard.write_env({"LOTUS_BOARD": "mac"})
        self.assertIsNone(self.svc.bridge_cmd()[0])                    # not a Wi-Fi board: no rooms through the relay

    def test_a_sign_in_that_goes_nowhere_changes_nothing(self):
        wizard.write_env({"ANTHROPIC_API_KEY": "sk-ant-api03-k"})
        p = mock.Mock(); p.wait.return_value = 1
        with mock.patch.object(wizard, "claude_login", lambda env=None: None), mock.patch.object(service, "restart_listener") as r:
            self.svc.after_login(p, "claude", wizard.signin_values("claude", wizard.read_env()), io.StringIO())
        self.assertEqual(wizard.read_env()["ANTHROPIC_API_KEY"], "sk-ant-api03-k"); r.assert_not_called()
        with mock.patch.object(wizard, "claude_login", lambda env=None: "claude.ai"), mock.patch.object(service, "restart_listener") as r, \
                mock.patch.object(service.Apps, "refresh") as apps:   # listing them is a real `claude mcp list`
            self.svc.after_login(p, "claude", wizard.signin_values("claude", wizard.read_env()), io.StringIO())
        self.assertNotIn("ANTHROPIC_API_KEY", wizard.read_env()); r.assert_called_once(); apps.assert_called_once()

    def test_a_teammates_task_on_a_claude_sign_in_runs_a_claude_worker(self):
        async def run(brief, kb, model="opus", instructions="", h=None, timeout=1800):
            self.assertIn("find the deck", brief); self.assertIn("Lotus room", instructions)
            return {"status": "completed", "summary": "It's in Drive.", "tools": [], "usage": None}
        wizard.write_env({"LOTUS_SIGN_IN": "claude"})
        with mock.patch.object(service.claude_worker, "run", run):
            r = json.loads(self.req(f"/task/{self.svc.key}", {"brief": "find the deck", "room": "r1"})[1])
        self.assertEqual(r, {"text": "It's in Drive."})
        wizard.write_env({"LOTUS_SIGN_IN": "apikey"})
        r = json.loads(self.req(f"/task/{self.svc.key}", {"brief": "find the deck", "room": "r1"})[1])
        self.assertIn("API key", r["error"])

    def test_a_claude_sign_in_lists_its_connectors(self):
        wizard.write_env({"LOTUS_SIGN_IN": "claude"})
        seen = {"at": 1, "apps": [{"name": "claude.ai Gmail 1a2b3c4d", "kind": "mail", "status": "connected"}],
                "denied": ["claude.ai Stripe", "plugin:x:y"]}
        with mock.patch.object(service.claude_worker, "configured", lambda h=None: seen), mock.patch.object(service.Apps, "refresh") as r:
            out = service.connectors()
        r.assert_not_called()
        self.assertEqual(out["settings"], "https://claude.ai/settings/connectors")
        self.assertEqual(next(g for g in out["groups"] if g["kind"] == "mail")["apps"], ["Gmail"])
        self.assertEqual(out["other"], ["Stripe"])


class HoldBridge(Base):
    """SIGUSR1/SIGUSR2 (a hosted Lotus's cloud/sleep.py): the bridge down and kept down, then straight back up."""
    def test_held_then_back_at_once(self):
        svc = service.Service()
        cmd = ([sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ))
        def wait_for(cond):
            for _ in range(200):
                if cond(): return True
                time.sleep(0.02)
            return False
        with mock.patch.object(svc, "bridge_cmd", lambda: (cmd, "starting")):
            threading.Thread(target=svc.bridge_loop, daemon=True).start()
            try:
                self.assertTrue(wait_for(lambda: svc.bridge_state == "running"))
                first = svc.bridge
                svc.hold_bridge(True)
                self.assertTrue(wait_for(lambda: svc.bridge_state == "held"))
                self.assertIsNotNone(first.poll())                                  # the old socket is gone
                self.assertEqual(json.load(open(service.STATE))["bridge"], "held")  # what cloud/sleep.py waits for
                t = time.time(); svc.hold_bridge(False)
                self.assertTrue(wait_for(lambda: svc.bridge_state == "running" and svc.bridge is not first))
                self.assertLess(time.time() - t, 2)                                 # no 30 s pause, no backoff
            finally:
                svc.stop.set(); svc.kick.set(); svc.restart_bridge()


if __name__ == "__main__":
    unittest.main()
