"""Did this machine's person invite Lotus to a meeting? (docs/managed.md, Contract 6, "Inviting Lotus".)

Lotus ID sees an invite on the calendar account's calendar, where the organizer is whatever the sender wrote. It asks here
(signin.py's "invite" job), and this looks the event up in the Google Calendar the person connected to ChatGPT or Claude. Yes
needs all of it, read from that calendar's raw answer by code: the event is there, at that start, their calendar organises it
(its own "self" mark, on the primary calendar of the address the invite names: anywhere else the mark is someone else's), and the
calendar account is a guest. No model's words count. The link, title and guests sent back are this copy's, never the invite's.

ChatGPT: Codex's app-server calls the connector's tool, with no model turn. Claude: its program has no such call, so a small
model is told to make it, with that one reading tool and nothing else, and only the call and its raw result are read.
"""
import datetime, json, shutil, subprocess, sys, tempfile
import calls, claude_worker, codex_worker, keys, recall, roomy, tools

GOOGLE = "connector_947e0d954944416db111db556030eea6"   # ChatGPT's Google Calendar (codex_worker.FIRST_PARTY)
HOST = "calendarmcp.googleapis.com"                     # Claude's (claude_worker.HOSTS)
MOST = 10                  # events in one job
AROUND_S = 60              # looked for this close to the start the invite gives
CLAUDE_S = 70              # under models.KINDS["invite"], with ChatGPT's reads well under it
# what Claude's call may hold: times and paging, and no calendar but the person's own
TIMES = {"startTime", "endTime", "timeMin", "timeMax", "timeZone", "pageSize", "maxResults", "orderBy"}
GUARD = ("import json,sys; n=json.load(sys.stdin).get('tool_name'); print('' if n in sys.argv[1:] else json.dumps({'hookSpecificOutput': "
         "{'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': 'Only the one calendar read.'}}))")


class CantTell(Exception):
    """The calendar couldn't be read: neither yes nor no."""


def moment(t):
    """An event's start as an aware datetime (ChatGPT gives text, Google an object), or None: no time of day, or no zone."""
    t = t.get("dateTime") if isinstance(t, dict) else t
    try: d = datetime.datetime.fromisoformat(t)
    except (TypeError, ValueError): return None
    return d if d.tzinfo else None


def google(e):
    """A connector's event as Google's API has it, for calls.is_call and calls.link. Only a real True is "self"."""
    org = e.get("organizer") if isinstance(e.get("organizer"), dict) else {}
    st = moment(e.get("start"))
    return {"id": e.get("id"), "uid": e.get("iCalUID") or e.get("i_cal_uid"), "status": e.get("status"), "summary": e.get("summary"),
            "eventType": e.get("eventType") or e.get("event_type") or "default", "start": {"dateTime": st.isoformat()} if st else {},
            "organizer": {"self": org.get("self") is True or org.get("is_self") is True, "email": str(org.get("email") or "").lower()},
            "location": e.get("location"), "description": e.get("description"), "hangoutLink": e.get("hangoutLink") or e.get("hangout_link"),
            "conferenceData": e.get("conferenceData") or {},
            "attendees": [{"email": a["email"].lower(), "self": a.get("self") is True or a.get("is_self") is True,
                           "responseStatus": a.get("responseStatus") or a.get("response_status")}
                          for a in e.get("attendees") or [] if isinstance(a, dict) and isinstance(a.get("email"), str)]}


def is_it(e, want):
    """Whether a calendar's event (google) is the one asked about: its id, or the id every copy of an invite shares, and its start."""
    st, asked = moment(e["start"]), moment(want.get("start"))
    return bool(st and st == asked and (e["id"] and e["id"] == want.get("id") or e["uid"] and e["uid"] == want.get("uid")))


