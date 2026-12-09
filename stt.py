"""Where an utterance is transcribed, in order (listen.Listener.transcribe): Groq's Whisper and the providers here.

    LOTUS_STT=groq,deepgram               # comma-separated, first choice first. Unset: groq when LOTUS_WHISPER=groq,
                                           # else mlx-whisper on this Mac (the behaviour before Dec 3 2026)

  groq         Whisper large-v3-turbo, then large-v3, on Groq (GROQ_API_KEY): free plan 2,000 requests a day per model
  deepgram     Nova-3 on Deepgram (DEEPGRAM_API_KEY), given the vocabulary as keyterms; sent with mip_opt_out, so
               Deepgram keeps nothing past the request
  openai       gpt-transcribe on OpenAI (OPENAI_API_KEY); OpenAI keeps no transcription audio for abuse monitoring
  openrouter   a model through OpenRouter (OPENROUTER_API_KEY), held to endpoints that keep nothing (zdr): by default
               Whisper large-v3-turbo on Groq. LOTUS_STT_OPENROUTER_MODEL picks another (e.g. elevenlabs/scribe-v2),
               LOTUS_STT_OPENROUTER_PROVIDERS the hosts allowed (comma-separated; default groq for Whisper, any else)
  cloudflare   Whisper large-v3-turbo on Workers AI (CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_API_TOKEN with Workers AI), which
               Cloudflare says keeps nothing
  whisper      an OpenAI-compatible Whisper server you run (LOTUS_STT_WHISPER_URL, optional LOTUS_STT_WHISPER_KEY and
               LOTUS_STT_WHISPER_MODEL), e.g. faster-whisper on your own GPU

Each is tried in turn; one that times out or fails goes last for STT_COOL s, so every line doesn't wait out its timeout
first, but is still asked before a line is dropped. mlx-whisper, where it's installed, comes after all of them.
LOTUS_STT_TIMEOUT_<NAME> (seconds) overrides a provider's timeout, which is set from the worst answer measured from a
cloud machine on Dec 3 2026. Each answers like mlx_whisper: {"segments": [{"text", "start", "end", ...}]}, with
Whisper's own scores (no_speech_prob, compression_ratio, avg_logprob) where the provider gives them, so
listen.Listener.lines treats every provider's lines the same way.
"""
import base64, io, json, os, urllib.parse, urllib.request, uuid, wave

SR = 16000


def wav(w):
    """16-bit samples as a 16 kHz mono WAV file."""
    b = io.BytesIO()
    with wave.open(b, "wb") as f: f.setnchannels(1); f.setsampwidth(2); f.setframerate(SR); f.writeframes(w.tobytes())
    return b.getvalue()


def multipart(fields, audio):
    """(body, content type) for an OpenAI-style transcription request: the fields, then the WAV as "file"."""
    k = uuid.uuid4().hex
    body = b"".join(f'--{k}\r\nContent-Disposition: form-data; name="{n}"\r\n\r\n{v}\r\n'.encode() for n, v in fields.items())
    body += (f'--{k}\r\nContent-Disposition: form-data; name="file"; filename="u.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode()
             + audio + f"\r\n--{k}--\r\n".encode())
    return body, f"multipart/form-data; boundary={k}"


def post(url, body, headers, timeout):
    with urllib.request.urlopen(urllib.request.Request(url, body, {"User-Agent": "lotus", **headers}), timeout=timeout) as r:
        return json.load(r)


def names(hint):
    """The vocabulary's terms ("Ana, Ben, Acme, Lotus." -> ["Ana", "Ben", "Acme", "Lotus"]): keyterms for a provider that
    takes a word list rather than Whisper's free-text prompt."""
    return [t.strip() for t in hint.rstrip(".").split(",") if t.strip()]


