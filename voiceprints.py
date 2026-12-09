"""Builds a company's voiceprints (spk/voiceprints.npz, the file speaker.py reads) from speech we already know the
speaker of, best source first:
1. Fireflies: each person's meetings, their audio and speaker-labelled sentences. Through the portal's MCP proxy on a
   company's machine (LOTUS_PORTAL, LOTUS_COMPANY, LOTUS_PROXY_KEY: the company's Fireflies connection), through any
   Fireflies MCP URL and token (FIREFLIES_MCP_URL, FIREFLIES_MCP_TOKEN), or with an API key (FIREFLIES_API_KEY, GraphQL).
2. Another notetaker: any recording plus its transcript export with speaker names (WebVTT, SRT or JSON; Zoom, Teams,
   Otter, Fathom, Fireflies all export one).
3. The onboarding recordings (onboard.py): a few minutes of each person talking, on the board.

    .venv/bin/python voiceprints.py build COMPANY_DIR                  # every source COMPANY_DIR has
    .venv/bin/python voiceprints.py build COMPANY_DIR --no-fireflies   # skip Fireflies
    .venv/bin/python voiceprints.py show                               # what's in spk/voiceprints.npz

COMPANY_DIR holds people.json (onboard.py writes it: who Lotus should know, with their emails and the names
notetakers know them by), recordings/<name>.wav from onboarding, and notetaker/*.{vtt,srt,json} beside an audio
file of the same name. Downloads are cached in COMPANY_DIR/cache/.

How: each source gives (audio, [(speaker, start s, end s)]). Every stretch of 1.5 s or more by a known person is cut
into 3 s windows (speaker.py matches an utterance's first 3 s), quiet windows are dropped, and each is embedded with
speaker.py's two models and front end. A person's windows that don't sound like the rest of theirs (a mislabelled
sentence, two voices at once) are dropped, and so are windows closer to someone else's voice than to their own. The
rest are rows of the npz: speaker.py and refresh.py score a person by the centroid of their rows (2026-12-03; before, by
their 20 closest rows), and the rows are kept so a rebuild or another scoring can use them.

Kept separate from speaker.py (only its Embedder is used, so enrolment and scoring share one front end) so it can
move with the scoring.
"""
import argparse, collections, datetime, glob, json, os, re, subprocess, sys, urllib.error, urllib.parse, urllib.request
import numpy as np
import speaker
from mcp_client import Mcp

HERE = os.path.dirname(os.path.abspath(__file__))
SR = speaker.SR
OUT = os.path.join(speaker.SPK, "voiceprints.npz")
WIN = 3.0             # window length: what speaker.py matches
MIN_SEG = 1.5         # shorter sentences are skipped (the seed's rule)
REC_HOP = 0.5         # onboarding recordings are short, so their windows overlap: with top-20 scoring (before
                      # 2026-12-03) a person's own score sagged with few rows; not re-fit for centroid scoring. On one partner's 100 labelled board clips
                      # (2026-10-30), 2.5 min each cut every 3 s named 14 of 63 partner clips; every 0.5 s, 31 (the
                      # board-built voiceprints: 33), still none wrong (highest non-partner score 0.43, as theirs)
MAX_ROWS = 600        # per person per source, spread evenly over what's there (the seed had 760-1040 per person)
CHECK_EVERY = 10      # every 10th window of a labelled source is held back as the check set (not enrolled), so
                      # refresh.py can tell whether a rebuilt set is better: Fireflies' own labels, not Lotus's
CHECK_OUT = 40        # and up to this many windows of each source's outsiders (labelled speakers who aren't ours)
ENOUGH = 300          # rows: a source this good is enough for a person; later sources are then only added if
                      # they're channel-matched (the onboarding recordings always are)
FIREFLIES_URL = "https://api.fireflies.ai/graphql"


# ---------------------------------------------------------------- audio + embeddings

def decode(path, most_s=None):
    """Any audio file (or URL) -> int16 16 kHz mono, via ffmpeg; its first `most_s` seconds only, if given. Board WAVs
    (2-ch) give channel 1, the ASR beam the live voiceprints are matched on."""
    ch = 1 if path.endswith(".wav") and _channels(path) == 2 else 0
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", path, *(["-t", str(most_s)] if most_s else []),
           "-af", f"pan=mono|c0=c{ch}", "-ar", str(SR), "-f", "s16le", "-"]
    return np.frombuffer(subprocess.run(cmd, capture_output=True, check=True).stdout, np.int16)


