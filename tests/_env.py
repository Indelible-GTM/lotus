"""Imported first by every test: the tests run against a made-up team (tests/team.json), never a deployment's own, and never
reach the real `claude` or `codex` on the machine, signed in to someone's account: both are a stub that refuses, unless a
test brings its own fake or a live run is asked for (LOTUS_LIVE_CLAUDE, LOTUS_LIVE_CODEX)."""
import atexit, os, shutil, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["LOTUS_TEAM"] = os.path.join(HERE, "team.json")
if not (os.environ.get("LOTUS_LIVE_CLAUDE") or os.environ.get("LOTUS_LIVE_CODEX")):
    os.environ["LOTUS_CLAUDE_BIN"] = os.environ["LOTUS_CODEX_BIN"] = os.path.join(HERE, "no_program.sh")
calls_dir = os.environ["LOTUS_CALLS_DIR"] = tempfile.mkdtemp(prefix="lotus-calls-")   # each process's own: a room waits for a call that's on
atexit.register(lambda pid=os.getpid(): pid == os.getpid() and shutil.rmtree(calls_dir, ignore_errors=True))
