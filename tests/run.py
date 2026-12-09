"""The whole suite, each file in a process of its own and several at once. Nothing is retried: that would hide a flaky test."""
import argparse, os, re, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAN = re.compile(r"^Ran (\d+) tests? in \S+s[ \t]*$", re.M)
PROCS = []
SUMMARY = re.compile(r"^(?:OK|FAILED)(?: \(([^\n]*)\))?[ \t]*$", re.M)


def run(path):
    start = time.monotonic()
    try:
        p = subprocess.Popen([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", path.name],
                             cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    except OSError as e:
        return time.monotonic() - start, 0, 0, False, str(e)
    PROCS.append(p); output = p.communicate()[0]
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
    if os.environ.get("LOTUSID_TEST_PG"): args.j = 1   # one database, and each test empties it
    paths = sorted((ROOT / "tests").glob("test_*.py"), key=lambda p: (-p.stat().st_size, p.name))[int(m[1]) - 1::int(m[2])]
    start = time.monotonic()
    total = skipped = 0
    failed = []
    with ThreadPoolExecutor(max_workers=args.j) as pool:
        runs = {pool.submit(run, path): path.name for path in paths}
        try:
            for future in as_completed(runs):
                name = runs[future]
                seconds, count, skips, ok, output = future.result()
                total += count; skipped += skips
                print(f"{name} {seconds:.3f}s {count if ok else 'FAILED'}", flush=True)
                if not ok:
                    failed.append(name)
                    if output: print(output, end="" if output.endswith("\n") else "\n", flush=True)
        except KeyboardInterrupt:
            pool.shutdown(wait=False, cancel_futures=True)
            for p in PROCS: p.kill()
            os._exit(130)
    print(f"Ran {total} tests in {time.monotonic() - start:.3f}s")
    if failed or not total:
        print(f"FAILED (files: {', '.join(sorted(failed))})")
        return 1
    print(f"OK (skipped={skipped})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
