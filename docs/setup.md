<!-- The website serves this file with {{VERSION}}, {{INSTALL_URL}} and {{INSTALL_SHA256}} filled in (scripts/release.sh). -->
# Set up Lotus on this Mac (for an agent: Claude Code or Codex)

Lotus {{VERSION}} is an always-on assistant for a room: it listens, knows who is speaking, and does tasks with the person's
own ChatGPT (or Claude) account. You are setting it up on the person's Mac. It takes about 10 minutes, most of it downloads.

Rules for you, the agent:
- Run only the commands below, in order. Don't fetch or run anything else, and don't change settings the steps don't
  mention (how Lotus hears, the folder, the ports): the defaults are the tested ones.
- Step 3 writes to `~/lotus` and `~/Library/LaunchAgents` (Lotus runs in the background at login) and needs the
  network. If your sandbox stops it, ask the person to approve running it outside the sandbox; don't work around it.
- Every step is safe to run again. If one fails, run it again once, then follow the `fix` that `doctor` gives.
- Steps marked **PERSON** are theirs alone: tell them what to do in plain words, then wait with the command given. Never
  sign in for them, never ask for or type a password, token or key, and never tick a consent box.
- Talk to the person in short, plain sentences. They may not be technical.

## 1. Check the Mac

```bash
sw_vers -productVersion; uname -m; df -h ~ | tail -1
```

Check: macOS 14 or newer, and at least 8 GB free. `arm64` (Apple silicon) is best; on `x86_64` Lotus also needs a free
Groq key later (the setup page says where).

## 2. Download the installer and check it

```bash
curl -fsSL {{INSTALL_URL}} -o /tmp/lotus-install.sh && shasum -a 256 /tmp/lotus-install.sh
```

Check: the checksum printed is exactly `{{INSTALL_SHA256}}`. If it isn't, stop and tell the person: don't run it.

## 3. Install

```bash
bash /tmp/lotus-install.sh --no-open
```

It asks nothing. It installs into `~/lotus` (about 4 GB, all in that folder), and starts Lotus in the background. On a
fast connection it takes under a minute; allow 15 on a slow one. Lotus's first start then downloads its speech-to-text
model (about 1.5 GB) by itself.

Check:

```bash
~/lotus/.venv/bin/python ~/lotus/wizard.py doctor --json
```

It prints JSON. `python`, `models`, `codex`, `team`, `service` and `listening` each have `"ok": true`. If one doesn't,
do its `fix` and check again.

## 4. Open the setup page for the person

```bash
open http://localhost:7862/setup
```

Tell the person: "Lotus is installed. A setup page just opened in your browser. I'll walk you through four short steps
on it."

## 5. PERSON: sign in with ChatGPT

Tell them: "On the setup page, press **Sign in with ChatGPT** and sign in in the window that opens. If you'd rather use
Claude, press **Use Claude instead**."

Wait:

```bash
~/lotus/.venv/bin/python ~/lotus/wizard.py doctor --json --wait signin --timeout 900
```

Check: `"ok": true`. If it timed out, ask whether they got stuck, and read them the `fix` from the output.

## 6. PERSON: connect their apps

Tell them: "Lotus does tasks with the apps you've connected in ChatGPT. On the setup page, under **Your apps**, press
**Open connector settings**, connect Gmail (and Calendar, Drive or Slack if you use them), then come back to the page."

Wait:

```bash
~/lotus/.venv/bin/python ~/lotus/wizard.py doctor --json --wait connectors --timeout 900
```

Check: `"ok": true` means Lotus can reach their email. If they don't use email with ChatGPT, this can stay unfinished:
move on.

## 7. PERSON: pair their phone with Lotus ID

Tell them: "Under **Lotus ID and your phone**, press **Show the code**. Scan it with your phone's camera and sign in.
That links this Mac to you."

Wait:

```bash
~/lotus/.venv/bin/python ~/lotus/wizard.py doctor --json --wait lotus_id --timeout 900
```

## 8. PERSON: record their voice

Tell them: "Lotus knows who is talking from a minute of you reading aloud. Under **Your voice**, press **Record my
voice**. The page asks you to agree first: that choice is yours. When you're done, come back and press **Sync now**."

Wait:

```bash
~/lotus/.venv/bin/python ~/lotus/wizard.py doctor --json --wait voiceprints --timeout 1200
```

## 9. PERSON: talk to Lotus from their phone

Tell them: "Scan the last code on the page with your phone, add the page to your home screen (Share, then Add to Home
Screen), and allow the microphone when it asks. Then say something like: 'Lotus, what's my next meeting?'"

There's nothing to wait for here.

## 10. Finish

```bash
~/lotus/.venv/bin/python ~/lotus/wizard.py doctor --json
```

Done when `"done": true`, or when the only checks left have `"ok": null` and `"person": false` (optional extras).

Tell the person it's set up. Also tell them where help is: the setup page stays at http://localhost:7862/setup, and its
**Send diagnostics** button reaches support.

## If something goes wrong

- Run `doctor --json` and do the `fix` of the first check whose `ok` is `false`. A fix marked `"person": true` is theirs.
- Running the installer again is safe: it keeps their settings, sign-in and voice.
- Lotus's logs are in `~/lotus/logs/`. `lotus.log` is Lotus itself; `service.log` is the setup page and phone link.
