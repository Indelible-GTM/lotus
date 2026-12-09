"""Lotus's ears: hears the board, writes each utterance as "who: text", groups utterances into conversations (one
ends after CONV_GAP of silence) and hands each line to Lotus (listener.Room), which decides what to do.

    .venv/bin/python -u listen.py      # what launchd/lotus.sh runs

Every line goes to logs/lines-YYYYMMDD.jsonl, with the device it was heard through when that's a phone, board or Mac
reached over Wi-Fi (board.Wifi.device: "device", "device_kind"). On a machine paired with Lotus ID, Room writes it, once its
owner is known to have been there for it (listener.Room.keep); until then it's in memory only, and logs/heard, an empty
file, says when the room last spoke. Audio is held in memory only until it's transcribed,
then dropped: no recording is kept, unless LOTUS_KEEP_AUDIO=1 (an install that archives its audio on purpose): then the
board's audio goes to recordings/ (never on a paired machine), a new WAV each hour, which archive.py packs and archives. A line named as an enrolled
person leaves its voice vectors for refresh.py (speaker.save_vector); a guest's never leave memory. Times run on the
audio clock. While Lotus is muted (mute.py) lines are tagged "muted";
while recording is paused, neither audio nor lines are written, and the lines only go to Room to listen for its name.
"""
import collections, concurrent.futures, contextlib, datetime, json, os, queue, re, threading, time, urllib.error, urllib.request, wave
import numpy as np, onnxruntime as ort
import improve, keys, listener, ownvoice, speaker, stt, team, telemetry, voicelevels, whoshere

HERE = os.path.dirname(os.path.abspath(__file__))
ALIVE = os.path.join(HERE, "logs", "alive")   # touched every 10 s while audio arrives, for the watchdog (no audio is written by default)
BEAT = os.path.join(HERE, "logs", "listen-beat")   # touched every BEAT_S by the main loop: relay_bridge.py restarts only a
BEAT_S = 5                                         # listen.py whose loop has stopped, never one that's merely busy
SR, FRAME = 16000, 512             # 32 ms frames (Silero VAD)
SPEECH = 0.5                       # Silero speech probability that counts as speech
HANG = 0.8                         # this much silence ends an utterance
AHEAD = float(os.environ.get("LOTUS_AHEAD", 0.25))   # after this much silence, transcribe the utterance so far while waiting out HANG (0: never)
MAX_UTT = 25.0                     # ...or this much speech
MIN_UTT = 0.4                      # shorter blips are dropped
PREROLL = 0.8                      # audio kept from before the VAD fires (0.4 clipped first words: "Ben, are you there")
OVER = 0.3                         # this much speech while Lotus speaks stops it (the board lets little of a voice through then)
# The last look, over Wi-Fi only. Lotus's voice is in the room ~0.4 s after it starts sending (the first audio made, the
# network, the board's 300 ms buffer), so a pause Lotus took for its turn can be over by the time it's heard; and once
# its voice plays, the board's listening lane is silent (digital zero), so nobody can stop it. In the recordings of Nov 17-18
# (102 replies), 6 began on top of someone who had only paused, up to 10 s long, and 1 of them was stopped. For LOOK
# after a reply's first audio (and before it), LOOK_OVER of speech stops it: those 6 had 0.22-0.35 s in that stretch, one
# other reply 0.06 s and the remaining 95 at most 0.03 s. Replayed, it stops those 6, 0.03-0.29 s after the first audio,
# so the room hears a syllable at most (not checked on the live board); the one reply the old test stopped on a single
# frame of speech (Nov 18 11:27:38) is no longer stopped.
LOOK, LOOK_OVER = 0.6, 0.13
KEEP = 8                           # frames (0.26 s) of Lotus's own voice kept for whoever may just have begun over it (mine)
CONV_GAP = 120                     # silence that ends a conversation
FILE_S = 3600                      # a new recording each hour (LOTUS_KEEP_AUDIO=1 only)
KEEP_AUDIO = os.environ.get("LOTUS_KEEP_AUDIO") == "1"   # off by default: audio lives only until it's transcribed
WHISPER = "mlx-community/whisper-large-v3-turbo"
# LOTUS_WHISPER=groq: the same model on Groq, so Lotus needs no Apple-silicon box. On 37 office clips (2026-11-10) it
# answered in 0.32 s (worst 0.85) and got as many words right as the mini; large-v3 and OpenAI's models did no better.
# Turn on Zero Data Retention in your Groq organisation and it keeps no audio.
# If a request fails, mlx runs it here (where it exists).
GROQ = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_MODEL = "whisper-large-v3-turbo"
# Groq counts requests per model: on the free plan each has its own 2,000 a day (refilled evenly) and 20 a minute.
# A busy office logged 2,728 lines in 24 h, about 3,300 requests, so turbo alone ran dry (163 utterances dropped that night); two models leave about a fifth
# spare. large-v3 is as fast from the Fly machine (median 0.27 s, worst 0.64 s on 20 office utterances; turbo
# 0.22-0.38 s) and got as many words right on the Nov 10 clips
# (26.5% wrong against 25.2%). Turbo is used while it has over a quarter of its day left; after that, whichever has more.
# Turbo stays first because of what each writes for a sound with no words in it: on 7 such clips turbo wrote "Thank you."
# for 4, which GHOST drops; large-v3 wrote "Okay." or "I don't know." for the same 4, which are kept.
GROQ_MODELS = (GROQ_MODEL, "whisper-large-v3")
GROQ_SPARE = 0.25
GROQ_TIMEOUT = 1.5                 # s; its worst was 0.85, and one worker thread means a hung request delays every line
# With more than one way to transcribe (stt.py, LOTUS_STT), one that times out or fails goes last for this long, so
# every line doesn't wait out its timeout first; it's still asked before a line is dropped.
STT_COOL = 30
LATE_S = 2.0                       # Wi-Fi audio this late is waited for, not replaced with silence (live)
# ...and a gap longer than this isn't replaced at all: the audio clock moves on (Listener.gap). It used to be filled with
# silence, all of it through the VAD in one feed(): after a long suspend or stall that's hours of zeros, frame by frame,
# holding listen.py (and a core, and the zeros' memory) for minutes. Likely what happened on Dec 5 on a hosted machine:
# listen.py was found in the VAD under feed() until the bridge killed it as hung, and the call brain beside it, which had
# sent nothing for 7 minutes, sent its next request 2 s after the kill. The gap's size there isn't known.
CATCH_UP_S = 5.0
BOARD_WAIT = (5, 60)               # the board isn't on USB: look again after 5 s, doubling to once a minute (logs/board.json)
# Vocabulary hint for Whisper (team.py: names first). Without it, unusual names came out as near-misses ("Sir"/"Surin");
# with it, all six in a test clip were right, and it didn't leak into silence or a TV clip (that leak was webrtcvad feeding noise).
HINT = team.VOCABULARY
# What Whisper writes for a cough, a door or a TV sting. An utterance that is only this, from a voice nobody's voiceprint
# matches, is dropped: 827 such lines, Nov 2-12 (3% of all lines), each of which kept a conversation open or opened one.
# Not all are inventions (short lines seldom get a name), but a stray "Thank you." changes nothing for Lotus.
GHOST = re.compile(r"\W*(thank you|thank you very much|thank you so much|thanks for watching|thank you for watching)\W*", re.I)
# A company onboarded with onboard.py has its own list beside its CLAUDE.md, names first. Whisper keeps only the
# prompt's last ~223 tokens and the conversation's last 300 chars follow the list, so a longer list (one edited by
# hand) is cut at a comma here: otherwise the names at its start would be the part dropped.
WORDS = os.path.join(os.environ["LOTUS_HOME"], "company", "whisper-words.txt") if os.environ.get("LOTUS_HOME") \
    else os.path.join(listener.KB, "whisper-words.txt")   # on a Fly machine, the company folder the portal syncs
