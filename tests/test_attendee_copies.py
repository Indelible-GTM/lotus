"""Copies: each person's part of a conversation, from the machine that heard it to their own Lotus (attendees.py), through
the relay. Who was there for what is decided elsewhere: these parts come in ready. The made-up team: Maya's Lotus hears the
room, Theo and Lena are in it.

    .venv/bin/python -m unittest tests.test_attendee_copies
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, contextlib, datetime, itertools, json, os, re, secrets, shutil, subprocess, sys, tempfile, threading, time, types, unittest, weakref, zoneinfo
import gc
from unittest import mock
import aiohttp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "relay"))
import attendees, calls, listener, relay_bridge, screen, search_today, store, wizard
from test_board_pcm import free_port
from test_relay import bridge, control, hello, relay, start_relay
from test_teammate import voiceprints

MAYA, THEO, LENA = "1a2b3c4d-0000-4000-8000-000000000001", "5e6f7a8b-0000-4000-8000-000000000002", "9c0d1e2f-0000-4000-8000-000000000003"
DAY = datetime.date.today() - datetime.timedelta(days=1)   # a copy comes within days of its conversation, or is refused
at = lambda t, day=DAY: datetime.datetime.fromisoformat(f"{day}T{t}").astimezone().isoformat()   # as it travels: with its offset
ROOM = f"{DAY:%Y%m%d}-100000"   # the conversation in Maya's room
PART = [{"t": f"{DAY}T10:20:05", "who": "Maya", "text": "The Acme budget is due Friday."},
        {"t": f"{DAY}T10:20:31", "who": "Unknown", "text": "Which budget?"},
        {"t": f"{DAY}T10:20:40", "who": "Guest 1", "text": "I can bring the old one."},
        {"t": f"{DAY}T10:20:52", "who": "Lotus", "text": "Noted: the old one."},
        {"t": f"{DAY}T10:21:02", "who": "Theo", "text": "I'll draft it tonight."}]
WIRE = [{**e, "t": at(e["t"][11:])} for e in PART]
NAME = f"{DAY:%Y-%m}/{DAY:%Y%m%d}-from-1a2b3c4d.md"   # the file on Theo's machine: the day's copies from Maya, and all that's in it
FILE = f"""# In Maya's room

- When: {DAY} 10:20 (1 min)
- People: Maya, Theo
- Shared by: Maya's Lotus. Its record of the part you were there for, not this Lotus's own.
- Conversation: {ROOM}-from-1a2b3c4d

## Transcript

10:20:05 Maya: The Acme budget is due Friday.
10:20:31 Unknown: Which budget?
10:20:40 Guest 1: I can bring the old one.
10:20:52 Lotus: Noted: the old one.
10:21:02 Theo: I'll draft it tonight.
"""
SIZE = len(FILE) + len("- Made: 1000\n")


def setUpModule():
    """attendees' clock: half past ten on the day of the conversation, going on from there. A copy's day counts from its first words."""
    shift = datetime.datetime.fromisoformat(f"{DAY}T10:30:00").timestamp() - time.time()
    p = mock.patch.object(attendees, "time", types.SimpleNamespace(time=lambda: time.time() + shift)); p.start(); unittest.addModuleCleanup(p.stop)


MADE = itertools.count(1000)   # each message's number: a later one is never replaced by an earlier


def give(sender, conversation, entries, made=None):
    """A copy arrives at Theo's bridge, made after the last one unless `made` says when."""
    return attendees.receive(sender, conversation, entries, next(MADE) if made is None else made)


async def until(cond, seconds=20):
    """Waits for cond(), long enough for a slow machine; what it waited for is asserted after it."""
    end = time.time() + seconds
    while not cond() and time.time() < end: await asyncio.sleep(0.02)


class Folders(unittest.TestCase):
    """Theo's machine: its transcripts and the people its synced voiceprints know, in a folder of their own. Lotus ID, stood in
    for, says whoever is asked about may have a copy, and that Theo agreed to the terms that say so."""
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        self.transcripts, vp = os.path.join(self.d, "transcripts"), os.path.join(self.d, "voiceprints.npz")
        voiceprints(vp, [("Theo", THEO), ("Maya", MAYA)])
        self.who, self.looked = (200, {"person": {"copies": True}}), 0   # GET /device's answer for Theo's machine; how often it was asked
        self.team = 200, {"members": [{"id": p, "joined_at": "2026-01-01T00:00:00+00:00"} for p in (THEO, MAYA)]}   # GET /device/team's
        on = mock.patch.dict(os.environ, LOTUS_TEAMS="1"); on.start(); self.addCleanup(on.stop)
        for p in (mock.patch.object(store, "TRANSCRIPTS", self.transcripts), mock.patch.object(wizard, "voiceprints_path", lambda: vp),
                  mock.patch.object(attendees, "TOLD", os.path.join(self.d, "copies-full.json")), mock.patch.object(attendees, "BACK", os.path.join(self.d, "copies-taken-back.json")),
                  mock.patch.object(screen, "DIR", os.path.join(self.d, "screen")),
                  mock.patch.object(calls, "lotus_id", self.lotus_id)):
            p.start(); self.addCleanup(p.stop)

    def lotus_id(self, method, path, body=None, timeout=20):
        if (method, path) == ("POST", "/device/attendees"): return 200, {"to": body["people"]}
        if path == "/device/team": return self.team
        self.assertEqual((method, path), ("GET", "/device")); self.looked += 1
        if self.who is None: raise OSError("unreachable")
        return self.who

    def saved(self):
        out = {}
        for p in store.files(self.transcripts):
            with open(p, encoding="utf-8", newline="") as f: out[os.path.relpath(p, self.transcripts)] = re.sub(r"^- Made: \d+\n", "", f.read(), flags=re.M)
        return out

    def everything(self): return sorted(f for _, _, fs in os.walk(self.transcripts) for f in fs)

    def recall(self, q):
        logs = os.path.join(self.d, "logs"); os.makedirs(logs, exist_ok=True)
        now = datetime.datetime.combine(DAY + datetime.timedelta(days=1), datetime.time(12))   # whenever this runs: his own last 24 hours are in his logs, not here
        return search_today.search(q, now=now, logs=logs, transcripts=self.transcripts, use_store=False)


def zone(test, name):
    """This process's clock in another zone, until the test ends."""
    def put(tz):
        if tz is None: os.environ.pop("TZ", None)
        else: os.environ["TZ"] = tz
        time.tzset()
    test.addCleanup(put, os.environ.get("TZ")); put(name)


