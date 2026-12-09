"""Hourly. By default Lotus keeps no audio (listen.py writes none): this only deletes any recordings left from before,
on a box without R2 keys (one with keys still deletes only what R2 holds). With LOTUS_KEEP_AUDIO=1 (an install that
archives its audio on purpose), as before: Lotus's recordings go to Cloudflare R2. The rule: all audio is kept; a local copy goes only once it
re-verifies against R2. Two places run it.

On a Mac (launchd's archive job), local copies are kept for KEEP_DAYS:
1. Pack: each finished recordings/listen-*.wav becomes audio/YYYYMMDD/HHMMSS.flac (lossless, about half the size),
   checked by sample count, and the WAV is deleted.
2. Upload: every finished day (before today, office time) goes to jarvis/YYYYMMDD/HHMMSS.flac. Objects are single-part
   PUTs, so R2's ETag is the MD5 of what it stored, checked against the MD5 and sha256 we computed (kept in the
   object's metadata). R2 is the only record: a file counts as uploaded when its object has the same size and an
   ETag equal to the MD5 we sent, so later runs re-check with one HEAD and no hashing.
3. Prune: local days older than KEEP_DAYS are deleted, only if every file re-hashes and re-verifies against R2 right
   now. A day still here a day after that means the archive is stuck (the watchdog alarms).

On a company's Fly machine (machine/start.sh, with LOTUS_HOME set), the WAVs themselves stay for
LOTUS_RECORDINGS_KEEP_H, 48 h (machine()):
1. Each finished WAV is packed the same way and uploaded at once to jarvis/fly/YYYYMMDD/HHMMSS.flac, with the
   WAV's sample count in the object's metadata beside the MD5 and sha256. The FLAC is a temporary file, off the volume.
2. A WAV is deleted after 48 h, or sooner when the volume has under LOTUS_RECORDINGS_FREE_MB free, only if R2 says,
   right then, that it holds a whole object with that WAV's sample count. One that isn't in R2 stays, whatever its
   age and however full the volume: logs/archive.json says what is waiting and machine/fly_watchdog.py alarms.
3. Only a machine with R2 keys archives. One without them (a design partner's: its audio stays on its own machine)
   uploads nothing and only deletes by age and free space, as before: no error, no archive.json, no alarm.

Needs R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET and CLOUDFLARE_ACCOUNT_ID: in the environment (lotus.env or a secrets manager) on the
mini, Fly secrets on the machine. `--dry-run` on the machine says what a run would upload and delete, and does neither.
"""
import datetime, fcntl, glob, hashlib, json, os, re, shutil, subprocess, sys, tempfile, time, wave
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.environ.get("LOTUS_HOME")   # a company's Fly machine: everything it keeps is on the volume
RECORDINGS = os.path.join(HOME or HERE, "recordings")
# The mini keeps its FLACs in audio/. On the machine a FLAC only exists while it uploads, and off the volume: a full
# volume must still be able to pack and upload, or nothing on it could ever be verified and deleted.
AUDIO = os.path.join(tempfile.gettempdir(), "lotus-flac") if HOME else os.path.join(HERE, "audio")
NAME = re.compile(r"listen-\d{8}-\d{6}\.wav$")   # listen.py's names; anything else in recordings/ isn't ours to touch
STATE = os.path.join(HOME or HERE, "logs", "archive.json")   # the machine's last finished run, for its watchdog
TZ = ZoneInfo("America/Los_Angeles")   # days are office days
SETTLE_S = 600                         # a WAV untouched this long is finished
KEEP_DAYS = 3
R2_VARS = ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET", "CLOUDFLARE_ACCOUNT_ID")
# R2 is optional. The mini's objects are jarvis/YYYYMMDD/...; its Fly machine's go under jarvis/fly/, so on the
# days both ran neither can overwrite the other.
PREFIX = "jarvis/fly" if HOME else "jarvis"
KEEP_H = float(os.environ.get("LOTUS_RECORDINGS_KEEP_H", 48))        # the machine keeps a WAV this long
KEEP_AUDIO = os.environ.get("LOTUS_KEEP_AUDIO") == "1"   # listen.py's setting: off, no recording is kept
FREE_MB = float(os.environ.get("LOTUS_RECORDINGS_FREE_MB", 1500))    # and frees the oldest hours below this


def log(msg):
    print(f"{datetime.datetime.now(TZ):%F %T} {msg}", flush=True)


