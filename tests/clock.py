"""For tests that place lines hours back in "today": Lotus's day starts at 4 am (listener.day), so before 8 they'd be yesterday's."""
import functools, os, time


def afternoon(test):
    """The test, in a time zone where it's between 3 and 4 pm now, whatever the computer's own."""
    @functools.wraps(test)
    def run(*a, **kw):
        was, ahead = os.environ.get("TZ"), (15 - time.gmtime().tm_hour + 12) % 24 - 12
        os.environ["TZ"] = f"TST{-ahead}"; time.tzset()   # POSIX: hours west of UTC
        try: return test(*a, **kw)
        finally:
            if was is None: del os.environ["TZ"]
            else: os.environ["TZ"] = was
            time.tzset()
    return run
