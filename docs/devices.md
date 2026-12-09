# Make your own Lotus device

A Lotus device is anything with a microphone and a speaker that gives Lotus ears and a voice in a room. Lotus's own
board is one. A phone's browser is another. This page explains how to make your own: a Raspberry Pi with a USB
speakerphone, an old laptop, an ESP32 with a mic and an amplifier. It describes what the relay and Lotus actually do
today, and ends with a short Python script that works.

The device never runs Lotus itself. Lotus runs on your Mac, or on your hosted Lotus machine. The device only streams
sound to it and plays its replies, through the relay: a small service that joins your device to your own Lotus. Your
Lotus is behind your home or office network and only dials out, so the relay is where the two meet.

```
your device ──wss──▶ relay ◀──wss── your Lotus (Mac or hosted machine)
```

## 1. Pairing: getting a device key

A device needs a **device key**: a long random string starting `lotus_dev_`. It proves to the relay which person the
device belongs to. Treat it like a password: anyone holding it can open a room on your Lotus.

Pairing is three calls to your Lotus ID site (the site where you signed up; with a self-hosted setup, whatever
`LOTUS_ID_URL` points to). The device needs no account or password of its own.

1. **The device asks for a code**, with no credential:

   ```
   POST /devices/pair/start   {"kind": "board", "name": "Kitchen speaker"}
   → {"code": "K7Q2-M9XD", "url": "https://<site>/pair?code=K7Q2-M9XD", "poll": "<secret>", "expires_in": 600}
   ```

   Show `url` to the person, as text or as a QR code. Keep `poll` to the device: it is a separate secret, so
   someone who sees the code or the QR can't use it to get the key.
2. **The person opens the url on their phone**, signed in to Lotus, and presses **Pair**. The device is now theirs,
   with the name you gave it.
3. **The device asks every 2 seconds** whether that has happened:

   ```
   POST /devices/pair/poll    {"poll": "<secret>"}
   → 202 {"status": "waiting"}                                    (not yet: ask again in 2 s)
   → 200 {"status": "paired", "token": "lotus_dev_…", "device": {…}, "person": {…}}   (once)
   → 410                                                          (already handed over, or the code expired)
   ```

   The key comes back exactly once. Save it somewhere only the device can read.

The code works for 10 minutes. After that, start again.

