"""A voiceprint nobody uses goes after a year. What Lotus ID (lotusid/expiry.py) and every machine share: how
long a year is, whether anything is really deleted, and the day a machine last heard each person, for Lotus ID.

Until LOTUS_VOICEPRINT_EXPIRY=delete is set on Lotus ID, what would be deleted is only listed.

A machine keeps nothing about how someone used Lotus: spk/heard/ has one empty file each, <Lotus ID person id>.2026-12-07, from
the first line that day their voiceprint named (note) until Lotus ID has stored it (service.sync, POST /device/heard). The day
is in the name, so listen.py, a call and the sync, three processes, never undo each other's.
"""
import contextlib, datetime, os, re, shutil

YEAR = datetime.timedelta(days=366)   # a whole year, leap or not
SAYS = "&heard=1"                     # on a sync's address: this machine says whom it recognises (POST /device/heard). Without it
                                      # Lotus ID counts everyone near it as using Lotus today, as for a machine too old to say
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def today(): return datetime.datetime.now(datetime.timezone.utc).date()


def deleting(): return os.environ.get("LOTUS_VOICEPRINT_EXPIRY") == "delete"


def day(v):
    """A date from a date, a datetime or text that starts with one; None for anything else."""
    try: return datetime.date.fromisoformat(str(v)[:10])
    except ValueError: return None


def unused(last, now=None):
    """Whether `last`, the day of the last use, is over a year ago. Never for a missing or unreadable day."""
    last = day(last)
    return last is not None and (now or today()) - last > YEAR


# ---------------------------------------------------------------- on a machine
_ids, _noted = {}, {}   # voiceprints.npz: (mtime, [(name, person id)]); (folder, person id): the last day written


def _people(spk, name):
    """The person ids with this name: two teammates can share one, and then either may have spoken, so it is use by both."""
    path = os.path.join(spk, "voiceprints.npz")
    try: m = os.path.getmtime(path)
    except OSError: return []
    if _ids.get(path, (None,))[0] != m:
        import listener, wizard
        raw = wizard.voiceprint_people(path) or []
        _ids[path] = (m, [*dict.fromkeys([*raw, *listener.people(path)])])   # and as they're told apart here ("Alex 2")
    return [p for n, p in _ids[path][1] if n == name and UUID.fullmatch(p)]


def note(spk, name, when=None, pid=None):
    """`name`'s voiceprint named a line: `pid`'s, when that's known (a name here may be "Sara 2"). Nothing on a machine whose voiceprints aren't Lotus ID's (no person ids)."""
    d, folder = (when.date() if when else today()).isoformat(), os.path.join(spk, "heard")
    for pid in [pid] if UUID.fullmatch(pid or "") else _people(spk, name):
        if _noted.get((spk, pid)) == d: continue
        with contextlib.suppress(OSError):
            os.makedirs(folder, mode=0o700, exist_ok=True)
            with open(os.path.join(folder, f"{pid}.{d}"), "w"): pass
            _noted[(spk, pid)] = d
            told(spk, {pid: d}, before=True)   # only the latest day is worth telling


def _files(spk):
    """[(person id, day, path)]"""
    folder = os.path.join(spk, "heard")
    with contextlib.suppress(OSError):
        return [(f[:36], f[37:], os.path.join(folder, f)) for f in sorted(os.listdir(folder)) if UUID.fullmatch(f[:36]) and day(f[37:])]
    return []


def waiting(spk, since=0):
    """{person id: "2026-12-07"}, the latest day each, not told to Lotus ID yet; with `since`, only those noted after it."""
    out = {}
    for pid, d, path in _files(spk):
        with contextlib.suppress(OSError):
            if os.path.getmtime(path) > since: out[pid] = d
    return out


def told(spk, days, before=False):
    """Lotus ID has these: they go, and any earlier day of the same people's (`before`: only the earlier). A later one stays."""
    for pid, d, path in _files(spk):
        if pid in days and (d < days[pid] or (d == days[pid] and not before)):
            with contextlib.suppress(OSError): os.remove(path)


def forget(spk):
    """This machine isn't paired any more: nobody to tell, so it keeps nobody's day."""
    shutil.rmtree(os.path.join(spk, "heard"), ignore_errors=True)
