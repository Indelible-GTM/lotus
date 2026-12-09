"""Keeps room for Lotus: workers' programs share a limited part of the machine's memory, and go first when it runs out.

Without this a worker's job (Chrome, ffmpeg) can use all of it. A machine with no swap then doesn't stop anything: it
rereads its own programs from disk for up to an hour, deaf to everyone, or Linux
stops the biggest program, which is Lotus. In a group with a limit, the job is what's stopped, and Lotus never notices.

    eval "$(python3 roomy.py)"    # at boot, as root: makes the group, and prints what Lotus's programs need to be told
    python3 roomy.py watch        # then kept running, as root: ends a command that's crawling

At its limit a job may crawl for minutes rather than be stopped: Linux drops its program's own pages and reads them back,
over and over. Measured Dec 7: about 2,000 MB/s in a VM (a Fly disk gives 134), against 20 for the same browser with room.
The watcher ends such a command.

roomy.sh puts a command in it. Fly's machines have cgroup v1. v2 is the same with other names, except that a worker with its
own user can't join there by itself. Where neither can be made (a Mac, a plain container) nothing is printed but a note on
stderr, and workers run as they did.
"""
import os, shlex, signal, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
JOB = os.path.join(HERE, "roomy.sh")
KEEP_MB, KEEP = 1500, 0.55   # what Lotus keeps for itself and Linux: this much, or this share of a bigger machine (a call adds to it)
LEAST_MB = 384           # what workers get however small the machine is: one worker's own program needs about 250
CRAWL_MB_S, CRAWL_S, LOOK_S = 60, 20, 5   # this much read again a second, this long: it's crawling; looked at this often
OWN = ("claude", "codex", "roomy.sh")   # a worker's own program and the wrapper: what they started is ended, not they
STOPPED = "/run/lotus-jobs-stopped"       # a line for each command the watcher ended (roomy.sh tells the worker)
ROOTS = (("/sys/fs/cgroup/memory", "memory.limit_in_bytes"), ("/sys/fs/cgroup", "memory.max"))   # v1, v2


def total_mb(path="/proc/meminfo"):
    with open(path) as f: return int(next(l for l in f if l.startswith("MemTotal")).split()[1]) // 1024


def limit_mb(total, env=None):
    """What workers' programs may use together. LOTUS_JOBS_MB says otherwise."""
    own = (env if env is not None else os.environ).get("LOTUS_JOBS_MB") or ""
    return int(own) if own.isdigit() and int(own) else max(LEAST_MB, total - max(KEEP_MB, int(total * KEEP)))


def setup(limit, user=None, roots=ROOTS):
    """Makes the group (again, at a restart) and returns its folder. user: who besides root may put a process of its own
    in it; the limit stays root's. OSError when it can't be made."""
    root, name = next(((r, n) for r, n in roots if os.path.exists(os.path.join(r, "cgroup.procs"))), (None, None))
    if not root: raise OSError("no memory groups here")
    if name == "memory.max":
        with open(os.path.join(root, "cgroup.subtree_control"), "w") as f: f.write("+memory")
    g = os.path.join(root, "lotus-jobs")
    os.makedirs(g, exist_ok=True)
    os.chmod(g, 0o755)   # whatever the umask: a worker's own user has to reach cgroup.procs in it
    with open(os.path.join(g, name), "w") as f: f.write(str(limit << 20))
    if user:
        import pwd
        os.chown(os.path.join(g, "cgroup.procs"), pwd.getpwnam(user).pw_uid, -1)
    return g


def read_again_mb(group):
    """MB of files the group has read back after Linux dropped them, so far."""
    with open(os.path.join(group, "memory.stat")) as f:
        return next(int(l.split()[1]) for l in f if l.startswith("workingset_refault_file ")) * os.sysconf("SC_PAGE_SIZE") / 2**20


def programs(group, proc="/proc"):
    """{pid: (parent, name, MB)} of what runs in the group."""
    out = {}
    with open(os.path.join(group, "cgroup.procs")) as f: pids = [int(p) for p in f.read().split()]
    for pid in pids:
        try:
            with open(f"{proc}/{pid}/status") as f: d = dict(l.split(":", 1) for l in f if ":" in l)
            out[pid] = int(d["PPid"]), d["Name"].strip(), int((d.get("VmRSS") or "0").split()[0]) / 1024
        except (OSError, KeyError, ValueError): pass   # it ended meanwhile
    return out


