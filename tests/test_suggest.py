"""The missing-tool log (machine/gap.py) and the weekly suggestions (machine/suggest.py), with Opus and Slack stubbed:
the first run only starts the clock, nothing happens before a week, the prompt carries the week's gaps and conversation
summaries (not their lines) and what's connected, and NOTHING posts nothing.

    python3 tests/test_suggest.py
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import json, os, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = tempfile.mkdtemp()
os.environ.update(LOTUS_HOME=HOME, LOTUS_TRANSCRIPTS_DIR=os.path.join(HOME, "company", "transcripts"),
                  LOTUS_TOOLS=os.path.join(HOME, "tools"))
os.environ.pop("LOTUS_SUGGEST_CHANNEL", None); os.environ["LOTUS_ALERT_CHANNEL"] = "C123"
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "machine"))

results = []
def ok(cond, what):
    print(("PASS " if cond else "FAIL ") + what); results.append(bool(cond))

import gap
from machine import suggest
logs = tempfile.mkdtemp()
suggest.STATE, suggest.GAPS = os.path.join(logs, "suggest.json"), os.path.join(logs, "gaps.jsonl")

r = gap.record("pull  last week's\nsignups", "PostHog", "Ana", path=suggest.GAPS)
ok(r["wanted"] == "pull last week's signups" and r["person"] == "Ana", "gap: one line, whitespace collapsed")
open(suggest.GAPS, "a").write('{"at": "2026-11-\n')   # a torn line
old = json.dumps({"at": "2020-01-01T00:00:00", "person": "Ben", "wanted": "old", "missing": "Old Tool"})
open(suggest.GAPS, "a").write(old + "\n")

os.makedirs(os.path.join(HOME, "company", "transcripts", "2026-11"))
open(os.path.join(HOME, "company", "transcripts", "2026-11", "x.md"), "w").write(
    "# Pricing call\n\n- People: Ana\n\n## Summary\n\nTalked Figma mockups.\n\n## Transcript\n\n10:00:00 Ana: secret line\n")
json.dump({"company_info": {"name": "Acme"}, "company_cli": {"doppler": {}},
           "workers": {"Ana": {"mcp": {"linear": {}}, "cli": {}, "claude_code": True}}},
          open(os.path.join(HOME, "company", "config.json"), "w"))
os.makedirs(os.path.join(HOME, "tools")); open(os.path.join(HOME, "tools", "TOOLS.md"), "w").write("## figma-cli\n")

asked, posted = [], []
suggest.ask_opus = lambda text: (asked.append(text), "*Tools worth connecting to Lotus this week*\n- PostHog")[1]
suggest.fly_watchdog.post = lambda text, channel=None: (posted.append((text, channel)), True)[1]

t0 = time.time()
ok(suggest.run(now=t0 - 8 * 86400) == "started" and not asked, "first run: only starts the clock")
ok(suggest.run(now=t0 - 7.5 * 86400) == "not yet" and not asked, "before a week: nothing")
msg = suggest.run(now=t0 + 60)
P = asked[-1] if asked else ""
ok("PostHog" in P and "Old Tool" not in P, "the prompt has this week's gaps, not older ones")
ok("Pricing call" in P and "Figma mockups" in P and "secret line" not in P, "the prompt has conversation summaries, not their lines")
ok("Ana: linear, Claude Code" in P and "The company: doppler" in P and "figma-cli" in P, "the prompt has what's connected and added")
ok(posted == [(msg, "C123")], "posts to the alert channel when no suggest channel is set")
ok(json.load(open(suggest.STATE))["last"] == t0 + 60, "the clock restarts")

n, k = len(posted), len(asked)
json.dump({"last": t0 - 8 * 86400}, open(suggest.STATE, "w"))
asked_now = []
suggest.ask_opus = lambda text: (asked_now.append(text), suggest.NOTHING)[1]
suggest.run(now=t0 + 120)
ok(asked_now and len(posted) == n, "Opus answers NOTHING: no post")

def boom(text, channel=None): raise RuntimeError("slack post failed: not_in_channel")
suggest.fly_watchdog.post, suggest.ask_opus = boom, lambda text: "*Tools*"
json.dump({"last": t0 - 8 * 86400}, open(suggest.STATE, "w"))
suggest.run(now=t0 + 180)
ok(json.load(open(suggest.STATE))["last"] == t0 + 180 and suggest.run(now=t0 + 3780) == "not yet",
   "a failed Slack post still restarts the clock: Opus isn't asked again every hour")

print(f"\n{sum(results)}/{len(results)} passed")
if __name__ == "__main__": sys.exit(0 if all(results) else 1)
assert all(results), "a check above failed"   # under unittest discover, a failure fails the import
