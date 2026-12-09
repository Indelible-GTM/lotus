"""Rules about the repo itself that used to live only in prose (CONTRIBUTING.md, the PR template and the
design docs). Prose drifts; these fail instead. No model, network or key:

    .venv/bin/python -m unittest tests.test_repo_rules
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import ast, os, re, subprocess, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import publish_check

MAC_ONLY = {"mlx_whisper", "sounddevice", "pocket_tts"}   # not installed on Linux CI: import them where they're used
DOCS = re.compile(r"^(docs/[\w-]+\.md|([\w-]+/)*README\.md|CONTRIBUTING\.md)$")

# Unit tests' fixed waits of 0.5 s or more (time.sleep / asyncio.sleep with a number). Five flakes on GitHub's slower
# runners came from these (edd08db, 00b90b9, eece86f, adad3bf, d70eb90). Counted on lotus-launch at 2852f74. This may only
# shrink: wait for what you check.
FIXED_SLEEPS = {
    "tests/test_attendee_copies.py": 1, "tests/test_browser.py": 1, "tests/test_call.py": 3, "tests/test_call_voices.py": 2,
    "tests/test_call_who.py": 1, "tests/test_claude.py": 1, "tests/test_cloud_worker.py": 7, "tests/test_compact.py": 1,
    "tests/test_e2e_rig.py": 1, "tests/test_guest.py": 3, "tests/test_guest_claude.py": 1, "tests/test_jam_repro_relay.py": 1,
    "tests/test_jam_repro_rooms.py": 7, "tests/test_jam_rooms.py": 10, "tests/test_jam_wire.py": 2, "tests/test_judge.py": 1,
    "tests/test_lotusid.py": 1, "tests/test_lotusid_requests.py": 1, "tests/test_owed.py": 2, "tests/test_owner_view.py": 2,
    "tests/test_phone_echo.py": 2, "tests/test_presence.py": 7, "tests/test_relay.py": 4, "tests/test_routines.py": 1,
    "tests/test_signin.py": 1, "tests/test_solo.py": 1, "tests/test_team_room.py": 1, "tests/test_unheard.py": 5,
    "tests/test_visits.py": 15, "tests/test_voicepick.py": 1,
}

# Existing citations may only shrink. These doc names also let the public repo check the citations it inherited.
PRIVATE_DOCS = {"docs/" + name for name in ("managed.md", "codex-brain.md")}
PRIVATE_DOC_CITES = {
    "CONTRIBUTING.md": 1,   # it says what the others point to
    "about.py": 1, "brain_shell.py": 1, "codex_brain.py": 1, "codex_worker.py": 1, "docs/architecture.md": 2, "docs/room.md": 2,
    "invitecheck.py": 1, "judge.py": 1, "keys.py": 1, "listener.py": 5, "presence.py": 1, "recall.py": 1, "relay/fly.toml": 1,
    "routines.py": 1, "scripts/voice_bakeoff.py": 1, "service.py": 1, "speaker.py": 2, "tests/test_claude.py": 1,
    "tests/test_codex.py": 1, "tests/test_routines.py": 1, "tests/test_small_room.py": 1, "tests/test_teammate.py": 1,
    "tests/test_tools.py": 1, "tests/test_visits.py": 1, "tests/test_voice_lines.py": 1, "tools.py": 1, "tts.py": 4,
    "visits.py": 1, "voicepick.py": 1, "worker_live.py": 1,
}

SITE_FILES = re.compile(r"lotusid/(web/static/.*\.mp3|us_ranges\.txt\.gz)")   # the private repo's website: its sounds and its address list

# These docs tell what was removed.
REMOVED_NAMES = {
    ("docs/" + "codex-brain.md", "LOTUS_MIC"),
    ("docs/" + "rename-to-lotus.md", "listen.NAMES"),
}


def tracked():
    r = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True)
    if r.returncode: raise unittest.SkipTest("not a git checkout")
    return [f for f in r.stdout.split("\0") if os.path.isfile(os.path.join(ROOT, f))]


def excluded():
    """private/export-exclude.txt: what the public repo leaves out. The public repo has no private/, so nothing."""
    p = os.path.join(ROOT, "private", "export-exclude.txt")
    if not os.path.exists(p): return []
    with open(p) as f: return [l.strip() for l in f if l.strip() and not l.lstrip().startswith("#")]


def ships(f, ex):
    return not any(f == e or (e.endswith("/") and f.startswith(e)) for e in ex)


def read(f):
    with open(os.path.join(ROOT, f), encoding="utf-8", errors="replace") as fh: return fh.read()


def line_of(m):
    return m.string.count("\n", 0, m.start()) + 1


def guarded(n):
    """Whether a try survives a missing module."""
    return isinstance(n, (ast.Try, ast.TryStar)) and any(h.type is None or {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}
                                                         & {x.id for x in ast.walk(h.type) if isinstance(x, ast.Name)} for h in n.handlers)


def imports(nodes, functions=False, guards=True):
    """Imports that run as the module loads, or in its functions too; not those in a guarded try, unless guards=False."""
    for n in nodes:
        if isinstance(n, ast.Import): yield n.lineno, [a.name.split(".")[0] for a in n.names]
        elif isinstance(n, ast.ImportFrom) and not n.level: yield n.lineno, [(n.module or "").split(".")[0]]
        elif not functions and isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)): continue
        elif guards and guarded(n): yield from imports(n.handlers + n.orelse + n.finalbody, functions, guards)
        else: yield from imports(ast.iter_child_nodes(n), functions, guards)


def over_limit(bad, f, lines, limit, what, remedy):
    if len(lines) > limit:
        excess = ", ".join(map(str, lines[limit:]))
        bad.append(f"{f}:{excess} has {len(lines)} {what} (limit {limit}): {remedy}")


class Rules(unittest.TestCase):
    maxDiff = None

    def test_mac_only_packages_are_imported_where_they_are_used(self):
        """CI runs on Linux without them (ci.yml), so a top-level import breaks every test that imports the module."""
        bad = []
        for f in tracked():
            if not f.endswith(".py"): continue
            for line, mods in imports(ast.parse(read(f)).body):
                if MAC_ONLY & set(mods): bad.append(f"{f}:{line} imports {mods} at the top: import it inside the function")
        self.assertEqual(bad, [])

    def test_files_that_never_ship_are_never_tracked(self):
        """Recordings, voiceprints, .env files, logs (publish_check.NEVER), in either repo."""
        bad = [f"{f} must never ship: remove it from Git" for f in tracked() if publish_check.NEVER.search(f)
               and f not in publish_check.SHIPS and not SITE_FILES.fullmatch(f)]
        self.assertEqual(bad, [])

    def test_public_code_never_imports_a_private_folder(self):
        """The export drops lotusid/, cloud/, support/, portal/, builder/: a public file importing one breaks the public
        repo (a test of one must sit in an excluded file, or import it inside try and skip; code may not import one at all)."""
        ex = excluded()
        private = {e.rstrip("/") for e in ex if e.endswith("/") and "/" not in e.rstrip("/")} - {"private"}
        bad = []
        for f in tracked():
            if not f.endswith(".py") or not ships(f, ex): continue
            for line, mods in imports(ast.parse(read(f)).body, functions=True, guards=f.startswith("tests/")):
                if private & set(mods):
                    bad.append(f"{f}:{line} imports private {mods}: exclude the file (a test may guard the import with try/except ImportError)")
        self.assertEqual(bad, [])

    def test_public_files_cite_no_private_doc(self):
        """In the public repo such a citation leads nowhere: say it in the code, or cite a public doc."""
        ex = excluded()
        docs = [e for e in ex if e.endswith(".md")] if ex else sorted(PRIVATE_DOCS)
        bad = []
        for f in tracked():
            if not ships(f, ex): continue
            lines = [i for i, line in enumerate(read(f).splitlines(), 1) for d in docs for _ in range(line.count(d))]
            over_limit(bad, f, lines, PRIVATE_DOC_CITES.get(f, 0), "private doc citations", "say it here or cite a public doc")
        self.assertEqual(bad, [])

    def test_unit_tests_add_no_fixed_sleeps(self):
        bad = []
        for f in tracked():
            if not re.fullmatch(r"tests/test_\w+\.py", f): continue
            lines = sorted(c.lineno for c in ast.walk(ast.parse(read(f))) if isinstance(c, ast.Call)
                           and "sleep" in (getattr(c.func, "attr", None), getattr(c.func, "id", None)) and c.args and isinstance(c.args[0], ast.Constant)
                           and isinstance(c.args[0].value, (int, float)) and c.args[0].value >= 0.5)
            over_limit(bad, f, lines, FIXED_SLEEPS.get(f, 0), "fixed sleeps of 0.5 s or more", "wait for the condition")
        self.assertEqual(bad, [])

    def test_a_mentioned_doc_exists(self):
        """A doc that was deleted or renamed leaves no pointer behind."""
        files = tracked()
        here = set(files) | {f[f.index("/") + 1:] for f in files if "/docs/" in f}   # firmware's docs/ too
        if not excluded(): here |= PRIVATE_DOCS
        bad = []
        for f in files:
            if f.endswith((".py", ".js", ".sh", ".html", ".md", ".sql", ".yml", ".txt", ".h", ".cpp", ".example")) or "Dockerfile" in f:
                s = read(f)
                for m in re.finditer(r"(?<![\w/.-])docs/[\w-]+\.md\b", s):   # not another site's docs/
                    if m[0] not in here:
                        bad.append(f"{f}:{line_of(m)} mentions missing {m[0]}: update or remove the path")
        self.assertEqual(bad, [])

    def test_a_cited_section_exists(self):
        """`docs/<name>.md, "Heading"` in code must name a heading or a bold lead in that doc, so a reader can find it."""
        files, private_repo = tracked(), bool(excluded())
        leads = {}
        for f in files:
            if DOCS.match(f):
                text = read(f)
                found = re.findall(r"^#+\s*(.+)$", text, re.M) + re.findall(r"^\s*(?:- )?\*\*(.+?)\*\*", text, re.M)
                leads[f] = [" ".join(x.lower().split()) for x in found]
        cite = re.compile(r'(docs/[\w-]+\.md|README\.md)[,;:]?\s*(?:section\s*)?"([A-Z][^"$;=(){}<>\\]{2,90})"')
        bad = []
        for f in files:
            if not f.endswith((".py", ".js", ".sh", ".html", ".md")): continue
            s = re.sub(r"\n[^\S\n]*(#|//|\*)?[^\S\n]*", "\n", read(f))
            for m in cite.finditer(s):
                doc, name = m.group(1), " ".join(m.group(2).lower().split())
                if doc == "README.md": doc = os.path.normpath(os.path.join(os.path.dirname(f), doc))   # its own folder's
                if doc not in leads:   # the public repo hasn't the private docs; here every cited doc must exist
                    if private_repo and not os.path.exists(os.path.join(ROOT, doc)):
                        bad.append(f"{f}:{line_of(m)} cites missing {doc}: update or remove the citation")
                    continue
                if not any(name in x for x in leads[doc]):
                    bad.append(f'{f}:{line_of(m)} cites {doc}, "{" ".join(m[2].split())}": use a current heading or bold lead')
        self.assertEqual(bad, [])

    def test_code_names_in_docs_exist(self):
        """A `module.name` a doc points at is defined in module.py, and an env var it names is read somewhere."""
        files = tracked()
        rules = os.path.relpath(__file__, ROOT)
        files_for_code = [f for f in files if f != rules]   # the exceptions here aren't evidence that a name exists
        code = "\n".join(read(f) for f in files_for_code if f.endswith((".py", ".sh", ".js")) or f == ".env.example")
        env = set(re.findall(r"\bLOTUS_\w+", code))
        bad = []
        for f in files:
            if not DOCS.match(f): continue
            text = read(f)
            for m in re.finditer(r"`(\w+)\.([A-Za-z_]\w*(?:\.\w+)*)`", text):
                mod, name = m.groups()
                if (f, f"{mod}.{name}") in REMOVED_NAMES: continue
                if name.split(".")[-1] in ("py", "md", "sh", "json", "txt", "npz", "log", "jsonl", "env", "html", "js"): continue
                if mod + ".py" not in files or f'"{name.split(".")[-1]}"' in code: continue   # a JSON field, not a name
                if not defined(ast.parse(read(mod + ".py")), name):
                    bad.append(f"{f}:{line_of(m)} names `{mod}.{name}`: cite a name defined in {mod}.py")
            for m in re.finditer(r"\bLOTUS_[A-Z0-9_]*[A-Z0-9]\b", text):
                var = m[0]
                if (f, var) not in REMOVED_NAMES and var not in env:
                    bad.append(f"{f}:{line_of(m)} names {var}: cite an environment variable the code reads")
        self.assertEqual(bad, [])


def defined(tree, dotted):
    """Whether module-level `dotted` (a.b.c) is defined: a def, class or assignment, or a class's self.x attribute."""
    if "." not in dotted:   # `module.name` may be shorthand for a method or nested name: defined anywhere in the module
        return any(getattr(n, "name", None) == dotted or (isinstance(n, ast.Name) and n.id == dotted and isinstance(n.ctx, ast.Store))
                   or (isinstance(n, ast.Attribute) and n.attr == dotted and isinstance(n.ctx, ast.Store)) for n in ast.walk(tree))
    scope, cls = tree.body, None
    for part in dotted.split("."):
        hit = None
        if cls and any(isinstance(n, ast.Attribute) and n.attr == part and isinstance(n.value, ast.Name) and n.value.id == "self"
                       and isinstance(n.ctx, ast.Store) for n in ast.walk(cls)): return True
        for n in scope:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == part: hit = n
            elif isinstance(n, (ast.Assign, ast.AnnAssign)):
                for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                    if part in [e.id for e in getattr(t, "elts", [t]) if isinstance(e, ast.Name)]: hit = n
        if hit is None: return False
        scope, cls = getattr(hit, "body", []), hit if isinstance(hit, ast.ClassDef) else None
    return True


if __name__ == "__main__":
    unittest.main()