def command_of(ps):
    """The pids of the biggest command: everything under one thing a worker's own program started (a browser is many programs)."""
    def own(p):   # either program may also run as node, which is then what Lotus started: its parent is outside the group, and alive
        parent, name, _ = ps[p]
        return name in OWN or name == "node" and parent not in ps and parent != 1
    commands = {}
    for p in ps:
        if own(p): continue
        top = p
        while ps[top][0] in ps and not own(ps[top][0]): top = ps[top][0]
        commands.setdefault(top, []).append(p)
    return max(commands.values(), key=lambda pids: sum(ps[p][2] for p in pids), default=[])


def watch(group, stopped=STOPPED, sleep=time.sleep, kill=os.kill, most=None):
    """Ends the biggest command once the group has been crawling for CRAWL_S. Forever (most: this many looks)."""
    last, slow = read_again_mb(group), 0
    while most is None or most > 0:
        sleep(LOOK_S); now = read_again_mb(group)
        slow = slow + LOOK_S if (now - last) / LOOK_S >= CRAWL_MB_S else 0
        last, most = now, most and most - 1
        if slow < CRAWL_S: continue
        slow, pids = 0, command_of(programs(group))
        if not pids: continue
        with open(stopped, "a") as f: f.write(f"{time.time():.0f}\n")   # first: roomy.sh looks as soon as it ends
        os.chmod(stopped, 0o644)   # the worker's own user reads it, whatever the umask
        for p in pids:
            try: kill(p, signal.SIGKILL)
            except ProcessLookupError: pass
        print(f"{time.strftime('%H:%M:%S')} roomy: ended a job that was out of memory ({len(pids)} programs)", flush=True)


# What Lotus and its workers are told, only where there is a limit (someone's own big computer isn't small).
FOR_LOTUS = """Your workers run on the computer you live on, and it's a small one: no graphics card, and little memory. It's \
right for reading, writing, searching, sending, one web page at a time, small scripts and files, a short clip trimmed. \
Editing or converting real video, big data jobs, and training or running AI models don't fit, and you don't send a worker \
to try. But never leave it at no: find them a way, the first of these that works. A service they've already connected that \
does it. One they could connect: name it, and say it may cost money. A script or steps a worker writes for their own \
computer. Say in a sentence what's too heavy and the way you suggest, as an offer ("That's too heavy for my little \
computer, but Descript could do it if you connect it, though it may cost something. Want that?"), and go on once they say \
yes. Nothing that costs them money starts before they've said yes to that. When a worker reports that its job needed too \
much memory, do the same; don't send it again as it was."""
FOR_WORKERS = """This computer is small and Lotus lives on it: no graphics card, and little memory for what you run. Don't \
edit or convert real video, work through big data, or train or run AI models here; a short clip, a photo or a small file is \
fine. Open one web page at a time and close the browser when you're done with it. A command that ends as Killed, with exit \
code 137, or with a note that it was stopped, needed too much memory: don't run it again the same way. Do it a lighter way \
(a smaller piece at a time, the service's own API), or use a service they've connected that does the work on its own \
computers. If that would cost them money they haven't agreed to, or nothing connected can do it, stop and report it: what \
was too heavy, and the best way you see, which is a service they could connect (say if it costs money) or a script or \
steps for their own computer."""


def told(text, env=None):
    """"\\n\\n" and `text` (FOR_LOTUS, FOR_WORKERS) where workers have a limit, else ""."""
    return "\n\n" + text if (env if env is not None else os.environ).get("LOTUS_JOBS") else ""


def job(argv, env=None):
    """argv, started in the group when there is one."""
    return [JOB, "--", *argv] if (env if env is not None else os.environ).get("LOTUS_JOBS") else list(argv)


def hook(argv):
    """The command line of one of Lotus's own Claude hooks. Claude runs those through CLAUDE_CODE_SHELL_PREFIX too, where they'd be
    the first to go when memory runs out, and a guard that was killed lets the call through: roomy.sh leaves these alone."""
    return shlex.join(["env", "LOTUS_HOOK=1", *argv])


if __name__ == "__main__":
    if sys.argv[1:] == ["watch"]: sys.exit(watch(os.environ["LOTUS_JOBS"]))
    try:
        mb = limit_mb(total_mb()); g = setup(mb, os.environ.get("LOTUS_WORKER_USER"))
    except (OSError, KeyError, StopIteration) as e: sys.exit(print(f"roomy: no limit on workers' memory ({e})", file=sys.stderr))
    print(f"roomy: workers may use {mb} MB", file=sys.stderr)
    print(f"export LOTUS_JOBS={g} CLAUDE_CODE_SHELL_PREFIX={JOB}")
