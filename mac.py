"""No board: Lotus on a Mac's own mic and speakers (LOTUS_BOARD=mac), so it can be tried before a board arrives.
docs/macbook-mode.md says how to run it and what it can't do.

The board does two things a laptop can't: its chip takes Lotus's own voice out of the mics (echo cancellation), and it
gives the voiceprints a cleaner beam. Without the first, Lotus hears itself from the laptop's speakers, takes that for
someone talking over it, and stops (or answers itself). So on speakers this mode is half-duplex: the mic is replaced
with silence while Lotus speaks and for TAIL after, and nobody can stop Lotus by talking. With headphones on (the
output device's name says so, or LOTUS_HEADPHONES=1) Lotus's voice never reaches the mic, so the mic stays open and
talking over Lotus stops it, as with the board. LOTUS_HEADPHONES=0 forces half-duplex.

The mic is read mono at listen.SR; listen.py hands the one channel to both roles (ch0 for the VAD and Whisper, ch1 for
the voiceprints), as it does for a mono Wi-Fi board. Lotus's voice goes to the default output: listener.Voice already
plays there when no board is on USB.
"""
import os, re, time
import numpy as np

# Silence kept on the mic after Lotus's reply has finished playing (Voice.play returns once the output stream has
# drained). On a MacBook Pro's own speakers (2026-12-01, 3 runs) the mic was back at the room's noise floor in the first
# 32 ms block after that, with no VAD speech; 0.3 s is margin for a bigger room or a louder speaker. LOTUS_ECHO_TAIL to change.
TAIL = float(os.environ.get("LOTUS_ECHO_TAIL", 0.3))
DEAF_S = 3.0   # this long of exact digital zero from the mic at start: macOS gave the app no microphone permission
# Words that mean on (or in) the ear. Not bare brands: Beats, Bose and Jabra also make loudspeakers (Beats Pill, SoundLink,
# Jabra Speak), and full duplex on a loudspeaker would have Lotus stop itself on every reply.
HEADPHONES = re.compile(r"headphone|headset|earphone|airpods|earpods|buds|\bwh-|\bwf-", re.I)


def headphones(output_name, flag=None):
    """Whether Lotus's voice goes to headphones (full duplex). LOTUS_HEADPHONES=1/0 decides; else the output device's
    name, and anything not plainly headphones (an external display, a USB speaker) counts as speakers: the safe side."""
    flag = os.environ.get("LOTUS_HEADPHONES", "") if flag is None else flag
    if flag.strip().lower() in ("1", "yes", "true", "on"): return True
    if flag.strip().lower() in ("0", "no", "false", "off"): return False
    return bool(HEADPHONES.search(output_name or ""))


class Gate:
    """Half-duplex: a block of mic audio becomes silence while Lotus speaks and for `tail` after. Called on PortAudio's
    thread as each block is captured, so the time is when the audio was heard, not when listen.py gets to it. Silence
    rather than nothing: the audio clock and the utterance timing (listen.HANG) carry on, and the VAD's pre-roll holds
    silence, not Lotus's last words, when someone speaks next."""
    def __init__(self, tail=TAIL, now=time.monotonic):
        self.tail, self.now, self.until, self.muted = tail, now, float("-inf"), 0

    def __call__(self, x, speaking):
        t = self.now()
        if speaking: self.until = t + self.tail
        if speaking or t < self.until:
            self.muted += len(x)
            return np.zeros_like(x)
        return x


def device(sd, kind, sleep=time.sleep, waits=(5, 60)):
    """The default input or output's name, waiting for one rather than exiting: a Mac mini has no microphone of its own,
    and launchd would restart Lotus every ~10 s. Each look rescans (PortAudio lists the devices once, at start-up)."""
    wait = waits[0]
    while True:
        try: return sd.query_devices(kind=kind)["name"]
        except Exception: pass   # sounddevice.PortAudioError: no default device
        if wait == waits[0]:
            print(f"this Mac has no {'microphone' if kind == 'input' else 'speaker'}: plug one in (or LOTUS_BOARD=usb for a board). "
                  "Waiting for it.", flush=True)
        sleep(wait); wait = min(wait * 2, waits[1])
        sd._terminate(); sd._initialize()


class Mac:
    """The default mic in, a Gate on it unless headphones are on, and a check that macOS lets us hear anything."""
    def __init__(self, sd, sr):
        self.sd, self.sr = sd, sr
        self.mic_name, self.out_name = device(sd, "input"), device(sd, "output")
        self.duplex = headphones(self.out_name)
        self.gate = None if self.duplex else Gate()
        self.room, self.samples, self.loud, self.warned = None, 0, False, False

    def describe(self):
        return (f"this Mac: hearing on \"{self.mic_name}\", speaking on \"{self.out_name}\"; "
                + ("headphones, so you can talk over Lotus to stop it" if self.duplex else
                   f"speakers, so the mic is off while Lotus speaks (+{TAIL:.1f} s) and talking over it won't stop it"
                   " (LOTUS_HEADPHONES=1 if you're wearing headphones)"))

    def block(self, x):
        """One block of mono int16 from the mic, as listen.py should hear it."""
        self.samples += len(x)
        if not self.loud and np.any(x): self.loud = True
        return self.gate(x, bool(self.room and self.room.speaking)) if self.gate else x

    def stream(self, q, frame):
        """The default input, mono at `sr`: CoreAudio converts from the mic's own rate (48 kHz on a MacBook)."""
        return self.sd.InputStream(samplerate=self.sr, channels=1, dtype="int16", blocksize=frame,
                                   callback=lambda x, *_: q.put(self.block(x[:, 0].copy())))

    def check(self):
        """Says once if the mic has given only digital zero for DEAF_S: macOS's microphone permission, not a quiet room."""
        if self.warned or self.loud or self.samples < DEAF_S * self.sr: return
        self.warned = True
        print("the mic gives only silence: allow your terminal app in System Settings > Privacy & Security > Microphone, "
              "then start Lotus again")
