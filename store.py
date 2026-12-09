"""Office conversations go to the transcript store (a Supabase database, which can also hold your
Fireflies meetings), so agents find calls and office talk in one place. Lotus calls save() when it wraps up a work
conversation: one `meetings` row (source 'office', source_id = the conversation id) with its title and summary, and
one `utterances` row per line (the device each came through, when known, goes in the meeting's raw `devices`, one per
line). Saving again replaces the conversation, so a resend is always safe.

    .venv/bin/python store.py      # resend everything in logs/unsent/

Needs TRANSCRIPTS_SUPABASE_URL and TRANSCRIPTS_SUPABASE_KEY (the service-role key) in the environment.

LOTUS_TRANSCRIPTS=files (a design partner's machine): no database. Each work conversation is one Markdown file in
transcripts/YYYY-MM/ (LOTUS_TRANSCRIPTS_DIR to put them elsewhere, e.g. on the Fly volume): a header with the title,
time, people, the devices it was heard through ("Through: Office board") and summary, then one line per utterance
(tagged with its device, `[Phone] Ana: ...`, when the conversation moved between devices). Lotus's workers search them with grep like any other file, and
they stay on the company's machine. Copying them to a bucket per company is for later.

A conversation that can't be saved is kept in logs/unsent/ and the watchdog posts about it.
"""
import collections, datetime, glob, json, os, re, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
UNSENT = os.path.join(HERE, "logs", "unsent")
FILES = os.environ.get("LOTUS_TRANSCRIPTS") == "files"
LABEL = re.compile(r"Guest \d+")   # an unnamed guest voice (speaker.Guests): a speaker in the transcript, not a participant
TRANSCRIPTS = os.environ.get("LOTUS_TRANSCRIPTS_DIR") or os.path.join(HERE, "transcripts")


def lines(conv, muted=False):
    """The conversation's lines from logs/lines-YYYYMMDD.jsonl (and the next day's, for one that ran past midnight),
    without those heard while Lotus was muted (a TV stretch it was told to ignore), unless `muted`."""
    d = datetime.datetime.strptime(conv[:8], "%Y%m%d")
    out = []
    for day in (d, d + datetime.timedelta(days=1)):
        p = os.path.join(HERE, "logs", f"lines-{day:%Y%m%d}.jsonl")
        if os.path.exists(p): out += [l for l in map(json.loads, open(p)) if l["conv"] == conv and (muted or not l.get("muted"))]
    return sorted(out, key=lambda l: l.get("t", ""))   # a paired machine writes some late (listener.Room.keep)


def said(conv):
    """What Lotus said aloud in the conversation, from logs/listener-YYYYMMDD.jsonl, shaped like lines. A session's day
    starts at 4 am, so a conversation after midnight is in the day before's file. A line runs from when it started speaking
    (`start`; older events only have `at`, when it finished) to when it finished."""
    d, out = datetime.datetime.strptime(conv[:8], "%Y%m%d"), []
    for day in (d - datetime.timedelta(days=1), d, d + datetime.timedelta(days=1)):
        p = os.path.join(HERE, "logs", f"listener-{day:%Y%m%d}.jsonl")
        if os.path.exists(p):
            for e in map(json.loads, open(p)):
                if e["kind"] != "say" or e["conv"] != conv: continue
                t = e.get("start") or e["at"]
                dur = (datetime.datetime.fromisoformat(e["at"]) - datetime.datetime.fromisoformat(t)).total_seconds()
                out.append({"t": t, "who": "Lotus", "text": e["text"], "dur": max(dur, 0.0)})
    return out


def renames(conv):
    """{label: name} from Lotus's name_speaker calls in the conversation (listener-YYYYMMDD.jsonl), so a guest's lines
    from before they were named carry the name too. Looked for the same days as said()."""
    d, out = datetime.datetime.strptime(conv[:8], "%Y%m%d"), {}
    for day in (d - datetime.timedelta(days=1), d, d + datetime.timedelta(days=1)):
        p = os.path.join(HERE, "logs", f"listener-{day:%Y%m%d}.jsonl")
        if os.path.exists(p):
            for e in map(json.loads, open(p)):
                if e.get("kind") == "name_speaker" and e.get("conv") == conv and e.get("label") and e.get("name"):
                    out[e["label"]] = e["name"]
    return out


