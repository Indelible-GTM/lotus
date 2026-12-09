"""Which lines are Lotus's own voice coming back. A room page whose browser cancels Lotus's echo (room/room.js says "aec:1") is
trusted: a line is echo only when it is long and almost all Lotus's words (listener.AEC_WORDS, AEC_SHARE), unless it stopped a
reply (CUT_WORDS, CUT_SHARE). Talk-over is never turned off on a page: it knows Lotus's voice by its sound
(test_ownvoice). A board keeps its own rule. The lines are made up, after ones phones got wrong. No model, board or network:

    .venv/bin/python -m unittest tests.test_phone_echo
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, io, os, sys, time, types, unittest
from contextlib import redirect_stdout
from unittest import mock

import aiohttp

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import board, listener, ownvoice
from test_board_pcm import board_stop, free_port
from test_mute import line, room, run
from test_owed import owing_room, until

# Lines like the ones dropped as echo on phones, in made-up words with as many of them Lotus's: what was heard (no voiceprint
# named it), what Lotus had said in the 30 s before, and whether it really was Lotus's own voice.
DEC3 = [
    ("I can send you notes on the samples.",
     "Samples first, so I can check the colours and get you a price on each. Then I'd add the supplier's notes to the order "
     "sheet, and a list of the older fabrics so nobody has to look them up.", False),
    ("Which was the cheapest?", "I'll write down how the venues compare, not just the cheapest.", False),   # asked again a moment later
    ("Lotus,", "Sorry about the wait, Maya. I'm here. Hi Theo, I'm Lotus, and I work with Maya; I can look up what was agreed "
     "before and get things done afterwards.", False),
    ("for every size.", "Right, the wait was the same with every jacket size, not necessarily between the two "
     "makers.", False),   # Lena finishing her sentence
    ("I haven't opened the Globex order.", "I haven't opened the Globex order yet, so I don't have a date when "
     "it ships.", True),
    ("Like", "Wool could suit a colder room, especially when the floor itself is bare, like a hall with stone "
     "tiles.", False),   # unclear: not Lotus's voice
]
LEAK, LIKE = DEC3[4], DEC3[5]
# The board's 70% rule drops these on what the table quotes Lotus as saying. "Which was the cheapest?" (2 of 4 words) and
# "for every size." (2 of 3) are dropped only with more of Lotus's words in the window than is quoted.
# "Lotus," alone is someone calling it, however often it has just said its name (Room.echo).
SEVENTY = [DEC3[i] for i in (0, 4, 5)]
CALLED = DEC3[2]
# Lines like two that stopped a reply: as many words, and as many of them Lotus's (4 of 5, 2 of 3)
SAID = "The call with Globex moved to Thursday, and Lena has the new invite."
DEC6 = [("call with Globex move Thursday.", SAID, True), ("Lena as the", SAID, True)]


def through(dev):
    """A Room heard through `dev` (board.Wifi as Room sees it; None: the USB board), Lotus about to speak."""
    r = room()
    r.mouth = types.SimpleNamespace(board=dev, gen=0, stop=types.SimpleNamespace(set=lambda: None))
    return r


def page(canceller, broken=False):
    """A page's socket. broken: its check for Lotus's own voice has failed (OwnVoice.off)."""
    own = ownvoice.OwnVoice(); own.off = broken
    return types.SimpleNamespace(canceller=canceller, own=own)


def hear(r, row, over=None, who=None):
    """Lotus said row[1], then row[0] is heard: whether it reached Lotus. over: "began" while Lotus spoke, or "stopped" it (listen.py)."""
    text, said, _ = row
    n = lambda: sum(text in t for t in [t for _, t in r.pending] + [l["text"] for l in r.waiting])
    before = n()
    r.voiced.append((time.time(), said))
    ln = {**line(text, who), **({"over": over, "match": 8.2} if over else {})}
    with redirect_stdout(io.StringIO()): run(r.on_line(ln))
    return n() > before


def noted(r):
    """How often the model was told that what stopped it may be its own voice."""
    return sum("may be your own voice" in t for _, t in r.pending)


def stops(r):
    """Someone talks over Lotus's reply: whether it stops."""
    r.speaking = True
    with redirect_stdout(io.StringIO()): return r.talked_over()


