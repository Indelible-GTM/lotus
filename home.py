"""The dashboard's Home page, from what this machine already keeps for its person: today's numbers, the latest lines, today's saved
conversations and the workers' jobs. It only reads, and only what recall may (search_today.py): lines its person was there for, never
one heard while muted, never anything off the record (that was never written). signin.py answers the website's jobs with it;
Lotus ID passes the answer on to the person's own browser and keeps none of it.

"Today" is the person's, and a hosted machine's clock is UTC. So the page says when its day began, and every time goes out with its offset.
"""
import datetime, json, os, re

import mute, search_today, store, wizard

HERE = os.path.dirname(os.path.abspath(__file__))
LOGS = os.path.join(HERE, "logs")
TALK = ("line", "say", "visit_turn")   # search_today.entries' kinds that are someone speaking
RECENT, LINES, TEXT, JOBS = 12, 2000, 1000, 60   # the most lines on Home, lines in a transcript, characters in a line, jobs
NEAR_S = 300   # someone who spoke this recently is in the conversation now
HEAD = {k: re.compile(rf"^- {k}: (.+)$", re.M) for k in ("When", "People", "Conversation")}
DEVICE = re.compile(r"^\[[^\]]*\] ")     # what a line was heard through (store.markdown)


def out(t): return datetime.datetime.fromisoformat(t).astimezone().isoformat(timespec="seconds")


def began(since, now):
    """When the person's day began, on this machine's clock, from the page's seconds since 1970: in the last 24 hours, which is all recall has."""
    day = datetime.timedelta(days=1)
    try: t = datetime.datetime.fromtimestamp(float(since))
    except (TypeError, ValueError, OverflowError, OSError): return now - day
    return min(max(t, now - day), now)


def spoken(since, now, logs):
    said = []
    for e in search_today.entries(now, logs):
        if e["kind"] not in TALK or e["t"] < since.isoformat(): continue
        try: said.append({"t": out(e["t"]), "who": name(e["who"]), "text": e["text"][:TEXT]})
        except ValueError: continue   # a time that can't be, in what a teammate's Lotus sent
    return said


def name(who): return "Someone" if who == "Unknown" else who


def jobs(since, now, logs):
    """Today's jobs for workers, newest first: {what, state (running, done, failed, stopped), at, note}. A worker's number starts again
    with Lotus, so an event belongs to the latest job with its number. One with no report that isn't in workers.json ended with a restart."""
    evs, by, found = [], {}, []
    for day in sorted({(now - datetime.timedelta(days=n)).date() for n in (0, 1, 2)}):   # a file's day starts at 4 am (listener.day)
        try: evs += search_today.read(os.path.join(logs, f"listener-{day:%Y%m%d}.jsonl"))
        except FileNotFoundError: pass
    for e in evs:
        k, wid = e.get("kind"), e.get("worker") or e.get("to")
        if k in ("delegate", "routine_run") and wid:
            by[wid] = j = {"what": str(e.get("description") or e.get("name") or "A job")[:200], "state": "running", "at": e["at"], "note": "", "id": wid}
            found.append(j)
        elif wid not in by: continue
        elif k == "worker":
            st = {"completed": "done", "stopped": "stopped"}.get(e.get("status"), "failed")
            by[wid].update(state=st, at=e["at"], note=" ".join(str(e.get("summary") or "").split())[:300] if st == "done" else "")   # a failure's words are a program's
        elif k == "message" and by[wid]["state"] != "running": by[wid].update(state="running", at=e["at"], note="")   # picked up again
    try:
        with open(os.path.join(logs, "workers.json")) as f: running = set(json.load(f)["workers"])
    except (OSError, ValueError, KeyError, TypeError): running = set()
    for wid, j in by.items():
        if wid in running: j.update(state="running", note="")   # it may have reported, and gone on with a message it got before that
        elif j["state"] == "running": j["state"] = "stopped"
    for j in found:
        if j["state"] == "running" and by[j["id"]] is not j: j["state"] = "stopped"
    found = [j for j in found if j["state"] == "running" or j["at"] >= since.isoformat()]
    return [{**{k: j[k] for k in ("what", "state", "note")}, "at": out(j["at"])} for j in sorted(found, key=lambda j: (j["state"] == "running", j["at"]), reverse=True)[:JOBS]]