def guest_name(label, names):
    """A line's guest label as the transcript shows it: after any renames ("Guest 1" -> "Pria" -> "Priya")."""
    seen = set()
    while label in names and label not in seen: seen.add(label); label = names[label]
    return label


def named(speakers, L):
    """wrap_up's `speakers` -> {HH:MM:SS: name}: the Unknown lines whose speaker the conversation settled for Lotus,
    backed by the voiceprint scores it is shown on them (listener.heard). Only lines the voiceprints left Unknown take
    a name, never one they named, and a second with two Unknown lines in it takes none: the time can't say which was
    meant. A name is spelled as the voiceprints spell that person ("ana" -> "Ana"), so their lines stay under
    one speaker; only the whole name is matched, since a guest can share a partner's first name. The names stay out of logs/lines-*.jsonl, so refresh.py can't learn a voice from a name
    Lotus inferred."""
    known = {n.lower(): n for l in L for n in [l.get("who"), *(l.get("scores") or {})] if n and n != "Lotus"}
    unknown = collections.Counter(l["t"][11:19] for l in L if not (l.get("pid") or l.get("who")))   # speaker.voice_key
    out = {}
    for s in speakers if isinstance(speakers, list) else []:
        if not isinstance(s, dict): continue
        t, n = str(s.get("time") or "").strip()[-8:], " ".join(str(s.get("speaker") or "").split())[:40]
        if len(t) != 8 or not n or n.lower() in ("unknown", "lotus", "jarvis") or unknown[t] != 1: continue
        out[t] = known.get(n.lower(), n)
    return out


def rows(w):
    """meetings + utterances rows for a wrap-up (its conversation, title, summary, reason)."""
    L = lines(w["conversation"])
    if not L: raise ValueError(f"no lines for conversation {w['conversation']}")
    L = sorted(L + said(w["conversation"]), key=lambda l: l["t"])   # stable: a person's line stays before Lotus's in the same second
    t0 = datetime.datetime.fromisoformat(L[0]["t"])
    ms = lambda l, end=0: int(((datetime.datetime.fromisoformat(l["t"]) - t0).total_seconds() + end) * 1000)
    sure, names = named(w.get("speakers"), L), renames(w["conversation"])
    guests = {}
    for l in lines(w["conversation"], muted=True):   # a line that names an earlier guest line may itself have been muted
        if l.get("was") and l.get("guest"): names.setdefault(l["was"], l["guest"])   # the earlier lines under that label are theirs too
        if l.get("guest"):
            for ref in l.get("guest_from", ()): guests[ref] = l["guest"]   # earlier lines that agreed on a new voice
    # a voiceprint's name, else one the conversation settled for Lotus, else the voice's guest label (speaker.Guests)
    who = []
    for l in L:
        label = l.get("guest") or guests.get(l.get("guest_line"))
        who.append(l["who"] or (not l.get("pid") and sure.get(l["t"][11:19])) or (guest_name(label, names) if label else "Unknown"))
    if w.get("speakers"): print(f"         ({len(sure)} of the {len(w['speakers'])} speakers Lotus named for {w['conversation']} put on Unknown lines)")
    meeting = {"source": "office", "source_id": w["conversation"], "title": w.get("title") or "Office conversation",
               "started_at": t0.astimezone().isoformat(), "duration_sec": round(ms(L[-1], L[-1]["dur"]) / 1000),
               "summary_overview": w.get("summary"), "participants": sorted({n for n in who if n not in ("Unknown", "Lotus", "Jarvis") and not LABEL.fullmatch(n)}),
               "speakers": [{"name": n} for n in dict.fromkeys(who)], "privacy": "internal",
               "transcript_text": "\n".join(f"{n}: {l['text']}" for n, l in zip(who, L)), "raw": w}
    utts = [{"position": i, "speaker_name": n, "start_ms": ms(l), "end_ms": ms(l, l["dur"]), "text": l["text"]}
            for i, (n, l) in enumerate(zip(who, L))]
    if any(l.get("device") for l in L):   # the phone, board or Mac each line came through: no column for it, so in raw
        meeting["raw"] = {**w, "devices": [l.get("device") for l in L]}
    return meeting, utts


