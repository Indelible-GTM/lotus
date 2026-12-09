"""Is it Lotus's own voice that a room page's mic hears? Its browser is meant to take that out, and on some phones it doesn't:
on Dec 6 two replies in a row stopped for "someone talking", and the lines heard then were Lotus's own words.

board.Wifi keeps one OwnVoice per page socket (never for a board: its chip has its own rule, listener.Room.echo_until) and
gives it the audio it sends, with when each frame should play. listen.py gives it what the mic hears, and asks it before
anyone stops Lotus (Listener.talk_over). Two measures of the mic's last moments, against what was sent up to 1.5 s before:

- score (match): is the sent audio in there at all, at any lag? Both are flattened first, so a small speaker, a room and a
  codec in between change little.
- share (foreign): at that lag, how much of what the mic hears doesn't follow the sent audio? Near 0 for an echo, however
  loud; past SHARE once someone talks over it. Nothing is learned for it, so a changed volume, a canceller that catches up
  or a wrong guess before can't hide a person.

A socket starts clean: someone talking stops Lotus as soon as they would on a board, unless both measures say it's Lotus. The
first time they do (or the words of a line do: Room.on_line) it's leaky, until the page reconnects. From then on a reply is
looked at every 0.1 s of speech, and two looks in a row that find someone else stop it. docs/room.md has the measurements.
"""
import functools, threading
import numpy as np

