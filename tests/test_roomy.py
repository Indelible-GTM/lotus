"""roomy.py and roomy.sh: workers' programs get part of the memory, and a crawling one is ended. No cgroups needed."""
import _env  # noqa: F401
import os, signal, stat, subprocess, sys, tempfile, unittest

import roomy


class Roomy(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.d = t.name

    def write(self, name, text):
        p = os.path.join(self.d, name); os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f: f.write(text)
        return p

    def read(self, name):
        with open(os.path.join(self.d, name)) as f: return f.read()

    def test_lotus_keeps_its_share_and_workers_always_get_some(self):
        self.assertEqual(roomy.limit_mb(1971, {}), 471)          # a person's 2 GB machine
        self.assertEqual(roomy.limit_mb(3919, {}), 1764)         # the office's 4 GB
        self.assertEqual(roomy.limit_mb(1000, {}), roomy.LEAST_MB)
        self.assertEqual(roomy.limit_mb(1971, {"LOTUS_JOBS_MB": "900"}), 900)
        for bad in ("", "0", "lots", "-5"): self.assertEqual(roomy.limit_mb(1971, {"LOTUS_JOBS_MB": bad}), 471)

    def test_the_group_v1_and_v2(self):
        for root, name in (("one", "memory.limit_in_bytes"), ("two", "memory.max")):
            self.write(f"{root}/cgroup.procs", "")
            roots = ((os.path.join(self.d, "none"), "x"), (os.path.join(self.d, root), name))
            for mb in (471, 600):                                # again, after a restart
                old = os.umask(0o007)   # cloud/start.sh's: the worker's user must still get into the folder
                try: g = roomy.setup(mb, roots=roots)
                finally: os.umask(old)
                self.assertEqual(stat.S_IMODE(os.stat(g).st_mode), 0o755)
                self.assertEqual(g, os.path.join(self.d, root, "lotus-jobs"))
                self.assertEqual(self.read(f"{root}/lotus-jobs/{name}"), str(mb << 20))
        self.assertEqual(self.read("two/cgroup.subtree_control"), "+memory")
        self.assertFalse(os.path.exists(os.path.join(self.d, "one/cgroup.subtree_control")))
        with self.assertRaises(OSError): roomy.setup(471, roots=((os.path.join(self.d, "none"), "x"),))

    def test_a_worker_starts_in_the_group_only_where_there_is_one(self):
        self.assertEqual(roomy.job(["codex", "exec"], {}), ["codex", "exec"])
        self.assertEqual(roomy.job(["codex", "exec"], {"LOTUS_JOBS": "/g"}), [roomy.JOB, "--", "codex", "exec"])
        self.assertTrue(os.stat(roomy.JOB).st_mode & stat.S_IXUSR)

    def test_the_small_computer_is_said_only_where_there_is_a_limit(self):
        code = "import _env, listener, team, roomy; print(roomy.FOR_LOTUS in listener.system_prompt(), roomy.FOR_WORKERS in team.WORKER_PROMPT, roomy.FOR_WORKERS in listener.AGENTS['worker'].prompt)"
        for jobs, said in (("/g", "True True True"), ("", "False False False")):
            r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=os.path.dirname(os.path.abspath(__file__)),
                               env={**{k: v for k, v in os.environ.items() if not k.startswith(("LOTUS_", "JARVIS_"))}, "LOTUS_JOBS": jobs, "PYTHONPATH": os.path.dirname(roomy.JOB)}, timeout=120)
            self.assertEqual(r.stdout.strip().splitlines()[-1:], [said], r.stderr[-500:])

    def run_it(self, *argv):
        return subprocess.run([roomy.JOB, *argv], capture_output=True, text=True, env={**os.environ, "LOTUS_JOBS": self.d}, timeout=20)

    def test_the_wrapper_passes_everything_through(self):
        self.write("memory.events", "oom 3\noom_kill 3\n")
        r = self.run_it("""echo "it's  fine"; echo bad >&2; exit 7""")
        self.assertEqual((r.stdout, r.stderr, r.returncode), ("it's  fine\n", "bad\n", 7))
        r = self.run_it("--", "printf", "%s|", "a b", "$HOME")
        self.assertEqual((r.stdout, r.returncode), ("a b|$HOME|", 0))
        self.assertTrue(self.read("cgroup.procs").strip().isdigit())

    def test_a_command_stopped_for_memory_says_why(self):
        up = f"printf 'oom_kill 4\\n' > {self.d}/memory.events; "
        for command, says in ((up + "exit 137", True), (up + "exit 0", False), ("exit 137", False)):
            self.write("memory.events", "oom_kill 3\n")
            r = self.run_it(command)
            self.assertEqual("more memory than Lotus's computer can give" in r.stderr, says, command)

    def test_the_biggest_jobs_whole_command_is_ended_and_not_the_worker(self):
        ps = {1: (0, "claude", 900), 2: (1, "roomy.sh", 3), 3: (2, "bash", 3), 4: (3, "chromium", 90), 5: (4, "chromium", 300),
              6: (1, "roomy.sh", 3), 7: (6, "bash", 3), 8: (7, "python3", 200), 9: (99, "codex", 100), 10: (9, "bash", 2)}
        self.assertEqual(sorted(roomy.command_of(ps)), [3, 4, 5])
        self.assertEqual(roomy.command_of({1: (0, "claude", 900)}), [])
        self.assertEqual(sorted(roomy.command_of({9: (99, "codex", 100), 10: (9, "bash", 2), 11: (10, "ffmpeg", 400)})), [10, 11])

    def test_a_browser_counts_whole(self):
        ps = {1: (50, "claude", 250), 2: (1, "roomy.sh", 3), 3: (2, "python3", 260), 4: (1, "roomy.sh", 3), 5: (4, "chromium", 150),
              6: (5, "chromium", 150), 7: (5, "chromium", 150)}
        self.assertEqual(sorted(roomy.command_of(ps)), [5, 6, 7])

    def test_a_heavy_node_job_is_ended_and_not_a_worker_that_runs_as_node(self):
        ps = {1: (50, "node", 900), 2: (1, "roomy.sh", 3), 3: (2, "node", 300), 4: (1, "roomy.sh", 3), 5: (4, "python3", 20)}
        self.assertEqual(roomy.command_of(ps), [3])
        self.assertEqual(roomy.command_of({7: (1, "node", 300)}), [7])      # left behind by a command that ended

    def test_lotuss_own_hooks_are_no_job(self):
        self.write("cgroup.procs", "")
        r = self.run_it(roomy.hook(["printf", "%s|", "a b", "$HOME"]))
        self.assertEqual((r.stdout, self.read("cgroup.procs")), ("a b|$HOME|", ""))
        self.run_it("true"); self.assertTrue(self.read("cgroup.procs").strip())
        import claude_brain, claude_worker, json
        for st in (claude_worker.settings(None), json.loads((c := claude_brain.command(reads=True))[c.index("--settings") + 1])):
            for h in (h for kind in st["hooks"].values() for m in kind for h in m["hooks"]):
                self.assertTrue(h["command"].startswith("env LOTUS_HOOK=1 "), h["command"])

    def test_the_brains_quick_commands_get_the_limit(self):
        import brain_shell
        self.assertEqual(brain_shell.bare_env({"LOTUS_JOBS": "/g", "SECRET": "x"}), {"LOTUS_JOBS": "/g"})

    def test_a_worker_for_a_strangers_room_gets_the_limit(self):
        import keys
        self.write("cgroup.procs", "")
        env = keys.bare(self.d, "/usr/bin/true", base={"LOTUS_JOBS": self.d, "SECRET": "x"})
        self.assertNotIn("SECRET", env)
        subprocess.run([roomy.JOB, "--", "true"], env=env, check=True)
        self.assertTrue(self.read("cgroup.procs").strip())

    def watching(self, rates):
        """Who watch() kills when the group reads `rates` MB/s again, one look each."""
        page = os.sysconf("SC_PAGE_SIZE"); total, left, killed = 0, list(rates), []
        stats = lambda: self.write("memory.stat", f"cache 1\nworkingset_refault_file {int(total * 2**20 / page)}\n")
        def sleep(s):
            nonlocal total
            total += left.pop(0) * s; stats()
        stats(); stopped = os.path.join(self.d, "stopped")
        before, roomy.programs = roomy.programs, lambda g: {1: (0, "claude", 900), 2: (1, "bash", 3), 3: (2, "ffmpeg", 200)}
        try: roomy.watch(self.d, stopped, sleep, lambda p, s: killed.append((p, s)), len(rates))
        finally: roomy.programs = before
        return killed, os.path.exists(stopped)

    def test_only_a_job_that_keeps_crawling_is_ended(self):
        self.assertEqual(self.watching([130] * 4), ([(2, signal.SIGKILL), (3, signal.SIGKILL)], True))
        os.remove(os.path.join(self.d, "stopped"))
        for fine in ([20] * 12, [130, 130, 130, 5] * 3, [130] * 3): self.assertEqual(self.watching(fine), ([], False), fine)


if __name__ == "__main__":
    unittest.main()
