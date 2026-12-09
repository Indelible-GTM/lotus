"""Guest voices: speaker.Guests tells apart, within a conversation, the voices no voiceprint names ("Guest 1", "Guest 2"),
keeps short lines Unknown, leaves a partner's missed lines alone, and lets Lotus name a guest (name_speaker)
for that conversation; no guest's voice is ever kept. Then how the labels reach Lotus (listener.heard), the lines log
(listen.Listener.line) and the stored transcript (store.rows). Synthetic voice vectors: no model, board or network:

    .venv/bin/python -m unittest discover -s tests
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, collections, contextlib, datetime, io, json, os, sys, tempfile, time, unittest
from unittest import mock
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gate, listener, speaker, store, visits
from test_mute import room

CONV, CONV2 = "20261105-140000", "20261105-150000"
DIM = {"resnet34": 256, "campp": 192}


class Voices:
    """A fixed random voice per person; each utterance is that voice plus noise, unit length per model. With NOISE 0.8
    two lines of one voice score about 0.6 and lines of two voices about 0, roughly the board's spread."""
    NOISE = 0.8

    def __init__(self, seed=0):
        self.rng, self.base = np.random.default_rng(seed), {}

    def __call__(self, who, noise=None):
        if who not in self.base:
            self.base[who] = {m: speaker._unit(self.rng.standard_normal(d)) for m, d in DIM.items()}
        n = self.NOISE if noise is None else noise
        return {m: speaker._unit(self.base[who][m] + n * speaker._unit(self.rng.standard_normal(d)) ) for m, d in DIM.items()}


class Temp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "spk", "guests.npz"); os.makedirs(os.path.dirname(self.path))
        for k, v in (("SPK", os.path.dirname(self.path)), ("GUESTS", self.path)):
            m = mock.patch.object(speaker, k, v); m.start(); self.addCleanup(m.stop)
        self.v = Voices()

    def guests(self, **kw):
        return speaker.Guests(partners=["Maya", "Theo", "Lena"], **{"sim": 0.35, "min_s": 1.5, "near": 0.6, "most": 8, **kw})

    def at(self, who, cos):
        """A line at exactly `cos` from `who`'s own voice (their centroid)."""
        out = {}
        for m, d in DIM.items():
            b = self.v.base[who][m]; x = self.v.rng.standard_normal(d); x = speaker._unit(x - (x @ b) * b)
            out[m] = cos * b + (1 - cos * cos) ** 0.5 * x
        return out


class ConversationNaming(Temp):
    """Log-only conversation naming (Guests.would): a partner's line the bar missed, on their own voice in this
    conversation, clearly closer to it than to any other voice. The line itself stays Unknown."""
    def test_a_missed_line_on_their_own_voice_would_be_theirs(self):
        g = self.guests()
        for _ in range(3): g.assign(CONV, self.v("maya"), 3.0, partner="Maya")
        g.assign(CONV, self.v("theo"), 3.0, partner="Theo")
        self.assertIsNone(g.assign(CONV, self.v("maya"), 2.0))          # still Unknown: log only
        self.assertEqual(g.would, "Maya")
        self.assertIsNone(g.assign(CONV, self.v("ana"), 2.0))            # the next line starts clean
        self.assertIsNone(g.would)

    def test_a_visit_that_ends_mid_conversation(self):
        """Half an hour of only partners talking: the guests' voices go, the partner's doesn't, and new guests can come."""
        g = self.guests(most=1)
        for w, p in (("maya", "Maya"), ("ana", None), ("ana", None)): g.assign(CONV, self.v(w), 3.0, partner=p)
        g.expire(time.time() + speaker.GUEST_VISIT_S + 1)
        self.assertIsNone(g.assign(CONV, self.v("maya"), 3.0, partner="Maya"))   # no crash on its emptied voice
        self.assertIsNone(g.assign(CONV, self.v("bo"), 2.0))
        self.assertEqual(g.assign(CONV, self.v("bo"), 2.0), "Guest 2")            # the gone guest doesn't fill the cap

    def test_partners_alone_never_end_a_visit_or_lose_their_voice(self):
        """Only a guest's voice counts toward a visit: a partner's own voice lasts its conversation, whatever the clock says."""
        g = self.guests(); visit = g.visit
        for _ in range(3): g.assign(CONV, self.v("maya"), 3.0, partner="Maya")
        g.expire(time.time() + speaker.GUEST_VISIT_S + 1)
        self.assertEqual(g.visit, visit)
        self.assertIsNone(g.assign(CONV, self.v("maya"), 2.0)); self.assertEqual(g.would, "Maya")

    def test_not_without_a_clear_margin(self):
        g = self.guests()
        g.assign(CONV, self.v("maya"), 3.0, partner="Maya"); g.assign(CONV, self.v("theo"), 3.0, partner="Theo")
        between = {m: speaker._unit(self.v.base["maya"][m] + self.v.base["theo"][m]) for m in DIM}   # as like one as the other
        self.assertIsNone(g.assign(CONV, between, 2.0)); self.assertIsNone(g.would)

    def test_not_below_the_similarity_bar(self):
        g = self.guests()
        for _ in range(3): g.assign(CONV, self.v("maya"), 3.0, partner="Maya")
        with mock.patch.object(speaker, "CONV_SIM", 0.99):
            self.assertIsNone(g.assign(CONV, self.v("maya"), 2.0)); self.assertIsNone(g.would)

    def test_off(self):
        g = self.guests()
        for _ in range(3): g.assign(CONV, self.v("maya"), 3.0, partner="Maya")
        with mock.patch.object(speaker, "CONV_LOG", False):
            self.assertIsNone(g.assign(CONV, self.v("maya"), 2.0)); self.assertIsNone(g.would)

    def test_conv_check_lists_them_with_context(self):
        logs = os.path.join(self.dir.name, "logs"); os.makedirs(logs)
        L = [ln("Let's start.", who="Maya"), ln("Sure.", who="Theo"), ln("So the numbers are in.", dur=2.0),
             ln("Great.", who="Lena")]
        L[2]["conv_who"] = "Maya"
        with open(os.path.join(logs, "lines-20261105.jsonl"), "w") as f: f.write("\n".join(json.dumps(l) for l in L) + "\n")
        out = io.StringIO()
        with mock.patch.object(speaker, "HERE", self.dir.name), contextlib.redirect_stdout(out): speaker.conv_check("20261105")
        text = out.getvalue()
        self.assertIn("1 of 1 Unknown lines would be named", text)
        self.assertIn("So the numbers are in.  <- would be Maya?", text); self.assertIn("Let's start.", text)


