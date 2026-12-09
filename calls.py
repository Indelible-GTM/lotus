"""Calls on the partners' calendars. Lotus isn't on them, but the room is, and the other side can't be seen pausing:
Lotus once spoke up in the middle of a large call with people from outside.

Room (listener.py) ticks a Tracker every TICK_S:
  - every POLL_S it reads the partners' calendars (team.py's people; the folder's lib/google_workspace.py) for the next AHEAD_S
  - a call is a timed event with a Meet, Zoom or Teams link, no physical address (an auto-added Meet on a shoot across
    town isn't one) and not declined; the same event on several calendars is one call
  - LEAD_S before it starts, Lotus is told "<title> starts at HH:MM", and looks up the rest itself if it wants it
  - nothing changes on its own. If Lotus judges the room is on the call, it says so with its quiet_for_call tool: from
    the start (or earlier, if Fireflies is already in it) it speaks only when a partner says its name, and once Fireflies'
    notetaker is in the meeting the recording pauses too (mute.py's "recording" level): Fireflies has the call. If it isn't in INVITE_S after the start, it's sent in (Fireflies' addToLiveMeeting, as
    the API key's account). If it still isn't in after FIREFLIES_GRACE_S, the alerts channel is told, the room keeps
    recording, and Lotus keeps listening (so the call is kept in the transcript store) but still speaks only when named.
  - the call ends when the notetaker leaves (MISSES polls in a row), so a call that ends early or runs long is followed;
    without Fireflies it ends OVERRUN_S after the calendar end, and in any case at most CAP_S after it.
The Fireflies key is an admin key, so it sees every partner's live meetings (active_meetings).

A hosted Lotus (LOTUS_CALLS=lotusid) reads its person's calendar from Lotus ID instead (GET /device/calendar, with the
machine's device token): the person shared it once with Lotus's calendar account, and Lotus ID reads it. Lotus ID also
holds the Recall key there, so join() asks it for the bot. Elsewhere join() sends the bot with this install's own Recall
key (recall.py). docs/calls.md.
"""
import contextlib, datetime, json, os, re, sys, urllib.parse, urllib.request
import keys, team

PARTNERS = team.PARTNER_EMAILS
TICK_S, POLL_S, AHEAD_S = 30, 5 * 60, 30 * 60
FIREFLIES_S = 60                  # how often Fireflies is asked, only about the partners on a call near or on: ~60
                                  # requests an hour per partner on a call (the API key may be shared with other tools)
LEAD_S = 2 * 60                   # Lotus is told this long before a call starts
EARLY_S = 10 * 60                 # Fireflies in a meeting this long before its start means it started early
INVITE_S = 2 * 60                 # after the start, how long the notetaker has to join on its own before it's sent in
FIREFLIES_GRACE_S = 5 * 60        # after the start, how long until the alerts channel hears it still isn't in
MISSES = 2                        # polls in a row without the notetaker before the call counts as over (a blip isn't an end)
OVERRUN_S = 10 * 60               # no Fireflies: the call ends this long after its calendar end
CAP_S = 60 * 60                   # and never later than this after it, whatever Fireflies says
CHANNEL = team.ALERT_CHANNEL      # Slack channel id for alerts (team.py; launchd/watchdog.py uses it too)
EMAILS = {}                       # a partner's machine: each partner's name -> email, from the portal (partner_calendars)
_FF = None                        # ...and its Fireflies MCP session
ONLINE = re.compile(r"\b(zoom|google meet|meet|teams|webex|hangouts?|whereby|video call|online)\b", re.I)   # "Microsoft Teams Meeting"
VIDEO = re.compile(r"https?://[^\s\"<>]*(zoom\.us/j|meet\.google\.com|teams\.microsoft\.com|teams\.live\.com|whereby\.com)[^\s\"<>]*", re.I)


def when(t):
    """A calendar time (dateTime, with its offset) as a local aware datetime."""
    return datetime.datetime.fromisoformat(t["dateTime"]).astimezone()