class Provider:
    """One transcription service. __call__(audio WAV bytes, prompt, hint) -> {"segments": [...]}; raises on failure (an
    HTTP error keeps urllib's .code and .headers, so a 429 reads the same as Groq's). `needs`: the settings it can't run
    without, checked at start."""
    name, timeout, needs = "", 3.0, ()

    def __init__(self, env):
        missing = [k for k in self.needs if not env.get(k)]
        if missing: raise SystemExit(f"LOTUS_STT has {self.name} but {' and '.join(missing)} {'is' if len(missing) == 1 else 'are'} not set")
        self.env = {k: env[k] for k in self.needs}
        self.timeout = float(env.get(f"LOTUS_STT_TIMEOUT_{self.name.upper()}") or self.timeout)

    def __repr__(self): return self.name


def openai_style(url, key, fields, audio, timeout):
    """An OpenAI-compatible /audio/transcriptions request: the fields and the WAV as multipart, the key as a bearer."""
    body, ct = multipart(fields, audio)
    return post(url, body, {"Content-Type": ct, **({"Authorization": f"Bearer {key}"} if key else {})}, timeout)


class SelfHosted(Provider):
    """A Whisper server of your own that speaks OpenAI's API, asked for verbose_json: segments with Whisper's own scores."""
    name, timeout, needs = "whisper", 2.5, ("LOTUS_STT_WHISPER_URL",)

    def __init__(self, env):
        super().__init__(env)
        self.key, self.model = env.get("LOTUS_STT_WHISPER_KEY"), env.get("LOTUS_STT_WHISPER_MODEL") or "whisper-large-v3-turbo"

    def __call__(self, audio, prompt, hint):
        return openai_style(self.env["LOTUS_STT_WHISPER_URL"], self.key, {"model": self.model, "language": "en", "prompt": prompt,
                            "response_format": "verbose_json", "temperature": "0"}, audio, self.timeout)


class OpenAI(Provider):
    """gpt-transcribe (gpt-4o-mini-transcribe and whisper-1 shut down Feb 26 2027): takes the prompt, but answers with
    text only (no segments, times or scores), so the utterance is one segment and one voiceprint."""
    name, timeout, needs = "openai", 2.5, ("OPENAI_API_KEY",)     # its worst from Fly: 1.52 s

    def __init__(self, env):
        super().__init__(env)
        self.model = env.get("LOTUS_STT_OPENAI_MODEL") or "gpt-transcribe"

    def __call__(self, audio, prompt, hint):
        text = openai_style("https://api.openai.com/v1/audio/transcriptions", self.env["OPENAI_API_KEY"], {"model": self.model,
                            "language": "en", "prompt": prompt, "response_format": "json"}, audio, self.timeout).get("text") or ""
        return {"segments": [{"text": text, "start": 0.0, "end": (len(audio) - 44) / 2 / SR}] if text.strip() else []}


class Deepgram(Provider):
    """Nova-3, given the vocabulary as keyterms (it takes no free-text prompt, so not the conversation). Its utterances
    are the segments; it has no no_speech_prob, so a low-confidence one is dropped here instead. On 34 clips of room noise
    (Dec 3 2026) it wrote nothing for 29 and one word for the rest (confidence 0.32-0.87); speech went as low as 0.40,
    a whole request to Lotus among it at 0.48, so the cut only drops what's below every speech segment seen."""
    name, timeout, needs, MIN_CONF = "deepgram", 1.5, ("DEEPGRAM_API_KEY",), 0.35      # its worst from Fly: 0.78 s

    def __call__(self, audio, prompt, hint):
        q = [("model", "nova-3"), ("language", "en"), ("smart_format", "true"), ("utterances", "true"), ("mip_opt_out", "true")]
        q += [("keyterm", t) for t in names(hint)]
        j = post("https://api.deepgram.com/v1/listen?" + urllib.parse.urlencode(q), audio,
                 {"Content-Type": "audio/wav", "Authorization": f"Token {self.env['DEEPGRAM_API_KEY']}"}, self.timeout)
        return {"segments": [{"text": u["transcript"], "start": u["start"], "end": u["end"], "confidence": u.get("confidence")}
                             for u in (j.get("results") or {}).get("utterances") or []
                             if u.get("transcript", "").strip() and (u.get("confidence") or 0) >= self.MIN_CONF]}