**Removing a device.** The person removes it from the Devices list on their account page. From then on, the relay
refuses the key: a device trying to connect gets `403`. A device that is already connected is cut off at once (if
the relay can't be told just then, at its next check of the key, within a minute). After a refusal the relay
doesn't ask Lotus ID about that key again for 5 minutes, so it answers your retries straight away. Once refused, the
device should stop retrying and ask to be paired again.

## 2. Connecting to the relay

The device opens one WebSocket and keeps it open for as long as it should hear the room:

```
wss://<relay>/board                 with the header   Authorization: Bearer lotus_dev_…
```

The relay also takes the key as `wss://<relay>/board?key=lotus_dev_…`, for devices that can't set headers (a board's
firmware can't). Use the header when you can: addresses end up in logs more often than headers do.

What happens next:

- **The key is wrong or removed:** the connection is refused with `403`. If Lotus ID can't be reached, it is `503`:
  try again in a few seconds.
- **The key is good:** the WebSocket opens. The relay then asks your Lotus to open a room for the device. If your
  Lotus is a hosted machine that is asleep, the relay wakes it. Meanwhile the device is sent `led:work`, so its light
  can show something is happening. Waking takes a few seconds; starting a machine from cold can take tens of seconds.
- **Your Lotus opens the room:** the device starts getting `led:<state>` messages, the first one at once. That is
  your sign the room is open (the `led:work` sent while a machine wakes can come first; that's harmless, as you'll
  see in section 3). Audio sent before the room opens is thrown away.
- **Your Lotus isn't running** (your Mac is off, say): the device stays connected and the relay keeps trying, with
  growing waits. You don't need to reconnect. The same goes if your Lotus restarts while you are in the room. While it
  waits, the device gets `led:work` every 10 seconds, then `led:trouble` after a minute.
- **You tap "Use this device instead" on your phone or browser:** the room moves there. The device stays connected and
  gets `led:muted` until the room is given back.

The relay sends a WebSocket ping every 20 seconds. Most WebSocket libraries answer pings by themselves; make sure
yours does, or the connection will be dropped.

## 3. Audio, both ways

Each binary WebSocket message is **one 20 ms frame of 16 kHz audio**. That is 320 samples, so 50 messages a second
each way.

There are two formats. Pick one per connection:

| | Opus (the default) | 16-bit PCM |
|---|---|---|
| How to choose it | Do nothing | Send the text message `codec:pcm` once the room is open |
| Mic up | One Opus packet per 20 ms frame, 16 kHz, mono (or stereo, see below) | 640 bytes: 320 little-endian signed 16-bit samples, mono |
| Voice down | One Opus packet per 20 ms frame, 16 kHz, mono | 640 bytes, the same format |
| Bandwidth each way | about 32 kbit/s | 256 kbit/s |

PCM is much simpler: no Opus library needed. Opus uses an eighth of the data, which matters on a weak network.

**Send `codec:pcm` again with every `led:` message.** The choice only counts once you are in the room. While a
hosted Lotus wakes, the relay sends `led:work` before the room is open, and a `codec:pcm` sent then is thrown away.
Sending `codec:pcm` every time you get an `led:` message costs nothing and covers this: an `led:` message comes the
moment the room opens, and at least every 10 seconds after.

**The mic.** Send frames continuously, at real time, for as long as you're connected. Send silence (zeros) rather
than nothing when you have nothing to send: Lotus keeps its clock by the frames it receives.

A stereo Opus stream is allowed: the right channel is the "processed" lane (echo already removed), which Lotus
transcribes and uses to hear speech and to notice someone talking over it; the left one is the raw voice, which it
uses for voiceprints. Lotus's own board sends both lanes this way. A mono device (and any PCM one) sends one channel,
and Lotus uses it for both.

**Lotus's voice.** Lotus sends its voice **up to a second ahead** of real time, in bursts, because the internet
delivers in bursts. Don't play frames the moment they arrive. Put them in a queue and play from it at a steady 16 kHz.
Between replies nothing is sent, so an empty queue simply means silence.

## 4. Text messages

From Lotus to the device:

| Message | What it means | What to do |
|---|---|---|
| `led:idle` | Listening | Optional: a dim light |
| `led:addressed` | Someone spoke to Lotus; it's thinking | Optional: show it's on it |
| `led:work` | Working on something in the background, or the machine is waking | Optional |
| `led:muted` | Muted for a while ("Lotus, mute for 10 minutes"), or another of your devices has the room | Optional: show muted |
| `led:private` | Not recording at all | Optional: show it clearly |
| `led:trouble` | Something is wrong on Lotus's side | Optional |
| `flush` | Someone talked over Lotus and it stopped | **Empty your playback queue at once** |

`led:` messages come on every change, and again at least every 10 seconds. Lotus never sends "speaking": the device
knows that itself, because it is playing audio.

From the device to Lotus, there is only `codec:pcm`.

A device connected to `/board` is sent no other messages: no JSON, no "ready". The first `led:` message usually means
the room is open; while a hosted Lotus wakes, `led:work` can come first. Audio sent before the room opens is simply
thrown away, so start streaming at the first `led:`. If the connection closes, reconnect, waiting a little longer each
time (1 s, 2 s, 4 s, … up to a minute). The relay is restarted now and then for an update: the connection closes, and you reconnect the same way.

There is no message for "mute" or "stop" from the device: the person says it, and Lotus hears it. To mute your
device's microphone yourself, send silence.

## 5. A working example

[`examples/lotus_device.py`](../examples/lotus_device.py) is about 170 lines of Python. It turns any computer with a
microphone and a speaker into a Lotus device:

```bash
pip install aiohttp numpy sounddevice
python3 examples/lotus_device.py pair --lotus-id https://<your Lotus ID site> --name "Desk speaker"
python3 examples/lotus_device.py run              # add --relay wss://<relay> if you run your own
```

It pairs as described above and saves the key in `~/.config/lotus-device.json`, readable only by you. It connects to
`/board`, waits for the first `led:`, and then sends `codec:pcm` with every `led:`. It streams the microphone at
20 ms, queues Lotus's voice and plays it at its own pace, and empties the queue on `flush`. It reconnects with growing
waits, and stops if its key is removed.

The core of it, the part every device needs:

```python
async with session.ws_connect(relay + "/board", headers={"Authorization": "Bearer " + key}) as ws:
    in_room = False
    async def send_mic():                       # 50 frames a second, for as long as we're connected
        while True:
            frame = await mic.get()             # 320 int16 samples
            if in_room: await ws.send_bytes(frame.astype("<i2").tobytes())
    sender = asyncio.ensure_future(send_mic())
    async for m in ws:
        if m.type == aiohttp.WSMsgType.BINARY:
            speaker.add(np.frombuffer(m.data, "<i2"))      # queued, played at 16 kHz
        elif m.data.startswith("led:"):
            await ws.send_str("codec:pcm")      # every time: a new room starts in Opus
            in_room = True
        elif m.data == "flush":
            speaker.flush()                     # talked over: drop what's queued
    sender.cancel()
```

To test without a microphone or speaker: `run --in question.wav --out reply.wav` reads a 16 kHz mono WAV as the
microphone and writes Lotus's voice to a file.

## 6. Limits to know about

- **Echo.** If your microphone hears your speaker, Lotus hears itself. It may take its own voice for someone talking
  over it, and stop mid-sentence. There are three ways out:
  - **A device that cancels echo.** A conference speakerphone, a USB speakerphone, or a phone or laptop browser. Lotus's
    own board does this with its sound chip.
  - **Headphones.**
  - **Half duplex.** The microphone sends silence while Lotus speaks, and for 0.3 s after. Nobody can then talk over
    Lotus, but it never hears itself.

  The example script is half duplex by default; `--full-duplex` turns that off.
- **One room per Lotus.** A person's Lotus listens to one room at a time:
  - **A device takes precedence over a phone or browser.** While a device is connected, a phone opening the room page
    is told the board has the room, and pages stay out for a minute after the device leaves.
  - **Between two pages, the newest wins.** The one it replaces is told so.
  - **Two devices for one person** knock each other out: each time one is seated, the other is disconnected,
    reconnects and is seated in its place.

  Give each person one always-on device.
- **Always on.** A connected device keeps its room open, and with it the person's Lotus. On a hosted machine, that
  means it never goes to sleep while the device is connected. That's what a room device is for. But a device left
  connected all day in an empty room keeps a hosted machine running all day.
- **Battery.** Streaming 50 frames a second both ways keeps the radio and the processor busy. A battery device will
  last hours, not days. Mains power is the practical choice. There's no "wake word on the device" mode: Lotus listens
  on its side, so the stream has to run.
- **What the relay sees.** It passes your audio through and stores none of it. The connection to the relay is
  encrypted (TLS). End-to-end encryption between the device and your Lotus isn't built yet.
