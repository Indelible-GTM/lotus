"""Keeps improving a company's voiceprints from its own board audio. v1 is the onboarding build (voiceprints.py, from
the company's Fireflies); every run adds the board lines the current voiceprints name with high confidence and, now
and then, rebuilds: v2, v3... Runs on the company's machine, hourly. It never reads audio (none is kept): listen.py
saves the voice vectors of each line it names (speaker.save_vector, spk/line-vectors/), and this reads those and
deletes them; they keep across a sleeping machine (VECTOR_KEEP_H):

    .venv/bin/python refresh.py            # collect new confident lines, rebuild when there's enough new
    .venv/bin/python refresh.py --rebuild  # rebuild now
    .venv/bin/python refresh.py --status   # what's in the pool and which version is live

Files, in the company's spk/ ($LOTUS_HOME/company/spk; without LOTUS_HOME, the repo's spk/):
- voiceprints-v1.npz: the onboarding build, written by the portal's sync (machine/agent.py); refresh never writes it.
  When it changes, it goes live at once and refresh starts again from it. Carries a check set: windows of each partner and of outsiders that Fireflies labelled and the build held back
  (voiceprints.CHECK_EVERY).
- pool.npz: confident board lines' embeddings (whose by name, when, how confident), newest POOL_MAX per person.
- voiceprints.npz: what speaker.py reads (it reloads within a minute of a change). v1 until the first rebuild passes.
- refresh.json: where collecting got to, the live version and its check numbers.

Guards against a wrong name feeding on itself:
- Only lines far above the naming bar join the pool (STRICT, with SPREAD_W: e.g. a 0.6 top score that stands 0.5
  above the next two), of 2 s or more, re-scored from their saved vectors by the voiceprints live at the time, and
  only if those name the same person listen.py did.
- A rebuild is v1 plus the pool, never the last rebuild plus the pool, and each person's pool rows are capped at CAP
  times their v1 rows: v1 always anchors who a person is.
- A person's pool is left out if its average voice has drifted from their v1 voice (DRIFT): someone else's lines.
- A rebuild goes live only if, on v1's check set, it names at least as many right (less TOLERANCE) and no more wrong
  than the voiceprints live now. Otherwise the live set stays and refresh.json says why. Its limit: the check set comes
  from the meetings v1 was built from, so it catches a rebuild that gets worse on them but can't show a gain on the
  board; only labelled board audio could, which a company's machine doesn't have.

Measured 2026-11-14 (README): run on two days of one office's board audio (Oct 31, Nov 2; 920 lines), it added 64 windows
(26 and 38 for two partners) and one partner's 63 labelled clips stayed at 36 right / 2 wrong, v1 and v2 alike. A larger simulation
(579 board lines, bars 0.85-1.15, three rounds) moved them 33-37 right: no gain on this little audio, and the strict bar
is the one that didn't lose. What's known to help is board audio rightly labelled: the board-built voiceprints beat
Fireflies-only by ~4% of 700 labelled lines. This collects it as the company talks; the check set stops a bad rebuild.
"""
import argparse, base64, contextlib, datetime, fcntl, glob, json, os, shutil, sys
import numpy as np
import speaker, voiceprints

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.environ.get("LOTUS_HOME")
SPK = speaker.SPK   # $LOTUS_HOME/company/spk on a company's machine
VECTORS = speaker.VECTORS   # listen.py's saved vectors of named lines (speaker.save_vector): no audio is kept
V1, LIVE, POOL, STATE = (os.path.join(SPK, f) for f in ("voiceprints-v1.npz", "voiceprints.npz", "pool.npz", "refresh.json"))
SR, M = speaker.SR, list(speaker.MODELS)
STRICT = 1.40        # a pool line's top + SPREAD_W * spread (naming needs 0.77 and a top of 0.34). Re-set for centroid scoring 2026-12-03
                     # (1.15 with top-20): ~18% of 1,199 labelled lines clear it, none wrongly named; rooms under three
                     # 2-3 wrong of ~1,300 (top-20 at 1.15: 8-144)
MIN_S = 2.0          # seconds of speech a pool line needs
POOL_MAX = 3000      # embeddings kept per person, newest first (a few hours of a person's talk)
CAP = 1.0            # pool rows enrolled per person: at most this times their v1 rows, so v1 always outweighs the board
DRIFT = 0.5          # a person's pool joins only if its mean voice is this close (cosine, resnet34) to their v1 voice
TOLERANCE = 0.01     # a rebuild may name up to 1% fewer of the check set right (no more wrong) and still go live
EVERY_H, EVERY_ROWS = 24, 100   # rebuild after a day, or sooner once someone has this many new pool rows