class Clustering(Temp):
    def test_one_stray_line_spends_no_number(self):
        g = self.guests(start=7)
        self.assertIsNone(g.assign(CONV, self.v("stray"), 2.0))
        self.assertEqual((g.labels(), g.n), ([], 7))

    def test_a_stray_doesnt_spend_the_first_label(self):
        g = self.guests()
        for who in ("stray", "ana"): self.assertIsNone(g.assign(CONV, self.v(who), 2.0))
        self.assertEqual(g.assign(CONV, self.v("ana"), 2.0), "Guest 1")
        self.assertEqual((g.labels(), g.voices[0]["lines"]), (["Guest 1"], 2))

    def test_two_guests_get_stable_labels(self):
        g = self.guests()
        said = [g.assign(CONV, self.v(w), 2.0) for w in ["ana", "bo", "ana", "bo", "bo", "ana", "ana"]]
        self.assertEqual(said, [None, None, "Guest 1", "Guest 2", "Guest 2", "Guest 1", "Guest 1"])
        self.assertEqual(g.labels(), ["Guest 1", "Guest 2"])

    def test_a_short_line_stays_unknown(self):
        g = self.guests()
        self.assertIsNone(g.assign(CONV, self.v("ana"), 1.0))          # too short to found a voice on
        self.assertIsNone(g.assign(CONV, self.v("ana"), 2.0))
        self.assertEqual(g.assign(CONV, self.v("ana"), 2.0), "Guest 1")
        self.assertIsNone(g.assign(CONV, self.v("ana"), 1.0))          # or to join one: too often the wrong one
        self.assertEqual(g.voices[0]["lines"], 2)                       # and it doesn't move a centroid

    def test_a_partners_missed_line_stays_unknown(self):
        g = self.guests()
        self.assertIsNone(g.assign(CONV, self.v("maya"), 3.0, partner="Maya"))   # named: Maya's own voice in this room
        self.assertIsNone(g.assign(CONV, self.v("maya"), 2.0))                   # left Unknown by the bar: still Maya's voice
        self.assertIsNone(g.assign(CONV, self.v("ana"), 2.0))
        self.assertIsNone(g.assign(CONV, self.v("maya"), 2.0))
        self.assertEqual(g.assign(CONV, self.v("ana"), 2.0), "Guest 1")
        self.assertEqual(g.labels(), ["Guest 1"])
        self.assertEqual(g.summary(CONV)["pending"], 0)

    def test_a_line_near_the_bar_starts_no_guest(self):
        g = self.guests()
        self.assertIsNone(g.assign(CONV, self.v("lena"), 2.0, value=0.65))
        self.assertIsNone(g.assign(CONV, self.v("ana"), 2.0, value=0.3))
        self.assertIsNone(g.assign(CONV, self.v("ana"), 2.0, value=0.65))      # nor confirms a candidate
        self.assertEqual(g.assign(CONV, self.v("ana"), 2.0, value=0.3), "Guest 1")
        self.assertIsNone(g.assign(CONV, self.v("ana"), 2.0, value=0.65))      # nor joins one: it may be a partner
        g.name("Guest 1", "Priya")
        self.assertEqual(g.assign(CONV, self.v("ana"), 2.0, value=0.65), "Priya")   # a voice given a name keeps it

    def test_a_guest_stays_the_same_guest_across_a_lull(self):
        """A conversation ends at 2 minutes of quiet; the visit doesn't: Ana is still Guest 1 after it. A pending line isn't
        carried over: its label couldn't reach the last conversation's transcript, so Cy needs two lines in this one."""
        g = self.guests()
        for w in ("ana", "ana", "cy"): g.assign(CONV, self.v(w), 2.0)
        self.assertEqual(g.assign(CONV2, self.v("ana"), 2.0), "Guest 1")
        self.assertIsNone(g.assign(CONV2, self.v("cy"), 2.0))
        self.assertEqual(g.assign(CONV2, self.v("cy"), 2.0), "Guest 2")
        self.assertEqual(g.summary(CONV2)["labels"], {"Guest 1": 1, "Guest 2": 2})   # this conversation's lines
        visit = g.visit
        g.expire(time.time() + speaker.GUEST_VISIT_S - 60); self.assertEqual(g.visit, visit)
        g.expire(time.time() + speaker.GUEST_VISIT_S + 1); self.assertEqual(g.visit, visit + 1)
        self.assertTrue(all(v["sum"] is None for v in g.voices))

    def test_each_visit_starts_over_and_the_numbers_run_on(self):
        """Lotus's session is the whole day: a second "Guest 1" two hours later would read as the first one back."""
        g = self.guests()
        for w in ("ana", "ana", "bo", "bo", "cy"): g.assign(CONV, self.v(w), 2.0)
        visit = g.visit; g.end(); self.assertEqual(g.visit, visit + 1)   # half an hour with no unknown voice (listen.py: due)
        self.assertIsNone(g.assign(CONV2, self.v("bo"), 2.0))
        self.assertEqual(g.assign(CONV2, self.v("bo"), 2.0), "Guest 3")   # the same voice, a new visit: a new guest
        self.assertEqual(g.labels(), ["Guest 3"])                         # and nothing is left of the last one's voices
        self.assertIsNone(g.assign(CONV2, self.v("cy"), 2.0))              # nor of its candidates
        self.assertIsNone(g.assign(CONV2, self.v("ana"), 2.0))
        self.assertEqual(g.assign(CONV2, self.v("ana"), 2.0), "Guest 4")

    def test_at_most_so_many_guests(self):
        g = self.guests(most=2)
        self.assertEqual([g.assign(CONV, self.v(w), 2.0) for w in ("a", "a", "b", "b", "c", "c", "a")],
                         [None, "Guest 1", None, "Guest 2", None, None, "Guest 1"])

    def test_oldest_candidate_is_dropped(self):
        g = self.guests(most=2)
        for who in ("ana", "bo", "cy", "ana"): self.assertIsNone(g.assign(CONV, self.v(who), 2.0))
        self.assertEqual(g.assign(CONV, self.v("cy"), 2.0), "Guest 1")
        self.assertEqual(g.summary(CONV)["pending"], 3)

    def test_agreement_can_be_tuned(self):
        with mock.patch.object(speaker, "GUEST_AGREE", 1): g = self.guests()
        self.assertEqual(g.assign(CONV, self.v("ana"), 2.0), "Guest 1")
        self.assertEqual(g.new, {"voice": None, "pending": None, "partner": None})
        g = self.guests(agree=3)
        for ref in (1, 2): self.assertIsNone(g.assign(CONV, self.v("bo"), 2.0, ref=ref))
        self.assertEqual(g.assign(CONV, self.v("bo"), 2.0, ref=3), "Guest 1")
        self.assertEqual((g.from_lines, g.voices[0]["lines"]), ([1, 2], 3))

    def test_no_vectors_no_label(self):
        self.assertIsNone(self.guests().assign(CONV, None, 2.0))