WORDS_MAX = 450


def vocabulary(home):
    """A design partner's hint until it has its own list: its people, its name and Lotus, from the portal's config.
    Never its name alone: on 2026-11-17 a hint of just "Jarvis." (its name then) turned quiet, unclear speech on a call
    into "Jarvis." (the same clips with a longer office list came back "Thank you.", which GHOST drops), and those lines
    woke it mid-call."""
    try:
        with open(os.path.join(home, "company", "config.json")) as f: cfg = json.load(f)
    except (OSError, ValueError): cfg = {}
    names = [p.get("name") for p in cfg.get("people") or [] if isinstance(p, dict)]
    names += [(cfg.get("company_info") or {}).get("name"), "Lotus"]
    return ", ".join(dict.fromkeys(n.strip() for n in names if n and n.strip())) + "."


def fit(hint):
    """A hint cut at WORDS_MAX on a comma (a list longer than the WORDS file allows), with Lotus in it (a list from before
    the rename, Dec 2026)."""
    if len(hint) > WORDS_MAX: hint = hint[:WORDS_MAX].rsplit(",", 1)[0] + "."
    return hint if re.search(r"\blotus\b", hint, re.I) else hint.rstrip(". ") + ", Lotus."


if os.environ.get("LOTUS_HOME"): HINT = vocabulary(os.environ["LOTUS_HOME"])   # another team's names would only mislead Whisper
if os.path.exists(WORDS):
    try: _w = keys.read_text(WORDS).strip()   # the workspace's: never through a worker's link on a hosted Lotus
    except OSError: _w = ""
    HINT = _w or HINT
HINT = fit(HINT)

VOCAB = set(re.findall(r"[a-z']+", HINT.lower()))
_heard = (None, HINT, VOCAB)


def heard():
    """(hint, its words) now: HINT with the account pages' names and words first (team.speech()), names before words,
    cut at WORDS_MAX; HINT alone without them. Built again only when they change, so the next line hears an edit."""
    global _heard
    sp = team.speech()
    if not sp: return HINT, VOCAB
    if _heard[0] is not sp:
        terms = {}   # each once, case aside, the first spelling kept
        for t in [*(sp.get("names") or []), *(sp.get("words") or []), *stt.names(HINT)]:
            if isinstance(t, str) and t.strip(): terms.setdefault(t.strip().lower(), t.strip())
        hint = fit(", ".join(terms.values()) + ".")
        _heard = (sp, hint, VOCAB | set(re.findall(r"[a-z']+", hint.lower())))
    return _heard[1], _heard[2]


def echo(text):
    """A line made only of the hint's own words ("Lotus. Lotus.", "Ana, Ben."): Whisper repeating its prompt."""
    words = re.findall(r"[a-z']+", text.lower())
    return bool(words) and set(words) <= heard()[1]


class Vad:
    """Silero VAD v5 (spk/models/silero_vad.onnx): speech probability per 512-sample frame. Unlike webrtcvad it
    does not take room noise for speech, so Whisper is never handed noise to invent "Thank you." from."""
    def __init__(self):
        so = ort.SessionOptions(); so.intra_op_num_threads = 1; so.log_severity_level = 3
        self.s = ort.InferenceSession(os.path.join(HERE, "spk", "models", "silero_vad.onnx"), so, providers=["CPUExecutionProvider"])
        self.state, self.ctx = np.zeros((2, 1, 128), np.float32), np.zeros(64, np.float32)

    def is_speech(self, f):
        x = f.astype(np.float32) / 32768
        out, self.state = self.s.run(None, {"input": np.concatenate([self.ctx, x])[None], "state": self.state,
                                            "sr": np.array(SR, np.int64)})
        self.ctx = x[-64:]
        return float(out[0][0]) >= SPEECH


def holds(room): return getattr(room, "holds", None) is True   # listener.Room.holds


def guests_today():
    """The highest "Guest <n>" in the lines of Lotus's day so far (it starts at 4 am, listener.day), so the numbers go
    on from there after a restart: Lotus's session is kept across one, and a second "Guest 1" in it would read as the
    first one back. A paired machine writes only its person's lines, so it keeps the number by itself (guest_number)."""
    day, n = listener.day(), 0
    with contextlib.suppress(OSError, ValueError, TypeError, AttributeError), open(os.path.join(HERE, "logs", "guests.json")) as f:
        if (g := json.load(f)).get("day") == f"{day}": n = int(g["n"])
    since = datetime.datetime.combine(day, datetime.time(4)).isoformat()
    for d in (day, day + datetime.timedelta(days=1)):   # lines files go by calendar date
        try:
            with open(os.path.join(HERE, "logs", f"lines-{d:%Y%m%d}.jsonl")) as f:
                for l in f:
                    if '"Guest ' not in l: continue
                    r = json.loads(l)
                    if r.get("t", "") < since: continue
                    n = max([n] + [int(m.group(1)) for k in ("guest", "was") if (m := re.fullmatch(r"Guest (\d+)", r.get(k) or ""))])
        except (OSError, ValueError): pass
    return n


