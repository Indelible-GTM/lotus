"""Lotus notices by itself that its person's connected apps changed in ChatGPT or Claude: an app added or removed, a second account
of one, a sign-in that ran out. The brain's tools are refreshed and the session is told, once they work (Dec 8).

Both halves are needed. Without the refresh the tools stay as they were when the program started. Without the note the model
repeats the call it made before: with a second Gmail linked, ChatGPT requires link_id on every Gmail tool, and GPT, told nothing,
said it had no access in 4 of 5 tries; with a note it got it right in 5 of 5.

AppWatch is the part both brains share. An app is {"name", "on", "accounts": {account id: how it's named}}, and a listing is {app key:
app}. on: Lotus may use it. One that's connected but not switched on is there so the person can be offered it; one that always stays
off (tools.stay_off) isn't there. Two are kept: apps_in, what the program's tools were built from (another one now: refresh
them), and apps_told, what the session knows (another one now: a note). The second is also kept beside the session's id, so a session
resumed after a restart is told what changed meanwhile.

It looks only while Lotus is in use: from a turn until IN_USE_S after it, every EVERY_S. Never in someone else's room: guest.Sealed
has its own send and brain_tools, and both ways in are there."""
import asyncio, contextlib, json, time, types
import background
from visits import flat

IN_USE_S = 600   # after the last turn it stops looking; the next turn looks again
EAGER_S = 20     # how often while someone who says they just connected something waits,
WAIT_S = 180     # and for how long, before they're told nothing new is there
NEWS_S = 300     # a change told this recently is what check_apps answers with: it's most likely the one they mean
AGAIN_S = 5      # an app missing from a listing is looked for again after this, before it counts as gone
QUIET_S = 15     # a program that has to restart waits until nobody has spoken for this long
TICK_S = 1

RULE = """

## When an app has several accounts

Your person can connect more than one account of an app, such as a work and a personal Gmail. Use the one they mean. If that isn't
clear, look in each when you're only reading, and ask which before anything is sent or changed: never guess for that. Name the
account in a worker's brief. If an app's tool says it needs a link_id, there are several accounts: its definition, or the latest
[automated] note about your apps, lists each with its link_id. Call it again with the right one, and don't say you have no access
before you have. Your apps can change during the day and you're told when they do. When someone says they've just connected, removed
or changed one, call check_apps."""


def in_words(app):
    if not app["on"]: return app["name"] + " (connected, but not switched on for you: offer to, and use_app does it once they say yes)"
    accounts = app["accounts"]
    if len(accounts) < 2: return app["name"] + "".join(f" ({a})" for a in accounts.values() if a)
    return f"{app['name']} ({len(accounts)} accounts: {'; '.join(a or i for i, a in accounts.items())})"


def have(apps): return ", ".join(in_words(a) for a in (apps or {}).values() if a["on"]) or "none"


def note(before, now):
    """What changed, for the model, or None."""
    if before == now: return None
    say = lambda what, apps: f" {what}: {', '.join(apps)}." if apps else ""
    return ("[automated] Your connected apps changed, and your tools with them." + say("Added", [in_words(a) for k, a in now.items() if k not in before])
            + say("Removed", [a["name"] for k, a in before.items() if k not in now])
            + say("Changed", [in_words(a) for k, a in now.items() if k in before and before[k] != a]) + f" You now have: {have(now)}."
            + " Go by this, and by the tools' definitions as they are now, over any call you made earlier and anything you said you couldn't reach.")


def gone(before, now): return {(k, i) for k, a in before.items() for i in a["accounts"] if i not in now.get(k, {"accounts": ()})["accounts"]}


def kept(path):
    """The listing in a session's .apps file, or None if it isn't one: a worker on a Mac can write there. Each name stays one line."""
    line = lambda s: " ".join(str(s).splitlines())
    try:
        with open(path) as f: return {k: {"name": line(a["name"]), "on": a["on"] is True, "accounts": {line(i): line(n) for i, n in a["accounts"].items()}}
                                      for k, a in json.load(f).items()}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError): return None


