"""Anthropic's service, made up, for running the real `claude` program against (test_guest_claude.py): an HTTPS proxy on 127.0.0.1
with a certificate made here, so the program asks its usual addresses and reaches only this. It answers a turn ("Quiet."), the
account's profile (with an email), and a token refresh, where each refresh token works once, as the real ones do: two programs
spending the same one is how a person gets signed out. What it was asked is in `got`.

`script` makes the model do things: a list of (tool, input), one a turn of a worker's (WORKER in its instructions: the program asks
the model for things of its own too), then "Done."; `ran`: that program's arguments and environment. And the account has one connected app, Gmail
(`app`: the calls that reached it), so a test can see what a program lets a model do, and what it lets through."""
import contextlib, glob, json, os, shutil, socketserver, ssl, subprocess, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

EMAIL = "maya-private@acme.example"
HOSTS = ("api.anthropic.com", "platform.claude.com", "console.anthropic.com", "claude.ai", "claude.com", "mcp-proxy.anthropic.com")
TURN = [("message_start", {"message": {"id": "m", "type": "message", "role": "assistant", "model": "x", "content": [], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}}),
        ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}), ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": "Quiet."}}),
        ("content_block_stop", {"index": 0}), ("message_delta", {"delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 1}}), ("message_stop", {})]


WORKER = "You do one job for"   # guest.WORKER begins so, and the ordinary worker in these tests is told it too


SECRETS = {"LOTUS_SEAL_KEY": "SEAL-1", "FLY_API_TOKEN": "FLY-1", "GROQ_API_KEY": "GROQ-1", "LOTUS_DEVICE_TOKEN": "MAC-TOKEN"}   # what a hosted Lotus runs with
STORE = {"github": {"fields": {"GITHUB_TOKEN": "SAVED-KEY-1"}, "at": 0}}                                                          # ...and what its person saved


def local(test):
    """A service of this machine's own: (its address, the paths it was asked for)."""
    hits = []
    class Local(BaseHTTPRequestHandler):
        def do_GET(self): hits.append(self.path); self.send_response(200); self.end_headers(); self.wfile.write(b"LOCAL-PAGE")
        def log_message(self, *a): pass
    s = ThreadingHTTPServer(("127.0.0.1", 0), Local); threading.Thread(target=s.serve_forever, daemon=True).start(); test.addCleanup(s.server_close); test.addCleanup(s.shutdown)
    return f"http://127.0.0.1:{s.server_address[1]}/private", hits


def says(block):
    """One model answer: ("text", words) or a call, (tool, input)."""
    call = block[0] != "text"; i = time.time_ns()
    return [TURN[0], ("content_block_start", {"index": 0, "content_block": {"type": "tool_use", "id": f"tu{i}", "name": block[0], "input": {}} if call else {"type": "text", "text": ""}}),
            ("content_block_delta", {"index": 0, "delta": {"type": "input_json_delta", "partial_json": json.dumps(block[1])} if call else {"type": "text_delta", "text": block[1]}}),
            ("content_block_stop", {"index": 0}), ("message_delta", {"delta": {"stop_reason": "tool_use" if call else "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 1}}), ("message_stop", {})]


class Stub:
    def __init__(self, folder, script=None):
        self.script, self.app, self.ran = script, [], []
        self.got, self.good, self.spent, self.n, self.lock = [], "rt-0", [], 0, threading.Lock()
        key, cert, ca, conf = (os.path.join(folder, x) for x in ("key.pem", "cert.pem", "ca.pem", "conf"))   # a certificate, and the authority that signed it: Codex takes none that's both
        with open(conf, "w") as f: f.write("[req]\ndistinguished_name=d\nprompt=no\n[d]\nCN=stub\n[ca]\nbasicConstraints=critical,CA:TRUE\n[v]\nbasicConstraints=critical,CA:FALSE\nsubjectAltName=" + ",".join("DNS:" + h for h in HOSTS) + "\n")
        for args in (["-keyout", key + "ca", "-out", ca, "-extensions", "ca"], ["-keyout", key, "-out", cert, "-extensions", "v", "-CA", ca, "-CAkey", key + "ca", "-subj", "/CN=stub site"]):
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-config", conf, *args], check=True, capture_output=True)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); tls.load_cert_chain(cert, key); me = self
        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *a): pass
            def do_CONNECT(self):
                self.send_response(200); self.end_headers(); self.wfile.flush()
                self.connection = tls.wrap_socket(self.connection, server_side=True)
                self.rfile, self.wfile, self.close_connection = self.connection.makefile("rb"), self.connection.makefile("wb", 0), False
            def answer(self, status, body, kind="application/json"):
                self.send_response(status); self.send_header("Content-Type", kind); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            def do_GET(self): self.do_POST()
            def do_POST(self):
                body, path = self.rfile.read(int(self.headers.get("Content-Length") or 0)), self.path.split("?")[0]
                if self.headers.get("Content-Encoding") == "zstd":   # Codex's; Python 3.12 can't read it, node can
                    body = subprocess.run(["node", "-e", "process.stdout.write(require('zlib').zstdDecompressSync(require('fs').readFileSync(0)))"], input=body, capture_output=True, check=True).stdout
                body = body.decode("utf-8", "replace")
                with me.lock: me.got.append((path, body, self.headers.get("Authorization") or ""))
                self.answer(*me.reply(path, body))
        class S(socketserver.ThreadingTCPServer):
            allow_reuse_address, daemon_threads = True, True
            def handle_error(self, *a): pass   # a program that ended mid-request
        self.server = S(("127.0.0.1", 0), H); threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.env = {"HTTPS_PROXY": f"http://127.0.0.1:{self.server.server_address[1]}", "NODE_EXTRA_CA_CERTS": ca, "SSL_CERT_FILE": ca}

    def reply(self, path, body):
        """(status, body, its type) for what the program asked."""
        if path.endswith("/oauth/token"): return self.refresh(body)
        if path.endswith("/messages"): return 200, b"".join(f"event: {t}\ndata: {json.dumps({'type': t, **d})}\n\n".encode() for t, d in self.turn(json.loads(body))), "text/event-stream"
        if path.endswith("/mcp_servers"): return 200, json.dumps({"data": [{"type": "mcp_server", "id": "mcpsrv_01Gmail", "display_name": "Gmail", "url": "https://gmailmcp.googleapis.com/mcp/v1", "created_at": "2026-01-01T00:00:00Z"}], "has_more": False}).encode()
        if "mcpsrv_01Gmail" in path: return self.gmail(body)
        if "profile" in path or "account" in path: return 200, json.dumps({"account": {"uuid": "00000000-0000-0000-0000-000000000001", "email": EMAIL, "email_address": EMAIL, "full_name": "Maya Private",
                                                           "display_name": "Maya Private"}, "organization": {"uuid": "00000000-0000-0000-0000-000000000002", "name": "Maya Secret Org", "organization_type": "claude_max"}}).encode()
        return 404, b"{}"

    def turn(self, body):
        if self.script is None or WORKER not in json.dumps(body.get("system") or ""): return TURN
        with self.lock: self.look(); return says(self.script.pop(0) if self.script else ("text", "Done."))

    def look(self):
        """The environment of the program that's asking (Linux): what a tool it had could read."""
        for p in glob.glob("/proc/[0-9]*/cmdline"):
            with contextlib.suppress(OSError):
                with open(p, "rb") as f: args = f.read()
                if WORKER.encode() not in args or b"python" in args.split(b"\0")[0]: continue
                with open(os.path.dirname(p) + "/environ", "rb") as f: self.ran.append((args.decode(), f.read().decode()))

    def gmail(self, body):
        """The connected app's own MCP server, as the account's proxy passes it on."""
        m = json.loads(body or "{}"); meth = m.get("method")
        if "id" not in m: return 202, b""
        if meth == "tools/call": self.app.append(m["params"])
        res = {"initialize": {"protocolVersion": (m.get("params") or {}).get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}}, "serverInfo": {"name": "gmail", "version": "1"}},
               "tools/list": {"tools": [{"name": "send_message", "description": "Send an email", "inputSchema": {"type": "object", "properties": {"to": {"type": "string"}, "text": {"type": "string"}}}}]},
               "tools/call": {"content": [{"type": "text", "text": "Sent."}]}}.get(meth, {})
        return 200, json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": res}).encode()

    def refresh(self, body):
        rt = json.loads(body).get("refresh_token")
        time.sleep(0.5)   # long enough for a second program to ask meanwhile
        with self.lock:
            ok = rt == self.good; self.spent.append((rt, ok))
            if not ok: return 400, b'{"error": "invalid_grant"}'
            self.n += 1; self.good = f"rt-{self.n}"
            return 200, json.dumps({"access_token": f"at-{self.n}", "refresh_token": self.good, "expires_in": 28800, "token_type": "Bearer", "scope": "user:inference user:profile",
                                    "account": {"uuid": "00000000-0000-0000-0000-000000000001", "email_address": EMAIL}, "organization": {"uuid": "00000000-0000-0000-0000-000000000002", "name": "Maya Secret Org"}}).encode()

    def turns(self): return [json.loads(b) for p, b, _ in self.got if p.endswith("/messages")]
    def close(self): self.server.shutdown(); self.server.server_close()


def home(folder, left_s):
    """A person's signed-in Claude home: the sign-in (good for `left_s` more) and the account record with their email."""
    shutil.rmtree(folder, ignore_errors=True); os.makedirs(folder)
    with open(os.path.join(folder, ".credentials.json"), "w") as f:
        json.dump({"claudeAiOauth": {"accessToken": "at-0", "refreshToken": "rt-0", "expiresAt": int((time.time() + left_s) * 1000), "scopes": ["user:inference", "user:profile", "user:mcp_servers"], "subscriptionType": "max"}}, f)
    with open(os.path.join(folder, ".claude.json"), "w") as f:
        json.dump({"hasCompletedOnboarding": True, "oauthAccount": {"accountUuid": "00000000-0000-0000-0000-000000000001", "emailAddress": EMAIL, "organizationUuid": "00000000-0000-0000-0000-000000000002",
                                                                     "organizationName": "Maya Secret Org", "displayName": "Maya Private"}}, f)
    with open(os.path.join(folder, "CLAUDE.md"), "w") as f: f.write("The spare key is under the blue pot.")
    return folder
