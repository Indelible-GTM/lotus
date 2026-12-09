"""Background tasks: started, kept until they end, and heard from if they fail."""
import asyncio, os, traceback

RUNNING = set()   # asyncio itself holds a task only weakly: one nobody keeps can be dropped midway


def start(coro):
    """Runs `coro` in the background and returns its task. For work nobody waits for."""
    t = asyncio.create_task(coro); RUNNING.add(t); t.add_done_callback(ended)
    return t


def ended(t):
    """A failure is logged by its kind and place only: an error's own text can hold what someone said."""
    RUNNING.discard(t)
    if t.cancelled() or not (e := t.exception()): return
    at = traceback.extract_tb(e.__traceback__)
    where = f" at {os.path.basename(at[-1].filename)}:{at[-1].lineno}" if at else ""
    print(f"         (a background task failed: {t.get_coro().__qualname__}, {type(e).__name__}{where})", flush=True)
