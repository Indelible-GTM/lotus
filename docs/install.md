# Installing Lotus

Lotus runs in three ways. Start with the first one: it takes about ten minutes and needs no hardware.

| | What you need | Speech-to-text | How it starts |
|---|---|---|---|
| **1. Try it on a Mac** | an Apple-silicon Mac, a ChatGPT or Claude subscription (or an Anthropic API key) | on the Mac (mlx-whisper) | launchd, at login |
| **2. Always-on box** | a Mac mini or Linux box, the ReSpeaker XVF3800 board on USB or Wi-Fi | Mac: local; Linux: Groq | launchd (Mac) or a systemd user service (Linux) |
| **3. Cloud** | Docker or Fly.io, the board on Wi-Fi | Groq | Docker Compose, or `fly deploy` |

## 1. Try it on a Mac

```bash
git clone https://github.com/Indelible-GTM/lotus.git lotus
cd lotus
./install.sh --audio mac
```

The installer:
1. installs [uv](https://docs.astral.sh/uv/) if it's missing, and ffmpeg through Homebrew;
2. makes `.venv` with Python 3.12 and installs the pinned packages (`requirements.txt`);
3. downloads the three speech models into `spk/models` (voice activity and two speaker models, each checked by SHA-256);
4. installs its own copy of Codex, which signs in with ChatGPT;
5. writes `lotus.env`, starts Lotus and opens the setup page (http://localhost:7862/setup). Sign in there, with ChatGPT or Claude.

It asks nothing: the team is called "My team" and has one person, you, until you change it. Options:
- `--audio mac|usb|wifi`: how Lotus hears. Without it, a board on USB if one is plugged in, otherwise a board on Wi-Fi.
- `--sign-in claude` or `--sign-in apikey` (with `ANTHROPIC_API_KEY` set): not ChatGPT.
- `--company Acme --people Ana,Ben`: your team.
- `--terminal`: the questions below, in the terminal, instead of the setup page.

The questions, with `--terminal`:
1. **Sign-in.** ChatGPT, Claude Code's normal login (or `claude auth login`), or an Anthropic API key (see *Claude: your own sign-in, or an API key* below).
2. **Optional services.** Press Enter to skip any of them:
   - Groq: speech-to-text in the cloud. You need it off Apple silicon.
   - TypeSafe: a cheap gate. Without it every line goes to Claude, which works but costs more.
   - Fireflies: voiceprints from your past meetings.
   - More: Recall for calls, Slack, Supabase, R2.
3. **How Lotus hears.** Pick *This Mac's own mic and speakers*.
4. **Your team.** A name and everyone's first names. This writes:
   - `data/team.json`: the team, in `team.py`'s format. Add more there, such as `domain`, `say_as` spellings for the voice, or `alert_channel`. `team.py`'s docstring lists every key.
   - `data/workspace/`: the folder Lotus works in. Its `CLAUDE.md` is what Lotus knows about you. Edit it.
5. **Voices.** Each person talks for 2–3 minutes, answering a few questions. Lotus learns their voice from this, so it knows who's talking.

Then it starts Lotus and opens the setup page. The dashboard is on http://127.0.0.1:7861.
- The first start loads the models, which takes a minute or two.
- Say "Lotus" and ask it something.
- macOS asks once whether Terminal (or launchd's `bash`) may use the microphone. Allow it.

Run the wizard again any time with `.venv/bin/python wizard.py init`. It keeps what you've set, and you can press Enter through it.

## Checking on it

```bash
.venv/bin/python wizard.py doctor
```

The doctor checks everything and says what's missing in plain words:
- the venv, ffmpeg and the speech models;
- each key, checked online (add `--offline` to skip that);
- the microphone or board;
- the dashboard's port;
- the team's folder and voiceprints.

Lines marked ✗ stop Lotus running. Lines marked ! mean it runs without that thing.

Logs are in `logs/lotus.log` and `logs/dashboard.log`.

| Command | What it does |
|---|---|
| `.venv/bin/python wizard.py start` | Restarts Lotus |
| `launchd/restart.sh` | Restarts Lotus, waiting for running work to finish |
| `launchd/install.sh remove` | Stops it and removes the jobs |

## 2. An always-on box

**On a Mac mini:**
- Run `./install.sh --audio usb` (or `--audio wifi`) in place of `--audio mac`.
- launchd keeps Lotus running at login. Set the Mac to log in automatically: macOS only gives a logged-in user's processes the microphone.
- `launchd/board-mode.sh usb|wifi` moves the board between the two modes. It needs `brew install dfu-util`, and it reflashes the board's sound chip.

**On Linux** (Debian or Ubuntu; other distributions need ffmpeg and PortAudio from their own package manager):
- Run `GROQ_API_KEY=... ./install.sh` (add `--audio usb` for a board on USB). It installs ffmpeg and `libportaudio2` with `sudo apt-get`, and the CPU-only build of torch.
- Speech-to-text needs a Groq key.
- Sign in on the setup page, http://localhost:7862/setup, then restart Lotus so it uses the sign-in: `systemctl --user restart lotus`. On a machine with no screen, forward it from your own: `ssh -L 7862:localhost:7862 <machine>`. The sign-in button opens a browser on that machine, so with no screen sign in to ChatGPT over SSH instead, in the `lotus` folder: `(. ./lotus.env; CODEX_HOME="$LOTUS_CODEX_HOME" bin/codex login --device-auth)`. It gives you a code to type on OpenAI's page.
- Lotus runs as the systemd user services `lotus`, `lotus-dashboard` and `lotus-service` (the setup page). To keep them running while you're logged out:

  ```bash
  sudo loginctl enable-linger $USER
  ```

**The board on Wi-Fi:**
- The wizard writes `LOTUS_BOARD_KEY` into `lotus.env`.
- The board connects to `ws://<this machine>:7860/board?key=<LOTUS_BOARD_KEY>`.
- To reach it from outside your network, put port 7860 behind https, for example with Tailscale Funnel (`tailscale funnel 7860`). The board then uses `wss://<name>.ts.net/board?key=...`.
- Flashing the board's firmware is covered in `firmware/README.md`.

## 3. Cloud

### Docker Compose

```bash
cp .env.example lotus.env                       # then fill in CLAUDE_CODE_OAUTH_TOKEN and GROQ_API_KEY
echo "LOTUS_BOARD_KEY=$(openssl rand -hex 16)" >> lotus.env
echo 'LOTUS_TEAM_NAME=Acme' >> lotus.env       # your team's name
echo 'LOTUS_PEOPLE=Ana:CEO,Ben' >> lotus.env
docker compose up -d --build
docker compose logs -f lotus
```

- Everything Lotus keeps is in `./data`, mounted at `/data`: `team.json`, `workspace/` (the team's folder), `transcripts/` and `spk/` (voiceprints).
- `LOTUS_TEAM_NAME` and `LOTUS_PEOPLE` write `team.json` the first time and add people later.
- The dashboard is on http://127.0.0.1:7861, on this machine only.
- The board connects to port 7860.
- The image is built for x86_64. On an Apple-silicon Mac, Docker runs it emulated and slowly, so install natively there instead.

To add voiceprints:
1. Record each person with a checkout of the repo:

   ```bash
   .venv/bin/python onboard.py record data/workspace
   ```

   Or use any recording: add `--file talk.m4a --name Ana`.
2. Build the voiceprints:

   ```bash
   docker compose exec lotus python3 voiceprints.py build /data/workspace --no-fireflies
   ```

3. Restart:

   ```bash
   docker compose restart
   ```

### Fly.io

`machine/fly.toml` is a template. The steps are in its header:

```bash
fly apps create APP
fly volumes create jarvis_data --app APP --region sjc --size 10
fly secrets set --app APP CLAUDE_CODE_OAUTH_TOKEN=... GROQ_API_KEY=... LOTUS_BOARD_KEY=$(openssl rand -hex 16) \
    LOTUS_TEAM_NAME="Acme" LOTUS_PEOPLE="Ana:CEO,Ben"
fly deploy --app APP --config machine/fly.toml --dockerfile machine/Dockerfile .
```

- The board connects to `wss://APP.fly.dev/board?key=<LOTUS_BOARD_KEY>`.
- The dashboard stays on Fly's private network. Reach it with `fly proxy 7861 --app APP`, then open http://localhost:7861.
- It runs on a `performance-2x` machine. Shared CPUs made the voice stutter.

## Settings

`.env.example` documents every variable. The wizard writes them to `lotus.env` with mode 600, because it holds your keys. To set things up by hand, copy `.env.example` to `lotus.env`. It isn't committed.

What happens without each optional key:

| Missing | What happens |
|---|---|
| `GROQ_API_KEY` | Speech-to-text runs on the Mac (Apple silicon only). Elsewhere Lotus can't transcribe. |
| `TYPESAFE_API_KEY` | Every line goes to Claude rather than through the cheap gate first. |
| `FIREFLIES_API_KEY` | Voiceprints come only from the wizard's recordings, and calls aren't detected. |
| `RECALL_*` | Lotus doesn't join video calls. |
| Supabase | Conversations are saved as Markdown in `data/transcripts/` (`LOTUS_TRANSCRIPTS=files`). |
| R2 | Nothing, by default: Lotus keeps no room audio. With `LOTUS_KEEP_AUDIO=1`, recordings are kept 48 hours, then deleted, instead of going to your bucket. |

## Claude: your own sign-in, or an API key

**On a Claude subscription (Pro or Max), Lotus runs Anthropic's own `claude` program**, exactly as Anthropic ships it,
signed in with your own account ([claude-brain.md](claude-brain.md)). Lotus doesn't use the Agent SDK with a
subscription: Anthropic's terms keep subscription logins out of apps built on it.

- Sign in once with Claude Code's normal login: the setup page's "Sign in with Claude" button, or `claude auth login`
  in a terminal. Claude Code keeps the sign-in on this machine; Lotus never sees or stores it.
- That login brings the connectors you've added at [claude.ai](https://claude.ai/settings/connectors) (Gmail, Calendar,
  Drive, Slack, ...). Lotus's workers use only the kinds it needs (email, calendar, documents, chat, notes, CRM and
  tasks), never payments or shopping (`python3 claude_worker.py apps` shows which).
- An older install's setup token (`claude setup-token`, `CLAUDE_CODE_OAUTH_TOKEN`) still works, but it brings no
  connectors: sign in normally instead.
- `claude` is whichever Claude Code is on your PATH (install it from [Claude Code](https://claude.com/claude-code)),
  else the copy that comes with the install.

**With an Anthropic API key** (`ANTHROPIC_API_KEY`, from the [Console](https://console.anthropic.com/settings/keys)),
Lotus runs on the Claude Agent SDK as before, billed to your API account.
- If both are set, the key wins. The wizard keeps only the one you gave last.
- With an API key, Claude Code turns off your claude.ai connectors for Lotus's workers. Connect tools as MCP servers in
  Claude Code's own settings instead.

`LOTUS_BRAIN` picks outright: `claude` (the program), `opus` (the Agent SDK) or `codex` (ChatGPT, through Codex).

**What Anthropic's terms say.** Read them before you rely on a subscription for an always-on assistant:
- The [legal and compliance page](https://code.claude.com/docs/en/legal-and-compliance) says developers "may not collect,
  store, or intermediate Claude.ai credentials". It allows an end user "signing in to the unmodified Claude Code binary
  with their own Claude subscription".
- The Agent SDK docs point products built on it to API keys.
- The [Consumer Terms](https://www.anthropic.com/legal/consumer-terms) restrict automated access except through an API
  key or where Anthropic explicitly permits it.

Your sign-in stays with Claude Code on your own machine, and goes only to Anthropic. Whether your plan covers this use
is between you and Anthropic; a busy day can reach the plan's limits, and Lotus says so when it does.

## Uninstalling

```bash
launchd/install.sh remove    # Mac (Linux: systemctl --user disable --now lotus lotus-dashboard lotus-service)
rm -rf ~/lotus               # or wherever you installed it
```

`data/` holds the team's folder (with the audio people recorded for their voiceprints, and any calls downloaded for them), transcripts and voiceprints, and `recordings/` holds audio if you set `LOTUS_KEEP_AUDIO=1`. Both are inside the install folder, so `rm -rf` deletes them too, unless you pointed the team's folder (`LOTUS_KB`) somewhere else: delete that one yourself. Copy them first if you want to keep them.
