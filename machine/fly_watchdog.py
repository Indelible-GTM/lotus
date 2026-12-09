"""Lotus's watchdog on a company's Fly machine (machine/start.sh runs it every minute): posts to the company's alert
channel when something stops, and once more when it recovers. The mini's own watchdog is launchd/watchdog.py.

Checks:
  board      the board is on its socket (logs/board-wifi.json, from board.py). listen.py writes silence while it's away,
             so the recordings can't tell
  groq       Whisper on Groq isn't failing (logs/groq.json, from listen.py): on Fly there's no mini to fall back to, so a
             failure means that utterance was never heard
  groq_left  Groq's daily requests aren't nearly used up (the same file): each utterance is one, and once they're gone
             utterances are dropped until they refill (only checked when Groq is the only way to transcribe: stt.py)
  answering  Lotus hasn't been waiting on Opus for 5 min (logs/turn.json; launchd/watchdog.answering)
  stored     no work conversation is waiting in logs/unsent/ (not written to transcripts/)
  disk       at least DISK_GB free on the volume
  archive    on a machine that keeps its audio in R2 (archive.py, logs/archive.json): a run finished in the last
             ARCHIVE_H hours and no finished recording has waited longer than that. Until it's in R2 a recording is
             never deleted, so a stuck archive fills the volume
A check alarms once it has failed for GRACE_S, then stays quiet until it passes again. State: logs/watchdog.json.

Alerts go through the company's Slack bot connection in the portal (config.json's company_cli["slack-bot"]: a one-hour
token from the portal), to LOTUS_ALERT_CHANNEL (a Slack channel id). Without either, it
only prints, so Fly's logs still show it.
"""
import datetime, glob, importlib.util, json, os, shutil, sys, time, urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import partner, store
# The stuck-turn check is launchd/watchdog.py's, loaded by path: a plain `import watchdog` would be ambiguous.
_spec = importlib.util.spec_from_file_location("mini_watchdog", os.path.join(HERE, "launchd", "watchdog.py"))
_mini = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(_mini)
answering = _mini.answering

LOGS = os.path.join(HERE, "logs")
STATE = os.path.join(LOGS, "watchdog.json")
COMPANY = os.path.join(os.environ.get("LOTUS_HOME", "/data"), "company")
GRACE_S, DISK_GB, GROQ_FAILS = 5 * 60, 1, 3
GROQ_LEFT = 0.05      # of the day's requests; listen.py rewrites the file at least once a minute while lines come in
ARCHIVE_H = 3         # archive.py runs hourly


def read(name):
    try:
        with open(os.path.join(LOGS, name)) as f: return json.load(f)
    except (OSError, ValueError): return None


def checks(now=None):
    now = time.time() if now is None else now
    out = {}
    b = read("board-wifi.json")
    away = None if b is None else (0 if b["connected"] else now - b["since"])
    out["board"] = (away == 0, "the board isn't connected to Lotus on Fly" + ("" if away is None else
                    f" (for {away / 60:.0f} min)") + ", so Lotus hears nothing: is it powered and on the office Wi-Fi?")
    g = read("groq.json") or {"fails": 0}
    order = g.get("order") or ["groq"]          # LOTUS_STT, as listen.py tried it (an older listen.py: Groq alone)
    out["groq"] = (g["fails"] < GROQ_FAILS, (f"Whisper on Groq has failed {g['fails']} times in a row ({g.get('error')}), so "
                   "Lotus isn't hearing what's said: check Groq's status and the GROQ_API_KEY secret") if order == ["groq"] else
                   (f"Transcription ({' then '.join(order)}) has failed {g['fails']} times in a row ({g.get('error')}), so "
                    "Lotus isn't hearing what's said: check those providers' status and API keys"))
    left, limit = g.get("left"), g.get("limit")
    # with another way to transcribe (LOTUS_STT), Groq running out isn't trouble: that one takes its utterances
    low = bool(limit) and left is not None and now - g.get("at", 0) < 600 and left < GROQ_LEFT * limit and order == ["groq"]
    out["groq_left"] = (not low, f"Groq has {left} of the day's {limit} transcription requests left: when they run out Lotus "
                        "stops hearing what's said until they refill. The Groq org needs a higher limit, or Whisper somewhere else")
    out["answering"] = answering(now)[:2]
    unsent = sorted(glob.glob(os.path.join(store.UNSENT, "*.json")))
    out["stored"] = (not unsent, f"{len(unsent)} work conversation(s) weren't written to transcripts/ (see the machine's logs)")
    free = shutil.disk_usage(os.environ.get("LOTUS_HOME", "/data")).free / 1e9
    out["disk"] = (free >= DISK_GB, f"only {free:.1f} GB free on Lotus's volume")
    a = read("archive.json")   # only on a machine with R2 keys
    late = bool(a) and now - a["at"] > ARCHIVE_H * 3600
    old = bool(a) and a.get("oldest") is not None and now - a["oldest"] > ARCHIVE_H * 3600
    out["archive"] = (not (late or old), "the R2 archive is stuck: " + (
        f"no run has finished for {(now - a['at']) / 3600:.0f} h" if late else
        f"{len(a['waiting'])} finished recording(s) aren't in R2, e.g. {a['waiting'][0]}" if old else "") +
        " (logs/archive.log). Recordings stay on the volume until R2 has them, so it fills up")
    return out


def post(text, channel=None):
    """To the alert channel (or another) with the company's Slack bot, through the portal. False if there's nowhere to post."""
    channel, key = channel or os.environ.get("LOTUS_ALERT_CHANNEL"), os.environ.get("LOTUS_PROXY_KEY")
    try: bot = json.load(open(os.path.join(COMPANY, "config.json")))["company_cli"]["slack-bot"]
    except (OSError, ValueError, KeyError, TypeError): bot = None
    if not (channel and key and bot): return False
    headers = {k: v.replace(partner.KEY_VAR, key).replace(partner.OLD_KEY_VAR, key) for k, v in (bot.get("headers") or {}).items()}
    with urllib.request.urlopen(urllib.request.Request(bot["token_url"], headers=headers), timeout=20) as r:
        tok = json.load(r)
    token = tok.get("token") or tok.get("access_token")
    req = urllib.request.Request("https://slack.com/api/chat.postMessage", data=json.dumps({"channel": channel, "text": text}).encode(),
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json; charset=utf-8"})
    r = json.load(urllib.request.urlopen(req, timeout=20))
    if not r.get("ok"): raise RuntimeError(f"slack post failed: {r.get('error')}")
    return True


def main():
    st = read("watchdog.json") or {}
    now = time.time()
    for name, (ok, why) in checks(now).items():
        c = st.setdefault(name, {"since": None, "alarmed": False})
        if ok:
            if c["alarmed"]:
                print(f"{datetime.datetime.now():%F %T} watchdog: {name} OK again", flush=True)
                post(f":white_check_mark: Lotus watchdog: {name} OK again")
            c.update(since=None, alarmed=False)
        else:
            c["since"] = c["since"] or now
            if not c["alarmed"] and now - c["since"] >= GRACE_S:
                print(f"{datetime.datetime.now():%F %T} watchdog ALARM: {why}", flush=True)
                try: post(f":rotating_light: Lotus watchdog: {why}")
                except Exception as e: print(f"watchdog: couldn't post ({type(e).__name__}: {e})", flush=True)
                c["alarmed"] = True
    tmp = STATE + ".tmp"; json.dump(st, open(tmp, "w")); os.replace(tmp, STATE)


if __name__ == "__main__":
    main()