def link(ev):
    """The event's video link, or None."""
    if ev.get("hangoutLink"): return ev["hangoutLink"]
    for p in (ev.get("conferenceData") or {}).get("entryPoints", []):
        if p.get("entryPointType") == "video" and p.get("uri"): return p["uri"]
    m = VIDEO.search((ev.get("location") or "") + " " + (ev.get("description") or ""))
    return m.group(0) if m else None


def is_call(ev):
    """A timed, live event with a video link, not declined, and not somewhere physical."""
    if ev.get("status") == "cancelled" or "dateTime" not in ev.get("start", {}) or ev.get("eventType", "default") != "default":
        return False
    if any(a.get("self") and a.get("responseStatus") == "declined" for a in ev.get("attendees", [])): return False
    where = (ev.get("location") or "").strip()
    if where and not VIDEO.search(where) and not ONLINE.search(where): return False   # an address: in person, even with an auto-added Meet
    return bool(link(ev))


def guests(ev, shown=3):
    """Who's on it from outside the firm, for Lotus to name in its heads-up: up to `shown` people, then a count and
    their companies' domains ("Dana Lee, sam@globex.com, Priya Rao and 23 others (globex.com, initech.com)")."""
    out = [a for a in ev.get("attendees", []) if not a.get("resource") and a.get("responseStatus") != "declined"
           and a.get("email") and not team.is_ours(a["email"])]
    if not out: return ""
    names = [a.get("displayName") or a["email"] for a in out[:shown]]
    more = len(out) - len(names)
    domains = list(dict.fromkeys(a["email"].split("@")[1].lower() for a in out))
    text = ", ".join(names) + (f" and {more} others" if more else "")
    return text + f" ({', '.join(domains[:3])}{', ...' if len(domains) > 3 else ''})" if more else text


def calls(by_partner):
    """{partner email: [events]} -> the calls among them, one per event, with every partner who's on it."""
    out = {}
    for who, evs in by_partner.items():
        for ev in evs:
            if not is_call(ev): continue
            c = out.setdefault(ev["id"], {"key": ev["id"], "title": ev.get("summary") or "a call", "link": link(ev), "guests": guests(ev),
                                          "start": when(ev["start"]), "end": when(ev["end"]), "partners": [], "calendar": who,
                                          "bot": ev.get("lotus_bot"),   # Lotus ID's: a bot of this Lotus is coming or in it
                                          # its start on the calendar's own clock ("my 3pm" is the person's 3pm, whatever
                                          # zone this machine runs in: a hosted one runs in one zone for everyone)
                                          "wall": datetime.datetime.fromisoformat(ev["start"]["dateTime"]), "feed": ev.get("source") == "ics"})
            c["partners"].append(who.split("@")[0] if who.endswith("@") else who.split("@")[0].title())   # a partner machine gives names
    return list(out.values())


def fetch(kb, now, ahead=AHEAD_S):
    """The calls on the partners' calendars from just before now to `ahead` seconds ahead (blocking; Room runs it on a
    thread). A hosted Lotus asks Lotus ID; a portal-run machine uses each partner's own Google sign-in; otherwise the
    folder's lib impersonates each partner with a Google service account (GOOGLE_APPLICATION_CREDENTIALS, team.json's
    google_via_kb)."""
    if via_id(): return calls(id_calendar(ahead))
    import partner
    p = partner.load()
    if p: return calls(partner_calendars(p, now, ahead))
    if keys.hosted(): return []   # a hosted Lotus: its workspace is the worker's, never code to run here
    if kb not in sys.path: sys.path.insert(0, kb)
    from lib.google_workspace import from_env
    lo, hi = (now - datetime.timedelta(seconds=CAP_S)).isoformat(), (now + datetime.timedelta(seconds=ahead)).isoformat()
    return calls({p: from_env(p, dotenv=False).events_list(time_min=lo, time_max=hi, max_results=50, max_pages=1) for p in PARTNERS})


