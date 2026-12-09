"""Where utterances are transcribed (stt.py, LOTUS_STT): which providers are set up, what each one's answer becomes, and
how listen.Listener.transcribe routes an utterance (first choice first; Groq while it has requests and answers; one that
failed rests while another can take over; then mlx or a dropped utterance), with logs/groq.json and the watchdog.
Made-up text; no network:

    .venv/bin/python -m unittest discover -s tests
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import io, json, os, sys, time, unittest, urllib.error, urllib.parse
from contextlib import redirect_stdout
from unittest import mock
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import listen, stt
from test_talkover import groq_listener, watchdog_checks

KEYS = {"DEEPGRAM_API_KEY": "dg", "OPENAI_API_KEY": "oa", "CLOUDFLARE_ACCOUNT_ID": "acct", "CLOUDFLARE_API_TOKEN": "cf",
        "OPENROUTER_API_KEY": "or"}
W = np.zeros(16000, np.int16)                          # one second of silence: what's sent doesn't matter here


class Setup(unittest.TestCase):
    def test_unset_is_what_it_was(self):
        self.assertEqual(stt.order({}), []); self.assertEqual(stt.order({"LOTUS_STT": " "}), [])          # mlx-whisper
        self.assertEqual(stt.order({"LOTUS_WHISPER": "groq", "GROQ_API_KEY": "g"}), ["groq"])

    def test_in_the_order_given_once_each(self):
        ps = stt.order({**KEYS, "GROQ_API_KEY": "g", "LOTUS_STT": "Deepgram, groq,cloudflare,deepgram"})
        self.assertEqual([str(p) for p in ps], ["deepgram", "groq", "cloudflare"])

    def test_an_unknown_name_or_a_missing_key_stops_at_start(self):
        with self.assertRaises(SystemExit): stt.order({**KEYS, "LOTUS_STT": "fireworks"})
        with self.assertRaises(SystemExit): stt.order({"LOTUS_STT": "deepgram"})
        with self.assertRaises(SystemExit): stt.order({"LOTUS_STT": "whisper"})              # no URL
        with self.assertRaises(SystemExit): stt.order({**KEYS, "LOTUS_STT": "deepgram,groq"})   # no GROQ_API_KEY
        with self.assertRaises(SystemExit): stt.order({"LOTUS_WHISPER": "groq"})

    def test_a_timeout_can_be_set_per_provider(self):
        p, = stt.order({**KEYS, "LOTUS_STT": "cloudflare", "LOTUS_STT_TIMEOUT_CLOUDFLARE": "4.5"})
        self.assertEqual(p.timeout, 4.5)


class Answers(unittest.TestCase):
    """What each provider is sent, and its answer as segments listen.Listener.lines reads."""
    def ask(self, name, answer, hint="Ana, Ben, Acme, Lotus.", env=None):
        p, = stt.order({**KEYS, **(env or {}), "LOTUS_STT": name}); sent = {}
        def post(url, body, headers, timeout): sent.update(url=url, body=body, headers=headers, timeout=timeout); return answer
        with mock.patch.object(stt, "post", post): out = p(stt.wav(W), "Ana, Ben. what Ben just said", hint)
        return out, sent

    def test_deepgram_gets_the_names_as_keyterms_and_keeps_nothing(self):
        out, sent = self.ask("deepgram", {"results": {"utterances": [
            {"transcript": "Ben, are you there?", "start": 0.1, "end": 1.2, "confidence": 0.93},
            {"transcript": "mm", "start": 1.3, "end": 1.5, "confidence": 0.2},                 # unsure: dropped
            {"transcript": "  ", "start": 1.6, "end": 1.7, "confidence": 0.99}]}})
        q = urllib.parse.parse_qs(urllib.parse.urlparse(sent["url"]).query)
        self.assertEqual(q["keyterm"], ["Ana", "Ben", "Acme", "Lotus"]); self.assertEqual(q["mip_opt_out"], ["true"])
        self.assertEqual(q["model"], ["nova-3"]); self.assertEqual(sent["headers"]["Authorization"], "Token dg")
        self.assertEqual(out["segments"], [{"text": "Ben, are you there?", "start": 0.1, "end": 1.2, "confidence": 0.93}])
        self.assertEqual(self.ask("deepgram", {"results": {}})[0], {"segments": []})

    def test_openai_is_one_segment_over_the_whole_utterance(self):
        out, sent = self.ask("openai", {"text": "Lotus, what's next?"})
        self.assertIn(b'name="prompt"\r\n\r\nAna, Ben. what Ben just said', sent["body"])
        self.assertIn(b'name="model"\r\n\r\ngpt-transcribe', sent["body"])
        self.assertEqual(out, {"segments": [{"text": "Lotus, what's next?", "start": 0.0, "end": 1.0}]})
        self.assertEqual(self.ask("openai", {"text": " "})[0], {"segments": []})

    def test_cloudflare_passes_whispers_segments_and_the_prompt(self):
        seg = {"text": "Ana here.", "start": 0, "end": 0.8, "no_speech_prob": 0.01, "avg_logprob": -0.2, "compression_ratio": 0.9}
        out, sent = self.ask("cloudflare", {"result": {"segments": [seg]}})
        self.assertIn("/accounts/acct/ai/run/@cf/openai/whisper-large-v3-turbo", sent["url"])
        self.assertEqual(json.loads(sent["body"])["initial_prompt"], "Ana, Ben. what Ben just said")
        self.assertEqual(out, {"segments": [seg]})

    def test_openrouter_is_held_to_groq_and_zero_retention_with_the_prompt(self):
        seg = {"text": "Ben here.", "start": 0, "end": 0.9, "no_speech_prob": 0.02}
        out, sent = self.ask("openrouter", {"text": "Ben here.", "segments": [seg]})
        body = json.loads(sent["body"])
        self.assertEqual(body["provider"], {"only": ["groq"], "zdr": True, "allow_fallbacks": False})
        self.assertEqual((body["model"], body["prompt"], body["response_format"]), ("openai/whisper-large-v3-turbo", "Ana, Ben. what Ben just said", "verbose_json"))
        self.assertEqual(sent["headers"]["Authorization"], "Bearer or"); self.assertEqual(out, {"segments": [seg]})
        self.assertEqual(self.ask("openrouter", {"text": "Hi."})[0]["segments"][0]["text"], "Hi.")      # no segments: one over it all
        self.assertEqual(self.ask("openrouter", {"text": ""})[0], {"segments": []})
        _, sent = self.ask("openrouter", {"text": ""}, env={"LOTUS_STT_OPENROUTER_PROVIDERS": "groq, together"})
        self.assertEqual(json.loads(sent["body"])["provider"]["only"], ["groq", "together"])

    def test_openrouter_gives_other_models_the_vocabulary_as_keyterms(self):
        _, sent = self.ask("openrouter", {"text": ""}, env={"LOTUS_STT_OPENROUTER_MODEL": "elevenlabs/scribe-v2"})
        body = json.loads(sent["body"])
        self.assertEqual((body["model"], body["keyterms"]), ("elevenlabs/scribe-v2", ["Ana", "Ben", "Acme", "Lotus"]))
        self.assertNotIn("prompt", body); self.assertEqual(body["provider"], {"zdr": True, "allow_fallbacks": False})

    def test_a_whisper_server_of_your_own(self):
        out, sent = self.ask("whisper", {"segments": [{"text": "hi", "start": 0, "end": 1}]},
                             env={"LOTUS_STT_WHISPER_URL": "http://gpu.internal:8000/v1/audio/transcriptions"})
        self.assertEqual(sent["url"], "http://gpu.internal:8000/v1/audio/transcriptions"); self.assertNotIn("Authorization", sent["headers"])
        self.assertIn(b"verbose_json", sent["body"]); self.assertEqual(out["segments"][0]["text"], "hi")


class Provider:
    """A stand-in provider: answers with its name, or raises what it's given."""
    def __init__(self, name, fail=None): self.name, self.fail, self.asked = name, fail, 0
    def __str__(self): return self.name
    def __call__(self, audio, prompt, hint):
        self.asked += 1
        if self.fail: raise self.fail
        return {"segments": [{"text": f"from {self.name}", "start": 0.0, "end": 1.0}]}