class Naming(Temp):
    def heard(self, g, n=3, who="ana"):
        for _ in range(n): g.assign(CONV, self.v(who), 2.0)

    def test_a_named_guest_carries_the_name(self):
        g = self.guests(); self.heard(g); self.heard(g, 1, "bo")
        r = g.name("guest 1", "  Priya   Shah ")
        self.assertEqual(r, {"conv": CONV, "label": "Guest 1", "name": "Priya Shah", "remembered": False})
        self.assertEqual(g.assign(CONV, self.v("ana"), 2.0), "Priya Shah")
        self.assertEqual(g.assign(CONV, self.v("bo"), 2.0), "Guest 2")
        self.assertFalse(os.path.exists(self.path))                    # nothing stored
        self.assertEqual(g.assign(CONV2, self.v("ana"), 2.0), "Priya Shah")   # the next conversation of the visit knows her
        g.end()
        self.assertIsNone(g.assign(CONV2, self.v("ana"), 2.0))
        self.assertEqual(g.assign(CONV2, self.v("ana"), 2.0), "Guest 3")  # and the next visit doesn't

    def test_what_it_refuses(self):
        g = self.guests(); self.heard(g)
        self.assertIn("No Guest 3", g.name("Guest 3", "Priya")["error"])
        self.assertIn("Guest 1", g.name("Guest 3", "Priya")["error"])
        for bad in ("", "Unknown", "lotus", "Guest 4"):
            self.assertIn("error", g.name("Guest 1", bad), bad)
        self.assertEqual(g.name("Guest 1", "maya")["name"], "Maya")   # a partner the bar missed: labelled for the conversation

    def test_the_numbers_go_on_from_where_a_restart_left_them(self):
        g = self.guests(start=7)
        self.assertIsNone(g.assign(CONV, self.v("ana"), 2.0))
        self.assertEqual(g.assign(CONV, self.v("ana"), 2.0), "Guest 8")


