"""The diagnostics bundle: what this machine hands to support when the person presses "Send diagnostics" on the setup
page, and nothing else. Nothing leaves the machine without that press, and the page shows what will be sent first.

Standard library only, so the service and `wizard.py` (which must run without the venv) can import it.

    import diagnostics
    b = diagnostics.make(doctor=checks, log_lines=lines, known_secrets=env_values, signin="codex-chatgpt",
                         connectors=[{"name": "Gmail", "present": True}], lotus_version="lotus-2fc4713")
    text = diagnostics.to_text(b)   # copy it for the person to paste (or attach) in the support channel

Whoever answers support reads it back with from_text(), which checks it and scrubs it of secrets again.

The bundle (schema 1), a JSON object of at most 256 kB:
- schema: 1. sent_at: ISO time (UTC). lotus_version: a string.
- os: {name, version, arch, python}, from os_info().
- signin: which sign-in is active: "codex-chatgpt", "claude-login", "api-key" or "none". Never the account itself.
- connectors: [{name, present}], what the signed-in account's connector check found.
- doctor: `wizard.py doctor --json`'s list as is: [{id, ok, message, fix}], ok true, false (won't run) or null (missing
  something).
- service: other small facts the setup page knows (relay state, the setup page's address), a flat object.
- logs: the last 200 log lines, through prepare_logs().

Two things are removed before anything leaves the machine:
- Secrets. Every value from lotus.env and the device token, by exact match (pass them as known_secrets: a board key is
  bare hex, which no pattern would catch). Then anything shaped like a key or token, email addresses, and the user
  name in /Users/<name>.
- The room. Logs hold what people said, what Lotus said, workers' briefs and reports, call titles, guests' names. The
  filter fails closed: a line keeps its words only if it has a known shape (fixed-wording status lines, tracebacks,
  start-up lines). A heard line keeps its time and kind ("a line was heard: named, 6 words, 0.61/0.12, 2.1s"); a status
  line "(worker done: ...)" keeps its lower-case kind and a word count; anything else is dropped and counted ("[3 lines
  removed]"). A service's own lines survive when they look like "HH:MM:SS service: ..." (or relay:, setup:, doctor:,
  bridge:) and must never carry speech.
"""
from __future__ import annotations

import datetime, json, platform, re

SCHEMA = 1
LOG_LINES = 200
MAX_BYTES = 256_000        # the whole bundle, as JSON
MAX_CHECKS = 80
SIGNINS = ("codex-chatgpt", "claude-login", "api-key", "none")

# Kept in step with scripts/publish_check.py's SECRETS (tests/test_diagnostics.py checks each of those is here too).
SECRET_PATTERNS = [
    r"sk-ant-[A-Za-z0-9_-]{20,}", r"\bsk-[A-Za-z0-9]{32,}", r"\bgsk_[A-Za-z0-9]{20,}", r"\bAKIA[0-9A-Z]{16}\b",
    r"\bghp_[A-Za-z0-9]{30,}", r"github_pat_[A-Za-z0-9_]{20,}", r"\bxox[abposr]-[0-9A-Za-z-]{10,}", r"\bdp\.(st|pt|sa|ct)\.[A-Za-z0-9_]{20,}",
    r"eyJhbGciOi[A-Za-z0-9_.-]{40,}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"\bsb_secret_[A-Za-z0-9]{10,}", r"\btskey-[A-Za-z0-9-]{10,}",
    r"\bjpx_[A-Za-z0-9]{16,}", r"FlyV1 [A-Za-z0-9+/=]{20,}", r'"private_key"\s*:\s*"-----BEGIN',
    r"\bsk-proj-[A-Za-z0-9_-]{20,}", r"\bsk_live_[A-Za-z0-9]{10,}", r"\bya29\.[A-Za-z0-9_-]{20,}", r"\bAIza[0-9A-Za-z_-]{30,}",
]
_SECRETS = re.compile("|".join(f"(?:{p})" for p in SECRET_PATTERNS))
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_QUERY = re.compile(r"(?i)([?&;](?:key|token|access_token|refresh_token|secret|password|code|sig|signature|auth)=)[^&\s\"'<>]+")
_NAMED = re.compile(r"(?i)\b([A-Z0-9_]*(?:api[_-]?key|token|secret|password|passwd|authorization|cookie|board_key)[A-Z0-9_]*)"
                    r"([\"']?\s*[:=]\s*)([\"']?)[^\s\"',;}]{6,}")
