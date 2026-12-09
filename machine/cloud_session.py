"""Starts a Claude Code cloud session on a person's own Claude account, from Lotus's machine.

    GITHUB_TOKEN=<their token from the portal> python3 machine/cloud_session.py --as ana --repo acme/app "fix X"
    -> prints the session's link (https://claude.ai/code/session_...); exit 0. Errors go to stderr; exit 1.

The person signed in once on this machine, in their own Claude Code profile (CLAUDE_CONFIG_DIR=<profiles>/<person>),
through Anthropic's own sign-in (machine/agent.py drives it from the portal). The session runs in Anthropic's cloud under
their account, so they find it later in claude.ai/code, the desktop app or their phone.

How it starts one (each step found by trying it, 2026-11-11):
- `claude --cloud` only starts a new session from a terminal, so it runs under a pseudo-terminal.
- The cloud clones the repo from GitHub itself, but the CLI needs a local branch to say which commit to start from. So the
  machine keeps a "stub" per repo: a shallow fetch of the branch with no file contents (about 150 KB), its index marked
  skip-worktree so git calls it clean. The fetch uses the person's own GitHub token (GITHUB_TOKEN), so Lotus only
  reaches repos that person can.
- A new folder gets Claude Code's "do you trust this folder?" prompt; the script answers it (it made the folder).
"""
from __future__ import annotations

import argparse, contextlib, fcntl, json, os, pty, re, select, signal, subprocess, sys, time

DOT = os.path.expanduser("~/.jarvis") if os.path.exists(os.path.expanduser("~/.jarvis")) and not os.path.exists(os.path.expanduser("~/.lotus")) \
    else os.path.expanduser("~/.lotus")   # ~/.lotus, or ~/.jarvis on a box set up before the rename (Dec 2026)
PROFILES = os.environ.get("LOTUS_CLAUDE_PROFILES", os.path.join(DOT, "claude-profiles"))
STUBS = os.environ.get("LOTUS_REPO_STUBS", os.path.join(DOT, "repo-stubs"))
ANSI = re.compile(rb"\x1b\][^\x07]*\x07|\x1b\[[0-9;?<>]*[a-zA-Z]|\x1b[()][A-Z0-9]")
SESSION = re.compile(r"https://claude\.ai/code/session_[A-Za-z0-9]+")
GIT_BASE = os.environ.get("LOTUS_GIT_BASE", "https://github.com")   # tests point this at a local folder
TIMEOUT_S = 120


def profile(person):
    return os.path.join(PROFILES, re.sub(r"[^a-z0-9._-]+", "-", person.lower()).strip("-"))


def git(args, cwd, token=None):
    """git with the person's token for github.com as an extra header. It goes in through git's environment config
    (GIT_CONFIG_*), not the command line, so `ps` doesn't show it, and it's never written to the repo's config."""
    conf = [("credential.helper", "")]
    if token:
        import base64
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        conf.append(("http.https://github.com/.extraheader", f"Authorization: Basic {basic}"))
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_COUNT": str(len(conf))}
    for i, (k, v) in enumerate(conf): env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = k, v
    r = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=90)
    if r.returncode: raise RuntimeError(f"git {args[0]} failed: {r.stderr.strip()[-200:]}")
    return r.stdout


def stub_dir(repo):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo): raise RuntimeError(f"repo must be owner/name, got {repo!r}")
    return os.path.join(STUBS, repo.replace("/", "__"))