class Value(unittest.TestCase):
    """speaker.identify's `value`, which keeps a line that nearly cleared a partner's bar from becoming a guest."""
    def identify(self, people):
        s = object.__new__(speaker.SpeakerID); rng = np.random.default_rng(1)
        s.checked, s.names, s.ids, s.have = time.time(), list(people), [p.lower() for p in people], list(range(len(people)))
        s.cent = speaker.centroids({m: [np.stack([speaker._unit(rng.standard_normal(d)) for _ in range(25)]) for _ in people] for m, d in DIM.items()})
        s.embed = lambda pcm: {m: speaker._unit(rng.standard_normal(d)) for m, d in DIM.items()}
        return s.identify(np.zeros(32000, np.int16))

    def test_only_the_three_or_more_rule_has_one(self):
        """With one person enrolled the spread is the score itself, so 2.6 x score called nearly every voice "nearly
        them": over 19 recordings 936 of 1,000 strangers' clear lines went without a guest label (68 with this)."""
        for people in (["Ana"], ["Ana", "Bo"]):
            r = self.identify(people)
            self.assertIsNone(r["value"]); self.assertEqual(sorted(r["emb"]), sorted(DIM)); self.assertIsNotNone(r["top"])
        r = self.identify(["Ana", "Bo", "Cy"])
        self.assertAlmostEqual(r["value"], r["top"] + speaker.SPREAD_W * r["spread"], places=2)

    def test_nobody_enrolled_still_gives_the_vectors(self):
        r = self.identify([])
        self.assertEqual(sorted(r["emb"]), sorted(DIM)); self.assertNotIn("value", r)


class Centroid(unittest.TestCase):
    """SpeakerID.load keeps each person's centroid and identify scores against it (2026-12-03, was the 20 closest rows)."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.addCleanup(self.dir.cleanup)
        self.rng = np.random.default_rng(3)
        self.voice = {n: {m: speaker._unit(self.rng.standard_normal(d)) for m, d in DIM.items()} for n in ("Ana", "Bo", "Cy")}

    def write(self, people, rows=30, nan=False):
        """voiceprints.npz: each person's rows scattered round their voice (plus a NaN row, which load must skip)."""
        who, emb = [], {m: [] for m in DIM}
        for p, n in enumerate(people):
            for _ in range(rows):
                who.append(p)
                for m, d in DIM.items(): emb[m].append(speaker._unit(self.voice[n][m] + 0.8 * self.rng.standard_normal(d) / np.sqrt(d)))
        if nan: who.append(0); [emb[m].append(np.full(d, np.nan)) for m, d in DIM.items()]
        path = os.path.join(self.dir.name, "voiceprints.npz")
        np.savez(path, names=np.array(people), who=np.array(who), **{"emb_" + m: np.array(v, np.float32) for m, v in emb.items()})
        return path

    def sid(self, path):
        s = object.__new__(speaker.SpeakerID); s.path, s.checked = path, time.time(); s.load(); return s

    def test_names_the_voice_by_its_centroid(self):
        s = self.sid(self.write(["Ana", "Bo", "Cy"], nan=True))
        self.assertFalse(hasattr(s, "rows"))   # only the centroids are kept
        for n in ("Ana", "Bo", "Cy"):
            s.embed = lambda pcm, n=n: dict(self.voice[n])
            r = s.identify(np.zeros(32000, np.int16))
            self.assertEqual(r["name"], n); self.assertEqual(max(r["scores"], key=r["scores"].get), n)

    def test_a_reload_takes_the_new_centroids(self):
        s = self.sid(self.write(["Ana", "Bo", "Cy"]))
        new = {m: speaker._unit(self.rng.standard_normal(d)) for m, d in DIM.items()}
        s.embed = lambda pcm: dict(new)
        self.assertIsNone(s.identify(np.zeros(32000, np.int16))["name"])   # a voice nobody's voiceprint has
        self.voice["Ana"] = new; self.write(["Ana", "Bo", "Cy"]); s.load()   # Ana re-enrolled with that voice
        self.assertEqual(s.identify(np.zeros(32000, np.int16))["name"], "Ana")

    def test_a_weak_match_far_from_everyone_stays_unknown(self):
        """A guest or two voices at once: a little like Cy and nothing like Ana or Bo. The others' centroid scores sit
        near 0, so the spread term alone would carry the weak top over BAR; TOP_FLOOR keeps the line Unknown."""
        s = self.sid(self.write(["Ana", "Bo", "Cy"]))
        def blend(k):   # cosine k to Cy's voiceprint centroid, ~0 to the others'
            out = {}
            for m, d in DIM.items():
                c = s.cent[m][2]; other = self.rng.standard_normal(d); other -= (other @ c) * c
                out[m] = speaker._unit(k * c + np.sqrt(1 - k * k) * speaker._unit(other))
            return out
        weak = blend(0.32); s.embed = lambda pcm: dict(weak)
        r = s.identify(np.zeros(32000, np.int16))
        self.assertLess(r["top"], speaker.TOP_FLOOR); self.assertGreaterEqual(r["value"], speaker.BAR)   # the old failure
        self.assertIsNone(r["name"])
        strong = blend(0.6); s.embed = lambda pcm: dict(strong)
        self.assertEqual(s.identify(np.zeros(32000, np.int16))["name"], "Cy")


