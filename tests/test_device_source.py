"""Which device Lotus hears the room through (docs/room.md, "Naming your devices"): board.Wifi reads it off the bridge's
local socket, listen.py stamps each line with it, Room tells the brain once when it changes, and the transcript records
it. No model, board or network:

    .venv/bin/python -m unittest tests.test_device_source
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import datetime, json, os, sys, tempfile, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import board, listener, store
from test_mute import T0, line, room, run

OFFICE = {"device": "Office board", "device_kind": "board"}
PHONE = {"device": "My phone", "device_kind": "phone"}


def notes(r): return [t for who, t in r.pending if who is None and "talking to you through" in t]


class Source(unittest.TestCase):
    def test_parsed_from_the_bridge(self):
        self.assertEqual(board.source({"key": "k", "device": "Office  board", "kind": "board"}), {"name": "Office board", "kind": "board"})
        self.assertEqual(board.source({"key": "k", "device": "", "kind": "phone"}), {"name": "Phone", "kind": "phone"})
        self.assertEqual(board.source({"key": "k", "device": "x" * 200, "kind": ""})["name"], "x" * 60)
        self.assertEqual(board.source({"key": "k"}), {"name": "Board", "kind": "board"})   # a board dialled straight in


class Note(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(listener, "owner", lambda: "Ana"); p.start(); self.addCleanup(p.stop)

    def test_once_per_change(self):
        r = room()
        run(r.on_line({**line("Morning.", who="Maya"), **OFFICE}))
        run(r.on_line({**line("Is it raining?", who="Maya"), **OFFICE}))
        self.assertEqual(notes(r), ["[automated] Ana is now talking to you through: Office board (board)"])
        run(r.on_line({**line("Lotus, I'm on my way.", who="Maya"), **PHONE}))
        run(r.on_line({**line("Still there?", who="Maya"), **PHONE}))
        run(r.on_line({**line("Back at my desk.", who="Maya"), **OFFICE}))
        self.assertEqual(notes(r)[1:], ["[automated] Ana is now talking to you through: My phone (phone)",
                                        "[automated] Ana is now talking to you through: Office board (board)"])
        self.assertFalse(any("Office board" in t or "My phone" in t for who, t in r.pending if who))   # no per-line label

    def test_kind_not_repeated_and_no_device_no_note(self):
        r = room()
        run(r.on_line(line("Hello.", who="Maya")))                                   # the USB board, or the Mac's mic
        self.assertEqual(notes(r), [])
        run(r.on_line({**line("Hello.", who="Maya"), "device": "Phone", "device_kind": "phone"}))
        self.assertEqual(notes(r), ["[automated] Ana is now talking to you through: Phone"])

    def test_a_new_day_is_told_again(self):
        r = room()
        run(r.on_line({**line("Hi.", who="Maya"), **OFFICE}))
        r.source = None   # what open_day does
        run(r.on_line({**line("Hi again.", who="Maya"), **OFFICE}))
        self.assertEqual(len(notes(r)), 2)


class Saved(unittest.TestCase):
    def test_lines_log_records_it(self):
        import listen
        with tempfile.TemporaryDirectory() as d, mock.patch.object(listen, "HERE", d):
            os.makedirs(os.path.join(d, "logs"))
            lis = object.__new__(listen.Listener)
            lis.t0, lis.n, lis.last_end, lis.conv, lis.t_heard, lis.said, got = T0, 0, None, None, time.time(), [], []
            lis.room = mock.Mock(mute_level=lambda: None, line=got.append, names_lotus=lambda ln: False)
            with mock.patch("builtins.print"):
                lis.line(0, {"id": {"top": 0.6}, "who": "Maya", "text": "Hi.", "start": 0, "end": 16000}, {"name": "Kitchen", "kind": "board"})
                lis.line(0, {"id": {"top": 0.6}, "who": "Maya", "text": "Hey.", "start": 0, "end": 16000})
            with open(os.path.join(d, "logs", f"lines-{T0:%Y%m%d}.jsonl")) as f: written = [json.loads(l) for l in f]
            self.assertEqual((written[0]["device"], written[0]["device_kind"]), ("Kitchen", "board"))
            self.assertNotIn("device", written[1])
            self.assertEqual(got[0]["device"], "Kitchen")

    def lines(self, devices):
        t = lambda s: (T0 + datetime.timedelta(seconds=s)).isoformat()
        return [{"t": t(i), "conv": "20261105-140000", "who": "Maya", "text": f"line {i}", "dur": 1.0,
                 **({"device": dv} if dv else {})} for i, dv in enumerate(devices)]

    def saved(self, devices):
        with mock.patch.object(store, "lines", lambda conv, muted=False: self.lines(devices)), \
             mock.patch.object(store, "said", lambda conv: []), mock.patch.object(store, "renames", lambda conv: {}):
            meeting, utts = store.rows({"conversation": "20261105-140000", "title": "Plans", "summary": "s"})
        return meeting, utts, store.markdown(meeting, utts)

    def test_one_device(self):
        meeting, utts, md = self.saved(["Office board", "Office board"])
        self.assertIn("- Through: Office board\n", md)
        self.assertIn(" Maya: line 0", md); self.assertNotIn("[Office board]", md)
        self.assertEqual(meeting["raw"]["devices"], ["Office board", "Office board"])

    def test_moved_between_devices(self):
        meeting, utts, md = self.saved(["Office board", "My phone", None])
        self.assertIn("- Through: Office board, My phone\n", md)
        self.assertIn("[Office board] Maya: line 0", md); self.assertIn("[My phone] Maya: line 1", md)
        self.assertIn(" Maya: line 2", md)

    def test_no_device(self):
        meeting, utts, md = self.saved([None])
        self.assertNotIn("Through", md); self.assertNotIn("devices", meeting["raw"])

    def test_database_gets_no_unknown_column(self):
        meeting, utts, _ = self.saved(["Office board"])
        sent = []
        def call(method, path, body=None, prefer=None):
            sent.append((path, body))
            return [{"id": "m1"}] if path.startswith("meetings") else None
        with mock.patch.object(store, "FILES", False), mock.patch.object(store, "call", call), \
             mock.patch.object(store, "rows", lambda w: (meeting, utts)):
            store.save({"conversation": "20261105-140000"})
        rows = next(b for p, b in sent if p == "utterances")
        self.assertNotIn("device", rows[0])
        self.assertEqual(next(b for p, b in sent if p.startswith("meetings"))["raw"]["devices"], ["Office board"])


if __name__ == "__main__":
    unittest.main()
