# Lotus on a MacBook, no board

Lotus is built around the ReSpeaker XVF3800 board. Until you have one, you can run it on a Mac's own microphone and
speakers. It hears you, answers out loud, and shows the conversation on the dashboard. It is a taste of Lotus and
works less well than the board (see "Limits").

## Run it

`./install.sh --audio mac` installs Lotus and starts it this way in the background ([install.md](install.md)). To run it
in a terminal instead:

```bash
./install.sh --no-wizard
.venv/bin/python wizard.py init --audio mac --no-start   # asks a few questions, writes lotus.env
bash launchd/lotus.sh
```

The first line it prints says which mic and speaker it uses and whether it treated the output as headphones or
speakers. To watch the transcript, run `(set -a; . ./lotus.env; .venv/bin/python -u dashboard.py)` and open
http://127.0.0.1:7861 (or the `LOTUS_DASHBOARD_PORT` in `lotus.env`, if 7861 was taken).

What it needs:

- **A Mac with Apple silicon.** Speech is transcribed on the Mac with mlx-whisper, so no Groq key is needed. The
  first start downloads the Whisper model (`mlx-community/whisper-large-v3-turbo`, about 1.6 GB). On an Intel Mac,
  set `LOTUS_WHISPER=groq` and a `GROQ_API_KEY` instead. Groq also works on Apple silicon if you set both.
- **Microphone permission** for the app you run it from (Terminal, iTerm, VS Code). macOS asks the first time. If you
  said no, Lotus hears only digital silence and says so after 3 s. Allow it in System Settings > Privacy & Security
  > Microphone, then start Lotus again.
- **The models in `spk/models/`:** `silero_vad.onnx` and the two WeSpeaker models. Lotus can't hear anything
  without the VAD model, and it can't tell voices apart without the WeSpeaker models.

## Speakers or headphones

A board has a chip that removes Lotus's own voice from what its mics hear. A laptop has nothing like it, so Lotus
hears itself through the speakers. Measured on a MacBook Pro, about 88% of the mic's frames read as speech while
Lotus talked. Without a fix, Lotus would take its own voice for someone talking over it and stop after a third of
a second.

- **On speakers (the default), Lotus takes turns.** While Lotus speaks, and for 0.3 s after, the mic is replaced
  with silence. Lotus never hears itself, but you can't stop it by talking over it, and whatever you say during
  that time is not heard. Wait for it to finish.
- **On headphones, you can talk over Lotus.** The mic stays open, and speaking over Lotus for about 0.3 s stops it,
  as with the board. Lotus treats the output as headphones when its name looks like headphones (AirPods, "External
  Headphones", "headset", "buds", Sony WH-/WF-). A brand name alone, such as Bose or Beats, counts as speakers, since those brands also make loudspeakers.

You can set it yourself:

| Setting | Effect |
|---|---|
| `LOTUS_HEADPHONES=1` | Headphones: the mic stays open, and talking over Lotus stops it |
| `LOTUS_HEADPHONES=0` | Speakers: Lotus takes turns, whatever the output is called |
| `LOTUS_ECHO_TAIL=0.5` | Keeps the mic silent this many seconds after Lotus finishes (default 0.3) |

The device list is read once, at start. If you plug in or take off headphones, restart Lotus.

**Bluetooth headsets:** macOS often makes AirPods the input as well as the output. Recording from their mic puts them
in headset mode, and playback quality drops while that is active. For better sound, keep the Mac's own mic as the input (System Settings > Sound
> Input) and use the AirPods only for output.

## Who said it (voiceprints)

Lotus names people by voice once they have been enrolled. `onboard.py record` uses the Mac's mic when no board is
plugged in. Have each person sit where they will talk to Lotus, then build the voiceprints:

```bash
.venv/bin/python onboard.py record data/workspace
.venv/bin/python voiceprints.py build data/workspace --no-fireflies
```

