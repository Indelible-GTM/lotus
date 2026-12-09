#!/usr/bin/env python3
"""Fail closed if a tree about to be published holds private material.

    python3 scripts/publish_check.py <dir> [--terms private/forbidden.txt]

Checks every file under <dir>, whole (in a binary one, its runs of readable characters), its name and where a link points, for:
- secret-shaped strings (API keys and tokens of the services Lotus uses, private keys, JWTs);
- Tailscale and private-network addresses (the CGNAT range Tailscale uses, 192.168.x.x, 172.16-31.x.x, 10.x.x.x), except documentation ones;
- the deployment's own words: one case-insensitive regex per line in the terms file (people, clients, channels, domains).
  The terms file lives in the private repo (private/forbidden.txt), so the list itself is never published.
  A line "allow <exact phrase>" in it is a phrase that may appear (the legal name in NOTICE's copyright line): it is
  taken out of each line before the words are checked, so the rest of the line still is.
Also refuses files that should never ship (.env, voiceprints, recordings, logs, and archives, which it can't look inside). Exit 1 with a list of hits, else 0.
For a second opinion run gitleaks too (`gitleaks dir <dir>`).
"""
import os, re, sys

SECRETS = [
    r"sk-ant-[A-Za-z0-9_-]{20,}", r"\bsk-[A-Za-z0-9]{32,}", r"\bgsk_[A-Za-z0-9]{20,}", r"\bAKIA[0-9A-Z]{16}\b",
    r"\bghp_[A-Za-z0-9]{30,}", r"github_pat_[A-Za-z0-9_]{20,}", r"\bxox[abposr]-[0-9A-Za-z-]{10,}", r"\bdp\.(st|pt|sa|ct)\.[A-Za-z0-9_]{20,}",
    r"eyJhbGciOi[A-Za-z0-9_.-]{40,}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"\bsb_secret_[A-Za-z0-9]{10,}", r"\btskey-[A-Za-z0-9-]{10,}",
    r"\bjpx_[A-Za-z0-9]{16,}", r"FlyV1 [A-Za-z0-9+/=]{20,}", r'"private_key"\s*:\s*"-----BEGIN',
]
ADDRESSES = r"\b(100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3})\b"
DOC_ADDRESSES = {"100.64.0.10", "192.168.1.10", "10.0.0.1"}   # placeholders the docs may use
NEVER = re.compile(r"(^|/)(logs/.*|data/team\.json|\.env(?!\.example$)(\..*)?|lotus\.env|jarvis\.env|.*\.npz|.*\.wav|.*\.flac|.*\.m4a|.*\.mp3|.*\.ogg|.*\.opus|.*\.pcm|.*\.(zip|gz|tgz|tar|xz|bz2|7z)|lines-\d+\.jsonl|session-\d+\.txt|credentials\.json|devices\.json)$", re.I)
SHIPS = {"firmware/src/selftest_clip.pcm"}   # the firmware's own test sound, from the public project it comes from
SKIP_DIRS = {".git"}   # everything else is committed, so everything else is checked


def text(path):
    if os.path.islink(path): return os.readlink(path)
    with open(path, "rb") as f: b = f.read()   # one that can't be read stops the check
    if b"\0" in b:   # a picture's metadata, say; without its zero bytes too, for UTF-16
        return "\n".join(r.decode() for x in (b, b.replace(b"\0", b"")) for r in re.findall(rb"[\x20-\x7e]{4,}", x))
    return b.decode("utf-8", "replace")


def check(root, terms, allow=()):
    hits = []
    secrets = [(p, re.compile(p)) for p in SECRETS]
    words = [(t, re.compile(t, re.I)) for t in terms]
    addr = re.compile(ADDRESSES)
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        for name in files + [x for x in dirs if os.path.islink(os.path.join(d, x))]:
            path = os.path.join(d, name); rel = os.path.relpath(path, root)
            if NEVER.search(rel) and rel not in SHIPS: hits.append(f"{rel}: a file that never ships"); continue
            for n, line in enumerate([rel, *text(path).splitlines()]):   # 0: its name
                said = line.replace("_", " ")   # ana_notes is two words
                for a in allow: said = said.replace(a, "")
                for label, r in secrets + words:
                    if r.search(line if (label, r) in secrets else said): hits.append(f"{rel}:{n}: /{label}/: {line.strip()[:120]}")
                for m in addr.finditer(line):
                    if m.group(0) not in DOC_ADDRESSES: hits.append(f"{rel}:{n}: private address {m.group(0)}")
    return hits


def main():
    args = sys.argv[1:]
    if not args: sys.exit(__doc__)
    root = args[0]
    if not os.path.isdir(root): sys.exit(f"{root} isn't a folder: nothing checked")
    tf = args[args.index("--terms") + 1] if "--terms" in args else None
    lines = [l.strip() for l in open(tf) if l.strip() and not l.startswith("#")] if tf else []
    allow = [l[len("allow "):] for l in lines if l.startswith("allow ")]
    terms = [l for l in lines if not l.startswith("allow ")]
    hits = check(root, terms, allow)
    for h in hits: print(h)
    print(f"{len(hits)} problem{'s' if len(hits) != 1 else ''} in {root}" + ("" if tf else " (no terms file: secrets and addresses only)"))
    sys.exit(1 if hits else 0)


if __name__ == "__main__":
    main()
