#!/usr/bin/env python3
"""Turn a computer with a microphone and a speaker into a Lotus device (docs/devices.md explains every line).

    pip install aiohttp numpy sounddevice
    python3 lotus_device.py pair --lotus-id https://<your Lotus ID site>     # once: shows a code, waits for you
    python3 lotus_device.py run                                              # then: Lotus hears and answers here

It connects the way a Lotus board does: a device key from pairing, one WebSocket to the relay's /board, 20 ms frames
of 16 kHz audio both ways (16-bit PCM here, after "codec:pcm"), "led:<state>" and "flush" from Lotus.

  run --half-duplex   mutes the microphone while Lotus speaks (on by default: a plain mic and speaker hear each other)
  run --full-duplex   keeps it open, so you can talk over Lotus (use headphones, or a speakerphone that cancels echo)
  run --in a.wav --out b.wav   a 16 kHz mono WAV instead of the mic, and Lotus's voice to a file (for testing)
"""
import argparse, asyncio, collections, contextlib, json, os, sys, threading, time, wave
import aiohttp, numpy as np

SR, FRAME = 16000, 320                      # 16 kHz, 20 ms
KEY_FILE = os.path.expanduser("~/.config/lotus-device.json")
TAIL_S = 0.3                                # half duplex: the mic stays muted this long after Lotus stops


def save_key(d):
    os.makedirs(os.path.dirname(KEY_FILE), exist_ok=True)
    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # the key is a password: only you can read it
    os.fchmod(fd, 0o600)                                                    # even if the file was already there
    with os.fdopen(fd, "w") as f: json.dump(d, f)


async def pair(a):
    base = a.lotus_id.rstrip("/")
    async with aiohttp.ClientSession() as s:
        async with s.post(base + "/devices/pair/start", json={"kind": "board", "name": a.name}) as r:
            if r.status != 200: sys.exit(f"Lotus ID said {r.status}: {await r.text()}")
            start = await r.json()
        print(f"\nOn your phone, signed in to Lotus, open:\n\n    {start['url']}\n\nand press Pair. (Code {start['code']}, "
              f"good for {start['expires_in'] // 60} minutes.)\n")
        while True:
            await asyncio.sleep(2)
            async with s.post(base + "/devices/pair/poll", json={"poll": start["poll"]}) as r:
                if r.status == 202: continue
                if r.status != 200: sys.exit(f"Pairing stopped: {(await r.json()).get('error', r.status)}")
                done = await r.json()
                save_key({"key": done["token"], "lotus_id": base, "device": done["device"]})
                print(f"Paired as {done['device']['name']} for {done['person'].get('name') or 'you'}. Key saved in {KEY_FILE}.")
                return


class Speaker:
    """Lotus's voice arrives up to a second ahead, in bursts: queue it and play it at its own pace. The audio thread
    takes from the queue while the network adds to it, hence the lock."""
    def __init__(self, out=None):
        self.frames, self.out, self.lock = collections.deque(), out, threading.Lock()
        self.last_sound = 0.0

    def add(self, x):
        with self.lock: self.frames.append(x); self.last_sound = time.monotonic()
        if self.out: self.out.writeframes(x.tobytes())

    def take(self, n):
        """The next n samples to play; silence where the queue runs out."""
        out, i = np.zeros(n, np.int16), 0
        with self.lock:
            while i < n and self.frames:
                x = self.frames[0]; k = min(n - i, len(x))
                out[i:i + k] = x[:k]; i += k
                if k == len(x): self.frames.popleft()
                else: self.frames[0] = x[k:]
            if i: self.last_sound = time.monotonic()
        return out

    def flush(self):   # Lotus was talked over: drop what it hadn't said yet
        with self.lock: self.frames.clear()

    def busy(self): return bool(self.frames) or time.monotonic() - self.last_sound < TAIL_S