def call(method, path, body=None, prefer=None, timeout=30):
    url, key = os.environ["TRANSCRIPTS_SUPABASE_URL"].rstrip("/"), os.environ["TRANSCRIPTS_SUPABASE_KEY"]
    h = {"apikey": key, "Authorization": "Bearer " + key, "Content-Type": "application/json"}
    if prefer: h["Prefer"] = prefer
    req = urllib.request.Request(f"{url}/rest/v1/{path}", method=method, headers=h,
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        txt = r.read()
    return json.loads(txt) if txt else None


def markdown(meeting, utts):
    """The conversation as one greppable file: a header, then `HH:MM:SS Name: text` per line (local time)."""
    t0 = datetime.datetime.fromisoformat(meeting["started_at"])
    hms = lambda u: f"{t0 + datetime.timedelta(milliseconds=u['start_ms']):%H:%M:%S}"
    per_line = (meeting.get("raw") or {}).get("devices") or [None] * len(utts)   # what each line was heard through (rows)
    devices = list(dict.fromkeys(d for d in per_line if d))
    tag = lambda d: f"[{d}] " if d and len(devices) > 1 else ""
    head = [f"# {' '.join(meeting['title'].split())}", "",
            f"- When: {t0:%Y-%m-%d %H:%M} ({round(meeting['duration_sec'] / 60)} min)",
            f"- People: {', '.join(meeting['participants']) or 'none named'}",
            *([f"- Through: {', '.join(devices)}"] if devices else []),
            f"- Conversation: {meeting['source_id']}", ""]
    if meeting.get("summary_overview"): head += ["## Summary", "", meeting["summary_overview"].strip(), ""]
    return "\n".join(head + ["## Transcript", ""] + [f"{hms(u)} {tag(d)}{u['speaker_name']}: {u['text']}" for u, d in zip(utts, per_line)]) + "\n"


LINE = re.compile(r"(\d\d:\d\d:\d\d) ([^:\n]{1,80}): (.*)")   # a transcript file's line, as markdown() writes it
COPY = re.compile(r"[0-9]{8}-from-[0-9a-f]{8}\.md")             # a file of copies (attendees.py): a day's, from one person
CALL = re.compile(r"\d{8}-\d{6}-(?!from-).+")   # a call's id (call.py): a room's is only its time, and a copy's says who it's from
SHARED = re.compile(r"^- Shared by: (.+)'s Lotus\. (?:Its record|(What was said there about work))", re.M)   # ...and whose Lotus sent one, in its header (attendees.transcript); the second is a team's


def parse(text):
    """A transcript file read back (search_today.py, Lotus's recall): (title, start, summary, its lines after the header,
    each `HH:MM:SS Name: text` or blank); None if it isn't one, or its date isn't one (nor the day after it, which a
    conversation can run into)."""
    when = re.search(r"^- When: (\d{4}-\d\d-\d\d \d\d:\d\d)", text, re.M)
    try:
        start = datetime.datetime.strptime(when[1], "%Y-%m-%d %H:%M") if when else None
        if start is None or not start + datetime.timedelta(days=1): return None
    except (ValueError, OverflowError): return None
    head, _, body = text.partition("\n## Transcript\n")
    title = text[2:text.find("\n")].strip() if text.startswith("# ") else "A conversation"
    return title, start, " ".join(head.partition("\n## Summary\n")[2].split()), body.split("\n")


def is_copy(path):
    """Whether a transcript file holds copies: this machine's person's parts of a day's conversations in someone else's room, as
    that person's Lotus sent them (attendees.py)."""
    return bool(COPY.fullmatch(os.path.basename(path)))


def is_call(path):
    """Whether a transcript file is a call's: its lines are in no room log, so this file is the only place they are."""
    return bool(CALL.fullmatch(os.path.basename(path).removesuffix(".md")))


def talks(text):
    """The conversations in a file of copies, each as a transcript of its own."""
    return ["# " + t for t in ("\n" + text).split("\n# ")[1:]]   # each begins with its title, and no line of one starts so


def shared(text):
    """Whose Lotus sent a copy, from its header."""
    m = SHARED.search(text.partition("\n## ")[0])
    return m[1] if m else "someone"


def for_team(text):
    """Whether a copy is work that was shared with their team, which they may not have been there for."""
    m = SHARED.search(text.partition("\n## ")[0])
    return bool(m and m[2])


def files(folder=None):
    """Every transcript file (save_file's TRANSCRIPTS/YYYY-MM/<conversation>.md), newest first: they're named by when they started."""
    return sorted(glob.glob(os.path.join(glob.escape(folder or TRANSCRIPTS), "*", "*.md")), reverse=True)


def save_file(meeting, utts):
    """Writes (or replaces) the conversation's file; a temp file and a rename, so a reader never sees half of it."""
    d = os.path.join(TRANSCRIPTS, meeting["source_id"][:4] + "-" + meeting["source_id"][4:6])
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, meeting["source_id"] + ".md")
    with open(p + ".tmp", "w") as f: f.write(markdown(meeting, utts))
    os.replace(p + ".tmp", p)
    return p