def ln(text, who=None, guest=None, scores=None, dur=None, t="2026-11-05T14:00:03"):
    l = {"t": t, "conv": CONV, "who": who, "text": text, "scores": scores, "dur": dur}
    if guest: l["guest"] = guest
    return l


class Heard(unittest.TestCase):
    def test_a_guest_line_shows_its_label_and_scores(self):
        l = ln("Nice to meet you.", guest="Guest 2", scores={"Maya": 0.2, "Theo": 0.1, "Lena": 0.15}, dur=1.8)
        self.assertEqual(listener.heard(l), "14:00:03 Guest 2 [Maya .20 Lena .15 Theo .10, 1.8s]: Nice to meet you.")
        import gate
        self.assertEqual(gate.line(l), "14:00:03 Unknown: Nice to meet you.")   # Jev reads what its threshold was tuned on

    def test_named_guest_and_no_scores(self):
        with mock.patch.object(listener.heard, "scoring", False):
            self.assertEqual(listener.heard(ln("Hi.", guest="Priya", dur=2.0)), "14:00:03 Priya: Hi.")
        with mock.patch.object(listener.heard, "scoring", True):
            self.assertEqual(listener.heard(ln("Oh.", guest="Guest 1", dur=0.4)), "14:00:03 Guest 1 [too short to score, 0.4s]: Oh.")

    def test_the_line_a_remembered_guest_is_recognised_on_says_which_guest_they_were(self):
        l = {**ln("Good to be back.", guest="Priya", scores={"Maya": 0.2, "Lena": 0.15, "Theo": 0.1}, dur=2.0), "was": "Guest 4"}
        self.assertEqual(listener.heard(l), "14:00:03 Priya (was Guest 4) [Maya .20 Lena .15 Theo .10, 2.0s]: Good to be back.")
        self.assertEqual(gate.line(l), "14:00:03 Unknown: Good to be back.")   # Jev's line is as ever

    def test_a_partners_line_ignores_a_label(self):
        self.assertEqual(listener.heard(ln("Send it.", who="Maya", guest="Guest 1", dur=2.0)), "14:00:03 Maya: Send it.")


class Tool(Temp):
    def test_room_names_a_guest_and_logs_it(self):
        r = room(); r.session = mock.Mock()
        self.assertIn("no voiceprints", listener.Room.name_speaker(r, "Guest 1", "Priya"))
        r.guests = self.guests()
        for _ in range(3): r.guests.assign(CONV, self.v("ana"), 2.0)
        self.assertIn("No Guest 2", listener.Room.name_speaker(r, "Guest 2", "Priya"))
        r.session.event.assert_not_called()
        said = listener.Room.name_speaker(r, "Guest 1", "Priya")
        self.assertIn("Guest 1 is Priya", said); self.assertIn("make their own account", said)
        r.session.event.assert_called_once_with("name_speaker", conv=CONV, label="Guest 1", name="Priya", remembered=False)


    def team(self):
        r = room(); r.session, r.event, r.guests = mock.Mock(), mock.Mock(), self.guests()
        r.name_speaker = lambda *a, **k: listener.Room.name_speaker(r, *a, **k)
        for _ in range(4): r.guests.assign(CONV, self.v("ana"), 2.0)
        for _ in range(2): r.guests.assign(CONV, self.v("bo"), 2.0)
        t = object.__new__(visits.Team); t.room, t.guests = r, {}
        return t, r

    def test_a_teammates_lotus_names_a_guest_here(self):
        for old in ({}, {"remember": True, "consent": "yes, remember me"}):   # an older Lotus still sends these
            t, r = self.team()
            self.assertIn("Guest 1 is Priya", t.visitor_act(mock.Mock(pid="lena"), "name_speaker", {"label": "Guest 1", "name": "Priya", **old}))
            self.assertEqual(r.guests.labels(), ["Priya", "Guest 2"]); self.assertEqual(os.listdir(speaker.SPK), [])

    def test_someone_who_joins_by_code_takes_their_guest_voice(self):
        t, r = self.team()
        r.spk = mock.Mock(names=["Ana"], ids=["ana"], cent={m: [self.v.base["ana"][m]] for m in DIM})
        asyncio.run(t.relabel("ana"))
        self.assertEqual(r.guests.labels(), ["Ana", "Guest 2"])


    def test_lotus_is_never_offered_remembering(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "listener.py")) as f: src = f.read()
        tool = src[src.index('@tool("name_speaker"'):src.index("async def name_speaker")]
        self.assertNotIn('"remember"', tool); self.assertNotIn('"consent"', tool)
        with open(os.path.join(here, "listener_prompt.md")) as f: prompt = f.read()
        self.assertNotIn("Set `remember`", prompt); self.assertIn("never offer to remember one", prompt)