# ---- calls through Lotus ID (a hosted Lotus) ---------------------------------------------------------------------------

def via_id():
    """A hosted Lotus: its calendar, bots and Recall key are Lotus ID's (LOTUS_CALLS=lotusid, with LOTUS_ID_URL)."""
    return os.environ.get("LOTUS_CALLS") == "lotusid" and bool(os.environ.get("LOTUS_ID_URL"))


def lotus_id(method, path, body=None, timeout=20):
    """(status, JSON answer) from Lotus ID with this machine's device token (data/device.json), at LOTUS_ID_URL or, on a
    self-hosted Mac, the managed site, as service.py finds it. Raises OSError when it couldn't be reached."""
    import wizard
    if not (base := os.environ.get("LOTUS_ID_URL") or wizard.site()): raise OSError("no Lotus ID for this machine")
    h = {"Authorization": "Bearer " + (wizard.device().get("token") or ""), "Accept": "application/json",
         **({"Content-Type": "application/json"} if body is not None else {})}
    s, raw = wizard._http(base.rstrip("/") + path, h, json.dumps(body).encode() if body is not None else None,
                          method, timeout=timeout, raw=True)
    if s == 0: raise OSError(raw.decode("utf-8", "replace")[:120])
    try: return s, json.loads(raw or b"{}")
    except ValueError: return s, {}


def record(intent):
    """A bot's record (title, meeting_url, invited; and, from Lotus ID, the person's own addresses as `emails`): from
    Lotus ID on a hosted Lotus, else recall.py's bots.json. None when there is none or it can't be read (blocking)."""
    try:
        if via_id():
            s, r = lotus_id("GET", f"/device/calls/{intent}")
            return r if s == 200 else None
        import recall
        return recall.Store().all().get(intent)
    except Exception:
        return None


def left(intent, bot_id):
    """Whether the bot has left its call (blocking). A failed read leaves the socket timeout in charge."""
    try:
        if via_id():
            s, r = lotus_id("GET", f"/device/calls/{intent}?fresh=1")
            return s == 200 and r.get("state") in ("done", "failed", "cancelled")
        if not bot_id: return False
        import recall
        b = recall.Recall(recall.Config.from_env(need=("RECALL_API_KEY",))).bot(bot_id) or {}
        return any(c.get("code") in ("call_ended", "done", "fatal") for c in b.get("status_changes") or [])
    except (Exception, SystemExit):   # Config.from_env exits on a missing key
        return False


def screen(intent, bot_id, url=None):
    """call.py's screen share on (url: its share page) or off (None), through Lotus ID on a hosted Lotus (which builds
    the page's address itself) or this install's own Recall key. None, or why it didn't happen (blocking)."""
    try:
        if via_id():
            s, r = lotus_id("POST", f"/device/calls/{intent}/screen", {"on": bool(url)})
            return None if s == 200 else str(r.get("error") or f"Lotus ID answered {s}")
        import recall
        recall.Recall(recall.Config.from_env(need=("RECALL_API_KEY",))).screen(bot_id, url)
    except (Exception, SystemExit) as e:   # Config.from_env exits on a missing setting
        return str(e)[:200]