def _channels(path):
    import wave
    try:
        with wave.open(path) as w: return w.getnchannels()
    except Exception: return 1


def windows(x, segs, hop=WIN):
    """3 s windows every `hop` s inside each labelled stretch of >= MIN_SEG s (a last piece of >= 1.5 s counts), loud
    ones only."""
    W, out = int(WIN * SR), []
    for a, b in segs:
        if b - a < MIN_SEG: continue
        s = x[int(a * SR):int(b * SR)]
        out += [s[i:i + W] for i in range(0, len(s), int(hop * SR)) if len(s[i:i + W]) >= MIN_SEG * SR
                and (i == 0 or i + W <= len(s) or hop == WIN)]   # overlapping: no short tail windows
    if not out: return out
    db = np.array([20 * np.log10(np.sqrt(np.mean(w.astype(float) ** 2)) / 32768 + 1e-9) for w in out])
    return [w for w, d in zip(out, db) if d >= max(np.percentile(db, 90) - 15, -55)]


def spread(items, n):
    return items if len(items) <= n else [items[i] for i in np.linspace(0, len(items) - 1, n).astype(int)]


# ---------------------------------------------------------------- people

def load_people(company):
    """people.json: [{"name": "Ana", "full_name": "Ana Ruiz", "email": "...", "aliases": [...]}, ...].
    `name` is what Lotus calls them (and what lines are labelled); the rest is how notetakers know them."""
    return json.load(open(os.path.join(company, "people.json")))


def _key(s):
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\(.*?\)", "", (s or "").lower()))   # "Ana Ruiz (Acme)" too


def matcher(people):
    """speaker label -> person name, or None. Matches the name, full name, aliases and email's local part, ignoring
    case, spaces and punctuation ("anaruiz" is "Ana Ruiz"). Unnamed labels ("Speaker 2") match nobody."""
    keys = {}
    for p in people:
        for k in [p["name"], p.get("full_name"), *(p.get("aliases") or []), (p.get("email") or "").split("@")[0]]:
            if _key(k): keys.setdefault(_key(k), p["name"])
    def who(label):
        k = _key(label)
        if not k or re.fullmatch(r"speaker\d*|unknown|guest\d*", k): return None
        if k in keys: return keys[k]
        # a label of just the first name, when only one person has it
        hit = [p["name"] for p in people if k == _key(p["name"].split()[0])]
        return hit[0] if len(hit) == 1 else None
    return who


# ---------------------------------------------------------------- sources: each yields (description, audio path, [(label, a, b)])

def fireflies(company, people, per_person=6, needs=lambda name: True):
    """Each person's Fireflies meetings that have audio, by whichever way in this machine has (module docstring).
    `needs(name)` says whether a person still wants rows: a meeting none of them speaks in isn't downloaded."""
    e = os.environ
    if e.get("FIREFLIES_API_KEY"): yield from fireflies_graphql(company, people, e["FIREFLIES_API_KEY"], per_person, needs)
    elif e.get("LOTUS_PROXY_KEY") and e.get("LOTUS_PORTAL") and e.get("LOTUS_COMPANY"):
        url = f"{e['LOTUS_PORTAL'].rstrip('/')}/mcp/{e['LOTUS_COMPANY']}/company/fireflies"
        yield from fireflies_mcp(company, people, url, e["LOTUS_PROXY_KEY"], per_person, needs)
    elif e.get("FIREFLIES_MCP_URL") and e.get("FIREFLIES_MCP_TOKEN"):
        yield from fireflies_mcp(company, people, e["FIREFLIES_MCP_URL"], e["FIREFLIES_MCP_TOKEN"], per_person, needs)
    else: print("fireflies: no way in (portal proxy, MCP token or API key), skipped")


def download(url, dest, hosts=(".fireflies.ai",)):
    """A meeting's audio to dest (via dest.part), with timeouts, only from the notetaker's own hosts: the URL comes
    out of transcript text, so nothing else gets fetched from inside a company's machine. hosts=None (Lotus ID, where
    the URL comes from Fireflies' own API, whose docs don't name the audio host): any https host whose every address
    is public, never a private, loopback or link-local one."""
    u = urllib.parse.urlparse(url); host = u.hostname or ""
    if hosts is None:
        import ipaddress, socket
        if u.scheme != "https" or not host: raise ValueError("not an https link")
        addrs = {a[4][0] for a in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)}
        if not addrs or any(not ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs): raise ValueError(f"not a public host: {host}")
    elif not any(host == h.lstrip(".") or host.endswith(h) for h in hosts): raise ValueError(f"not a notetaker host: {host}")
    with urllib.request.urlopen(url, timeout=60) as r, open(dest + ".part", "wb") as f:   # 60 s without data: give up
        while chunk := r.read(1 << 20): f.write(chunk)
    os.replace(dest + ".part", dest)


