"""archive.py: all audio is kept. On a company's Fly machine a recording goes to R2 and is deleted only once R2 holds
it; on the mini it is packed, uploaded and pruned by day. R2 is a dict here; ffmpeg and ffprobe are the real ones
(the README's requirement). No network:

    .venv/bin/python -m unittest tests.test_archive
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import hashlib, json, os, random, shutil, subprocess, sys, tempfile, time, unittest, wave
from unittest import mock

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, "machine"))
import archive
from botocore.exceptions import ClientError, ConnectTimeoutError, EndpointConnectionError

H = 3600


class R2:
    """What archive.py uses of the S3 client. `down`: unreachable. `mangle`: stores something other than what was sent."""
    def __init__(self): self.objects, self.puts, self.down, self.mangle = {}, [], False, False

    def put_object(self, Bucket, Key, Body, ContentLength, ContentType, Metadata):
        if self.down: raise self.down(endpoint_url="https://r2")
        data = Body.read()
        self.objects[Key] = (data[:-1] if self.mangle else data, dict(Metadata)); self.puts.append(Key)

    def head_object(self, Bucket, Key):
        if self.down: raise self.down(endpoint_url="https://r2")
        if Key not in self.objects: raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        data, meta = self.objects[Key]
        return {"ContentLength": len(data), "ETag": f'"{hashlib.md5(data).hexdigest()}"', "Metadata": meta}


def pcm(path):
    """The audio in a WAV or FLAC, as ffmpeg decodes it."""
    return subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "s16le", "-"], capture_output=True, check=True).stdout


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory(); self.addCleanup(self.d.cleanup)
        h = self.h = self.d.name
        os.makedirs(f"{h}/recordings"); os.makedirs(f"{h}/logs")
        self.r2, self.free = R2(), 9000.0
        for p in (mock.patch.multiple(archive, AUDIO=f"{h}/audio", RECORDINGS=f"{h}/recordings", STATE=f"{h}/logs/archive.json",
                                      PREFIX="jarvis/fly", KEEP_H=48.0, FREE_MB=1500.0, client=lambda: (self.r2, "bucket"),
                                      free_mb=lambda: self.free, log=lambda msg: None),
                  mock.patch.dict(os.environ, {k: "x" for k in archive.R2_VARS})):
            p.start(); self.addCleanup(p.stop)

    def wav(self, name, age_h=1.0, seconds=1, seed=None):
        """recordings/listen-<name>.wav, last written age_h hours ago."""
        p = f"{self.h}/recordings/listen-{name}.wav"
        with wave.open(p, "wb") as w:
            w.setnchannels(2); w.setsampwidth(2); w.setframerate(16000)
            w.writeframes(random.Random(seed or name).randbytes(16000 * 4 * seconds))
        t = time.time() - age_h * H; os.utime(p, (t, t))
        return p

    def left(self):
        return sorted(os.listdir(f"{self.h}/recordings"))

    def state(self):
        with open(f"{self.h}/logs/archive.json") as f: return json.load(f)


class Machine(Base):
    """A company's Fly machine with R2 keys: Acme's."""

    def test_a_finished_hour_goes_to_r2_and_the_wav_stays(self):
        p = self.wav("20261117-101012")
        self.assertEqual(archive.machine(), [])
        (k, (data, meta)), = self.r2.objects.items()
        self.assertEqual(k, "jarvis/fly/20261117/101012.flac")
        self.assertEqual(meta["frames"], "16000"); self.assertEqual(meta["md5"], hashlib.md5(data).hexdigest())
        self.assertEqual(meta["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(self.left(), ["listen-20261117-101012.wav"])     # refresh.py still reads it for 48 h
        self.assertEqual(os.listdir(f"{self.h}/audio/20261117"), [])      # the FLAC was only there for the upload
        flac = f"{self.h}/back.flac"
        with open(flac, "wb") as f: f.write(data)
        self.assertEqual(pcm(flac), pcm(p))                               # lossless: what R2 holds is the recording
        self.assertEqual(self.state()["waiting"], [])

    def test_the_hour_still_being_written_is_left_alone(self):
        self.wav("20261118-193359", age_h=0.01)
        archive.machine()
        self.assertEqual(self.r2.puts, []); self.assertEqual(self.left(), ["listen-20261118-193359.wav"])

    def test_a_later_run_checks_r2_and_uploads_nothing_twice(self):
        self.wav("20261117-101012"); archive.machine(); archive.machine()
        self.assertEqual(len(self.r2.puts), 1)

    def test_after_48_hours_a_recording_in_r2_is_deleted(self):
        self.wav("20261116-235758", age_h=49); self.wav("20261118-101431", age_h=5)
        archive.machine()
        self.assertEqual(self.left(), ["listen-20261118-101431.wav"]); self.assertEqual(len(self.r2.objects), 2)

    def test_a_recording_r2_did_not_verify_is_kept_whatever_its_age(self):
        """The rule: a local copy goes only once it re-verifies against R2."""
        self.wav("20261116-235758", age_h=49); self.r2.mangle = True
        waiting = archive.machine()
        self.assertEqual([os.path.basename(p) for p in waiting], ["listen-20261116-235758.wav"])
        self.assertEqual(self.left(), ["listen-20261116-235758.wav"])
        self.assertEqual(self.state()["waiting"], ["listen-20261116-235758.wav"])
        self.r2.mangle = False; self.assertEqual(archive.machine(), [])   # the next run uploads it again, then it may go
        self.assertEqual(self.left(), [])

    def test_an_object_that_vanished_from_r2_keeps_the_recording(self):
        """The check before a delete is R2's answer then, not this machine's memory of an upload."""
        self.wav("20261116-235758", age_h=49)
        real = archive.archived
        def gone_after_first_look(s3, bucket, p, seen=[]):
            if seen: self.r2.objects.clear()
            seen.append(p); return real(s3, bucket, p)
        with mock.patch.object(archive, "archived", gone_after_first_look): archive.machine()
        self.assertEqual(self.left(), ["listen-20261116-235758.wav"])

    def test_r2_unreachable_nothing_is_deleted_and_the_run_is_not_counted(self):
        """Either way R2 fails. A timeout is an OSError too, and must end the run like the rest, not count as a bad file."""
        self.wav("20261117-101012", age_h=5); archive.machine(); at = self.state()["at"]
        self.wav("20261116-235758", age_h=49); self.free = 100.0
        for error in (EndpointConnectionError, ConnectTimeoutError):
            self.r2.down = error
            with self.assertRaises(error): archive.machine()
            self.assertEqual(self.left(), ["listen-20261116-235758.wav", "listen-20261117-101012.wav"])
            self.assertEqual(self.state()["at"], at)   # the watchdog sees no run finishing

    def test_a_full_volume_frees_the_oldest_hours_but_only_ones_in_r2(self):
        a, b, c = (self.wav(n, age_h=h) for n, h in (("20261117-081012", 30), ("20261117-091012", 29), ("20261117-101012", 28)))
        archive.machine(); self.assertEqual(len(self.left()), 3)   # room enough: all three stay
        del self.r2.objects["jarvis/fly/20261117/081012.flac"]; self.r2.mangle = True   # the oldest isn't in R2 and won't upload
        self.free = 1000.0
        def freed(p): self.free += 600; real(p)
        real = os.remove
        with mock.patch.object(archive.os, "remove", lambda p: freed(p) if p.endswith(".wav") else real(p)): archive.machine()
        self.assertEqual(self.left(), ["listen-20261117-081012.wav", "listen-20261117-101012.wav"])   # b went; c wasn't needed

    def test_a_full_volume_with_nothing_in_r2_deletes_nothing(self):
        self.wav("20261117-081012", age_h=30); self.wav("20261117-091012", age_h=29)
        self.r2.mangle = True; self.free = 10.0
        archive.machine()
        self.assertEqual(len(self.left()), 2)

    def test_a_recording_that_grew_after_its_upload_is_sent_again(self):
        self.wav("20261117-101012"); archive.machine()
        self.wav("20261117-101012", seconds=2, seed="longer"); archive.machine()
        self.assertEqual(len(self.r2.puts), 2)
        self.assertEqual(self.r2.objects["jarvis/fly/20261117/101012.flac"][1]["frames"], "32000")

    def test_a_recording_with_no_audio_is_nothing_to_keep(self):
        p = f"{self.h}/recordings/listen-20261116-235758.wav"; open(p, "wb").close()
        t = time.time() - 49 * H; os.utime(p, (t, t))
        self.assertEqual(archive.machine(), []); self.assertEqual(self.r2.puts, []); self.assertEqual(self.left(), [])

    def test_a_recording_that_cannot_be_read_waits_and_the_ones_after_it_still_go(self):
        bad = f"{self.h}/recordings/listen-20261117-091012.wav"
        with open(bad, "wb") as f: f.write(b"not a wav file at all, but longer than a header" * 4)
        t = time.time() - 50 * H; os.utime(bad, (t, t))
        self.wav("20261117-101012", age_h=49)
        waiting = archive.machine()
        self.assertEqual(waiting, [bad]); self.assertEqual(self.r2.puts, ["jarvis/fly/20261117/101012.flac"])
        self.assertEqual(self.left(), ["listen-20261117-091012.wav"])   # the good one was verified and went; the bad one stays
        self.assertEqual(self.state()["waiting"], ["listen-20261117-091012.wav"])

    def test_a_file_that_is_not_one_of_listen_pys_is_left_alone(self):
        for name in ("listen-test.wav", "listen-20261116-235758 copy.wav"):
            p = f"{self.h}/recordings/{name}"; shutil.copy(self.wav("20261116-235758", age_h=60), p)
            t = time.time() - 60 * H; os.utime(p, (t, t))
        self.assertEqual(archive.machine(), []); self.assertEqual(len(self.r2.puts), 1)
        self.assertEqual(self.left(), ["listen-20261116-235758 copy.wav", "listen-test.wav"])

    def test_a_flac_left_by_a_run_that_was_killed_is_cleared(self):
        os.makedirs(f"{self.h}/audio/20261117"); open(f"{self.h}/audio/20261117/091012.flac", "wb").close()
        self.wav("20261117-101012"); archive.machine()
        self.assertFalse(os.path.exists(f"{self.h}/audio/20261117/091012.flac"))

    def test_on_the_machine_the_flac_is_packed_off_the_volume(self):
        """A full volume must still be able to upload, or nothing on it could ever be verified and deleted."""
        out = subprocess.run([sys.executable, "-c", "import archive; print(archive.AUDIO); print(archive.RECORDINGS); print(archive.PREFIX)"],
                             cwd=HERE, env={**os.environ, "LOTUS_HOME": "/data"}, capture_output=True, text=True, check=True).stdout.split()
        self.assertFalse(out[0].startswith("/data")); self.assertEqual(out[1:], ["/data/recordings", "jarvis/fly"])

    def test_a_recording_kept_for_r2_is_checked_once_a_run_not_twice(self):
        self.wav("20261116-235758", age_h=49); self.r2.mangle = True; self.free = 10.0
        asked = []
        archive.prune_wavs(archive.finished(), lambda p: asked.append(p) or False)
        self.assertEqual(len(asked), 1)

    def test_a_dry_run_uploads_and_deletes_nothing(self):
        self.wav("20261116-235758", age_h=49); self.wav("20261118-101431", age_h=5)
        self.assertEqual(len(archive.machine(dry=True)), 2)
        self.assertEqual(self.r2.puts, []); self.assertEqual(len(self.left()), 2)
        self.assertFalse(os.path.exists(f"{self.h}/logs/archive.json"))   # and it isn't a run the watchdog counts

    def test_some_r2_keys_missing_deletes_nothing_and_the_watchdog_will_say_so(self):
        self.wav("20261116-235758", age_h=49)
        with mock.patch.object(archive, "client", side_effect=SystemExit("missing R2_BUCKET")), \
             mock.patch.dict(os.environ, {"R2_BUCKET": ""}):
            with self.assertRaises(SystemExit): archive.machine()
            at = self.state()["at"]; time.sleep(0.01)
            with self.assertRaises(SystemExit): archive.machine()
        self.assertEqual(self.left(), ["listen-20261116-235758.wav"])
        self.assertEqual(self.state()["at"], at)   # the first failed run started the clock; no later one moves it

    def test_keys_that_disappear_do_not_turn_into_deleting_by_age(self):
        self.wav("20261117-101012", age_h=5); archive.machine()   # this machine archives: logs/archive.json exists
        self.wav("20261116-235758", age_h=49)
        with mock.patch.dict(os.environ, {k: "" for k in archive.R2_VARS}):
            with self.assertRaises(SystemExit): archive.machine()
        self.assertEqual(len(self.left()), 2)


class DesignPartner(Base):
    """A machine with no R2 keys: its audio stays on it, 48 h, as before."""
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {k: "" for k in archive.R2_VARS}); p.start(); self.addCleanup(p.stop)

    def test_recordings_go_after_48_hours_and_nothing_is_uploaded(self):
        self.wav("20261116-235758", age_h=49); self.wav("20261118-101431", age_h=5)
        archive.machine()
        self.assertEqual(self.left(), ["listen-20261118-101431.wav"]); self.assertEqual(self.r2.puts, [])
        self.assertFalse(os.path.exists(f"{self.h}/logs/archive.json"))   # so its watchdog has no archive to watch

    def test_a_full_volume_frees_the_oldest_finished_hour_never_the_one_being_written(self):
        self.wav("20261118-081431", age_h=5); self.wav("20261118-193359", age_h=0.01); self.free = 100.0
        archive.machine()
        self.assertEqual(self.left(), ["listen-20261118-193359.wav"])


class Mini(Base):
    """The mini's path is unchanged: pack deletes the WAV, finished days upload to jarvis/YYYYMMDD/."""
    def test_pack_upload_prune(self):
        p = self.wav("20261101-101012"); audio = pcm(p)
        with mock.patch.object(archive, "PREFIX", "jarvis"):
            archive.pack()
            self.assertEqual(self.left(), [])
            flac = f"{self.h}/audio/20261101/101012.flac"; self.assertEqual(pcm(flac), audio)
            archive.upload(self.r2, "bucket", "20261101")
            self.assertEqual(list(self.r2.objects), ["jarvis/20261101/101012.flac"])
            archive.prune(self.r2, "bucket")
            self.assertFalse(os.path.exists(flac))

    def test_a_day_r2_did_not_verify_stays(self):
        self.wav("20261101-101012")
        with mock.patch.object(archive, "PREFIX", "jarvis"):
            archive.pack(); self.r2.mangle = True
            archive.upload(self.r2, "bucket", "20261101"); archive.prune(self.r2, "bucket")
        self.assertTrue(os.path.exists(f"{self.h}/audio/20261101/101012.flac"))