def off_record(intent, bot_id, on, chat=True):
    """The call went off the record (on False), or Lotus is back (blocking): its chat is told (recall.OFF_CHAT, BACK_CHAT), and
    off, whatever Recall keeps of the call is marked to be deleted after it. Through Lotus ID on a hosted Lotus, which has
    the Recall key, else this install's own. None, or why it wasn't done: the chat alone failing is no reason to ask again.
    chat False: only the mark (it was late, and Lotus is back)."""
    try:
        if via_id():
            s, r = lotus_id("POST", f"/device/calls/{intent}/record", {"on": bool(on), **({} if chat else {"chat": False})})
            return None if s == 200 else str(r.get("error") or f"Lotus ID answered {s}")
        import recall
        if not on:
            store = recall.Store()
            with store.edit() as data:
                r = data.setdefault(intent, {"source": "recall", "created": recall.iso(recall.now_utc()), "state": "created"})
                r.update(off_record=True, **({"bot_id": bot_id} if bot_id else {}))
                bot, recorded = r.get("bot_id"), r.get("recording_id")
            if bot and recorded:   # understood after the call: recall.process has been past the recording already, and won't delete it
                recall.off_record(store, bot, {})
                recall.Recall(recall.Config.from_env(need=("RECALL_API_KEY",))).delete_media(bot)
        if not chat: return
        try: recall.Recall(recall.Config.from_env(need=("RECALL_API_KEY",))).chat(bot_id, recall.BACK_CHAT if on else recall.OFF_CHAT)
        except (recall.RecallError, recall.Ambiguous) as e: print(f"recall: the call's chat wasn't told ({str(e)[:120]})")
    except (Exception, SystemExit) as e:   # Config.from_env exits on a missing setting
        return str(e)[:200] or type(e).__name__


def event_key(event_id, start):
    """One bot per occurrence of a calendar event: its id and UTC start. Lotus ID dedupes bots on it, so the machine's
    join_call and Lotus ID's scheduler must build it the same way."""
    return f"{event_id}|{start.astimezone(datetime.timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')}"


def me():
    """This hosted Lotus's person, as pairing saved it: {name, email}."""
    import wizard
    return wizard.device().get("person") or {}


SEEN = {}   # the calendar's last status through Lotus ID: a change is printed, not every poll


def id_calendar(ahead=AHEAD_S):
    """{"<first name>@": events} from Lotus ID: the person's own calendar, the meetings they invited Lotus's calendar
    account to, each with lotus_bot when a bot of theirs is coming. Raises when Lotus ID can't say (the Tracker retries)."""
    s, b = lotus_id("GET", f"/device/calendar?hours={ahead / 3600:g}")
    if s != 200: raise RuntimeError(f"Lotus ID's calendar answered {s}: {str(b.get('error') or '')[:120]}")
    st = (b.get("calendar") or {}).get("status")
    if st != SEEN.get("calendar") and st not in ("ok", None): print(f"         (calendar through Lotus ID: {st})")
    SEEN["calendar"] = st
    return {((me().get("name") or "me").split(" ")[0]) + "@": b.get("events") or []}


def joinable():
    """Whether Lotus can send itself into a call from here: through Lotus ID, or with this install's own Recall key and
    public URL (recall.py)."""
    return via_id() or bool(os.environ.get("RECALL_API_KEY") and (os.environ.get("PUBLIC_API_BASE_URL") or os.environ.get("FLY_APP_NAME")))


def pick(found, event=None, start=None, now=None):
    """The call join() means: by its event id, else the one starting at `start` ("15:00", "3pm", "3:30 pm") today or
    tomorrow, else None."""
    if event: return next((c for c in found if c["key"] == event), None)
    if not start: return None
    m = re.fullmatch(r"\s*(\d{1,2})(?::(\d{2}))?\s*([ap]\.?m\.?)?\s*", start.lower())
    if not m: return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "")[:1]
    if ap == "p" and h < 12: h += 12
    if ap == "a" and h == 12: h = 0
    now = now or datetime.datetime.now().astimezone()
    wall = lambda c: c.get("wall") or c["start"]
    for hh in [h] + ([h + 12] if not ap and h < 12 else []):   # "join my 3": the afternoon one if there's no 3 am
        hits = [c for c in found if c["start"] >= now - datetime.timedelta(minutes=30) and (wall(c).hour, wall(c).minute) == (hh, mi)]
        if hits: return min(hits, key=lambda c: c["start"])
    return None