SR, FRAME = 16000, 512             # listen.py's
MIC, SENT = 8192, 32768            # samples: the mic's last 0.5 s, looked for in the 2 s that should have played by now
FAR = SENT - MIC                   # so a lag of up to 1.5 s: the way to the phone and back, its buffers, a Bluetooth speaker
SHORT = 4096                       # 0.26 s: what `foreign` is asked about, so a person shows soon after they begin
BAND = (300, 5500)                 # Hz: what a phone's speaker, its mic and Opus all pass
RING = 1 << 16                     # samples of sent audio kept: 4 s, of which up to board.LEAD is yet to play
MATCH, AGAIN = 10.0, 7.0           # the least score: on a clean page, and on a leaky one, where the share decides
SHARE = 0.4                        # more than this of the sound isn't the sent audio: someone else is talking
FIRST, EVERY, ODD = 9, 3, 2        # leaky: speech frames before the first look (listen.OVER), between looks, and looks in a row that find someone
# Whatever the looks say, this much speech with no pause of PAUSE in it stops Lotus, so nobody is shut out by a wrong match. Its
# own voice pauses: the longest such stretch in the echo of 230 made-up 16 s replies was 6.8 s.
BOUND, PAUSE = round(8 * SR / FRAME), round(0.3 * SR / FRAME)
TRAIL = SHORT                      # past the end of its echo, the room's own: 0.26 s
RISE, FALL = 1.02, 0.1             # the room's noise, frame by frame: followed down fast and up slowly, so a voice's edges aren't noise
LO, HI = (f * SENT // SR for f in BAND)
BINS = slice(*np.searchsorted(np.fft.rfftfreq(FRAME, 1 / SR), BAND))
HANN = np.hanning(FRAME).astype(np.float32)
RAMP = (0.5 - 0.5 * np.cos(np.pi * np.arange(256) / 256)).astype(np.float32)


def taper(x):
    x = x - x.mean(); x[:256] *= RAMP; x[-256:] *= RAMP[::-1]
    return x


def match(mic, sent):
    """(score, lag): MIC samples of the mic looked for in the SENT samples that end with them, and how far the best lag (0 to FAR
    samples) stands out from the rest: the whitened cross-correlation's peak over its rms."""
    x = np.conj(np.fft.rfft(taper(mic), SENT)[LO:HI]) * np.fft.rfft(taper(sent))[LO:HI]
    flat = np.zeros(SENT // 2 + 1, np.complex64); flat[LO:HI] = x / (np.abs(x) + 1e-9)
    c = np.abs(np.fft.irfft(flat)[:FAR + 1]); k = int(c.argmax())
    return float(c[k] / (np.sqrt(np.mean(c * c)) + 1e-12)), FAR - k


def spectra(x): return np.fft.rfft(np.lib.stride_tricks.sliding_window_view(x, FRAME)[::FRAME // 4] * HANN)[:, BINS]


def foreign(mic, sent, noise=0.0):
    """The share of the mic's sound, past the room's `noise`, that isn't the same stretch of sent audio. In an echo each frequency
    keeps its turn of phase against the sent audio from moment to moment, whatever the speaker and the room did to it; a voice
    of someone's own doesn't."""
    M = spectra(mic); x = M * np.conj(spectra(sent)); x /= np.abs(x) + 1e-9
    turn = x.sum(0); turn /= np.abs(turn) + 1e-9
    e = np.abs(M) ** 2
    other = (e * np.clip(1 - (x * np.conj(turn)).real, 0, 1)).sum(1).mean()
    return float(max(0.0, other - noise) / max(e.sum(1).mean() - noise, 1e-9))


def safe(f):
    """A mistake in here never reaches the threads that carry the sound: it's said once, and the check is off until the page
    reconnects (judge then goes by the count alone, as before there was a check)."""
    @functools.wraps(f)
    def run(self, *a):
        if self.off: return None
        try: return f(self, *a)
        except Exception as e:
            self.off = True
            print(f"         (own voice: the check failed, {type(e).__name__}: {str(e)[:80]}; off until the page reconnects)")
    return run


class OwnVoice:
    """One page socket's. sent() is called on board.Wifi's loop, cut() on the voice's thread, the rest on listen.py's."""
    def __init__(self):
        self.lock = threading.Lock()                    # for the ring: held to copy, never to compute
        self.ring, self.end = np.zeros(RING, np.int16), 0   # the audio sent, each sample at its time (s * SR); the first one not sent
        self.mic, self.n = np.zeros(MIC, np.int16), 0       # what the mic heard last; how much it has heard
        self.base, self.at = 0.0, 0.0                       # the time of its first sample; when its last frame came
        self.noise, self.score, self.share = 0.0, 0.0, 1.0
        self.leaky = self.off = False
        self.knows, self.until = False, 0.0                 # it has known Lotus's voice by its sound; till when only BOUND stops Lotus (Room.on_line)
        self.begin()

    @safe
    def sent(self, x, t):
        """A frame of Lotus's voice goes to the page, where it should play from `t`."""
        with self.lock:
            p = self.end if abs(t * SR - self.end) < FRAME // 4 else round(t * SR)   # right after the one before, whatever the clock's rounding
            if p > self.end: self.ring[np.arange(max(self.end, p - RING), p) % RING] = 0
            self.ring[np.arange(p, p + len(x)) % RING] = x; self.end = p + len(x)

    @safe
    def cut(self, t):
        """The page dropped what it hadn't played by `t` (board.Wifi.flush)."""
        with self.lock: self.end = min(self.end, round(t * SR))

    def played(self, end, n):
        """The n samples of sent audio up to sample `end`: silence where nothing was sent."""
        at = np.arange(end - n, end)
        with self.lock: x, e = self.ring[at % RING], self.end
        x[at >= e] = 0
        return x / np.float32(32768)

    @safe
    def hear(self, x, speech, now):
        """A frame of the mic's. Audio held up on its way (the network, a busy machine) comes late, never early, so the earliest
        ones say when the mic heard what; a gap of a second starts that over."""
        self.n += len(x); base = now - self.n / SR
        self.base, self.at = base if now - self.at > 1 else min(self.base + 1e-5, base), now   # 1e-5 a frame: clocks drift
        self.mic = np.concatenate([self.mic[len(x):], x])
        if speech: self.run += 1 + self.pause; self.pause = 0
        else:
            self.pause += self.run > 0
            if self.pause > PAUSE: self.run = self.pause = 0
            if x.any():   # not a muted page's zeros
                e = float((np.abs(np.fft.rfft(x / np.float32(32768) * HANN)[BINS]) ** 2).sum())
                if not self.noise: self.noise = e
                elif e > self.noise: self.noise = min(e, self.noise * RISE)
                else: self.noise += FALL * (e - self.noise)

    @safe
    def begin(self):
        """A reply begins. Its lag is found afresh: the page starts each one when its first audio gets there."""
        self.lag, self.frames, self.odd, self.run, self.pause = None, 0, 0, 0, 0

    def now(self): return round(self.base * SR) + self.n   # the sample of sent audio that should be playing as the mic hears its last

    @safe
    def trails(self):
        """On a leaky page, the reply has been said but the mic may still be hearing its end (it's the lag behind)."""
        return self.leaky and self.lag is not None and self.now() < self.end + self.lag + TRAIL

    def mine(self, lag):
        self.share = foreign(self.mic[-SHORT:] / np.float32(32768), self.played(self.now() - lag, SHORT), self.noise)
        return self.share <= SHARE

    def look(self, least):
        self.score, lag = match(self.mic / np.float32(32768), self.played(self.now(), SENT))
        if self.score < least or not self.mine(lag): return False
        self.lag, self.knows = lag, True
        return True

    def judge(self, n, need):
        """A speech frame while Lotus speaks, the nth since the reply began (or since it was last Lotus's own). None: can't say yet.
        0: someone else's, so Lotus stops. Else Lotus's own: the last this many frames were. `need`: how many stop it on a clean
        page (listen.LOOK_OVER, OVER)."""
        v = self.judged(n, need)
        return (0 if n >= need else None) if self.off else v

    @safe
    def judged(self, n, need):
        if not self.leaky:
            if n < need: return None
            if not self.look(MATCH): return 0
            self.leaky, self.frames = True, FIRST
            return MIC // FRAME
        if self.run >= BOUND: return 0
        if self.at < self.until: return None
        self.frames += 1   # not `need`: the last look's 0.13 s is too little to tell an echo by
        if self.frames < FIRST or (self.frames - FIRST) % EVERY: return None
        known = self.lag is not None and self.mine(self.lag)
        if known or self.look(AGAIN):
            self.odd = 0
            return (SHORT if known else MIC) // FRAME
        self.odd += 1
        return 0 if self.odd >= ODD else None