class Ears(Temp):
    """listen.Listener.line: the label goes beside `who`, which stays None."""
    def test_two_lines_confirm_a_guest_in_the_log_and_transcript(self):
        import listen
        lis = object.__new__(listen.Listener)
        lis.t0, lis.n, lis.last_end, lis.conv, lis.t_heard = datetime.datetime(2026, 11, 5, 14), 0, None, None, time.time()
        lis.said, got, level = collections.deque(maxlen=6), [], [None]
        lis.room = mock.Mock(mute_level=lambda: level[0], line=got.append, names_lotus=lambda l: False)
        lis.guests = self.guests()
        lis.queued = []
        with mock.patch.object(listen, "HERE", self.dir.name), mock.patch.object(store, "HERE", self.dir.name):
            os.makedirs(os.path.join(self.dir.name, "logs"))
            first, second = self.v("ana"), self.v("ana")
            lis.line(0, {"id": {"emb": first}, "who": None, "text": "Hi.", "start": 0, "end": 32000})
            lis.line(48000, {"id": {"emb": second}, "who": None, "text": "How are you?", "start": 0, "end": 32000})
            lis.line(96000, {"id": {"emb": self.v("stray")}, "who": None, "text": "Hello.", "start": 0, "end": 32000})
            lis.line(144000, {"id": {}, "who": None, "text": "Oh.", "start": 0, "end": 8000})
            level[0] = "recording"
            lis.line(192000, {"id": {"emb": self.v("bo")}, "who": None, "text": "Hey.", "start": 0, "end": 32000})
            lis.close(); lis.close()
            with open(os.path.join(self.dir.name, "logs", "lines-20261105.jsonl")) as f: written = [json.loads(l) for l in f]
            self.assertEqual([(l["who"], l.get("guest")) for l in got], [(None, None), (None, "Guest 1"), (None, None), (None, None), (None, None)])
            _, utts = store.rows({"conversation": CONV})
            self.assertEqual([u["speaker_name"] for u in utts], ["Guest 1", "Guest 1", "Unknown", "Unknown"])
            with open(os.path.join(self.dir.name, "logs", f"listener-{listener.day():%Y%m%d}.jsonl")) as f: events = [json.loads(l) for l in f]
        self.assertEqual([l.get("guest_new") for l in written], [None, {"voice": None, "pending": round(lis.guests.score(second, first), 3), "partner": None}, None, None])
        self.assertTrue(all("emb" not in l for l in written))
        self.assertEqual(len(events), 1); events[0].pop("at")
        self.assertEqual(events[0], {"kind": "guests", "conv": CONV, "labels": {"Guest 1": 2}, "pending": 1, "short": 1})

    def test_conversation_naming_is_logged_not_used(self):
        """A partner's missed line on their own conversation voice: conv_who in the lines log, `who` still None."""
        import listen
        lis = object.__new__(listen.Listener)
        lis.t0, lis.n, lis.last_end, lis.conv, lis.t_heard = datetime.datetime(2026, 11, 5, 14), 0, None, None, time.time()
        lis.said, got = collections.deque(maxlen=6), []
        lis.room = mock.Mock(mute_level=lambda: None, line=got.append, names_jarvis=lambda l: False)
        lis.guests, lis.spk = self.guests(), mock.Mock(ids=["p-maya", "p-theo"], names=["Maya", "Theo"])
        with mock.patch.object(listen, "HERE", self.dir.name):
            os.makedirs(os.path.join(self.dir.name, "logs"))
            for _ in range(3):
                lis.line(0, {"id": {"top": 0.6, "value": 1.2, "emb": self.v("maya"), "pid": "p-maya"}, "who": "Maya", "text": "Ok.", "start": 0, "end": 48000})
            lis.line(0, {"id": {"top": 0.3, "value": 0.5, "emb": self.v("maya")}, "who": None, "text": "Right.", "start": 0, "end": 32000})
            with open(os.path.join(self.dir.name, "logs", "lines-20261105.jsonl")) as f: written = [json.loads(l) for l in f]
        self.assertEqual(written[-1]["conv_who"], "Maya"); self.assertIsNone(written[-1]["who"]); self.assertIsNone(got[-1]["who"])
        self.assertNotIn("conv_who", written[0])

    def test_the_count_starts_from_the_days_lines(self):
        """After a restart Lotus's session still has the day's Guest 1..n in it: the next guest mustn't be Guest 1 again."""
        import listen
        day = listener.day(); at = lambda h: datetime.datetime.combine(day, datetime.time(h)).isoformat()
        os.makedirs(os.path.join(self.dir.name, "logs"))
        with mock.patch.object(listen, "HERE", self.dir.name):
            self.assertEqual(listen.guests_today(), 0)                       # no lines yet today
            with open(os.path.join(self.dir.name, "logs", f"lines-{day:%Y%m%d}.jsonl"), "w") as f:
                for l in ({"t": at(3), "guest": "Guest 30"},                 # before 4 am: yesterday's session
                          {"t": at(9), "guest": "Guest 6"}, {"t": at(10), "guest": "Priya", "was": "Guest 9"},
                          {"t": at(11), "guest": "Priya"}, {"t": at(12), "who": "Maya", "text": "Ask Guest 40."}):
                    f.write(json.dumps(l) + "\n")
            self.assertEqual(listen.guests_today(), 9)