def join(kb, link_=None, event=None, start=None, now=None):
    """Lotus's join_call tool (blocking): a live bot into the call at a pasted link, or into one on the calendar (its
    event id, or its start time). Returns what to tell Lotus."""
    now = now or datetime.datetime.now().astimezone()
    title, at, key, zone = None, None, None, None
    if not link_:
        try: found = fetch(kb, now, 24 * 3600)
        except Exception as e: return f"Couldn't read the calendar ({type(e).__name__}: {str(e)[:120]}). Ask for the meeting link instead."
        c = pick(found, event, start, now)
        if not c: return "No call on the calendar matches that. Ask which call, or for its link."
        if not c["link"]: return f"\"{c['title']}\" has no meeting link Lotus can join."
        link_, title, zone = c["link"], c["title"], (c.get("wall") or c["start"]).tzinfo
        import recall
        at = max(now, c["start"] - datetime.timedelta(seconds=recall.JOIN_EARLY_S))
        key = event_key(c["key"], c["start"])
    when_ = f"at {at.astimezone(zone):%H:%M}" if at and at > now + datetime.timedelta(seconds=90) else "now"   # their clock
    if via_id():
        body = {"meeting_url": link_, "title": title, "event_key": key, **({"join_at": at.isoformat()} if at else {})}
        try: s, b = lotus_id("POST", "/device/calls", body)
        except OSError as e: return f"Lotus ID couldn't be reached ({type(e).__name__}), so no bot was sent."
        if s != 200: return f"Not sent: {b.get('error') or f'Lotus ID answered {s}'}"
        if b.get("state") == "cancelled": return f"Not joining {when_}: you've since been asked into the same call at another time."
        if b.get("replaced"): zone = zone or clocks(kb, now)[1] or now.tzinfo
        gone = " and ".join(f"{datetime.datetime.fromisoformat(t).astimezone(zone):%H:%M}" for t in b.get("replaced") or [])
        return f"Joining {title or 'the call'} {when_}." + (f" Your join on the same link at {gone} is cancelled: the call was taken to have moved." if gone else "")
    import recall
    if not joinable(): return "Calls aren't set up here: this Lotus needs a Recall.ai key and a public address (docs/calls.md)."
    try:
        r = recall.join(recall.Recall(recall.Config.from_env(need=("RECALL_API_KEY", "PUBLIC_API_BASE_URL"))), recall.Store(),
                        link_, at, source="asked", live=True)
    except ValueError as e: return f"Not sent: {e}."
    if r.get("state") == "failed": return f"Not sent: Recall refused ({str(r.get('error') or '')[:120]})."
    if title:
        with recall.Store().edit() as data:
            data.get(r["id"], {}).setdefault("title", title)
    return f"Joining {title or 'the call'} {when_}." + (" It was already on its way." if r.get("repeat") else "")


def their_zone(kb, now): return clocks(kb, now)[1]


def clocks(kb, now):
    """({event_key: its zone}, the person's zone): the one they gave for a routine, for every call, else their calendar's, else None
    (a hosted machine's own is Pacific, whoever it's for). A feed's event is on its organizer's clock: it says nothing of theirs."""
    import routines
    if theirs := routines.tz(routines.load()): return {}, theirs
    found = []
    with contextlib.suppress(Exception): found = fetch(kb, now, 24 * 3600)
    by = {event_key(c["key"], c["start"]): c["wall"].tzinfo for c in found if c.get("wall") and not c.get("feed")}
    return by, next(iter(by.values()), None)


