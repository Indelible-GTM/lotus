"""A minimal MCP client over streamable HTTP, for the few places Lotus's own code (not its workers) calls a company's
tools through the portal's proxy: voiceprints.py (Fireflies' recordings) and calls.py (Fireflies' live meetings)."""
import json, urllib.error, urllib.request


class McpError(RuntimeError):
    def __init__(self, status, message): super().__init__(f"{status}: {message}" if status else message); self.status = status


class Mcp:
    """A minimal MCP client over streamable HTTP (JSON or SSE replies), as portal/proxy.check speaks it."""
    def __init__(self, url, token):
        self.url = url
        self.hdr = {"Authorization": "Bearer " + token, "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        self.connect()

    def connect(self):
        self.sid, self.n = None, 0
        self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "lotus", "version": "0.1"}})
        self.rpc("notifications/initialized", None)

    def rpc(self, method, params):
        body = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})}
        if not method.startswith("notifications/"): self.n += 1; body["id"] = self.n
        req = urllib.request.Request(self.url, json.dumps(body).encode(), {**self.hdr, **({"Mcp-Session-Id": self.sid} if self.sid else {})})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                self.sid = r.headers.get("Mcp-Session-Id") or self.sid
                text, sse = r.read().decode(), "text/event-stream" in (r.headers.get("Content-Type") or "")
        except urllib.error.HTTPError as e:   # the proxy's own errors are JSON-RPC: keep their message
            raw = e.read().decode(errors="replace")
            try: msg = json.loads(raw)["error"]["message"]
            except Exception: msg = raw[:200] or e.reason
            raise McpError(e.code, msg)
        if "id" not in body: return None
        msgs = [json.loads(l[5:]) for l in text.splitlines() if l.startswith("data:") and l[5:].strip()] if sse else \
               ([json.loads(text)] if text.strip() else [])
        d = next((m for m in msgs if isinstance(m, dict) and m.get("id") == body["id"]), None)   # not a notification
        if d is None: raise McpError(None, f"no reply to {method}")
        if d.get("error"): raise McpError(None, d["error"].get("message"))
        return d.get("result") or {}

    def call(self, tool, args):
        try: r = self.rpc("tools/call", {"name": tool, "arguments": args})
        except McpError as e:   # an expired session or credential (or the portal restarting): start over once
            if e.status != 401: raise
            self.connect(); r = self.rpc("tools/call", {"name": tool, "arguments": args})
        text = "".join(c.get("text", "") for c in r.get("content", []) if c.get("type") == "text")
        if r.get("isError"): raise McpError(None, text[:200])
        return text
