"""Which voice a person's Lotus speaks with (docs/managed.md, "Choosing Lotus's voice"): the list and their choice. The account page and
setting up ask through signin.py's jobs; listener.Voice looks at each reply's start, so a change is heard from the next reply
with no restart.

    data/voice.json          {"free": "jane", "own": null} or {"free": null, "own": "joseph"}   what they picked; neither: OURS[0]
    data/voice-status.json   {"why": "month", "at": epoch}   why Lotus's own voice last failed; gone once it works

Lotus's own voices (OURS) are made through Lotus ID (tts.Lotus), so only a hosted Lotus has
them. The free ones are Pocket TTS's, made on self-hosted machines. Hosted playback uses the Lotus ID voice, or LOTUS_TTS
if configured. The free voice returned by chosen() is unused by hosted playback.

Standard library only: signin.py runs beside Lotus on a 2 GB machine, and needn't load numpy for this.
"""
import json, os, time
import keys, wizard

HERE = os.path.dirname(os.path.abspath(__file__))
FILE, STATUS = (os.path.join(HERE, "data", f) for f in ("voice.json", "voice-status.json"))
DEFAULT = "alba"   # where there are only the free ones

# Pocket's English voices that may be used commercially (THIRD_PARTY_NOTICES.md; "jean" may not), the best in the Dec 5
# reading test, and Alba. What each is like: its measured pitch, and that test.
FREE = [
    {"id": "alba", "name": "Alba", "about": "Low.", "pocket": "alba"},
    {"id": "jane", "name": "Jane", "about": "High. The clearest in our reading test.", "pocket": "jane"},
    {"id": "mary", "name": "Mary", "about": "Fairly high, and clear.", "pocket": "mary"},
    {"id": "eponine", "name": "Eponine", "about": "In the middle.", "pocket": "eponine"},
    {"id": "stuart", "name": "Stuart", "about": "Fairly low.", "pocket": "stuart_bell"},
    {"id": "george", "name": "George", "about": "The lowest.", "pocket": "george"},
]
# Lotus ID knows them by these ids (lotusid/speech.py's VOICES). `behind`: the free voice that stands in. The first is everyone's until they pick
OURS = [
    {"id": "skylar", "name": "Skylar", "about": "Friendly and approachable.", "behind": "jane"},
    {"id": "joseph", "name": "Joseph", "about": "Gentle and reassuring.", "behind": "george"},
]
BY_ID = {v["id"]: v for v in OURS + FREE}

# Why Lotus's own voice didn't speak, for the account page, which adds what happens meanwhile (a free voice, or the room page)
WHY = {
    "month": "Lotus has used up this voice for the month. It comes back on the 1st.",
    "off": "This voice isn't available right now.",
    "busy": "This voice was asked for too much at once.",
    "slow": "This voice was too slow to answer.",
    "down": "This voice didn't answer properly.",
}


def _read(path):
    try:
        with open(path) as f: d = json.load(f)
    except (OSError, ValueError): return {}
    return d if isinstance(d, dict) else {}


def account():
    """(Lotus ID's address, this machine's device token) where Lotus's own voices can be had, else None: not a hosted Lotus, or one whose
    host chose another voice service (LOTUS_TTS)."""
    if not keys.hosted() or os.environ.get("LOTUS_TTS"): return None
    base, token = (os.environ.get("LOTUS_ID_URL") or "").rstrip("/"), wizard.device().get("token")
    return (base, token) if base and token else None


def _offered(at):
    """The voices there are to pick from (`at`: account()). A hosted Lotus has no free ones to pick, and one picked before is nothing
    picked."""
    return OURS if at else FREE


def _picked(at):
    """The voice they chose themselves, if it's still one to pick, or None."""
    had = _read(FILE).get("own" if at else "free")
    return next((v for v in _offered(at) if v["id"] == had), None)


def chosen():
    """(the free voice, Lotus's own in use or None, account())."""
    at = account()
    v = _picked(at) or (OURS[0] if at else BY_ID[DEFAULT])
    return (BY_ID[v["behind"]], v, at) if v in OURS else (v, None, at)


def choose(voice):
    """The person's pick, from the account page or setting up."""
    v = BY_ID.get(voice)
    if v not in _offered(account()): raise ValueError("Lotus doesn't have that voice.")
    keys.write(FILE, {"free": None, "own": voice} if v in OURS else {"free": voice, "own": None})


def note(reason):
    """Why Lotus's own voice last failed (a WHY), or None once it works. Written only when it changes."""
    if reason is None:
        try: os.remove(STATUS)
        except OSError: pass
    elif _read(STATUS).get("why") != reason: keys.write(STATUS, {"why": reason, "at": time.time()})


def view():
    """What the pages show. `free`: the one that speaks when `current` can't, None on a hosted Lotus (no Pocket: what it says shows
    on the room page instead). `picked`: they chose a voice themselves, so setup needn't ask."""
    free, own, at = chosen()
    s = _read(STATUS) if own else {}
    return {"voices": [{"id": v["id"], "name": v["name"], "about": v["about"]} for v in _offered(at)],
            "current": (own or free)["id"], "free": None if keys.hosted() else free["id"], "picked": _picked(at) is not None,
            "problem": {"words": WHY[s["why"]], "at": s.get("at")} if s.get("why") in WHY else None}