The voiceprints are written to `spk/voiceprints.npz`. Start Lotus again so it loads them.

**Expect naming to be less accurate than with the board.** The board gives the voiceprints a cleaner, beam-formed
channel, and the naming thresholds in `speaker.py` were tuned on board audio. A laptop mic hears more of the room and
the keyboard. With real people on a laptop mic, accuracy has not been measured. Expect more lines to stay "Unknown",
and some wrong names. Say who you are if it matters ("It's Priya, ...").

One check on a MacBook Pro (2026-12-01) used synthetic voices, not people. Three macOS voices were enrolled through
the laptop's speakers and mic, about 45 s each, the way `onboard.py record` captures them:

- All 18 test sentences from the enrolled voices were named correctly.
- A fourth, unenrolled voice was named as the closest enrolled voice in 6 of 6 sentences.
- With clean audio straight from `say`, skipping the speakers and mic, the results were the same: 18 of 18, and the
  unenrolled voice named in 6 of 6. On these voices, the laptop mic did not change the naming.
- With only that closest voice enrolled, the unenrolled voice still took its name in 6 of 6 sentences.

The wrong name comes from the scoring when two voices are close, not from the mic. Synthetic voices are not people,
so none of this measures accuracy. It does show that a guest whose voice is near an enrolled person's can be given
that person's name. Enrol everyone who will talk to Lotus.

Without voiceprints, every line is "Unknown". Lotus still answers anyone who says its name, and with no
`TYPESAFE_API_KEY` set, it considers every line.

## How it did on a MacBook Pro (2026-12-01)

There were three spoken questions, played through the speakers with macOS `say`, on M-series silicon with local
mlx-whisper. No person spoke to it.

- **Speed:** Lotus started speaking 2.0 to 2.2 s after the question ended (2002, 2126 and 2160 ms). Of that, 0.8 s is the pause Lotus
  waits for to know you've finished. Whisper had finished by then, and the rest was Claude.
- **Echo:** Lotus's own voice never came back as a line, including a 22 s answer.
- **Dashboard:** the questions and answers showed up there.
- **Naming:** with the synthetic voiceprints above loaded, the line spoken in an enrolled voice came through
  `listen.py` named.
- **Not tried live:** headphones (unit-tested only), and talking over Lotus.
- **The room:** the laptop mic also transcribed other people talking in the room.

## Limits

- **On speakers you can't interrupt Lotus by voice.** Use headphones to get that back.
- **Room pickup is unmeasured.** The board's four mics are made for a room. A laptop mic is made for the person at
  the keyboard. How much is missed or misheard from across a room hasn't been measured.
- **Music, video and calls on the same Mac are heard.** The mic hears everything the speakers play when Lotus is
  not talking, including a video call's far side. Mute Lotus (it has a mute tool, so "Lotus, mute for an hour"
  works), or use headphones.
- **No LED ring**, which is a board feature.
- With `LOTUS_KEEP_AUDIO=1` (off by default: no audio is kept), the recordings in `recordings/` are mono duplicated
  into two channels, rather than the board's two lanes.

## Not done: macOS echo cancellation

macOS has its own echo canceller, the one FaceTime uses. It is available as voice processing on
`AVAudioEngine`'s input node, or as the `VoiceProcessingIO` audio unit. With it, a Mac on speakers might allow
talking over Lotus. It was not used here, for three reasons:

- It needs PyObjC (`pyobjc-framework-AVFoundation`), which Lotus's environment does not include.
- The canceller only removes audio the same engine plays. Lotus's voice would have to move from `sounddevice`
  (`listener.Voice.play`) onto that engine's player node, which means a second playback path to maintain.
- How well it works on Pocket TTS played through laptop speakers, and whether it leaves enough of a voice for the
  VAD and the voiceprints, is unmeasured.

It is worth a try after launch. Prototype it in `mac.py` as an alternative input and output, and compare it with
the turn-taking above on the same recordings.