def load(path):
    """An npz's arrays, without pickle: a field only pickle can read (an older file's `sources`) is skipped."""
    if not os.path.exists(path): return None
    out = {}
    with np.load(path, allow_pickle=False) as d:
        for k in d.files:
            try: out[k] = d[k]
            except ValueError: pass
    return out


def save(path, **arrays):
    tmp = path[:-4] + ".tmp.npz"; np.savez(tmp, **arrays); os.replace(tmp, path)


def state():
    try: return json.load(open(STATE))
    except (OSError, ValueError): return {}


def names_of(d):
    return [str(n) for n in d["names"]] if "names" in d else speaker.NAMES   # as speaker.py reads an older file


def rows_of(d, names):
    """{model: [rows of each of `names`]}, matched by name, so a file with another people list compares fairly."""
    own = names_of(d)
    return {m: [d["emb_" + m][(d["who"] == own.index(n)) & ~np.isnan(d["emb_" + m][:, 0])] if n in own
                else np.zeros((0, d["emb_" + m].shape[1]), np.float32) for n in names] for m in M}


def decide(cent, E, dur=3.0):
    """speaker.SpeakerID's rule over arrays: (person index or -1, value) for each row of E ({model: (n, d)}), against
    speaker.centroids(rows) (computed once by the caller, not per line)."""
    have = [p for p in range(len(cent[M[0]])) if all(cent[m][p] is not None for m in M)]
    if not have: return np.full(len(E[M[0]]), -1), np.zeros(len(E[M[0]]))
    sc = np.mean([np.stack([E[m] @ cent[m][p] for p in have], 1) for m in M], 0)
    o = np.sort(sc, 1)[:, ::-1]; top = o[:, 0]; best = np.array(have)[sc.argmax(1)]
    if len(have) >= 3:
        val = top + speaker.SPREAD_W * (top - o[:, 1:3].mean(1)); named = (val >= speaker.BAR) & (top >= speaker.TOP_FLOOR)
    else:   # under three people: the old rule (speaker.BANDS), and a value only meant for the pool's bar
        lead = top - o[:, 1] if len(have) > 1 else top
        _, need_top, need_lead = [b for b in speaker.BANDS if min(dur, speaker.KEEP_S) >= b[0]][-1]
        named = (top >= need_top) & (lead >= need_lead); val = top + speaker.SPREAD_W * lead
    return np.where(named, best, -1), val


def check(rows, d1):
    """(named right, named wrong) on v1's check set: partners' held-back windows and outsiders' (who -1)."""
    if "check_who" not in d1 or not len(d1["check_who"]): return None
    return scored(rows, d1["check_who"], {m: d1["check_emb_" + m] for m in M})


def scored(rows, truth, E):
    """(named right, named wrong) of the rows E ({model: (n, d)}) whose speakers are `truth` (person index, -1 for an
    outsider), by the people's `rows` ({model: [rows of each]})."""
    who, _ = decide(speaker.centroids(rows), E)
    return int(((who >= 0) & (who == truth)).sum()), int(((who >= 0) & (who != truth)).sum())


def worse(old, new):
    """Whether a rebuild's check numbers (right, wrong) are worse than the live set's: more wrong, or fewer right beyond
    TOLERANCE. Such a rebuild never goes live."""
    return new[1] > old[1] or new[0] < old[0] - max(1, TOLERANCE * old[0])


def pool_rows(base, add, v1cent, p):
    """One person's pool rows that may join their rebuild: `base` ({model: their v1 rows}), `add` ({model: pool rows,
    newest first}), `v1cent` (speaker.centroids over everyone's v1, person p among them). Capped at CAP times their v1
    rows; only rows v1 itself names this person (rows collected by an older, wrong set drop out); none if their mean
    voice has drifted from v1's (DRIFT). Returns (rows {model}, report, the indices into `add` of the rows kept)."""
    idx = np.arange(min(len(add[M[0]]), int(CAP * len(base[M[0]]))))
    if not len(idx): return {m: add[m][:0] for m in M}, f"v1 {len(base[M[0]])} + board 0", idx
    agree = decide(v1cent, {m: add[m][idx] for m in M})[0] == p
    idx = idx[agree]; out = {m: add[m][idx] for m in M}
    if not len(idx): return out, f"v1 {len(base[M[0]])} + board 0 ({int((~agree).sum())} rows v1 didn't agree with)", idx
    c = lambda X: X.mean(0) / np.linalg.norm(X.mean(0))
    drift = float(c(out["resnet34"]) @ c(base["resnet34"]))
    if drift < DRIFT: return {m: add[m][:0] for m in M}, f"pool left out: its voice is {drift:.2f} from v1's", idx[:0]
    return out, (f"v1 {len(base[M[0]])} + board {len(idx)} (its voice {drift:.2f} from v1's; "
                 f"{int((~agree).sum())} rows v1 didn't agree with)"), idx


