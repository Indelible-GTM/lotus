"""Exercise the suite runner with small test files in a scratch checkout."""
import os, shutil, signal, subprocess, sys, tempfile, time, unittest
from contextlib import suppress
from pathlib import Path
from textwrap import dedent, indent

RUNNER = Path(__file__).with_name("run.py")
PREAMBLE = """\
import os, subprocess, sys, tempfile, threading, unittest
from pathlib import Path

def mark(name, pid):
    path = Path(name + '.pid')
    path.with_suffix('.new').write_text(str(pid))
    path.with_suffix('.new').replace(path)

class Example(unittest.TestCase):
    def test_example(self):
        self.assertEqual(os.environ['TMPDIR'], os.environ['TEMP'])
        self.assertEqual(os.environ['TMPDIR'], os.environ['TMP'])
        folder = Path(tempfile.mkdtemp())
"""


def alive(pid):
    try:
        os.kill(pid, 0)
        if sys.platform == "linux":
            # A zombie may stay in /proc until the grandchild's new parent reaps it.
            return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] not in {"Z", "X"}
        return True
    except (ProcessLookupError, FileNotFoundError):
        return False


class TestRun(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="tr")))
        self.tmp = self.root / "tmp"
        self.tests = self.root / "tests"
        self.tmp.mkdir()
        self.tests.mkdir()
        shutil.copyfile(RUNNER, self.tests / "run.py")

    def example(self, name, body=""):
        self.tests.joinpath(f"test_{name}.py").write_text(
            PREAMBLE + f"        mark({name!r}, os.getpid())\n" + indent(dedent(body), "        "))

    def start(self, jobs=1, ignore=()):
        def signals():   # whatever this run itself was started with
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT): signal.signal(sig, signal.SIG_IGN if sig in ignore else signal.SIG_DFL)

        env = dict(os.environ, TMPDIR=str(self.tmp), TEMP=str(self.tmp), TMP=str(self.tmp))
        env.pop("LOTUSID_TEST_PG", None)
        runner = subprocess.Popen([sys.executable, "tests/run.py", "-j", str(jobs)], cwd=self.root,
                                  env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, preexec_fn=signals)
        self.checked = False

        def stop():
            if not self.checked:
                runner.kill()
                for path in self.root.glob("*.pid"):
                    with suppress(ProcessLookupError): os.kill(int(path.read_text()), signal.SIGKILL)
                runner.wait(timeout=5)
            runner.stdout.close()

        self.addCleanup(stop)
        return runner

    def until(self, condition):
        deadline = time.monotonic() + 30
        while not condition():
            if time.monotonic() >= deadline: self.fail("timed out waiting for " + condition.__name__)
            time.sleep(0.01)

    def started(self, *names):
        def files_started(): return all(self.root.joinpath(f"{name}.pid").exists() for name in names)

        self.until(files_started)

    def finished(self, runner, code, *names):
        output, _ = runner.communicate(timeout=30)
        self.assertEqual(runner.returncode, code, output)
        self.assertEqual(list(self.tmp.iterdir()), [])
        pids = [int(self.root.joinpath(f"{name}.pid").read_text()) for name in names]

        def processes_exited(): return not any(alive(pid) for pid in pids)

        self.until(processes_exited)
        self.checked = True
        return output

    def test_pass(self):
        self.example("first", """
            path = Path(os.environ['TMPDIR'])
            self.assertEqual(path.parent.parent.resolve(), (Path.cwd() / 'tmp').resolve())
            self.assertEqual(path, folder.parent)
            Path('previous').write_text(str(path))
        """)
        self.example("next", """
            previous = Path(Path('previous').read_text())
            self.assertEqual(folder.parent.parent, previous.parent)
            self.assertFalse(previous.exists())
        """)
        self.assertIn("OK (skipped=0)", self.finished(self.start(), 0, "first", "next"))

    def test_fail(self):
        self.example("fail", "self.fail('example failure')\n")
        self.assertIn("example failure", self.finished(self.start(), 1, "fail"))

    def test_read_only(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep").touch()
        self.example("readonly", """
            nested = folder / 'nested'
            nested.mkdir()
            (nested / 'file').touch()
            (nested / 'link').symlink_to(Path('outside').resolve())
            nested.chmod(0o500)
            folder.chmod(0)
        """)
        self.finished(self.start(), 0, "readonly")
        self.assertTrue((outside / "keep").is_file())

    def test_grandchild(self):
        self.example("grandchild", """
            child = subprocess.Popen([sys.executable, '-c', 'import threading; threading.Event().wait(120)'])
            mark('child', child.pid)
        """)
        self.assertIn("OK (skipped=0)", self.finished(self.start(), 0, "grandchild", "child"))

    def interrupted(self, sig):
        for name in ("hang", "hang_again"):
            self.example(name, "threading.Event().wait(120)\n")
        self.example("queued")
        runner = self.start(jobs=2)
        self.started("hang", "hang_again")
        runner.send_signal(sig)
        self.finished(runner, 128 + sig, "hang", "hang_again")
        self.assertFalse(self.root.joinpath("queued.pid").exists())

    def test_sigint(self): self.interrupted(signal.SIGINT)

    def test_sigterm(self): self.interrupted(signal.SIGTERM)

    def test_sighup(self): self.interrupted(signal.SIGHUP)

    def test_sigquit(self): self.interrupted(signal.SIGQUIT)

    def test_nohup(self):
        self.example("wait", "while not Path('go').exists(): threading.Event().wait(0.01)\n")
        runner = self.start(ignore=(signal.SIGHUP,))
        self.started("wait")
        runner.send_signal(signal.SIGHUP)
        self.root.joinpath("go").touch()
        self.assertIn("OK (skipped=0)", self.finished(runner, 0, "wait"))
