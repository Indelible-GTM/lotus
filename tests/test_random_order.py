"""Shuffle the room, the two models and their devices on one clock. LOTUS_SEED replays a run;
LOTUS_SEEDS sets the number of consecutive seeds. No sockets, voice threads or model clients."""
import _env  # first: the made-up team
import asyncio, contextlib, contextvars, datetime, json, os, queue, random, sys, tempfile, threading, time, traceback, unittest
from unittest import mock

from test_visits import Mouth, close_rooms, make_room
import board, listener, visits

MODEL_REPEAT = contextvars.ContextVar("asked again", default=False)


class Clock(asyncio.SelectorEventLoop):
    """With no real I/O, select can jump straight to the next asyncio deadline."""
    def __init__(self):
        super().__init__()
        self.now, self.spins = 1000., 0
        def select(timeout):
            if timeout is None: raise AssertionError("loop has no wakeup")
            self.spins = 0 if timeout else self.spins + 1
            if self.spins == 10000: raise Broken("event loop stuck", self.now)
            self.now += timeout
            return []
        self._selector.select = select

    def time(self): return self.now


class Broken(AssertionError):
    def __init__(self, rule, detail):
        self.rule = rule
        super().__init__(f"{rule}: {detail}")


class Collision(Broken):
    def __init__(self, rule, detail, event):
        super().__init__(rule, detail); self.event = event


def check(ok, rule, detail):
    if not ok: raise Broken(rule, detail)


def events(seed):
    rng = random.Random(seed)
    actions = ("job job routine reply friend friend report talk talk cut cut turn busy drop mute wake "
               "offline online board lag count unlink link next restart quiet").split()
    tick, out = 0, []
    for i in range(60):
        gap = rng.choice((0, 0, 1, 3, 7, 12, 20, 40))
        tick += 3200 if i in (20, 40) and gap == 40 else gap
        out.append((tick, rng.choice(actions), i))
    return out


