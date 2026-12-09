"""How much of this week's Claude or ChatGPT plan is used: the Tools page's "Lotus thinks with" card shows it.

The programs say it themselves, with the sign-in Lotus already has: claude in a rate_limit_event on every turn (the brain's
and a call's), Codex when asked (account/rateLimits/read). It is a whole percent of the whole plan, everything on it, not
only Lotus's work, so a share per task can't be told. Never a dollar figure. Kept in logs/plan-usage.json for signin.status.
"""
import json, os, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
PLAN = os.path.join(HERE, "logs", "plan-usage.json")
WEEK_MINS = 7 * 24 * 60


def num(v):
    """v if it's a number (never True or False), else None."""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def load():
    try:
        with open(PLAN) as f: d = json.load(f)
    except (OSError, ValueError): return {}
    return d if isinstance(d, dict) else {}


def save(which, used, resets=None):
    """The last word for "claude" or "codex": used a percent, resets when its week starts again (a week at most when it
    doesn't say). used None forgets it: a new sign-in, maybe to another account. Written only when it changed."""
    if used is not None and num(used) is None: return
    d = load()
    new = None if used is None else {"used": max(0, min(100, round(used))), "resets": num(resets) or round(time.time()) + WEEK_MINS * 60}
    old = d.get(which) if isinstance(d.get(which), dict) else None
    if new is None and old is None: return
    if new and old and old.get("used") == new["used"] and (num(resets) is None or old.get("resets") == resets): return
    if new is None: d.pop(which, None)
    else: d[which] = new
    tmp = f"{PLAN}.{os.getpid()}.{threading.get_ident()}.tmp"   # the brain and a call can write at once
    try:
        os.makedirs(os.path.dirname(PLAN), exist_ok=True)
        with open(tmp, "w") as f: json.dump(d, f)
        os.replace(tmp, PLAN)
    except OSError: pass


def get(which, d=None):
    """save()'s last word for this plan, or None: none yet, or its week has started again since (it's last week's)."""
    p = (load() if d is None else d).get(which)
    return p if isinstance(p, dict) and (num(p.get("resets")) or 0) > time.time() else None


def claude(info):
    """From a rate_limit_event's rate_limit_info: the week's share (0.73), from its window, else from the event itself."""
    wins = info.get("unifiedWindows") if isinstance(info.get("unifiedWindows"), dict) else {}
    for week in (wins.get("seven_day"), info if info.get("rateLimitType") == "seven_day" else None):
        u = num(week.get("utilization")) if isinstance(week, dict) else None
        if u is not None: return save("claude", u * 100, week.get("resetsAt"))


def codex(snap):
    """From account/rateLimits/read's rateLimits: the weekly window. A Pro plan has only the week, as primary (Dec 9);
    others put a 5-hour window first and the week second. A window that doesn't say how long it is is left alone."""
    for w in ((snap or {}).get("primary"), (snap or {}).get("secondary")):
        if isinstance(w, dict) and w.get("windowDurationMins") == WEEK_MINS: return save("codex", w.get("usedPercent"), w.get("resetsAt"))
