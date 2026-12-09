"""The machine scripts (machine/cloud_session.py, machine/agent.py) without Claude Code or GitHub: their parsers against
samples of Claude Code's real output (captured 2026-11-11), the repo stub against a local repo standing in for GitHub,
the token kept off git's command line, the profile setup, and the per-repo lock.

    python3 tests/test_machine.py
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import json, os, subprocess, sys, tempfile, threading, time

TMP = tempfile.mkdtemp()
os.environ.update(LOTUS_REPO_STUBS=os.path.join(TMP, "stubs"), LOTUS_CLAUDE_PROFILES=os.path.join(TMP, "profiles"),
                  LOTUS_GIT_BASE="file://" + os.path.join(TMP, "github"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "machine"))
import cloud_session as cs  # noqa: E402
import agent  # noqa: E402

results = []
def ok(cond, what):
    print(("PASS " if cond else "FAIL ") + what); results.append(bool(cond))


# ---- parsers, on Claude Code's own output ----
started = (b"\x1b[?25l\x1b[2K Created cloud session: Lotus README summary\r\n"
           b"View: \x1b]8;;https://claude.ai/code/session_01ABCDEFGHJKMNPQRSTVWXYZ?from=cli\x07"
           b"https://claude.ai/code/session_01ABCDEFGHJKMNPQRSTVWXYZ?from=cli&m=0\x1b]8;;\x07\r\n")
m = cs.SESSION.search(cs.ANSI.sub(b"", started).decode())
ok(m and m.group(0) == "https://claude.ai/code/session_01ABCDEFGHJKMNPQRSTVWXYZ", "session link found in the CLI's output")

trust = b"\x1b[1mQuick\x1b[1Csafety\x1b[1Ccheck:\x1b[1CIs\x1b[1Cthis\x1b[1Ca\x1b[1Cproject...\r\n\xe2\x9d\xaf No,\x1b[1Cexit\r\n  Yes,\x1b[1CI\x1b[1Ctrust\x1b[1Cthis\x1b[1Cfolder"
txt = cs.ANSI.sub(b"", trust).decode()
ok("trustthisfolder" in "".join(txt.split()).lower(), "trust prompt recognised though the TUI draws it without spaces")

login = (b"Opening browser to sign in\xe2\x80\xa6\r\nIf the browser didn't open, visit: \x1b]8;;https://claude.com/cai/oauth/authorize?code=true"
         b"&client_id=abc&state=s1\x07https://claude.com/cai/oauth/authorize?code=true&client_id=abc&state=s1\x1b]8;;\x07\r\n"
         b"Paste code here if prompted > ")
t = cs.ANSI.sub(b"", login).decode()
u = agent.LOGIN_URL.search(t)
ok(u and u.group(0) == "https://claude.com/cai/oauth/authorize?code=true&client_id=abc&state=s1" and "paste code" in t.lower(),
   "sign-in link and the paste prompt found")

# ---- the repo stub, against a local repo standing in for GitHub ----
src = os.path.join(TMP, "work"); bare = os.path.join(TMP, "github", "acme", "app.git")
run = lambda *a, cwd=None: subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout
os.makedirs(src); run("git", "init", "-q", "-b", "trunk", cwd=src)
for i in range(3): open(os.path.join(src, f"f{i}.txt"), "w").write("x" * 1000)
run("git", "add", ".", cwd=src); run("git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "one", cwd=src)
os.makedirs(os.path.dirname(bare)); run("git", "clone", "-q", "--bare", src, bare)
with cs.locked(cs.stub_dir("acme/app")):
    d = cs.stub("acme/app")
ok(run("git", "symbolic-ref", "--short", "HEAD", cwd=d).strip() == "trunk", "stub is on the repo's default branch (found, not assumed)")
ok(run("git", "status", "--porcelain", cwd=d).strip() == "" and not [f for f in os.listdir(d) if f != ".git"],
   "stub has no files on disk and git calls it clean")
ok(run("git", "rev-parse", "HEAD", cwd=d) == run("git", "rev-parse", "HEAD", cwd=src), "stub's branch is at the repo's commit")

# ---- the GitHub token never appears on git's command line ----
seen = []
real = subprocess.run
subprocess.run = lambda args, **kw: (seen.append((args, kw.get("env", {}))), real(args, **kw))[1]
try:
    cs.git(["--version"], TMP, token="ghs_SECRET123")   # gitleaks:allow (a stand-in token)
finally:
    subprocess.run = real
args, env = seen[0]
ok(not any("SECRET" in a for a in args) and any("Basic" in v for k, v in env.items() if k.startswith("GIT_CONFIG_VALUE")),
   "token goes in through git's environment, not argv")

# ---- profile setup: first run done once, folder trusted, no rewrite when nothing changes ----
prof = cs.profile("Ana Ruiz"); os.makedirs(prof)
json.dump({"oauthAccount": {"emailAddress": "ana@acme.com"}}, open(os.path.join(prof, ".claude.json"), "w"))
cs.ready(prof)
c = json.load(open(os.path.join(prof, ".claude.json")))
ok(c.get("hasCompletedOnboarding") and c["oauthAccount"]["emailAddress"] == "ana@acme.com", "first-run marked done, other keys kept")
cs.ready(prof, d)
ok(json.load(open(os.path.join(prof, ".claude.json")))["projects"][d]["hasTrustDialogAccepted"], "stub folder trusted")
before = os.stat(os.path.join(prof, ".claude.json")).st_mtime_ns; time.sleep(0.01)
cs.ready(prof, d)
ok(os.stat(os.path.join(prof, ".claude.json")).st_mtime_ns == before, "no write when nothing would change")
ok(prof.endswith("/ana-ruiz"), "profile folder name is safe")

# ---- not signed in: a clear message, not a stuck sign-in prompt ----
try:
    cs.start("Ana Ruiz", "acme/app", "task")
    ok(False, "unsigned profile refused")
except RuntimeError as e:
    ok("hasn't signed in" in str(e), "an abandoned sign-in (folder, no login) is refused with a clear message")

# ---- one start at a time per repo ----
order = []
def hold(n):
    with cs.locked(cs.stub_dir("acme/app")):
        order.append(("in", n)); time.sleep(0.3); order.append(("out", n))
ts = [threading.Thread(target=hold, args=(i,)) for i in range(2)]
[t.start() for t in ts]; [t.join() for t in ts]
ok(order[0][0] == "in" and order[1][0] == "out" and order[2][0] == "in", "starts on the same repo wait for each other")

print(f"\n{sum(results)}/{len(results)} passed")
if __name__ == "__main__": sys.exit(0 if all(results) else 1)
assert all(results), "a check above failed"   # under unittest discover, a failure fails the import