_LONG = re.compile(r"\b(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{40,}\b|\b[0-9a-fA-F]{32,}\b")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_HOME = re.compile(r"(/Users/|/home/)[^/\s\"']+")


def scrub(text, known=(), emails=True):
    """Text with secrets, email addresses and the home folder's user name taken out. `known`: exact values to remove
    (lotus.env's values, the device token); values shorter than 6 characters are left, as they'd match everywhere.
    emails=False keeps addresses (a chat message where the person gives theirs for the reply)."""
    if not isinstance(text, str): text = str(text)
    for v in sorted({k for k in known if isinstance(k, str) and len(k) >= 6}, key=len, reverse=True):
        text = text.replace(v, "<secret>")
    text = _SECRETS.sub("<secret>", text)
    text = _BEARER.sub(r"\1 <secret>", text)
    text = _QUERY.sub(r"\1<secret>", text)
    text = _NAMED.sub(r"\1\2\3<secret>", text)
    text = _LONG.sub("<secret>", text)
    if emails: text = _EMAIL.sub("<email>", text)
    return _HOME.sub(r"\1<user>", text)


# ------------------------------------------------------------------ the room's words

# A heard line, as listen.py prints it: "10:02:03 Ana    what's on my calendar   [0.61/0.12, 2.1s]  (0.9s after the pause)"
_HEARD = re.compile(r"^(\d\d:\d\d:\d\d) (.*?)\s{3}\[([^\[\]]*), (\d+(?:\.\d+)?)s\](.*)$")
_AFTER = re.compile(r"^\s*\(\d+(?:\.\d+)?s after the pause\)\s*$")
# Lines kept whole: fixed wording, numbers and code, never names or what was said.
_WHOLE = re.compile(
    r"^(\s{9}\d\d:\d\d:\d\d\.\d+ \((?:sent to|Lotus starts|Lotus starts)"
    r"|\s{9}\((?:timing, ms from|gate: waking|the session compacted itself at \d|Groq: \d+ of the day|no TYPESAFE_API_KEY"
    r"|no GOOGLE_APPLICATION_CREDENTIALS|(?:Jarvis|Lotus)'s day \S+: |echo: (?:Jarvis|Lotus) heard itself|own voice: the page|talk-over ignored"
    r"|talked over: (?:Jarvis|Lotus) stops|someone was talking as (?:Jarvis|Lotus) began|cut off as it began"
    r"|nothing from Opus for \d|still stuck after|(?:Jarvis|Lotus)'s session ended|swapped in the compacted|compacting a copy)"
    r"|\d\d:\d\d:\d\d (?:service|relay|setup|doctor|bridge): "                 # the Mac service's own lines
    r"|=== conversation \d+ (?:opens|over) at \d\d:\d\d:\d\d$"
    r"|Traceback \(most recent call last\):$|\s{2}File \"[^\"]*\", line \d+|During handling of the above exception"
    r"|The above exception was the direct cause"
    r"|listening on .{0,80} \(Ctrl-C to stop\); conversations end after \d+s of silence$|Whisper: [\w ./()-]{1,120}$"
    r"|the board is back after [\d.]+ min$|the board isn't on USB; waiting for it \(logs/board\.json\)$"
    r"|the mic gives only silence: allow your terminal app in System Settings)")
# A status line "         (kind: details)" whose kind is one of these: the kind stays, an exception's type stays, the
# details become a word count. Any other status line ("(call Standup: ...)", "(Guest 2 is Ana ...)") is dropped.
_STATUS = re.compile(r"^(\s{9}\()(worker \w+|session error|compaction not used|gate failed|Groq failed|STT failed|\w+ watch error, carrying on"
                     r"|couldn't save the worker list|couldn't read workers' reports for the swap|(?:NOT )?stored [\w-]+ in the transcript store"
                     r"|muted, not said|on a call, not said|held back, they kept talking|not said, someone was talking as it began"
                     r"|stopped|not spoken|call (?:start|end)|calendars failed|fireflies failed|Fireflies invite failed|Slack post failed"
                     r"|couldn't send the LED state|own voice)(?:: ?|$)(.*?)\)?$")