# ---------------------------------------------------------------- collect

def vector_files():
    """[(YYYYMMDD, path)] of listen.py's line-vectors files (speaker.save_vector), oldest first."""
    out = []
    for f in glob.glob(os.path.join(VECTORS, "*.jsonl")):
        d = os.path.basename(f)[:-6]
        if len(d) == 8 and d.isdigit(): out.append((d, f))
    return sorted(out)


def collect(st, now=None):
    """The pool takes the saved vectors of lines the live voiceprints still name with high confidence. The audio isn't
    kept (listen.py), so one row per line: identify's vectors of its first KEEP_S, where this used to re-read the audio
    and add a row per window. STRICT and EVERY_ROWS were set on windows; on per-line rows they are unmeasured. Files read
    are deleted (today's stays, for lines still coming); any past VECTOR_KEEP_H go whatever happened."""
    now = now or datetime.datetime.now()
    live = load(LIVE)
    files = vector_files()
    if live is None:
        print("no live voiceprints yet"); prune_vectors(files, None, now); return 0
    names, ids = names_of(live), [str(p) for p in live["person_ids"]] if "person_ids" in live else None
    if ids: names = [n for n, _ in speaker.labelled(list(zip(names, ids)), speaker.guest_ids(live))]   # a paired machine's, by person id
    keys = ids or names; cent = speaker.centroids(rows_of({**live, "names": np.array(keys)}, keys))
    since = datetime.datetime.fromisoformat(st["collected_through"]) if st.get("collected_through") else \
            now - datetime.timedelta(hours=speaker.VECTOR_KEEP_H)
    dims = {m: live["emb_" + m].shape[1] for m in M}
    pool = load(POOL) or {"name": np.zeros(0, "<U64"), "t": np.zeros(0), "val": np.zeros(0), **{"emb_" + m: np.zeros((0, dims[m]), np.float32) for m in M}}
    add, last = {k: [] for k in ("name", "t", "val", *("emb_" + m for m in M))}, since
    for d, f in files:
        if d < f"{since:%Y%m%d}": continue
        for l in speaker.read_vectors(f):
            t = datetime.datetime.fromisoformat(l["t"])
            if t <= since or speaker.voice_key(l) not in keys or (l.get("dur") or 0) < MIN_S: continue
            if any(len(l["emb"][m]) != dims[m] for m in M): continue
            last = max(last, t)
            who, val = decide(cent, {m: l["emb"][m][None] for m in M}, l["dur"])
            if who[0] < 0 or val[0] < STRICT or keys[who[0]] != speaker.voice_key(l): continue
            add["name"].append(names[who[0]]); add["t"].append(t.timestamp()); add["val"].append(float(val[0]))
            for m in M: add["emb_" + m].append(l["emb"][m])
    n = len(add["name"])
    if n:
        pool = {k: np.concatenate([pool[k], np.array(v, None if k == "name" else pool[k].dtype).reshape(-1, *pool[k].shape[1:])]) for k, v in add.items()}
        keep = np.zeros(len(pool["name"]), bool)                    # newest POOL_MAX per person
        for p in set(pool["name"].tolist()):
            idx = np.where(pool["name"] == p)[0]; keep[idx[np.argsort(-pool["t"][idx])][:POOL_MAX]] = True
        save(POOL, **{k: v[keep] for k, v in pool.items()})
    st["collected_through"] = last.isoformat(timespec="seconds")
    st["new_rows"] = {**st.get("new_rows", {}), **{p: st.get("new_rows", {}).get(p, 0) + add["name"].count(p) for p in set(add["name"])}}
    st.pop("lines_without_recording", None)
    prune_vectors(files, last, now)
    print(f"collected {n} lines' vectors since {since:%Y-%m-%d %H:%M}: " +
          ", ".join(f"{p} {add['name'].count(p)}" for p in sorted(set(add["name"]))))
    return n


def prune_vectors(files, through, now):
    """Deletes line-vectors days already read (before `through`'s day; today's isn't over) and any past VECTOR_KEEP_H."""
    old = now - datetime.timedelta(hours=speaker.VECTOR_KEEP_H)
    for d, f in files:
        day = datetime.datetime.strptime(d, "%Y%m%d")
        if (through and d < f"{through:%Y%m%d}") or day + datetime.timedelta(days=1) < old:
            with contextlib.suppress(OSError): os.remove(f)


