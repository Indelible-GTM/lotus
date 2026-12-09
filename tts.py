"""Hosted voices for Lotus, with Pocket TTS behind them (listener.Voice; docs/managed.md, "Voice").

    LOTUS_TTS=fish|elevenlabs|cartesia     unset: Pocket TTS only (the default)
    LOTUS_TTS_VOICE=<voice id>             the provider's voice, else DEFAULT_VOICE below
    FISH_API_KEY / ELEVENLABS_API_KEY / CARTESIA_API_KEY   the provider's key; on a hosted Lotus, one of the host's
                                           shared keys (LOTUS_CLOUD_SHARED_KEYS), so workers never see it

Each piece of a reply goes to the provider as it's handed to Voice.make, and its audio streams back as 16-bit PCM at
Pocket's rate (24 kHz), cut into 80 ms chunks, so the board, the room page and a talk-over (Room.talked_over) work as
they do with Pocket. Pocket stays loaded behind it and says the piece instead, and the rest of that reply (one voice a reply,
never back and forth), when the provider fails, answers with nothing, or hasn't sent audio in time. One slow or failed reply is only
that reply (Dec 6: one start over 0.6 s put a Lotus in another voice for a whole minute); TRIES in a row, or a refused
key or no credit, and the provider is left alone for COOL_S. A stream that breaks off mid-piece has the whole piece said again by
Pocket: an answer is owed (docs/managed.md), so a repeated half-sentence beats a lost one.

The provider is sent the words Lotus says, and nothing else (no audio of the room, no names of who's listening).

On a hosted Lotus none of those are set: it speaks in one of Lotus's own voices (class Lotus, below), which the person picks in setting up
or on their account page (voicepick.py), and listener.Voice makes the provider from that.
"""
import os, queue, threading, time

import numpy as np

FIRST_S = 1.2        # a piece's first audio later than this: Pocket says it. Cartesia's, from sjc, is about 0.1 s (docs/managed.md, "Slow starts")
COLD_S = 2.0         # the same for the first it ever says: a just-started machine's first request took 1.3 s
KEEP_S = 60.0        # a connection quiet longer than this isn't used again. A hosted machine asleep 5 minutes woke to a dead one, and the
                     # request on it hung (Dec 6); a new one costs tens of ms
TRIES = 3            # this many replies in a row slow or failed: left alone for COOL_S
STALL_S = 2.0        # no audio for this long mid-piece: the stream is given up, and Pocket says the piece again
FORGET_S = 600.0     # a failure this long ago no longer counts towards TRIES
COOL_S = 60.0        # Pocket alone for this long, then it is tried again
CHUNK_S = 0.08       # what Voice.play writes at a time: a talk-over stops it within one chunk


class Refused(RuntimeError):
    """The provider answered, but not with audio. Never its own words: they could hold the text it was sent."""
    def __init__(self, name, status): super().__init__(f"{name} answered {status}"); self.status = status