def parse_fireflies_mcp(text):
    """Fireflies' MCP transcript text -> (audio URL, [(speaker, a, b)]). Its sentences carry whole seconds only
    ("[09:02 - 09:03] Priya: ..."), so each speaker's run of sentences is trimmed to the part that surely is theirs:
    from 1 s after its start to 0.5 s before its end (true times are within a second of the shown ones)."""
    audio = re.search(r"^Audio Url:\s*(https?://\S+)", text, re.M)   # a meeting without audio says "No ..." here
    sec = lambda t: sum(int(v) * 60 ** i for i, v in enumerate(reversed(t.split(":"))))
    runs = []
    for m in re.finditer(r"\[([\d:]+)\s*-\s*([\d:]+)\]\s*([^:\n]{1,80}?):\s", text):
        who, a, b = m.group(3).strip(), sec(m.group(1)), sec(m.group(2))
        if runs and runs[-1][0] == who and a - runs[-1][2] <= 1: runs[-1][2] = max(runs[-1][2], b)
        else: runs.append([who, a, b])
    return (audio.group(1) if audio else None), [(w, a + 1.0, b - 0.5) for w, a, b in runs if b - a >= 2.5]


def fireflies_mcp(company, people, url, token, per_person, needs=lambda name: True):
    """Through Fireflies' MCP server (the portal proxy adds the company's own credential): each person's meetings by
    email, then each meeting's audio URL and sentences. The audio link is signed for a few days, so it's cached."""
    cache = os.path.join(company, "cache", "fireflies"); os.makedirs(cache, exist_ok=True)
    try: ff = Mcp(url, token)
    except Exception as e: print(f"fireflies: can't reach {url} ({e})"); return
    seen, who = set(), matcher(people)
    for p in people:
        if not p.get("email") or not needs(p["name"]): continue
        try: ts = json.loads(ff.call("fireflies_get_transcripts", {"participants": [p["email"]], "limit": 50, "format": "json"}) or "[]")
        except Exception as e: print(f"fireflies: {p['name']}'s meetings not listed ({e})"); continue
        got = 0
        # most speech per person first: a 3-hour, 29-person launch call has less of anyone than a 40-minute partners' sync
        share = lambda t: (t.get("duration") or 0) / max(1, len(t.get("participants") or []) or 1)
        for t in sorted((t for t in ts if (t.get("duration") or 0) >= 5), key=share, reverse=True):
            if got >= per_person: break
            if t["id"] in seen: got += 1; continue
            tx, au = os.path.join(cache, t["id"] + ".txt"), os.path.join(cache, t["id"] + ".mp3")
            try:
                if not os.path.exists(tx) or not os.path.getsize(tx):
                    text = ff.call("fireflies_get_transcript", {"transcriptId": t["id"]})   # written only once it arrived
                    open(tx, "w").write(text)
                audio, labels = parse_fireflies_mcp(open(tx).read())
                if not any(who(l) and needs(who(l)) for l, _, _ in labels): continue   # nobody in it still needs rows
                if audio and not os.path.exists(au): download(audio, au)
            except Exception as e:   # an expired link or a dropped connection: skip it, fetch again next run
                print(f"fireflies: {t['id']} not fetched ({e})"); continue
            if not os.path.exists(au) or not labels: continue
            seen.add(t["id"]); got += 1
            yield f"fireflies {t['id']} {(t.get('dateString') or '')[:10]} {t.get('title') or ''}".strip(), au, labels


