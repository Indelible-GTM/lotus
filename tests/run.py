"""The whole suite, each file in a process of its own and several at once. Nothing is retried: that would hide a flaky test."""
import argparse, os, re, signal, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager, suppress
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAN = re.compile(r"^Ran (\d+) tests? in \S+s[ \t]*$", re.M)
SUMMARY = re.compile(r"^(?:OK|FAILED)(?: \(([^\n]*)\))?[ \t]*$", re.M)


@contextmanager
def tempdir(prefix, parent=None):
    folder = tempfile.TemporaryDirectory(prefix=prefix, dir=parent)
    try:
        yield folder.name
    finally:
        try:
            folder.cleanup()
        except OSError as e:
            print(f"Could not remove {folder.name}: {e}", file=sys.stderr, flush=True)


def run(path, scratch, stopping):
    if stopping(): return
    start = time.monotonic()
    try:
        # A file, not a pipe: a grandchild can keep a pipe open after unittest exits.
        with tempfile.TemporaryFile(mode="w+", errors="replace", dir=scratch) as log:
            with tempdir("", scratch) as folder:
                env = dict(os.environ, TMPDIR=folder, TEMP=folder, TMP=folder)
                p = subprocess.Popen([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", path.name],
                                     cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
                while not stopping():
                    with suppress(subprocess.TimeoutExpired): p.wait(timeout=0.1); break
                with suppress(ProcessLookupError, PermissionError):   # macOS refuses when only zombies are left in the group
                    os.killpg(p.pid, signal.SIGKILL)
                p.wait()
            log.seek(0); output = log.read()
    except OSError as e:
        return time.monotonic() - start, 0, 0, False, str(e)
    seconds = time.monotonic() - start
    matches = list(RAN.finditer(output))
    if not matches: return seconds, 0, 0, False, output
    last = matches[-1]
    count = int(last[1])
    summary = SUMMARY.search(output, last.end())
    skipped = re.search(r"\bskipped=(\d+)\b", summary[1] or "") if summary else None
    return seconds, count, int(skipped[1]) if skipped else 0, p.returncode == 0 or (p.returncode == 5 and count == 0), output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-j", type=int, default=min(16, max(4, os.cpu_count() or 1)))
    parser.add_argument("--part", default="1/1", metavar="K/N", help="only the Kth of N parts of the files: CI gives each part a machine")
    args = parser.parse_args()
    if not (m := re.fullmatch(r"(\d+)/(\d+)", args.part)) or not 1 <= int(m[1]) <= int(m[2]): parser.error("--part is K/N, from 1/N to N/N")
    if args.j < 1: parser.error("-j must be positive")
    stopped = 0
    closing = False

    def stop(signum, frame):
        # Workers finish launching and clean up their own groups even if a signal races with Popen.
        nonlocal stopped
        stopped = stopped or signum

    def stopping(): return stopped or closing

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
        if signal.getsignal(sig) != signal.SIG_IGN: signal.signal(sig, stop)   # nohup stays nohup
    if os.environ.get("LOTUSID_TEST_PG"): args.j = 1   # one database, and each test empties it
    paths = sorted((ROOT / "tests").glob("test_*.py"), key=lambda p: (-p.stat().st_size, p.name))[int(m[1]) - 1::int(m[2])]
    start = time.monotonic()
    total = skipped = 0
    failed = []
    with tempdir("r") as scratch:
        pool = ThreadPoolExecutor(max_workers=args.j)
        try:
            runs = {pool.submit(run, path, scratch, stopping): path.name for path in paths}
            for future in as_completed(runs):
                if stopped: break
                name = runs[future]
                seconds, count, skips, ok, output = future.result()
                total += count; skipped += skips
                print(f"{name} {seconds:.3f}s {count if ok else 'FAILED'}", flush=True)
                if not ok:
                    failed.append(name)
                    if output: print(output, end="" if output.endswith("\n") else "\n", flush=True)
        finally:
            closing = True
            pool.shutdown(cancel_futures=True)
    if stopped: return 128 + stopped
    print(f"Ran {total} tests in {time.monotonic() - start:.3f}s")
    if failed or not total:
        print(f"FAILED (files: {', '.join(sorted(failed))})")
        return 1
    print(f"OK (skipped={skipped})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
