# Lotus on the `claude` program (`LOTUS_BRAIN=claude`)

With a Claude subscription, Lotus's brain and workers run **Anthropic's own `claude` program**, unmodified, signed in
by you. Lotus doesn't use the Agent SDK with a subscription; that stays for API keys. Code: `claude_brain.py` (the
brain), `claude_worker.py` (workers and the connector allowlist), `signin.py` (signing a machine in from a website).

## Which brain

`listener.brain()` decides at start:

| You have | Lotus runs |
|---|---|
| `LOTUS_BRAIN` set (`claude`, `opus`, `codex`) | that |
| An Anthropic API key (`ANTHROPIC_API_KEY`) | the Agent SDK (`opus`) |
| A Claude login (`claude auth login`, or an older setup token) | the `claude` program |

## Why

Anthropic's [legal and compliance page](https://code.claude.com/docs/en/legal-and-compliance) (read Dec 3, 2026; it
shows no date):
- Products built on the Agent SDK "should use API key authentication".
- Developers may not "route requests through Free, Pro, Max, or Ultra plan credentials on behalf of their users", nor
  "collect, store, or intermediate" Claude.ai credentials or session tokens.
- It "does not prevent an end user from signing in to the unmodified Claude Code binary with their own Claude
  subscription, including where a platform hosts Claude Code". A platform that hosts it must not pay for, resell or
  intermediate the usage, and the binary must not be modified.

Claude Code's [headless docs](https://code.claude.com/docs/en/headless) document `claude -p` for scripts. The pages
don't say whether a program that drives `claude -p` all day for someone, with that person's own login, counts as
"ordinary use". Lotus keeps to what they do say: the program as Anthropic ships it, your own sign-in kept by the
program on your machine, and your usage on your own plan.

## How the brain works

One `claude -p --input-format stream-json --output-format stream-json` process for the day, resumed with `--resume`
after a restart (`logs/session-claude-YYYYMMDD.txt`). Lotus's own tools (say, wrap_up, mute, quiet_for_call,
name_speaker, teammate_task, recall, compact, delegate, message_worker, stop_worker) reach it through a small MCP
server on 127.0.0.1, behind a random token kept in a file only you can read. They are always loaded; anything else
waits behind tool search.

It reads for itself and does nothing else; its command line holds it to that:
- of the built-in tools, web search, tool search, and reading the team folder's files (`--tools`; hosted, no files);
- of your connectors, only those your workers may use; the rest are denied by name;
- a PreToolUse hook (`tools.py brain-guard`) on every read: a file must be inside the team folder, and a connector's
  tool must be on the allowlist as it is now (one you switch off is gone at once) and have a name that only reads.
  Sending, writing and changing anything are a worker's;
- no settings, hooks or plugins from your machine (`--setting-sources ""`);
- nothing else allowed (`--permission-mode dontAsk`, `--allowedTools`).

It behaves as the Agent SDK brain does:
- **Speaking early:** `--include-partial-messages` streams the reply as it's written, and Lotus speaks each sentence
  as it ends.
- **Ending a turn:** a PostToolUse hook ends the turn after say, wrap_up, mute, quiet_for_call, delegate or a message to a worker (message_worker without one only looks at how it's going).
- **Interrupting:** a stream-json `interrupt` control request.
- **A stuck turn:** the same watchdog restarts the session after 3 minutes with nothing from the model (9 while workers run). The workers run on.
- **An update partway through a day:** the program keeps a resumed session's own instructions and tools, whatever it is
  given. So what a session has is kept beside its id, and after a restart it is told what's new at the top of its next
  turn (`Session.whats_new`; the other brains too).
- **A long day:** the compact tool and the backstop at 280k tokens compact a copy (`--resume <id> --fork-session`,
  then `/compact`) and swap it in. The copy runs with the same tools and prompt, so it reads from the prompt cache.
  `--autocompact` is the ceiling. Checked Dec 3: the swapped-in session recalled what was said before the copy.
- **A usage limit:** Lotus says once that the plan's limit is reached and when it resets, instead of going quiet.

Settings: `LOTUS_CLAUDE_MODEL` (Opus by default), `LOTUS_CLAUDE_EFFORT` (low), `LOTUS_CLAUDE_HOME` (the program's
config directory, if not `~/.claude`), `LOTUS_CLAUDE_BIN`.

## Workers and your connectors

Each task runs `claude -p` in the team's folder, with your login and auto mode, and nothing waits for a person
(`--permission-prompts none`). Your claude.ai connectors come with your login. Workers get only these kinds: email,
calendar, documents, chat, notes, CRM and tasks. Never payments, banking or shopping.

- `claude_worker.configure()` reads `claude mcp list` and keeps a connector by its provider's own server (Gmail's is
  `gmailmcp.googleapis.com`) or its exact name, never by part of a name.
- Every other server is denied by name in `--settings` (`deniedMcpServers`), so its tools never load.
- A PreToolUse hook (`claude_worker.py guard`) refuses any tool outside the allowed servers. A connector added since
  the last check is refused, not used.
- Before the first check, a worker has no connectors at all.
- `LOTUS_CLAUDE_APPS` adds names and `LOTUS_CLAUDE_APPS_DENY` removes them.

```bash
python3 claude_worker.py apps          # what your account has, and what workers may use
```

On Dec 3, on a real account, a worker with only the allowed connectors loaded read the newest Gmail message in about
20 s, starting from about 80k tokens of context. With every connector loaded, the same start was 867k tokens.

## Signing in a hosted Lotus (`signin.py`)

A Lotus that runs in the cloud for you has no way in: its machine only calls out. `signin.py` runs on it and
long-polls the website (`LOTUS_ID_URL`) with the machine's device token for sign-in jobs. The website's page drives it:
1. **Start.** The machine starts `claude auth login --claudeai` and hands back Anthropic's sign-in link.
2. **Approve.** You approve on claude.ai and paste the code it shows.
3. **Finish.** The code goes to your machine in one job, into the waiting `claude`, and nowhere else.

The sign-in is kept by `claude` on your machine. The page then shows which of your connectors arrived, with a link to
Claude's connector settings for the rest. ChatGPT works the same way, with `codex login --device-auth`.

## Tests

`tests/test_claude.py` runs the brain against a fake `claude` that speaks stream-json and calls Lotus's MCP server over
HTTP: streaming, the turn's end, delegate and a worker, interrupt, resume, the compaction copy, a usage limit, and the
allowlist and both hooks. Opt-in with your own plan: `LOTUS_LIVE_CLAUDE=1` runs a real room turn whose worker reads
Gmail. `tests/test_signin.py` covers sign-in, with fake `claude` and `codex` programs.