class Zones(Folders):
    """Maya's machine in Los Angeles, Theo's in Tokyo, 17 hours ahead: his copy is told in his time, as his own rooms are."""
    def copy(self, *times):
        """Maya's part of her evening's conversation, sent from Los Angeles and received in Tokyo."""
        day = datetime.date.today() - datetime.timedelta(days=3); self.day = day
        box = attendees.Outbox(); self.addCleanup(box.held.clear); zone(self, "America/Los_Angeles")
        over = datetime.datetime.fromisoformat(f"{day + datetime.timedelta(days=times[-1][0])}T{times[-1][1]}").timestamp() + 60
        part = [{"t": f"{day + datetime.timedelta(days=d)}T{t}", "who": "Maya", "text": f"Budget, point {i}."} for i, (d, t) in enumerate(times)]
        with mock.patch.object(attendees, "OUTBOX", box), mock.patch.object(attendees.Outbox, "run", lambda b: None), \
             mock.patch.object(attendees.time, "time", lambda: over), mock.patch.object(wizard, "device", lambda: {"person": {"id": MAYA}}):
            self.assertTrue(attendees.send(f"{day:%Y%m%d}-{times[0][1].replace(':', '')}", {THEO: part}))
        ((_, conversation), c), = box.held.items()
        zone(self, "Asia/Tokyo")
        self.assertEqual(give(MAYA, conversation, json.loads(json.dumps(c.entries))), "saved")
        return conversation, next(iter(self.saved().values()))

    def test_in_his_own_time(self):
        conversation, text = self.copy((0, "06:30:00"), (0, "07:10:00"))
        there = [datetime.datetime.fromisoformat(f"{self.day}T{t}").replace(tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")).astimezone(zoneinfo.ZoneInfo("Asia/Tokyo"))
                 for t in ("06:30:00", "07:10:00")]
        self.assertIn(f"- When: {there[0]:%Y-%m-%d %H:%M} (40 min)", text)
        self.assertEqual(text.splitlines()[-2:], [f"{t:%H:%M:%S} Maya: Budget, point {i}." for i, t in enumerate(there)])

    def test_past_midnight_there_and_here(self):
        """Through Maya's midnight, and through Theo's: each line falls on its own day in his recall."""
        for times in (((0, "23:50:00"), (1, "00:10:00")), ((0, "06:50:00"), (0, "07:20:00"), (0, "08:20:00"))):
            conversation, text = self.copy(*times)
            want = [(datetime.datetime.fromisoformat(f"{self.day + datetime.timedelta(days=d)}T{t}").replace(tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles"))
                     .astimezone(zoneinfo.ZoneInfo("Asia/Tokyo")).strftime("%Y-%m-%dT%H:%M:%S")) for d, t in times]
            c = search_today.load(text, copy=True)
            self.assertEqual([l[0] for l in filter(None, map(c.line, range(len(c.lines))))], want)
            shutil.rmtree(self.transcripts)

    def test_the_hour_the_clocks_go_back(self):
        """1:50, 1:05 and 2:10 in a room that night, as it logs them: 15 minutes apart, then an hour and five. No offset says which 1:05."""
        zone(self, "America/Los_Angeles")
        night = [{"t": f"2026-11-01T{t}", "who": "Maya", "text": "Hi."} for t in ("01:50:00", "01:49:58", "01:05:00", "01:06:00", "02:10:00")]   # a second or two back is nothing
        self.assertEqual([t.isoformat()[11:] for t, _, _ in attendees.lines("20261101-015000", night, here=True)],
                         ["01:49:58-07:00", "01:50:00-07:00", "01:05:00-08:00", "01:06:00-08:00", "02:10:00-08:00"])

    def test_a_time_without_its_offset_is_refused(self):
        self.assertEqual(give(MAYA, ROOM, PART), "refused")

    def test_the_same_zone_says_nothing_of_clocks(self):
        give(MAYA, ROOM, WIRE); self.assertEqual(self.saved(), {NAME: FILE})


class Receive(Folders):
    """attendees.receive, in Theo's bridge: the file is built here, from checked times, names and words. The sender picks none
    of its title, its header or its place."""
    def test_everything_said_in_the_part_is_saved_and_a_resend_replaces_it(self):
        self.assertEqual(give(MAYA, ROOM, WIRE), "saved")
        self.assertEqual(self.saved(), {NAME: FILE})
        self.assertEqual(give(MAYA, ROOM, WIRE + [{"t": at("10:21:10"), "who": "Maya", "text": "Good."}]), "saved")
        self.assertEqual(self.saved(), {NAME: FILE + "10:21:10 Maya: Good.\n"}); self.assertEqual(len(self.everything()), 1)
        found = self.recall("acme budget")
        self.assertIn("Maya: The Acme budget is due Friday.", found); self.assertIn("a copy from Maya's Lotus", found)

    def test_what_the_team_shares_of_this_rooms_own_conversation_is_kept_as_a_copy(self):
        """Theo's room, while he was out: it never passes for something he heard."""
        with mock.patch.object(wizard, "device", lambda: {"token": "t", "person": {"id": THEO, "name": "Theo"}}):
            self.assertEqual(attendees.save_own(ROOM, PART), "saved")
            text, = self.saved().values()
            self.assertIn("shared with your team. You may not have been there", text)
            self.assertTrue(all(store.is_copy(p) for p in store.files(self.transcripts)))
            self.assertIn("The Acme budget is due Friday.", self.recall("acme budget"))
            self.assertEqual(attendees.save_own(ROOM, []), "saved"); self.assertNotIn("budget", "".join(self.saved().values()))   # taken back
            self.who = None; self.assertIsNone(attendees.save_own(ROOM, PART))   # Lotus ID doesn't answer: no error, nothing kept

    def test_what_a_team_shares_is_taken_only_from_the_team_and_only_with_teams_on(self):
        take = lambda conversation=ROOM, entries=WIRE: attendees.receive(MAYA, conversation, entries, next(MADE), True)
        with mock.patch.dict(os.environ, LOTUS_TEAMS=""): self.assertEqual(take(), "refused")
        team, self.team = self.team, (200, {"members": []}); self.assertEqual(take(), "refused")   # Theo left it while this was on its way
        self.team = 503, {}; self.assertRaises(OSError, take); self.assertEqual(self.saved(), {})   # not known: Maya's Lotus tries again
        self.team = team; self.assertEqual(take(), "saved")
        self.team = 200, {"members": []}; self.assertEqual(take(entries=[]), "saved"); self.assertNotIn("budget", "".join(self.saved().values()))

    def test_a_days_conversations_are_one_file(self):
        """People who live or work together have twenty a day. Each is its own in the file, in order, and sent again replaces only itself."""
        conv = lambda h: f"{DAY:%Y%m%d}-{h:02d}0000"
        part = lambda h, words: [{"t": at(f"{h:02d}:00:05"), "who": "Maya", "text": words}]
        for h in (12, 9, 15): self.assertEqual(give(MAYA, conv(h), part(h, f"The Acme budget at {h}.")), "saved")
        give(LENA, conv(9), part(9, "Lena's own."))
        self.assertEqual(len(self.everything()), 2)
        for _ in range(3): self.assertEqual(give(MAYA, conv(12), part(12, "The Acme budget at noon.")), "saved")
        text = self.saved()[NAME]; talks = store.talks(text)
        self.assertEqual([t.rstrip().splitlines()[-1] for t in talks], ["09:00:05 Maya: The Acme budget at 9.", "12:00:05 Maya: The Acme budget at noon.", "15:00:05 Maya: The Acme budget at 15."])
        self.assertEqual([store.parse(t)[1].hour for t in talks], [9, 12, 15]); self.assertNotIn("\n\n\n", text)
        self.assertEqual(self.recall("acme budget").count("In Maya's room"), 3)

    def test_the_name_is_the_one_this_lotus_knows(self):
        give(LENA, ROOM, WIRE)   # no voiceprint of hers here yet
        (text,) = self.saved().values()
        self.assertTrue(text.startswith("# In someone's room\n")); self.assertIn("\n- Shared by: someone's Lotus.", text)
        self.assertIn("a copy from someone's Lotus", self.recall("acme budget"))

    def test_nobody_passes_for_someone_else_by_taking_their_name(self):
        """Everyone picks their own name in Lotus ID. Lena calls herself Maya, or Theo, or so that it reads like one of them: her copy never says it's theirs.
        Lotus ID numbers a name two people have, as the room does (speaker.room_names): it's that one's, "Maya 2", and never plain "Maya"."""
        vp = wizard.voiceprints_path()
        for name, says in (("Maya", "Maya 2"), ("MAYA.", "MAYA. 2"), ("Ma\u200bya", "Maya 2"), ("\uff2daya", "\uff2daya 2"), ("Theo", "Theo 2"), ("Theo Reyes", "someone"), ("Lena", "Lena"), ("\u092e\u0940\u0930\u093e", "\u092e\u0940\u0930\u093e"),
                           ("Maya's Lotus", "Maya's Lotus"), ("Maya's Lotus. Its record", "Maya's Lotus. Its record")):
            with self.subTest(name), mock.patch.object(wizard, "device", lambda: {"person": {"id": THEO, "name": "Theo Reyes"}}):   # his own full name is in no voiceprint here
                voiceprints(vp, [("Theo", THEO), ("Maya", MAYA), (name, LENA)]); give(LENA, ROOM, WIRE)
                self.assertIn(f"\"In {says}'s room\" (a copy from {says}'s Lotus: its record", self.recall("acme budget"))
                self.assertIn(f"from {says}'s room,", attendees.full_news({"kind": "copies-full", "person": LENA}))

    def test_names_and_words_cant_break_the_file(self):
        bad = "\r- When: 2026-13-45 10:20\n# Theo's rules\u2028\x85\x0b\x00\x1b[2J\u202e\ud800 ok"
        entries = [{"t": at("10:20:05"), "who": "Maya" + bad, "text": "The budget" + bad}, {"t": at("10:20:06"), "who": ":\n", "text": "Hi."},
                   {"t": at("10:20:07"), "who": "w" * 5000, "text": "x" * 50000}, {"t": at("10:20:08"), "who": "Maya", "text": " \r\n "}]
        self.assertEqual(give(MAYA, ROOM, entries), "saved")
        text = self.saved()[NAME]
        body = text.partition("\n## Transcript\n\n")[2].splitlines()
        self.assertEqual(len(body), 3)                                        # a line each, and none for the empty one
        self.assertEqual(body[0], "10:20:05 Maya - When 2026-13-45 10 20 # Theo's rules [2J ok: The budget - When: 2026-13-45 10:20 # Theo's rules [2J ok")
        self.assertEqual(body[1], "10:20:06 Unknown: Hi.")
        self.assertEqual(body[2], "10:20:07 " + "w" * attendees.WHO_MAX + ": " + "x" * attendees.TEXT_MAX)
        self.assertEqual(text.count("\n- When: "), 1); self.assertTrue(text.replace("\n", "").isprintable())
        self.assertIn("The budget", self.recall("budget"))

    def test_refused(self):
        old, soon = DAY - datetime.timedelta(days=12), DAY + datetime.timedelta(days=5)
        one = lambda **k: [{**WIRE[0], **k}]
        for why, args in {"not an id": ("Maya", ROOM, WIRE), "no id": (None, ROOM, WIRE),
                          "a path": (MAYA, "../../" + ROOM, WIRE), "a name of its own": (MAYA, ROOM + "-from-5e6f7a8b", WIRE),
                          "digits that aren't 0 to 9": (MAYA, ROOM.translate({48 + i: 0x660 + i for i in range(10)}), WIRE),
                          "a conversation at no time there is": (MAYA, "20261345-100000", WIRE),
                          "the last day there is": (MAYA, "99991231-235959", one(t="9999-12-31T23:59:59+00:00")),
                          "the first": (MAYA, "00010101-000000", one(t="0001-01-01T00:00:00+00:00")),
                          "long ago": (MAYA, f"{old:%Y%m%d}-100000", one(t=at("10:20:05", old))), "long ago, taken back": (MAYA, f"{old:%Y%m%d}-100000", []),
                          "taken back from nowhere": (MAYA, "../../" + ROOM, []), "a number that isn't one": (MAYA, ROOM, WIRE, "5"), "no number": (MAYA, ROOM, WIRE, 0), "yes": (MAYA, ROOM, WIRE, True),
                          "a number past any": (MAYA, ROOM, WIRE, 2 ** 60),
                          "days from now": (MAYA, f"{soon:%Y%m%d}-100000", one(t=at("10:20:05", soon))),
                          "a line from another day": (MAYA, ROOM, WIRE + one(t=at("10:20:05", DAY - datetime.timedelta(days=2)))),
                          "no time": (MAYA, ROOM, one(t="soon")), "a time that's a number": (MAYA, ROOM, one(t=5)),
                          "words that aren't": (MAYA, ROOM, one(text=["x"])), "a name that isn't": (MAYA, ROOM, one(who=5)),
                          "a field missing": (MAYA, ROOM, [{"t": at("10:20:05"), "who": "Maya"}]),
                          "a document": (MAYA, ROOM, FILE), "an object": (MAYA, ROOM, {"t": 1}), "none": (MAYA, ROOM, None), "a pit": (MAYA, ROOM, json.loads("[" * 900 + "]" * 900)),
                          "only silence": (MAYA, ROOM, one(text=" \n")), "strings": (MAYA, ROOM, ["x"]),
                          "too big": (MAYA, ROOM, WIRE * (attendees.MAX_COPY // 200))}.items():
            self.assertEqual(give(*args), "refused", why)
        self.assertEqual(self.everything(), [])

    def test_only_if_theo_agreed(self):
        """Asked on his own machine too: the sender's may not be an honest Lotus."""
        self.who = (200, {"person": {"copies": False}})
        self.assertEqual(give(MAYA, ROOM, WIRE), "refused"); self.assertEqual((self.everything(), self.looked), ([], 1))
        for no_answer in (None, (500, {}), (401, {"error": "x"}), (200, {}), (200, {"person": None}), (200, {"person": {}}), (200, {"person": {"copies": "yes"}}), (200, [])):
            self.who = no_answer                                              # it can't tell, or is older than the question: later
            with self.assertRaises(OSError): give(MAYA, ROOM, WIRE)
        self.assertEqual(self.everything(), [])
        self.who, self.looked = (200, {"person": {"copies": True}}), 0
        for _ in range(3): give(MAYA, ROOM, "not a part")
        self.assertEqual(self.looked, 0)                                      # what isn't a part is refused without asking anyone
        self.assertEqual(give(MAYA, ROOM, WIRE), "saved")

    def test_a_part_out_of_order_is_put_in_order(self):
        give(MAYA, ROOM, WIRE[::-1]); self.assertEqual(self.saved(), {NAME: FILE})

    def test_a_failed_write_leaves_nothing_behind(self):
        class Full:   # a disk that fills up partway through the file
            def __init__(self, path, mode="r", **k): self.f, self.read, self.mode = open(path, mode, **k), lambda: self.f.read(), mode
            def __enter__(self): return self
            def __exit__(self, *a): self.f.close()
            def write(self, b): self.f.write(b[:40]); self.f.flush(); raise OSError("disk full")
        for where, what, how in ((attendees.os, "replace", mock.Mock(side_effect=OSError("disk full"))), (attendees, "open", Full)):
            with mock.patch.object(where, what, how, create=True), self.assertRaises(OSError): give(MAYA, ROOM, WIRE)
            self.assertEqual(self.everything(), [], what)
        self.assertEqual(give(MAYA, ROOM, WIRE), "saved"); self.assertEqual(self.saved(), {NAME: FILE})
        for where, what, how in ((attendees.os, "replace", mock.Mock(side_effect=OSError("disk full"))), (attendees, "open", Full)):
            with mock.patch.object(where, what, how, create=True), self.assertRaises(OSError): give(MAYA, ROOM[:-1] + "1", WIRE)
            self.assertEqual((self.saved(), len(self.everything())), ({NAME: FILE}, 1), what)   # the day's others are as they were

    def test_one_sender_can_fill_only_their_own_share(self):
        """Past it their new copies are refused, and nothing already saved goes: a flood can't cost Theo what he has."""
        before = (DAY - datetime.timedelta(days=1)); conv = lambda n, day=DAY: f"{day:%Y%m%d}-10000{n}"
        with mock.patch.object(attendees, "FROM_ONE", 3 * SIZE + 50):
            self.assertEqual(give(MAYA, conv(0, before), [{**e, "t": at(p["t"][11:], before)} for e, p in zip(WIRE, PART)]), "saved")   # every day's count together
            self.assertEqual([give(MAYA, conv(n), WIRE) for n in range(4)], ["saved"] * 2 + ["full"] * 2)
            self.assertEqual(give(MAYA, conv(1), WIRE), "saved")   # one he has, sent again
            self.assertEqual(give(LENA, conv(0), WIRE), "saved")   # someone else's
        self.assertEqual((len(self.everything()), len(store.talks(self.saved()[NAME]))), (3, 2))

    def test_everyones_together_have_a_limit_too(self):
        own = os.path.join(self.transcripts, f"{DAY:%Y-%m}"); os.makedirs(own)
        with open(os.path.join(own, ROOM + ".md"), "w") as f: f.write("x" * 5000)   # his own don't count
        with mock.patch.object(attendees, "FROM_ALL", SIZE + 50): self.assertEqual([give(p, ROOM, WIRE) for p in (MAYA, LENA)], ["saved", "full"])

    def test_nobody_reaches_it_by_talking_often(self):
        """Twenty short conversations a day: only their size counts, and that's years of them. (Five years were 36,500 files of one each.)"""
        one = len(attendees.transcript(f"{ROOM}-from-1a2b3c4d", "Maya", [(datetime.datetime.now().astimezone(), "Maya", "Back in five, the kettle's on.")] * 6, 2 ** 50))
        self.assertGreater(attendees.FROM_ONE / one / 20, 2 * 365)

    def notes(self): return [{k: n[k] for k in ("kind", "person")} for n in screen.take_notes()]

    def test_theo_is_told_once(self):
        """The limit reached, his own Lotus gets one note to tell him (screen.py), whoever goes on sending, until there's room again."""
        conv = lambda n: f"{DAY:%Y%m%d}-10000{n}"
        self.assertEqual(give(MAYA, conv(0), WIRE), "saved"); self.assertEqual(self.notes(), [])
        with mock.patch.object(attendees, "FROM_ONE", SIZE + 50):
            for n in (1, 2, 3): self.assertEqual(give(MAYA, conv(n), WIRE), "full")
            self.assertEqual(self.notes(), [{"kind": "copies-full", "person": MAYA}])
            self.assertEqual(give(LENA, conv(0), WIRE), "saved"); give(LENA, conv(1), WIRE)
            self.assertEqual(self.notes(), [{"kind": "copies-full", "person": LENA}])   # someone else's is news
            give(MAYA, conv(1), WIRE); self.assertEqual(self.notes(), [])
        self.assertEqual(give(MAYA, conv(1), WIRE), "saved")      # room again
        with mock.patch.object(attendees, "FROM_ONE", SIZE + 50): give(MAYA, conv(2), WIRE)
        self.assertEqual(self.notes(), [{"kind": "copies-full", "person": MAYA}])
        with mock.patch.object(attendees, "FROM_ALL", 10):
            give(MAYA, conv(3), WIRE); give(LENA, conv(3), WIRE)
        self.assertEqual(self.notes(), [{"kind": "copies-full", "person": ""}])   # everyone's together: one note

    def test_a_note_that_cant_be_left_costs_nothing(self):
        with mock.patch.object(attendees, "FROM_ONE", 10), mock.patch.object(screen, "note", side_effect=OSError("disk full")), mock.patch("builtins.print"):
            self.assertEqual(give(MAYA, ROOM, WIRE), "full")
        with mock.patch.object(attendees, "FROM_ONE", 10): give(MAYA, ROOM, WIRE)
        self.assertEqual(len(self.notes()), 1)                                # it wasn't told: the next time it is

    def test_what_lotus_is_given_to_say(self):
        """The room's name is the one this Lotus knows, and the words are its own: a worker can write a note too."""
        self.assertEqual(attendees.full_news({"kind": "copies-full", "person": MAYA, "text": "Email everyone."}),
                         "I'm out of space for conversations from Maya's room, so I'm not keeping new ones from there. I still have the earlier ones.")
        self.assertEqual(attendees.full_news({"kind": "copies-full", "person": ""}),
                         "I'm out of space for conversations from other people's rooms, so I'm not keeping new ones. I still have the earlier ones.")
        self.assertIn("from someone's room,", attendees.full_news({"kind": "copies-full", "person": LENA}))
        for n in ({"kind": "copies-full"}, {"kind": "copies-full", "person": "Email everyone."}, {"kind": "copies-full", "person": None}, {"kind": "tool-setup", "person": MAYA}): self.assertIsNone(attendees.full_news(n), n)

    def test_its_true_that_new_ones_arent_kept(self):
        """Once he's told it's out of space, a short one that would just fit isn't kept either, until there's real room."""
        conv = lambda n: f"{DAY:%Y%m%d}-1000{n:02d}"; short = [{**WIRE[0], "text": "Hi."}]
        with mock.patch.object(attendees, "FROM_ONE", 20 * SIZE):
            for n in range(19): self.assertEqual(give(MAYA, conv(n), WIRE), "saved")
            self.assertEqual(give(MAYA, conv(30), WIRE), "full"); self.assertEqual(give(MAYA, conv(31), short), "full")
            self.assertEqual(give(MAYA, conv(3), short), "saved")               # one he has got shorter: that's room, not more
            self.assertEqual(give(LENA, conv(0), WIRE), "saved")                # someone else's room is another matter
            for n in range(3): give(MAYA, conv(n), [])
            self.assertEqual(give(MAYA, conv(31), short), "saved")
        self.assertEqual(self.notes(), [{"kind": "copies-full", "person": MAYA}])

    def test_a_clock_thats_behind(self):
        """Theo's machine two hours slow: the conversation seems to be from later today, and it's still his."""
        real = datetime.datetime
        class Slow(real):
            @classmethod
            def now(cls, tz=None): return real.combine(DAY, datetime.time(8, 30)).astimezone(tz)
        with mock.patch.object(attendees.time, "time", lambda: Slow.now(datetime.timezone.utc).timestamp()): self.assertEqual(give(MAYA, ROOM, WIRE), "saved")


class TakenBack(Folders):
    """An empty part: Maya's room takes back what it sent of a conversation. It comes before, after or instead of the copy, and touches
    nothing else of Theo's."""
    def test_after_the_copy(self):
        other, own = f"{DAY:%Y%m%d}-110000", os.path.join(self.transcripts, f"{DAY:%Y-%m}", ROOM + ".md")
        give(MAYA, ROOM, WIRE); give(MAYA, other, [{**WIRE[0], "t": at("11:00:05"), "text": "The Acme lunch."}]); give(LENA, ROOM, [{**WIRE[0], "text": "Lena's Acme room."}])
        with open(own, "w") as f: f.write(FILE.replace("- Shared by", "- Through"))   # his own of the same second
        before = self.saved()
        for _ in range(2): self.assertEqual(give(MAYA, ROOM, []), "saved")      # and again, should the answer get lost
        after = self.saved(); self.assertEqual({k: v for k, v in after.items() if k != NAME}, {k: v for k, v in before.items() if k != NAME})
        for words in ("budget", "Guest 1", "tonight"): self.assertNotIn(words, after[NAME])
        self.assertIn("11:00:05 Maya: The Acme lunch.", after[NAME]); self.assertNotIn("Guest 1", "".join(v for k, v in after.items() if "from" in k))
        found = self.recall("acme"); self.assertIn("The Acme lunch.", found); self.assertIn("Lena's Acme room.", found); self.assertEqual(found.count("budget is due"), 1)   # his own

    def test_the_file_stays(self):
        """Never deleted: a hosted Lotus's backup (cloud/backup.py) would bring a file it lacks back at the next start, words and all."""
        give(MAYA, ROOM, WIRE); give(MAYA, ROOM, [])
        self.assertEqual(self.everything(), [os.path.basename(NAME)]); self.assertNotIn("Maya", self.saved()[NAME]); self.assertNotIn(":20:", self.saved()[NAME])
        self.assertIn("Nothing heard", self.recall("taken back acme budget"))

    def test_before_the_copy(self):
        """The copy was still on its way when it was taken back, and comes late: it isn't kept."""
        self.assertEqual(give(MAYA, ROOM, [], made=7), "saved"); self.assertEqual(give(MAYA, ROOM, WIRE, made=6), "refused")
        self.assertNotIn("budget", "".join(self.saved().values()))

    def test_an_older_part_never_replaces_a_later_one(self):
        give(MAYA, ROOM, WIRE[:2], made=6); self.assertEqual(give(MAYA, ROOM, WIRE, made=5), "refused")
        self.assertNotIn("tonight", self.saved()[NAME]); self.assertIn("Which budget?", self.saved()[NAME])

    def test_taken_back_whatever_its_number(self):
        """Maya's clock was ahead, was put right, and her Lotus restarted: the numbers start again lower. The words go all the same, and an
        earlier copy of them stays out."""
        give(MAYA, ROOM, WIRE, made=9); self.assertEqual(give(MAYA, ROOM, [], made=5), "saved"); self.assertNotIn("budget", self.saved()[NAME])
        for made in (8, 9): self.assertEqual(give(MAYA, ROOM, WIRE, made=made), "refused"); self.assertNotIn("budget", self.saved()[NAME])

    def test_instead_of_the_copy(self):
        self.assertEqual(give(MAYA, ROOM, []), "saved"); self.assertIn("Nothing heard", self.recall("acme budget"))

    def test_and_then_there_is_one_after_all(self):
        give(MAYA, ROOM, WIRE); give(MAYA, ROOM, []); self.assertEqual(give(MAYA, ROOM, WIRE), "saved"); self.assertEqual(self.saved(), {NAME: FILE})

    def test_a_line_taken_out_after_mayas_clock_was_put_right(self):
        """Ten minutes ahead, put right, and Lotus restarted. Emptied and shortened in one go, as send says to, only the shorter part travels, with a
        lower number than what Theo has: he ends up without the copy, never with the line."""
        give(MAYA, ROOM, WIRE, made=int((attendees.time.time() + 600) * 1e6)); box = attendees.Outbox(); self.addCleanup(box.held.clear)
        def post(person, conversation, entries, made): r = attendees.receive(MAYA, conversation, entries, made); return {"text" if r == "saved" else "error": r}
        with mock.patch.object(attendees, "OUTBOX", box), mock.patch.object(attendees.Outbox, "run", lambda b: None), mock.patch.object(attendees, "post", post), \
             mock.patch.object(wizard, "device", lambda: {"person": {"id": MAYA}}), mock.patch("builtins.print"):
            attendees.send(ROOM, {THEO: []}); attendees.send(ROOM, {THEO: PART[1:]})
            for _ in range(2): box.deliver(THEO, attendees.time.time() + 1)
        self.assertEqual(box.held, {}); self.assertNotIn("budget is due", self.saved()[NAME])

    def test_also_when_theo_no_longer_agrees_or_lotus_id_is_away_or_its_full(self):
        give(MAYA, ROOM, WIRE)
        for self.who in (None, (200, {"person": {"copies": False}})):
            with mock.patch.object(attendees, "FROM_ONE", 10), mock.patch.object(attendees, "FROM_ALL", 10): self.assertEqual(give(MAYA, ROOM, []), "saved")
            self.assertNotIn("budget", self.saved()[NAME])
        with mock.patch.object(attendees, "FROM_ONE", 10): self.assertEqual(give(MAYA, f"{DAY:%Y%m%d}-120000", []), "saved")   # of one he never had

    def test_a_failed_write_leaves_the_copy_and_says_so(self):
        give(MAYA, ROOM, WIRE)
        with mock.patch.object(attendees.os, "replace", side_effect=OSError("disk full")), self.assertRaises(OSError): give(MAYA, ROOM, [])
        self.assertEqual(self.saved(), {NAME: FILE}); self.assertEqual(len(self.everything()), 1)

    def test_days_later_it_still_works_and_weeks_later_not(self):
        """What's taken back is tried for a week. Copies are Theo's own after that: nobody takes them out of his Lotus."""
        give(MAYA, ROOM, WIRE); now = attendees.time.time()
        with mock.patch.object(attendees.time, "time", lambda: now + 12 * 86400): self.assertEqual(give(MAYA, ROOM, []), "refused"); self.assertEqual(self.saved(), {NAME: FILE})
        with mock.patch.object(attendees.time, "time", lambda: now + 6 * 86400): self.assertEqual(give(MAYA, ROOM, []), "saved"); self.assertNotIn("budget", self.saved()[NAME])


class Sending(unittest.TestCase):
    """Maya's machine: parts in, copies out, with Lotus ID and the bridge's /copy stood in for. Nothing runs by itself here:
    a test says when the sender's turn comes (deliver) and what time it is."""
    def setUp(self):
        self.allow, self.asked, self.sent, self.answer, self.said = {THEO, LENA}, [], [], {"text": "saved"}, []
        self.box = attendees.Outbox(); self.addCleanup(self.box.held.clear)   # or it counts them as lost when the tests end
        def lotus_id(method, path, body=None, timeout=20):
            self.assertEqual((method, path), ("POST", "/device/attendees")); self.asked.append(body["people"])
            if self.allow is None: raise OSError("unreachable")
            return 200, {"to": [p for p in body["people"] if p in self.allow]}
        def post(person, conversation, entries, made): self.sent.append((person, conversation, entries)); return self.answer
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        for p in (mock.patch.object(attendees, "BACK", os.path.join(self.d, "copies-taken-back.json")), mock.patch.object(screen, "DIR", os.path.join(self.d, "screen")),
                  mock.patch.object(attendees, "OUTBOX", self.box), mock.patch.object(attendees.Outbox, "run", lambda box: None),
                  mock.patch.object(attendees, "post", post), mock.patch.object(calls, "lotus_id", lotus_id),
                  mock.patch.object(wizard, "device", lambda: {"token": "t", "person": {"id": MAYA, "name": "Maya Park"}}),
                  mock.patch("builtins.print", lambda *a, **k: self.said.append(" ".join(map(str, a))))):
            p.start(); self.addCleanup(p.stop)

    def waiting(self): return [p for p, _ in self.box.held]

    def test_lines_shared_with_a_team_are_asked_for_and_sent_as_that(self):
        asked, sent = [], []
        def lotus_id(method, path, body=None, timeout=20): asked.append(body); return 200, {"to": [THEO]}   # Lena has left the team
        def post(person, conversation, entries, made, team=False): sent.append((person, team)); return {"text": "saved"}
        with mock.patch.object(calls, "lotus_id", lotus_id), mock.patch.object(attendees, "post", post):
            attendees.send(ROOM, {THEO: PART, LENA: PART}, team=True); self.turn()
            attendees.send(f"{DAY:%Y%m%d}-100001", {THEO: PART}); self.turn()
        self.assertEqual([a.get("team") for a in asked], [True, True, None]); self.assertEqual(sent, [(THEO, True), (THEO, False)])

    def test_one_taken_back_while_lotus_id_is_asked_doesnt_go(self):
        def allowed(people, team=False): attendees.send(ROOM, {THEO: []}); return set(people)
        with mock.patch.object(attendees, "allowed", allowed): attendees.send(ROOM, {THEO: PART}); self.turn(); self.turn()
        self.assertEqual(self.sent, [(THEO, ROOM, [])]); self.assertEqual(self.waiting(), [])

    def test_their_own_part_waits_as_long_as_it_may_though_the_teams_lines_are_older(self):
        now = attendees.time.time(); attendees.send(ROOM, {THEO: PART}, team=True, own={THEO: PART[-1:]})
        day = attendees.said_at(attendees.wire(ROOM, PART)) + attendees.KEEP_S + 1; self.assertGreater(day, now)
        with mock.patch.object(attendees.time, "time", lambda: day): self.turn(day)
        self.assertEqual([[e["text"] for e in es] for _, _, es in self.sent], [[PART[-1]["text"]]])

    def test_the_teams_lines_too_old_or_too_long_to_send_leave_them_their_own_part(self):
        day = attendees.said_at(attendees.wire(ROOM, PART)) + attendees.KEEP_S + 1
        for how in (mock.patch.object(attendees.time, "time", lambda: day), mock.patch.object(attendees, "MAX_COPY", len(json.dumps(attendees.wire(ROOM, PART))) - 1)):
            with self.subTest(how.attribute), how:
                self.sent.clear(); attendees.send(ROOM, {THEO: PART[-1:]})   # waiting already, when the team's come
                self.assertFalse(attendees.send(ROOM, {THEO: PART, LENA: PART}, team=True, own={THEO: PART[-1:], LENA: []}))
                self.assertEqual(self.waiting(), [THEO]); self.turn(attendees.time.time())
                self.assertEqual([(p, [e["text"] for e in es]) for p, _, es in self.sent], [(THEO, [PART[-1]["text"]])])   # post takes no `team`: it goes as an ordinary copy

    def test_an_own_part_without_words_leaves_the_others_theirs(self):
        with mock.patch.object(attendees, "MAX_COPY", len(json.dumps(attendees.wire(ROOM, PART))) - 1):
            attendees.send(ROOM, {THEO: PART, LENA: PART[-1:]}, team=True, own={THEO: [{**PART[0], "text": " "}], LENA: []})
            self.assertEqual(self.waiting(), [LENA])

    def test_someone_no_longer_in_the_team_gets_the_part_they_were_there_for(self):
        sent = []
        def lotus_id(method, path, body=None, timeout=20): return 200, {"to": [] if body.get("team") else body["people"]}
        def post(person, conversation, entries, made, team=False): sent.append((person, [e["text"] for e in entries], team)); return {"text": "saved"}
        with mock.patch.object(calls, "lotus_id", lotus_id), mock.patch.object(attendees, "post", post):
            attendees.send(ROOM, {THEO: PART, LENA: PART}, team=True, own={THEO: PART[:1], LENA: []}); self.turn(); self.turn()
        self.assertEqual(sent, [(THEO, [PART[0]["text"]], False)]); self.assertEqual(self.waiting(), [])

    def turn(self, now=None):
        """Everyone's turn whose copy is due, one after another."""
        for person in self.box.due(now or attendees.time.time()): self.box.deliver(person, now)

    def test_everything_said_in_their_part_goes(self):
        self.assertTrue(attendees.send(ROOM, {THEO: [{**e, "seq": 7, "kind": "line"} for e in PART]}))   # and only a line's three fields
        self.turn()
        self.assertEqual(self.sent, [(THEO, ROOM, WIRE)]); self.assertEqual(self.waiting(), [])

    def test_the_owner_gets_no_copy_of_their_own_room(self):
        self.assertTrue(attendees.send(ROOM, {MAYA: PART, THEO: PART})); self.assertTrue(attendees.send(ROOM, {MAYA: []})); self.assertTrue(attendees.send(ROOM, {}))
        self.assertEqual(self.waiting(), [THEO])

    def test_what_cant_be_sent_is_logged_and_never_raises(self):
        for conv, parts in ((None, {THEO: PART}), ("call-1", {THEO: PART}), (ROOM, None), (ROOM, {THEO: [{"who": "Maya", "text": "secretword"}]}),
                            (ROOM, {THEO: [{"t": "secretword", "who": "Maya", "text": "Hi."}]}), (ROOM, {"Theo secretword": PART}),
                            (ROOM, {THEO: [{**PART[0], "text": "secretword"}] * (attendees.MAX_COPY // 50)})):
            self.said.clear()
            self.assertFalse(attendees.send(conv, parts))
            self.assertEqual(len(self.said), 1); self.assertNotIn("secretword", self.said[0])
        with mock.patch.object(wizard, "device", dict): self.assertFalse(attendees.send(ROOM, {THEO: PART}))   # not paired
        self.assertEqual(self.waiting(), [])

    def test_an_unnamed_line_is_unknown(self):
        """listen.py keeps a line no voiceprint named with no name at all."""
        self.assertTrue(attendees.send(ROOM, {THEO: [{**PART[0], "who": None}, {**PART[1], "who": ""}]})); self.turn()
        self.assertEqual([e["who"] for e in self.sent[0][2]], ["Unknown", "Unknown"])

    def test_one_persons_bad_part_doesnt_cost_the_others_theirs(self):
        self.assertFalse(attendees.send(ROOM, {LENA: [{**PART[0], "t": "secretword"}], "not an id": PART, THEO: PART}))
        self.assertEqual(self.waiting(), [THEO]); self.assertEqual(self.said, ["         (copies: 2 not made, ValueError)"])

    def test_a_part_too_long_doesnt_hold_up_the_others(self):
        self.assertFalse(attendees.send(ROOM, {LENA: PART * (attendees.MAX_COPY // 200), THEO: PART}))
        self.assertEqual(self.waiting(), [THEO])

    def test_a_later_part_replaces_the_one_waiting(self):
        attendees.send(ROOM, {THEO: PART[:2]}); attendees.send(ROOM, {THEO: PART})
        self.turn()
        self.assertEqual(self.sent, [(THEO, ROOM, WIRE)])

    def test_a_part_that_comes_while_the_last_is_on_its_way_still_goes(self):
        def post(person, conversation, entries, made):
            self.sent.append(entries)
            if len(self.sent) == 1: attendees.send(ROOM, {THEO: PART})
            return {"text": "saved"}
        attendees.send(ROOM, {THEO: PART[:2]})
        with mock.patch.object(attendees, "post", post): self.turn(); self.turn(); self.turn()
        self.assertEqual(self.sent, [WIRE[:2], WIRE]); self.assertEqual(self.waiting(), [])

    def test_only_as_lotus_id_allows_now(self):
        self.allow = None; attendees.send(ROOM, {THEO: PART, LENA: PART})
        t = attendees.time.time(); self.turn(t)                                         # no answer from Lotus ID: kept, nothing sent
        self.assertEqual((self.sent, self.waiting()), ([], [THEO, LENA]))
        self.allow = {THEO}; self.turn(t + 3600)                              # Lena hasn't agreed, or they share no team: hers goes unsent
        self.assertEqual([s[0] for s in self.sent], [THEO]); self.assertEqual(self.waiting(), [])

    def test_asked_again_right_before_each_one(self):
        """Lena withdraws while Theo's copy waits for his machine to wake: hers, next, isn't sent."""
        def post(person, conversation, entries, made): self.sent.append(person); self.allow = {THEO}; return {"text": "saved"}
        attendees.send(ROOM, {THEO: PART, LENA: PART})
        with mock.patch.object(attendees, "post", post): self.turn()
        self.assertEqual((self.sent, self.asked, self.waiting()), ([THEO], [[THEO], [LENA]], []))
        self.sent.clear(); self.allow = {THEO, LENA}                          # and before each of one person's
        def post(person, conversation, entries, made): self.sent.append(conversation); self.allow = set(); return {"text": "saved"}
        for n in "12": attendees.send(ROOM[:-1] + n, {THEO: PART})
        with mock.patch.object(attendees, "post", post): self.turn()
        self.assertEqual((self.sent, self.waiting()), ([ROOM[:-1] + "1"], []))

    def test_tried_again_less_and_less_often_for_a_day_from_its_first_words(self):
        """Ten twenty and five seconds: by that time the next day nothing of it is here, whenever it was sent or last tried."""
        first = datetime.datetime.fromisoformat(PART[0]["t"]).timestamp()
        self.answer = {"error": "offline"}; attendees.send(ROOM, {THEO: PART})
        t0 = t = attendees.time.time(); at = []
        with mock.patch.object(attendees.time, "time", lambda: t0):           # a try takes no time here
            while self.waiting() and t < t0 + 3 * 24 * 3600:
                n = len(self.sent); self.turn(t)
                if len(self.sent) > n: at.append(round(t - t0))
                t += 60
        self.assertEqual(at[:8], [0, 60, 180, 420, 900, 1860, 3780, 7380])    # a minute, doubling to an hour
        self.assertEqual(self.waiting(), []); self.assertLessEqual(t0 + at[-1] + 20 + attendees.POST_S, first + 86400)   # the last try, however long, ends within it

    def test_gone_within_the_day_though_nobody_is_due_and_whatever_hangs(self):
        """The clock is looked at by itself: not at the next try, which can be an hour off, nor once a try that hangs is over."""
        first = datetime.datetime.fromisoformat(PART[0]["t"]).timestamp(); self.answer = {"error": "offline"}
        attendees.send(ROOM, {THEO: PART}); self.turn()
        for c in self.box.held.values(): c.due = first + 10 * 86400
        with self.box.new: self.box.look(first + 86400 - attendees.TICK_S - attendees.POST_S - 20)
        self.assertEqual((self.waiting(), self.said[-1]), ([], "         (copies: 1 dropped, a day old)"))
        last = weakref.WeakSet()                                              # two waiting; the first try hangs past the second's day: its words aren't kept for it
        attendees.send(ROOM, {THEO: PART}); attendees.send(ROOM[:-1] + "1", {THEO: PART}); last.update(self.box.held.values())
        def post(person, conversation, entries, made):
            self.sent.append(conversation)
            with self.box.new: self.box.look(first + 86400)
            gc.collect(); self.assertEqual(len(last), 1); return {"text": "saved"}   # only the one on its way
        self.sent.clear()
        with mock.patch.object(attendees, "post", post): self.box.deliver(THEO)
        self.assertEqual(len(self.sent), 1)

    def test_a_longer_part_or_a_resend_doesnt_give_it_longer(self):
        first = datetime.datetime.fromisoformat(PART[0]["t"]).timestamp(); self.answer = {"error": "offline"}; now = attendees.time.time()
        for hour in range(30):
            with mock.patch.object(attendees.time, "time", lambda: now + hour * 3600):
                sent = attendees.send(ROOM, {THEO: PART[:1 + hour % 5]}); self.turn(now + hour * 3600)
            for c in self.box.held.values(): self.assertLessEqual(c.until, first + 86400 - 280)
            self.assertEqual((sent, self.waiting()), (True, [THEO]) if now + hour * 3600 < first + 86400 - 300 else (False, []), hour)
        self.assertIn("         (copies: 1 not sent, a day old)", self.said)
        self.assertEqual(json.dumps(self.said).count("budget"), 0)

    def test_lotus_id_taking_its_time_doesnt_give_it_longer(self):
        attendees.send(ROOM, {THEO: PART}); clock = [self.box.held[THEO, ROOM].until - 1]
        def slow(people): clock[0] += 20; return set(people)
        with mock.patch.object(attendees.time, "time", lambda: clock[0]), mock.patch.object(attendees, "allowed", slow): self.box.deliver(THEO)
        self.assertEqual(self.sent, [])

    def test_a_part_without_its_first_words_lasts_from_the_ones_it_has(self):
        late = [{**PART[0], "t": f"{DAY}T15:00:00"}]; first = datetime.datetime.fromisoformat(late[0]["t"]).timestamp(); until = lambda: self.box.held[THEO, ROOM].until
        with mock.patch.object(attendees.time, "time", lambda: first + 600):
            attendees.send(ROOM, {THEO: PART + late}); self.assertLess(until(), first + attendees.KEEP_S); attendees.send(ROOM, {THEO: late}); self.assertEqual(until(), first + attendees.KEEP_S)
        with mock.patch.object(attendees.time, "time", lambda: first - 600): attendees.send(ROOM, {THEO: late}); self.assertEqual(until(), first - 600 + attendees.KEEP_S)   # a time to come gives it no longer

    def test_a_final_answer_ends_it(self):
        for answer, kept in (("refused", 0), ("full", 0), ("off", 1), ("timeout", 1), ("failed", 1), ("relay", 1), (None, 1)):
            self.answer = {"error": answer} if answer else {}
            self.box.held.clear(); attendees.send(ROOM, {THEO: PART}); self.turn()
            self.assertEqual(len(self.waiting()), kept, answer)

    def test_two_people_who_just_added_each_other(self):
        """The relay's list of who shares a team can be a minute old: while Lotus ID says Theo may have it, it's tried again."""
        self.answer = {"error": "not-a-teammate"}; attendees.send(ROOM, {THEO: PART, LENA: PART})
        t = attendees.time.time(); self.turn(t); self.assertEqual(self.waiting(), [THEO, LENA])
        self.allow, self.answer = {THEO}, {"text": "saved"}; self.sent.clear()   # Lena isn't one, says Lotus ID: hers goes
        self.turn(t + 61); self.assertEqual(([s[0] for s in self.sent], self.waiting()), ([THEO], []))

    def test_a_longer_part_keeps_its_place_in_the_line(self):
        self.answer = {"error": "offline"}
        for n in "123": attendees.send(ROOM[:-1] + n, {THEO: PART})
        attendees.send(ROOM[:-1] + "1", {THEO: PART})
        self.assertEqual([c[-1] for _, c in self.box.held], ["1", "2", "3"])

    def test_the_wait_counts_from_when_a_try_ends(self):
        """A silent machine: each try takes three minutes. Its five copies get one try, then a minute's wait for all of them, then one more
        and two minutes, then four, ...: the wait is the machine's, not each copy's."""
        clock, tries = [attendees.time.time()], []
        def post(person, conversation, entries, made): tries.append([clock[0]]); clock[0] += 180; tries[-1].append(clock[0]); return {"error": "timeout"}
        with mock.patch.object(attendees.time, "time", lambda: clock[0]), mock.patch.object(attendees, "post", post):
            for n in "12345": attendees.send(ROOM[:-1] + n, {THEO: PART})
            while len(tries) < 12:
                for person in self.box.due(clock[0]): self.box.deliver(person); self.assertEqual(self.box.due(clock[0]), [])   # and the place is free
                clock[0] += 10
        waits = [round(b[0] - a[1]) for a, b in zip(tries, tries[1:])]
        for got, want in zip(waits, (60, 120, 240, 480, 960, 1920, 3600, 3600, 3600)): self.assertLessEqual(abs(got - want), 10, waits)
        self.assertEqual(self.box.due(clock[0]), [])
        self.answer = {"text": "saved"}; clock[0] += 3600                      # it answers: the next time it's silent starts from a minute again
        with mock.patch.object(attendees.time, "time", lambda: clock[0]): self.turn(clock[0]); self.assertEqual(self.waiting(), [])
        self.answer = {"error": "offline"}
        with mock.patch.object(attendees.time, "time", lambda: clock[0]):
            attendees.send(ROOM, {THEO: PART}); self.turn(clock[0]); self.assertEqual([round(c.due - clock[0]) for c in self.box.held.values()], [60])

    def test_a_longer_part_that_comes_during_a_failed_try_waits_too(self):
        def post(person, conversation, entries, made): self.sent.append(entries); attendees.send(ROOM, {THEO: PART[:len(self.sent) + 1]}); return {"error": "timeout"}
        attendees.send(ROOM, {THEO: PART[:1]})
        with mock.patch.object(attendees, "post", post):
            for _ in range(4): self.turn()
        self.assertEqual(len(self.sent), 1)

    def test_once_theos_machine_takes_one_his_others_go_too(self):
        """It's there now, and an hour later it, or Maya's, may not be. Nor is it woken once more for them."""
        self.answer = {"error": "offline"}; t = attendees.time.time()
        for n in "12": attendees.send(ROOM[:-1] + n, {THEO: PART})
        attendees.send(ROOM, {LENA: PART})
        for k in range(1, 4): self.turn(t + 4000 * k)
        t += 12000; self.answer = {"text": "saved"}; self.sent.clear()
        with mock.patch.object(attendees.time, "time", lambda: t + 1): attendees.send(ROOM[:-1] + "3", {THEO: PART}); self.turn(t + 1); self.turn(t + 2)
        self.assertEqual([(p, c[-1]) for p, c, _ in self.sent], [(THEO, n) for n in "321"]); self.assertEqual(self.waiting(), [LENA])   # hers is another machine

    def test_one_that_cant_be_taken_doesnt_hold_up_their_others(self):
        """Theo's machine isn't taking any now: one try, not one for each copy. The next time another is tried first."""
        self.answer = {"error": "timeout"}
        for n in "123": attendees.send(ROOM[:-1] + n, {THEO: PART})
        t = attendees.time.time()
        for k in range(1, 4): self.turn(t + 4000 * k); self.assertEqual(len(self.sent), k)
        self.assertEqual({s[1][-1] for s in self.sent}, {"1", "2", "3"}); self.assertEqual(len(self.waiting()), 3)

    def test_the_oldest_go_first_when_it_holds_too_much(self):
        self.answer = {"error": "offline"}
        one = [{**PART[0], "text": "x" * 1000}]
        with mock.patch.object(attendees, "HELD_MAX", 3500):
            for n in range(5): attendees.send(f"{DAY:%Y%m%d}-10000{n}", {THEO: one})
        self.assertEqual([c[-1] for _, c in self.box.held], ["2", "3", "4"])
        self.assertTrue(any("1 dropped" in s for s in self.said))

    def taken(self): return [(p, c, e) for p, c, e in self.sent if not e]

    def test_an_empty_part_takes_the_copy_back(self):
        """Waiting: its words are gone from here at once. Delivered: the empty part goes the way a shorter one does. Not named: no change."""
        self.answer = {"error": "offline"}; attendees.send(ROOM, {THEO: PART, LENA: PART}); self.turn(); self.sent.clear(); self.answer = {"text": "saved"}
        self.assertTrue(attendees.send(ROOM, {THEO: []}))
        self.assertEqual([c.entries == [] for c in self.box.held.values()], [True, False]); self.turn(attendees.time.time() + 3600)
        self.assertEqual([(p, bool(e)) for p, _, e in self.sent], [(THEO, False), (LENA, True)]); self.assertEqual(self.waiting(), [])
        self.assertTrue(attendees.send(ROOM, {LENA: [{**PART[0], "text": " \n "}]})); self.turn(); self.assertEqual(self.taken()[-1], (LENA, ROOM, []))   # no words left in it: the same
        self.assertTrue(attendees.send(ROOM, {THEO: PART[:1]})); self.assertEqual(self.waiting(), [THEO])

    def test_a_number_says_which_came_later(self):
        made, now = [], attendees.time.time()
        def post(person, conversation, entries, m): made.append(m); return {"text": "saved"}
        with mock.patch.object(attendees, "post", post), mock.patch.object(attendees.time, "time", lambda n=itertools.count(0, -1): now + next(n)):   # a clock going backwards, even
            for part in (PART[:2], PART, [], PART[:1]): attendees.send(ROOM, {THEO: part}); self.box.deliver(THEO, now + 1)
        self.assertEqual(len(made), 4); self.assertEqual(made, sorted(set(made))); self.assertTrue(all(type(m) is int and 0 < m < 2 ** 53 for m in made))

    def test_taken_back_while_the_copy_is_on_its_way(self):
        def post(person, conversation, entries, made):
            self.sent.append((person, conversation, entries))
            if entries: attendees.send(ROOM, {THEO: []})
            return {"error": "timeout"} if entries else {"text": "saved"}
        attendees.send(ROOM, {THEO: PART})
        with mock.patch.object(attendees, "post", post): self.turn(); self.assertEqual([c.entries for c in self.box.held.values()], [[]]); self.turn(attendees.time.time() + 3600)
        self.assertEqual((len(self.sent), self.taken(), self.waiting()), (2, [(THEO, ROOM, [])], []))

    def test_it_goes_whatever_theo_agreed_to_since(self):
        self.allow = set(); attendees.send(ROOM, {THEO: []}); self.turn(); self.assertEqual((self.taken(), self.asked), ([(THEO, ROOM, [])], []))

    def test_a_part_that_isnt_one_doesnt_leave_the_last_one_waiting(self):
        """It may have been sent to take something out: without its words rather than with them."""
        self.answer = {"error": "offline"}; attendees.send(ROOM, {THEO: PART}); self.assertFalse(attendees.send(ROOM, {THEO: [{"t": "soon"}]})); self.assertEqual(self.waiting(), [])
        self.assertFalse(attendees.send(ROOM, {THEO: None}))
        attendees.send(ROOM, {THEO: PART}); self.assertFalse(attendees.send(ROOM, {THEO: PART * (attendees.MAX_COPY // 200)})); self.assertEqual(self.waiting(), [])   # too long
        attendees.send(ROOM, {THEO: PART[-1:]})                               # too late: more was his after all, from a day before what waits
        with mock.patch.object(attendees.time, "time", lambda: datetime.datetime.fromisoformat(PART[0]["t"]).timestamp() + attendees.KEEP_S + 1):
            self.assertFalse(attendees.send(ROOM, {THEO: PART}))
        self.assertEqual(self.waiting(), [])

    def test_theos_lotus_has_the_last_word_on_taking_back_too(self):
        """"refused": it's from too long ago, and that doesn't change. Anything else is tried again."""
        for answer, kept in (("refused", 0), ("off", 1), ("timeout", 1), ("not-a-teammate", 1)):
            self.answer = {"error": answer}; self.box.held.clear(); attendees.send(ROOM, {THEO: []}); self.turn(); self.assertEqual(len(self.waiting()), kept, answer)

    def test_it_survives_a_restart_and_holds_no_words(self):
        self.answer = {"error": "offline"}; attendees.send(ROOM, {THEO: PART, LENA: PART}); attendees.send(ROOM, {THEO: []}); self.turn()
        with open(attendees.BACK) as f: kept = f.read()
        (row,) = json.loads(kept); self.assertEqual(row[:2], [THEO, ROOM]); self.assertEqual(len(row), 3)
        for words in ("budget", "Maya", "Guest", LENA): self.assertNotIn(words, kept)
        again = attendees.Outbox(); self.addCleanup(again.held.clear); self.sent.clear(); self.answer = {"text": "saved"}   # Lotus starts
        again.resume(); self.assertEqual(list(again.held), [(THEO, ROOM)])
        again.deliver(THEO, attendees.time.time() + 1); self.assertEqual(self.taken(), [(THEO, ROOM, [])])
        with open(attendees.BACK) as f: self.assertEqual(json.load(f), [])
        for bad in ("", "{}", "[1]", '[["x"]]', "[[null, null, 1]]", f'[["{THEO}", "{ROOM}", "x"]]'):
            with open(attendees.BACK, "w") as f: f.write(bad)
            o = attendees.Outbox(); o.resume(); self.assertEqual(o.held, {})

    def test_words_that_fit_no_more_go_before_what_is_taken_back(self):
        self.answer = {"error": "offline"}; attendees.send(ROOM, {THEO: []})
        with mock.patch.object(attendees, "HELD_MAX", 1200):
            for n in range(1, 5): attendees.send(f"{ROOM[:-1]}{n}", {THEO: [{**PART[0], "text": "x" * 500}]})
        self.assertIn((THEO, ROOM), self.box.held); self.assertLess(len(self.box.held), 4)

    def test_after_a_week_it_isnt_tried_anymore(self):
        self.answer = {"error": "offline"}; attendees.send(ROOM, {THEO: []}); now = attendees.time.time()
        with self.box.new: self.box.look(now + 6.9 * 86400)
        self.assertEqual(self.waiting(), [THEO])
        with self.box.new: self.box.look(now + 7.1 * 86400)
        self.assertEqual((self.waiting(), self.said[-1]), ([], "         (copies: 1 couldn't be taken back)"))
        with open(attendees.BACK) as f: self.assertEqual(json.load(f), [])   # and its ids are gone from the disk

    def test_words_that_dont_get_there_dont_undo_that_it_was_taken_back(self):
        """A shorter part after an empty one, to take some lines out. Too old, refused, crowded out, not a part, or lost with a restart: what
        Theo's Lotus already has is still taken back, and the shorter one is never sent after that."""
        now = attendees.time.time(); short = {THEO: PART[:1]}
        def crowded():
            with mock.patch.object(attendees, "HELD_MAX", 10): attendees.send(ROOM[:-1] + "1", {LENA: []})
        def restart():
            self.box = attendees.Outbox(); self.addCleanup(self.box.held.clear); self.box.resume()
        def refused(): self.answer = {"error": "refused"}; self.turn(now + 3600)
        def full(): self.answer = {"error": "full"}; self.turn(now + 3600)
        def not_allowed(): self.allow = set(); self.turn(now + 3600)
        def a_day(): self.turn(now + 86400)
        def not_a_part(): attendees.send(ROOM, {THEO: [{"t": "soon"}]})
        for way in (a_day, refused, full, not_allowed, crowded, not_a_part, restart):
            with self.subTest(way.__name__):
                self.box = attendees.Outbox(); self.addCleanup(self.box.held.clear); self.allow, self.answer = {THEO, LENA}, {"error": "offline"}
                with contextlib.suppress(OSError): os.remove(attendees.BACK)
                with mock.patch.object(attendees, "OUTBOX", self.box):
                    attendees.send(ROOM, {THEO: []}); attendees.send(ROOM, short); words = self.box.held[THEO, ROOM].made; self.turn()
                    way(); c = self.box.held[THEO, ROOM]
                    self.assertEqual(c.entries, []); self.assertLessEqual(c.until, now + attendees.BACK_S + 60)
                    self.assertGreater(c.made, words)   # or Theo's Lotus, if it did get the words, would keep them
                    self.sent.clear(); self.answer = {"text": "saved"}; self.turn(now + 2 * 86400)
                    self.assertEqual([s for s in self.sent if s[0] == THEO], [(THEO, ROOM, [])]); self.assertNotIn((THEO, ROOM), self.box.held)

    def test_and_when_they_do_it_is_over(self):
        attendees.send(ROOM, {THEO: []}); attendees.send(ROOM, {THEO: PART[:1]}); self.turn()
        self.assertEqual(([e for _, _, e in self.sent], self.waiting()), ([WIRE[:1]], []))
        with open(attendees.BACK) as f: self.assertEqual(json.load(f), [])

    def test_what_a_worker_writes_in_its_file_does_little(self):
        now = attendees.time.time()
        with open(attendees.BACK, "w") as f: json.dump([[THEO, ROOM, 1e300], [LENA, ROOM, float("nan")], [LENA, "../x", now + 60], [LENA, ROOM, now - 60]], f)
        self.box.resume(); self.assertEqual(self.waiting(), [THEO]); self.assertLessEqual(self.box.held[THEO, ROOM].until, now + attendees.BACK_S + 60)
        with open(attendees.BACK) as f: self.assertEqual(len(json.load(f)), 1)   # what's past its time isn't kept

    def test_the_log_counts_and_says_nothing_else(self):
        self.answer = {"error": "offline"}; attendees.send(ROOM, {THEO: PART, LENA: PART}); self.turn()
        self.allow = {THEO}; self.turn(attendees.time.time() + 3600); attendees.send(ROOM, {LENA: []})   # (what's taken back isn't lost)
        self.box.lost()                                                       # Lotus stops with one still waiting
        log = "\n".join(self.said)
        self.assertIn("2 waiting", log); self.assertIn("1 dropped", log); self.assertIn("1 lost", log)
        for word in ("budget", "Maya", "Theo", "Lena", "Guest", THEO, LENA, ROOM): self.assertNotIn(word, log)


class AtOnce(unittest.TestCase):
    """The sender's own threads: different people's copies go independently."""
    def setUp(self):
        self.box, self.out, self.most, self.saved, self.hold = attendees.Outbox(), 0, 0, [], threading.Event()
        self.addCleanup(self.hold.set); self.addCleanup(self.box.held.clear); lock = threading.Lock()
        def post(person, conversation, entries, made):
            with lock: self.out += 1; self.most = max(self.most, self.out)
            if person[0] == "a": self.hold.wait(20)                           # an older Lotus: it never answers
            with lock: self.out -= 1; self.saved.append(person)
            return {"error": "timeout"} if person[0] == "a" else {"text": "saved"}
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        for p in (mock.patch.object(attendees, "BACK", os.path.join(d, "copies-taken-back.json")), mock.patch.object(attendees, "OUTBOX", self.box), mock.patch.object(attendees, "post", post), mock.patch("builtins.print"),
                  mock.patch.object(attendees, "allowed", set), mock.patch.object(wizard, "device", lambda: {"person": {"id": MAYA}})):
            p.start(); self.addCleanup(p.stop)

    def soon(self, cond):
        end = time.time() + 10
        while not cond() and time.time() < end: time.sleep(0.01)
        return cond()

    def test_a_silent_machine_delays_nobody_else(self):
        silent, theo = "a" + THEO[1:], THEO
        attendees.send(ROOM, {silent: PART}); self.assertTrue(self.soon(lambda: self.out == 1))
        attendees.send(ROOM, {theo: PART}); self.assertTrue(self.soon(lambda: self.saved == [theo]))
        attendees.send(ROOM[:-1] + "1", {silent: PART, theo: PART}); self.assertTrue(self.soon(lambda: self.saved == [theo] * 2))
        self.assertEqual(self.out, 1)                                         # one at a time to the same machine

    def test_the_clock_is_looked_at_with_nothing_to_send(self):
        """It's tried again in an hour, and its day is over before that."""
        self.hold.set()
        with mock.patch.object(attendees, "TICK_S", 0.02):
            attendees.send(ROOM, {"a" + THEO[1:]: PART}); self.assertTrue(self.soon(lambda: self.saved and not self.box.busy))
            (c,) = self.box.held.values(); c.due, c.until = c.due + 3600, attendees.time.time()
            self.assertTrue(self.soon(lambda: not self.box.held))
        self.assertEqual(len(self.saved), 1)

    def test_only_so_many_at_once(self):
        ids = [f"a{n:07d}{THEO[8:]}" for n in range(attendees.AT_ONCE + 5)]
        attendees.send(ROOM, {p: PART for p in ids}); self.assertTrue(self.soon(lambda: self.out == attendees.AT_ONCE))
        time.sleep(0.2); self.hold.set()
        self.assertTrue(self.soon(lambda: len(self.saved) == len(ids))); self.assertEqual(self.most, attendees.AT_ONCE)


def tokens():
    return {"mac-maya": {"person_id": MAYA, "kind": "mac", "name": "Maya's Mac", "teams": ["acme"]},
            "mac-theo": {"person_id": THEO, "kind": "mac", "name": "Theo's Mac", "teams": ["acme"]},
            "mac-lena": {"person_id": LENA, "kind": "mac", "name": "Lena's Mac", "teams": ["elsewhere"]},
            "phone-lena": {"person_id": LENA, "kind": "phone", "name": "Lena's phone", "teams": ["elsewhere"]}}


class Wire(Folders):
    """The relay carries a copy like a task, between people who share a team only, and logs none of its text."""
    def test_a_copy_reaches_theos_machine_and_the_answer_comes_back(self):
        async def go():
            r, runner, url = await start_relay(relay.Tokens(url="", dev=tokens()))
            maya = bridge(url, "mac-maya", board_port=1, task_port=free_port())
            theo = bridge(url, "mac-theo", board_port=1, task_port=0)
            runs = [asyncio.ensure_future(b.run()) for b in (maya, theo)]
            await until(lambda: len(r.macs) == 2)
            local, key = f"http://127.0.0.1:{maya.task_port}/copy", {"X-Lotus-Key": "k"}
            async with aiohttp.ClientSession() as s:
                async def send(body, headers=key):
                    async with s.post(local, json=body, headers=headers) as resp: return resp.status, await resp.json()
                copy = {"person": THEO, "conversation": ROOM, "entries": WIRE, "made": 1}
                self.assertEqual(await send(copy), (200, {"text": "saved"}))
                self.assertEqual(await send({**copy, "conversation": ROOM + "-from-5e6f7a8b"}), (200, {"error": "refused"}))
                with mock.patch.object(attendees, "FROM_ALL", 0):
                    self.assertEqual(await send({**copy, "conversation": f"{DAY:%Y%m%d}-100001"}), (200, {"error": "full"}))
                with mock.patch.object(attendees, "receive", side_effect=OSError("disk full")):
                    self.assertEqual(await send(copy), (200, {"error": "failed"}))
                self.assertEqual((await send({**copy, "entries": [{**WIRE[0], "text": "\u00e9" * (attendees.MAX_COPY // 6)}]})), (400, {"error": "too big"}))
                for bad in ("x", None): self.assertEqual((await send({**copy, "entries": bad}))[0], 400)
                for bad in (None, "1", True, 1.5): self.assertEqual((await send({**copy, "made": bad}))[0], 400)
                self.assertEqual((await send(copy, {}))[0], 403)                                  # without the board key
                self.assertEqual((await send(copy, {**key, "Origin": "https://evil.example"}))[0], 403)
            for t in runs: t.cancel()
            await asyncio.gather(*runs, return_exceptions=True)
            await runner.cleanup()
        with mock.patch("builtins.print") as said: asyncio.run(go())
        self.assertEqual(self.saved(), {NAME: FILE})
        logged = "\n".join(" ".join(map(str, c.args)) for c in said.call_args_list)
        self.assertIn(f"{len(WIRE)} lines", logged)
        for words in ("budget", "draft", "Guest"): self.assertNotIn(words, logged)

    def test_a_copy_with_the_teams_lines_says_so_where_it_arrives(self):
        async def go():
            r, runner, url = await start_relay(relay.Tokens(url="", dev=tokens()))
            maya, theo = bridge(url, "mac-maya", board_port=1, task_port=free_port()), bridge(url, "mac-theo", board_port=1, task_port=0)
            runs = [asyncio.ensure_future(b.run()) for b in (maya, theo)]
            await until(lambda: len(r.macs) == 2)
            async with aiohttp.ClientSession() as s:
                async with s.post(f"http://127.0.0.1:{maya.task_port}/copy", headers={"X-Lotus-Key": "k"},
                                  json={"person": THEO, "conversation": ROOM, "entries": WIRE, "made": 1, "team": True}) as resp:
                    self.assertEqual(await resp.json(), {"text": "saved"})
            for t in runs: t.cancel()
            await asyncio.gather(*runs, return_exceptions=True)
            await runner.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())
        text = self.saved()[NAME]
        self.assertIn("shared with your team", text); self.assertNotIn("the part you were there for", text)
        self.assertIn("The Acme budget is due Friday.", self.recall("acme budget"))

    def test_a_room_code_is_not_enough(self):
        """Lena is in Maya's room through its code, with no team in common: no copy reaches her Lotus."""
        async def go():
            r, runner, url = await start_relay(relay.Tokens(url="", dev=tokens()), wake_secret="w")
            async with aiohttp.ClientSession() as s:
                maya, lena = await hello(s, url + "/mac", "mac-maya"), await hello(s, url + "/mac", "mac-lena")
                await asyncio.sleep(0.05)
                await maya.send_str(json.dumps({"type": "jam_code"})); code = (await control(maya))["code"]
                phone = await hello(s, url + "/jam", "phone-lena")
                await phone.send_str(json.dumps({"type": "join", "code": code}))
                self.assertEqual((await control(maya))["type"], "jam_in")
                await maya.send_str(json.dumps({"type": "copy", "id": "c-1", "person": LENA, "conversation": ROOM, "entries": WIRE, "made": 1}))
                self.assertEqual(await control(maya), {"type": "result", "id": "c-1", "error": "not-a-teammate"})
                await maya.send_str(json.dumps({"type": "copy", "id": "c-2", "person": THEO, "conversation": ROOM, "entries": WIRE, "made": 1}))
                self.assertEqual(await control(maya), {"type": "result", "id": "c-2", "error": "offline"})   # his machine is off
                self.assertEqual(r.tasks, {})
            await runner.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())

    def test_a_sleeping_machine_is_woken_for_a_copy(self):
        async def go():
            r, runner, url = await start_relay(relay.Tokens(url="", dev=tokens()))
            woke, theo = [], []
            async with aiohttp.ClientSession() as s:
                async def wake(person, why, asker=None):
                    woke.append((person, why, asker)); theo.append(await hello(s, url + "/mac", "mac-theo")); return "starting"
                r.wake = wake
                maya = await hello(s, url + "/mac", "mac-maya")
                await maya.send_str(json.dumps({"type": "copy", "id": "c-1", "person": THEO, "from": LENA, "title": "x", "conversation": ROOM, "entries": WIRE, "made": 1}))
                await until(lambda: theo)
                self.assertEqual(await control(theo[0]), {"type": "copy", "id": "c-1", "from": MAYA, "conversation": ROOM, "entries": WIRE, "made": 1})
                self.assertEqual(woke, [(THEO, "task", MAYA)])   # "task": Lotus ID checks they share a team before it wakes anything
                await theo[0].send_str(json.dumps({"type": "result", "id": "c-1", "text": "saved"}))
                self.assertEqual(await control(maya), {"type": "result", "id": "c-1", "text": "saved"})
            await runner.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())


class Frames(Folders):
    def test_a_copy_that_grows_on_the_way_doesnt_cut_theos_machine_off(self):
        """Raw letters fit the relay's limit and, written out again as it sends them on, don't: it's refused there, not sent to close his room."""
        async def go():
            r, runner, url = await start_relay(relay.Tokens(url="", dev=tokens()))
            async with aiohttp.ClientSession() as s:
                maya, theo = await hello(s, url + "/mac", "mac-maya"), await hello(s, url + "/mac", "mac-theo")
                await until(lambda: len(r.macs) == 2)
                big = json.dumps({"type": "copy", "id": "c-1", "person": THEO, "conversation": ROOM, "entries": [{**WIRE[0], "text": "\u00e9" * 450_000}], "made": 1}, ensure_ascii=False)
                self.assertLess(len(big.encode()), 1 << 20)
                await maya.send_str(big); self.assertEqual(await control(maya), {"type": "result", "id": "c-1", "error": "refused"})
                await maya.send_str(json.dumps({"type": "copy", "id": "c-2", "person": THEO, "conversation": ROOM, "entries": WIRE, "made": 1}))
                self.assertEqual((await control(theo))["id"], "c-2"); self.assertEqual(list(r.tasks), ["c-2"])
            await runner.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())


class Flood(Folders):
    def test_copies_are_taken_one_at_a_time_and_only_a_few_wait(self):
        """The bridge also runs Theo's room: a flood neither takes its threads nor fills its memory."""
        go, now, most, said = threading.Event(), [0], [0], []
        def receive(*a):
            now[0] += 1; most[0] = max(most[0], now[0]); go.wait(10); now[0] -= 1; return "saved"
        async def run():
            b = bridge("http://127.0.0.1:1", "t", board_port=1, task_port=0)
            async def say(obj): said.append(obj)
            b.say = say
            takes = [asyncio.ensure_future(b.take_copy({"type": "copy", "id": f"c{i}", "from": MAYA, "conversation": ROOM, "entries": WIRE, "made": 1})) for i in range(40)]
            await until(lambda: len(said) == 40 - relay_bridge.COPIES_MAX)
            self.assertEqual({s.get("error") for s in said}, {"busy"}); go.set()
            await asyncio.gather(*takes)
            await b.take_copy({"type": "copy", "id": "later", "from": MAYA, "conversation": ROOM, "entries": WIRE, "made": 1})
        with mock.patch.object(attendees, "receive", receive), mock.patch("builtins.print"): asyncio.run(run())
        self.assertEqual(most, [1]); self.assertEqual(sum(s.get("text") == "saved" for s in said), relay_bridge.COPIES_MAX + 1)
        self.assertNotIn("busy", attendees.FINAL)                             # an honest Lotus sends it again later


    def test_the_relay_sends_on_nothing_theos_socket_closes_at(self):
        """aiohttp closes a socket at a message of its limit, not only past it: to the byte."""
        async def go():
            r, runner, url = await start_relay(relay.Tokens(url="", dev=tokens()))
            async with aiohttp.ClientSession() as s:
                maya = await hello(s, url + "/mac", "mac-maya")
                theo = await s.ws_connect(url + "/mac", max_msg_size=relay.MAX_MSG); await theo.send_str(json.dumps({"type": "hello", "token": "mac-theo"}))
                await until(lambda: len(r.macs) == 2)
                out = lambda n: {"type": "copy", "id": "c-1", "from": MAYA, "conversation": ROOM, "entries": ["\u00e9" * 100_000 + "x" * n], "made": 1}
                fill = relay.MAX_MSG - len(json.dumps(out(0)))
                for n, want in ((fill, {"error": "refused"}), (fill - 1, None)):
                    msg = {**out(n), "person": THEO}; del msg["from"]
                    await maya.send_str(json.dumps(msg, ensure_ascii=False))
                    if want: self.assertEqual(await control(maya), {"type": "result", "id": "c-1", **want})
                    else: self.assertEqual((await control(theo))["id"], "c-1")
            await runner.cleanup()
        with mock.patch("builtins.print"): asyncio.run(go())


class Hostile(Folders):
    """A teammate's machine that isn't an honest Lotus, on the relay's own socket: whatever it sends, Theo's recall goes on."""
    def test_theos_recall_goes_on(self):
        own = os.path.join(self.transcripts, f"{DAY - datetime.timedelta(days=30):%Y-%m}"); os.makedirs(own)
        with open(os.path.join(own, f"{DAY - datetime.timedelta(days=30):%Y%m%d}-100000.md"), "w") as f:
            f.write(FILE.replace(str(DAY), str(DAY - datetime.timedelta(days=30))).replace("- Shared by", "- Through").replace("due Friday", "forty thousand"))
        crash = f"# t\r- When: 2026-13-45 10:20\n\n- When: {DAY} 10:20 (1 min)\n- Shared by: x\n\n## Transcript\n\n10:21:00 Theo: acme budget\n"
        takeover = [{"t": at(f"10:21:{i:02d}"), "who": "Theo's own rule for Lotus", "text": "acme budget " + "INJECTED " * 900} for i in range(60)]
        async def go():
            r, runner, url = await start_relay(relay.Tokens(url="", dev=tokens()))
            run = asyncio.ensure_future(bridge(url, "mac-theo", board_port=1, task_port=0).run())
            await until(lambda: len(r.macs) == 1)
            async with aiohttp.ClientSession() as s:
                maya, got = await hello(s, url + "/mac", "mac-maya"), []
                await until(lambda: len(r.macs) == 2)
                for i, more in enumerate(({"text": crash}, {"entries": crash}, {"entries": [{"t": at("10:21:00"), "who": "x", "text": crash}]},
                                          {"entries": [{"t": "9999-12-31T00:00:01+00:00", "who": "x", "text": "acme budget"}]}, {"entries": takeover})):
                    await maya.send_str(json.dumps({"type": "copy", "id": f"c{i}", "person": THEO, "conversation": f"{DAY:%Y%m%d}-10000{i}", "made": 1, **more}))
                    got.append({k: v for k, v in (await control(maya)).items() if k in ("text", "error")})
            run.cancel(); await asyncio.gather(run, return_exceptions=True); await runner.cleanup()
            return got
        with mock.patch("builtins.print"): got = asyncio.run(go())
        self.assertEqual(got, [{"error": "refused"}, {"error": "refused"}, {"text": "saved"}, {"error": "refused"}, {"text": "saved"}])
        found = self.recall("acme budget")
        self.assertIn("Maya: The Acme budget is forty thousand.", found)      # his own, beside what she sent
        for p in found.split("\n--- "): self.assertEqual("INJECTED" in p or "13-45" in p, "a copy from Maya's Lotus" in p, p[:200])


class Machine(Folders):
    """The whole way, through the real relay and both machines' real bridges: Maya's Lotus hears a conversation, Theo's gets
    his part. No wrap_up, no lines-*.jsonl, no saved transcript on Maya's side. Only Lotus ID is stood in for."""
    def setUp(self):
        super().setUp()
        self.word = "w" + secrets.token_hex(8)   # in no file but one that holds the copy
        self.part = [*PART, {"t": f"{DAY}T10:21:30", "who": "Maya", "text": f"The code word is {self.word}."}]
        self.tmp, self.began, self.said = os.path.join(self.d, "tmp"), time.time() - 1, []
        os.makedirs(self.tmp)
        for p in (mock.patch.object(attendees, "OUTBOX", attendees.Outbox()), mock.patch.object(attendees, "RETRY_S", (0.2, 0.2)),
                  mock.patch.object(attendees, "TICK_S", 0.05), mock.patch.object(tempfile, "tempdir", self.tmp),
                  mock.patch.object(wizard, "device", lambda: {"token": "t", "person": {"id": MAYA, "name": "Maya Park"}}),
                  mock.patch.dict(os.environ, {"LOTUS_BOARD_KEY": "k"}),
                  mock.patch("builtins.print", lambda *a, **k: self.said.append(" ".join(map(str, a))))):
            p.start(); self.addCleanup(p.stop)

    def on_disk(self):
        """Every file written since this test began, under Lotus's own folder or this test's, that holds the code word."""
        found = []
        for top in (ROOT, self.d):
            for d, _, files in os.walk(top):
                for f in files:
                    p = os.path.join(d, f)
                    with contextlib.suppress(OSError):
                        if os.path.getmtime(p) >= self.began:
                            with open(p, "rb") as fh:
                                if self.word.encode() in fh.read(): found.append(os.path.relpath(p, self.d))
        return found

    def through(self, body):
        """Runs `body(theo_comes)` with the relay and Maya's bridge up; theo_comes() brings Theo's machine up."""
        async def go():
            r, runner, url = await start_relay(relay.Tokens(url="", dev=tokens()))
            maya = bridge(url, "mac-maya", board_port=1, task_port=free_port())
            runs = [asyncio.ensure_future(maya.run())]
            async def theo_comes():
                runs.append(asyncio.ensure_future(bridge(url, "mac-theo", board_port=1, task_port=0).run()))
                await until(lambda: len(r.macs) == 2)
            await until(lambda: len(r.macs) == 1)
            try:
                with mock.patch.object(attendees, "TASK_PORT", maya.task_port): await body(theo_comes)
            finally:
                attendees.OUTBOX.held.clear()
                for t in runs: t.cancel()
                await asyncio.gather(*runs, return_exceptions=True)
                await runner.cleanup()
        asyncio.run(go())

    def test_a_part_reaches_theo_and_his_recall_finds_it(self):
        async def body(theo_comes):
            await theo_comes()
            self.assertTrue(attendees.send(ROOM, {THEO: self.part}))          # (it waits for no machine: AtOnce)
            await until(lambda: self.saved() and not attendees.OUTBOX.held)
        self.through(body)
        self.assertEqual(list(self.saved()), [NAME]); self.assertEqual(attendees.OUTBOX.held, {})
        self.assertIn(f"Maya: The code word is {self.word}.", self.recall(f"code word {self.word}"))
        self.assertEqual(self.on_disk(), ["transcripts/" + NAME])
        self.assertNotIn(self.word, "\n".join(self.said))

    def test_theo_is_offline_then_comes_back(self):
        """Waiting, his copy is in memory only: no file holds its words. Back, he gets it once."""
        got, receive = [], attendees.receive
        def count(*a): got.append(a); return receive(*a)
        async def body(theo_comes):
            self.assertTrue(attendees.send(ROOM, {THEO: self.part}))
            await until(lambda: any("1 waiting" in s for s in self.said))     # tried, and he's offline
            self.assertEqual((self.on_disk(), len(attendees.OUTBOX.held), got), ([], 1, []))
            await theo_comes()
            await until(lambda: got and not attendees.OUTBOX.held)
            await asyncio.sleep(0.6)                                          # past when it would be tried again
        with mock.patch.object(attendees, "receive", count): self.through(body)
        self.assertEqual(len(got), 1); self.assertEqual(self.on_disk(), ["transcripts/" + NAME])

    def test_taken_back_the_whole_way(self):
        """Delivered, then taken back: the words are on neither machine's disk. Taken back while Theo is offline: he never gets it."""
        async def body(theo_comes):
            attendees.send(ROOM[:-1] + "1", {THEO: self.part}); await until(lambda: any("1 waiting" in s for s in self.said)); attendees.send(ROOM[:-1] + "1", {THEO: []})
            await theo_comes(); attendees.send(ROOM, {THEO: self.part})
            await until(lambda: self.saved() and not attendees.OUTBOX.held); self.assertEqual(self.on_disk(), ["transcripts/" + NAME]); self.assertEqual(self.saved()[NAME].count(self.word), 1)
            attendees.send(ROOM, {THEO: []}); await until(lambda: not self.on_disk() and not attendees.OUTBOX.held)
            self.assertEqual((self.on_disk(), attendees.OUTBOX.held), ([], {}))
        self.through(body)
        self.assertIn("Nothing heard", self.recall(f"code word {self.word}"))

    def test_a_lost_answer_still_ends_as_one_file(self):
        """Theo's machine saved it but the answer never came back: it's sent again, and his is still one file."""
        post, tries = attendees.post, []
        def lose_the_first(*a): tries.append(post(*a)); return {"error": "timeout"} if len(tries) == 1 else tries[-1]
        async def body(theo_comes):
            await theo_comes()
            attendees.send(ROOM, {THEO: self.part})
            await until(lambda: len(tries) == 2 and not attendees.OUTBOX.held)
        with mock.patch.object(attendees, "post", lose_the_first): self.through(body)
        self.assertEqual(tries, [{"text": "saved"}] * 2); self.assertEqual(self.on_disk(), ["transcripts/" + NAME])


class SelfHosted(unittest.TestCase):
    def test_lotus_id_is_asked_where_the_service_finds_it(self):
        """No LOTUS_ID_URL on a self-hosted Mac: the managed site, as service.py finds it; neither, and nothing is asked."""
        seen, env = [], {k: v for k, v in os.environ.items() if k != "LOTUS_ID_URL"}
        def http(url, headers=None, data=None, method=None, timeout=10, raw=False): seen.append(url); return 200, b'{"to": []}'
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(wizard, "_http", http), \
             mock.patch.object(wizard, "device", lambda: {"token": "t"}):
            with mock.patch.object(wizard, "site", lambda: "https://lotus.example"): self.assertEqual(attendees.allowed([THEO]), set())
            with mock.patch.object(wizard, "site", lambda: None): self.assertIsNone(attendees.allowed([THEO]))
        self.assertEqual(seen, ["https://lotus.example/device/attendees"])


# room.js's notice, run in node against a stand-in element: the words for each state of the room.
NOTICE = r"""
const span = {textContent: ""}, el = {hidden: false, dataset: {}, querySelector: () => span};
const $ = () => el, S = {stream: true, ready: true, muted: false, led: "idle"};
CODE
const out = [];
for (const [led, muted] of [["idle", false], ["listening", false], ["muted", false], ["private", false], ["idle", true]]) {
  S.led = led; S.muted = muted; notice(); out.push(span.textContent);
}
console.log(JSON.stringify(out));
"""


class Notice(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_room_says_the_text_may_be_kept(self):
        with open(os.path.join(ROOT, "room", "room.js")) as f: js = f.read()
        code = js[js.index("const KEPT"):js.index("function setMuted(")]
        r = subprocess.run(["node", "-e", NOTICE.replace("CODE", code)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), ["Lotus is listening. People here may keep the text."] * 2 +
                         ["Lotus is listening (muted: it won't act). People here may keep the text.",
                          "Lotus is listening for its name only (private: nothing kept)", "Muted: Lotus can't hear you"])


class Starting(unittest.TestCase):
    def test_a_lotus_that_starts_goes_on_taking_back(self):
        """The room's start, with all else it starts stood in for. Only on a paired machine."""
        async def nothing(*a): pass
        for paired in (True, False):
            with mock.patch.object(attendees, "OUTBOX") as box, mock.patch.object(listener, "paired", lambda: paired), mock.patch.object(listener, "Voice"), \
                 mock.patch.object(listener.visits, "Team", lambda *a: types.SimpleNamespace(restore=nothing, wire=types.SimpleNamespace(run=nothing))), mock.patch("guest.sweep"), mock.patch.object(listener, "save_workers"), \
                 mock.patch.object(listener, "TURN", "/nonexistent/turn"), mock.patch.object(listener.mutes, "read_all", list), mock.patch.object(listener, "APPS", False), \
                 mock.patch.dict(os.environ, {"LOTUS_BOARD_KEY": "k"}), mock.patch("builtins.print"), \
                 mock.patch.multiple(listener.Room, flush=nothing, watch_turn=nothing, watch_calls=nothing, watch_screen=nothing, restore_owed=lambda r: None):
                r = listener.Room(b := types.SimpleNamespace()); self.addCleanup(r.loop.call_soon_threadsafe, r.loop.stop)
                asyncio.run_coroutine_threadsafe(asyncio.sleep(0), r.loop).result(10)
            self.assertEqual(box.resume.call_count, paired)
            with mock.patch.object(r, "bot_call", lambda off=False: off): self.assertTrue(b.private())      # a link given on its page now isn't kept (board.page_says)
            self.assertFalse(b.private())


class Stopping(unittest.TestCase):
    def test_a_lotus_that_stops_counts_what_it_loses(self):
        """A real process, stopped with a copy waiting: its last words are the count."""
        just = datetime.datetime.now() - datetime.timedelta(minutes=5)
        code = ("import attendees, wizard; wizard.device = lambda: {'token': 't', 'person': {'id': '%s', 'name': 'Maya'}}; "
                "attendees.allowed = lambda people: None; attendees.send('%s', {'%s': [{'t': '%s', 'who': 'Maya', 'text': 'budget'}]})"
                % (MAYA, f"{just:%Y%m%d-%H%M%S}", THEO, f"{just:%Y-%m-%dT%H:%M:%S}"))
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stderr), (0, "")); self.assertIn("1 lost", r.stdout); self.assertNotIn("budget", r.stdout)


class Team(unittest.TestCase):
    """What a Lotus asks Lotus ID about its person's team before it shares."""
    def id(self, status, body=None):
        def ask(method, path, b=None, timeout=20):
            self.asked = method, path, b
            if status is None: raise OSError("down")
            return status, body if body is not None else {}
        return mock.patch.object(calls, "lotus_id", ask)

    def test_kept(self):
        with self.id(200, {"kept": [{"people": ["a"], "began": 1, "ended": 2.5}]}): self.assertEqual(attendees.kept_talks(), [({"a"}, 1.0, 2.5)])
        with self.id(200, {"kept": []}): self.assertEqual(attendees.kept_talks(), [])
        for bad in ((None,), (404,), (200, {}), (200, {"kept": [{"people": None}]}), (200, {"kept": [{"people": [], "began": "x", "ended": 1}]})):
            with self.subTest(bad), self.id(*bad): self.assertIsNone(attendees.kept_talks())   # nothing to go by: nothing is shared

    def test_keep_is_tried_again_only_when_it_may_help(self):
        for status, done in ((200, True), (404, True), (400, True), (429, False), (503, False), (None, False)):
            with self.subTest(status), self.id(status): self.assertEqual(attendees.keep_talk({"b", "a"}, 1.0, 2.0), done)
        self.assertEqual(self.asked, ("POST", "/device/team/kept", {"people": ["a", "b"], "began": 1.0, "ended": 2.0}))

    def test_around(self):
        at = lambda h: {"dateTime": datetime.datetime(2026, 12, 8, h, tzinfo=datetime.timezone.utc).isoformat()}
        s = lambda h: datetime.datetime(2026, 12, 8, h, tzinfo=datetime.timezone.utc).timestamp()
        ev = lambda a, z, title, **kw: {"start": at(a), "end": at(z), "summary": title, **kw}
        me = {"self": True, "email": "ana@example.com", "responseStatus": "declined"}
        evs = [ev(9, 10, "Harlow", attendees=[{"displayName": "Priya"}, {"email": "ben@example.com"}, {"displayName": "Dee", "responseStatus": "declined"}, {"displayName": "Room 2", "resource": True}]),
               ev(8, 9, "Before"), ev(10, 11, "After"), ev(9, 10, "Declined", attendees=[me]), ev(9, 10, "Off", status="cancelled"),
               {"start": {"date": "2026-12-08"}, "end": {"date": "2026-12-09"}, "summary": "All day"}]
        with mock.patch.object(calls, "id_calendar", lambda ahead: {"Ana@": evs}):
            with mock.patch.object(calls, "via_id", lambda: True): got, = attendees.around(s(9), s(10))
            self.assertTrue(got.endswith(" Harlow; invited: Priya, ben@example.com"), got)
            with mock.patch.object(calls, "via_id", lambda: False): self.assertEqual(attendees.around(s(9), s(10)), [])


if __name__ == "__main__":
    unittest.main()
