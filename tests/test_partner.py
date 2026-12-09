"""Lotus on a design partner's machine (partner.py), with no SDK run: a config.json as the portal's /machine/<slug>/config
gives it (synced by machine/agent.py), and checks that each person's worker holds only their own tools, the machine key
is filled in only in memory, a machine without a portal config gets its prompt from team.py, and a worker can't reach someone
else's account.

    python3 tests/test_partner.py
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import json, os, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = tempfile.mkdtemp()
os.environ.update(LOTUS_HOME=HOME, LOTUS_PROXY_KEY="jpx_secret", LOTUS_COMPANY="acme")
sys.path.insert(0, ROOT)

results = []
def ok(cond, what):
    print(("PASS " if cond else "FAIL ") + what); results.append(bool(cond))

B, H = "https://portal.test", {"Authorization": "Bearer ${LOTUS_PROXY_KEY}"}
mcp = lambda who, tool: {"type": "http", "url": f"{B}/mcp/acme/{who}/{tool}", "headers": H}
tok = lambda who, tool: {"token_url": f"{B}/token/acme/{who}/{tool}", "headers": H}
CFG = {"env": {"LOTUS_COMPANY": "acme", "LOTUS_PORTAL": B, "ANTHROPIC_BASE_URL": f"{B}/anthropic/acme",
               "ANTHROPIC_API_KEY": "${LOTUS_PROXY_KEY}"},
       "model": "api-key", "company_info": {"slug": "acme", "name": "Acme", "domain": "acme.com"},
       "people": [{"name": "Ana Ruiz", "email": "ana@acme.com", "role": "CEO", "partner": True},
                  {"name": "Ben", "email": "ben@acme.com", "partner": True},
                  {"name": "Cy", "email": "cy@acme.com", "partner": False}],
       "company": {"fireflies": mcp("company", "fireflies")},
       "company_cli": {"slack-bot": tok("company", "slack-bot"), "doppler": tok("company", "doppler")},
       "workers": {"Ana Ruiz": {"mcp": {"linear": mcp("ana%20ruiz", "linear")}, "cli": {"google": tok("ana%20ruiz", "google"),
                                "github": tok("ana%20ruiz", "github")}, "claude_code": True},
                   "Ben": {"mcp": {}, "cli": {"google": tok("ben", "google")}, "claude_code": False},
                   "Cy": {"mcp": {}, "cli": {}, "claude_code": False}}}

import importlib, partner
partner = importlib.reload(partner)   # under unittest discover another test may have imported it with another LOTUS_HOME
try:
    partner.load(); ok(False, "LOTUS_HOME but no config.json yet: refuses to start")
except SystemExit as e:
    ok("isn't there yet" in str(e), "LOTUS_HOME but no config.json yet: refuses to start rather than run as some other company's")
home, partner.DIR = partner.DIR, None
ok(partner.load() is None, "no LOTUS_HOME: team.py has the company")
partner.DIR = home
os.makedirs(os.path.join(HOME, "company")); json.dump(CFG, open(os.path.join(HOME, "company", "config.json"), "w"))
p = partner.load()
ok(p and p.name == "Acme" and p.partners == ["Ana Ruiz", "Ben"], "config.json: the company and its partners")

# each worker holds only its person's tools, plus the company's
w = p.workers()
ok(set(w) == {"worker-ana-ruiz", "worker-ben", "worker-cy", "worker"}, "one worker per person, and one for the room")
servers = lambda a: {k for d in (w[a].mcpServers or []) for k in d}
ok(servers("worker-ana-ruiz") == {"linear", "fireflies"} and servers("worker-ben") == {"fireflies"} and servers("worker") == {"fireflies"},
   "MCP servers: Ana's Linear only on Ana's worker; Fireflies on everyone's")
ana = w["worker-ana-ruiz"].prompt
ok("/token/acme/ana%20ruiz/google" in ana and "/token/acme/ben/" not in ana and "cloud_session.py" in ana and "--as 'Ana Ruiz'" in ana,
   "Ana's worker: her Google and GitHub tokens, Claude Code as her, nothing of Ben's")
ok("cloud_session" not in w["worker-ben"].prompt and "gws" in w["worker-ben"].prompt and "gws" not in w["worker"].prompt,
   "Ben's worker: no Claude Code (not signed in); the room's worker: no one's Google")
hdr = w["worker-ana-ruiz"].mcpServers[0]
ok(all(v["headers"]["Authorization"] == "Bearer jpx_secret" for d in w["worker-ana-ruiz"].mcpServers for v in d.values())
   and "jpx_secret" not in open(os.path.join(HOME, "company", "config.json")).read() and "jpx_secret" not in ana,
   "the machine key fills the MCP headers in memory only: not on disk, not in a prompt")
ok(p.env() == {"ANTHROPIC_BASE_URL": f"{B}/anthropic/acme", "ANTHROPIC_API_KEY": "jpx_secret"}, "Claude through the portal with the API-key choice")

# the guard: a worker can't reach someone else's account, even when told to
g = lambda agent, cmd: p.guard({"agent_id": "a1", "agent_type": agent, "tool_name": "Bash", "tool_input": {"command": cmd}})
ok(g("worker-ana-ruiz", f"curl -H x {B}/token/acme/ana%20ruiz/google") is None, "Ana's worker may fetch Ana's token")
ok(g("worker-ana-ruiz", f"curl {B}/token/acme/company/doppler") is None, "...and the company's")
ok(g("worker-ben", f"curl {B}/token/acme/ana%20ruiz/google"), "Ben's worker can't fetch Ana's Google token")
ok(g("worker", f"curl {B}/mcp/acme/ben/linear"), "the room's worker can't reach Ben's MCP servers")
ok(g("worker-ben", "python3 machine/cloud_session.py --as 'Ana Ruiz' --repo a/b x") and g("worker", "cloud_session.py --as Ben x"),
   "Claude Code only as the worker's own person")
ok(g("worker-ana-ruiz", "python3 machine/cloud_session.py --as 'Ana Ruiz' --repo a/b x") is None, "Ana's worker starts a session as Ana")
ok(g("worker-ben", "ls ~/.lotus/claude-profiles/ana-ruiz"), "no reaching into someone's Claude Code profile")
ok(p.guard({"tool_name": "Bash", "tool_input": {"command": f"curl {B}/token/acme/ben/google"}}) is None, "the listener itself isn't a worker: it acts for everyone (its prompt says whose account)")
ok(g("general-purpose", f"curl {B}/token/acme/ben/google") and g("general-purpose", f"curl {B}/token/acme/company/doppler") is None,
   "an agent a worker spawned counts as the room's: no one's own tokens")
twins = partner.Partner({**CFG, "people": [{"name": "Jo Smith"}, {"name": "Jo-Smith"}]}).agent_names()
ok(len(twins) == 3 and set(twins.values()) == {"Jo Smith", "Jo-Smith", None}, "two names with the same slug get their own workers")

# prompts: from team.py without a portal config (tests/team.json); a partner's filled in
text = open(os.path.join(ROOT, "listener_prompt.md")).read()
legacy = partner.listener_prompt(None, text)
ok("{{" not in legacy and legacy.startswith("Your name is Lotus. You are listening in on the Acme office: Maya, Theo and Lena, "
   "the three partners, and anyone else in the room. You work out of acme.\n\nacme's CLAUDE.md is loaded"),
   "no portal config: the listener prompt is filled in from team.json")
s = partner.listener_prompt(p, text)
ok("Acme office: Ana Ruiz (CEO) and Ben, who work here; Lotus also acts for Cy" in s and "Maya" not in s
   and "{{" not in s and "`worker-ben` for Ben" in s, "a partner's prompt: their people, not team.json's, whose worker is whose")
ok("belongs in Linear" in s, "Linear issues stay when someone connected Linear")
# quick things the listener does itself: everyone's command-line accounts, each under its owner's name; apps that are
# one person's stay with that person's worker
q = s[s.index("## Doing a quick thing yourself"):]
ok(f"Ana Ruiz's {B}/token/acme/ana%20ruiz/google" in q and f"Ben's {B}/token/acme/ben/google" in q
   and f"the company's {B}/token/acme/company/slack-bot" in q and "GOOGLE_WORKSPACE_CLI_TOKEN" in q and "never anyone else's" in q,
   "the listener's own commands: each person's Google and the company's Slack bot, by whose they are")
ok("Ana Ruiz: linear" in q and "jpx_secret" not in q and "Ben:" not in q.split("Apps connected")[1].split("\n")[0],
   "...Ana's Linear only from her worker; the machine key isn't in the prompt")
ok("Quick things you do yourself" in legacy and "Quick things you do yourself" in s and "## Doing a quick thing yourself" not in legacy
   and "goes back to that worker as a message" in s and "Never tell a worker to wait" in s,
   "both prompts: quick things itself, follow-ups to the same worker, no worker waits on another")
ok(all(partner.team.WORKER_RULES in a.prompt for a in p.workers().values()) and "last resort" not in p.workers()["worker-ben"].prompt,
   "every worker: code before a screen, never wait for another worker, follow-ups carry on")
del CFG["workers"]["Ana Ruiz"]["mcp"]["linear"]
ok("belongs in Linear" not in partner.listener_prompt(partner.Partner(CFG), text), "...and go when nobody did")
ga = partner.gate_assistant(p)
ok("the Acme office, where Ana Ruiz and Ben work" in ga and "Maya" not in ga, "the gate hears whose office it is")

# transcripts: workers are told where the office's conversations are and how to search them
os.environ["LOTUS_TRANSCRIPTS_DIR"] = os.path.join(HOME, "company", "transcripts")
wp = partner.Partner(CFG).workers()["worker-ben"].prompt
ok(f"{HOME}/company/transcripts/YYYY-MM/" in wp and "grep -ril" in wp, "workers know where transcripts are and how to grep them")

# calls on a partner's machine: Fireflies through the portal, the alert through the company's Slack bot
import calls, urllib.request
CFG["company_info"]["alert_channel"] = "#lotus-alerts"
pp = partner.Partner(CFG)
real_load, real_open = partner.load, urllib.request.urlopen
partner.load = lambda: pp
asked = []
class FakeFF:
    def call(self, tool, args):
        asked.append((tool, args)); return "Active meetings:\n- Weekly sync with Acme (https://meet.google.com/abc-defg-hij) organizer ana@acme.com"
pp.mcp = lambda tool: FakeFF() if tool == "fireflies" else None
calls.EMAILS.update({"Ana Ruiz": "ana@acme.com"})
active = calls.fireflies(["ana@acme.com"])
call = {"link": "https://meet.google.com/abc-defg-hij?authuser=0", "title": "Weekly sync with Acme"}
ok(asked == [("fireflies_get_active_meetings", {"email": "ana@acme.com"})] and calls.in_meeting(call, active),
   "Fireflies' live meetings through the portal; the call is found by its link")
ok(not calls.in_meeting(call, [{"raw": "No active meetings found"}]), "...and not when there are none")
ok(not calls.in_meeting({**call, "link": "https://zoom.us/j/999"}, active), "a call with a link isn't matched by a similar title")
try:
    calls.invite(call, None); ok(False, "invite refused")
except RuntimeError as e:
    ok("invite it" in str(e), "no notetaker invite through MCP: the alert tells a person to invite it")
sent = []
pp.token = lambda tool, person=None: "xoxb-test" if tool == "slack-bot" else None
class R:
    def __init__(self): pass
    def read(self): return b'{"ok": true}'
    def __enter__(self): return self
    def __exit__(self, *a): pass
urllib.request.urlopen = lambda req, timeout=None: (sent.append(req), R())[1]
try:
    calls.post("Fireflies isn't in the call")
finally:
    urllib.request.urlopen = real_open
body = json.loads(sent[0].data) if sent else {}
ok(body.get("channel") == "#lotus-alerts" and sent[0].get_header("Authorization") == "Bearer xoxb-test",
   "the alert goes to the company's chosen channel as its Lotus bot")
partner.load = real_load

# the tools folder and the missing-tool log: in every worker's prompt, and the gap command passes the guard
os.environ["LOTUS_TOOLS"] = "/data/tools"
w = p.workers()
ana, room = w["worker-ana-ruiz"].prompt, w["worker"].prompt
ok("/data/tools/TOOLS.md" in ana and "npm install -g" in ana and "never put a key" in ana and "/data/tools/TOOLS.md" in room,
   "tools folder: every worker knows where added tools live, how to add one, and that keys never go there")
ok("gap.py --person 'Ana Ruiz' --wanted" in ana and "gap.py --wanted" in room, "missing-tool log: Ana's worker records as Ana; the room's as no one")
gap_cmd = "python3 /app/machine/gap.py --person 'Ana Ruiz' --wanted 'signups' --missing 'PostHog'"
ok(p.guard({"agent_id": "a1", "agent_type": "worker-ana-ruiz", "tool_name": "Bash", "tool_input": {"command": gap_cmd}}) is None,
   "the guard lets a worker record a gap")
del os.environ["LOTUS_TOOLS"]
ok("TOOLS.md" not in p.workers()["worker-ana-ruiz"].prompt, "no tools folder (the mini): nothing about it in the prompt")

# pasted API keys: the company's on every worker, a person's only on theirs; the guard keeps Ben off Ana's
p.cfg["company_keys"] = {"VERCEL_TOKEN": {"token_url": f"{B}/token/acme/company/key-VERCEL_TOKEN", "headers": H, "about": "Acme's Vercel"}}
p.cfg["workers"]["Ana Ruiz"]["keys"] = {"POSTHOG_API_KEY": {"token_url": f"{B}/token/acme/ana%20ruiz/key-POSTHOG_API_KEY", "headers": H, "about": "her PostHog"}}
w = p.workers()
ana, ben = w["worker-ana-ruiz"].prompt, w["worker-ben"].prompt
ok("VERCEL_TOKEN: Acme's Vercel" in ana and "POSTHOG_API_KEY: her PostHog" in ana and "key-POSTHOG_API_KEY" in ana,
   "Ana's worker: the company's key and her own, each with what it's for")
ok("VERCEL_TOKEN" in ben and "POSTHOG" not in ben and "VERCEL_TOKEN" in w["worker"].prompt, "Ben's and the room's: the company's key only")
steal = f"curl -sf -H 'Authorization: Bearer $LOTUS_PROXY_KEY' {B}/token/acme/ana%20ruiz/key-POSTHOG_API_KEY"
ok(p.guard({"agent_id": "b1", "agent_type": "worker-ben", "tool_name": "Bash", "tool_input": {"command": steal}}) is not None,
   "the guard stops Ben's worker fetching Ana's key")

# Tailscale: only when the machine is on the tailnet; a person's devices only for that person
os.environ["LOTUS_TAILNET"] = "1"
w = p.workers()
ok("tailscale status" in w["worker-ana-ruiz"].prompt and "Ana Ruiz's, not anyone else's" in w["worker-ana-ruiz"].prompt
   and "never a person's own laptop" in w["worker"].prompt, "tailnet: workers know how to reach devices, and whose")
del os.environ["LOTUS_TAILNET"]
ok("mac.py" in w["worker-ana-ruiz"].prompt and "Never type a password" in w["worker-ana-ruiz"].prompt
   and "is the last resort" in w["worker-ana-ruiz"].prompt and "usually has an API" in w["worker-ana-ruiz"].prompt,
   "tailnet: computer use on a Mac as the last resort, after a command or an API, with its limits")
os.environ["LOTUS_TAILNET"] = "1"
ok("tailscale status" in p.quick() and "goes to their worker" in p.quick(), "tailnet: the listener may run a command on a person's Mac; the screen is their worker's")
del os.environ["LOTUS_TAILNET"]
ok("tailscale" not in p.workers()["worker-ana-ruiz"].prompt, "no tailnet: nothing about it")

print(f"\n{sum(results)}/{len(results)} passed")
for k in ("LOTUS_HOME", "LOTUS_PROXY_KEY", "LOTUS_COMPANY"): os.environ.pop(k, None)
importlib.reload(partner)   # leave no partner machine behind for the tests discover runs next
if __name__ == "__main__": sys.exit(0 if all(results) else 1)
assert all(results), "a check above failed"   # under unittest discover, a failure fails the import