def guest_number(n):
    with contextlib.suppress(OSError), open(os.path.join(HERE, "logs", "guests.json"), "w") as f: json.dump({"day": f"{listener.day()}", "n": n}, f)


class Listener:
    order = ()                                     # where utterances go (__init__: stt.order); none: mlx-whisper alone
    wifi = None                                    # board.Wifi: which device the room is heard through (its .device)
    called_at = None                               # where, on the audio clock, a line with Lotus's name by itself ended (line)
    own_at = frozenset()                           # the open utterance's frames that were Lotus's own voice (mine)
    looks, n_line = None, 0                        # voicelevels.LongLooks; the last line's number (Room.voice_settled finds it by that)
    odds = None                                    # whoshere.Silent, where it's switched on: who it would have named, only written down
    over_lotus = {}                                # the open utterance, through a page: {"over": "began"} while Lotus spoke, or "stopped" it
    def __init__(self, t0, room, wifi=None):
        self.groq = None
        try:   # failures the last process left in logs/groq.json: the first success clears them (groq_status)
            with open(os.path.join(HERE, "logs", "groq.json")) as f: self.groq_fails = int(json.load(f).get("fails") or 0)
        except (OSError, ValueError, AttributeError): self.groq_fails = 0
        self.order = stt.order()                   # where utterances go, first choice first (LOTUS_STT; stt.py)
        if "groq" in self.order: self.groq = os.environ["GROQ_API_KEY"]
        try: import mlx_whisper
        except ImportError:
            if not self.order:
                raise SystemExit("mlx-whisper isn't installed (it needs Apple silicon): install it, or set "
                                 "LOTUS_WHISPER=groq with a GROQ_API_KEY to transcribe on Groq, or LOTUS_STT (stt.py)")
            mlx_whisper = None                     # not on Apple silicon: Groq and the providers only
        self.whisper, self.spk, self.t0, self.room, self.wifi = mlx_whisper, speaker.load(), t0, room, wifi
        # voices nobody's voiceprint names, told apart per conversation ("Guest 1"); Lotus names them through Room
        self.guests = room.guests = speaker.Guests(partners=self.spk.names, start=guests_today()) if self.spk and speaker.GUEST_ON else None
        if self.spk and voicelevels.on(): self.looks = voicelevels.LongLooks(lambda pcm: self.spk.identify(pcm, voicelevels.LONG_S))
        if self.spk and whoshere.on():
            self.odds = whoshere.Silent(os.path.join(HERE, "logs"), listener.owner_key, self.spk.called)
            self.odds.at_writing(room)
        room.spk = self.spk                    # its voiceprints: a guest who joins with the room's code is relabelled from them
        remote = ["Groq " + " / ".join(GROQ_MODELS) if p == "groq" else p.name for p in self.order]
        print(f"Whisper: {' then '.join(remote) or WHISPER}" + (" (mlx if they fail)" if remote and self.whisper else ""))
        self.vad = Vad()
        improve.prune()   # a withdrawal or expiry that came while this machine slept takes effect before anything is heard
        self.n = 0                                 # samples seen (the audio clock)
        self.words, self.voice, self.quiet, self.heard = [], [], 0, 0
        self.over, self.over_at, self.over_done = 0, None, False   # speech frames since Lotus began this reply (talk_over)
        self.pre = collections.deque(maxlen=int(PREROLL * SR / FRAME))
        self.rest0 = self.rest1 = np.zeros(0, np.int16)
        self.conv, self.last_end, self.t_heard = None, None, None
        self.said = collections.deque(maxlen=6)   # the conversation's last lines, Whisper's context for the next one
        # Whisper and the voiceprints run on one worker thread. A pause of AHEAD starts them on the utterance so far;
        # if nobody speaks again before HANG, those lines are used, so the M4 mini's ~0.9 s of Whisper mostly
        # overlaps the wait. A stale run that hasn't started is cancelled when they keep talking. Not when Groq comes
        # first: a started run can't be recalled, so each stale one would be a request against its daily cap. The
        # other providers bill by audio, so a stale run costs its seconds again (pauses of AHEAD to HANG that someone
        # talks on after: ~120 an hour in a busy office, the office recordings of Nov 17-18).
        self.lookahead = AHEAD > 0 and (not self.order or self.order[0] != "groq")
        self.worker, self.ahead, self.queued = concurrent.futures.ThreadPoolExecutor(1), None, collections.deque()
        if self.whisper:   # load mlx now, not on the first utterance (~1-3 s): it's the fallback when Groq fails
            self.whisper.transcribe(np.zeros(SR, np.float32), path_or_hf_repo=WHISPER, language="en")
        os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)

    def transcribe(self, w):
        # The vocabulary plus what was just said: a short clip alone gives Whisper too little context (with the 0.8 s
        # pre-roll, 19-29 % wrong words became 15-22 % in the room, and the speakerphone 59 % became 49 %). Whisper's own
        # carry-over stays off (repetition loops). No retries at higher temperature: they never changed a word, but a
        # low-confidence "Wow." took 4.7 s instead of 0.8 on the mini.
        # While the recording is paused there's no conversation to give: the vocabulary alone (see line()).
        said = "" if self.room.mute_level() == "recording" else " ".join(self.said)[-300:]
        hint = heard()[0]
        prompt = (hint + " " + said).strip()
        order = self.order
        if order:
            e, audio, self.stt_cool = None, None, getattr(self, "stt_cool", {})
            now = time.time()   # the ones resting after a failure go last, not out: a dropped line is worse than a slow one
            for p in sorted(order, key=lambda p: now < self.stt_cool.get(str(p), 0)):
                try:
                    if p == "groq": r = self.groq_ask(w, prompt, len(order) > 1)
                    else: audio = audio or stt.wav(w); r = p(audio, prompt, hint)
                    self.groq_status(None, str(p))
                    telemetry.quietly(lambda: telemetry.note("stt", provider=telemetry.stt_kind(p),   # never fails the line
                                                             ms=telemetry.within(round(len(w) * 1000 / SR), telemetry.STT_MS)))
                    return r
                except Exception as err:
                    e = err
                    # out of requests (429) is Groq's own business (groq_out); anything else rests it while another can
                    # take the utterances, and the next one in line takes this one
                    if len(order) > 1 and getattr(err, "code", None) != 429 and now >= self.stt_cool.get(str(p), 0):
                        self.stt_cool[str(p)] = time.time() + STT_COOL
                        print(f"         (STT failed: {p}: {type(err).__name__}: {str(err)[:120]}; resting it {STT_COOL} s)")
            self.groq_status(e)
            print(f"         ({'Groq' if order == ['groq'] else 'STT'} failed: {type(e).__name__}: {str(e)[:120]}"
                  f"{'; transcribing here' if self.whisper else '; utterance dropped'})")
            if not self.whisper: return {"segments": []}
        return self.whisper.transcribe(w.astype(np.float32) / 32768, path_or_hf_repo=WHISPER, language="en",
                                       initial_prompt=prompt, condition_on_previous_text=False, temperature=0.0)

    def groq_ask(self, w, prompt, others=False):
        """Groq's models in groq_order: a 429 hands the utterance to the other model at once; anything else (a timeout,
        an outage) is raised, with no second Groq request: a late line is worse. With `others` to turn to, models out
        of requests aren't asked until their wait is over."""
        e = None
        for model in self.groq_order(others):
            try: return self.groq_transcribe(w, prompt, model)
            except Exception as err:
                if getattr(err, "code", None) != 429: raise
                e = err; self.groq_out(model, getattr(err, "headers", None))   # out of requests: the other model has its own
        raise e or urllib.error.HTTPError(GROQ, 429, "both Groq models are out of requests for now", {}, None)

    def groq_status(self, error, via="groq"):
        """logs/groq.json for machine/fly_watchdog.py: utterances in a row nothing could transcribe, the last error, how
        many of Groq's day of requests are left (groq_budget), the order tried (LOTUS_STT), and how many utterances
        each has transcribed since Lotus started (`used`, for what the providers cost). Written on every failure, on
        the first success after one, and at most once a minute otherwise."""
        fails = getattr(self, "groq_fails", 0)
        if error is None: self.stt_used = getattr(self, "stt_used", collections.Counter()); self.stt_used[via] += 1
        if error is None and not fails and time.time() - getattr(self, "groq_wrote", 0) < 60: return
        self.groq_fails, self.groq_wrote = (fails + 1 if error is not None else 0), time.time()
        left, limit = getattr(self, "groq_left", {}), getattr(self, "groq_limit", {})
        rec = {"fails": self.groq_fails, "at": time.time(), "error": f"{type(error).__name__}: {str(error)[:200]}" if error else None,
               "left": round(sum(self.groq_now(m) for m in left)) if left else None, "limit": sum(limit.values()) if limit else None, "models": left,
               "order": [str(p) for p in self.order], "used": getattr(self, "stt_used", {})}
        p = os.path.join(HERE, "logs", "groq.json")
        try:
            with open(p + ".tmp", "w") as f: json.dump(rec, f)
            os.replace(p + ".tmp", p)
        except OSError: pass

    def groq_order(self, others=False):
        """The models to try for this utterance, best first: turbo while it has over GROQ_SPARE of its day left, else
        whichever has more requests left; one that just refused (groq_out) goes last until its wait is over. A model
        Groq hasn't answered for yet counts as full. With `others` to turn to (LOTUS_STT), one that refused is skipped
        instead."""
        left, limit, wait = getattr(self, "groq_left", {}), getattr(self, "groq_limit", {}), getattr(self, "groq_wait", {})
        share = lambda m: self.groq_now(m) / max(limit.get(m, 1), 1) if m in left else 1.0
        order = list(GROQ_MODELS) if share(GROQ_MODEL) > GROQ_SPARE else sorted(GROQ_MODELS, key=lambda m: -share(m))
        if others: return [m for m in order if time.time() >= wait.get(m, 0)]
        return sorted(order, key=lambda m: time.time() < wait.get(m, 0))   # stable: only moves the ones that are out

    def groq_now(self, model):
        """A model's requests left now: what Groq last said, plus what has refilled since (its day's limit, evenly over
        24 h). Lotus only hears a model's count from that model's own answers, so without this a turbo last seen
        nearly empty would stay second choice until large-v3 had been run down to the same number."""
        left, limit = self.groq_left[model], self.groq_limit.get(model, 0)
        return min(limit, left + (time.time() - getattr(self, "groq_seen", {}).get(model, time.time())) * limit / 86400)

    def groq_out(self, model, headers):
        """A 429: this model is out of requests (its day's, or its 20 a minute) for as long as Groq says, at most a minute."""
        try: wait = float((headers or {}).get("retry-after") or 5)
        except (TypeError, ValueError): wait = 5
        self.groq_wait = {**getattr(self, "groq_wait", {}), model: time.time() + min(max(wait, 1), 60)}

    def groq_transcribe(self, w, prompt, model=GROQ_MODEL):
        """The utterance as a 16 kHz WAV to Groq; its verbose_json has the same segment fields as mlx_whisper
        (text, start, end, no_speech_prob, compression_ratio, avg_logprob). No retries: a late line is worse than
        the mini doing it."""
        body, ct = stt.multipart({"model": model, "language": "en", "prompt": prompt, "response_format": "verbose_json",
                                  "temperature": "0"}, stt.wav(w))
        req = urllib.request.Request(GROQ, body, {"Authorization": f"Bearer {self.groq}", "User-Agent": "lotus", "Content-Type": ct})
        with urllib.request.urlopen(req, timeout=GROQ_TIMEOUT) as r:
            self.groq_budget(model, r.headers); return json.load(r)

    def groq_budget(self, model, headers):
        """Groq says with every answer how many of that model's day of requests are left (one per utterance; they refill
        evenly over 24 h). On 2026-11-18 turbo's ran out at 00:37 and 163 utterances were dropped before anyone knew.
        Said in the log when under a tenth is left across the models, at most every 10 min."""
        try: left, limit = int(headers["x-ratelimit-remaining-requests"]), int(headers["x-ratelimit-limit-requests"])
        except (KeyError, TypeError, ValueError): return
        self.groq_left, self.groq_limit = {**getattr(self, "groq_left", {}), model: left}, {**getattr(self, "groq_limit", {}), model: limit}
        self.groq_seen = {**getattr(self, "groq_seen", {}), model: time.time()}
        known = [m for m in GROQ_MODELS if m in self.groq_left]
        left, limit = round(sum(self.groq_now(m) for m in known)), sum(self.groq_limit[m] for m in known)
        if len(known) == len(GROQ_MODELS) and left * 10 < limit and time.time() - getattr(self, "groq_warned", 0) >= 600:
            self.groq_warned = time.time()
            then = list(self.order[self.order.index("groq") + 1:]) if "groq" in self.order else []
            print(f"         (Groq: {left} of the day's {limit} requests left; when they run out, "
                  f"{then[0].name + ' takes over' if then else 'what is said is dropped'})")

    def lines(self, w, v, stale=None):
        """`stale`: set once these early lines won't be used (drop_ahead). Whisper, then a voiceprint for each segment: one line per run of segments by the same voice (an
        utterance can hold several people). Times are samples from the utterance's start."""
        lines = []
        for s in self.transcribe(w).get("segments") or []:
            text = s["text"].strip()
            # Whisper's own reliability scores: noise and repetition loops are dropped
            if (not text or s.get("no_speech_prob", 0) > 0.6 or s.get("compression_ratio", 0) > 2.4
                    or s.get("avg_logprob", 0) < -1.0): continue
            a, b = int(s["start"] * SR), min(int(s["end"] * SR), len(v))
            who = self.spk.identify(v[a:b]) if self.spk else {"name": None}
            known = who.get("pid") or who["name"]   # speaker.voice_key
            if lines and known and known == (lines[-1]["id"].get("pid") or lines[-1]["who"]):
                lines[-1]["text"] += " " + text; lines[-1]["end"] = b
            else:
                lines.append({"who": who["name"], "text": text, "start": a, "end": b, "id": who})
        if len(lines) == 1 and not (lines[0]["id"].get("pid") or lines[0]["who"]) and GHOST.fullmatch(lines[0]["text"]): return []
        # a piece its first 3 s left unnamed gets a longer look, beside whatever comes next. Nothing is looked at twice while recording is paused
        if self.looks and self.room.mute_level() != "recording" and not (stale and stale.is_set()):
            for ln in lines:
                if voicelevels.read(ln["id"], (ln["end"] - ln["start"]) / SR).due: ln["look"] = self.looks.start(v[ln["start"]:ln["end"]], ln["id"])
        return lines

    def clock(self, n=None):
        return self.t0 + datetime.timedelta(seconds=(self.n if n is None else n) / SR)

    def feed(self, ch0, ch1):
        ch0, ch1 = np.concatenate([self.rest0, ch0]), np.concatenate([self.rest1, ch1])
        k = len(ch0) // FRAME * FRAME
        self.rest0, self.rest1 = ch0[k:], ch1[k:]   # blocks needn't be whole frames; carry the remainder over
        for i in range(0, k, FRAME):
            f0, f1 = ch0[i:i + FRAME], ch1[i:i + FRAME]
            self.n += FRAME
            speech, own = self.vad.is_speech(f0), self.ownvoice()
            if own: own.hear(f0, speech, time.time())
            if speech:
                if not self.words:                   # the VAD is sure a few frames late: keep the onset ("Hey Lotus")
                    self.words, self.voice = [p[0] for p in self.pre], [p[1] for p in self.pre]
                    self.spoken, self.reply_from, self.own_at = [], 0, set()
                    self.over_lotus = {"over": "began"} if own and (self.room.speaking or own.trails()) else {}
                self.words.append(f0); self.voice.append(f1); self.quiet = 0; self.heard += 1   # heard: speech frames
                self.spoken.append(len(self.words) - 1)
                self.room.voice_at = time.time()      # Room.clear: when the room last had speech in it
                self.drop_ahead()   # they kept talking: the early lines are stale
                if self.room.speaking or own and own.trails(): self.talk_over()
            elif not self.words:
                self.pre.append((f0, f1))
            else:
                self.words.append(f0); self.voice.append(f1); self.quiet += 1
                if self.lookahead and self.quiet == round(AHEAD * SR / FRAME):
                    self.stale = threading.Event(); self.ahead = self.worker.submit(self.lines, *self.without_own(), self.stale)
            if self.words and (self.quiet * FRAME >= HANG * SR or len(self.words) * FRAME >= MAX_UTT * SR):
                self.utterance(*self.without_own())
                self.words, self.voice, self.quiet, self.heard = [], [], 0, 0
            self.hand_over()
            self.room.transcribing = bool(self.queued)   # Room.clear: an utterance has ended but its lines aren't in yet
            if self.last_end is not None and not self.words and (self.n - self.last_end) / SR >= CONV_GAP:
                self.close()
            if getattr(self, "guests", None): self.guests.expire()   # the visit is over: guests' voice vectors go

    def gap(self, samples):
        """No audio for `samples` (the room away while this machine was suspended or starved): the open utterance ends as
        if the room fell quiet, and the clock moves on without running the VAD over silence (live, past CATCH_UP_S)."""
        if self.words:
            self.utterance(*self.without_own())
            self.words, self.voice, self.quiet, self.heard = [], [], 0, 0
        self.pre.clear()
        self.n += samples
        self.hand_over()
        self.room.transcribing = bool(self.queued)
        if self.last_end is not None and (self.n - self.last_end) / SR >= CONV_GAP: self.close()
        if getattr(self, "guests", None): self.guests.expire()

    def talk_over(self):
        """A speech frame while Lotus speaks. Counted from when this reply began, not from the utterance's start: Lotus
        may begin 0.4 s into a pause, with the utterance still open (it ends at HANG), and the old test (the utterance's
        9th speech frame falling while Lotus speaks) could then never be met. 16 of 102 replies began that way. Also just after,
        through a page that lets Lotus's voice through: the mic hears the end of it a little later, and it's no one's line."""
        r, own = self.room, self.ownvoice()
        if r.speaking and r.spoke_at != self.over_at:
            self.over, self.over_at, self.over_done, self.reply_from = 0, r.spoke_at, False, len(self.words) - 1
            if own: own.begin()
        if self.over_done: return
        self.over += 1
        began = r.mouth.t_first                    # this reply's first audio, None until it's made
        look = bool(r.mouth.board) and (began is None or time.time() - began <= LOOK)
        need = round((LOOK_OVER if look else OVER) * SR / FRAME)
        mine = own.judge(self.over, need) if own else 0 if self.over >= need else None
        if mine:
            self.over = 0; self.mine(mine)
            if r.speaking: r.heard_itself(own.score)
        elif mine == 0:
            if r.talked_over(look):
                self.over_done = True
                if own and self.over_lotus: self.over_lotus = {"over": "stopped", "match": round(own.score, 1)}
            else: self.over = 0      # ignored while the board re-learns its echo: later speech still counts

    def ownvoice(self):
        """Through a room page, whether what it hears is Lotus's own voice (ownvoice.OwnVoice); None on a board, USB or the Mac."""
        return getattr(self.wifi, "own", None)

    def mine(self, frames):
        """The last `frames` were Lotus's own voice: to the open utterance they're silence, so they don't become a line of
        someone's, nor run into the answer someone gives right after. With nobody's words in it there's no utterance; the last
        KEEP frames stay as the start of the next one, for someone who has just begun."""
        a = max(len(self.words) - frames, self.reply_from)   # what was said before the reply began stays
        self.spoken = [i for i in self.spoken if i < a]
        if not self.spoken:
            self.pre.clear(); self.pre.extend(zip(self.words[-KEEP:], self.voice[-KEEP:]))
            self.words, self.voice, self.quiet, self.heard = [], [], 0, 0
            return
        self.own_at.update(range(a, len(self.words)))
        self.quiet = len(self.words) - 1 - self.spoken[-1]

    def without_own(self):
        """The open utterance's two channels for Whisper, with Lotus's own voice (mine) as silence, wherever in it that was. The KEEP
        frames before someone speaks again stay: they may be the start of it. A few speech frames after it are its last syllable,
        too short for two looks (ownvoice)."""
        gone = set(self.own_at)
        if gone:
            end = max(gone); after = {j for j in self.spoken if j > end}
            if len(after) < ownvoice.EVERY * ownvoice.ODD: gone |= after
            theirs = set(self.spoken) - gone
            gone = {i for i in gone if not any(j in theirs for j in range(i + 1, i + KEEP + 1))}
        return tuple(np.concatenate([np.zeros_like(f) if i in gone else f for i, f in enumerate(x)]) for x in (self.words, self.voice))

    def drop_ahead(self):
        """The early lines aren't used, nor the long looks they started: those would hold up, or push out, the ones that are."""
        f, self.ahead = self.ahead, None
        if not f: return
        self.stale.set(); f.cancel()
        f.add_done_callback(lambda f: None if f.cancelled() or f.exception() else [ln["look"].cancel() for ln in f.result() if ln.get("look")])

    def utterance(self, w, v):
        speech, own = w[: len(w) - self.quiet * FRAME], self.over_lotus and self.ownvoice()
        # over Lotus, through a page that lets its voice through, a blip is the edge of one of its own words: too short for two looks
        if len(speech) < MIN_UTT * SR or own and own.leaky and len(self.spoken) < ownvoice.EVERY * ownvoice.ODD:
            self.drop_ahead()
            return
        # time.time(): the pause that ended the utterance was just detected
        f = self.ahead or self.worker.submit(self.lines, w, v)
        f.add_done_callback(lambda f: setattr(f, "t_done", time.time()))   # when Whisper finished, for the timing log
        # the device it was heard through, not whichever has the room once Whisper is done; and whether it was over Lotus (Room.echo)
        self.queued.append((self.n - len(w), time.time(), f, self.wifi and self.wifi.device, self.over_lotus))
        self.ahead = None

    def hand_over(self, wait=False):
        """Lines go to Lotus in order as each utterance's Whisper finishes, while the audio keeps being read: on the
        mini, waiting for Whisper here stalled the audio, so a quick reply after someone spoke was heard up to 4 s late."""
        while self.queued and (wait or self.queued[0][2].done()):
            start, t_heard, f, device, over = self.queued.popleft()
            if not (lines := f.result()): continue   # nothing Whisper kept: its times aren't when anyone last spoke
            self.t_heard = t_heard
            # wall-clock stamps for the timing log (Room.stamp): speech ended HANG before the pause was seen
            self.room.stamp({"end": self.t_heard - HANG, "pause": self.t_heard,
                             "asr": max(getattr(f, "t_done", time.time()), self.t_heard), "handed": time.time()})
            # another line that is Lotus's words makes it likely that "Off the record." is too; someone's own next sentence doesn't
            mine = [len(lines) > 1 and self.room.echo_share(ln)[1] >= 0.7 for ln in lines]
            for i, ln in enumerate(lines): self.line(start, ln, device, over, alone=not any(mine[:i] + mine[i + 1:]))

    def line(self, start, ln, device=None, over=None, alone=True):
        who, text, t = ln["id"], ln["text"], self.clock(start + ln["start"])
        if self.last_end is None:
            self.conv = f"{t:%Y%m%d-%H%M%S}"   # id: when it opened
            print(f"\n=== conversation {self.conv} opens at {t:%H:%M:%S}")
        self.last_end = self.n
        dur, look, long = (ln["end"] - ln["start"]) / SR, ln.get("look"), None
        if look and self.room.mute_level() == "recording": look.cancel(); look = None   # paused since it began
        if look and look.done() and not look.cancelled() and not look.exception(): long, look = look.result(), None   # in time: the line goes by it
        if long and voicelevels.known(long[0]): who, ln = {**long[0], "emb": who.get("emb")}, {**ln, "who": long[0]["name"]}
        rec = {"t": t.isoformat(timespec="seconds"), "conv": self.conv, "who": ln["who"], "text": text, "dur": round(dur, 2),
               "top": who.get("top"), "lead": who.get("lead"), "spread": who.get("spread"), "scores": who.get("scores")}
        if who.get("pid"): rec["pid"] = who["pid"]   # who it is, whatever they're called: what's done for someone goes by this
        if holds(self.room): rec.update(near=who.get("near"), enrolled=who.get("enrolled"))   # whose voice is closest, sure or not (speaker.likely)
        if device: rec["device"], rec["device_kind"] = device["name"], device["kind"]   # what it was heard through (Room's note)
        rec.update(over or {})   # through a page: it began while Lotus spoke, and whether it stopped it (Room.echo)
        # A request to go off the record is decided here, once, and goes to Room with the line: Room's own thread may not have
        # had the name said just before it yet, and by the time it has the request, other words may have come between.
        begins, ends, ask, went_on = start + ln["start"], start + ln["end"], None, False
        if listener.mutes.off_record(text, called=True):
            called = self.called_at is not None and begins - self.called_at <= listener.NAME_MAX_S * SR
            ended = min(self.t_heard - HANG, time.time() - (self.n - ends) / SR)   # by the clock on the wall: was it Lotus's own voice?
            if ask := self.room.asks_off_record(rec, called, ended, alone):
                went_on = bool(re.search(r"\w", text[ask[1]:]))   # in the same breath: off the record already, the words and the voice
                text = rec["text"] = text[:ask[1]].rstrip()
        if listener.mutes.CALLED.search(text): self.called_at = ends
        muted, voice = self.room.mute_level(), None
        # A guest label rides beside `who`, which stays None: only partners' voiceprints open conversations, wake Lotus
        # on a call or feed refresh.py. Not while recording is paused: nothing of those lines is kept.
        if getattr(self, "guests", None) and muted != "recording" and not went_on:
            if getattr(self, "spk", None): self.guests.partners = self.spk.names   # as the last sync has them
            ref = self.n_line + 1   # t is rounded to the second and can be shared by two lines
            if g := self.guests.assign(self.conv, who.get("emb"), dur, listener.voice_key(rec), who.get("value"), ref=ref): rec["guest"] = g
            if self.guests.candidate: rec["guest_line"] = ref
            if self.guests.from_lines: rec["guest_from"] = self.guests.from_lines
            if self.guests.new:
                rec["guest_new"] = self.guests.new
                if holds(self.room): guest_number(self.guests.n)
            voice = self.guests.joined
            if self.guests.was: rec["was"] = self.guests.was   # "Guest 2" until this line: a remembered guest, recognised (store.rows)
            if w := self.guests.would: rec["conv_who"] = dict(zip(self.spk.ids, self.spk.names)).get(w, w)   # conversation naming, log only: who stays None
            if w and w in self.spk.ids and holds(self.room): rec["conv_pid"] = w
        if self.odds and not ask and muted != "recording" and (heard := self.odds.line(self.conv, t, long[0] if long else who, voice, bool(long))):   # never off the record, nor the request itself
            if holds(self.room) or self.odds.written(heard.note): rec["odds"] = heard.note   # nothing reads it. Where Room writes the line, it's filled in then (at_writing)
            if look: look.add_done_callback(lambda f: self.room.mute_level() == "recording" or self.odds.looked(heard, f))   # before Room's, which writes the line
        if self.looks and not went_on and muted != "recording":
            voicelevels.shown(rec, voicelevels.read(who, dur, long and long[0], speaker.likely(rec)))
        elif look: look.cancel(); look = None   # off the record: the voice isn't looked at again
        if muted and not ask and self.room.names_lotus(rec):
            if self.room.off_record(): text = rec["text"] = text[listener.WAKE.search(text).start():]   # what came before its name was off the record
            muted = None                                        # this line wakes Lotus (Room.on_line): it's kept, so
                                                                # the conversation it opens has it in the transcript store
        if muted: rec["muted"] = True           # left out of the transcript store (store.lines)
        if muted != "recording" and holds(self.room):   # a paired machine: Room writes a line once it's
            with open(os.path.join(HERE, "logs", "heard"), "w"): pass             # its person's to have; only that the room spoke is
        elif muted != "recording":              # noted now (machine/idle.py). Paused recording: nothing written or printed; Room only checks it for "Lotus"
            print(f"{t:%H:%M:%S} {ln['who'] or rec.get('guest') or 'Unknown':7} {text}   [{who.get('top')}/{who.get('spread')}, {dur:.1f}s]"
                  f"  ({time.time() - self.t_heard:.1f}s after the pause)")
            with open(os.path.join(HERE, "logs", f"lines-{t:%Y%m%d}.jsonl"), "a") as f:
                f.write(json.dumps(rec) + "\n")
        self.n_line += 1
        if look or long: self.room.line({**rec, "off_record": ask, "n": self.n_line}, look=look, took=long and long[1])
        else: self.room.line({**rec, "off_record": ask})
        if muted != "recording" and not went_on:   # after Room has the line: neither may delay a reply
            try:
                # an enrolled person's named line only, and no vector of one that took a long look: its first 3 s didn't match, or someone else began it
                speaker.save_vector(t, ln["who"], dur, None if long else who.get("emb"), pid=who.get("pid"))
                improve.keep(rec)                                         # only if they opted in: their own lines
            except OSError as e: print(f"         (line vectors / improve store not saved: {e})")
        # Whisper's context is the conversation, and a paused recording has none: nobody is talking to Lotus. On
        # 2026-11-17 a paused call's own lines went in, one invented "Lotus." seeded the next, and within minutes every
        # utterance came out "Lotus. Lotus. Lotus." (replayed, even a partner's clear sentence did). A line of only
        # the vocabulary's own words is how Whisper copies its prompt, and tells the next one nothing, so it isn't fed back.
        if muted != "recording" and not echo(text): self.said.append(text)

    def close(self):
        self.hand_over(wait=True)
        if self.last_end is None: return
        print(f"=== conversation {self.conv} over at {self.clock(self.last_end):%H:%M:%S}\n")
        self.said.clear()
        if getattr(self, "guests", None):
            event = {"at": datetime.datetime.now().isoformat(timespec="seconds"), "kind": "guests", "conv": self.conv,
                     **self.guests.summary(self.conv)}
            try:
                with open(os.path.join(HERE, "logs", f"listener-{listener.day():%Y%m%d}.jsonl"), "a") as f: f.write(json.dumps(event) + "\n")
            except OSError as e: print(f"         (guest summary not saved: {e})")
            finally: self.guests.expire()   # kept for the visit, not the conversation (speaker.GUEST_VISIT_S)
        self.room.end()
        self.last_end = None