class AppWatch:
    """Mixed in before listener.Session. A brain supplies apps_look() -> (a listing, what apps_take needs), or None when it couldn't
    tell; apps_take(raw): the workers' allowlist and its own tools refreshed, between turns; and apps_record(), what the last listing
    saved. It calls apps_begin from start."""
    EVERY_S, RESTARTS = 120, False   # RESTARTS: apps_take restarts its program, so it waits for a quiet moment
    apps_in = apps_told = apps_note = apps_task = None
    apps_sent = apps_looked = apps_took = apps_news = 0.0   # apps_took: how long the last look was; apps_news: when a change was last told
    apps_wait, apps_owed, apps_to = 0.0, False, None   # until when someone waits for a change, whether they're told there was none, and the teammate's room they're in

    def apps_begin(self, now, resumed):
        self.apps_in = self.apps_told = now
        if resumed:
            if (told := kept(self.sidfile + ".apps")) is not None: self.apps_told = told
            if not gone(self.apps_told, now): self.apps_note = note(self.apps_told, now)   # something missing may be a listing that failed: the first look says
        old = getattr(self.speak, "session", None)
        if isinstance(old, AppWatch) and old is not self and (old.apps_owed or time.time() < old.apps_wait): background.start(self.apps_follow(old))

    async def apps_follow(self, old):
        """Someone was waiting when the session was replaced (compacted, or died): they're still answered."""
        end = time.time() + 60
        while self.speak.session is not self:
            if time.time() > end: return
            await asyncio.sleep(TICK_S)
        for k in ("apps_sent", "apps_wait", "apps_owed", "apps_to", "apps_news"): setattr(self, k, getattr(old, k))
        self.apps_run()

    def apps_keep(self):
        if self.apps_told is None: return   # this brain's workers aren't on its account: nothing is watched
        with contextlib.suppress(OSError), open(self.sidfile + ".apps", "w") as f: json.dump(self.apps_told, f)

    def check_apps(self):
        async def check(args):
            if time.time() - self.apps_news < NEWS_S:
                self.apps_news = 0.0
                text = f"They changed a moment ago, and this is how they are now: {have(self.apps_told)}. If what they mean is there, go on with it. If it isn't, call check_apps again."
            else:
                self.apps_soon(WAIT_S, owed=True)
                text = f"Looking now. Until then you have: {have(self.apps_told)}. Say in a few words that you're checking. You're told as soon as something changed, or that nothing did."
            return {"content": [{"type": "text", "text": text}]}
        return types.SimpleNamespace(name="check_apps", handler=check, input_schema={"type": "object", "properties": {}}, description=
                                     "Someone says they just connected, removed or changed one of their apps, or an account of one, in ChatGPT or Claude: looks for it now.")

    async def send(self, text):
        said, self.apps_note, self.apps_sent = self.apps_note, None, time.time()
        if said: self.apps_told, self.apps_news = self.apps_in, time.time()
        self.apps_run()
        await super().send(f"{said}\n{text}" if said else text)
        if said or not self.apps_looked: self.apps_keep()

    def apps_run(self):
        if self.apps_sent and self.apps_in is not None and (self.apps_task is None or self.apps_task.done()): self.apps_task = background.start(self.apps_watch())

    def apps_soon(self, wait, owed=False):
        """Look now, and tell Lotus at once if something changed: someone is waiting."""
        if owed or not self.apps_owed: self.apps_to = self.to
        self.apps_wait, self.apps_owed, self.apps_looked = max(self.apps_wait, time.time() + wait), owed or self.apps_owed, min(self.apps_looked, 1.0)
        self.apps_run()

    def apps_mine(self): return not self.dead and not self.closing and getattr(self.speak, "session", self) is self

    async def apps_tell(self, said):
        """To whoever waits, where they asked."""
        room, self.apps_to, self.apps_wait, self.apps_owed = self.apps_to, None, 0.0, False
        if room and room.open: self.speak.team.report(room, said); await self.speak.flush()
        else: await self.tell(said)

    async def apps_watch(self):
        while self.apps_mine():
            now = time.time()
            if self.apps_owed and now >= self.apps_wait:
                await self.apps_tell("[automated] Nothing new showed up among the connected apps. Tell whoever is waiting, in a sentence: it can take a few "
                                     "minutes, and the app has to say it's connected in ChatGPT's or Claude's own settings.")
            if now >= max(self.apps_sent + IN_USE_S, self.apps_wait): return
            if self.idle_turn and now - self.apps_looked >= (min(max(EAGER_S, 3 * self.apps_took), self.EVERY_S) if now < self.apps_wait else self.EVERY_S):
                self.apps_looked = now
                try: await self.apps_check()
                except Exception as e:
                    print(f"         (couldn't check the connected apps: {type(e).__name__})")
                    if self.dead and (self.apps_owed or now < self.apps_wait):   # nobody has to speak first for the next session to open
                        await self.apps_tell("[automated] Your session was opened again while your connected apps were refreshed. Someone is waiting: "
                                             "do what they asked if you can now, else call check_apps.")
            await asyncio.sleep(TICK_S)

    async def apps_check(self):
        t, at = time.time(), (self.apps_record() or {}).get("at")
        seen = await self.apps_look(); self.apps_took = time.time() - t
        if seen and (missing := gone(self.apps_in, seen[0])):
            await asyncio.sleep(AGAIN_S); seen = await self.apps_look()
            if seen and gone(self.apps_in, seen[0]) - missing: return   # something else is missing now: neither listing is whole
        if not seen or not self.apps_mine(): return
        now, raw = seen
        if now != self.apps_in and not await self.apps_settle(now, raw, at): return
        if not (said := note(self.apps_told, now)): self.apps_note = None; return   # back as it was before it was told
        if self.apps_owed or time.time() < self.apps_wait:
            self.apps_note, self.apps_told, self.apps_news = None, now, time.time()
            await self.apps_tell(said + " Someone is waiting for this: do what they asked now, or tell them it's there."); self.apps_keep()
        else: self.apps_note = said + " This is for you: not a reason to speak."

    async def apps_settle(self, now, raw, at):
        """apps_take, between turns and with the room's lines held. False if the session was replaced first (the next one looks itself),
        or the apps were listed by someone else meanwhile (connect_app, the account page): this listing may be the older one."""
        r = self.speak
        while self.apps_mine():
            quiet = not self.RESTARTS or time.time() < self.apps_wait or time.time() - max(self.last, r.heard_t.get("end") or 0) >= QUIET_S
            free = lambda: self.idle_turn and not self.compacting and not r.swapping and self.apps_mine()
            if quiet and free():
                async with r.lock:
                    if (self.apps_record() or {}).get("at") != at: self.apps_looked = 0.0; return False
                    if free():   # still: a turn may have had the lock first
                        try: await self.apps_take(raw)
                        except Exception:   # it may have no tools, or no program, now: the next line opens the day's session again
                            self.closing = self.dead = True; await self.client.disconnect(); raise
                        self.apps_in = now
                        print("         (the connected apps changed)"); self.event("apps_changed", apps={a["name"]: len(a["accounts"]) for a in now.values()})
                        return True
            await asyncio.sleep(TICK_S)
        return False