# An exception's own line ("ValueError: what it said"): the type stays, the message becomes a word count.
_EXCEPTION = re.compile(r"^([\w.]+(?:Error|Exception|Warning|Interrupt|Exit)\w*)(?::(.*))?$")
_ERROR_TYPE = re.compile(r"^([A-Z]\w*(?:Error|Exception|Timeout|Exit)\w*)\b:?")
# Lines that are what was said or asked: the kind is kept, the words go.
_SAID = re.compile(r"^(\s*(?:(?:JARVIS|LOTUS) SAID|-> worker(?: \([\w.-]*\))?|-> stops worker|WRAP-UP|brief"
                   r"|\d\d:\d\d:\d\d (?:recall|call))):?(.*)$")
_CODE = re.compile(r"^\s{4}\S")   # the source line under a traceback's File "..." line


def _removed(n, unit):
    return f"[{n} {unit}{'s' if n != 1 else ''} removed]"


def _details(tail):
    """An exception's type, if the details start with one, then how many words were taken out."""
    err = _ERROR_TYPE.match(tail.strip())
    rest = tail.strip()[err.end():] if err else tail
    return " ".join(([err.group(1)] if err else []) + ([_removed(len(rest.split()), "word")] if rest.strip() else []))


def redact_room(lines):
    """Log lines with what was said in the room taken out (see the module's docstring). Fails closed: a line keeps its
    words only if it has a shape listed above; any other line is dropped, and runs of them are counted."""
    out, dropped, prev = [], 0, ""
    for ln in lines:
        ln = ln.rstrip("\n")
        kept = None
        if m := _HEARD.match(ln):
            t, rest, scores, dur, after = m.groups()
            who = "Unknown" if rest.lstrip().startswith("Unknown") else "named"
            kept = (f"{t} [a line was heard: {who}, {len(rest.split()) - 1} words, {scores}, {dur}s]"
                    + (" " + after.strip() if _AFTER.match(after) else ""))
        elif _WHOLE.match(ln) or (_CODE.match(ln) and prev.lstrip().startswith('File "')):
            kept = ln
        elif m := _EXCEPTION.match(ln):
            kept = m.group(1) + (": " + _details(m.group(2)) if (m.group(2) or "").strip() else "")
        elif m := _SAID.match(ln):
            kept = m.group(1) + (": " + _details(m.group(2)) if m.group(2).strip() else "")
        elif m := _STATUS.match(ln):
            indent, kind, tail = m.groups()
            kept = f"{indent}{kind}" + (": " + _details(tail) if tail.strip() else "") + ")"
        prev = ln
        if kept is None:
            dropped += bool(ln.strip())
            continue
        if dropped: out.append(_removed(dropped, "line"))
        dropped = 0
        out.append(kept)
    return out + ([_removed(dropped, "line")] if dropped else [])


def prepare_logs(lines, known=(), keep=LOG_LINES):
    """The last `keep` log lines, with the room's words and every secret taken out, each cut to 400 characters."""
    lines = [l for l in (lines or []) if isinstance(l, str)]
    return [scrub(l, known)[:400] for l in redact_room(lines[-keep * 3:])][-keep:]


# ------------------------------------------------------------------ build (on the Mac) and check (on the server)

def os_info():
    mac = platform.mac_ver()[0]
    return {"name": "macOS" if mac else platform.system(), "version": mac or platform.release(),
            "arch": platform.machine(), "python": platform.python_version()}


def make(doctor, log_lines, known_secrets=(), *, lotus_version, signin, connectors=(), service=None, os=None, sent_at=None):
    """The bundle (a dict, ready for json.dumps). doctor: `wizard.py doctor --json`'s list of {id, ok, message, fix};
    connectors: [{"name", "present"}]; service: any other small facts the setup page knows (relay connected, port, ...)."""
    if signin not in SIGNINS: raise ValueError(f"signin must be one of {', '.join(SIGNINS)}")
    if not all(isinstance(c, dict) and isinstance(c.get("id"), str) for c in doctor): raise ValueError("each doctor check needs an id")
    b = {"schema": SCHEMA, "sent_at": sent_at or datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
         "lotus_version": lotus_version, "os": os or os_info(), "signin": signin,
         "connectors": list(connectors), "doctor": list(doctor), "service": service or {},
         "logs": prepare_logs(log_lines, known_secrets)}
    clean, errors = validate(b, known_secrets)
    if errors: raise ValueError("; ".join(errors))
    return clean


