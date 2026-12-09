"""Lotus's voice bakeoff: Pocket TTS against hosted voices (tts.py), by ear and by stopwatch (docs/managed.md, Voice).

    .venv/bin/python scripts/voice_bakeoff.py pocket OUT [--voices alba,jean,...]   # every line in each Pocket voice
    .venv/bin/python scripts/voice_bakeoff.py hosted OUT [--env ~/.lotus-voice-test.env]   # every line in each hosted voice
    .venv/bin/python scripts/voice_bakeoff.py latency [--n 20] [--env FILE]        # first audio, from wherever it runs
    .venv/bin/python scripts/voice_bakeoff.py intelligible OUT                     # Whisper round trip of every sample
    .venv/bin/python scripts/voice_bakeoff.py page OUT                             # OUT/blind.html: shuffled, anonymised

Keys come from the environment (or --env, a KEY=value file), never from the command line, and are never printed.
OUT is local (logs/eval/... is ignored by git): the samples and the page are for the people rating them, not for publishing.
"""
import argparse, base64, json, os, random, re, statistics, sys, time, wave

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Ten lines Lotus says, with the made-up team (tests/team.json): an acknowledgement, a long answer, names, numbers and
# money, an email address, a question back.
LINES = [
    "On it.",
    "Sure. Give me a minute to pull the numbers.",
    "Maya, Theo's call with Globex moved to Thursday at 2:30, and Lena is still on the invite.",
    "Here's where the Umbrella deal stands. They signed the order form on Tuesday, but their legal team still wants two "
    "changes to the data clause. Theo sent our redlines this morning, and their counsel said they'd answer by Friday. "
    "If they do, we can start onboarding on the fourteenth.",
    "Q3 revenue came in at $1.42 million, up 18% from last quarter, and we're at 74% of the annual target.",
    "The Globex renewal is due December 19th. It's $48,500 a year, paid quarterly.",
    "I sent the deck to lena@acme.com and copied maya@acme.com.",
    "Do you want me to send it to the whole team, or just to Theo?",
    "Lena, Maya asked whether you'd finished the Globex pricing sheet.",
    "Hmm, I couldn't find that one. Was it the email from last week about the offsite, or a different thread?",
]
# English Pocket voices (pocket_tts.utils.utils.PREDEFINED_VOICES, the non-English ones left out)
POCKET = ["alba", "jean", "anna", "vera", "fantine", "charles", "paul", "eponine", "azelma", "george", "mary", "jane",
          "michael", "eve", "bill_boerst", "peter_yearsley", "stuart_bell", "caro_davy"]
SR = 24000


# The first piece of each line, as listener.sentences cut them on Dec 5: what a reply's first request carries
FIRST_PIECES = ["On it.", "Sure.", "Maya, Theo's call with Globex moved to Thursday at 2:30,", "Here's where the Umbrella deal stands.",
                "Q3 revenue came in at $1.42 million,", "The Globex renewal is due December 19th.",
                "I sent the deck to lena@acme.com and copied maya@acme.com.", "Do you want me to send it to the whole team,",
                "Lena, Maya asked whether you'd finished the Globex pricing sheet.", "Hmm, I couldn't find that one."]


def pieces(line):
    """A line cut as Lotus cuts a reply (listener.sentences), each piece its own request, played back to back."""
    import listener
    return listener.sentences(line)


def say_as(text):
    import team
    for word, spoken in team.SAY_AS.items(): text = re.sub(rf"\b{word}\b", spoken, text)
    return text


def load_env(path):
    if not path: return
    with open(os.path.expanduser(path)) as f:
        for line in f:
            k, _, v = line.strip().partition("=")
            if k and v and not k.startswith("#"): os.environ.setdefault(k, v)


def write_wav(path, audio, sr=SR):
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())


def read_wav(path):
    with wave.open(path) as w: return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768, w.getframerate()


def record(out, name, i, audio, first, total, meta):
    os.makedirs(os.path.join(out, "audio"), exist_ok=True)
    write_wav(os.path.join(out, "audio", f"{name}-{i:02d}.wav"), audio)
    meta.setdefault(name, {})[str(i)] = {"first_s": round(first, 3), "total_s": round(total, 3),
                                         "audio_s": round(len(audio) / SR, 2)}