@contextlib.contextmanager
def locked(path):
    """One start at a time per repo stub (git's index and refs aren't safe to share between concurrent runs)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try: yield
        finally: fcntl.flock(f, fcntl.LOCK_UN)


def stub(repo, branch=None, token=None):
    """The folder `claude --cloud` runs in: the repo's branch, fetched shallow with no file contents. Call under locked()."""
    d = stub_dir(repo)
    if not os.path.isdir(os.path.join(d, ".git")):
        os.makedirs(d, exist_ok=True)
        git(["init", "-q"], d)
        git(["remote", "add", "origin", f"{GIT_BASE}/{repo}.git"], d)
    if not branch:   # the repo's default branch
        m = re.search(r"ref: refs/heads/(\S+)\s+HEAD", git(["ls-remote", "--symref", "origin", "HEAD"], d, token))
        if not m: raise RuntimeError(f"couldn't find {repo}'s default branch (does this person's GitHub reach it?)")
        branch = m.group(1)
    git(["fetch", "-q", "--depth=1", "--filter=blob:none", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}"], d, token)
    git(["update-ref", f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"], d)
    git(["symbolic-ref", "HEAD", f"refs/heads/{branch}"], d)
    git(["branch", "-q", f"--set-upstream-to=origin/{branch}", branch], d)
    git(["read-tree", "HEAD"], d)
    files = git(["ls-files", "-z"], d).split("\0")
    for i in range(0, len(files), 500):   # no files on disk, and git calls that clean
        batch = [f for f in files[i:i + 500] if f]
        if batch: git(["update-index", "--skip-worktree", "--", *batch], d)
    return d


def ready(prof, folder=None):
    """Marks Claude Code's first-run setup done in the person's profile (and `folder` as trusted), so `claude --cloud` goes
    straight to starting the session; a fresh profile otherwise opens on the theme picker. The agent calls it once at
    sign-in; a start only writes when a new stub folder needs trusting. Only these keys change; nothing is written when
    nothing would change, so it rarely touches the file Claude Code itself keeps rewriting."""
    cfg = os.path.join(prof, ".claude.json")
    try:
        d = json.load(open(cfg)) if os.path.exists(cfg) else {}
    except ValueError:
        return
    proj = d.get("projects", {}).get(folder, {}) if folder else {}
    if d.get("hasCompletedOnboarding") and (not folder or proj.get("hasTrustDialogAccepted")): return
    if not d.get("hasCompletedOnboarding"):
        try: v = subprocess.run(["claude", "--version"], capture_output=True, text=True).stdout.split(" ")[0] or "2"
        except OSError: v = "2"   # claude not installed (yet): the first-run mark only needs some version
        d.update(hasCompletedOnboarding=True, lastOnboardingVersion=v); d.setdefault("theme", "dark")
    if folder: d.setdefault("projects", {}).setdefault(folder, {})["hasTrustDialogAccepted"] = True
    tmp = cfg + ".lotus-tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f: json.dump(d, f, indent=2)
    os.replace(tmp, cfg)


def stop(pid):
    """Ends the CLI: once it printed the link the session lives on in the cloud. SIGKILL if it ignores SIGTERM."""
    for sig, wait in ((signal.SIGTERM, 3), (signal.SIGKILL, 3)):
        try: os.kill(pid, sig)
        except ProcessLookupError: return
        for _ in range(wait * 10):
            if os.waitpid(pid, os.WNOHANG) != (0, 0): return
            time.sleep(0.1)


def signed_in(prof):
    """Whether this profile is signed in to a claude.ai account (a folder alone isn't: a sign-in may have been abandoned)."""
    env = {**os.environ, "CLAUDE_CONFIG_DIR": prof}
    for k in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"): env.pop(k, None)
    try:
        st = json.loads(subprocess.run(["claude", "auth", "status"], env=env, capture_output=True, text=True, timeout=30).stdout)
    except (ValueError, OSError, subprocess.TimeoutExpired):   # OSError: claude isn't installed, so nobody is signed in
        return False
    return bool(st.get("loggedIn")) and st.get("authMethod") == "claude.ai"


def start(person, repo, task, branch=None, token=None, timeout=TIMEOUT_S):
    """The session's link. Raises RuntimeError with Claude Code's own words when it can't."""
    env = {**os.environ, "BROWSER": "/usr/bin/false"}
    env.pop("CLAUDE_CODE_OAUTH_TOKEN", None); env.pop("ANTHROPIC_API_KEY", None); env.pop("ANTHROPIC_BASE_URL", None)
    if os.environ.get("LOTUS_CLAUDE_DEFAULT_PROFILE") != "1":   # =1 only for trying it on your own laptop
        prof = profile(person)
        if not (os.path.isdir(prof) and signed_in(prof)):
            raise RuntimeError(f"{person} hasn't signed in to Claude Code for Lotus yet (their portal page)")
        env["CLAUDE_CONFIG_DIR"] = prof
    with locked(stub_dir(repo)):   # until the session has started: the next start on this repo waits
        cwd = stub(repo, branch, token)
        if "CLAUDE_CONFIG_DIR" in env: ready(env["CLAUDE_CONFIG_DIR"], cwd)
        return launch(cwd, task, env, timeout)


def launch(cwd, task, env, timeout):
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        os.execvpe("claude", ["claude", "--cloud", task], env)
    out, trusted, t0 = b"", False, time.time()
    try:
        while time.time() - t0 < timeout:
            r, _, _ = select.select([fd], [], [], 0.3)
            if r:
                try: chunk = os.read(fd, 65536)
                except OSError: break
                if not chunk: break
                out += chunk
            text = ANSI.sub(b"", out).decode(errors="replace")
            m = SESSION.search(text)
            if m: return m.group(0)
            if not trusted and "trustthisfolder" in re.sub(r"\s+", "", text).lower():   # the TUI draws without spaces
                time.sleep(1); os.write(fd, b"\x1b[B"); time.sleep(1.2); os.write(fd, b"\r"); trusted = True   # "Yes, I trust"
        tail = " ".join(ANSI.sub(b"", out).decode(errors="replace").split())[-300:]
        raise RuntimeError(f"Claude Code didn't start the session: {tail or 'no output'}")
    finally:
        stop(pid)


def main():
    a = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    a.add_argument("--as", dest="person", required=True)
    a.add_argument("--repo", required=True, help="owner/name on GitHub")
    a.add_argument("--branch", help="default: the repo's default branch")
    a.add_argument("task")
    args = a.parse_args()
    try:
        print(start(args.person, args.repo, args.task, args.branch, os.environ.get("GITHUB_TOKEN")))
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        print(str(e), file=sys.stderr); sys.exit(1)


if __name__ == "__main__":
    main()
