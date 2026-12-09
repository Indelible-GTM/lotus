# The LED ring: what it should say (proposal)

Status: Option A is built (firmware and server), not yet flashed or deployed. "What changes for A" describes what was
built.

## Why the ring is always green today

Read from the code, not measured on the board:

1. **Speaking latches on after the first reply.** `update_is_playing` (`firmware/src/media.cpp`, ~line 880) sets
   `is_playing` when a decoded frame has a sample outside ±1. It clears only after `PLAYBACK_SILENCE_FRAMES` (20)
   silent frames in a row. But it runs only when a frame arrives (`push_decoded_to_ring`). Over WebRTC, silent frames
   kept arriving between replies. Over the WebSocket they don't: `board.py`'s `talk()` sends nothing while its buffer is
   empty, and only `Speaker.write` fills that buffer, during a reply. So once a reply ends the countdown never runs, and
   `pipecat_led_step()` (~line 1525) falls through to `else if (is_playing) -> LED_SPEAKING`: the green comet, forever.
   (The server is not streaming near-silence; it is sending nothing.)
2. **Nothing sets a server phase.** `pipecat_led_set_phase` is called only from `rtvi.cpp` and `rtvi_callbacks.cpp`,
   which listen on the old WebRTC data channel. `ws.cpp` handles binary Opus frames and the text `"flush"`, and nothing
   else. `board.py` sends only those two things. So `PHASE_WAITING/THINKING/SPEAKING` never happen.
3. **Idle is loud anyway.** With the latch fixed, idle would be `LED_IDLE`: a full-brightness flowing rainbow (the enum
   comment says "dim cyan breathing", but the renderer draws a rainbow). So it would look busy all the time.
4. **Offline looks like idle-off.** No socket means `LED_OFF`, which is dark. That is the same as a calm "nothing
   happening" ring, and the same as an unplugged board.

Fix 1 is needed whatever the design. "Speaking" should be decided by the board itself. The server queues up to
`LEAD` = 1 s ahead and can `flush`, so a "speaking" message from the server would come early and stay wrong after a
flush. The board knows the truth: audio is in `play_ring`, or a frame arrived in the last ~300 ms.

## What's worth showing

In a busy office nobody watches the board. The ring should be dark when all is well and nothing is happening. It
should catch an eye only when it says something a person would act on, or wants to know:

- **Is it hearing me / did it get that?** It noticed its name and is working on an answer.
- **Is it talking?** Mostly obvious from the sound. A light helps across the room and in a noisy moment.
- **Is it on a task?** Workers are running in the background (`logs/workers.json`).
- **Is the mic private?** Mute (`logs/mute.json`). This matters most for an always-on mic, especially the `recording`
  level, where nothing is written down.
- **Is something wrong?** The board is off its socket, or Groq is failing (`logs/groq.json`), or Opus is stuck
  (`logs/turn.json`).

Room speech on its own ("people are talking near it") is not worth a light. It would be on most of the day and mean
nothing.

## Option A: Quiet ring (recommended)

Dark by default. One state shows at a time, highest first:

| State | Who decides | Look |
|---|---|---|
| Offline | board (socket down > 10 s) | one LED, red, slow blink (1 s on, 3 s off) |
| Speaking | board (`play_ring` not empty, or a frame in the last 300 ms) | whole ring, soft white, slow breathe (30-60% brightness) |
| Trouble | server | one LED, red, slow blink (same as offline: "check Slack") |
| Private | server (mute level `recording`) | whole ring, steady dim red |
| Muted | server (mute level `agent`) | whole ring, steady dim amber |
| Addressed | server (name heard or a turn open, until the reply starts) | cyan arc pointing at the talker (the existing `LED_WAITING` beam code), dim cyan base |
| Working | server (one or more workers running) | one dim blue dot orbiting slowly (one lap per ~6 s) |
| Idle | server, or no message for 30 s | dark, except one very dim white "pilot" LED at a fixed position |

Notes:

- **Offline and Trouble look the same on purpose.** People only need "something's wrong, look at Slack", and the
  watchdog's alert in the alert channel already says which check failed. That's one fewer thing to learn.
- **The pilot LED** keeps "dark" from being confused with "unplugged", and is the board's steady "Lotus is listening"
  notice for the people in the room (Dec 3, privacy): on by default, steady, never blinking, white, so it can't be
  mistaken for muted (amber) or private (red). `PIPECAT_LED_PILOT=0` in `firmware/.env` turns it off, but leave it on
  wherever people who didn't set Lotus up can hear it. It takes effect on a board only once that board is reflashed.