def verdict(events, want, lotus, email):
    """{"is": "yes", "event"}, {"is": "no"} or {"is": "unknown"}, from the events on the primary calendar that's connected.
    email: whom the invite names as organizer. A calendar of another account can't say, yes or no."""
    for e in map(google, events):
        if not is_it(e, want): continue
        org, other = e["organizer"], any(a["self"] and a["email"] != email for a in e["attendees"])
        if org["self"] and org["email"] != email or not org["self"] and org["email"] == email and other: return {"is": "unknown"}
        if recall.OPT_OUT.search(f"{e['summary'] or ''} {e['description'] or ''}"): return {"is": "no"}
        if org["self"] and any(a["email"] == lotus for a in e["attendees"]):
            if not calls.link(e) and e["status"] != "cancelled": return {"is": "unknown"}   # a connector can leave a Zoom or Teams link out
            if not calls.is_call(e): return {"is": "no"}
            return {"is": "yes", "event": {"start": e["start"]["dateTime"], "link": calls.link(e), "title": str(e["summary"] or "")[:200],
                                           "guests": [a["email"] for a in e["attendees"]][:200]}}
    return {"is": "no"}


def near(want):
    """The window an event is looked for in: (from, to), ISO."""
    st = moment(want.get("start"))
    if st is None: raise CantTell("no start")
    d = datetime.timedelta(seconds=AROUND_S)
    return (st - d).isoformat(), (st + d).isoformat()


# ---------------------------------------------------------------- ChatGPT

def chatgpt(wants, lotus, email, h=None):
    """Each want's verdict, through the Google Calendar connected to ChatGPT. A calendar of another account than `email`, the one
    the invite names, can't say no: the meeting would be on a calendar that isn't connected."""
    with codex_worker.AppServer(h, over=codex_worker.LOCKDOWN + [f"apps.{GOOGLE}.enabled=true"]) as s:
        thread = s.call("thread/start", {"ephemeral": True, "sandbox": "read-only", "approvalPolicy": "never"})["thread"]["id"]
        def read(tool, **args):
            """The tool's structured answer; None when it says there's no such event."""
            r = s.call("mcpServer/tool/call", {"threadId": thread, "server": "codex_apps", "tool": "google_calendar." + tool, "arguments": args}, timeout=20)
            out = r.get("structuredContent")
            if r.get("isError"):
                if tool == "read_event" and "404" in str(out or r.get("content"))[:200]: return None
                raise CantTell(tool)
            if not isinstance(out, dict): raise CantTell(tool)
            return out
        own = str(read("get_profile").get("email") or "").lower() == email
        def one(want):
            e = read("read_event", event_id=want["id"], calendar_id="primary") if want.get("id") else None
            if e is None:   # another calendar program's copy has an id of its own: by the one they share, which a search gives but no guests
                lo, hi = near(want)
                found = read("search_events", time_min=lo, time_max=hi, calendar_id="primary", max_results=50).get("events") or []
                hit = next((x for x in found if is_it(google(x), want)), None)
                e = read("read_event", event_id=hit["id"], calendar_id="primary") if hit else None
            v = verdict([e] if e else [], want, lotus, email)
            return v if own or e else {"is": "unknown"}
        return [guarded(one, w) for w in wants]


def guarded(one, want):
    try: return one(want)
    except Exception as e:
        print(f"invitecheck: couldn't check one ({type(e).__name__})", file=sys.stderr, flush=True)   # never the event
        return {"is": "unknown"}


# ---------------------------------------------------------------- Claude

def command(server, seen):
    """`claude -p` with one tool, the calendar's list_events: no other connector, file, command, setting or saved session."""
    tool = f"mcp__{server}__list_events"
    others = {a["name"] for a in seen.get("apps", []) if tools.server_key(a["name"]) != server} | set(seen.get("denied", []))
    guard = roomy.hook([shutil.which("python3") or sys.executable, "-I", "-c", GUARD, tool, "ToolSearch"])
    s = {"deniedMcpServers": [{"serverName": n} for n in sorted(others)], "permissions": {"allow": ["ToolSearch", tool], "deny": claude_worker.DENY},
         "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": guard}]}]}}
    return [claude_worker.claude_bin() or "claude", "-p", "--output-format", "stream-json", "--verbose", "--model", "haiku",
            "--tools", "ToolSearch", "--setting-sources", "", "--settings", json.dumps(s), claude_worker.NO_COMMANDS,
            "--permission-mode", "dontAsk", "--no-session-persistence", "--max-turns", "8",
            "--system-prompt", "You make the calendar reads you're asked for, with the tool you have, and then say done."]