def _small(v, known=(), depth=0):
    """A JSON value with every string scrubbed and cut, and nothing deeper than 3 levels."""
    if isinstance(v, str): return scrub(v, known)[:1000]
    if v is None or isinstance(v, (int, float)): return v
    if depth >= 3: return None
    if isinstance(v, dict): return {scrub(k, known)[:60]: _small(x, known, depth + 1) for k, x in list(v.items())[:40]}
    if isinstance(v, list): return [_small(x, known, depth + 1) for x in v[:80]]
    return scrub(v, known)[:200]


def _field(b, key, kind):
    v = b.get(key)
    return v if isinstance(v, kind) else kind()


def validate(b, known=()):
    """(bundle, errors): the bundle normalised and scrubbed of secrets again, or the reasons it isn't one. Lenient on
    purpose, so a newer Mac's bundle still reads: only its shape, size and schema can fail it. It doesn't run the room
    filter again: that runs once, on the machine that has the log (make())."""
    if not isinstance(b, dict): return None, ["not a JSON object"]
    if len(json.dumps(b, default=str)) > MAX_BYTES: return None, [f"bigger than {MAX_BYTES // 1000} kB"]
    if b.get("schema") != SCHEMA: return None, [f"schema must be {SCHEMA}"]
    checks = [{"id": scrub(c["id"], known)[:60], "ok": c["ok"] if c.get("ok") is True or c.get("ok") is False else None,
               "message": scrub(c.get("message") or "", known)[:500], "fix": scrub(c.get("fix") or "", known)[:500]}
              for c in _field(b, "doctor", list)[:MAX_CHECKS] if isinstance(c, dict) and isinstance(c.get("id"), str)]
    return {"schema": SCHEMA, "sent_at": scrub(b.get("sent_at") or "", known)[:40],
            "lotus_version": scrub(b.get("lotus_version") or "unknown", known)[:80],
            "os": _small(_field(b, "os", dict), known),
            "signin": scrub(b.get("signin") or "unknown", known)[:40],
            "connectors": [{"name": scrub(c["name"], known)[:60], "present": bool(c.get("present"))}
                           for c in _field(b, "connectors", list)[:40] if isinstance(c, dict) and c.get("name")],
            "doctor": checks,
            "service": _small(_field(b, "service", dict), known),
            "logs": [scrub(l, known)[:400] for l in _field(b, "logs", list)[-LOG_LINES:] if isinstance(l, str)]}, []


def summary(b):
    """A few plain lines: what's wrong first. For the support agent and the human hand-off."""
    bad = [c for c in b["doctor"] if c["ok"] is False]
    warn = [c for c in b["doctor"] if c["ok"] is None]
    o = b.get("os") or {}
    lines = [f"Lotus {b['lotus_version']} on {o.get('name', '?')} {o.get('version', '')} ({o.get('arch', '?')}), sign-in: {b['signin']}",
             "Connectors: " + (", ".join(f"{c['name']} {'yes' if c['present'] else 'no'}" for c in b["connectors"]) or "none reported")]
    lines += [f"FAILING {c['id']}: {c['message']}" + (f" (fix: {c['fix']})" if c["fix"] else "") for c in bad]
    lines += [f"warning {c['id']}: {c['message']}" for c in warn]
    if not bad: lines.append(f"All {len(b['doctor'])} checks pass" + (f" ({len(warn)} warnings)" if warn else ""))
    return "\n".join(lines)


# ------------------------------------------------------------------ as text, for pasting into a chat

MARK = "LOTUS DIAGNOSTICS"


def to_text(b):
    """The bundle as one block of text to paste (or attach) in the support channel."""
    return f"{MARK} v{SCHEMA} (paste all of this into the Lotus support channel)\n" + json.dumps(b, separators=(",", ":"))


def from_text(text):
    """The bundle in a pasted message or attached file (to_text's block, with or without code fences), checked and
    scrubbed again; None if there isn't one."""
    if not isinstance(text, str) or MARK not in text: return None
    body = text[text.index(MARK):]
    i, j = body.find("{"), body.rfind("}")
    if i < 0 or j < i: return None
    try:
        b, errors = validate(json.loads(body[i:j + 1]))
    except (ValueError, RecursionError): return None      # not JSON, or nested deep enough to blow the stack
    return None if errors else b
