"""Whether Lotus may restart now to load the portal's changes (machine/start.sh): no worker is running
(logs/workers.json, as launchd/restart.sh checks on the mini), no turn is in progress (logs/turn.json), it isn't muted
and the room has been quiet for QUIET_S. A mute counts as busy because a call's pause writes no lines, so the room only
looks quiet: on 2026-11-17 a restart in the middle of a call emptied Whisper's context. A mute lasts until 4 am at most.

    python3 machine/idle.py /data     # exit 0: idle
"""
import glob, json, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import mute

QUIET_S = 120


def idle(h, now=None):
    now = now or time.time()
    try:
        with open(f"{h}/logs/workers.json") as f: busy = bool(json.load(f).get("workers"))
    except (OSError, ValueError, AttributeError): busy = False
    busy = busy or os.path.exists(f"{h}/logs/turn.json")          # Lotus is mid-turn
    busy = busy or mute.read(f"{h}/logs/mute.json") is not None    # muted, and the mute hasn't run out
    # on a paired machine a line is written only once its owner may have it: listen.py touches logs/heard at each one
    spoke = sorted(glob.glob(f"{h}/logs/lines-*.jsonl"))[-1:] + glob.glob(f"{h}/logs/heard")
    return not busy and all(now - os.path.getmtime(p) > QUIET_S for p in spoke)


if __name__ == "__main__":
    sys.exit(0 if idle(sys.argv[1]) else 1)
