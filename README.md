<h1 align="center">Lotus</h1>

<p align="center"><b>An always-on AI teammate for the room: it knows who's speaking, and does the work.</b></p>

<p align="center">
  <a href="https://github.com/Indelible-GTM/lotus/actions/workflows/ci.yml"><img src="https://github.com/Indelible-GTM/lotus/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue.svg" alt="License: Apache-2.0"></a>
</p>

Lotus sits in your office, listens all day, and joins in like a colleague who has been in the room. Ask it something and it answers. Mention something that needs doing and it hands the job to a background Claude worker, then tells the room when it's done. It's open source and self-hosted: you choose where it runs, which services it talks to and what it keeps.

## What it does

- **Hears the whole room, all day.** A four-mic conference board (or your MacBook) feeds speech detection and Whisper. There's no button to press. Say "Lotus", or just talk to it: a small fast model reads every line and wakes Claude when someone may need it.
- **Knows who's speaking.** Voiceprints, built on your own machine, put a name on each line. Voices it doesn't know become `Guest 1`, `Guest 2`, and it can learn a guest's name from the conversation.
- **Does the work in parallel.** Lotus doesn't do tasks itself. It writes a brief and hands each task to its own Claude worker, with the tools you've connected, so several jobs can run at once while it keeps listening.
- **Speaks like a person in the room.** It waits for a pause, starts talking after its first sentence, and stops when someone talks over it. It can go quiet for a call or for an hour, or stop recording altogether ("off the record").
- **Remembers the work.** At the end of each conversation it writes a title and summary and saves work conversations as searchable transcripts (Markdown files by default). Personal chat isn't saved.
- **Optional: joins your online calls.** With a Recall.ai key it can send a notetaker to Zoom, Meet or Teams calls, or take part itself.

## Quick start

```bash
git clone https://github.com/Indelible-GTM/lotus.git lotus
cd lotus
./install.sh --audio mac        # a Mac with Apple silicon, on its own microphone and speakers
```