def wait_for_board(sd, sleep=time.sleep, now=time.time):
    """Waits here until the board is on USB, instead of exiting: launchd restarted Lotus every ~10 s for 43 hours
    (Nov 3 to 5, ~15,000 restarts) while the board was gone. Each look rescans the devices (PortAudio lists them once,
    at start-up). logs/board.json says since when it's missing; the watchdog pages the alerts channel after a few minutes."""
    status, since, wait = os.path.join(HERE, "logs", "board.json"), None, BOARD_WAIT[0]
    with contextlib.suppress(Exception):   # a restart while it's still missing keeps the original time, so the page still comes
        with open(status) as f: b = json.load(f)
        if now() - b["checked"] <= 300: since = b["missing_since"]
    while True:
        if any("reSpeaker" in d["name"] and d["max_input_channels"] for d in sd.query_devices()):
            if since is not None:
                print(f"the board is back after {(now() - since) / 60:.1f} min")
                with contextlib.suppress(FileNotFoundError): os.remove(status)
            return
        if since is None: since = now()
        if wait == BOARD_WAIT[0]: print("the board isn't on USB; waiting for it (logs/board.json)")
        os.makedirs(os.path.dirname(status), exist_ok=True)
        with open(status, "w") as f: json.dump({"missing_since": since, "checked": now()}, f)
        sleep(wait); wait = min(wait * 2, BOARD_WAIT[1])
        sd._terminate(); sd._initialize()   # rescan: a board plugged back in only shows up in a new device list