def client():
    e = os.environ
    miss = [k for k in R2_VARS if not e.get(k)]
    if miss:
        sys.exit(f"missing {', '.join(miss)} (expected in the environment: lotus.env, a secrets manager, or the machine's Fly secrets); nothing done")
    import boto3
    from botocore.config import Config
    s3 = boto3.client("s3", endpoint_url=f"https://{e['CLOUDFLARE_ACCOUNT_ID']}.r2.cloudflarestorage.com", region_name="auto",
                      aws_access_key_id=e["R2_ACCESS_KEY_ID"], aws_secret_access_key=e["R2_SECRET_ACCESS_KEY"],
                      config=Config(retries={"max_attempts": 5, "mode": "standard"}, connect_timeout=20, read_timeout=120,
                                    # boto3 >= 1.36 adds CRC trailers by default; R2 and the MD5-ETag check want plain PUTs
                                    request_checksum_calculation="when_required", response_checksum_validation="when_required"))
    return s3, e["R2_BUCKET"]


def digests(path):
    md5, sha = hashlib.md5(), hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            md5.update(b); sha.update(b)
    return md5.hexdigest(), sha.hexdigest()


def days():
    os.makedirs(AUDIO, exist_ok=True)
    return sorted(d for d in os.listdir(AUDIO) if len(d) == 8 and d.isdigit())


def files(day):
    return sorted(glob.glob(os.path.join(AUDIO, day, "*.flac")))


def key(day, path):
    return f"{PREFIX}/{day}/{os.path.basename(path)}"


def head(s3, bucket, k):
    """The object's size, ETag (the MD5 R2 stored) and metadata, or None if it isn't there."""
    from botocore.exceptions import ClientError
    try:
        h = s3.head_object(Bucket=bucket, Key=k)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"): return None
        raise
    return h["ContentLength"], h["ETag"].strip('"'), h.get("Metadata", {})


def remote_ok(s3, bucket, k, size, md5, sha):
    """True only if the object exists with the same size, MD5 ETag and sha256 metadata."""
    h = head(s3, bucket, k)
    return bool(h) and h[0] == size and h[1] == md5 and h[2].get("sha256") == sha


def samples(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-count_packets", "-show_entries",
                          "stream=duration_ts", "-of", "csv=p=0", path], capture_output=True, text=True).stdout.strip()
    return int(out) if out.isdigit() else None


def frames(path):
    """The WAV's sample frames (listen.py's writes keep the header current, so this holds for a file that was never
    closed too). 0 for one with nothing after the header: Lotus stopped before any audio came."""
    if os.path.getsize(path) <= 44: return 0
    with wave.open(path) as w: return w.getnframes()


def finished():
    """listen.py starts a new WAV every hour (and on each start); a WAV untouched for SETTLE_S is finished. Oldest first."""
    return [p for p in sorted(glob.glob(os.path.join(RECORDINGS, "listen-*.wav")))
            if NAME.fullmatch(os.path.basename(p)) and time.time() - os.path.getmtime(p) >= SETTLE_S]


def stamp(p):
    """("YYYYMMDD", "HHMMSS") from recordings/listen-YYYYMMDD-HHMMSS.wav."""
    return os.path.basename(p)[7:22].split("-")


def encode(p):
    """audio/YYYYMMDD/HHMMSS.flac from a finished WAV, or None (and no file) if the FLAC doesn't hold every sample."""
    day, hms = stamp(p)
    out = os.path.join(AUDIO, day, hms + ".flac"); os.makedirs(os.path.dirname(out), exist_ok=True)
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", p, "-c:a", "flac", out], capture_output=True, text=True)
    why = f"ffmpeg failed ({r.stderr.strip()[-200:]})" if r.returncode else None
    if not why and (n := samples(out)) != (n_wav := frames(p)): why = f"FLAC has {n} samples, WAV {n_wav}"
    if why:
        log(f"  {os.path.basename(p)}: {why}; kept the WAV")
        if os.path.exists(out): os.remove(out)
        return None
    os.utime(out, (os.path.getmtime(p),) * 2)   # finished audio, not a file still being written
    return out


def pack():
    for p in finished():
        if not (out := encode(p)): continue
        day, hms = stamp(p)
        os.remove(p); log(f"packed {os.path.basename(p)} -> {day}/{hms}.flac ({os.path.getsize(out) / 1e6:.0f} MB)")


