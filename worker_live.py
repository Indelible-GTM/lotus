"""A worker while it runs, as the brain reaches it: messages that get to it mid-task, and its last few steps in plain
words (docs/managed.md, "Messages to a running worker, and checking on one").

listener.FollowUps makes one Live per run and hands it to the program's runner (claude_worker.run, codex_worker.run).
The runner gives it a way in (open), says which messages the program has taken (took) and what it's doing (step), and
takes the way in back once the program is finishing (close, which is also how a program that can't be reached begins). A message is in `waiting` until the program itself says it
took it. Whatever is still there when the worker has reported (left) goes to it as a follow-up, so a message that lands
as it finishes is neither lost nor done twice.

Steps are redacted as summaries are (keys.redact), before they're cut short: half a key wouldn't match. Standard library
only, like the runners."""
import asyncio, collections, contextlib, time, uuid
import keys

STEPS = 5         # the last few are enough to say how it's going, and all of it stays in the brain's context
STEP_CHARS = 160
OPEN_S = 10       # a message sent right after delegate waits this long at most for the program to be up


def ago(s):
    if s < 90:
        return f"{s:.0f} s"
    minutes = round(s / 60)
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h" + (f" {minutes} min" if minutes else "")


class Live:
    def __init__(self, desc):
        self.desc, self.at, self.steps = desc, time.time(), collections.deque(maxlen=STEPS)
        self.waiting = {}         # message id: text, until the program has taken it
        self.held = set()         # ids a finished turn was already kept open for
        self.write = None         # async (id, text) -> True when the program has it or will read it at its next step
        self.up = asyncio.Event() # open or close has been called: until then the program is still starting
        self.stopped = False      # stop_worker: nothing more goes to it

    # the brain's side

    async def message(self, text):
        """A message for this worker. True: it reads it while it works, at its next step. False: once it has reported."""
        i = str(uuid.uuid4()); self.waiting[i] = text
        with contextlib.suppress(asyncio.TimeoutError): await asyncio.wait_for(self.up.wait(), OPEN_S)
        return bool(self.write and i in self.waiting and await self.write(i, text))

    def stop(self):
        self.stopped = True
        self.close(); self.waiting.clear()

    def left(self):
        """The messages the program never took."""
        texts = list(self.waiting.values()); self.waiting.clear()
        return texts

    def status(self):
        """How it's going: how long it has run and its last steps, oldest first."""
        now = time.time()
        steps = "; ".join(f"{ago(now - t)} ago, {s}" for t, s in self.steps)
        return (f"running for {ago(now - self.at)}. " + (f"Its last steps: {steps}." if steps else "No steps yet.")
                + (f" {len(self.waiting)} message(s) it hasn't read yet." if self.waiting else ""))

    # the runner's side

    def open(self, write):
        """The program can be reached from now on, by write(id, text)."""
        if not self.stopped: self.write = write; self.up.set()

    def close(self): self.write = None; self.up.set()

    def took(self, i): return self.waiting.pop(i, None) is not None

    def finished_turn(self):
        """The program ended a turn: True to let it go. A message it hasn't taken yet starts its next turn, so it's kept
        open for that one, once per message (a program that never takes it mustn't be waited on for ever)."""
        new = set(self.waiting) - self.held
        self.held |= new
        return not new

    def step(self, text, store=None):
        text = " ".join(keys.redact(str(text or ""), store).split())
        if text: self.steps.append((time.time(), text if len(text) <= STEP_CHARS else text[:STEP_CHARS - 1] + "…"))