def purge(names):
    """Drops pool rows of anyone not in `names` (the live people): a voiceprint deleted in Lotus ID or a person removed
    must not live on in the pool."""
    pool = load(POOL)
    if pool is None or not len(pool["name"]): return 0
    keep = np.isin(pool["name"], list(names))
    if keep.all(): return 0
    save(POOL, **{k: v[keep] for k, v in pool.items()})
    print(f"pool: dropped {int((~keep).sum())} rows of people no longer here")
    return int((~keep).sum())


# ---------------------------------------------------------------- a hosted Lotus: its owner's lines to Lotus ID
# A hosted Lotus has no v1 here: Lotus ID holds its person's voiceprint and rebuilds it with the guards below
# (lotusid/learn.py). So the machine only collects: the vectors of its owner's lines (speaker.save_vector keeps nobody
# else's), re-scored by the voiceprints live now, which hold their teammates and any room guests too, and sent only if
# they clear STRICT. Never audio. Every file read is deleted, sent or not, unless Lotus ID couldn't be reached.
SEND_MAX = 500   # lines a request


def send_lines(post, now=None):
    """post(body) -> HTTP status, 0 when Lotus ID wasn't reached. Returns how many lines went."""
    now = now or datetime.datetime.now()
    me = speaker.owner()
    # each day's file is moved aside first: listen.py appends from another process, and starts a new file after this
    for _, f in vector_files():   # a name of its own: one kept from a failed try may be waiting under the day's name
        with contextlib.suppress(OSError): os.replace(f, f"{f}.{now:%H%M%S%f}.sending")
    files = sorted(glob.glob(os.path.join(VECTORS, "*.jsonl.*.sending")))
    old = now - datetime.timedelta(hours=speaker.VECTOR_KEEP_H)
    live = load(LIVE)
    lines = []
    ids = [str(p) for p in live["person_ids"]] if live is not None and "person_ids" in live else []
    if me and me in ids:
        cent = speaker.centroids(rows_of({**live, "names": live["person_ids"]}, ids))   # each person's rows by their id: names repeat
        dims = {m: live["emb_" + m].shape[1] for m in M}
        for f in files:
            for l in speaker.read_vectors(f):
                if (l.get("pid") or me) != me or (l.get("dur") or 0) < MIN_S or any(len(l["emb"][m]) != dims[m] for m in M): continue
                with contextlib.suppress(ValueError):
                    if datetime.datetime.fromisoformat(l["t"]) < old: continue
                who, val = decide(cent, {m: l["emb"][m][None] for m in M}, l["dur"])
                if who[0] != ids.index(me) or val[0] < STRICT: continue
                lines.append({"t": l["t"], "dur": l["dur"],
                              "emb": {m: base64.b64encode(np.asarray(l["emb"][m], "<f4").tobytes()).decode() for m in M}})
    sent = 0
    for i in range(0, len(lines), SEND_MAX):
        status = post({"lines": lines[i:i + SEND_MAX]})
        if status == 0 or status >= 500:   # Lotus ID away: the files stay for the next run (VECTOR_KEEP_H at most)
            for f in files:
                with contextlib.suppress(OSError):
                    if os.path.getmtime(f) < old.timestamp(): os.remove(f)
            print(f"line vectors: Lotus ID didn't take them ({status}); {sent} sent, the rest kept for the next try")
            return sent
        if status < 300: sent += len(lines[i:i + SEND_MAX])
    for f in files:
        with contextlib.suppress(OSError): os.remove(f)
    if lines: print(f"line vectors: {sent} of the owner's lines sent to Lotus ID")
    return sent


# ---------------------------------------------------------------- rebuild