- **Mute uses steady colour, not animation**: it's a long state and should feel calm. Red for private follows the
  common "mic off" convention. Amber for agent mute means "recording, but Lotus isn't acting on it".
- **Brightness**: everything runs at or below today's `PIPECAT_LED_BRIGHTNESS` (150). Only speaking and the addressed
  arc get near it.

## Option B: Presence ring

Like A, but it also shows the room. A very dim white glow fills the ring while the VAD hears speech, and brightens to
the cyan arc when Lotus is addressed. Working, mute and trouble are as in A.

- Pro: it tells people "it hears the room", which some will find reassuring with an always-on mic.
- Con: it is lit most of the working day, so it stops meaning anything, which is today's problem again. It also needs a
  steady stream of VAD on/off messages from `listen.py`.

## Option C: One colour for the whole ring

The whole ring is always one steady colour at low brightness: green (all good), blue (working), amber (muted), red
(something wrong). It brightens while speaking. There's no beam and no orbit.

- Pro: the simplest firmware (`xvf_led_fill` plus a breathe). It reads from across the room.
- Con: it is never dark, and "green, all good" is the always-on ring again. It can't show "it heard you", which is the
  one moment people actually look at it.

## Why A

It is dark when nothing is happening. It lights up for the moments people care about: being heard, being answered,
privacy, and trouble. The two most time-sensitive states (speaking, offline) are decided by the board, so they're right
even when messages are late or the socket is down. It reuses the beam renderer that already exists.

## What changes for A

### Board (`firmware/src/media.cpp`, `ws.cpp`)

1. **Speaking**: stop deriving the LED from `is_playing`. Use "`play_ring_count() > 0` or a frame arrived within
   300 ms". Fix the latch too: clear `is_playing` when no frame has arrived for ~300 ms. It also gates
   `push_decoded_to_ring` and `pipecat_reset_audio_decoder`, so test a reply's first syllable after the change.
2. **New states**: replace `LedState`/`ServerPhase` with the eight states above. Rewrite `led_render`: dark plus pilot,
   breathe, steady fill, one-LED blink, the orbiting dot, and the existing beam for Addressed. Remove the rainbow and
   the comet.
3. **Offline**: track when the socket dropped (`ws.cpp`, `WEBSOCKET_EVENT_DISCONNECTED`). After 10 s, show Offline.
   Before that, keep the last state, so a quick reconnect doesn't blink.
4. **Control message**: in `ws.cpp`'s `on_event`, a text frame starting with `led:` sets the server state, through the
   same atomics `pipecat_led_set_phase` uses (keep `LED_PHASE_TTL_MS` = 30 s, so a lost link falls back to Idle).
   Format: `led:<state>`, where state is `idle | work | addressed | muted | private | trouble`. It's plain text, so no
   JSON parser is needed, like `"flush"` today.

### Server (`board.py`, `listener.py`, `listen.py`)

1. **`Wifi.lights(ws)`** in `board.py`, a coroutine started beside `talk()` for each board connection. It works out
   the one state (`led_state`, by the priority above) and sends `led:<state>` at once on connecting, on every change,
   and every 10 s, so a reconnect or a dropped frame heals itself.
2. **Inputs.** The slow ones come from the files Lotus already keeps, read every 2 s (`led_inputs`): the mute level
   (`logs/mute.json`), workers (`logs/workers.json`), and trouble (`logs/groq.json` with 3+ failures in a row, or
   `logs/turn.json` open for 5 min, the watchdog's tests). Only "addressed" is pushed, through `Wifi.led(addressed)`:
   `Room.flush` sets it as lines go to Lotus; the first audio of the reply (`Voice.play`), the end of the turn, or a
   session that dies clears it, and it runs out by itself after 60 s. On USB (no Wi-Fi board) it does nothing.

### Rollout

1. The server side can ship first. Today's firmware ignores text frames other than `"flush"` (`ws.cpp` only acts on an
   exact 5-byte `flush`), so `led:` messages do nothing until the board knows them.
2. Then build and OTA the firmware (`http://<board>/ota/upload`). Check by watching the ring through a day: dark at
   rest, a cyan arc on "Lotus, ...", white while it talks, dark again within a second after, red when the Fly app is
   stopped.

## Open questions

- The pilot LED: on by default, or fully dark at rest? Decided Dec 3: on by default (the listening notice).
- Should **Working** also show while muted? As written, mute hides it; a muted Lotus can still have workers running.
- Is amber vs red for the two mute levels the right split, or should both be red?
