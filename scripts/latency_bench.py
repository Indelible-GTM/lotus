"""Lotus's latency bench: asks recorded in a real room, played through Lotus's real pipeline at real-time pace, timed
from the end of the asker's speech to Lotus's first audio, stage by stage.

    doppler run ... -- .venv/bin/python scripts/latency_bench.py FIXTURE [--set direct|contrast|all] [--runs 1]
        [--clips ID,ID] [--order fixture|shuffle --seed N] [--stt deepgram] [--alias OLDNAME] [--out runs.jsonl]

FIXTURE is a folder with clips.json and clips/<id>.wav (2 channels, 16 kHz int16: ch0 what the VAD and transcription
read, ch1 the voiceprints' lane). Each clip in clips.json has an `id`, a `set`, and `end_s`: where the asker's speech
ends in the clip, found by the fixture's own builder, not by the code under test. That is the zero point.

What runs is Lotus as a hosted machine runs it (LOTUS_BOARD=wifi): listen.Listener (Silero VAD, voiceprints, the
LOTUS_STT providers), listener.Room (the gate, turn-taking, the wake rules), the brain (claude_brain: one `claude -p` on
this machine's own sign-in) and the Pocket TTS voice. Only the board is fake: its speaker plays nothing, in real time.

Nothing Lotus does leaves the bench:
- It runs from a throwaway root of links to this repo's files, with logs/, data/ and the team folder new and spk/
  copied (voiceprints.npz, models/), so every path Lotus derives from its own location lands there. Each run's brain
  session is new.
- No worker starts: delegate, stop_worker, teammate_task, use_app, connect_app, add_person and save_routine answer without doing
  anything, wrap-ups aren't stored and calls aren't watched. Behind those, a worker, a teammate's Mac, the transcript
  store, Slack, Recall and the calendar raise if reached, and are counted.
- Keys for Recall, the transcript store, Slack, the calendar and Lotus ID, and any Claude key or token, are dropped from
  the environment before Lotus is imported.
- The brain's first turn must show only Lotus's own tools and MCP server, or the bench stops before measuring.

A clip is fed in 32 ms frames, each when its last sample would have arrived live, and zero is when the frame ending at
end_s has been fed. Audio keeps coming (the clip, then its last second over and over) until Lotus's turn is
over and its reply has played. Then the conversation is closed (Lotus wraps it up, as it does live) and the room is
reset, so the next clip is a fresh ask. A warm-up clip runs before each run and isn't counted.
"""
import argparse, collections, datetime, json, os, random, re, shutil, subprocess, sys, tempfile, time, traceback, wave
import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SR, FRAME = 16000, 512
STEP = FRAME / SR
SETTLE_S = 90            # the most a turn, or the wrap-up after it, is waited for
LOCAL = {"logs", "spk", "data", "recordings", "audio", "improve", "transcripts", "lotus.env", "jarvis.env", ".git",
         ".venv", ".claude", "__pycache__"}   # the root gets its own of these; everything else links to the repo
# Keys of services that act outside the bench, and anything that would sign `claude` in as someone else or route it
# elsewhere (the person's own sign-in on this machine is what a hosted Lotus has)
DROP = re.compile(r"^(RECALL_.*|TRANSCRIPTS_SUPABASE_.*|FIREFLIES_.*|.*SLACK.*|GOOGLE_APPLICATION_CREDENTIALS|LOTUS_BOARD_KEY|"
                  r"LOTUS_CALLS|LOTUS_CALL_KEY|LOTUS_ID_URL|LOTUS_HOME|LOTUS_IMPROVE_KEY|LOTUS_KEEP_AUDIO|PUBLIC_API_BASE_URL|"
                  r"FLY_APP_NAME|ANTHROPIC_.*|CLAUDECODE|CLAUDE_(?!CONFIG_DIR$).*)$")
STAGES = ("hang", "stt_start", "stt_done", "lines", "handed", "gate_start", "gate_done", "sent", "first_event",
          "first_block", "first_delta", "say", "tts_make", "clear_start", "clear_end", "tts_chunk", "audio", "turn_end")


def alias_rx(name):
    """Words heard as an old name: its first three letters and its last, what's between optional, vowels free, any
    ending ("jarvis": Jarvis, Jervis, JARvis, Jars, Jarvisito)."""
    v = lambda s: "".join("[aeiouy]" if c in "aeiouy" else re.escape(c) for c in s)
    n = name.lower()
    return re.compile(rf"\b{v(n[:3])}(?:{v(n[3:-1])})?{v(n[-1])}\w*", re.I)