class OpenRouter(Provider):
    """A model through OpenRouter's speech-to-text API, only at endpoints that keep nothing (zdr). Whisper gets the
    prompt (forwarded to Groq) and is held to Groq unless told otherwise: DeepInfra, another host of it, invented text
    when given the conversation prompt on Nov 18. Other models get the vocabulary as keyterms, as Deepgram does.
    OpenRouter's own limits apply, not the 2,000 requests a day of a Groq organisation's free plan."""
    name, timeout, needs = "openrouter", 2.5, ("OPENROUTER_API_KEY",)

    def __init__(self, env):
        super().__init__(env)
        self.model = env.get("LOTUS_STT_OPENROUTER_MODEL") or "openai/whisper-large-v3-turbo"
        self.whisper = self.model.startswith("openai/whisper")
        hosts = env.get("LOTUS_STT_OPENROUTER_PROVIDERS") or ("groq" if self.whisper else "")
        self.hosts = [h.strip() for h in hosts.split(",") if h.strip()]

    def __call__(self, audio, prompt, hint):
        req = {"model": self.model, "input_audio": {"data": base64.b64encode(audio).decode(), "format": "wav"}, "language": "en",
               "temperature": 0, "response_format": "verbose_json",
               "provider": {"zdr": True, "allow_fallbacks": False, **({"only": self.hosts} if self.hosts else {})}}
        if self.whisper: req["prompt"] = prompt
        else: req["keyterms"] = names(hint)
        j = post("https://openrouter.ai/api/v1/audio/transcriptions", json.dumps(req).encode(),
                 {"Content-Type": "application/json", "Authorization": f"Bearer {self.env['OPENROUTER_API_KEY']}"}, self.timeout)
        return {"segments": j.get("segments") or ([{"text": j["text"], "start": 0.0, "end": (len(audio) - 44) / 2 / SR}]
                                                   if (j.get("text") or "").strip() else [])}


class Cloudflare(Provider):
    """Whisper large-v3-turbo on Workers AI: segments with Whisper's scores."""
    name, timeout, needs = "cloudflare", 3.0, ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN")   # from Fly: 90% within 2.9 s, worst 5.9 s

    def __call__(self, audio, prompt, hint):
        body = json.dumps({"audio": base64.b64encode(audio).decode(), "language": "en", "initial_prompt": prompt,
                           "condition_on_previous_text": False}).encode()
        j = post(f"https://api.cloudflare.com/client/v4/accounts/{self.env['CLOUDFLARE_ACCOUNT_ID']}/ai/run/@cf/openai/whisper-large-v3-turbo",
                 body, {"Content-Type": "application/json", "Authorization": f"Bearer {self.env['CLOUDFLARE_API_TOKEN']}"}, self.timeout)
        return {"segments": (j.get("result") or {}).get("segments") or []}


PROVIDERS = {p.name: p for p in (Cloudflare, Deepgram, OpenAI, OpenRouter, SelfHosted)}


def order(env=os.environ):
    """LOTUS_STT as a list of "groq" (Groq's two models, which listen.py asks itself: it tracks their day of requests)
    and providers, first choice first; unset, ["groq"] when LOTUS_WHISPER=groq, else [] (mlx-whisper alone). An unknown
    name or a missing key stops Lotus at start, rather than failing on the first utterance."""
    want = [n.strip().lower() for n in (env.get("LOTUS_STT") or "").split(",") if n.strip()]
    if not want and env.get("LOTUS_WHISPER") == "groq": want = ["groq"]
    bad = [n for n in want if n != "groq" and n not in PROVIDERS]
    if bad: raise SystemExit(f"LOTUS_STT: unknown {', '.join(bad)} (known: groq, {', '.join(PROVIDERS)})")
    if "groq" in want and not env.get("GROQ_API_KEY"):
        raise SystemExit("Groq is to transcribe (LOTUS_STT or LOTUS_WHISPER=groq) but GROQ_API_KEY is not set "
                         "(lotus.env on a Mac, a Fly secret on Fly)")
    return [n if n == "groq" else PROVIDERS[n](env) for n in dict.fromkeys(want)]