def refused(*a): raise urllib.error.HTTPError("u", 429, "Too Many Requests", {"retry-after": "30"}, None)


class Routing(unittest.TestCase):
    def setUp(self): (self.lis, self.home), self.asked = groq_listener(self), []

    def groq(self, fail=None):
        def ask(w, prompt, model):
            self.asked.append(model)
            if fail: fail()
            return {"segments": [{"text": "from groq", "start": 0.0, "end": 1.0}]}
        self.lis.groq_transcribe = ask

    def run_one(self):
        out = io.StringIO()
        with redirect_stdout(out): r = self.lis.transcribe(W)
        return " ".join(s["text"] for s in r["segments"]), out.getvalue()

    def status(self):
        with open(os.path.join(self.home, "logs", "groq.json")) as f: return json.load(f)

    def test_groq_first_while_it_answers(self):
        self.groq(); p = Provider("deepgram"); self.lis.order = ["groq", p]
        self.assertEqual(self.run_one()[0], "from groq"); self.assertEqual(p.asked, 0)

    def test_each_transcription_notes_its_audio_for_the_days_use(self):
        """On a hosted machine (telemetry.py): which provider took each utterance and how long its audio was, nothing else."""
        notes = []
        self.groq(refused); p = Provider("deepgram"); self.lis.order = ["groq", p]
        on = mock.patch.dict(os.environ, {"LOTUS_TELEMETRY": "1"})
        with on, mock.patch("telemetry.note", lambda e, **kw: notes.append((e, kw))): self.run_one()
        self.groq(); self.lis.order = ["groq"]
        with on, mock.patch("telemetry.note", lambda e, **kw: notes.append((e, kw))): self.run_one()
        self.assertEqual(notes, [("stt", {"provider": "deepgram", "ms": 1000}), ("stt", {"provider": "groq", "ms": 1000})])
        with mock.patch.dict(os.environ, {"LOTUS_TELEMETRY": "1"}), mock.patch("telemetry.within", side_effect=ValueError):
            self.assertEqual(self.run_one()[0], "from groq")   # a mistake in counting never drops the line

    def test_both_groq_models_out_goes_to_the_next_and_nothing_is_lost(self):
        self.groq(refused); p = Provider("deepgram"); self.lis.order = ["groq", p]
        text, said = self.run_one()
        self.assertEqual(text, "from deepgram"); self.assertEqual(self.asked, list(listen.GROQ_MODELS)); self.assertEqual(said, "")
        g = self.status(); self.assertEqual((g["fails"], g["order"], g["used"]), (0, ["groq", "deepgram"], {"deepgram": 1}))
        self.asked.clear(); self.assertEqual(self.run_one()[0], "from deepgram")
        self.assertEqual(self.asked, [])                       # both refused for a while: not asked again until their wait is over

    def test_a_timeout_hands_over_and_rests_that_one_for_a_while(self):
        def slow(): raise TimeoutError("timed out")
        self.groq(slow); p = Provider("deepgram"); self.lis.order = ["groq", p]
        text, said = self.run_one()
        self.assertEqual(text, "from deepgram"); self.assertEqual(self.asked, [listen.GROQ_MODEL])   # no second Groq request
        self.assertIn("STT failed: groq: TimeoutError", said); self.assertIn(f"resting it {listen.STT_COOL} s", said)
        self.asked.clear(); self.assertEqual(self.run_one()[0], "from deepgram"); self.assertEqual(self.asked, [])
        self.lis.stt_cool["groq"] = time.time() - 1; self.groq()
        self.assertEqual(self.run_one()[0], "from groq")      # rested: back to Groq

    def test_groq_can_come_second(self):
        self.groq(); a = Provider("deepgram"); self.lis.order = [a, "groq"]
        self.assertEqual(self.run_one()[0], "from deepgram"); self.assertEqual(self.asked, [])
        a.fail = OSError("down"); text, said = self.run_one()
        self.assertEqual(text, "from groq"); self.assertIn("STT failed: deepgram: OSError", said)
        self.assertEqual(self.run_one()[0], "from groq"); self.assertEqual(a.asked, 2)              # deepgram rests

    def test_one_resting_is_still_asked_before_a_line_is_dropped(self):
        # the hosted order: Deepgram timed out once and rests; Groq's models are both out of requests
        a = Provider("deepgram", fail=TimeoutError("slow")); self.groq(refused); self.lis.order = [a, "groq"]
        self.assertEqual(self.run_one()[0], "")
        a.fail = None; self.lis.groq_wait = {m: time.time() + 60 for m in listen.GROQ_MODELS}
        text, said = self.run_one()
        self.assertEqual(text, "from deepgram"); self.assertEqual(a.asked, 2)          # Groq first (Deepgram rests), then Deepgram
        self.assertGreater(self.lis.stt_cool["deepgram"], time.time())               # still resting: no new rest, no new line

    def test_dropped_only_when_all_fail_and_all_resting_still_get_asked(self):
        a, b = Provider("deepgram", fail=OSError("down")), Provider("cloudflare", fail=TimeoutError("slow"))
        self.lis.groq, self.lis.order = None, [a, b]
        text, said = self.run_one()
        self.assertEqual(text, ""); self.assertIn("STT failed: TimeoutError", said); self.assertIn("utterance dropped", said)
        self.assertEqual(self.status()["fails"], 1)
        self.run_one(); self.assertEqual((a.asked, b.asked), (2, 2))      # every one resting: asked anyway, not dropped unheard

    def test_without_a_second_choice_nothing_changes(self):
        def slow(): raise TimeoutError("timed out")
        self.groq(slow); text, said = self.run_one()
        self.assertEqual(text, ""); self.assertEqual(said.count("Groq failed"), 1); self.assertIn("utterance dropped", said)
        self.assertEqual(getattr(self.lis, "stt_cool", {}), {})          # nothing to rest on: Groq is asked every time


class Watchdog(unittest.TestCase):
    def check(self, g): return watchdog_checks(g)

    def test_groq_running_low_is_no_trouble_with_something_after_it(self):
        now = time.time()
        self.assertFalse(self.check({"fails": 0, "at": now, "left": 35, "limit": 2000})["groq_left"][0])
        self.assertTrue(self.check({"fails": 0, "at": now, "left": 35, "limit": 2000, "order": ["deepgram", "groq"]})["groq_left"][0])
        self.assertTrue(self.check({"fails": 0, "at": now, "left": 35, "limit": 2000, "order": ["groq", "deepgram"]})["groq_left"][0])
        ok, why = self.check({"fails": 4, "at": now, "error": "x", "order": ["groq", "deepgram"]})["groq"]
        self.assertFalse(ok); self.assertIn("Transcription (groq then deepgram) has failed 4 times", why)
        self.assertIn("Whisper on Groq has failed 4 times", self.check({"fails": 4, "at": now, "error": "x"})["groq"][1])


if __name__ == "__main__":
    unittest.main()