def fireflies_graphql(company, people, key, per_person, needs=lambda name: True, stats=None, audio_hosts=(".fireflies.ai",)):
    """With an API key: GraphQL gives exact sentence times (Fireflies serves audio_url on its Pro plan and up; the link
    lasts a day, so the audio is cached). Meetings are shared between people, so each is fetched once. `stats` (a
    dict), if given, counts meetings "listed", "without_audio" and "not_fetched", and holds a listing "error"."""
    cache = os.path.join(company, "cache", "fireflies"); os.makedirs(cache, exist_ok=True)
    stats = {} if stats is None else stats
    count = lambda k: stats.__setitem__(k, stats.get(k, 0) + 1)

    def gql(q, v):
        req = urllib.request.Request(FIREFLIES_URL, json.dumps({"query": q, "variables": v}).encode(),
                                     {"Content-Type": "application/json", "Authorization": "Bearer " + key})
        with urllib.request.urlopen(req, timeout=60) as r: d = json.load(r)
        if d.get("errors"): raise RuntimeError(d["errors"][0].get("message"))
        return d["data"]

    seen, who = set(), matcher(people)
    for p in people:
        if not p.get("email") or not needs(p["name"]): continue
        try:
            ts = gql("query($e:[String!],$n:Int){transcripts(participants:$e,limit:$n){id title dateString}}",
                     {"e": [p["email"]], "n": 50})["transcripts"] or []
        except Exception as e:   # the filter's argument has been renamed before: the latest 50, filtered here
            try:
                ts = [t for t in gql("query{transcripts(limit:50){id title dateString participants}}", {})["transcripts"] or []
                      if p["email"].lower() in [x.lower() for x in t.get("participants") or []]]
            except Exception as e2:
                print(f"fireflies: {p['name']}'s meetings not listed ({e}; {e2})"); stats["error"] = str(e2); continue
        stats["listed"] = stats.get("listed", 0) + len(ts)
        got = 0
        for t in ts:
            if got >= per_person: break
            if t["id"] in seen: got += 1; continue
            js, au = os.path.join(cache, t["id"] + ".json"), os.path.join(cache, t["id"] + ".mp3")
            if not os.path.exists(js):
                try:
                    d = gql("query($id:String!){transcript(id:$id){id title audio_url sentences{speaker_name start_time end_time}}}",
                            {"id": t["id"]})["transcript"]
                except Exception as e:
                    print(f"fireflies: {t['id']} not fetched ({e})"); count("not_fetched"); continue
                json.dump(d, open(js, "w"))
            d = json.load(open(js))
            if not d.get("audio_url"): count("without_audio")   # the plan below Pro: counted whoever speaks in it
            if not any(who(s["speaker_name"]) and needs(who(s["speaker_name"])) for s in d.get("sentences") or []): continue
            if d.get("audio_url") and not os.path.exists(au):
                try: download(d["audio_url"], au, audio_hosts)
                except Exception as e:   # the link expired or the network dropped: skip it, fetch again next run
                    print(f"fireflies: {t['id']} audio not downloaded ({e})"); count("not_fetched"); continue
            if not os.path.exists(au) or not d.get("sentences"): continue   # no audio (plan below Pro): not counted
            seen.add(t["id"]); got += 1
            yield (f"fireflies {t['id']} {(t.get('dateString') or '')[:10]} {d.get('title') or ''}".strip(), au,
                   [(s["speaker_name"], s["start_time"], s["end_time"]) for s in d["sentences"]
                    if s.get("start_time") is not None and s.get("end_time") is not None])


def parse_transcript(path):
    """A notetaker's transcript export -> [(speaker, a, b)]. WebVTT/SRT cues with "<v Name>" or "Name: text", or
    JSON: a list (or {"sentences": [...]}) of {speaker_name|speaker, start_time|start, end_time|end} in seconds."""
    if path.endswith(".json"):
        d = json.load(open(path))
        rows = d.get("sentences") or d.get("segments") or d.get("utterances") or [] if isinstance(d, dict) else d
        g = lambda r, *ks: next((r[k] for k in ks if r.get(k) is not None), None)
        return [(g(r, "speaker_name", "speaker", "name"), float(g(r, "start_time", "start")), float(g(r, "end_time", "end")))
                for r in rows if g(r, "start_time", "start") is not None and g(r, "end_time", "end") is not None]
    t = lambda s: sum(float(v) * 60 ** i for i, v in enumerate(reversed(s.replace(",", ".").split(":"))))
    out = []
    for cue in re.split(r"\n\s*\n", open(path, encoding="utf-8-sig").read()):
        m = re.search(r"([\d:.,]+)\s*-->\s*([\d:.,]+)", cue)
        if not m: continue
        body = cue[m.end():].strip()
        v = re.match(r"<v\s+([^>]+)>", body) or re.match(r"([^:\n]{1,60}):\s", body)
        if v: out.append((v.group(1).strip(), t(m.group(1)), t(m.group(2))))
    return out