class Stored(unittest.TestCase):
    def rows(self, lines, events=(), speakers=None):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(store, "HERE", d):
            os.makedirs(os.path.join(d, "logs"))
            with open(os.path.join(d, "logs", "lines-20261105.jsonl"), "w") as f:
                for l in lines: f.write(json.dumps(l) + "\n")
            with open(os.path.join(d, "logs", "listener-20261105.jsonl"), "w") as f:
                for e in events: f.write(json.dumps({"at": "2026-11-05T14:01:00", **e}) + "\n")
            return store.rows({"conversation": CONV, "title": "Demo", "summary": "s", "speakers": speakers})

    LINES = [ln("This is Lotus.", who="Maya", dur=2.0, t="2026-11-05T14:00:00"),
             ln("Cool. I'm Priya.", guest="Guest 1", dur=2.0, t="2026-11-05T14:00:03"),
             ln("And I'm Omar.", guest="Guest 2", dur=2.0, t="2026-11-05T14:00:06"),
             ln("Yeah.", dur=0.5, t="2026-11-05T14:00:08"),
             ln("Does it remember us?", guest="Priya", dur=2.0, t="2026-11-05T14:00:10")]

    def test_labels_and_renames(self):
        events = [{"kind": "name_speaker", "conv": CONV, "label": "Guest 1", "name": "Pria"},
                  {"kind": "name_speaker", "conv": CONV, "label": "Pria", "name": "Priya"},
                  {"kind": "name_speaker", "conv": CONV2, "label": "Guest 2", "name": "Someone else"}]
        meeting, utts = self.rows(self.LINES, events)
        self.assertEqual([u["speaker_name"] for u in utts], ["Maya", "Priya", "Guest 2", "Unknown", "Priya"])
        self.assertEqual(meeting["participants"], ["Maya", "Priya"])   # an unnamed guest is a speaker, not a participant

    def test_a_guest_recognised_a_few_lines_in_is_named_from_the_start(self):
        lines = [self.LINES[0], ln("Morning.", guest="Guest 4", dur=2.0, t="2026-11-05T14:00:03"),
                 ln("Hey.", guest="Guest 5", dur=2.0, t="2026-11-05T14:00:05"),
                 {**ln("Good to be back.", guest="Priya", dur=2.0, t="2026-11-05T14:00:07"), "was": "Guest 4"}]
        meeting, utts = self.rows(lines)
        self.assertEqual([u["speaker_name"] for u in utts], ["Maya", "Priya", "Guest 5", "Priya"])
        self.assertEqual(meeting["participants"], ["Maya", "Priya"])

    def test_recognised_on_a_muted_line_still_names_the_earlier_ones(self):
        lines = [self.LINES[0], ln("Morning.", guest="Guest 4", dur=2.0, t="2026-11-05T14:00:03"),
                 {**ln("Good to be back.", guest="Priya", dur=2.0, t="2026-11-05T14:00:07"), "was": "Guest 4", "muted": True},
                 ln("Shall we start?", guest="Priya", dur=2.0, t="2026-11-05T14:00:20")]
        _, utts = self.rows(lines)
        self.assertEqual([u["speaker_name"] for u in utts], ["Maya", "Priya", "Priya"])   # the muted line itself isn't stored

    def test_what_the_conversation_settled_wins(self):
        _, utts = self.rows(self.LINES, speakers=[{"time": "14:00:06", "speaker": "Omar"}])
        self.assertEqual([u["speaker_name"] for u in utts], ["Maya", "Guest 1", "Omar", "Unknown", "Priya"])


if __name__ == "__main__":
    unittest.main()