def talks(since, now, folder):
    """Today's saved conversations, newest first, as (its part of the page, its text): this machine's own, and copies from other
    people's rooms. A copy is another Lotus's word for it, so it says whose."""
    found = []
    for month in {f"{d:%Y-%m}" for d in (now, since - datetime.timedelta(days=1))}:
        try: names = os.listdir(os.path.join(folder, month))
        except OSError: continue
        for n in names:
            if not n.endswith(".md") or n[:8] < f"{since - datetime.timedelta(days=1):%Y%m%d}": continue
            try:
                with open(os.path.join(folder, month, n), encoding="utf-8", errors="replace") as f: text = f.read()
            except OSError: continue
            copy = store.is_copy(n)
            for t in store.talks(text) if copy else [text]:
                head, p = t.partition("\n## ")[0], store.parse(t)
                cid, long = HEAD["Conversation"].search(head), re.search(r"\((\d{1,5}) min\)$", m[1]) if (m := HEAD["When"].search(head)) else None
                if not (p and cid): continue   # taken back, or not a transcript
                mins, who = int(long[1]) if long else 0, HEAD["People"].search(head)
                if p[1] + datetime.timedelta(minutes=mins + 1) < since: continue
                people = [] if not who or who[1] == "none named" else who[1].split(", ")
                found.append(({"id": cid[1], "title": p[0][:200], "at": out(p[1].isoformat()), "minutes": mins, "people": people[:12],
                               "call": not copy and bool(store.CALL.fullmatch(cid[1])), "from": store.shared(t) if copy else None, "team": copy and store.for_team(t)}, t))
    return sorted(found, key=lambda x: x[0]["at"], reverse=True)


def folder():
    """Where Lotus keeps transcripts: lotus.env's, as listen.py has it. signin.py's own environment lacks it."""
    return wizard.read_env().get("LOTUS_TRANSCRIPTS_DIR") or store.TRANSCRIPTS


def view(since=None, now=None, logs=None, transcripts=None):
    now, logs = now or datetime.datetime.now(), logs or LOGS
    since = began(since, now)
    said, kept = spoken(since, now, logs), [t for t, _ in talks(since, now, transcripts or folder())]
    near = (now - datetime.timedelta(seconds=NEAR_S)).astimezone()
    heard = [l for l in said if l["who"] != "Lotus"]
    m = mute.read(os.path.join(logs, "mute.json"))
    return {"lines": len(heard), "replies": len(said) - len(heard), "call_minutes": sum(t["minutes"] for t in kept if t["call"]),
            "heard": heard[-1]["t"] if heard else None, "muted": m.get("level") if m else None, "recent": said[-RECENT:],
            "speaking": list(dict.fromkeys(l["who"] for l in reversed(said) if datetime.datetime.fromisoformat(l["t"]) >= near))[:6],
            "talks": kept, "jobs": jobs(since, now, logs)}


def talk(which="", since=None, now=None, logs=None, transcripts=None):
    """A transcript to read: one of today's conversations by its id, or with none, everything said today. An id is only ever looked for
    among today's, never made into a path. None if it isn't there."""
    now = now or datetime.datetime.now()
    since = began(since, now)
    if not which: said, t = spoken(since, now, logs or LOGS), {"title": "Today"}
    else:
        t, text = next((x for x in talks(since, now, transcripts or folder()) if x[0]["id"] == which), (None, None))
        if t is None: return None
        c = search_today.load(text, copy=True)   # copy: without the summary as a line
        said = [{"t": out(l[0]), "who": name(DEVICE.sub("", l[1])), "text": l[2][:TEXT]} for l in map(c.line, range(len(c.lines))) if l]
    return {**t, "lines": said[-LINES:], "cut": len(said) > LINES}
