"""Onboards a company to Lotus: everyone records a few minutes about the company, which becomes the CLAUDE.md
Lotus's session starts in and Whisper's word list; the same people get voiceprints (voiceprints.py).

    .venv/bin/python onboard.py record COMPANY_DIR             # at the board: one person after another
    .venv/bin/python onboard.py record COMPANY_DIR --file x.m4a --name Priya   # a recording made elsewhere
    .venv/bin/python onboard.py add COMPANY_DIR Priya --full-name "Priya Rao" --email priya@acme.com --role CTO
    .venv/bin/python onboard.py context COMPANY_DIR --company "Acme"   # transcripts -> CLAUDE.md + whisper-words.txt
    .venv/bin/python voiceprints.py build COMPANY_DIR          # Fireflies, other notetakers, then these recordings
    .venv/bin/python onboard.py init | doctor                  # the whole setup (wizard.py), and checking it

COMPANY_DIR becomes the session's working directory: set LOTUS_KB=COMPANY_DIR in lotus.env. In it:
- people.json: everyone Lotus should know by voice and name (name, full_name, email, role, aliases).
- recordings/<name>.wav: each person's onboarding recording (biometric: keep it on the box).
- transcripts/<name>.txt: what Whisper heard in them. notes/*.md|txt: anything else to read (a website's about page).
- CLAUDE.md: the company as Lotus needs it: what it does, the people and their roles, its vocabulary.
- whisper-words.txt: names and terms listen.py gives Whisper (its HINT).
"""
import argparse, asyncio, glob, json, os, re, sys, threading, time, wave
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
SR = 16000
MODEL = "claude-opus-5-5"
WORDS_MAX = 450   # chars (listen.WORDS_MAX). Whisper keeps only the prompt's last ~223 tokens and listen.py adds ~300 chars of the
                  # conversation after the words, so a longer list would push the names out
# What each person talks about. ~30-60 s each: 2-4 minutes in all is plenty for a voiceprint (it needs about a
# minute of speech) and gives the CLAUDE.md each person's own view of the company.
PROMPTS = [
    "Say your name, and what people at work call you. What's your role, and what does your day look like?",
    "What does the company do, and for whom? Explain it the way you would to someone joining tomorrow.",
    "Who do you work with most? Name them: colleagues, and the customers, partners or investors you deal with.",
    "What are you working on right now? Name the projects, products, customers and tools, and any jargon,"
    " acronyms or nicknames a newcomer wouldn't know.",
    "Anything else Lotus should know to be useful to you? What would you ask it for?",
]


# ---------------------------------------------------------------- people.json

def people_path(d): return os.path.join(d, "people.json")


def load_people(d):
    return json.load(open(people_path(d))) if os.path.exists(people_path(d)) else []


def upsert(d, name, **kw):
    ps = load_people(d)
    p = next((p for p in ps if p["name"].lower() == name.lower()), None)
    if not p: p = {"name": name}; ps.append(p)
    p.update({k: v for k, v in kw.items() if v})
    os.makedirs(d, exist_ok=True)
    json.dump(ps, open(people_path(d), "w"), indent=1)
    return p


def safe(name): return re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_")


# ---------------------------------------------------------------- recording

def mic():
    """The board on USB (ch1, the ASR beam: what the live voiceprints hear) if it's plugged in, else the default mic.
    The board on Wi-Fi belongs to Lotus while it runs: record on any mic or phone and pass --file instead (the
    voiceprints worked from Fireflies' call audio, so the mic needn't match)."""
    import sounddevice as sd
    try:
        sd.check_input_settings(device="reSpeaker", channels=6, samplerate=SR, dtype="int16")
        return "reSpeaker", 6, 1
    except Exception:
        return None, 1, 0


def record_one(d, name):
    import sounddevice as sd
    dev, nch, ch = mic()
    print(f"\nRecording {name} on {'the board' if dev else 'this computer'}'s mic. Talk naturally, at your usual spot;"
          " press Enter to go to the next question.")
    chunks, stop = [], threading.Event()
    def cb(x, *_):
        if not stop.is_set(): chunks.append(x[:, ch].copy())
    with sd.InputStream(device=dev, channels=nch, samplerate=SR, dtype="int16", blocksize=1024, callback=cb):
        t0 = time.time()
        for i, q in enumerate(PROMPTS, 1):
            input(f"\n  {i}/{len(PROMPTS)}  {q}\n  (Enter when done) ")
        stop.set()
    x = np.concatenate(chunks) if chunks else np.zeros(0, np.int16)
    secs = len(x) / SR
    lvl = 20 * np.log10(np.sqrt(np.mean(x.astype(float) ** 2)) / 32768 + 1e-9) if len(x) else -120
    if lvl < -50: print(f"  warning: very quiet ({lvl:.0f} dBFS): is the right mic on?")
    return save(d, name, x), secs