def spk_source(given):
    """The voiceprints to copy: --spk, else spk/ beside the code, else the main checkout's when this is a worktree."""
    if given: return given
    if os.path.exists(os.path.join(REPO, "spk", "voiceprints.npz")): return os.path.join(REPO, "spk")
    common = subprocess.run(["git", "-C", REPO, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True).stdout.strip()
    main = os.path.join(os.path.dirname(common), "spk") if common else ""
    if os.path.exists(os.path.join(main, "voiceprints.npz")): return main
    raise SystemExit("no voiceprints found (spk/voiceprints.npz): pass --spk DIR")


def make_root(spk):
    """The throwaway root Lotus runs from: links to the repo's files, its own logs/ and data/, spk/ copied."""
    root = tempfile.mkdtemp(prefix="lotus-bench-")
    for name in os.listdir(REPO):
        if name not in LOCAL: os.symlink(os.path.join(REPO, name), os.path.join(root, name))
    for d in ("logs", "data", "workspace"): os.makedirs(os.path.join(root, d))
    os.makedirs(os.path.join(root, "spk"))
    shutil.copy2(os.path.join(spk, "voiceprints.npz"), os.path.join(root, "spk"))
    shutil.copytree(os.path.join(spk, "models"), os.path.join(root, "spk", "models"))
    return root


def load_lotus(root):
    """Lotus's modules, imported from the root, with the team folder swapped for a copy of what the brain reads from it
    (CLAUDE.md, whisper-words.txt). Fails if any path Lotus writes to is outside the root."""
    sys.path.insert(0, root)
    import team
    kb, src = os.path.join(root, "workspace"), team.FOLDER
    for f in ("CLAUDE.md", "whisper-words.txt"):
        if os.path.exists(os.path.join(src, f)): shutil.copy2(os.path.join(src, f), kb)
    team.FOLDER = os.environ["LOTUS_KB"] = kb
    import listen, listener, claude_brain, claude_worker, codex_worker, calls, gate, improve, mute, speaker, store, stt, \
        tools, wizard
    L = argparse.Namespace(**{m.__name__: m for m in (team, listen, listener, claude_brain, claude_worker, codex_worker,
                                                       calls, gate, improve, mute, speaker, store, stt, tools, wizard)})
    paths = [listen.HERE, listener.HERE, listener.KB, listener.WORKERS, listener.TURN, claude_brain.HERE, claude_worker.LOGS,
             speaker.SPK, speaker.VOICEPRINTS, mute.PATH, improve.STORE, wizard.DATA, tools.path(), store.HERE]
    outside = [p for p in paths if not os.path.realpath(p).startswith(os.path.realpath(root) + os.sep) and
               os.path.realpath(p) != os.path.realpath(root)]
    if outside: raise SystemExit(f"Lotus would write outside the bench's root: {outside}")
    if listener.BRAIN != "claude" or listener.PARTNER: raise SystemExit(f"expected the claude brain, got {listener.BRAIN}")
    return L, src


class Board:
    """The Wi-Fi board as Voice and listen.py use it, minus the board."""
    device = {"name": "Board", "kind": "board"}   # what board.source() calls a board dialled straight in

    def __init__(self, mark): self.mark = mark
    def speaker(self, sr, stop): return Sink(self.mark, sr, stop)
    def led(self, addressed): pass
    def flush(self): pass


class Sink:
    """board.Speaker playing nothing: write() returns once the audio is at most LEAD + 0.2 s ahead of when it would
    play, and leaving waits until it has played, unless Lotus was talked over."""
    AHEAD = 1.2

    def __init__(self, mark, sr, stop): self.mark, self.sr, self.stop, self.t0, self.dur = mark, sr, stop, None, 0.0
    def __enter__(self): return self

    def write(self, c):
        if self.t0 is None: self.t0 = time.time(); self.mark("audio")
        self.dur += len(c) / self.sr
        while self.t0 + self.dur - time.time() > self.AHEAD and not self.stop.is_set(): time.sleep(0.01)

    def __exit__(self, *exc):
        while self.t0 is not None and time.time() < self.t0 + self.dur and not self.stop.is_set(): time.sleep(0.01)


def fence(B, L):
    """Everything that would act outside the bench answers here instead; what's behind it raises if reached."""
    cb, lr = L.claude_brain, L.listener

    def delegate(self, args):
        wid, desc = f"w{next(self.ids)}", args.get("description") or "a task"
        B.mark("stub", kind="delegate", description=desc)
        self.event("delegate", description=desc, model=args.get("model"), brief=args.get("brief"), worker=wid, bench="no worker")
        print(f"         -> (bench: no worker started) {wid}: {desc}")
        return f"Worker {wid} started. It reports back here when it's done."

    def stub(kind, answer):
        def f(self, *a):
            B.mark("stub", kind=kind, args=[str(x)[:300] for x in a]); return answer(*a)
        return f

    async def use_app(self, app):
        B.mark("stub", kind="use_app", args=[app]); return f"{app} is switched on. Tell them in a few words."

    async def add_person(self, name, email=""):
        B.mark("stub", kind="add_person", args=[name]); return f"A card to add {name} is on their screen. Tell them to check it and tap Send."

    async def no_calls(self): B.mark("stub", kind="watch_calls")

    cb.ClaudeSession.delegate = delegate
    cb.ClaudeSession.stop_worker = stub("stop_worker", lambda wid: f"Worker {wid} stopped.")
    lr.Session.hand_to_teammate = stub("teammate_task", lambda person, brief: f"Sent to {person}'s own Mac. Its answer comes back here.")
    lr.Session.use_app = use_app
    lr.Session.connect_app = stub("connect_app", lambda app: f"Finding the page to connect {app}; the link comes back here shortly.")
    lr.Session.add_person = add_person
    lr.Session.save_routine = stub("save_routine", lambda name, steps, *a: f"Saved \"{name}\". Read its steps back to them in a sentence.")
    lr.Room.save = stub("store", lambda w: None)
    lr.Room.watch_calls = no_calls

    def refuse(what):
        def f(*a, **k):
            B.mark("backstop", what=what); raise RuntimeError(f"bench: {what} refused")
        return f

    async def no_worker(*a, **k): refuse("a worker")()
    L.claude_worker.run = L.codex_worker.run = no_worker
    lr.send_to_teammate = refuse("a teammate's Mac")
    L.store.save = refuse("the transcript store")
    for f in ("post", "join", "invite", "fireflies", "fetch"): setattr(L.calls, f, refuse(f"calls.{f}"))
    L.tools.switch = L.tools.set_and_apply = refuse("switching an app")


def hooks(B, L):
    """Stage stamps: wrappers around Lotus's own functions, each adding (wall time, name, data) to the bench's log."""
    mark, lr, ls = B.mark, L.listener, L.listen

    def wrap(cls, name, make):
        setattr(cls, name, make(getattr(cls, name)))

    def utterance(f):
        def g(self, w, v):
            t, n = time.time(), len(self.queued)
            f(self, w, v)
            mark("hang", t, queued=len(self.queued) > n, speech_s=round((len(w) - self.quiet * FRAME) / SR, 2))
        return g
    wrap(ls.Listener, "utterance", utterance)

    def transcribe(f):
        def g(self, w):
            r = f(self, w)
            raw = [s.get("text", "") for s in r.get("segments") or []]
            hits = 0
            if B.alias:
                for s in r.get("segments") or []:
                    s["text"], k = B.alias.subn("Lotus", s.get("text", "")); hits += k
            mark("transcript", raw=raw, alias_hits=hits)
            return r
        return g
    wrap(ls.Listener, "transcribe", transcribe)

    def attempt(f, label):
        def g(self, *a, **k):
            p = label(self, a)
            mark("stt_start", provider=p)
            try: r = f(self, *a, **k)
            except Exception as e:
                mark("stt_fail", provider=p, error=f"{type(e).__name__}: {str(e)[:160]}"); raise
            mark("stt_ok", provider=p); return r
        return g
    for cls in L.stt.PROVIDERS.values():
        cls.__call__ = attempt(cls.__call__, lambda self, a: self.name)
    ls.Listener.groq_transcribe = attempt(ls.Listener.groq_transcribe, lambda self, a: "groq:" + (a[2] if len(a) > 2 else ls.GROQ_MODEL))

    def lines(f):
        def g(self, w, v):
            r = f(self, w, v)
            mark("lines", n=len(r)); return r
        return g
    wrap(ls.Listener, "lines", lines)

    def line(f):
        def g(self, ln):
            mark("line", who=ln.get("who"), guest=ln.get("guest"), text=ln.get("text")); return f(self, ln)
        return g
    wrap(lr.Room, "line", line)

    def screen(f):
        async def g(self, ln):
            r = await f(self, ln)
            mark("screened", wake=self.wake); return r
        return g
    wrap(lr.Room, "screen", screen)

    score = L.gate.score
    async def gate_score(*a, **k):
        mark("gate_start")
        try: p = await score(*a, **k)
        except Exception as e:
            mark("gate_fail", error=f"{type(e).__name__}: {str(e)[:160]}"); raise
        mark("gate_done", p={q: round(v, 3) for q, v in p.items()}); return p
    L.gate.score = gate_score

    def send(f):
        async def g(self, text):
            mark("sent", text=text); return await f(self, text)
        return g
    wrap(lr.Session, "send", send)

    def stream(f):
        def g(self, e):
            t, cb, d = e.get("type"), e.get("content_block") or {}, e.get("delta") or {}
            mark("stream", type=t, block=cb.get("type"), name=cb.get("name"), delta=d.get("type"))
            return f(self, e)
        return g
    wrap(lr.Session, "stream", stream)

    def event(f):
        def g(self, kind, **kw):
            B.log.append((time.time(), "ev:" + kind, kw)); return f(self, kind, **kw)
        return g
    wrap(lr.Session, "event", event)

    def make(f):
        def g(self, piece):
            mark("tts_make", piece=piece); return f(self, piece)
        return g
    wrap(lr.Voice, "make", make)

    def clear(f):
        async def g(self, *a, **k):
            mark("clear_start")
            r = await f(self, *a, **k)
            mark("clear_end", clear=r); return r
        return g
    wrap(lr.Room, "clear", clear)

    def speak(f):
        async def g(self, *a, **k):
            mark("speak_start")
            try: r = await f(self, *a, **k)
            except BaseException:
                mark("speak_end", result="error"); raise
            mark("speak_end", result=r); return r
        return g
    wrap(lr.Room, "speak", speak)

    def claude_lines(f):
        async def g(self):
            async for m in f(self):
                if m.get("type") == "system" and m.get("subtype") == "init": B.inits.append(m)
                yield m
        return g
    wrap(L.claude_brain.Claude, "lines", claude_lines)


def tts_hook(B, voice):
    """The first chunk Pocket TTS makes of each piece (on the voice's own thread)."""
    gen = voice.model.generate_audio_stream
    def g(*a, **k):
        first = True
        for c in gen(*a, **k):
            if first: B.mark("tts_chunk"); first = False
            yield c
    voice.model.generate_audio_stream = g


def stream(c0, c1):
    """A clip in frames, then its last second over and over: the room, gone quiet."""
    n = len(c0) // FRAME
    for k in range(n): yield c0[k * FRAME:(k + 1) * FRAME], c1[k * FRAME:(k + 1) * FRAME]
    t0, t1, i = c0[n * FRAME - SR:n * FRAME], c1[n * FRAME - SR:n * FRAME], 0
    while True:
        idx = (np.arange(FRAME) + i) % SR
        yield t0[idx], t1[idx]; i += FRAME


class Bench:
    def __init__(self, L, args, alias):
        self.L, self.a, self.alias = L, args, alias
        self.log, self.inits = [], []
        self.next_t, self.lag = 0.0, 0.0

    def mark(self, kind, at=None, /, **data):
        self.log.append((time.time() if at is None else at, kind, data))

    def on_loop(self, coro, timeout=60):
        import asyncio
        return asyncio.run_coroutine_threadsafe(coro, self.room.loop).result(timeout)

    def feed(self, f0, f1):
        """One frame, when its last sample would have arrived live (catching up if behind); the wall time after."""
        wait = self.next_t - time.time()
        if wait > 0: time.sleep(wait)
        else: self.lag = max(self.lag, -wait)
        self.lis.feed(f0, f1)
        self.next_t += STEP
        return time.time()

    def since(self, i, t0=0.0):
        return [e for e in self.log[i:] if e[0] >= t0]

    def turn_over(self, ev):
        """Every turn sent in `ev` has ended, nothing waits to be sent, nothing is playing or being heard."""
        sent = sum(n == "sent" for _, n, _ in ev)
        ended = sum(n == "ev:turn" for _, n, _ in ev)
        s, r, lis = self.room.session, self.room, self.lis
        speaking = sum(n == "speak_start" for _, n, _ in ev) > sum(n == "speak_end" for _, n, _ in ev)
        return (sent and ended >= sent and s is not None and s.idle_turn and not speaking and not r.speaking
                and not (r.pending and r.wake) and not lis.queued and not lis.words)

    def clip(self, clip, x, run, phase="clip"):
        """Plays one clip and returns its row."""
        lis, room = self.lis, self.room
        c0, c1 = x[:, 0].copy(), x[:, 1].copy()
        e = int(round(clip["end_s"] * SR))
        f_end, n = -(-e // FRAME) - 1, len(c0) // FRAME
        lis.t0 = datetime.datetime.now() - datetime.timedelta(seconds=lis.n / SR)   # the lines' times read as now
        i0, self.lag, zero, hung, iz = len(self.log), 0.0, None, False, None
        self.mark("clip", id=clip["id"], phase=phase)
        self.next_t = time.time()
        frames = stream(c0, c1)
        for k, (f0, f1) in enumerate(frames):
            t = self.feed(f0, f1)
            if k == f_end:
                zero, iz = t - ((f_end + 1) * FRAME - e) / SR, len(self.log)
                self.mark("zero", zero)
            if zero is None and k >= n: break
            if zero is None or k < n or k % 8: continue
            ev, now = self.since(iz, zero), time.time()
            if not any(nm == "sent" for _, nm, _ in ev):
                if now - zero >= self.a.timeout: break
            elif self.turn_over(ev): break
            if now - zero >= SETTLE_S: hung = True; break
        lag = self.lag
        expect = room.conv is not None
        t_close = time.time(); self.mark("close")
        lis.close()   # what's left is handed over; Room.end has Lotus wrap the conversation up
        self.next_t = time.time()
        while True:
            for _ in range(8): self.feed(*next(frames))
            ev, now = self.since(i0, t_close), time.time()
            if any(nm == "sent" for _, nm, _ in ev): done = self.turn_over(ev)
            else: done = (not expect or now - t_close >= 5) and room.session and room.session.idle_turn and not room.speaking
            if done or now - t_close >= SETTLE_S: break
        self.reset()
        return self.row(clip, run, phase, i0, zero, t_close, hung, lag)

    def reset(self):
        """A fresh ask next: no conversation, nothing pending, not in the minute after Lotus spoke, not muted."""
        r, lis, mutes = self.room, self.lis, self.L.mute

        async def fresh():
            r.spoke_at, r.t_spoke, r.wake, r.pending, r.seen, r.waiting, r.cut, r.conv = 0.0, None, False, [], (), [], 0, None
            r.recent.clear(); r.voiced.clear()
            r.echo_until, r.name_hold, r.name_who, r.held, r.dropped, r.unknown = 0.0, 0.0, None, [], 0, None
            r.cut_after, r.looked, r.heard_t, r.gate_ms, r.named_at = 0.0, False, {}, None, 0.0
            if r.muted: r.muted = {}; mutes.clear()
        self.on_loop(fresh())
        lis.words, lis.voice, lis.quiet, lis.heard, lis.ahead = [], [], 0, 0, None
        lis.pre.clear()
        lis.vad.state, lis.vad.ctx = np.zeros((2, 1, 128), np.float32), np.zeros(64, np.float32)

    def row(self, clip, run, phase, i0, zero, t_close, hung, lag):
        ev = sorted(self.log[i0:], key=lambda x: x[0])
        ask = [x for x in ev if zero is not None and zero <= x[0] < t_close]
        wrap = [x for x in ev if x[0] >= t_close]
        def first(name, since, where=lambda d: True, pool=ask):
            return next(((t, d) for t, nm, d in pool if nm == name and since is not None and t >= since and where(d)), (None, {}))
        ms = lambda t: None if t is None or zero is None else round((t - zero) * 1000)
        hang = first("hang", zero, lambda d: d["queued"])[0]
        # The ask's own turn is sent once its utterance has ended; one sent before that answers the clip's lead-in
        since = hang or zero
        sents = [t for t, nm, _ in ask if nm == "sent" and t >= since]
        lead = sum(nm == "sent" for t, nm, _ in ev if since is None or t < since)
        audio = first("audio", sents[0])[0] if sents else None
        sent = max([t for t in sents if audio and t < audio], default=sents[0] if sents else None)
        st = {"hang": hang, "audio": audio, "sent": sent}
        st["handed"] = first("line", hang)[0]
        # The STT run whose lines were handed: the last one done before them. With the look-ahead (listen.AHEAD) it
        # started and often finished before the pause ended the utterance, so "the first after hang" would miss it.
        def last(name, before):
            return next(((t, d) for t, nm, d in reversed(ask) if nm == name and before is not None and t <= before), (None, {}))
        stt_ok = last("stt_ok", st["handed"])
        st["stt_done"], st["lines"] = stt_ok[0], last("lines", st["handed"])[0]
        st["stt_start"] = last("stt_start", stt_ok[0])[0]
        st["gate_start"], (st["gate_done"], gate) = first("gate_start", st["handed"])[0], first("gate_done", st["handed"])
        st["first_event"] = first("stream", sent)[0]
        st["first_block"] = first("stream", sent, lambda d: d["type"] == "content_block_start")[0]
        st["first_delta"] = first("stream", sent, lambda d: d["delta"] in ("text_delta", "input_json_delta"))[0]
        st["say"] = first("stream", sent, lambda d: d["name"] == "mcp__lotus__say")[0]
        (st["tts_make"], made), st["tts_chunk"] = first("tts_make", sent), first("tts_chunk", sent)[0]
        st["clear_start"], st["clear_end"] = first("clear_start", sent)[0], first("clear_end", sent)[0]
        st["turn_end"], turn = first("ev:turn", sent)
        timing = first("ev:timing", sent)[1]
        outcomes = [d.get("outcome") for t, nm, d in ask if nm == "ev:timing" and sents and t >= sents[0]]
        code = next((o for o in ("said", "stopped", "held", "quiet") if o in outcomes), None)
        heard = [d for _, nm, d in ask if nm == "line"]
        screened = [d["wake"] for _, nm, d in ask if nm == "screened"]
        if not sents:
            code = ("no line" if not heard else "not opened" if not screened else "gate closed" if not any(screened)
                    else "not sent")
        code = code or "not over"
        late = audio is None or (audio - zero) > self.a.timeout
        outcome = code if not late or code in ("quiet", "held") else "unsent" if not sents else "no audio"
        errors = [f"stt {d['provider']}: {d['error']}" for _, nm, d in ask if nm == "stt_fail"]
        errors += [f"gate: {d['error']}" for _, nm, d in ask if nm == "gate_fail"]
        errors += [f"brain: {d.get('error')} ({d.get('subtype')})" for _, nm, d in ev if nm == "ev:turn" and d.get("error")]
        errors += [f"brain: {d.get('error')}" for _, nm, d in ev if nm == "ev:claude_error"]
        errors += [f"usage limit: {d.get('status')}" for _, nm, d in ev if nm == "ev:rate_limit" and d.get("status") == "rejected"]
        errors += [f"backstop: {d['what']}" for _, nm, d in ev if nm == "backstop"]
        errors += [f"said by code: {d.get('text')}" for _, nm, d in ev if nm == "ev:say" and d.get("by") == "code"]
        if hung: errors.append(f"turn not over {SETTLE_S} s after the end of speech")
        if outcome == "no audio": errors.append(f"no audio within {self.a.timeout:g} s")
        if zero is None: errors.append("the clip ended before end_s")
        ctx = lambda d: self.L.listener.context_size(d.get("usage")) or None
        said = first("ev:say", sent)[1] or first("ev:held", sent)[1] or first("ev:stopped", sent)[1]
        raw = [" ".join(d["raw"]) for _, nm, d in ask if nm == "transcript"]
        text = " / ".join(f"{d['who'] or d.get('guest') or 'Unknown'}: {d['text']}" for d in heard)
        hits = sum(d["alias_hits"] for _, nm, d in ask if nm == "transcript")
        expected = bool(self.alias and self.alias.search((clip.get("trigger") or {}).get("text", "")))
        return {
            "id": clip["id"], "set": clip.get("set"), "run": run, "phase": phase, "outcome": outcome, "code_outcome": code,
            "ms": ms(audio), "stages": {k: ms(st.get(k)) for k in STAGES},
            "transcript": text, "transcript_raw": raw,
            "lead_in": " / ".join(f"{d['who'] or 'Unknown'}: {d['text']}" for t, nm, d in ev if nm == "line" and zero and t < zero), "reply_first": made.get("piece"), "reply": said.get("text"),
            "gate": gate.get("p"), "gate_waking": [d.get("waking", False) for _, nm, d in ask if nm == "ev:gate"],
            "stt": os.environ.get("LOTUS_STT"), "stt_used": stt_ok[1].get("provider"),
            "brain": self.L.listener.BRAIN, "model": self.L.claude_brain.MODEL, "effort": self.L.claude_brain.EFFORT,
            "ctx_tokens": ctx(turn) if turn else None, "ctx_tokens_wrap": ctx(first("ev:turn", t_close, pool=wrap)[1]) if wrap else None,
            "wrap_up": any(nm == "ev:wrap_up" for _, nm, _ in wrap),
            "blocks": [d["name"] or d["block"] for t, nm, d in ask if nm == "stream" and d["type"] == "content_block_start"
                       and sent and t >= sent and (not st["turn_end"] or t <= st["turn_end"])],
            "stubs": [d["kind"] for _, nm, d in ev if nm == "stub"],
            "turns": len(sents), "lead_turns": lead, "utterances": sum(nm == "hang" and d["queued"] for _, nm, d in ask),
            "alias": {"hits": hits, "expected": expected, "missed": expected and not re.search(r"\blotus\b", text, re.I)} if self.alias else None,
            "code_timing": timing or None, "live": clip.get("live"), "feed_lag_ms": round(lag * 1000),
            "hour": datetime.datetime.fromtimestamp(zero or time.time()).hour, "errors": errors,
        }

    def new_session(self):
        """Closes the brain's session; the next line Lotus is sent opens a new one."""
        r = self.room
        async def close():
            async with r.lock:
                s, r.session = r.session, None
                if s:
                    s.closing = True
                    await s.client.disconnect()
                    if getattr(s, "pump", None): s.pump.cancel()
                    if s.sidfile and os.path.exists(s.sidfile): os.remove(s.sidfile)
        self.on_loop(close())


def check_tools(inits):
    """The brain's own record of what it was given: only Lotus's tools and Lotus's MCP server, or why not."""
    if not inits: return "the brain never reported its tools (no init message)"
    for m in inits:
        tools = [t for t in m.get("tools") or [] if not t.startswith("mcp__lotus__")]
        servers = [s.get("name") for s in m.get("mcp_servers") or [] if s.get("name") != "lotus"]
        if tools or servers: return f"the brain has more than Lotus's tools: tools {tools}, MCP servers {servers}"
    return None


def pct(xs, q): return round(float(np.percentile(xs, q))) if xs else None


def summary(rows, label=""):
    n = collections.Counter(r["outcome"] for r in rows)
    said = [r for r in rows if r["outcome"] == "said" and r["ms"] is not None]
    xs = [r["ms"] for r in said]
    errs = sum(len(r["errors"]) for r in rows)
    why = collections.Counter(r["code_outcome"] for r in rows if r["outcome"] == "unsent")
    print(f"\n{label}{len(rows)} clips: said {n.pop('said', 0)}, quiet {n.pop('quiet', 0)}, held {n.pop('held', 0)}, "
          f"stopped {n.pop('stopped', 0)}, no audio {n.pop('no audio', 0)}, unsent {n.pop('unsent', 0)}"
          + (f" ({', '.join(f'{k} {v}' for k, v in why.most_common())})" if why else "")
          + "".join(f", {k} {v}" for k, v in n.items()) + f"; {errs} errors in {sum(bool(r['errors']) for r in rows)} clips; "
          f"{sum(bool(r['lead_turns']) for r in rows)} clips had a turn from their lead-in")
    if not xs: return
    print(f"{label}end of speech -> first audio, said only (n={len(xs)}): median {pct(xs, 50)} ms, p25 {pct(xs, 25)}, "
          f"p75 {pct(xs, 75)}, p90 {pct(xs, 90)}, min {min(xs)}, max {max(xs)}")
    med = {k: pct([r["stages"][k] for r in said if r["stages"][k] is not None], 50) for k in STAGES}
    print(f"{label}stage medians, ms after the end of speech (said only): " + ", ".join(f"{k} {v}" for k, v in med.items()))
    ctx = [r["ctx_tokens"] for r in said if r["ctx_tokens"]]
    if ctx: print(f"{label}brain context per ask turn: {min(ctx)}-{max(ctx)} tokens (median {pct(ctx, 50)})")


def work(rows):
    w = collections.Counter()
    for r in rows:
        w["clips"] += 1; w["utterances"] += r["utterances"]; w["turns"] += r["turns"]
        w["first audio"] += r["ms"] is not None; w["wrap-ups"] += r["wrap_up"]; w["stub calls"] += len(r["stubs"])
        w["transcribed"] += bool(r["stages"]["stt_done"]); w["gate calls"] += bool(r["stages"]["gate_done"])
    return w


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("fixture")
    ap.add_argument("--set", default="direct", help="direct, contrast or all")
    ap.add_argument("--clips", help="comma-separated clip ids (any set)")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--order", choices=("fixture", "shuffle"), default="fixture")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--stt", default="deepgram", help="LOTUS_STT: deepgram, groq, openai, or a list")
    ap.add_argument("--brain", default="claude", choices=("claude", "opus"))
    ap.add_argument("--alias", help="an old name the clips say, heard as Lotus (e.g. jarvis)")
    ap.add_argument("--timeout", type=float, default=15.0, help="s after the end of speech with no audio: 'no audio'")
    ap.add_argument("--warmup", help="the warm-up clip's id (default: one outside the selection)")
    ap.add_argument("--spk", help="where voiceprints.npz and models/ are (default: spk/ of this checkout or the main one)")
    ap.add_argument("--out", help="JSONL, one row per clip and run (default: FIXTURE/runs/<time>.jsonl)")
    ap.add_argument("--keep", action="store_true", help="keep the throwaway root (logs) instead of deleting it")
    a = ap.parse_args()
    if a.brain == "opus":
        raise SystemExit("--brain opus isn't supported: the Agent SDK brain has the Agent tool and the machine's connectors, "
                         "so it can't be fenced the way the claude program is, and it needs an API key")

    clips = json.load(open(os.path.join(a.fixture, "clips.json")))
    if a.clips:
        want = a.clips.split(","); by = {c["id"]: c for c in clips}
        missing = [i for i in want if i not in by]
        if missing: raise SystemExit(f"no such clips: {missing}")
        chosen = [by[i] for i in want]
    else: chosen = [c for c in clips if a.set == "all" or c.get("set") == a.set]
    if not chosen: raise SystemExit("no clips selected")
    audio = {}
    def wav(c):
        if c["id"] not in audio:
            with wave.open(os.path.join(a.fixture, "clips", c["id"] + ".wav")) as w:
                assert w.getframerate() == SR and w.getnchannels() == 2 and w.getsampwidth() == 2, c["id"]
                audio[c["id"]] = np.frombuffer(w.readframes(w.getnframes()), np.int16).reshape(-1, 2)
        return audio[c["id"]]
    warm = ([c for c in clips if c["id"] == a.warmup] if a.warmup else
            [c for c in clips if c not in chosen and c.get("set") == chosen[0].get("set")] + [c for c in clips if c not in chosen] + chosen)[:3]

    dropped = sorted(k for k in os.environ if DROP.match(k))
    for k in dropped: del os.environ[k]
    os.environ.update(LOTUS_BRAIN="claude", LOTUS_STT=a.stt, LOTUS_BOARD="wifi", LOTUS_TRANSCRIPTS="files")
    sys.modules["mlx_whisper"] = None   # a hosted machine has no local Whisper to fall back on
    spk = spk_source(a.spk)
    root = make_root(spk)
    out = a.out or os.path.join(a.fixture, "runs", f"{datetime.datetime.now():%Y%m%d-%H%M%S}.jsonl")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    code = 1
    B = room = None
    try:
        L, kb = load_lotus(root)
        B = Bench(L, a, alias_rx(a.alias) if a.alias else None)
        fence(B, L); hooks(B, L)
        board = Board(B.mark)
        room = L.listener.Room(board)
        B.room, B.lis = room, L.listen.Listener(datetime.datetime.now(), room, board)
        tts_hook(B, room.mouth)
        sha = subprocess.run(["git", "-C", REPO, "describe", "--always", "--dirty"], capture_output=True, text=True).stdout.strip()
        auth = L.claude_worker.status()
        meta = {"started": datetime.datetime.now().isoformat(timespec="seconds"), "code": sha, "fixture": os.path.abspath(a.fixture),
                "args": vars(a), "root": root, "team": L.team.FILE, "kb": kb, "spk": spk, "dropped_env": dropped,
                "brain": L.listener.BRAIN, "model": L.claude_brain.MODEL, "effort": L.claude_brain.EFFORT,
                "claude": L.claude_worker.claude_bin(), "sign_in": auth.get("method"), "signed_in": auth.get("signed_in"),
                "stt": [str(p) for p in B.lis.order], "alias": B.alias.pattern if B.alias else None,
                "cpus": os.cpu_count(), "load": os.getloadavg(), "warmups": [], "inits": []}
        print(f"bench: {len(chosen)} clips x {a.runs} run(s); code {sha}; STT {meta['stt']}; brain {meta['model']} at "
              f"{meta['effort']} effort, signed in: {auth.get('signed_in')} ({auth.get('method')}); root {root}")
        if not auth.get("signed_in"): raise SystemExit("the claude program isn't signed in on this machine")
        rows = []
        with open(out, "w") as f:
            for run in range(a.runs):
                for w in warm:
                    r = B.clip(w, wav(w), run, "warmup")
                    meta["warmups"].append(r)
                    print(f"bench: warm-up {w['id']}: {r['outcome']} {r['ms']} ms, turns {r['turns']}")
                    if r["turns"] and B.inits: break
                why = check_tools(B.inits)
                meta["inits"] = [{k: m.get(k) for k in ("model", "tools", "mcp_servers", "permissionMode", "cwd")} for m in B.inits]
                if why: raise SystemExit(f"stopped before measuring: {why}")
                order = list(chosen)
                if a.order == "shuffle": random.Random(a.seed + run).shuffle(order)
                for c in order:
                    r = B.clip(c, wav(c), run)
                    rows.append(r); f.write(json.dumps(r) + "\n"); f.flush()
                    print(f"bench: {c['id']} run {run}: {r['outcome']} {r['ms']} ms  [{r['transcript'][:80]}]"
                          + (f"  errors: {r['errors']}" if r["errors"] else ""))
                    if any(e.startswith("usage limit") for e in r["errors"]): raise SystemExit("the plan's usage limit was reached")
                if run + 1 < a.runs: B.new_session()
        why = check_tools(B.inits)
        if why: print(f"bench: WARNING {why}")
        summary(rows, "bench: ")
        if a.set == "all" or a.clips:
            for s in sorted({r["set"] for r in rows}): summary([r for r in rows if r["set"] == s], f"bench [{s}]: ")
        w = work(rows)
        errs = sum(len(r["errors"]) for r in rows)
        print(f"bench: work done: " + ", ".join(f"{v} {k}" for k, v in w.items()) + f"; errors: {errs}")
        if a.alias:
            ex = [r for r in rows if r["alias"]["expected"]]
            print(f"bench: alias {a.alias}: {sum(r['alias']['hits'] for r in rows)} words heard as Lotus; "
                  f"{sum(r['alias']['missed'] for r in ex)} of {len(ex)} clips saying it reached Lotus without it")
        meta["finished"] = datetime.datetime.now().isoformat(timespec="seconds")
        with open(out + ".meta.json", "w") as mf: json.dump(meta, mf, indent=1, default=str)
        print(f"bench: rows in {out}")
        code = 0
    except SystemExit as e:
        print(f"bench: {e}")
    except BaseException:
        traceback.print_exc()
    finally:
        if B and room and room.session:
            try: B.new_session()
            except Exception as e: print(f"bench: closing the brain failed: {type(e).__name__}: {e}")
        if a.keep: print(f"bench: kept {root}")
        else: shutil.rmtree(root, ignore_errors=True)
        sys.stdout.flush()
        os._exit(code)   # Lotus's threads (the room's loop, the voice) aren't meant to stop


if __name__ == "__main__":
    main()
