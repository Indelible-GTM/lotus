"""Once a week, suggests tools worth connecting to Lotus, from what its workers couldn't do (logs/gaps.jsonl, written by
machine/gap.py) and what the week's conversations were about (the transcripts' titles and summaries). Opus reads them
with what's already connected and added (config.json, the tools folder's TOOLS.md) and writes a short Slack message,
posted with the company's Slack bot like the watchdog's alerts (LOTUS_SUGGEST_CHANNEL, else LOTUS_ALERT_CHANNEL).

machine/start.sh runs it hourly; it acts once a week has passed since its last run (logs/suggest.json). The first run
only starts the clock.

    python3 machine/suggest.py            # if a week has passed
    python3 machine/suggest.py --now      # now, and post
    python3 machine/suggest.py --dry      # now, print the message instead of posting
"""
import argparse, datetime, glob, json, os, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from machine import fly_watchdog

H = os.environ.get("LOTUS_HOME", "/data")
LOGS = os.path.join(HERE, "logs")
STATE, GAPS = os.path.join(LOGS, "suggest.json"), os.path.join(LOGS, "gaps.jsonl")
WEEK_S, SUMMARIES_MAX = 7 * 86400, 20000
NOTHING = "NOTHING"


def gaps(since):
    rows = []
    try:
        for l in open(GAPS):
            try: rows.append(json.loads(l))
            except ValueError: pass   # a torn or hand-edited line: skip it, not the week
    except OSError: return []
    return [r for r in rows if isinstance(r, dict) and r.get("at") and datetime.datetime.fromisoformat(r["at"]).timestamp() >= since]


def summaries(since):
    """Each conversation since then: its header (title, when, people, summary), not its lines."""
    tr = os.environ.get("LOTUS_TRANSCRIPTS_DIR") or os.path.join(H, "company", "transcripts")
    out, n = [], 0
    for p in sorted(glob.glob(os.path.join(tr, "*", "*.md")), key=os.path.getmtime, reverse=True):
        if os.path.getmtime(p) < since: break
        head = open(p).read().split("## Transcript")[0].strip()
        if n + len(head) > SUMMARIES_MAX: break
        out.append(head); n += len(head)
    return out


def connected(cfg):
    """What each person (and the company) has connected on the portal."""
    lines = [f"- The company: {', '.join(sorted({**(cfg.get('company') or {}), **(cfg.get('company_cli') or {}), **(cfg.get('company_keys') or {})})) or 'nothing'}"]
    for who, w in sorted((cfg.get("workers") or {}).items()):
        ts = sorted({**(w.get("mcp") or {}), **(w.get("cli") or {}), **(w.get("keys") or {})}) + (["Claude Code"] if w.get("claude_code") else [])
        lines.append(f"- {who}: {', '.join(ts) or 'nothing'}")
    return "\n".join(lines)


def prompt(cfg, gs, ss, tools_md):
    name = (cfg.get("company_info") or {}).get("name") or "the company"
    g = "\n".join(f"- {r['at'][:10]} {r.get('person') or 'the room'} wanted: {r['wanted']} | missing: {r['missing']}" for r in gs)
    return f"""You're helping {name} get more out of Lotus, their office AI assistant. Lotus listens to the office and hands
tasks to workers (Claude Code agents) that act with each person's connected tools. Lotus can be connected to almost
anything:
- on the portal: each person's own accounts (Gmail, Calendar, Slack, Linear, GitHub, Notion, ... and any MCP server by URL);
- an API key pasted on the portal (for the company, or one person) with what it's for;
- a command-line tool or a skill that a worker installs on Lotus's machine when someone asks ("Lotus, set up the X CLI").

Connected now:
{connected(cfg)}

Added on the machine (TOOLS.md):
{tools_md.strip() or '(nothing yet)'}

This week, what the workers couldn't do (or did the long way) for lack of a tool:
{g or '(nothing recorded)'}

This week's conversations Lotus heard (titles and summaries):
{chr(10).join(ss) or '(none)'}

Write a short Slack message (Slack mrkdwn) suggesting at most 5 tools to connect or set up, the most useful first. Each one
in a line or two: what to connect, the evidence from this week (who wanted what), and exactly how (which portal page,
which API key to paste and its name, or what to ask Lotus). Only suggest something this week's evidence supports, and nothing already
connected or added. Start with "*Tools worth connecting to Lotus this week*". If nothing is worth suggesting, reply with
exactly {NOTHING}."""


def ask_opus(text):
    with tempfile.TemporaryDirectory() as d:   # no project CLAUDE.md or settings: just the prompt
        r = subprocess.run(["claude", "-p", "--model", "opus", "--tools", "", "--strict-mcp-config", "--no-session-persistence"],
                           input=text, capture_output=True, text=True, timeout=600, cwd=d)
    if r.returncode != 0: raise RuntimeError(f"claude -p failed ({r.returncode}): {(r.stderr or r.stdout)[-300:]}")
    return r.stdout.strip()


def run(now_=False, dry=False, now=None):
    now = now or time.time()
    try: last = json.load(open(STATE))["last"]
    except (OSError, ValueError, KeyError): last = None
    if not (now_ or dry):
        if last is None:   # the first run starts the clock
            json.dump({"last": now}, open(STATE, "w")); return "started"
        if now - last < WEEK_S: return "not yet"
    since = last if last and not (now_ or dry) else now - WEEK_S   # everything since the last post
    gs, ss = gaps(since), summaries(since)
    if gs or ss:
        cfg = json.load(open(os.path.join(H, "company", "config.json")))
        try: tools_md = open(os.path.join(os.environ.get("LOTUS_TOOLS") or os.path.join(H, "tools"), "TOOLS.md")).read()
        except OSError: tools_md = ""
        msg = ask_opus(prompt(cfg, gs, ss, tools_md))
    else: msg = NOTHING
    stamp = f"{datetime.datetime.now():%F %T} suggest: {len(gs)} gaps, {len(ss)} conversations"
    if dry: print(stamp); print(msg); return msg
    json.dump({"last": now}, open(STATE, "w"))   # before posting: a Slack failure mustn't have Opus asked again every hour
    if msg == NOTHING: print(f"{stamp}: nothing to suggest"); return msg
    channel = os.environ.get("LOTUS_SUGGEST_CHANNEL") or os.environ.get("LOTUS_ALERT_CHANNEL")
    try: where = "posted" if fly_watchdog.post(msg, channel) else "nowhere to post"
    except Exception as e: where = f"couldn't post ({type(e).__name__}: {e})"
    print(f"{stamp}: {where}" + ("" if where == "posted" else f"\n{msg}"))
    return msg


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    a.add_argument("--now", action="store_true"); a.add_argument("--dry", action="store_true")
    args = a.parse_args()
    run(args.now, args.dry)