class Privacy(Temp):
    """Guests' voice vectors stay in memory, for one conversation. None is kept, whoever says yes (Dec 7)."""
    def test_yes_remember_me_keeps_nothing_and_says_how_to_be_recognised(self):
        with mock.patch.dict(os.environ, {"LOTUS_SITE_URL": "https://lotus.example"}):
            g = self.guests()
            for _ in range(6): g.assign(CONV, self.v("ana"), 2.0, text="Yes, remember me.")
            r = g.name("Guest 1", "Priya", remember=True, consent="yes, remember me")       # as listener.py asked until Dec 7
        self.assertEqual((r["name"], r["remembered"]), ("Priya", False))
        self.assertIn("Guest 1 is Priya", r["error"]); self.assertIn("at lotus.example", r["error"]); self.assertIn("account", r["error"])
        self.assertEqual(g.assign(CONV, self.v("ana"), 2.0), "Priya")                        # still named while she's here
        g.end()
        self.assertIsNone(g.assign(CONV2, self.v("ana"), 2.0))
        self.assertEqual(g.assign(CONV2, self.v("ana"), 2.0), "Guest 2")                     # a guest again in the next visit
        g = self.guests()
        self.assertIsNone(g.assign(CONV2, self.v("ana"), 2.0))                               # and after a restart
        self.assertEqual(g.assign(CONV2, self.v("ana"), 2.0), "Guest 1")
        self.assertEqual(os.listdir(speaker.SPK), [])

    def saved(self):
        """A guests.npz from before Dec 7: Ana, Bo and Cy."""
        np.savez(self.path, names=np.array(["Ana", "Bo", "Cy"]), added=np.array(["2026-11-20"] * 3), who=np.repeat(np.arange(3), 2),
                 **{"emb_" + m: np.stack([self.v(w)[m] for w in ("ana", "bo", "cy") for _ in range(2)]) for m in DIM})

    def test_a_voice_saved_before_is_not_matched_and_not_deleted(self):
        self.saved()
        with open(self.path, "rb") as f: was = f.read()
        g = self.guests()
        self.assertIsNone(g.assign(CONV, self.v("ana", 0.1), 3.0))
        self.assertEqual(g.assign(CONV, self.v("ana", 0.1), 3.0), "Guest 1")
        with open(self.path, "rb") as f: self.assertEqual(f.read(), was)

    def test_the_exact_spelling_is_deleted_first(self):
        np.savez(self.path, names=np.array(["Priya", "priya"]), who=np.array([0, 1]), **{"emb_" + m: np.zeros((2, d)) for m, d in DIM.items()})
        self.assertTrue(speaker.forget_guest("priya")); self.assertEqual(list(speaker.saved_guests()), ["Priya"])

    def test_the_command_line_lists_and_deletes_one(self):
        self.saved(); bo = np.load(self.path)["emb_campp"][4:]
        out = io.StringIO()
        with contextlib.redirect_stdout(out): speaker._main(["guests"]); speaker._main(["forget", "bo"]); speaker._main(["forget", "bo"])
        self.assertIn("Cy: 2 vectors", out.getvalue()); self.assertIn("deleted bo's voice\nno voice of bo", out.getvalue())
        with np.load(self.path) as d:
            self.assertEqual((list(d["names"]), list(d["who"]), len(d["added"])), (["Ana", "Cy"], [0, 0, 1, 1], 2))
            np.testing.assert_array_equal(d["emb_campp"][2:], bo)                            # Cy's rows are still Cy's
        self.assertTrue(speaker.forget_guest("Ana") and speaker.forget_guest("Cy")); self.assertEqual(os.listdir(speaker.SPK), [])

    def test_vectors_go_when_the_conversation_ends(self):
        g = self.guests()
        for w in ("ana", "ana", "ana", "bo"): g.assign(CONV, self.v(w), 2.0)
        g.end()
        self.assertTrue(all(v["sum"] is None for v in g.voices))
        self.assertEqual(g.pending, [])
        self.assertEqual(g.labels(), ["Guest 1"])                          # the label stays, for wrap-up naming
        self.assertEqual(g.name("Guest 1", "Priya")["name"], "Priya")
        self.assertIsNone(g.assign(CONV, self.v("ana"), 2.0))             # a late line can't join a dropped voice
        self.assertEqual(g.assign(CONV, self.v("ana"), 2.0), "Guest 2")

    def test_listen_keeps_guests_for_the_visit_and_never_logs_vectors(self):
        import listen
        lis = listen.Listener.__new__(listen.Listener)
        lis.guests = self.guests(); lis.said = []; lis.queued = []; lis.last_end = 1; lis.conv = CONV
        lis.room = mock.Mock(); lis.hand_over = lambda wait=False: None; lis.clock = lambda n: __import__("datetime").datetime(2026, 12, 3, 14)
        for _ in range(2): lis.guests.assign(CONV, self.v("ana"), 2.0)
        with mock.patch.object(listen, "HERE", self.dir.name): listen.Listener.close(lis)
        self.assertTrue(all(v["sum"] is not None for v in lis.guests.voices))   # a lull isn't the end of the visit
        lis.guests.heard_at -= speaker.GUEST_VISIT_S; lis.last_end = 1
        with mock.patch.object(listen, "HERE", self.dir.name): listen.Listener.close(lis)
        self.assertTrue(all(v["sum"] is None for v in lis.guests.voices))       # half an hour with no unknown voice is