def save(d, name, x):
    os.makedirs(os.path.join(d, "recordings"), exist_ok=True)
    p = os.path.join(d, "recordings", safe(name) + ".wav")
    if os.path.exists(p): p = p[:-4] + time.strftime("-%Y%m%d-%H%M%S.wav")   # a second take adds to the first
    with wave.open(p, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(x.astype(np.int16).tobytes())
    return p


def record(a):
    if a.file:
        if not a.name: sys.exit("--file needs --name")
        import voiceprints
        p = upsert(a.dir, a.name, full_name=a.full_name, email=a.email, role=a.role)
        out = save(a.dir, p["name"], voiceprints.decode(os.path.expanduser(a.file)))
        print(f"saved {out}"); return
    print("Everyone at the company takes a turn: a few minutes each about the company and their work.\n"
          "Lotus learns their voice from it and writes what it heard into its notes. Ctrl-C when everyone's done.")
    while True:
        try:
            name = a.name or input("\nWhat should Lotus call you? (first name) ").strip()
            if not name: continue
            # given on the command line (the setup wizard passes them, "" for none): not asked again
            full = a.full_name if a.full_name is not None else input(f"  {name}, your full name: ").strip()
            email = a.email if a.email is not None else input("  work email (finds your meetings in Fireflies): ").strip()
            role = a.role if a.role is not None else input("  role: ").strip()
            name = upsert(a.dir, name, full_name=full, email=email, role=role)["name"]   # as people.json spells it
            p, secs = record_one(a.dir, name)
            print(f"  saved {os.path.relpath(p, a.dir)} ({secs:.0f} s){'  - under a minute: say a bit more next time' if secs < 60 else ''}")
            if a.name: return
        except (KeyboardInterrupt, EOFError):
            print("\ndone. Next: onboard.py context, then voiceprints.py build"); return


# ---------------------------------------------------------------- context

def transcribe(d, people, company):
    import mlx_whisper, listen
    hint = ", ".join([company] + [p.get("full_name") or p["name"] for p in people] + ["Lotus"]) + "."
    os.makedirs(os.path.join(d, "transcripts"), exist_ok=True)
    out = {}
    for f in sorted(glob.glob(os.path.join(d, "recordings", "*.wav"))):
        t = os.path.join(d, "transcripts", os.path.basename(f)[:-4] + ".txt")
        if not os.path.exists(t) or os.path.getmtime(t) < os.path.getmtime(f):
            print("transcribing", os.path.basename(f))
            r = mlx_whisper.transcribe(f, path_or_hf_repo=listen.WHISPER, language="en", initial_prompt=hint,
                                       condition_on_previous_text=False, temperature=0.0)
            open(t, "w").write("\n".join(s["text"].strip() for s in r["segments"] if s["text"].strip()))
        out[os.path.basename(f)[:-4]] = open(t).read()
    return out


ASK = """Below are recordings from everyone at {company}, transcribed by Whisper (expect misheard names and terms; the
people list has the right spellings), plus anything else they gave us. Each person answered: who they are and their
role, what the company does, who they work with, what they're working on, and what they'd want from Lotus.

Lotus is an always-on AI colleague that listens to {company}'s office and helps when it can. Its session starts in a
folder whose CLAUDE.md you are writing, so this file is everything it knows about the company before it hears a word.

Write two things.

1. The CLAUDE.md, in Markdown, for Lotus to read (not for the company):
   - What the company does, for whom, and how it makes money, in a short paragraph.
   - The people: one line each with their name as Lotus hears it, full name, role, what they own and work on.
   - Customers, partners, investors and other outside people or companies they named, with who deals with each.
   - Current projects and priorities.
   - Vocabulary: products, internal names, acronyms and jargon, each with what it means.
   - What they said they'd want from Lotus.
   Only what the recordings say: never invent a fact, and mark anything you inferred. Correct Whisper's spellings
   using the people list and common sense. Plain, concise, no filler.

2. Whisper's word list: the proper nouns and terms a speech recogniser would most likely get wrong in this office,
   most important first: everyone's first name, then the company's name, products, customers and jargon. Only
   words that are unusual or spelled unusually (no "meeting", no "Google").

Reply with the CLAUDE.md, then a line that is exactly ===WORDS===, then the words on one line, comma-separated.

People (people.json):
{people}

{material}"""


async def ask_claude(prompt):
    from claude_agent_sdk import query, ClaudeAgentOptions, AssistantMessage, TextBlock
    text = []
    async for m in query(prompt=prompt, options=ClaudeAgentOptions(model=MODEL, tools=[], max_turns=1,
                                                                    setting_sources=[], system_prompt="")):
        if isinstance(m, AssistantMessage):
            text += [b.text for b in m.content if isinstance(b, TextBlock)]
    return "".join(text)


def word_list(people, company, words):
    """Names first (Whisper drops the start of a long prompt), then the rest, deduplicated, capped at WORDS_MAX."""
    seen, out = set(), []
    for w in [p["name"] for p in people] + [company, "Lotus"] + words:
        w = w.strip().lstrip("-*• ").strip().strip(".")
        if w and w.lower() not in seen and len(", ".join(out + [w])) + 1 <= WORDS_MAX:
            seen.add(w.lower()); out.append(w)
    return ", ".join(out) + "."


def context(a):
    people = load_people(a.dir)
    if not people: sys.exit(f"no people.json in {a.dir}: run onboard.py record (or add) first")
    tx = transcribe(a.dir, people, a.company)
    notes = {os.path.basename(f): open(f).read() for f in sorted(glob.glob(os.path.join(a.dir, "notes", "*")))
             if f.endswith((".md", ".txt"))}
    if not tx and not notes: sys.exit("nothing to read: no recordings/ and no notes/")
    material = "\n\n".join([f"## {n} (recording)\n{t}" for n, t in tx.items()] + [f"## {n} (notes)\n{t}" for n, t in notes.items()])
    reply = asyncio.run(ask_claude(ASK.format(company=a.company, people=json.dumps(people, indent=1), material=material)))
    if "===WORDS===" not in reply: sys.exit("Claude's reply had no word list; nothing written:\n" + reply[:2000])
    md, words = reply.split("===WORDS===", 1)
    md = re.sub(r"^```(?:markdown)?\n|\n```\s*$", "", md.strip()).strip()
    p = os.path.join(a.dir, "CLAUDE.md")
    if os.path.exists(p) and not a.force:
        p = os.path.join(a.dir, "CLAUDE.onboarding.md")
        print(f"CLAUDE.md already exists: wrote {os.path.basename(p)} beside it to merge by hand (--force replaces it)")
    open(p, "w").write(md + "\n")
    w = word_list(people, a.company, re.split(r"[,\n]", words.strip().strip("`")))   # one line or one per line
    open(os.path.join(a.dir, "whisper-words.txt"), "w").write(w + "\n")
    print(f"wrote {p} ({len(md)} chars) and whisper-words.txt:\n  {w}\n"
          f"Point Lotus at it: LOTUS_KB={os.path.abspath(a.dir)} in lotus.env")


if __name__ == "__main__":
    if sys.argv[1:2] and sys.argv[1] in ("init", "doctor"):   # the setup wizard and its checks live in wizard.py
        import wizard; wizard.main(sys.argv[1:]); sys.exit()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record"); r.add_argument("dir"); r.add_argument("--name"); r.add_argument("--file")
    for k in ("full-name", "email", "role"): r.add_argument("--" + k)
    ad = sub.add_parser("add"); ad.add_argument("dir"); ad.add_argument("name")
    for k in ("full-name", "email", "role"): ad.add_argument("--" + k)
    ad.add_argument("--alias", action="append", help="another name a notetaker knows them by (repeatable)")
    c = sub.add_parser("context"); c.add_argument("dir"); c.add_argument("--company", required=True)
    c.add_argument("--force", action="store_true", help="replace an existing CLAUDE.md")
    a = ap.parse_args()
    a.dir = os.path.expanduser(a.dir)
    if a.cmd == "record": record(a)
    elif a.cmd == "add":
        print(upsert(a.dir, a.name, full_name=a.full_name, email=a.email, role=a.role, aliases=a.alias))
    else: context(a)