class Trusted(unittest.TestCase):
    def test_dec3_lines_people_said_reach_lotus_and_talk_over_stays_on(self):
        for row in DEC3:
            if row[2]: continue
            with self.subTest(row[0]):
                r = through(page(True))
                self.assertTrue(hear(r, row))
                self.assertTrue(stops(r))   # straight after: no 20 s without talk-over

    def test_lotus_coming_through_anyway_is_dropped_and_nobody_is_shut_out(self):
        r = through(page(True))
        self.assertFalse(hear(r, LEAK)); self.assertTrue(r.board().own.leaky)
        self.assertTrue(stops(r))                          # no 20 s without talk-over: the page knows its voice now
        self.assertTrue(hear(r, DEC3[0])); self.assertTrue(hear(r, LIKE))   # said in Lotus's silence: people's
        self.assertFalse(hear(r, DEC3[0], over="began"))   # begun while it spoke: the board's 70%
        self.assertFalse(hear(r, LIKE, over="began"))

    def test_a_page_whose_echo_is_never_known_by_its_sound_gets_the_boards_20_s(self):
        for knows in (False, True):
            r = through(page(True)); own = r.board().own; own.knows = knows
            for row in DEC6: hear(r, row, over="stopped")
            self.assertEqual(own.until, 0.0)                                  # by the words of a line that stopped it: never
            hear(r, LEAK); self.assertEqual(own.until > time.time() + 15, not knows)
            self.assertEqual(r.echo_until, 0.0)
        r = through(page(True)); hear(r, LEAK); self.assertEqual(r.board().own.until, 0.0)   # nor the first time

    def test_begun_over_lotus_on_a_page_that_lets_nothing_through_is_a_persons(self):
        for row in DEC3:
            if not row[2]: self.assertTrue(hear(through(page(True)), row, over="began"), row[0])

    def test_a_page_whose_check_failed_has_the_boards_rule_once_lotus_comes_through(self):
        r = through(page(True, broken=True))
        self.assertTrue(hear(r, LIKE))
        self.assertFalse(hear(r, LEAK))
        self.assertFalse(stops(r))          # the 20 s without talk-over, as on a board
        self.assertFalse(hear(r, LIKE))     # and the 70% rule
        self.assertFalse(hear(r, DEC3[0]))


class StoppedItself(unittest.TestCase):
    """Dec 6: two replies in a row stopped, for lines that were Lotus's own words. Neither was long or close enough to be echo by
    the trusted page's rule, so each was answered, and the next reply stopped the same way."""
    def test_the_line_that_stopped_it_goes_to_the_model_as_maybe_its_own_and_the_page_is_known_to_leak(self):
        for aec in (True, False, None):
            for row in DEC6:
                with self.subTest(row[0], aec=aec):
                    r = through(page(aec))
                    self.assertTrue(hear(r, row, over="stopped")); self.assertEqual(noted(r), 1)
                    self.assertTrue(r.board().own.leaky); self.assertTrue(stops(r))
                    self.assertIs(r.board().canceller, aec)   # still what the page said, for telemetry

    def test_the_same_words_that_stopped_nothing_are_a_persons(self):
        for row in DEC6:
            for over in (None, "began"):
                r = through(page(True)); self.assertTrue(hear(r, row, over=over), (row[0], over)); self.assertFalse(r.board().own.leaky)

    def test_what_a_person_stops_it_with_is_heard(self):
        """On a page that has leaked too, and one whose browser doesn't cancel echo: Lotus stopped for them, so it must hear why."""
        for aec in (True, False, None):
            for leaky in (False, True):
                for text in ("Lotus.", "Hey Lotus?",                    # its name, though it has just said it
                             "The invite.", "Lena, Lena.", "No.",       # too few words to tell by
                             "Is Globex the Thursday call?", "Globex has which invite?",   # its words, not as it said them
                             "No, wait, send the invite to Theo instead"):
                    with self.subTest(text, aec=aec, leaky=leaky):
                        r = through(page(aec)); r.board().own.leaky = leaky
                        self.assertTrue(hear(r, (text, SAID + " No, your Lotus has it.", False), over="stopped"))
                        self.assertIs(r.board().own.leaky, leaky); self.assertEqual(noted(r), 0)
        r = through(page(True)); self.assertTrue(hear(r, DEC6[0], over="stopped", who="Maya")); self.assertEqual(noted(r), 0)   # a voiceprint knows them

    def test_when_a_visitors_lotus_was_speaking_the_rooms_own_isnt_told_it_was_stopped(self):
        r = through(page(True)); r.parts = listener.Parts(); r.parts.guest = True
        self.assertTrue(hear(r, DEC6[0], over="stopped")); self.assertEqual((noted(r), r.wake, r.board().own.leaky), (0, False, True))

    def test_a_person_using_lotuss_words_in_their_own_order_is_heard(self):
        """Answering Lotus, people use the words it just said (Dec 3). At least 65% of each of these are in SAID, but not as it said them."""
        for text in ("Wait, is the new call Thursday?", "Is Globex the Thursday call?", "Globex has which invite?"):
            r = through(page(True)); self.assertTrue(hear(r, (text, SAID, False), over="stopped"), text); self.assertFalse(r.board().own.leaky)
        for row in DEC3[:3]: self.assertTrue(hear(through(page(True)), row, over="stopped"), row[0])
        # Not told apart, if it had stopped a reply: "for every size." after "with every jacket size" is 2 of 3 in order, as on Dec 6
        r = through(page(True)); hear(r, LEAK, over="stopped"); self.assertEqual(noted(r), 1)

    def test_an_answer_someone_stopped_isnt_said_again_on_a_guess(self):
        """"Skip the new invite" over a private answer is Lotus's words in its order, as an echo's are. The answer waits for the model, which
        hears the line; only then is it said, unless the model drops it."""
        for dropped in (True, False):
            r = owing_room(["said"]); r.held, r.dropped, r.tv_told, r.looked, r.gate_on = [], 0, 0.0, False, False
            r.mouth.board.own, r.mouth.board.canceller, r.cut_after = ownvoice.OwnVoice(), True, 3.0
            async def flush(): pass
            r.flush = flush
            async def f():
                ln = {**line("Skip the new invite."), "over": "stopped", "match": 6.1}; r.conv = ln["conv"]
                r.voiced.append((time.time(), SAID)); r.voice_at = time.time() - 60
                r.owe("Lena", "the Globex call", SAID, after=time.time())
                await r.on_line(ln); await asyncio.sleep(0.6)
                self.assertEqual(r.said, []); self.assertTrue(r.wake)                        # not by itself; the model is woken
                self.assertTrue(any("Skip the new invite." in t for _, t in r.pending)); self.assertEqual(noted(r), 1)
                if dropped: r.paid(SAID)                                                      # its drop_owed
                r.pending, r.session.t["sent"] = [], time.time()
                if dropped: await asyncio.sleep(0.6)
                else: await until(lambda: r.said)
            with mock.patch.multiple(listener, OWED_PAUSE_S=0.1, UNHEARD_AGAIN_S=(0.1, 1), CUT_QUIET_S=0.1), mock.patch("builtins.print"): asyncio.run(f())
            self.assertEqual(len(r.said), 0 if dropped else 1)