def call_rows(w):
    """meetings + utterances rows for a call Lotus was in (call.py): the lines come with the wrap-up, each already named
    by the meeting itself (Recall's participant), so no voiceprints. source 'call', source_id the call's id."""
    L = w["lines"]
    if not L: raise ValueError(f"no lines for call {w['conversation']}")
    t0 = datetime.datetime.fromisoformat(L[0]["t"])
    ms = lambda l, end=0: int(((datetime.datetime.fromisoformat(l["t"]) - t0).total_seconds() + end) * 1000)
    who = [l["who"] for l in L]
    meeting = {"source": "call", "source_id": w["conversation"], "title": w.get("title") or "Call",
               "started_at": t0.astimezone().isoformat(), "duration_sec": round(ms(L[-1], L[-1].get("dur") or 0) / 1000),
               "summary_overview": w.get("summary"), "participants": sorted({n for n in who if n != "Lotus"}),
               "speakers": [{"name": n} for n in dict.fromkeys(who)], "privacy": "internal",
               "transcript_text": "\n".join(f"{n}: {l['text']}" for n, l in zip(who, L)),
               "raw": {k: v for k, v in w.items() if k != "lines"}}
    utts = [{"position": i, "speaker_name": n, "start_ms": ms(l), "end_ms": ms(l, l.get("dur") or 0), "text": l["text"]}
            for i, (n, l) in enumerate(zip(who, L))]
    return meeting, utts


def save(w):
    """Replace the conversation in the store. On failure it's kept in logs/unsent/ (and raised)."""
    try:
        meeting, utts = call_rows(w) if w.get("kind") == "call" else rows(w)
        if FILES: where = save_file(meeting, utts)
        else:
            where = call("POST", "meetings?on_conflict=source,source_id", meeting,
                         prefer="resolution=merge-duplicates,return=representation")[0]["id"]
            call("DELETE", f"utterances?meeting_id=eq.{where}")
            call("POST", "utterances", [{**u, "meeting_id": where} for u in utts], prefer="return=minimal")
        p = os.path.join(UNSENT, w["conversation"] + ".json")
        if os.path.exists(p): os.remove(p)
        return where, len(utts)
    except Exception:
        os.makedirs(UNSENT, exist_ok=True)
        json.dump(w, open(os.path.join(UNSENT, w["conversation"] + ".json"), "w"))
        raise


if __name__ == "__main__":
    for p in sorted(glob.glob(os.path.join(UNSENT, "*.json"))):
        w = json.load(open(p))
        try: print(w["conversation"], "saved: meeting %s, %d lines" % save(w))
        except Exception as e: print(w["conversation"], "NOT saved:", e)
