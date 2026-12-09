"""Lotus tells someone new in the room that it is listening, and how to stop it. The words are fixed and no model is asked.

hear() has every line Room.on_line would act on: none while Lotus is muted or off the record, nor its own voice. The first
voice in a visit that is surely nobody Lotus knows (new) has it said at the next pause. Once a visit (speaker.Guests keeps guests'
voices until GUEST_VISIT_S passes with none heard), not once a conversation: one ends at 2 minutes of quiet, and people who sat
through it were told again (7 of 28 times within 10 minutes of the last, on one hosted Lotus, Dec 3-8). Nor once a guest label: labels
can split one person in two. It counts once it was heard. Talked over, not played, or never a pause: it's on
the room page, and tried again when they next speak, AGAIN_S later at the soonest.
Someone who arrives long after it was said didn't hear it, so a voice first heard since then has it said again, but only LATER_S
on: a split label then costs one more sentence in that time, not one each.
In a room whose person shares with a team (Team.sharing) the words say so too (TEAM_WORDS), since nothing said with someone else there is
shared before they were told (Team.share_work). There a model also reads along (look), LOOK_S apart and only after a voice that isn't a
member's: the voices miss someone who says little, or is on a phone.
Calls have their own message (lotusid/calls.py), so never on one.

What it doesn't do: their first words are already heard, being told isn't agreeing, and a room where nobody has a voiceprint
has no known voice to tell a new one from, so it's never said there."""
import asyncio, datetime, json, os, time
import speaker, visits

# Never "Lotus, off the record" in its own voice: heard back as a line of its own, that went off the record (listener.HOW). Nor its
# name in a short sentence: a page that cancels echo takes a line under listener.AEC_WORDS for someone's, and its name wakes it.
WORDS = "Hi, I'm Lotus, and I'm listening and taking notes. Say my name, then off the record, and I'll stop."
TEAM_WORDS = "Hi, I'm Lotus, and I'm listening and taking notes. The team here can see the parts about work. Say my name, then off the record, and I'll stop."
LOOK_S = 30
# Measured with tests/e2e/notice_replay.py, which has the numbers: a third line made it 30 s later and hardly less often wrong.
LINES, FAR = 2, 0.35      # a voice is new with this many lines of GUEST_MIN_S or more, if it's less than this like everyone known
LATER_S = 30 * 60
AGAIN_S = 60