AUDIO = (".wav", ".mp3", ".m4a", ".mp4", ".flac", ".ogg", ".webm", ".opus", ".aac")


def notetaker(company):
    for tr in sorted(glob.glob(os.path.join(company, "notetaker", "*"))):
        if not tr.endswith((".vtt", ".srt", ".json")): continue
        base = os.path.splitext(tr)[0]
        au = next((base + e for e in AUDIO if os.path.exists(base + e)), None)
        if not au: print(f"notetaker: no audio beside {os.path.basename(tr)}"); continue
        yield f"notetaker {os.path.basename(au)}", au, parse_transcript(tr)


def recordings(company, people):
    """onboard.py's recordings: recordings/<name>.wav (and <name>-<time>.wav for another take), all of it that person
    (Lotus's VAD keeps the speech)."""
    for p in people:
        n = re.sub(r"[^A-Za-z0-9_-]+", "_", p["name"]).strip("_")   # onboard.safe
        for f in sorted(glob.glob(os.path.join(company, "recordings", "*.wav"))):
            if not re.fullmatch(re.escape(n) + r"(-\d{8}-\d{6})?\.wav", os.path.basename(f)): continue
            x = decode(f)
            yield f"onboarding {os.path.basename(f)}", f, [(p["name"], a, b) for a, b in speech(x)]


def speech(x, gap=0.5, vad=None):
    """Stretches of speech in x by Silero VAD (listen.Vad, the live rules, unless `vad` is another with the same
    is_speech over 512-sample frames), joined across pauses under `gap` s."""
    if vad is None:
        import listen
        vad = listen.Vad()
    F, out = getattr(vad, "FRAME", 512), []   # listen.FRAME is 512; Vad classes here carry their own
    for i in range(0, len(x) - F, F):
        if vad.is_speech(x[i:i + F]):
            t = i / SR
            if out and t - out[-1][1] <= gap: out[-1][1] = t + F / SR
            else: out.append([t, t + F / SR])
    return [tuple(c) for c in out]


# ---------------------------------------------------------------- build

def build(company, use=("fireflies", "notetaker", "recordings"), out=OUT, dry=False):
    people = load_people(company)
    names = [p["name"] for p in people]
    who, emb = matcher(people), speaker.Embedder(threads=4)
    rows = collections.defaultdict(list)       # name -> [(source index, {model: emb})]
    check = []                                 # (person index or -1 for an outsider, {model: emb})
    sources = []
    gens = {"fireflies": lambda: fireflies(company, people, needs=lambda n: len(rows[n]) < ENOUGH), "notetaker": lambda: notetaker(company),
            "recordings": lambda: recordings(company, people)}
    for kind in [k for k in ("fireflies", "notetaker", "recordings") if k in use]:
        for desc, audio, labels in gens[kind]():
            by = collections.defaultdict(list)
            for lab, a, b in labels:
                n = who(lab)
                if n: by[n].append((a, b))
            unmatched = sorted({l for l, _, _ in labels if l and not who(l)})
            if not by: print(f"  {desc}: no known speakers ({', '.join(unmatched[:6])})"); continue
            # a person already well covered gets no more call audio; the recordings are on the board, so always count
            by = {n: s for n, s in by.items() if kind == "recordings" or len(rows[n]) < ENOUGH}
            if not by: continue
            x = decode(audio)
            si = len(sources); sources.append(f"{kind}: {desc}")
            got = {}
            for n, segs in by.items():
                ws = spread(windows(x, segs, REC_HOP if kind == "recordings" else WIN), MAX_ROWS)
                if kind != "recordings":   # labelled by someone else: hold some back as the check set
                    check += [(names.index(n), emb(w)) for w in ws[CHECK_EVERY - 1::CHECK_EVERY]]
                    ws = [w for i, w in enumerate(ws) if i % CHECK_EVERY != CHECK_EVERY - 1]
                rows[n] += [(si, emb(w)) for w in ws]; got[n] = len(ws)
            if kind != "recordings":
                out_segs = [(a, b) for l, a, b in labels if l in unmatched and not re.fullmatch(r"speaker\d*|unknown|guest\d*", _key(l))]
                check += [(-1, emb(w)) for w in spread(windows(x, out_segs), CHECK_OUT)]
            print(f"  {desc}: " + ", ".join(f"{n} {k}" for n, k in got.items()) +
                  (f"  (not ours: {', '.join(unmatched[:6])})" if unmatched else ""))

    rows = {n: R for n, R in rows.items() if R}   # matched, but all their sentences short or quiet
    keep = consistent({n: np.array([e["resnet34"] for _, e in R]) for n, R in rows.items()})
    who_, src, E1, E2 = [], [], [], []
    print("\nrows per person (kept of windows):")
    for i, n in enumerate(names):
        R = rows.get(n, [])
        k = keep.get(n, np.zeros(0, bool))
        for (s, e), ok in zip(R, k):
            if ok: who_.append(i); src.append(s); E1.append(e["resnet34"]); E2.append(e["campp"])
        flag = "" if k.sum() >= 40 else "   <- too little: record them with onboard.py" if k.sum() else "   <- NONE: Unknown until recorded"
        print(f"  {n:16s} {int(k.sum()):4d} of {len(R)}{flag}")
    if len(set(who_)) >= 2: separation(np.array(E1), np.array(who_), names)
    if dry or not who_: return
    if os.path.exists(out):
        bak = out.replace(".npz", f".before-{datetime.datetime.now():%Y%m%d-%H%M%S}.npz"); os.replace(out, bak)
        print(f"previous voiceprints kept as {os.path.basename(bak)}")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    np.savez(out, names=np.array(names), who=np.array(who_), kind=np.array(["v1"] * len(who_)), src=np.array(src),
             t=np.full(len(who_), datetime.datetime.now().timestamp()), sources=np.array(sources, dtype=str),
             emb_resnet34=np.array(E1, np.float32), emb_campp=np.array(E2, np.float32),
             check_who=np.array([c for c, _ in check], int).reshape(-1),
             **{f"check_emb_{m}": np.array([e[m] for _, e in check], np.float32) if check else np.zeros((0, 1), np.float32)
                for m in speaker.MODELS})
    print(f"wrote {out}: {len(who_)} rows, {len(set(who_))} people. Restart Lotus to load them.")