async def run(a):
    try: key = json.load(open(KEY_FILE))
    except OSError: sys.exit(f"Not paired yet: run `{sys.argv[0]} pair --lotus-id <your Lotus ID site>` first.")
    out = wave.open(a.out, "wb") if a.out else None
    if out: out.setnchannels(1); out.setsampwidth(2); out.setframerate(SR)
    spk, mic = Speaker(out), asyncio.Queue()
    loop = asyncio.get_running_loop()
    streams = []
    if a.inp:   # a WAV as the microphone, at real time
        with wave.open(a.inp) as w: clip = np.frombuffer(w.readframes(w.getnframes()), "<i2")
        async def feed():
            t, i = time.monotonic(), 0
            while True:
                x = clip[i:i + FRAME] if i < len(clip) else np.zeros(FRAME, np.int16); i += FRAME
                await mic.put(np.pad(x, (0, FRAME - len(x)))); t += FRAME / SR
                await asyncio.sleep(max(0, t - time.monotonic()))
        streams.append(asyncio.ensure_future(feed()))
    else:
        import sounddevice as sd
        s_in = sd.InputStream(samplerate=SR, channels=1, dtype="int16", blocksize=FRAME,
                              callback=lambda x, *_: loop.call_soon_threadsafe(mic.put_nowait, x[:, 0].copy()))
        s_out = sd.OutputStream(samplerate=SR, channels=1, dtype="int16", blocksize=FRAME,
                                callback=lambda o, n, *_: o.__setitem__(slice(None), spk.take(n)[:, None]))
        s_in.start(); s_out.start(); streams += [s_in, s_out]
    if a.out:   # no speaker: Lotus's voice is "played" (taken from the queue) at real time
        async def drain():
            while True: spk.take(FRAME); await asyncio.sleep(FRAME / SR)
        streams.append(asyncio.ensure_future(drain()))

    wait = 1
    async with aiohttp.ClientSession() as s:
        while True:
            try:
                async with s.ws_connect(a.relay.rstrip("/") + "/board", headers={"Authorization": "Bearer " + key["key"]},
                                        heartbeat=20) as ws:
                    print("Connected. Waiting for Lotus to open the room…")
                    await session(ws, a, spk, mic)
                    wait = 1   # it connected: start the waits again from a second
            except aiohttp.WSServerHandshakeError as e:
                if e.status == 403: sys.exit("The relay refused this device's key: it was removed. Pair it again.")
                print(f"The relay said {e.status}; trying again.")
            except (aiohttp.ClientError, OSError) as e: print(f"No connection ({type(e).__name__}); trying again.")
            await asyncio.sleep(wait); wait = min(wait * 2, 60)


async def session(ws, a, spk, mic):
    """One connection, until it drops."""
    in_room = False

    async def send_mic():
        while True:
            x = await mic.get()
            if not in_room: continue                          # audio before the room opens goes nowhere
            if a.half_duplex and spk.busy(): x = np.zeros(FRAME, np.int16)   # Lotus is speaking: send silence, not nothing
            await ws.send_bytes(x.astype("<i2").tobytes())

    sender = asyncio.ensure_future(send_mic())
    try:
        async for m in ws:
            if m.type == aiohttp.WSMsgType.BINARY:
                spk.add(np.frombuffer(m.data[: len(m.data) // 2 * 2], "<i2").copy())
            elif m.type == aiohttp.WSMsgType.TEXT:
                if m.data.startswith("led:"):
                    # The ring's state, sent when the room opens, on every change and every 10 s. A board gets no
                    # other sign that it is in a room (or in a new one, after its Lotus restarted), so the codec is
                    # chosen again each time: harmless when nothing changed.
                    await ws.send_str("codec:pcm")
                    if not in_room: print("In the room: talk to Lotus.")
                    in_room = True
                    if m.data[4:] != a.shown: a.shown = m.data[4:]; print(f"  ({a.shown})")
                elif m.data == "flush": spk.flush()
        print("Disconnected." if in_room else "Disconnected before the room opened.")
    finally:
        sender.cancel()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pair"); p.add_argument("--lotus-id", required=True); p.add_argument("--name", default="My Lotus device")
    r = sub.add_parser("run")
    r.add_argument("--relay", default=os.environ.get("LOTUS_RELAY", "wss://lotus-relay.fly.dev"))
    g = r.add_mutually_exclusive_group()
    g.add_argument("--half-duplex", dest="half_duplex", action="store_true", default=True)
    g.add_argument("--full-duplex", dest="half_duplex", action="store_false")
    r.add_argument("--in", dest="inp"); r.add_argument("--out")
    a = ap.parse_args(); a.shown = None
    with contextlib.suppress(KeyboardInterrupt): asyncio.run(pair(a) if a.cmd == "pair" else run(a))


if __name__ == "__main__":
    main()