class BoardsRule(unittest.TestCase):
    def test_calling_lotus_after_it_said_its_own_name_is_heard(self):
        """Its name alone is someone calling it, but its own "your Lotus" lines coming back are still echo, on a board and on a
        page that cancels echo: heard as a request, they'd be answered, and the answer heard again."""
        line = lambda text: {"who": None, "text": text}
        for said in ("One moment, Ben. I'm getting your Lotus.", "Sure, Ben, your Lotus is on it.", "Ben, I can't reach your Lotus right now."):
            for dev in (None, page(True)):
                r = through(dev); r.voiced.append((time.time(), said))
                for text in ("Lotus?", "Hey Lotus."): self.assertFalse(r.echo(line(text)), (said, text))
                self.assertTrue(r.echo(line(said)), (said, dev))
            for piece in ("your Lotus.", "getting your Lotus."):
                r2 = through(None); r2.voiced.append((time.time(), said))
                if piece[:-1] in said: self.assertTrue(r2.echo(line(piece)), piece)

    def test_a_board_drops_them_and_turns_talk_over_off(self):
        board_ = types.SimpleNamespace(canceller=None, own=None)
        for name, dev in (("USB board", None), ("Wi-Fi board", board_), ("a page's check failed, and it said nothing", page(None, broken=True)),
                          ("or aec:0", page(False, broken=True))):
            self.assertTrue(hear(through(dev), CALLED), name)
            for row in SEVENTY:
                with self.subTest(name, line=row[0]):
                    r = through(dev)
                    self.assertFalse(hear(r, row))
                    self.assertFalse(stops(r))

    def test_a_page_that_didnt_say_aec_1_drops_them_and_keeps_talk_over(self):
        for aec in (None, False):
            for row in SEVENTY:
                r = through(page(aec)); self.assertFalse(hear(r, row)); self.assertTrue(stops(r))


class Socket(unittest.TestCase):
    """Through the real board.Wifi: what the page says on a socket holds for that socket only."""
    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        patches = [mock.patch.dict(os.environ, {"LOTUS_BOARD_KEY": "k"}), mock.patch.object(board, "status", lambda *a: None),
                   mock.patch.object(board, "led_inputs", lambda now=None: {"mute": None, "work": False, "trouble": False})]
        for p in patches: p.start(); cls.addClassCleanup(p.stop)
        with mock.patch("builtins.print"): cls.wifi = board.Wifi(cls.port)
        cls.addClassCleanup(board_stop, cls.wifi)

    def socket(self, then, *texts):
        """A page connects and sends `texts`; `then()` runs while its socket is open, and what it returns is returned."""
        async def go():
            q = {"key": "k", "device": "My phone", "kind": "phone"}
            async with aiohttp.ClientSession() as s:
                async with s.ws_connect(f"http://127.0.0.1:{self.port}/board", params=q) as ws:
                    for t in texts: await ws.send_str(t)
                    await asyncio.sleep(0.2)
                    return await asyncio.to_thread(then)
        with mock.patch("builtins.print"): return asyncio.run(go())

    def test_a_leak_lasts_for_its_socket_and_the_next_starts_fresh(self):
        r = through(self.wifi)
        self.assertEqual(self.socket(lambda: (hear(r, LIKE, over="began"), hear(r, LEAK), hear(r, LIKE, over="began")), "aec:1"), (True, False, False))
        self.assertTrue(self.socket(lambda: hear(r, LIKE, over="began"), "aec:1"))
        self.assertEqual(r.echo_until, 0.0)   # and talk-over was never off


if __name__ == "__main__":
    unittest.main()