class Provider:
    """One hosted voice: stream(text, sr) yields float32 chunks of CHUNK_S at `sr`."""
    name = key = None
    def __init__(self, key, voice=None, session=None):
        import requests
        self.secret, self.voice = key, voice or self.DEFAULT_VOICE
        self.http = session or requests.Session()   # kept: a reused connection skips the TLS handshake (fresh())

    def fresh(self):
        """Closes what's open if it has been quiet over KEEP_S, by the clock on the wall: a machine's sleep counts."""
        now = time.time()
        if now - getattr(self.http, "used", now) > KEEP_S: self.http.close()   # a Session opens new ones after this
        self.http.used = now

    HOME = None   # a page of the provider's that costs nothing
    def warm(self):
        """Opens the connection before the first reply needs it, in the background: a machine's first took 1.3 s from sjc."""
        def go():
            try: self.fresh(); self.http.get(self.HOME, timeout=5, allow_redirects=False)
            except Exception: pass   # the first reply opens its own
        if self.HOME: threading.Thread(target=go, daemon=True, name=f"tts-{self.name}-warm").start()

    def request(self, text, sr):
        """(url, headers, json body) for one piece."""
        raise NotImplementedError

    def why(self, status):
        """What an answer other than 200 means: Hosted.NOW has the ones that trying again won't fix."""
        return {401: "refused", 403: "refused", 402: "credit", 429: "busy"}.get(status, "down")

    def stream(self, text, sr, stop=None):
        url, headers, body = self.request(text, sr)
        n = int(sr * CHUNK_S) * 2                    # bytes in a chunk (s16le, mono)
        self.fresh()
        with self.http.post(url, headers=headers, json=body, stream=True, timeout=(3, 10)) as r:
            if r.status_code != 200:
                raise Refused(self.name, r.status_code)
            buf = b""
            for b in r.iter_content(chunk_size=4096):
                if stop is not None and stop.is_set(): return
                buf += b
                while len(buf) >= n:
                    yield pcm(buf[:n]); buf = buf[n:]
            if len(buf) >= 2: yield pcm(buf[:len(buf) // 2 * 2])


def pcm(b):
    return np.frombuffer(b, np.int16).astype(np.float32) / 32768


class Fish(Provider):
    """s3-pro over HTTP streaming (docs.fish.audio, Dec 5 2026). "low" latency isn't offered on s3-pro-free."""
    name, key = "fish", "FISH_API_KEY"
    DEFAULT_VOICE = "996e41c17afe408a824e7f8949effeb8"   # "Warm Conversational Female", Voice Library
    MODEL = "s3-pro"
    def request(self, text, sr):
        return ("https://api.fish.audio/v1/tts",
                {"Authorization": f"Bearer {self.secret}", "model": self.MODEL, "Content-Type": "application/json"},
                {"text": text, "reference_id": self.voice, "format": "pcm", "sample_rate": sr, "latency": "low",
                 "normalize": True})


class ElevenLabs(Provider):
    """Flash v2.5 over HTTP streaming, served from the US (elevenlabs.io/docs, Dec 5 2026). The stock voices end Dec 31
    2026; their replacements are Voice Library voices, which a free plan's key can't use."""
    name, key = "elevenlabs", "ELEVENLABS_API_KEY"
    DEFAULT_VOICE = "OZ0L6eISlOejga3XjDFt"   # "Talia - Warm Soft Guide", the stated replacement for Sarah
    MODEL = "eleven_flash_v2_5"
    def request(self, text, sr):
        return (f"https://api.us.elevenlabs.io/v1/text-to-speech/{self.voice}/stream?output_format=pcm_{sr}",
                {"xi-api-key": self.secret, "Content-Type": "application/json"},
                {"text": text, "model_id": self.MODEL})


class Cartesia(Provider):
    """Sonic 3.6 over HTTP (/tts/bytes; docs.cartesia.ai, Dec 5 2026), for someone who runs Lotus themselves with their own key."""
    name, key = "cartesia", "CARTESIA_API_KEY"
    DEFAULT_VOICE, HOME = "db6b0ed5-d5d3-463d-ae85-518a07d3c2b4", "https://api.cartesia.ai/"   # Skylar
    MODEL = "sonic-3.6"   # moves to each new 3.6 by itself; the dated id wasn't tried (docs/managed.md, Dec 6)
    def request(self, text, sr):
        return ("https://api.cartesia.ai/tts/bytes",
                {"Authorization": f"Bearer {self.secret}", "Cartesia-Version": "2026-08-14", "Content-Type": "application/json"},
                {"model_id": self.MODEL, "transcript": text, "voice": {"mode": "id", "id": self.voice}, "language": "en",
                 "output_format": {"container": "raw", "encoding": "pcm_s16le", "sample_rate": sr}})


class Lotus(Provider):
    """Lotus's own voice, through Lotus ID on its own Cartesia account. What's sent is this machine's device
    token, the voice's name and the words; the Cartesia key is never here."""
    name, DEFAULT_VOICE, RATE = "lotus", "skylar", 24000
    def __init__(self, base, token, voice=None, session=None):
        super().__init__(token, voice, session)
        self.base = base.rstrip("/"); self.HOME = self.base + "/healthz"
    def request(self, text, sr):
        if sr != self.RATE: raise ValueError(f"Lotus ID's speech is at {self.RATE} Hz, not {sr}")
        return self.base + "/device/speech", {"Authorization": f"Bearer {self.secret}"}, {"voice": self.voice, "text": text}
    def why(self, status):   # a voicepick.WHY
        return {402: "month", 401: "off", 403: "off", 503: "off", 429: "busy"}.get(status, "down")


PROVIDERS = {p.name: p for p in (Fish, ElevenLabs, Cartesia)}


def provider(name, env=None):
    """The provider `name` (LOTUS_TTS), or None: not one we know, or its key isn't set."""
    env = os.environ if env is None else env
    p = PROVIDERS.get((name or "").strip().lower())
    if not p or not env.get(p.key): return None
    return p(env[p.key], env.get("LOTUS_TTS_VOICE") or None)


class Hosted:
    """A provider with the fallback rules: say() streams a piece's chunks to put() and answers True, or answers False
    having put nothing (Pocket says it), and leaves the provider alone for COOL_S after TRIES failures in a row, or one that trying
    again won't fix (NOW). `note` is told why it was left alone (Provider.why, or "slow"), or None when it worked, for the account page."""
    NOW = ("refused", "credit", "month", "off")
    def __init__(self, p, first_s=FIRST_S, cold_s=COLD_S, stall_s=STALL_S, cool_s=COOL_S, log=print, note=lambda why: None):
        self.p, self.first_s, self.cold_s, self.stall_s, self.cool_s, self.log, self.note = p, first_s, cold_s, stall_s, cool_s, log, note
        self.missed, self.at = 0, 0.0   # failures since it last worked, and when the last was: after a minute alone, one more is enough
        self.until = 0.0   # left alone until then
        self.used = None   # when it last spoke: the log says how long it had been quiet, with how long its first audio took

    def up(self):
        return time.time() >= self.until

    def trip(self, words, why):
        now = time.time()
        self.missed, self.at = (self.missed if now - self.at < FORGET_S else 0) + 1, now
        off = why in self.NOW or self.missed >= TRIES
        self.log(f"         (voice: {self.p.name} {words}; Pocket for {f'{self.cool_s:.0f} s' if off else 'this reply'})")
        if off: self.until = now + self.cool_s; self.tell(why)

    def tell(self, why):
        try: self.note(why)
        except Exception as e: self.log(f"         (voice: couldn't note that: {type(e).__name__})")   # never costs a reply

    def say(self, text, sr, put, cut=lambda: False):
        """Streams the piece's chunks to put() as they arrive. True once it's all streamed, or cut off (`cut`: the reply
        was talked over; looked at while waiting too, so a slow provider never holds the next reply back). False when Pocket
        should say it: nothing was put if the provider failed before its first audio, else the piece broke off and Pocket says
        all of it again."""
        got, stop = queue.Queue(), threading.Event()
        def pull():
            try:
                for c in self.p.stream(text, sr, stop): got.put(c)
                got.put(None)
            except Exception as e: got.put(e)
        threading.Thread(target=pull, daemon=True, name=f"tts-{self.p.name}").start()
        n, wait, t0 = 0, self.first_s if self.used else self.cold_s, time.time()
        end = time.monotonic() + wait
        while True:
            if cut(): stop.set(); self.missed = 0 if n else self.missed; return True
            try: c = got.get(timeout=max(0.0, min(0.1, end - time.monotonic())))
            except queue.Empty:
                if time.monotonic() < end: continue
                stop.set(); self.trip(f"sent no audio for {wait:.1f} s" + (" mid-piece" if n else ""), "slow"); return False
            if isinstance(c, Exception):
                stop.set(); self.trip(f"failed ({c if isinstance(c, Refused) else type(c).__name__})",
                                      self.p.why(c.status) if isinstance(c, Refused) else "down"); return False
            if c is None:
                if not n: self.trip("answered with no audio", "down"); return False
                self.missed = 0; self.tell(None); return True
            if not n:
                quiet = f"{t0 - self.used:.0f} s after it last spoke" if self.used else "its first"
                self.log(f"         (voice: {self.p.name}, first audio in {(time.time() - t0) * 1000:.0f} ms, {quiet})"); self.used = time.time()
            put(c); n, wait = n + 1, self.stall_s; end = time.monotonic() + wait