def save_meta(out, meta):
    path = os.path.join(out, "samples.json")
    old = json.load(open(path)) if os.path.exists(path) else {}
    old.update(meta)
    with open(path, "w") as f: json.dump(old, f, indent=1)


def pocket(args):
    from pocket_tts import TTSModel
    model, meta = TTSModel.load_model(), {}
    for v in args.voices.split(","):
        state = model.get_state_for_audio_prompt(v)
        list(model.generate_audio_stream(state, "Ready."))
        for i, line in enumerate(LINES):
            t0, first, chunks = time.perf_counter(), None, []
            for piece in pieces(line):
                for c in model.generate_audio_stream(state, say_as(piece)):
                    first = first or time.perf_counter() - t0
                    chunks.append(c.numpy().reshape(-1))
            record(args.out, f"pocket-{v}", i, np.concatenate(chunks), first, time.perf_counter() - t0, meta)
        print(v, "done", flush=True)
    save_meta(args.out, meta)


def hosted(args):
    import tts
    load_env(args.env); meta = {}
    for name in args.providers.split(","):
        p = tts.provider(name)
        if not p: print(f"{name}: no key ({tts.PROVIDERS[name].key}), skipped"); continue
        for i, line in enumerate(LINES):
            t0, first, chunks = time.perf_counter(), None, []
            for piece in pieces(line):
                for c in p.stream(say_as(piece), SR):
                    first = first or time.perf_counter() - t0
                    chunks.append(c)
            record(args.out, name, i, np.concatenate(chunks), first, time.perf_counter() - t0, meta)
        print(name, "done", flush=True)
    save_meta(args.out, meta)


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))] if xs else None


def latency(args):
    """First audio, total time and stalls per provider over --n calls, the short lines and the first clause of the long
    one rotating (what Voice.make is handed). A stall: audio arriving slower than it plays, i.e. some chunk lands after
    the audio before it would have finished playing (with 0.2 s of lead, as board.Speaker keeps)."""
    import tts
    load_env(args.env)
    texts = [say_as(t) for t in FIRST_PIECES]
    report = {}
    for name in args.providers.split(","):
        if name == "pocket":
            from pocket_tts import TTSModel
            m = TTSModel.load_model(); st = m.get_state_for_audio_prompt("alba"); list(m.generate_audio_stream(st, "Ready."))
            gen = lambda t: (c.numpy().reshape(-1) for c in m.generate_audio_stream(st, t))
        else:
            p = tts.provider(name)
            if not p: print(f"{name}: no key, skipped"); continue
            # --cold: a new connection each call (TLS handshake included), as after Lotus has been quiet a while
            gen = (lambda t: tts.provider(name).stream(t, SR)) if args.cold else (lambda t, p=p: p.stream(t, SR))
        firsts, totals, fails, stalls, errors = [], [], 0, 0, []
        for k in range(args.n):
            text = texts[k % len(texts)]
            t0, first, played, stalled = time.perf_counter(), None, 0.0, False
            try:
                for c in gen(text):
                    now = time.perf_counter() - t0
                    if first is None: first = now
                    elif now > first + played + 0.2: stalled = True
                    played += len(c) / SR
                if first is None: raise RuntimeError("no audio")
                firsts.append(first); totals.append(time.perf_counter() - t0); stalls += stalled
            except Exception as e:
                fails += 1; errors.append(f"{type(e).__name__}: {str(e)[:120]}")
            time.sleep(args.gap)
        report[name] = {"n": args.n, "first_p50_ms": ms(pct(firsts, .5)), "first_p90_ms": ms(pct(firsts, .9)),
                        "over_first_s": sum(f > tts.FIRST_S for f in firsts),   # each one: Pocket says it, then Pocket for COOL_S
                        "first_max_ms": ms(max(firsts) if firsts else None), "total_p50_ms": ms(pct(totals, .5)),
                        "failures": fails, "stalls": stalls, "errors": errors[:5]}
        print(name, json.dumps(report[name]), flush=True)
    if args.json:
        with open(args.json, "w") as f: json.dump({"where": os.environ.get("FLY_REGION", "local"), "cold": args.cold, "at": time.strftime("%Y-%m-%d %H:%M:%S %Z"), "report": report}, f, indent=1)


