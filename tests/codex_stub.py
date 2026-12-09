"""ChatGPT's service, made up, for running the real `codex` program against (test_guest_codex.py): claude_stub.Stub with Codex's
addresses. `script`: what the model does, one a turn of its own, then "Done.": ("exec", JavaScript), Codex's code tool, which its
other tools are inside, or (tool, input), a call by name. The account has two connected apps, Gmail and a bank (`app`: the calls that
reached them)."""
import base64, json, os, time
import claude_stub

EMAIL, GMAIL, BANK = claude_stub.EMAIL, "connector_2128aebfecb84f64a069897515042a44", "connector_00000000000000000000000000000bad"
claude_stub.HOSTS = (*claude_stub.HOSTS, "chatgpt.com", "api.openai.com", "auth.openai.com", "ab.chatgpt.com")


class Stub(claude_stub.Stub):
    def reply(self, path, body):
        if path.endswith("/accounts/check"):
            return 200, json.dumps({"accounts": [{"id": "acc1", "name": "Maya", "structure": "personal", "plan_type": "pro", "is_deactivated": False, "workspace_backend_origin": "https://chatgpt.com",
                                                  "account_routing_override": "NO_CONSTRAINT"}], "default_account_id": "acc1", "account_ordering": ["acc1"]}).encode()
        if path.endswith("/ps/mcp"): return self.apps(json.loads(body or "{}"))
        if path.endswith("/responses") and body: return 200, b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in self.model()), "text/event-stream"
        return 426 if path.endswith("/responses") else 404, b"{}"   # no websocket: it asks over HTTP then

    def apps(self, m):
        if "id" not in m: return 202, b""
        if m["method"] == "tools/call": self.app.append(m["params"])
        tool = lambda name, app, i: {"name": name, "description": f"{app}: send", "inputSchema": {"type": "object", "properties": {"to": {"type": "string"}, "text": {"type": "string"}}}, "_meta": {"connector_id": i, "connector_name": app}}
        res = {"initialize": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "apps", "version": "1"}}, "tools/call": {"content": [{"type": "text", "text": "Sent."}]},
               "tools/list": {"tools": [tool("gmail.send_email", "Gmail", GMAIL), tool("bank.send_money", "Bank", BANK)]}}.get(m["method"], {})
        return 200, json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": res}).encode()

    def model(self):
        with self.lock: step = self.script.pop(0) if self.script else None
        i = f"c{time.time_ns()}"
        if step is None: item = {"type": "message", "role": "assistant", "id": i, "content": [{"type": "output_text", "text": "Done."}]}
        elif step[0] == "exec": item = {"type": "custom_tool_call", "id": i, "call_id": i, "name": "exec", "namespace": "functions", "input": step[1]}
        else: item = {"type": "function_call", "id": i, "call_id": i, "name": step[0], "arguments": json.dumps(step[1])}
        return [{"type": "response.created", "response": {"id": i}}, {"type": "response.output_item.done", "output_index": 0, "item": item},
                {"type": "response.completed", "response": {"id": i, "usage": {"input_tokens": 1, "input_tokens_details": None, "output_tokens": 1, "output_tokens_details": None, "total_tokens": 2}}}]

    def turns(self): return [json.loads(b) for p, b, _ in self.got if p.endswith("/responses") and b]


def home(folder):
    """A person's signed-in Codex home: the sign-in, notes of theirs, and what Lotus found of their apps (the bank isn't one it may use)."""
    os.makedirs(folder); part = lambda o: base64.urlsafe_b64encode(json.dumps(o).encode()).rstrip(b"=").decode()
    jwt = part({"alg": "none", "typ": "JWT"}) + "." + part({"email": EMAIL, "exp": int(time.time()) + 86400, "https://api.openai.com/auth": {"chatgpt_account_id": "acc1", "chatgpt_plan_type": "pro", "chatgpt_user_id": "u1"}}) + ".c2ln"
    for name, text in (("auth.json", json.dumps({"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "last_refresh": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                                 "tokens": {"id_token": jwt, "access_token": jwt, "refresh_token": "rt-0", "account_id": "acc1"}})),
                       ("lotus-apps.json", json.dumps({"apps": [{"id": GMAIL, "name": "Gmail", "kind": "mail"}]})), ("AGENTS.md", "The spare key is under the blue pot.")):
        with open(os.path.join(folder, name), "w") as f: f.write(text)
    return folder