def put(s3, bucket, k, path, **more):
    """One single-part PUT of a FLAC, then True only if R2's HEAD shows the size, MD5 and sha256 we sent."""
    size, (md5, sha) = os.path.getsize(path), digests(path)
    with open(path, "rb") as f:
        s3.put_object(Bucket=bucket, Key=k, Body=f, ContentLength=size, ContentType="audio/flac",
                      Metadata={"sha256": sha, "md5": md5, **more})
    return remote_ok(s3, bucket, k, size, md5, sha)


def upload(s3, bucket, day):
    for p in files(day):
        size, h = os.path.getsize(p), head(s3, bucket, key(day, p))
        if h and h[0] == size and h[1] == h[2].get("md5"): continue   # uploaded and verified on an earlier run
        ok = put(s3, bucket, key(day, p), p)
        log(f"{day}/{os.path.basename(p)}: " + ("uploaded and verified" if ok else
            "VERIFY FAILED after upload (size/ETag/sha256 mismatch); will retry next run"))


def prune(s3, bucket):
    cutoff = (datetime.datetime.now(TZ) - datetime.timedelta(days=KEEP_DAYS)).strftime("%Y%m%d")
    for d in [d for d in days() if d < cutoff]:
        fs = files(d)   # fresh check against R2 right before deleting
        bad = [p for p in fs if not remote_ok(s3, bucket, key(d, p), os.path.getsize(p), *digests(p))]
        if bad:
            log(f"{d}: KEEP local copy, {len(bad)}/{len(fs)} files not verified in R2 (e.g. {os.path.basename(bad[0])})"); continue
        for p in fs: os.remove(p)
        if not os.listdir(os.path.join(AUDIO, d)): os.rmdir(os.path.join(AUDIO, d))
        log(f"{d}: local copy deleted ({len(fs)} files verified in R2)")


# ---------------------------------------------------------------- a company's Fly machine

def wav_key(p):
    day, hms = stamp(p)
    return key(day, hms + ".flac")


def archived(s3, bucket, p):
    """True if R2 holds this WAV right now: a whole object (its ETag is the MD5 we sent) made from a WAV with this many
    samples. A WAV with no audio in it has nothing to keep."""
    n = frames(p)
    if not n: return True
    h = head(s3, bucket, wav_key(p))
    return bool(h) and h[0] > 0 and h[1] == h[2].get("md5") and h[2].get("frames") == str(n)


def send(s3, bucket, p):
    """One finished WAV to R2 as FLAC. The WAV stays where it is; the FLAC only exists while it uploads. True once R2
    has verified it."""
    if not (out := encode(p)): return False
    try:
        mb = os.path.getsize(out) / 1e6
        ok = put(s3, bucket, wav_key(p), out, frames=str(frames(p)), wav=os.path.basename(p))
    finally:
        os.remove(out)
    log(f"{os.path.basename(p)} -> {wav_key(p)} ({mb:.0f} MB): " + ("uploaded and verified" if ok else
        "VERIFY FAILED after upload (size/ETag/sha256 mismatch); will retry next run"))
    return ok


def free_mb():
    return shutil.disk_usage(RECORDINGS).free / 1e6


def prune_wavs(wavs, safe, dry=False, now=None):
    """Deletes finished WAVs (`wavs`, oldest first): those older than KEEP_H, then the oldest while under FREE_MB is
    free. Only where safe(p) says so, asked right before each delete: with R2 that is archived(), so a WAV that isn't
    in R2 is never deleted. Returns the deleted paths."""
    now, gone, kept = time.time() if now is None else now, [], []

    def delete(p, why):
        if not safe(p):
            kept.append(p); log(f"KEEP {os.path.basename(p)} ({why}): it isn't verified in R2"); return False
        mb = os.path.getsize(p) / 1e6
        if not dry: os.remove(p)
        gone.append(p); log(f"{'would delete' if dry else 'deleted'} {os.path.basename(p)} ({why})")
        return mb

    for p in wavs:
        if now - os.path.getmtime(p) > KEEP_H * 3600: delete(p, f"older than {KEEP_H:g} h")
    freed = 0.0   # a dry run frees nothing, so count what it would have
    for p in [p for p in wavs if p not in gone and p not in kept]:
        if free_mb() + (freed if dry else 0) >= FREE_MB: break
        freed += delete(p, f"under {FREE_MB:g} MB free") or 0
    return gone