STOP_S = 5   # after SIGINT, listen.py is gone within this long, whatever is mid-turn (a brain call, a voice still being made)


def stacks_on_sigusr1():
    """SIGUSR1 writes every thread's stack to logs/listen-stacks.log (faulthandler: it works even when Python itself is
    stuck), so a hung Lotus says where. relay_bridge.py sends it before restarting a hung one; anyone can by hand:
    kill -USR1 <listen.py's pid>."""
    import faulthandler, signal
    global STACKS
    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    STACKS = open(os.path.join(HERE, "logs", "listen-stacks.log"), "a")   # kept open: faulthandler writes to it as is
    faulthandler.register(signal.SIGUSR1, file=STACKS, all_threads=True)


def stop_on_sigint():
    """SIGINT is how Lotus is asked to stop (a sign-in finishing, the bridge restarting a hung one, a Mac's Ctrl-C): it
    stops cleanly if it can, and exits within STOP_S whatever (2026-12-04: a hosted Lotus hung after a restart was asked,
    alive but deaf, until someone killed it). A shell starts a background job with SIGINT ignored, and Python keeps that,
    so the handler is set here outright."""
    import signal, threading
    def stop(*_):
        t = threading.Timer(STOP_S, lambda: (print(f"still stopping after {STOP_S} s; exiting now", flush=True), os._exit(0)))
        t.daemon = True; t.start()
        raise KeyboardInterrupt
    signal.signal(signal.SIGINT, stop)