def cancel(start=None, link_=None, now=None):
    """Lotus's cancel_join tool (blocking, through Lotus ID): a join still to come won't happen. One in a call stays there.
    Returns what to tell Lotus."""
    now = now or datetime.datetime.now().astimezone()
    try: s, b = lotus_id("GET", "/device/calls")
    except OSError as e: return f"Lotus ID couldn't be reached ({type(e).__name__}), so nothing was cancelled."
    if s != 200: return f"Nothing was cancelled: {b.get('error') or f'Lotus ID answered {s}'}"
    by, zone = clocks(None, now); zone = zone or now.tzinfo
    at = lambda c: datetime.datetime.fromisoformat(c["join_at"]).astimezone(by.get(c.get("event_key")) or zone)   # on their clock
    name = lambda c: f"\"{c.get('title') or 'a call'}\" at {at(c):%a %H:%M}"
    found = sorted((c for c in b.get("bots") or [] if c["state"] == "scheduled" and at(c) > now), key=at)
    later = (" A call you join from their calendar by yourself is only scheduled half an hour before it, so you may still join one later than that: "
             "they can ask again then, or put #nolotus in the event's title.")
    if not found: return "Nothing was cancelled: no join is scheduled yet." + later
    hits = [c for c in found if not link_ or norm(c["meeting_url"]) == norm(link_)]
    if start:   # a bot joins a little before its call starts
        try: want = datetime.datetime.fromisoformat(start)
        except ValueError: return "Not cancelled: give start as the date and time, like 2026-12-07T15:30."
        hits = [c for c in hits if abs((at(c) - (want if want.tzinfo else want.replace(tzinfo=at(c).tzinfo))).total_seconds()) <= 5 * 60]
    if len(hits) != 1: return f"Nothing was cancelled: {'more than one fits' if hits else 'none fits'}. Scheduled: " + "; ".join(map(name, hits or found)) + "." + ("" if hits else later)
    try: s, b = lotus_id("DELETE", "/device/calls/" + hits[0]["id"])
    except OSError as e: return f"Lotus ID couldn't be reached ({type(e).__name__}): it may still join {name(hits[0])}."
    return f"Cancelled: you won't join {name(hits[0])}." if s == 200 and b.get("state") == "cancelled" else f"Not cancelled: you may still join {name(hits[0])}."


def partner_calendars(p, now, ahead=AHEAD_S):
    """{email: events} for each partner (someone "in the room") who connected Google in the portal: a one-hour token from
    the portal, then Calendar's API. A partner who hasn't connected Google is skipped; one whose token fails raises."""
    lo, hi = (now - datetime.timedelta(seconds=CAP_S)).isoformat(), (now + datetime.timedelta(seconds=ahead)).isoformat()
    out = {}
    EMAILS.update({x["name"]: x["email"] for x in p.people if x.get("email")})
    for person in p.people:
        if not person.get("partner") or not person.get("email"): continue
        url = p.tools_of(person["name"])[1].get("google")
        if not url: continue
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + p.key})
        token = json.load(urllib.request.urlopen(req, timeout=20))["access_token"]
        q = urllib.parse.urlencode({"timeMin": lo, "timeMax": hi, "singleEvents": "true", "orderBy": "startTime", "maxResults": 50})
        req = urllib.request.Request(f"https://www.googleapis.com/calendar/v3/calendars/primary/events?{q}",
                                     headers={"Authorization": "Bearer " + token})
        out[person["name"] + "@"] = json.load(urllib.request.urlopen(req, timeout=20)).get("items", [])   # calls() names them by what's before the @
    return out


def norm(url):
    """A meeting link without scheme, query or trailing slash, for matching Fireflies' link to the calendar's."""
    return re.sub(r"^https?://(www\.)?", "", (url or "").split("?")[0].split("#")[0].rstrip("/").lower())


def fireflies(partners=PARTNERS, key=None):
    """Fireflies' live meetings for these partners' emails (blocking), or None if it couldn't be asked. On a partner's
    machine through the company's Fireflies connection in the portal (its MCP server's fireflies_get_active_meetings)."""
    import partner
    p = partner.load()
    if p:
        global _FF
        if _FF is None:   # one MCP session, kept (it reconnects itself when the portal's credential is refreshed)
            _FF = p.mcp("fireflies")
            if not _FF: return None
        try:
            return [{"raw": _FF.call("fireflies_get_active_meetings", {"email": e})} for e in partners]
        except Exception:
            _FF = None; raise   # next time, a fresh session
    key = key or os.environ.get("FIREFLIES_API_KEY")
    if not key: return None
    q = "query($i: GetActiveMeetingsInput){ active_meetings(input: $i) { id title meeting_link state } }"
    out = []
    for p in partners:
        req = urllib.request.Request("https://api.fireflies.ai/graphql", headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                                     data=json.dumps({"query": q, "variables": {"i": {"email": p}}}).encode())
        r = json.load(urllib.request.urlopen(req, timeout=15))
        if r.get("errors"): raise RuntimeError(r["errors"][0].get("message"))
        out += r["data"]["active_meetings"] or []
    return out