def consistent(E):
    """{name: resnet34 embeddings} -> {name: keep mask}: drops a person's windows that don't sound like the rest of
    theirs (a mislabelled sentence, two voices at once), then any closer to someone else's voice than their own
    (Fireflies mixes up people in a room). refresh.py cleans its rebuilds the same way."""
    cent, keep = {}, {}
    for n, X in E.items():
        mu = X.mean(0); mu /= np.linalg.norm(mu); c = X @ mu
        keep[n] = c >= max(0.35, np.median(c) - 0.2)
        m = X[keep[n]].mean(0); cent[n] = m / np.linalg.norm(m)
    if len(cent) >= 2:
        for n, X in E.items():
            keep[n] &= X @ cent[n] > np.max([X @ cent[o] for o in cent if o != n], 0)
    return keep


def separation(E, who, names):
    """How far apart the voices are: each person's mean vs everyone's (lower off-diagonal = easier to tell apart)."""
    ps = sorted(set(who.tolist()))
    C = np.array([E[who == p].mean(0) / np.linalg.norm(E[who == p].mean(0)) for p in ps])
    print("\ncosine between people's mean voices (resnet34; same-person ~1, under ~0.6 is easy to tell apart):")
    for i, p in enumerate(ps):
        print(f"  {names[p]:>14s} " + " ".join(f"{v:5.2f}" for v in C @ C[i]))


def show(path=OUT):
    d = np.load(path, allow_pickle=True)
    names = list(d["names"]) if "names" in d.files else speaker.NAMES
    print(path); print("people:", ", ".join(f"{n} {int((d['who'] == i).sum())}" for i, n in enumerate(names)))
    if "sources" in d.files:
        c = collections.Counter(d["src"].tolist())
        for i, s in enumerate(d["sources"]): print(f"  {c.get(i, 0):4d}  {s}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build"); b.add_argument("company")
    for k in ("fireflies", "notetaker", "recordings"): b.add_argument(f"--no-{k}", action="store_true")
    b.add_argument("--out", default=OUT); b.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("show"); s.add_argument("path", nargs="?", default=OUT)
    a = ap.parse_args()
    if a.cmd == "show": show(a.path)
    else: build(a.company, [k for k in ("fireflies", "notetaker", "recordings") if not getattr(a, "no_" + k)], a.out, a.dry_run)
