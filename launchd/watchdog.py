"""Lotus watchdog (launchd's watchdog job, every minute): posts to the alerts channel when something stops,
and once more when it recovers. The Slack bot token comes from the variable team.json names (alert_token_env, default SLACK_BOT_TOKEN).

Checks:
  hearing    listen.py touched logs/alive in the last minute, as it does every 10 s while audio arrives: it's up and the
             board streams (recordings can't tell: none are kept unless LOTUS_KEEP_AUDIO=1). Blind to a Wi-Fi board that's
             away: rooms come and go, so listen.py keeps touching it
  stored     no work conversation is waiting in logs/unsent/ (not saved to the transcript store)
  archive    no local audio day older than archive.KEEP_DAYS + 1 (pruning deletes a day only once it's verified in R2)
  disk       at least DISK_GB free
  board      the board is on USB (listen.py writes logs/board.json while it waits for it); pages after BOARD_GRACE_S
  answering  Lotus hasn't been waiting on Opus for TURN_S (listener.py keeps logs/turn.json from when a turn is sent until
             one ends): on 2026-11-06 a turn hung and Lotus answered nobody for 21.5 h. listener.py restarts a stuck
             session itself after 3 min; this pages if that didn't get it an answer
A check alarms once it has been failing for GRACE_S (a restart or a USB re-enumerate stays quiet), then stays quiet
until it passes again. State: logs/watchdog.json.
"""
import datetime, glob, importlib.util, json, os, shutil, sys, time, urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import archive, store, team

STATE = os.path.join(HERE, "logs", "watchdog.json")
CHANNEL = team.ALERT_CHANNEL   # Slack channel id for alerts (team.json, or LOTUS_ALERT_CHANNEL)
GRACE_S, DISK_GB = 10 * 60, 15
BOARD, BOARD_GRACE_S = os.path.join(HERE, "logs", "board.json"), 4 * 60   # paged within ~5 min: 4 min, then the next run
ALIVE, ALIVE_S = os.path.join(HERE, "logs", "alive"), 60   # listen.ALIVE
TURN, TURN_S = os.path.join(HERE, "logs", "turn.json"), 5 * 60


def extra_checks():
    """A deployment's own checks: private/watchdog_checks.py's checks(), in the shape of checks() below. None without it."""
    path = os.path.join(HERE, "private", "watchdog_checks.py")
    if not os.path.exists(path): return {}
    try:
        spec = importlib.util.spec_from_file_location("watchdog_checks", path)
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return dict(m.checks())
    except Exception as e:
        print(f"private/watchdog_checks.py failed: {e}", flush=True); return {}


def checks():
    out = {"hearing": hearing()}
    unsent = sorted(glob.glob(os.path.join(store.UNSENT, "*.json")))
    out["stored"] = (not unsent, f"{len(unsent)} work conversation(s) didn't reach the transcript store, oldest "
                     f"{os.path.basename(unsent[0])[:-5] if unsent else ''} (resend: store.py; see logs/lotus.log)")
    cutoff = (datetime.datetime.now(archive.TZ) - datetime.timedelta(days=archive.KEEP_DAYS + 1)).strftime("%Y%m%d")
    behind = [d for d in archive.days() if d < cutoff]
    out["archive"] = (not behind, f"R2 archive is stuck: {len(behind)} audio day(s) not verified in R2 and pruned, oldest "
                      f"{behind[0] if behind else ''} (see logs/archive.log)")
    free = shutil.disk_usage(HERE).free / 1e9
    out["disk"] = (free >= DISK_GB, f"only {free:.0f} GB free")
    out.update(extra_checks())
    out["board"] = board()
    out["answering"] = answering()
    return out


def hearing(now=None):
    """(ok, why) from logs/alive: when audio last reached listen.py."""
    try: age = (time.time() if now is None else now) - os.path.getmtime(ALIVE)
    except OSError: age = None
    return age is not None and age < ALIVE_S, ("Lotus isn't hearing the room: no audio " + ("yet" if age is None else f"for {age / 60:.0f} min")
                                               + " (service down or board unplugged; see logs/lotus.log)")


def answering(now=None):
    """(ok, why, grace) from logs/turn.json: when the turn Lotus is waiting on was sent. It's deleted when a turn ends,
    and kept across listener.py's own restarts of a stuck session."""
    now = time.time() if now is None else now
    try:
        with open(TURN) as f: sent = json.load(f)["sent"]
    except Exception: return True, "", 0
    return now - sent < TURN_S, (f"Lotus has had no answer from Opus for {(now - sent) / 60:.0f} min: its session is stuck, so it "
                                 "isn't answering anyone (launchd/restart.sh --now; if it sticks again, move today's "
                                 "logs/session-*.txt aside first; see logs/lotus.log)"), 0


def board(now=None):
    """(ok, why, grace) from logs/board.json: listen.py writes it while the board is missing from USB and deletes it when
    the board is back. The file's own time counts, so the page comes BOARD_GRACE_S after the board went, not after this
    check first saw it. A file not refreshed for 5 min means listen.py stopped waiting (stopped or restarted)."""
    now = time.time() if now is None else now
    try:
        with open(BOARD) as f: b = json.load(f)
    except Exception: return True, "", 0
    gone = now - b["missing_since"]
    if now - b.get("checked", 0) > 300: return True, "", 0
    return gone < BOARD_GRACE_S, (f"the board isn't on USB: missing for {gone / 60:.0f} min, so Lotus hears nothing "
                                  "(replug it into this machine directly, not through a hub; see logs/lotus.log)"), 0


def post(text):
    req = urllib.request.Request("https://slack.com/api/chat.postMessage", data=json.dumps({"channel": CHANNEL, "text": text}).encode(),
                                 headers={"Authorization": "Bearer " + os.environ[team.ALERT_TOKEN_ENV],
                                          "Content-Type": "application/json; charset=utf-8"})
    r = json.load(urllib.request.urlopen(req, timeout=20))
    if not r.get("ok"): raise RuntimeError(f"slack post failed: {r.get('error')}")


def main():
    try: st = json.load(open(STATE))
    except Exception: st = {}
    now = time.time()
    for name, (ok, why, *grace) in checks().items():
        grace = grace[0] if grace else GRACE_S
        c = st.setdefault(name, {"since": None, "alarmed": False})
        if ok:
            if c["alarmed"]: post(f":white_check_mark: Lotus watchdog: {name} OK again")
            c.update(since=None, alarmed=False)
        else:
            c["since"] = c["since"] or now
            if not c["alarmed"] and now - c["since"] >= grace:
                post(f":rotating_light: Lotus watchdog: {why}"); c["alarmed"] = True
        if not ok or int(now // 60) % 5 == 0:   # it runs every minute: log every check every 5 min, failures always
            print(f"{datetime.datetime.now():%F %T} {name:9} {'ok' if ok else 'FAILING: ' + why}", flush=True)
    tmp = STATE + ".tmp"; json.dump(st, open(tmp, "w")); os.replace(tmp, STATE)


if __name__ == "__main__":
    main()