class Watchdog(unittest.TestCase):
    """machine/fly_watchdog.py's archive check, from logs/archive.json."""
    def check(self, state, now=1_000_000.0):
        import fly_watchdog
        with tempfile.TemporaryDirectory() as d:
            if state is not None:
                with open(f"{d}/archive.json", "w") as f: json.dump(state, f)
            with mock.patch.object(fly_watchdog, "LOGS", d), mock.patch.dict(os.environ, {"LOTUS_HOME": d}):
                return fly_watchdog.checks(now)["archive"]

    def test_a_machine_without_r2_has_nothing_to_watch(self):
        self.assertTrue(self.check(None)[0])

    def test_a_run_an_hour_ago_with_nothing_waiting_is_fine(self):
        self.assertTrue(self.check({"at": 1_000_000 - H, "waiting": [], "oldest": None})[0])

    def test_no_finished_run_for_three_hours_alarms(self):
        ok, why = self.check({"at": 1_000_000 - 4 * H, "waiting": [], "oldest": None})
        self.assertFalse(ok); self.assertIn("no run has finished for 4 h", why)

    def test_a_recording_waiting_three_hours_alarms(self):
        ok, why = self.check({"at": 1_000_000 - 60, "waiting": ["listen-20261117-101012.wav"], "oldest": 1_000_000 - 4 * H})
        self.assertFalse(ok); self.assertIn("listen-20261117-101012.wav", why)

    def test_a_recording_that_just_finished_and_failed_once_does_not(self):
        self.assertTrue(self.check({"at": 1_000_000 - 60, "waiting": ["listen-20261117-101012.wav"], "oldest": 1_000_000 - 900})[0])


if __name__ == "__main__":
    unittest.main()