def results(lines, tool):
    """The events in the raw results of the calls to `tool` on the person's primary calendar. CantTell without one good result:
    an empty calendar is a result, a model that says so isn't."""
    asked, events, good = set(), [], False
    for line in lines:
        try: m = json.loads(line)
        except ValueError: continue
        content = (m.get("message") or {}).get("content") if isinstance(m, dict) else None
        for b in content if isinstance(content, list) else []:
            if m.get("type") == "assistant" and b.get("type") == "tool_use" and b.get("name") == tool and primary(b.get("input")): asked.add(b.get("id"))
            if m.get("type") == "user" and b.get("type") == "tool_result" and b.get("tool_use_id") in asked and not b.get("is_error"):
                c = b.get("content")
                text = c if isinstance(c, str) else "".join(x.get("text") or "" for x in c or [] if isinstance(x, dict))
                try: got = json.loads(text)
                except ValueError: continue
                if not isinstance(got, dict): continue
                good = True; events += [e for e in got.get("events") or got.get("items") or [] if isinstance(e, dict)]
    if not good: raise CantTell("no result")
    return events


def primary(args):
    return isinstance(args, dict) and set(args) <= TIMES | {"calendarId"} and args.get("calendarId") in (None, "", "primary")


def claude(wants, lotus, email, server, h=None):
    """Each want's verdict, through the Google Calendar connected to Claude. One run reads them all."""
    h, seen = h or claude_worker.home(), claude_worker.configured(h) or {}
    windows = sorted({near(w) for w in wants})
    ask = ("Call list_events once for each of these, on the primary calendar, with exactly these start and end times:\n"
           + "\n".join(f"{lo} to {hi}" for lo, hi in windows))
    folder = tempfile.mkdtemp(prefix="lotus-invite-")
    try:
        p = subprocess.run(keys.lowest([*keys.GIVES_WAY, *command(server, seen)]), input=ask, capture_output=True, text=True, timeout=CLAUDE_S,
                           cwd=folder, **keys.bare_worker(claude_worker.apart(folder, h), folder))
        events = results(p.stdout.splitlines(), f"mcp__{server}__list_events")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    # not seen at all isn't a no: the model may have skipped a window, or the calendar connected be another account's
    return [verdict(events, w, lotus, email) if any(is_it(google(e), w) for e in events) else {"is": "unknown"} for w in wants]


# ---------------------------------------------------------------- the job

def check(job, using):
    """The "invite" job: {"answers": [{"is": "yes", "event"} | {"is": "no"} | {"is": "unknown"}]}, one for each of job["events"]
    ({"id", "uid", "start"}). unknown: no Google Calendar connected to the sign-in Lotus uses, or it couldn't be read."""
    wants = [w for w in job.get("events") or [] if isinstance(w, dict)][:MOST]
    lotus, email = str(job.get("lotus") or "").lower(), str(job.get("email") or "").lower()
    unknown = {"answers": [{"is": "unknown"} for _ in wants]}
    if not (wants and lotus and email): return unknown
    try:
        side = tools.SIDE.get(using)
        if side == "chatgpt" and any(a.get("id") == GOOGLE for a in (codex_worker.configured() or {}).get("apps", [])):
            return {"answers": chatgpt(wants, lotus, email)}
        if side == "claude":
            seen = claude_worker.configured() or {}
            mine = {c["name"] for c in seen.get("found") or [] if claude_worker.host(c) == HOST and c.get("status") == "connected"}
            app = next((a["name"] for a in seen.get("apps", []) if a["name"] in mine), None)
            if app: return {"answers": claude(wants, lotus, email, tools.server_key(app))}
    except Exception as e:
        print(f"invitecheck: couldn't check ({type(e).__name__})", file=sys.stderr, flush=True)
    return unknown
