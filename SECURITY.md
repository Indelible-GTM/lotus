# Security

## Reporting a vulnerability

Please don't open a public issue for a security problem.

- Use GitHub's **private vulnerability reporting**: the repository's **Security** tab → **Report a vulnerability**.

Tell us what you found, how to reproduce it, and what an attacker could do with it. We'll reply as soon as we can and keep you posted while we fix it. Once a fix is out we'll credit you in the release notes, unless you'd rather we didn't.

Supported versions: the latest release and `main`. Lotus is young (0.x), so fixes go into the next release, not back into old ones.

## Threat model

Lotus is a microphone that can act. It listens to everything said within earshot and can hand work to Claude workers that run with real tool access on the machine that hosts it. Set it up with that in mind.

### 1. Anyone in earshot can ask Lotus to do something

Lotus decides from the conversation, not from a password, who it's talking to and whether to act. Voiceprints help it name people, but **they aren't authentication**: a voice it doesn't recognise is still heard, a recording of someone can sound like them, and the model reading the room can be talked into things. That includes:

- a guest, a delivery driver or someone on speakerphone;
- a TV, a podcast or a video playing in the room, or someone on a call through a laptop speaker;
- anything read aloud: an email, a web page, a document a worker fetched.

Any of these can make Lotus start a worker. Workers are Claude Code agents with the tools you've given them. By default that includes running commands, reading and writing files on the host, browsing, and any account you've connected (email, calendar, documents, issue trackers, chat). What holds this back: Lotus's instructions tell it to act on the team's requests and to say what it's doing before it starts, and code stops Lotus itself (as opposed to its workers) from doing anything but delegate and speak. Beyond that, workers aren't sandboxed: they can do whatever the host and their connections allow. **Treat these guards as a seatbelt, not a lock**.

What to do:

- **Run Lotus on a machine or VM that's there for Lotus**, not your personal laptop with your SSH keys and browser sessions. A cloud machine, or a separate macOS user account, keeps a mistake contained.
- **Give workers the least access that does the job** (see section 4).
- **Mute it** when it shouldn't act: "Lotus, mute" stops it acting, and "Lotus, off the record" stops recording too. Anyone in the room can ask for that one, a guest included: code does it, not the model. During a calendar call only a voice Lotus recognises counts. Lotus can also go quiet for calendar calls. A mute isn't a lock either: outside a call, **any voice that says "Lotus", "unmute" or "wake up" ends it**, a TV's included.
- Read the dashboard's log of what it did, especially at first.

### 2. Keep the dashboard off the public internet

The dashboard (`dashboard.py`, LotusOS) shows every line Lotus heard, who said it, and everything it did. It has **no login**. It binds to `127.0.0.1:7861` by default. Reach it over a private network such as a tailnet (Tailscale Serve, not Funnel), an SSH tunnel or a VPN. Don't set `LOTUS_DASHBOARD_HOST=0.0.0.0` on a machine with a public address, and don't put it behind a public reverse proxy without adding authentication.

### 3. Protect the board key

Over Wi-Fi the board connects to `board.py` on port 7860 at `/board?key=LOTUS_BOARD_KEY`. That port is public by design, so the board can reach Lotus from any network. **Anyone with the key can stream audio into Lotus, which means they can talk to it, and can hear what Lotus says.**

- Use a long random key (for example `openssl rand -hex 32`) and keep it out of git: it lives in `.env` and in the board's `firmware/.env`, both git-ignored.
- The key is flashed into the board, so a lost or stolen board means a leaked key. Rotate the key and reflash.
- The key travels in the URL. Serve the port over HTTPS (Tailscale Funnel or your own TLS proxy), never plain HTTP, and keep access logs that record query strings private.
- The same port carries Recall.ai webhooks and live call pages when calls are on. Webhooks are checked against your verification secret, and each live call URL carries its own token. Keep `RECALL_WEBHOOK_VERIFICATION_SECRET` secret too.

### 4. Least-privilege tool connections

Each tool you connect is something a worker can do on anyone's say-so (section 1).

- Prefer **read-only** scopes where you can: calendar read, docs read. Add write access only for jobs you actually want done.
- Use **a separate account for Lotus** (a bot user in Slack, a service account for calendars) rather than your own login, so its access is narrow and you can revoke it on its own.
- Don't connect payment, banking, admin consoles, production databases or password managers.
- Scope API keys to one project or workspace where the provider allows it, and give Lotus its own keys so you can rotate them independently.
- On a shared host, secrets in Lotus's environment are readable by its workers. Keys only background jobs need (for example R2 keys for the archive) are kept out of Lotus's environment (`machine/start.sh` unsets them before Lotus starts); follow that pattern for anything you add.

### 5. Data at rest

The host holds every transcribed line (`logs/`; on a machine paired with Lotus ID, only those its owner is known to have been there for, see docs/privacy-and-consent.md), transcripts (`transcripts/`) and voiceprints (`spk/`), the audio voiceprints were built from (`recordings/` and `cache/` in the team's folder), and room recordings (`recordings/`) only if you set `LOTUS_KEEP_AUDIO=1`. On a paired Lotus, someone's copy of their part of a conversation waits in Lotus's memory until their own Lotus takes it, and never on the disk; a process running as root can still read another process's memory. A copy that arrives is treated as untrusted text: Lotus builds the file from checked fields, limits how much it keeps, from one person and in all, and tells the model whose record each passage is. Encrypt the disk, limit who can log in, and set the retention you want. See [docs/privacy-and-consent.md](docs/privacy-and-consent.md) for what leaves the machine.

### 6. Supply chain

Pinned Python dependencies are in `requirements.txt`. Speech models are downloaded from Hugging Face on install. The XVF3800 firmware images come from Seeed (see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)). CI runs [gitleaks](https://github.com/gitleaks/gitleaks) on every push and pull request; please run it before you send a PR too.

## Out of scope

- Someone with physical access to the room speaking to Lotus. That's how it works; section 1 covers how to limit the damage.
- Vulnerabilities in Claude, Groq, TypeSafe or other upstream services: report those to the provider.
- Social engineering of the people running Lotus.