def ms(s): return None if s is None else round(s * 1000)


def words(t):
    t = t.lower().replace("@", " at ").replace("$", " dollars ").replace("%", " percent")
    return re.findall(r"[a-z0-9]+", t)


def wer(ref, hyp):
    r, h = words(ref), words(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)] / max(1, len(r))


def intelligible(args):
    """Whisper large-v3-turbo's word error rate on each sample, against the line (names as SAY_AS spells them; numbers
    and emails written out by Whisper count against it either way, so compare voices with each other, not with zero)."""
    import mlx_whisper
    meta = json.load(open(os.path.join(args.out, "samples.json")))
    for name, lines in meta.items():
        for i, m in lines.items():
            audio, sr = read_wav(os.path.join(args.out, "audio", f"{name}-{int(i):02d}.wav"))
            a16 = audio[::max(1, sr // 16000)] if sr % 16000 == 0 else np.interp(np.arange(0, len(audio), sr / 16000), np.arange(len(audio)), audio).astype(np.float32)
            text = mlx_whisper.transcribe(a16, path_or_hf_repo="mlx-community/whisper-large-v3-turbo", language="en")["text"].strip()
            m["heard"], m["wer"] = text, round(wer(say_as(LINES[int(i)]), text), 3)
        print(name, round(statistics.mean(m["wer"] for m in lines.values()), 3), flush=True)
    with open(os.path.join(args.out, "samples.json"), "w") as f: json.dump(meta, f, indent=1)


PAGE = """<!doctype html><meta charset=utf-8><title>Lotus voice blind test</title>
<style>body{font:15px system-ui;max-width:860px;margin:2em auto;padding:0 1em;color:#222}h1{font-size:20px}
.line{border-top:1px solid #ddd;padding:1em 0}.q{color:#555;margin:.3em 0 .6em}.row{display:flex;align-items:center;gap:.8em;margin:.3em 0}
.row b{width:5.5em}audio{height:32px}.stars button{border:1px solid #bbb;background:#fff;border-radius:4px;width:2em;cursor:pointer}
.stars button.on{background:#335;color:#fff}.who{color:#a40;font-weight:600;display:none}.revealed .who{display:inline}
#who{margin:1em 0}table{border-collapse:collapse;margin-top:1em}td,th{border:1px solid #ccc;padding:.3em .6em;text-align:right}
td:first-child{text-align:left}</style>
<h1>Lotus voice blind test</h1>
<p>Each line is said by every voice, in a shuffled order with a made-up letter. Rate how <b>human and pleasant</b> each sounds,
1 (robotic or wrong) to 5 (a person). Wrong words, odd numbers or names count against it. Ratings stay in this browser; press
Reveal when done, then Download to save them.</p>
<div id=who>Rater: <input id=rater placeholder="your name"></div>
<div id=lines></div>
<p><button id=reveal>Reveal</button> <button id=dl>Download ratings</button></p>
<div id=result></div>
<script>
const LINES = __LINES__, ITEMS = __ITEMS__;
const key = () => 'lotus-voice-' + (document.getElementById('rater').value || 'anon');
let ratings = {};
const load = () => { ratings = JSON.parse(localStorage.getItem(key()) || '{}'); draw(); };
document.getElementById('rater').onchange = load;
function draw() {
  const box = document.getElementById('lines'); box.innerHTML = '';
  LINES.forEach((line, i) => {
    const d = document.createElement('div'); d.className = 'line';
    d.innerHTML = `<div><b>Line ${i + 1}</b></div><div class=q>${line}</div>`;
    ITEMS.filter(x => x.line === i).forEach(x => {
      const r = document.createElement('div'); r.className = 'row';
      r.innerHTML = `<b>Voice ${x.letter}</b><audio controls preload=none src="${x.src}"></audio><span class=stars></span><span class=who>${atob(x.who)}</span>`;
      for (let s = 1; s <= 5; s++) {
        const b = document.createElement('button'); b.textContent = s;
        if (ratings[x.src] === s) b.className = 'on';
        b.onclick = () => { ratings[x.src] = s; localStorage.setItem(key(), JSON.stringify(ratings)); draw(); };
        r.querySelector('.stars').appendChild(b);
      }
      d.appendChild(r);
    });
    box.appendChild(d);
  });
}
document.getElementById('reveal').onclick = () => {
  document.body.classList.add('revealed');
  const by = {};
  ITEMS.forEach(x => { if (ratings[x.src]) (by[atob(x.who)] = by[atob(x.who)] || []).push(ratings[x.src]); });
  const rows = Object.entries(by).map(([w, rs]) => [w, rs.reduce((a, b) => a + b, 0) / rs.length, rs.length]).sort((a, b) => b[1] - a[1]);
  document.getElementById('result').innerHTML = '<table><tr><th>Voice</th><th>Mean</th><th>Rated</th></tr>' +
    rows.map(([w, m, n]) => `<tr><td>${w}</td><td>${m.toFixed(2)}</td><td>${n}</td></tr>`).join('') + '</table>';
};
document.getElementById('dl').onclick = () => {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([JSON.stringify({rater: document.getElementById('rater').value, ratings, items: ITEMS}, null, 1)], {type: 'application/json'}));
  a.download = `voice-ratings-${document.getElementById('rater').value || 'anon'}.json`; a.click();
};
load();
</script>
"""


def page(args):
    meta = json.load(open(os.path.join(args.out, "samples.json")))
    names = [n for n in meta if not args.only or n in args.only.split(",")]
    rng = random.Random(args.seed)
    letters = dict(zip(rng.sample(names, len(names)), "ABCDEFGHIJKLMNOPQRSTUVWXYZ"))   # one letter per voice, all lines
    # the page plays copies with names that give nothing away, each at the same loudness (RMS -20 dBFS): louder
    # sounds better, and that isn't what's being rated
    blind = os.path.join(args.out, "blind"); os.makedirs(blind, exist_ok=True)
    items = []
    for i in range(len(LINES)):
        row = []
        for n in names:
            if str(i) not in meta[n]: continue
            audio, sr = read_wav(os.path.join(args.out, "audio", f"{n}-{i:02d}.wav"))
            audio = audio * (0.1 / max(1e-6, float(np.sqrt(np.mean(audio ** 2)))))
            src = f"blind/{rng.getrandbits(48):012x}.wav"
            write_wav(os.path.join(args.out, src), audio, sr)
            row.append({"line": i, "src": src, "who": base64.b64encode(n.encode()).decode()})   # not readable at a glance
        rng.shuffle(row)   # a different order on every line
        for x in row: x["letter"] = letters[base64.b64decode(x["who"]).decode()]
        items += row
    html = PAGE.replace("__LINES__", json.dumps(LINES)).replace("__ITEMS__", json.dumps(items))
    with open(os.path.join(args.out, "blind.html"), "w") as f: f.write(html)
    print(os.path.join(args.out, "blind.html"), len(names), "voices")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("pocket"); s.add_argument("out"); s.add_argument("--voices", default="alba")
    s = sub.add_parser("hosted"); s.add_argument("out"); s.add_argument("--env"); s.add_argument("--providers", default="fish,elevenlabs,cartesia")
    s = sub.add_parser("latency"); s.add_argument("--n", type=int, default=20); s.add_argument("--env"); s.add_argument("--gap", type=float, default=0.5)
    s.add_argument("--providers", default="pocket,fish,elevenlabs,cartesia"); s.add_argument("--json")
    s.add_argument("--cold", action="store_true", help="a new connection for every call")
    s = sub.add_parser("intelligible"); s.add_argument("out")
    s = sub.add_parser("page"); s.add_argument("out"); s.add_argument("--only"); s.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    {"pocket": pocket, "hosted": hosted, "latency": latency, "intelligible": intelligible, "page": page}[args.cmd](args)


if __name__ == "__main__":
    main()