def machine(dry=False):
    """One run on a company's Fly machine: every finished WAV into R2, then the pruning. Returns the WAVs not in R2."""
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(os.path.join(os.path.dirname(STATE), "archive.lock"), "w") as lock:
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)   # one run at a time: the hourly loop, or someone by hand
        except BlockingIOError: log("another archive run is going"); return None
        return run(dry)


def run(dry):
    wavs = finished()
    if not any(os.environ.get(k) for k in R2_VARS):
        if os.path.exists(STATE):   # it had R2 keys before: losing them must not turn into deleting audio by age
            sys.exit("this machine archived to R2 before and its R2 keys are gone; nothing uploaded, nothing deleted")
        prune_wavs(wavs, lambda p: True, dry)
        return []
    # The watchdog's clock starts before anything can fail (keys missing or wrong, R2 away): runs that never finish alarm.
    if not dry and not os.path.exists(STATE): note([])
    s3, bucket = client()
    from botocore.exceptions import BotoCoreError, ClientError
    shutil.rmtree(AUDIO, ignore_errors=True)   # a FLAC left by a run that was killed mid-upload
    waiting = []
    for p in wavs:
        # A recording this machine can't read or pack waits (and the watchdog says so); it must not stop the ones after
        # it. R2 failing is different: botocore's errors aren't caught, the run ends and the next one starts over.
        try: ok = archived(s3, bucket, p) or (not dry and send(s3, bucket, p))
        except (BotoCoreError, ClientError): raise   # some of botocore's timeouts are OSErrors too
        except (wave.Error, EOFError, OSError, ValueError) as e:
            ok = False; log(f"  {os.path.basename(p)}: {type(e).__name__}: {e}; kept the WAV")
        if not ok: waiting.append(p)
    prune_wavs(wavs, lambda p: p not in waiting and archived(s3, bucket, p), dry)
    if waiting: log(f"{len(waiting)} of {len(wavs)} finished recordings aren't in R2" + (" (dry run: nothing uploaded)" if dry else "") +
                    f", e.g. {os.path.basename(waiting[0])}")
    if not dry: note(waiting)
    return waiting


def no_audio(dry=False):
    """LOTUS_KEEP_AUDIO off and no R2 keys: every listen-*.wav left from before goes, finished or not (listen.py writes
    none now), and the mini's packed FLACs too. Returns the deleted paths."""
    gone = []
    for p in sorted(glob.glob(os.path.join(RECORDINGS, "listen-*.wav"))) + sorted(glob.glob(os.path.join(HERE, "audio", "*", "*.flac"))):
        if not dry: os.remove(p)
        gone.append(p); log(f"{'would delete' if dry else 'deleted'} {os.path.basename(p)} (LOTUS_KEEP_AUDIO is off)")
    return gone


def note(waiting):
    """logs/archive.json: when the last run finished, and the finished WAVs R2 doesn't hold (machine/fly_watchdog.py)."""
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"at": time.time(), "waiting": [os.path.basename(p) for p in waiting],
                   "oldest": min((os.path.getmtime(p) for p in waiting), default=None)}, f)
    os.replace(tmp, STATE)


if __name__ == "__main__":
    # A machine, or a self-hosted box without R2 keys that set LOTUS_RECORDINGS_KEEP_H (the setup wizard writes it): its
    # WAVs go after KEEP_H or when the disk runs low. A box that archives to R2 and has lost its keys (a secrets manager
    # down) still stops in client() below, deleting nothing: all audio is kept.
    if not KEEP_AUDIO and not any(os.environ.get(k) for k in R2_VARS):
        if os.path.exists(STATE):   # it archived to R2 before: lost keys (and settings) must not turn into deleting audio
            sys.exit("this box archived to R2 before and its R2 keys are gone; nothing deleted")
        no_audio(dry="--dry-run" in sys.argv); sys.exit()
    if HOME or (os.environ.get("LOTUS_RECORDINGS_KEEP_H") and not any(os.environ.get(k) for k in R2_VARS)):
        machine(dry="--dry-run" in sys.argv); sys.exit()
    pack()
    s3, bucket = client()
    today = datetime.datetime.now(TZ).strftime("%Y%m%d")
    for d in days():
        if d < today: upload(s3, bucket, d)
    prune(s3, bucket)