def invite(call, now):
    """Send Fireflies' notetaker into the call (blocking): addToLiveMeeting, 3 a user per 20 min. It stays for the call's
    calendar time left plus 30 min, within Fireflies' 15-120."""
    import partner
    if partner.load():   # Fireflies' MCP server has no way to send the notetaker in: someone invites it, and the alert says so
        raise RuntimeError("Lotus can't send Fireflies in from here: invite it from Fireflies or add it to the calendar event")
    left = (call["end"] - now).total_seconds() / 60 + 30
    q = "mutation($l: String!, $t: String, $d: Int){ addToLiveMeeting(meeting_link: $l, title: $t, duration: $d) { success } }"
    req = urllib.request.Request("https://api.fireflies.ai/graphql", headers={"Authorization": "Bearer " + os.environ["FIREFLIES_API_KEY"],
                                 "Content-Type": "application/json"}, data=json.dumps({"query": q, "variables": {
                                 "l": call["link"], "t": call["title"][:256], "d": int(min(max(left, 15), 120))}}).encode())
    r = json.load(urllib.request.urlopen(req, timeout=20))
    if r.get("errors"): raise RuntimeError(r["errors"][0].get("message"))
    if not (r.get("data") or {}).get("addToLiveMeeting", {}).get("success"): raise RuntimeError("Fireflies said no")


def in_meeting(call, active):
    """Whether Fireflies' notetaker is in this call: same meeting link, else the same title. A partner's machine gets
    Fireflies' MCP answer as text ("raw"): the call's link or title appearing in it counts."""
    for m in active:
        if "raw" in m:
            raw = m["raw"].lower()
            if "no active meetings" in raw: continue
            if call["link"]:
                if norm(call["link"]) in raw: return True
                continue   # a call with a link is matched by it alone: "Standup" is in "Standup prep" too
            if len(call["title"].strip()) >= 6 and call["title"].strip().lower() in raw: return True
            continue
        if call["link"] and norm(m.get("meeting_link")) == norm(call["link"]): return True
        if (m.get("title") or "").strip().lower() == call["title"].strip().lower(): return True
    return False


def post(text):
    """To the alerts channel (blocking), as the watchdog does. On a partner's machine, as the company's Lotus Slack bot to the
    channel the company chose in the portal."""
    import partner
    p = partner.load()
    if p:
        if not p.alert_channel: raise RuntimeError("no alerts channel chosen in the portal")
        token = p.token("slack-bot")
        if not token: raise RuntimeError("Lotus's Slack bot isn't connected in the portal")
        channel = p.alert_channel
    else:
        if not CHANNEL: raise RuntimeError("no alerts channel: set alert_channel in team.json or LOTUS_ALERT_CHANNEL")
        token, channel = os.environ[team.ALERT_TOKEN_ENV], CHANNEL
    req = urllib.request.Request("https://slack.com/api/chat.postMessage", data=json.dumps({"channel": channel, "text": text}).encode(),
                                 headers={"Authorization": "Bearer " + token,
                                          "Content-Type": "application/json; charset=utf-8"})
    r = json.load(urllib.request.urlopen(req, timeout=20))
    if not r.get("ok"): raise RuntimeError(f"slack post failed: {r.get('error')}")