It asks nothing. It installs everything inside this folder (about 4 GB; ffmpeg comes from Homebrew), starts Lotus in the background and opens the setup page (http://localhost:7862/setup), where you sign in with ChatGPT or Claude. Then say "Lotus" and ask it something. The first start downloads the speech-to-text model (about 1.6 GB), so give it a few minutes, and allow the microphone when macOS asks.

With a board, or on Linux, leave out `--audio mac`. Linux also needs a [Groq key](https://console.groq.com/keys) (the free plan works) to turn speech into text: run `GROQ_API_KEY=... ./install.sh`, or Lotus stops at start. After signing in on Linux, run `systemctl --user restart lotus`. To answer questions in the terminal instead (sign-in, keys, your team's names), run `./install.sh --terminal`. Your settings go in `lotus.env`. The full walkthrough, with what each key is for and what to do when something fails, is in **[docs/install.md](docs/install.md)**. Every setting is listed in [`.env.example`](.env.example); your team (names, emails, the words Whisper should know) lives in `data/team.json`, described in [how Lotus works](docs/architecture.md#onboarding-a-company).

## Two ways to run it

| | **MacBook taste mode** | **The board (best experience)** |
|---|---|---|
| What you need | A Mac with Apple silicon | A ReSpeaker XVF3800 board, a small speaker, and a Mac or a cloud machine to run Lotus |
| Microphone and speaker | The laptop's own | The board's four-mic array with echo cancellation and beamforming, and a speaker beside it |
| Good for | Trying it out at your desk | A shared room, all day |
| Setup | Minutes | An afternoon: flashing the board is in the install guide |
| Guide | [docs/macbook-mode.md](docs/macbook-mode.md) | [docs/install.md](docs/install.md) |

The laptop's mics aren't made for a room, and without the board's echo canceller Lotus hears itself more easily, so taste mode suits one or two people near the laptop. The board is what Lotus was built and measured on. It can sit on USB next to a Mac, or run on its own over Wi-Fi to Lotus on any machine.

## Hardware

For the board setup:

| Part | Notes | Buy |
|---|---|---|
| Seeed ReSpeaker XMOS XVF3800 4-mic array **with XIAO ESP32-S3** | The XVF3800 does echo cancellation, beamforming and noise suppression; the ESP32-S3 streams audio over Wi-Fi. Get the version with the ESP32-S3. Around $55-80. | [Seeed's page](https://wiki.seeedstudio.com/respeaker_xvf3800_introduction/) |
| Small wired speaker: 3 W, 4 Ω, JST PH2.0 plug (we use CQRobot's) | Put it beside the board's mics: the echo canceller is tuned for that. Large or distant speakers leak echo and make Lotus cut itself off. | |
| USB-C data cable | For flashing the board, and for USB mode | |
| A host to run Lotus | A Mac (Apple silicon can transcribe locally), or a small always-on cloud machine (2 vCPU / 4 GB; Whisper then runs on Groq) | |

One board covers a small meeting room or a table of 4-6 people.

## What it costs to run

Lotus is free software. These services are billed to you:

- **Claude (Anthropic): the main cost.** Lotus keeps one Claude Opus session open for the day and starts a worker for each task. In one busy three-person office, a day came to roughly **$80-105 at API list prices, mostly workers** (measured late October 2026). Lotus's own session grows through the day and is re-read on every turn: on one long day in November, before Lotus learned to compact it, its own turns alone came to about $67. You can use an API key or a Claude subscription; on a subscription, a busy day can reach the plan's usage limits, and Lotus goes quiet until they reset.
- **Transcription (Groq), when you don't transcribe locally.** Each utterance is one request. Groq's free plan allows **2,000 Whisper requests a day per model** (and 20 a minute). Lotus uses both of Groq's Whisper models, so 4,000 a day. One busy office needed about 3,300 on its busiest day. On a Mac with Apple silicon, Whisper can run locally instead, at no cost. Past that, set `LOTUS_STT` (see `stt.py`) to send utterances to Deepgram (about $0.37 an hour of audio), OpenAI or Cloudflare as well, or instead.
- **The gate (TypeSafe's Jev), optional.** It reads every line in about 75 ms for about **$0.0001 a line**, from a few cents to about $0.30 on a busy day, and saves Claude from waking up for every line. Without a key the gate is off and every line wakes Claude, which costs more.
- **The voice** (Pocket TTS), **speech detection** (Silero VAD) and **voiceprints** run on your machine at no charge.
- **Hosting**, if you don't run it on a Mac you already have: about $27 a month for an always-on 2 vCPU / 4 GB Fly machine (prices checked November 2026).
- **Optional add-ons**: Recall.ai for online calls, an R2 bucket for recordings (if you choose to keep them), Supabase for a transcript database. Each is billed by its provider.

These figures are from one deployment; your bill depends on how much your room talks and how much work you hand Lotus.

## Privacy: where your data goes

Lotus records a room, so be exact about what leaves your machine:

| Data | Where it goes |
|---|---|
| **Room audio** | Each utterance goes to **Groq** for transcription, unless you transcribe locally with mlx-whisper on a Mac, or to the services you name in `LOTUS_STT` (Deepgram, OpenAI, Cloudflare). The request carries your team's names and the conversation's last few lines as a hint. Whether Groq keeps it depends on your Groq organisation's settings: turn on Zero Data Retention if it's available to you. By default Lotus itself holds the audio only in memory, until it's transcribed (see Recordings). |
| **Transcribed text** | Goes to **Anthropic** (Claude) for Lotus and its workers, and, if you set a key, to **TypeSafe** (the Jev gate), line by line. |
| **Voiceprints** | Computed and stored on the machine running Lotus (`spk/`). They aren't sent to Groq, Anthropic or TypeSafe. If you choose to pair Lotus with a Lotus ID account, voiceprints people record there are stored by Lotus ID too, and copied to the machines of the people on their Lotus teams, and of a room they join with its code; the ones built on your machine aren't uploaded. If you build them from a notetaker's call recordings, that audio is downloaded from the notetaker. |
| **Recordings** | No room audio is kept by default: it's never written to disk. If you set `LOTUS_KEEP_AUDIO=1`, Lotus writes hourly WAV files to its own disk, and the hourly archive job (`archive.py`) deletes them after 48 hours, or archives them to your own R2 bucket if you give it one. If that job isn't running, they stay until you delete them. Audio used to build voiceprints is kept, on your machine, until you delete it: what people record in setup (`recordings/` in the team's folder) and calls downloaded from a notetaker (`cache/` there). |
| **Transcripts** | Markdown files on Lotus's machine by default; a Supabase database only if you configure one. On a machine paired with Lotus ID, what was said while its owner was out isn't written down, or given to their Lotus. |
| **Work done by workers** | Goes wherever the tools you connect send it (your email, calendar, docs, the web). |
| **Optional services** | Recall.ai (call audio and transcripts), Fireflies, Slack alerts: only if you add their keys. |

If you use Lotus from a phone or browser, or a board over the internet, the room's audio also passes through the relay (`LOTUS_RELAY`, by default the one run by the makers of Lotus), which stores and logs none of it.

So: audio goes to Groq (or stays on your Mac), text goes to Anthropic and optionally TypeSafe, and voiceprints stay on your machine unless you pair it with Lotus ID, which stores the ones recorded there. **Not everything stays local.** Before you switch it on, tell everyone who'll be in earshot, and get consent before enrolling anyone's voice. Voiceprints are biometric data in many places. See **[docs/privacy-and-consent.md](docs/privacy-and-consent.md)**.

## Security

Anything said within earshot can reach Lotus, including a guest, a TV or a video, and Lotus can start workers with full tool access on its host. Keep the dashboard off the public internet, protect the board key, and give workers only the tool access they need. Read **[SECURITY.md](SECURITY.md)** for the threat model and how to report a vulnerability.

## Learn more

- **[How Lotus works](docs/architecture.md)**: every stage from microphone to worker, with the measurements behind each threshold.
- **[Install guide](docs/install.md)** and **[MacBook taste mode](docs/macbook-mode.md)**
- **[Privacy and consent](docs/privacy-and-consent.md)**
- **[Security](SECURITY.md)**
- **[Contributing](CONTRIBUTING.md)**, **[Code of Conduct](CODE_OF_CONDUCT.md)**, **[Changelog](CHANGELOG.md)**

## License

Apache-2.0: see [LICENSE](LICENSE). The board firmware in [`firmware/`](firmware/) is MIT, from [pipecat-ai/pipecat-esp32](https://github.com/pipecat-ai/pipecat-esp32). Speech models and other third-party parts keep their own licences: see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
