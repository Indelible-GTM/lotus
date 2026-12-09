"""background.py: a task nobody keeps runs to its end, and its failure is logged without anyone's words.
scripts/lint.py: the files excused from that rule only get better."""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, contextlib, gc, io, os, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts")]
import background, lint


class Background(unittest.IsolatedAsyncioTestCase):
    async def test_kept_until_it_ends(self):
        done = []
        async def waits():   # on a future only it holds: without background's hold, the collector takes both
            f = asyncio.get_running_loop().create_future()
            try: await f
            finally: done.append(1)
        background.start(waits())
        await asyncio.sleep(0); gc.collect(); await asyncio.sleep(0)
        self.assertEqual((len(background.RUNNING), done), (1, []))
        t = next(iter(background.RUNNING)); t.cancel()
        await asyncio.gather(t, return_exceptions=True); await asyncio.sleep(0)
        self.assertEqual((background.RUNNING, done), (set(), [1]))

    async def test_failure_logged_without_words(self):
        async def job(): raise ValueError("Ana said the launch is off")
        loud, out = [], io.StringIO()
        asyncio.get_running_loop().set_exception_handler(lambda _, c: loud.append(c))
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            t = background.start(job()); await asyncio.wait([t]); await asyncio.sleep(0)
            del t; gc.collect()
        self.assertIn("ValueError at test_background.py:", out.getvalue())
        self.assertNotIn("Ana", out.getvalue()); self.assertEqual(loud, [])


class Excused(unittest.TestCase):
    def test_only_shrinks(self):
        self.assertEqual(lint.problems({"a.py": 2}, {"a.py": 2}), [])
        for found in ({"a.py": 3}, {"a.py": 1}, {}): self.assertEqual(len(lint.problems(found, {"a.py": 2})), 1, found)


if __name__ == "__main__": unittest.main()