def rebuild(st, force=False):
    d1, pool = load(V1), load(POOL)
    if d1 is None: print("no voiceprints-v1.npz: nothing to build on"); return False
    names = names_of(d1); live = load(LIVE) or d1
    if pool is None or not len(pool["name"]): print("pool empty: nothing to add"); return False
    E, src, kind, report, v1cent = {m: [] for m in M}, [], [], {}, speaker.centroids(rows_of(d1, names))
    for p, n in enumerate(names):
        base = {m: d1["emb_" + m][d1["who"] == p] for m in M}
        # by name, so a changed people list (someone added in the portal) can't hand one person's lines to another
        idx = np.where(pool["name"] == n)[0]; idx = idx[np.argsort(-pool["t"][idx])]
        add, report[n], _ = pool_rows(base, {m: pool["emb_" + m][idx] for m in M}, v1cent, p)
        for m in M: E[m].append(np.concatenate([base[m], add[m]]))
        src.append(np.r_[np.zeros(len(base[M[0]]), int), np.ones(len(add[M[0]]), int)])
    keep = voiceprints.consistent({n: E["resnet34"][p] for p, n in enumerate(names) if len(E["resnet34"][p])})
    who, out, kinds = [], {m: [] for m in M}, []
    for p, n in enumerate(names):
        k = keep.get(n, np.zeros(0, bool))
        who += [p] * int(k.sum()); kinds += ["board" if s else "v1" for s in src[p][k]]
        for m in M: out[m].append(E[m][p][k])
    out = {m: np.concatenate(out[m]) for m in M}; who = np.array(who)
    cand = {m: [out[m][who == p] for p in range(len(names))] for m in M}
    old, new = check(rows_of(live, names), d1), check(cand, d1)
    st["last_check"] = {"live": old, "candidate": new, "people": report, "at": datetime.datetime.now().isoformat(timespec="seconds")}
    print("rebuild: " + "; ".join(f"{n}: {r}" for n, r in report.items()))
    if old and new:
        print(f"check set (right/wrong): live {old[0]}/{old[1]}, rebuilt {new[0]}/{new[1]}")
        if worse(old, new):
            print("not swapped in: it did worse on the check set"); return False
    elif not force:
        print("not swapped in: v1 has no check set to compare on (rebuild v1 with voiceprints.py, or --rebuild --force)"); return False
    version = int(st.get("version", 1)) + 1
    if os.path.exists(LIVE): shutil.copyfile(LIVE, LIVE[:-4] + ".prev.npz")   # LIVE is never missing: the sync re-fetches a missing file
    save(LIVE, names=np.array(names), who=who, kind=np.array(kinds), version=np.array(version),
         emb_resnet34=out["resnet34"].astype(np.float32), emb_campp=out["campp"].astype(np.float32),
         **{k: d1[k] for k in d1 if k.startswith("check_")})
    st.update(version=version, rebuilt_at=datetime.datetime.now().isoformat(timespec="seconds"), new_rows={}, live_stamp=stamp(LIVE))
    print(f"v{version} live: {len(who)} rows ({kinds.count('board')} from the board)")
    return True


def stamp(path):
    return f"{os.path.getmtime(path):.3f}-{os.path.getsize(path)}" if os.path.exists(path) else ""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rebuild", action="store_true"); ap.add_argument("--force", action="store_true"); ap.add_argument("--status", action="store_true")
    a = ap.parse_args(); os.makedirs(SPK, exist_ok=True)
    lock = open(os.path.join(SPK, ".refresh.lock"), "w")
    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)   # one run at a time: a second would lose the first's pool rows
    except BlockingIOError: print("another refresh is running"); return
    st = state()
    if a.status:
        pool = load(POOL)
        print(json.dumps({**st, "pool_rows": {n: int((pool["name"] == n).sum()) for n in set(pool["name"].tolist())} if pool else {}}, indent=1)); return
    # voiceprints-v1.npz is the agent's (machine/agent.py syncs the portal's v1 there); refresh only reads it. A new one
    # goes live at once and refresh starts again from it; the pool stays and rejoins at the next rebuild.
    if os.path.exists(V1) and (stamp(V1) != st.get("v1_stamp") or not os.path.exists(LIVE)):
        save(LIVE, **load(V1)); print("v1 live (voiceprints-v1.npz)")
        st.update(version=1, new_rows={}, v1_stamp=stamp(V1), live_stamp=stamp(LIVE), rebuild_due=os.path.exists(POOL))
    elif os.path.exists(LIVE) and stamp(LIVE) != st.get("live_stamp"):
        st["live_stamp"] = stamp(LIVE); print("voiceprints.npz was replaced: kept as the live set")
    if (cur := load(LIVE) or load(V1)) is not None: purge(names_of(cur))
    collect(st)
    due = a.rebuild or st.pop("rebuild_due", False) or max(st.get("new_rows", {}).values(), default=0) >= EVERY_ROWS or \
          (st.get("new_rows") and (not st.get("rebuilt_at") or datetime.datetime.now() - datetime.datetime.fromisoformat(st["rebuilt_at"]) >= datetime.timedelta(hours=EVERY_H)))
    if due: rebuild(st, a.force)
    with open(STATE + ".tmp", "w") as f: json.dump(st, f, indent=1)
    os.replace(STATE + ".tmp", STATE)   # a kill mid-write can't lose where collecting got to


if __name__ == "__main__":
    main()