class World:
    def __init__(self, tmp):
        self.tmp, self.rooms, self.tasks, self.payers = tmp, {}, [], []
        self.asked, self.ends, self.dropped, self.notes = {}, set(), set(), []
        self.trace, self.errors, self.active = [], [], False
        self.can_return = set()
        self.delayed, self.moved, self.unsent, self.repeats, self.cut_visit = {}, set(), {}, {}, {}
        self.unlinked = 0.
        self.wake_event, self.muted = None, False
        self.reowed, self.ever = set(), set()
        self.slow, self.count, self.local, self.guest = False, 0, None, None
        self.wifi = b = object.__new__(board.Wifi)
        b.ws, b.notes, b.last = None, {}, None
        b.buf, b.lock, b.done, b.own = [], threading.Lock(), 0., None
        b.send = lambda msg: self.page(json.loads(msg)) if msg.startswith("{") else None
        self.loop = asyncio.get_running_loop()
        self.loop.set_exception_handler(lambda _, ctx: self.errors.append(ctx.get("exception") or AssertionError(ctx["message"])))
        b.loop, b.lit = self.loop, asyncio.Event()
        self.connect("phone")
        self.home = self.room("Ben")
        self.host()
        self.online = True

    def room(self, name):
        r = make_room(name, 0, self.tmp, [], [])
        self.rooms[name] = r
        s = r.session
        async def ask(text): self.notes.extend(text.splitlines())
        s.ask, s.since = ask, []
        announce, event = s.announce, s.event
        async def paying(text, **kw):
            check(not r.judging and s.idle_turn, "paid before model could decide", text)
            return await announce(text, **kw)
        def record(kind, **kw):
            if kind == "say":
                text = next((t for t in self.asked if t in kw["text"]), kw["text"])
                check(text in self.ever, "unheard event log", text)
                self.log("said", kw["text"])
            event(kind, **kw)
        s.announce, s.event = paying, record
        return r

    def host(self):
        self.r = r = self.room("Ana")
        r.mouth.board = self.wifi
        self.v = v = visits.Visit(r.team, "Ben", "ben")
        r.team.links[v.pid] = v
        r.team.wire.send = lambda m: self.wire(self.home, m)
        self.home.team.wire.send = lambda m: self.wire(r, m)
        speak, pay = r.speak, r.pay
        async def speaking(parts, *args, **kw):
            parts.queued = time.time()  # a second voice can be waiting for the floor when the receipt arrives
            return await speak(parts, *args, **kw)
        r.speak = speaking
        async def paying():
            self.payers.append(asyncio.current_task())
            MODEL_REPEAT.set(False)  # pay can be spawned by say on the model's second try
            await pay()
        r.pay = paying
        r.restore_owed()

    def wire(self, dest, msg):
        if not self.online: return
        if msg["type"] == "visit":
            msg = {**msg, "with": "team", "from": "ana"}
        self.tasks.append(asyncio.create_task(dest.team.on_wire(msg)))

    async def link(self):
        self.online = True
        if self.v.state != "up":
            self.v.open()
            await asyncio.sleep(.001)

    async def unlink(self):
        self.can_return.update(self.asked)
        self.online = False; self.unlinked = time.time()
        for r in self.rooms.values(): await r.team.on_wire({"type": "relay", "up": False})

    def page(self, m):
        if m["type"] == "owed":
            text = m["text"]
            check(self.asked.get(text, (None,))[0] not in ("friend", "report"), "private words on page", text)
            self.log("card", text)

    def log(self, kind, text):
        self.trace.append((round(self.loop.time(), 3), kind, text))

    def receipt(self, ws, count=None):
        if ws and self.wifi.ws is ws and self.wifi.played is not None:
            self.wifi.page_says(f"played:{self.count if count is None else max(count, self.wifi.raw or 0)}")

    async def thread(self, fn, *args):
        if not isinstance(getattr(fn, "__self__", None), Mouth):
            await asyncio.sleep(.02)  # a visit can lose the wire between pieces
            while isinstance(getattr(fn, "__self__", None), queue.Queue) and fn.__self__.empty(): await asyncio.sleep(.02)   # still being written
            return fn(*args)
        r, b, mouth = self.r, self.wifi, fn.__self__
        parts, = args
        check(not self.active, "voices overlapped", r.conv)
        self.active = True
        try:
            previous = b.last
            if previous: previous.next_queued = parts.queued
            check(not self.muted, "started playback while muted", r.conv)
            sp = b.speaker(board.SR, mouth.stop); sp.queued, sp.late_cut = parts.queued, False
            pieces = []
            while True:
                while parts.empty(): await asyncio.sleep(.01)
                q = parts.get_nowait()
                if q is None: break
                pieces.extend(chunk[1] for chunk in iter(q.get, None))
            line = " ".join(pieces)
            if not line: return False
            text = next((t for t in self.asked if t in line), line)
            await asyncio.sleep(.15)  # synthesis before the first sound
            lag, self.slow = self.slow, False
            for frame in range(5):
                if mouth.stop.is_set(): return False
                if not sp.ws or b.ws is not sp.ws: return sp.on()
                if frame == 0:
                    if text in self.asked and text in self.ends and not MODEL_REPEAT.get():
                        last, count, was = self.delayed.get(text, (None, 0, None))
                        # Speaker.late promises nothing of a count that comes on another socket, once another reply has begun, after
                        # flushed samples, or when they talked as it was awaited: said again then, rather than maybe never heard.
                        if not last or not (last.ws is not sp.ws or last.late_cut or last.end() - board.LATE_MS > count
                                            or previous is not last and last.next_queued <= last.receipt_at + .11):
                            if last and b.sound_at > last.queued and b.played < count: raise Collision("sound back before count", text, was)
                            if last and text in self.repeats and previous is last and time.time() < last.receipt_at:
                                raise Collision("repeat lost receipt", text, self.repeats[text])
                            if text in self.reowed: raise Collision("model reply requeued after pay", text, self.repeats[text])
                            raise Broken("started twice", text)
                    if MODEL_REPEAT.get() and text in self.ends: self.ends.remove(text)  # explicitly asked again
                    self.log("start", line)
                    mouth.t_first = self.loop.time()
                sp.sent += board.SR * 2 // 5
                await asyncio.sleep(.4)
                if mouth.stop.is_set(): return False
                if b.ws is not sp.ws: return sp.on()
                self.count += 400
                if not lag: self.receipt(sp.ws)
            self.ends.add(text)
            self.ever.add(text)
            self.log("end", line)
            if lag:
                self.delayed[text] = sp, self.count, lag
                sp.receipt_at = time.time() + board.PLAYED_S + .45
                self.loop.call_later(board.PLAYED_S + .45, self.receipt, sp.ws, self.count)
                deadline = self.loop.time() + board.PLAYED_S
                while sp.on() and not sp.played() and self.loop.time() < deadline:
                    if mouth.stop.is_set() and not sp.late_cut: sp.late_cut, deadline = True, min(deadline, self.loop.time() + board.STOP_S)
                    await asyncio.sleep(.05)
            # The wait above already elapsed on the loop; let the real stream finish.
            sp.stop = threading.Event()  # all frames had finished when the stream began waiting
            with mock.patch.object(board, "PLAYED_S", -1): sp.__exit__(None, None, None)
            if sp.heard: self.delayed.pop(text, None)
            return sp.heard
        finally: self.active = False

    async def say(self, s, text, event, guest=False, waiting=False, repeat=False):
        """As a model says it: the voice has the first sentence while the rest is still being written."""
        MODEL_REPEAT.set(repeat)
        s.idle_turn = False
        delta = lambda j: {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": j}}
        try:
            s.stream({"type": "content_block_start", "content_block": {"type": "tool_use", "name": "mcp__lotus__say"}})
            s.stream(delta('{"text": "' + text[:-5]))
            await asyncio.sleep(event[1] % 4 * .3)
            s.stream(delta(text[-5:] + '"}')); s.stream({"type": "content_block_stop"})
            out = await s.say({"text": text, **({"waiting": "Ana"} if waiting else {})})
            if repeat and text in self.ends and text not in self.delayed and out["content"][0]["text"].startswith(("Not said yet", "Stopped:")):
                self.reowed.add(text)
            if guest and self.v.conv != self.r.conv and out["content"][0]["text"].startswith(("Stopped:", "Not said: they kept talking", "Not said: someone was already talking")):
                self.cut_visit[text] = event
            self.log("tool", out["content"][0]["text"].split(":")[0].split(" (number")[0])
        finally:
            s.idle_turn = True
            if guest: s.turn_room_over()

    def collect(self):
        for task in [*self.tasks, *self.payers]:
            if task.done() and not task.cancelled() and (exc := task.exception()): raise exc
        if self.errors: raise self.errors[0]
        for r in self.rooms.values():
            for note in "\n".join([*(p[1] for p in r.pending), *r.session.since]).splitlines():
                if any(k in note for k in ("At a pause, by itself:", "This was heard by", "Lotus said:")):
                    for text in self.asked:
                        if text in note: check(text in self.ever, "unheard model note", text)
        for a in self.home.team.aways.values():
            for text in a.heard: check(text in self.ever, "unheard visit note", text)

    async def turn(self):
        r, s = self.r, self.r.session
        if not self.local or self.local.done():
            note = "\n".join(t for _, t in r.pending)
            r.pending, r.wake = [], False
            await s.send(note or "12:00:00 Ana: Lotus, go ahead.")
            s.idle_turn = True
        self.v.turned = time.time()

    def connect(self, kind):
        b = self.wifi
        if b.ws is not None and b.device["kind"] == kind: return
        b.ws, b.played, self.count = object(), None if kind == "board" else 0, 0
        b.raw = b.played
        b.device = {"kind": kind, "name": "Test phone" if kind == "phone" else "Test board"}
        b.sound_at = time.time()
        if b.has_page():
            for m in b.notes.values(): self.page(m)

    async def idle(self, seconds):
        """Made-up seconds: nothing waits for them."""
        await asyncio.sleep(seconds)

    async def quiet(self):
        await self.idle(1)   # what's being written is finished before the room is woken
        r = self.r
        if not self.wifi.ws: self.connect("phone")
        await self.link()
        self.muted = False
        r.unmute("Ana")
        await self.turn()
        await self.idle(12)
        await self.turn()
        await self.idle(35)
        self.collect()
        check(not r.owed and all(p.done() for p in self.payers), "pay stuck", [o.text for o in r.owed])
        for task in self.tasks: check(task.done(), "turn stuck", task.get_coro().__qualname__)
        notes = [*self.notes, *(t for _, t in r.pending), *(t for _, t in self.home.pending)]
        for text, (kind, at) in self.asked.items():
            moved = text in self.moved or time.time() - at > listener.OWED_MAX_S
            lines = [n for n in notes if text in n]
            if kind in ("friend", "report"):
                given = (moved or text in self.can_return) and any("may not have heard this" in n or "Not heard in Ana" in n for n in lines)
            else:
                given = any("while muted, which nobody heard" in n for n in lines)
                if moved and (kind != "routine" or text in self.repeats): given |= any("hasn't heard what you owe" in n for n in lines)
            if text not in self.ends | self.dropped and not given:
                if text in r.held and self.wake_event: raise Collision("wake before muted result", text, self.wake_event)
                if text in self.cut_visit: raise Collision("visit answer declined", text, self.cut_visit[text])
                raise Broken("answer lost", text)
            if kind in ("friend", "report") and text in self.ends and any(text in n for _, n in self.home.pending):
                if text in self.delayed and (max(self.unlinked, r.hushed) >= self.delayed[text][0].queued or moved):
                    raise Collision("visit returned before count", text, self.delayed[text][2])
                if text in self.unsent: raise Collision("restart before settlement", text, self.unsent[text])
                check(not any(text in n and "may not have heard this" in n for _, n in self.home.pending),
                      "heard answer offered at home", text)
        check(not self.wifi.notes.get("owed", {}).get("text"), "stale page", self.wifi.notes)

    async def event(self, op, i):
        r, v, s, b = self.r, self.v, self.r.session, self.wifi
        text = f"Result {i}. That's all of it."
        if op in ("job", "routine", "friend", "report", "reply"):
            guest = op in ("friend", "report")   # report: a job they asked for earlier, maybe in a conversation that's over
            if op == "report" and not v.conv: return
            if guest and v.state != "up": return
            if op != "routine" and (t := self.guest if guest else self.local) and not t.done(): return
            if op == "reply":
                own = [o for o in r.owed if not o.by and o.text not in self.ends]
                if not own: return
                text = own[i % len(own)].text
                self.repeats[text] = op, i
            else:
                self.asked[text] = op, time.time()
                if self.muted or guest and sum(o.by is v for o in r.owed) >= visits.OWED_EACH: self.can_return.add(text)
            if op == "routine": r.owe("Ana", None, text, keep=True); return
            if op == "job":
                s.asked = {str(i): ("Ana", "the count")}
                s.tell = s.send
                await s.task_ended(str(i), "[automated] Worker completed.")
            if guest:
                if op == "friend": v.conv = r.conv
                else:
                    self.can_return.add(text)
                    if v.conv != r.conv: self.moved.add(text)
                s = self.home.session
                a = self.home.team.aways[v.id]
                self.home.team.queue.append((a, "12:00:00 Ben: Lotus, the count?", {"sent": False}, time.time()))
                v.out += 1; v.turned = time.time()
                await self.home.team.away_turn(s)
            elif op == "reply": await s.send("12:00:00 Ana: Lotus, the count?")
            task = asyncio.create_task(self.say(s, text, (op, i), guest, waiting=not guest and i % 2 == 0, repeat=op == "reply"))
            setattr(self, "guest" if guest else "local", task)
            self.tasks.append(task)
        elif op in ("talk", "cut"):
            r.voice_at = time.time()
            r.talked_over(look=op == "cut" and r.mouth.t_first is None)   # any voice stops it
            r.last_line = r.conv, "Ana", time.time()
            r.talked_at({"who": "Ana", "conv": r.conv, "pid": "ana"})
            r.pending.append(("Ana", "12:00:00 Ana: One more thing."))
        elif op == "turn": await self.turn()
        elif op == "busy":
            if i % 2: s.idle_turn = False
            else:
                r.judging += 1
                self.loop.call_later(2, lambda: setattr(r, "judging", r.judging - 1))
        elif op == "drop" and r.owed:
            o = r.owed[i % len(r.owed)]
            if o.by:
                if v.state != "up": return
                out = await self.home.team.aways[v.id].act("drop_owed", {"number": o.n})
            else:
                f = next(t.handler for t in s.tools if t.name == "drop_owed")
                out = (await f({"number": o.n}))["content"][0]["text"]
            if out == "Dropped 1.": self.dropped.add(o.text)
        elif op == "mute":
            self.can_return.update(self.asked)
            self.muted = True
            r.set_mute(60, "agent", "quiet")
        elif op == "wake":
            self.muted, self.wake_event = False, (op, i)
            r.unmute("Ana")
        elif op == "offline": b.ws = None
        elif op in ("online", "board"): self.connect("phone" if op == "online" else op)
        elif op == "count": self.receipt(b.ws)
        elif op == "lag": self.slow = ("lag", i)
        elif op == "link": await self.link()
        elif op == "unlink": await self.unlink()
        elif op == "next":
            self.moved.update(self.asked)
            async def wrap(conv): return False   # no wrap-up model or transcript sharing
            with mock.patch.object(r.team, "over_for_owner", wrap): await r.on_end()
            r.conv = f"c{i + 2}"
        elif op == "quiet": await self.quiet()
        elif op == "restart":
            # Only routines promise crash persistence. Check outstanding ordinary answers before retiring a room.
            if self.active or any(not t.done() for t in self.tasks) or any(not o.keep for o in r.owed) or r.mute or r.held or vars(r).get("ready"): return   # ready: speech waiting for the floor
            self.unsent.update({m["words"]: (op, i) for m in v.untold if m["heard"] == "said"})
            if r.pending: await self.turn()
            await self.unlink()
            await close_rooms([], {"Ana": r})
            if r.owing: r.owing.cancel()
            self.host()
            await self.link()

    async def run(self, actions):
        try:
            await self.link()
            prev = 0
            for tick, op, i in actions:
                await asyncio.sleep((tick - prev) / 10)
                prev = tick
                self.collect()
                await self.event(op, i)
            await self.quiet()
            await self.idle(1800)
            self.collect()
            return self.trace
        finally: await close_rooms(self.tasks, self.rooms)


def run_once(actions):
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        runner = asyncio.Runner(loop_factory=Clock)
        loop = runner.get_loop()
        now = lambda: 1700000000 + loop.time()
        class Date(datetime.datetime):
            @classmethod
            def now(cls, tz=None): return cls.fromtimestamp(now(), tz)
        owed = listener.Owed   # dataclasses captured the real time.time at import
        stack.enter_context(mock.patch.multiple(time, time=now, monotonic=loop.time))
        stack.enter_context(mock.patch.object(datetime, "datetime", Date))
        stack.enter_context(mock.patch.multiple(listener, OWED=os.path.join(tmp, "owed.json"), TURN=os.path.join(tmp, "turn"),
                            Owed=lambda *a, **kw: owed(*a, t=now(), **kw), names_now=lambda: {"ana": "Ana", "ben": "Ben"},
                            owner=lambda: "Ana", owner_voice=lambda: "Ana", people=lambda path=None: [], room_rules=lambda: (), save_workers=lambda: None, WAIT_S=.5))
        for obj, attr, val in [(listener.wizard, "device", lambda: {}), (listener.mutes, "save", lambda m: None),
                               (listener.mutes, "clear", lambda: None), (listener.telemetry, "quietly", lambda *a, **kw: None),
                               (listener.voicepick, "chosen", lambda: ({}, None, None)), (listener.Session, "signin_note", lambda s: None)]:
            stack.enter_context(mock.patch.object(obj, attr, val))
        stack.enter_context(mock.patch("builtins.print", lambda *a, **kw: None))
        async def run():
            w = World(tmp)
            with mock.patch.object(asyncio, "to_thread", w.thread): return await w.run(actions)
        with runner: return runner.run(run())


def replay(actions):
    # Keep each known collision as a failing raw replay. Omit only its particular
    # external event and replay the rest, with every assertion still enabled.
    while True:
        try: return run_once(actions)
        except Collision as e:
            rest = [a for a in actions if a[1:] != e.event]
            if len(rest) == len(actions): raise
            actions = rest


def regression(reason, rule, *steps):
    @unittest.expectedFailure
    def test(self):
        try: run_once(steps)
        except Exception as exc:
            if isinstance(exc, Collision) and exc.rule == rule: raise
            traceback.print_exc()   # something else broke: shown, and an unexpected success, never a green xfail
    test.__doc__ = reason
    return test


class RandomOrder(unittest.TestCase):
    """The expected failures are faults in today's code. Fix one and its test says "unexpected success": take its mark off, and
    its Collision out of World."""
    test_woken_while_it_writes = regression("Woken while the rest of a muted answer is being written: it's held after the wake note went.",
        "wake before muted result", (0, "mute", 1), (20, "job", 3), (25, "wake", 4))
    test_friends_job_reports_in_a_later_conversation = regression("The room won't owe it, and their own Lotus isn't given it back.",
        "visit answer declined", (0, "friend", 0), (60, "next", 1), (80, "report", 2), (93, "cut", 3))
    test_sound_back_before_count = regression("The browser's sound resumes mid-reply: said again before its late count.",
        "sound back before count", (0, "lag", 0), (0, "routine", 1), (6, "count", 2))
    test_model_repeat_count = regression("The model says an owed answer itself: the older debt is paid before that one's late count.",
        "repeat lost receipt", (0, "lag", 2), (0, "routine", 3), (0, "reply", 4))
    test_pay_during_model_repeat = regression("The model says an owed answer again as it's being paid: held, it's owed once more.",
        "model reply requeued after pay", (0, "cut", 31), (23, "job", 33), (26, "cut", 35), (58, "reply", 37))
    test_visit_expires_before_count = regression("Giving the answer back discards the visitor's pending receipt.", "visit returned before count",
        (0, "lag", 22), (1, "friend", 24), (21, "next", 25))
    test_restart_before_relink = regression("Undelivered settlements disappear when the host restarts.", "restart before settlement",
        (0, "offline", 10), (1, "friend", 28), (50, "online", 31), (69, "unlink", 35), (148, "restart", 41))

    def test_orders(self):
        start = int(os.getenv("LOTUS_SEED", 0))
        for seed in range(start, start + int(os.getenv("LOTUS_SEEDS", 1 if "LOTUS_SEED" in os.environ else 24))):
            seq = events(seed)
            try: replay(seq)
            except Exception as exc:
                def same(trial, exc=exc):
                    try: replay(trial)
                    except Exception as e: return type(e) == type(exc) and getattr(e, "rule", str(e)) == getattr(exc, "rule", str(exc))
                    return False
                width = max(1, len(seq) // 2)
                while width:
                    i = 0
                    while i < len(seq):
                        trial = seq[:i] + seq[i + width:]
                        if same(trial): seq = trial
                        else: i += 1
                    width //= 2
                with self.assertRaises(type(exc)) as reduced: replay(seq)
                self.fail(f"seed {seed}, {reduced.exception}\n{seq}\nLOTUS_SEED={seed} {sys.executable} -m unittest discover -s tests -p test_random_order.py")

    def test_same_seed_same_ears(self):
        batch = [events(i) for i in range(3)]
        self.assertEqual([replay(s) for s in batch], [replay(s) for s in batch])