class Notice:
    """One room's. Lives on the Room's event loop. `first`: when each guest voice of this conversation was first heard, by the voice
    and not its label, which changes when Lotus learns a name. Who was told (told, first) is the visit's; the rest is the conversation's."""
    def __init__(self, room):
        self.room, self.conv, self.busy, self.shown, self.looking, self.words = room, None, False, False, False, WORDS
        self.visit, self.told, self.first = None, None, {}   # the rest is each conversation's: hear sets it at its first line

    def hear(self, ln):
        moved = ln["conv"] != self.conv
        if moved: self.conv, self.again, self.noted, self.miss = ln["conv"], 0.0, False, None
        if (visit := getattr(self.room.guests, "visit", None)) != self.visit: self.visit, self.told, self.first = visit, None, {}
        if moved: self.team_told = self.sure = self.fresh = False; self.looked = time.time()
        if self.shown and (moved or self.on_call()): self.unshow()
        if self.room.team and self.room.team.sharing(): self.with_team(ln)
        if speaker.voice_key(ln) or not (label := ln.get("guest")): return
        spk, g = getattr(self.room, "spk", None), self.room.guests
        if not spk or not g or not g.lock.acquire(blocking=False): return   # (a guest's voice is being saved: their next line will do)
        try: v = next((v for v in g.voices if v["label"] == label and not v["partner"] and v["sum"] is not None), None); new = v and self.new(v, spk, g)
        finally: g.lock.release()
        if v is None: return
        now = time.time(); first = self.first.setdefault(id(v), now)
        if not new or self.busy or now < self.again or self.on_call(): return
        if self.told and (first <= self.told or now - self.told < LATER_S): return
        self.busy = True; self.room.later(self.say, self.conv)

    def with_team(self, ln):
        if self.team_told or self.on_call(): return
        if self.sure:   # someone is here who must be told: at each line, until it was heard
            if not self.busy and time.time() >= self.again: self.busy = True; self.room.later(self.say, self.conv)
        elif ln.get("pid") not in self.room.team.sharing():
            self.fresh = True
            if not self.looking: self.looking = True; self.room.later(self.look, self.conv)

    async def look(self, conv):
        try:
            while self.fresh and conv == self.conv:
                await asyncio.sleep(max(self.looked + LOOK_S - time.time(), 0))
                if not self.ok(conv) or self.team_told: return
                self.looked, self.fresh = time.time(), False
                if await self.room.team.someone_else(conv) and self.ok(conv):
                    self.sure = True
                    if not self.busy and not self.team_told: self.busy = True; await self.say(conv)
                    return
        finally: self.looking = False

    def on_call(self): return bool(self.room.calls.live() or (self.room.mute or {}).get("call"))

    def ok(self, conv): return conv == self.conv and not self.on_call() and not self.room.mute_level()

    @staticmethod
    def new(v, spk, g):
        """Whether a guest voice is surely nobody Lotus has a voiceprint of: a known person's missed line can start one too,
        and is theirs once someone says so (Guests.name)."""
        if v["label"] in g.partners or v["lines"] < LINES or not spk.have: return False
        c = g.centroid(v)
        return max(g.score(c, {m: spk.cent[m][p] for m in spk.cent}) for p in spk.have) < FAR

    async def say(self, conv):
        """Said at the next pause, begun at most twice (as Room.say_soon does), for listener.CONFIRM_S. Nothing is awaited between the last
        look at whether it may be (ok) and its start, and it stops if that changes while it's said."""
        import listener
        if not self.miss: self.words = TEAM_WORDS if self.room.team and self.room.team.sharing() else WORDS   # (what was late is what was said then)
        r, end, how, begun = self.room, time.time() + listener.CONFIRM_S, "said" if self.late() else "held", 0
        try:
            while self.ok(conv) and how != "said" and begun < 2 and time.time() < end:
                if not r.connected(): how = "gone"; break
                if r.say_lock.locked() or r.speaking or r.transcribing or time.time() - r.voice_at < listener.PAUSE_S: await asyncio.sleep(0.05); continue
                how = await self.once(conv); begun += how != "held"
                if how not in ("said", "held"): await asyncio.sleep(1); how = "said" if self.late() else how
            if how == "said":
                if conv == self.conv: self.told, self.team_told = time.time(), self.words == TEAM_WORDS
                r.event("say", text=self.words, by="code", conv=conv); r.spoke(self.words, by=visits.CODE, **({"conv": conv, "at": time.time()} if self.words == TEAM_WORDS else {}))   # what counts as told comes after its end (share_work); the Room may not have begun the conversation yet
                if not r.team: r.seen = [*r.seen, (None, f"{visits.stamp()} Lotus: {self.words}")]
                if self.shown: self.unshow()
                self.record("said", conv)
            elif self.ok(conv): self.again = time.time() + AGAIN_S; self.show(conv)
        finally: self.busy = False

    async def once(self, conv):
        import listener
        r, parts = self.room, listener.Parts()
        parts.put(r.mouth.make(self.words, parts)); parts.put(None)   # one piece: if the voice fails, it's none of it, not the half that says how to stop
        async def go(): return "held" if r.say_lock.locked() or not self.ok(conv) else await r.speak(parts, ready=True, gate=False)   # a reply, or a call, began first
        t = asyncio.ensure_future(go())
        while not t.done():
            await asyncio.wait([t], timeout=0.1)
            if not t.done() and r.speaking and r.parts is parts and not self.ok(conv): parts.cut = True; r.mouth.stop.set()
        if (how := t.result()) in ("said", "stopped"):   # what it may hear back (Room.echo)
            r.voiced.append((time.time(), self.words if how == "said" else self.words[:round(listener.CHARS_S * r.cut_after)]))
        if how != "said": parts.cut = True
        self.miss = parts.miss if how == "unheard" else None
        return how

    def late(self):
        """Not played, it seemed, but it was: the page's counts came late (board.Speaker.late)."""
        if not (self.miss and self.miss.late()): return False
        self.miss = None; self.room.voiced.append((time.time(), self.words)); return True

    def unshow(self): self.shown = False; self.room.show_owed()

    def show(self, conv):
        import listener
        self.shown = True; b = self.room.board()
        self.room.page({"type": "owed", "to": "", "text": self.words, "until": time.time() + listener.OWED_PAGE_S})
        if not self.noted: self.noted = True; self.record("shown" if b is not None and b.has_page() else "not said", conv)

    def record(self, how, conv):
        """That it was said, when, and in which conversation: no one's words, nor whose voice it was. With the day's events, which are backed up."""
        import listener
        print(f"         (someone new is here: told that Lotus is listening: {how})")
        with open(os.path.join(self.room.logs, f"listener-{listener.day():%Y%m%d}.jsonl"), "a") as f:
            f.write(json.dumps({"conv": conv, "at": datetime.datetime.now().isoformat(timespec="seconds"), "kind": "notice", "how": how}) + "\n")


def hear(room, ln):
    """Room.on_line, for each line it has let through. Whatever goes wrong here, the line goes on: voiceprints can be swapped as it looks."""
    try: vars(room).setdefault("notice", Notice(room)).hear(ln)
    except Exception as e: print(f"         (notice: {type(e).__name__}: {str(e)[:120]})")