def live():
    import sounddevice as sd
    mode = os.environ.get("LOTUS_BOARD")
    wifi = __import__("board").Wifi(int(os.environ.get("LOTUS_BOARD_PORT") or 7860)) if mode == "wifi" else None   # else the board on USB, or no board (mac.py)
    mac = __import__("mac").Mac(sd, SR) if mode == "mac" else None
    if not wifi and not mac: wait_for_board(sd)
    q = wifi.mic if wifi else queue.Queue()
    if KEEP_AUDIO: os.makedirs(os.path.join(HERE, "recordings"), exist_ok=True)
    lis = Listener(datetime.datetime.now(), listener.Room(wifi), wifi)
    if mac:
        mac.room = lis.room
        # Room.echo drops an unnamed line made mostly of Lotus's recent words, for the board's echo canceller re-learning.
        # Behind the gate Lotus's voice can't reach what's heard, and with no voiceprints every line is unnamed, so it
        # would only eat short answers ("Do it." after "Shall I do it?"). With headphones (a guess from the device's
        # name) it stays, in case they were speakers after all.
        if mac.gate: lis.room.echo = lambda ln: False

    def new_file():
        w = wave.open(os.path.join(HERE, "recordings", f"listen-{lis.clock():%Y%m%d-%H%M%S}.wav"), "wb")
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
        return w, lis.n
    rec = since = None
    heard_at = 0.0
    def heard():   # the watchdog's hearing check
        nonlocal heard_at
        if time.time() - heard_at >= 10:
            heard_at = time.time()
            with contextlib.suppress(OSError): open(ALIVE, "w").close()
    print(f"listening on {mac.describe() if mac else 'the board'} (Ctrl-C to stop); conversations end after {CONV_GAP}s of silence")
    with contextlib.nullcontext() if wifi else mac.stream(q, FRAME) if mac else sd.InputStream(device="reSpeaker", samplerate=SR, channels=6, dtype="int16",
                        blocksize=FRAME, callback=lambda x, *_: q.put(x[:, :2].copy())):   # a pause is seen within a frame
        lis.t0 = datetime.datetime.now()   # the audio clock starts with the stream, not before the models load
        try:
            beat_at = 0.0
            while True:
                if time.time() - beat_at >= BEAT_S:
                    beat_at = time.time()
                    with contextlib.suppress(OSError): open(BEAT, "w").close()
                try: x = q.get(timeout=1 if wifi else 5)
                except queue.Empty:
                    if not wifi:   # the board stopped sending (unplugged, or re-clocked under us): exit, launchd restarts
                        raise SystemExit(f"no audio from {'the mic' if mac else 'the board'} for 5 s; exiting so Lotus restarts instead of sitting deaf")
                    # The Wi-Fi board is away (rebooting, out of range): fill silence so the clock keeps up with real time, but
                    # only past LATE_S. Audio from Fly arrives in bursts, and a burst after a full second of silence was
                    # added put the clock that much ahead each time: 30 s ahead within an hour on 2026-11-17.
                    behind = (datetime.datetime.now() - lis.t0).total_seconds() - lis.n / SR - LATE_S
                    if behind < FRAME / SR: heard(); continue   # a Wi-Fi board away isn't an alarm: rooms come and go
                    if behind > CATCH_UP_S:   # a suspend or a stall: the clock moves on, no made-up silence to listen to
                        print(f"         (no audio for {behind:.0f} s: the audio clock moves on)")
                        lis.gap(int(behind * SR) // FRAME * FRAME)
                        if rec: rec.close(); rec = None
                        continue
                    x = np.zeros(int(behind * SR) // FRAME * FRAME or FRAME, np.int16)
                if mac: mac.check()
                if x.ndim == 1: x = np.stack([x, x], 1)   # one channel: both roles (board.py hands Wi-Fi audio over as two)
                if lis.room.mute_level() == "recording":
                    # paused: the file is closed now, so archive.py can pack it (it packs a WAV untouched for 10
                    # minutes, and one still open would lose what's written after), and a new one opens on resume
                    if rec: rec.close(); rec = None
                elif KEEP_AUDIO and not holds(lis.room):   # a paired machine's owner may not have been there for it
                    if rec is None: rec, since = new_file()
                    rec.writeframes(x.tobytes())
                lis.feed(x[:, 0].copy(), x[:, 1].copy())
                heard()   # only once it got through: a crash on every frame, restarted each time, isn't hearing
                if rec and (lis.n - since) / SR >= FILE_S:
                    rec.close(); rec, since = new_file()
        except KeyboardInterrupt:
            pass
    if rec: rec.close()
    lis.close()


if __name__ == "__main__":
    stop_on_sigint(); stacks_on_sigusr1()
    telemetry.note("restart", why="start")   # every start, on a hosted machine: a crash loop shows as many a day
    live()