class Tracker:
    """Each call's state, with no clock or network of its own (so it can be tested): update() takes a fresh calendar
    read, step() the time and Fireflies' live meetings (None when Fireflies couldn't be asked) and returns what happened:
      ("told", call)       LEAD_S before the start: tell Lotus
      ("start", call)      the room is on the call
      ("fireflies", call)  the notetaker is in it: pause the recording
      ("invite", call)     no notetaker INVITE_S after the start: send it in
      ("missing", call)    still none FIREFLIES_GRACE_S after the start
      ("end", call)        over; call["how"] says why
    """
    def __init__(self):
        self.calls, self.fetched = {}, 0.0

    def update(self, found, now):
        for c in found:
            old = self.calls.get(c["key"])
            if old: old.update(title=c["title"], link=c["link"], guests=c["guests"], start=c["start"], end=c["end"], partners=c["partners"],
                               bot=c.get("bot"))
            elif c["end"] > now:   # one already going (Lotus restarted mid-call) skips the heads-up; one added late still gets it
                self.calls[c["key"]] = {**c, "state": "told" if c["start"] <= now else "upcoming",
                                        "ff": False, "misses": 0, "invited": False, "missing": False,
                                        "quiet": False}   # Lotus's quiet_for_call tool: the room is on this call, so it goes quiet for it
        keys = {c["key"] for c in found}
        for k in [k for k, c in self.calls.items() if k not in keys and c["state"] in ("upcoming", "told")]:
            del self.calls[k]      # cancelled or moved out of the window before it started

    def watching(self, now):
        """Whom Fireflies needs asking about (their emails): the partners on calls that are live, or close enough to
        start that they may already be. Empty: nobody."""
        return sorted({EMAILS.get(p) or team.email_of(p) for c in self.calls.values() if c["state"] != "over"
                       and (c["state"] == "live" or c["start"] - datetime.timedelta(seconds=EARLY_S) <= now) for p in c["partners"]})

    def live(self):
        """The calls on now that Lotus has gone quiet for (quiet_for_call): the room is on them. listen.py's thread asks
        too (Room.names_lotus) while the event loop adds and removes calls, so it reads a copy."""
        return [c for c in list(self.calls.values()) if c["state"] == "live" and c["quiet"]]

    def step(self, now, active):
        out = []
        for c in list(self.calls.values()):
            s = datetime.timedelta
            seen, bot = active is not None and in_meeting(c, active), c.get("bot_in")   # bot_in: Lotus's own bot is in it (Room.out_of_calendar_call)
            if c["state"] == "upcoming" and (now >= c["start"] - s(seconds=LEAD_S) or ((seen or bot) and now >= c["start"] - s(seconds=EARLY_S))):
                c["state"] = "told"; out.append(("told", c))
                continue           # the start waits a tick, so Lotus can announce the call before it goes quiet
            if c["state"] == "told" and (now >= c["start"] or ((seen or bot) and now >= c["start"] - s(seconds=EARLY_S))):
                c["state"] = "live"; out.append(("start", c))
            if c["state"] != "live": continue
            if seen:
                c["misses"] = 0
                if not c["ff"]: c["ff"] = True; out.append(("fireflies", c))
            elif c["ff"] and active is not None:
                c["misses"] += 1
            if not c["ff"] and not c["invited"] and active is not None and now >= c["start"] + s(seconds=INVITE_S):
                c["invited"] = True; out.append(("invite", c))   # only once Fireflies has been asked: it may be in already
            if not c["ff"] and not c["missing"] and now >= c["start"] + s(seconds=FIREFLIES_GRACE_S):
                c["missing"] = True; out.append(("missing", c))
            how = (None if bot   # it's still on, whatever the calendar says
                   else "the notetaker leaving" if c["ff"] and c["misses"] >= MISSES
                   else "its calendar end, with no notetaker" if not c["ff"] and now >= c["end"] + s(seconds=OVERRUN_S)
                   else "running an hour past its calendar end" if now >= c["end"] + s(seconds=CAP_S) else None)
            if how:
                c["state"], c["how"] = "over", how; out.append(("end", c))
        for k in [k for k, c in self.calls.items() if c["state"] == "over" and now >= c["end"] + datetime.timedelta(seconds=2 * CAP_S)]:
            del self.calls[k]      # kept until fetch's window (from CAP_S ago) no longer returns it, so it can't start again
        return out
