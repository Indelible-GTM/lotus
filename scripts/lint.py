#!/usr/bin/env python3
"""The code checks, as CI runs them: ruff with ruff.toml, then that the files excused from its dropped-task rule (RUF006) only get better.

    uv run --no-project --with ruff==0.17.6 python scripts/lint.py   (or: pip install ruff==0.17.6 && python scripts/lint.py)

LEFT is the files other work was changing when the rule came in (Dec 8), and how many dropped background tasks each still has.
More fails: start the task with background.start. Fewer fails too, until the number here is lowered, so it can't creep back up.
At 0, take the file out. Never raise a number or add a file.
- The relay's image ships relay.py alone: before relay.py imports background, copy background.py in relay/Dockerfile, or the
  relay won't start.
- ruff sees only a task started on a line of its own. It misses ensure_future(...).add_done_callback(...) and one started in a
  lambda (call.py has one of each), so look for those before calling a file done.
"""
import collections, importlib.util, json, os, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
LEFT = {"board.py": 1, "call.py": 10, "claude_brain.py": 2, "codex_brain.py": 1, "listener.py": 7, "relay/relay.py": 4, "relay_bridge.py": 13}


def ruff(*args): return subprocess.run([sys.executable, "-m", "ruff", "check", "--no-cache", *args], cwd=ROOT, stdout=subprocess.PIPE, text=True)


def problems(found, left):
    """What is wrong with the excused files: `found` and `left` as {file: dropped tasks}."""
    out = []
    for f, n in sorted(left.items()):
        if found.get(f, 0) > n: out.append(f"{f}: {found[f]} background tasks nobody keeps, {n} allowed. Start the new one with background.start")
        elif found.get(f, 0) < n: out.append(f"{f}: down to {found.get(f, 0)} from {n}. Lower its number in scripts/lint.py" + ("" if found.get(f) else ", or rather take it out"))
    return out


def main():
    if not importlib.util.find_spec("ruff"): print(__doc__.split("\n\n")[1].strip()); return 2   # no ruff here: how to run it with one
    r = ruff(".", *(f"--extend-per-file-ignores={f}:RUF006" for f in LEFT)); print(r.stdout, end="")
    if r.returncode not in (0, 1): return r.returncode   # ruff itself failed, and said why
    c = ruff("--isolated", "--ignore-noqa", "--select", "RUF006", "--output-format", "json", *sorted(LEFT))
    if c.returncode not in (0, 1): return c.returncode
    found = collections.Counter(os.path.relpath(x["filename"], ROOT) for x in json.loads(c.stdout))
    bad = problems(found, LEFT)
    for b in bad: print(b)
    return 1 if r.returncode or bad else 0


if __name__ == "__main__": sys.exit(main())
