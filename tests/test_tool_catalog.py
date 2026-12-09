"""tool_catalog.py: the "Connect your tools" tiles. What the page gets never says how the machine runs a sign-in, every
link is https, and every key tile's fields are names keys.py takes and hands to the workers. Values are made up.

    .venv/bin/python -m unittest tests.test_tool_catalog
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import json, os, re, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import codex_worker, keys, screen, tool_catalog

# Words a hosted person never reads on the page: they connect apps, sign in, and save keys
JARGON = re.compile(r"(?i)api key|\bmcp\b|connector|install")


def contrast_with_white(color):
    def channel(c):
        c = int(c, 16) / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(color[i:i + 2]) for i in (1, 3, 5))
    return 1.05 / (0.2126 * r + 0.7152 * g + 0.0722 * b + 0.05)


class Catalog(unittest.TestCase):
    def test_the_page_never_gets_how_a_sign_in_runs(self):
        sent = json.dumps(tool_catalog.public())
        for t in tool_catalog.public(): self.assertFalse({"argv", "env"} & set(t), t["id"])
        for word in ("GH_PROMPT_DISABLED", '"auth", "login"'): self.assertNotIn(word, sent)
        self.assertEqual([t["id"] for t in tool_catalog.public()], [t["id"] for t in tool_catalog.TILES])   # grid order
        argv, env = tool_catalog.signin("github")
        self.assertEqual((argv[:3], env), (["gh", "auth", "login"], {"GH_PROMPT_DISABLED": "1", "GH_TOKEN": "", "GITHUB_TOKEN": ""}))
        for other in ("gmail", "openai", "nope", "", None): self.assertIsNone(tool_catalog.signin(other))

    def test_tiles(self):
        ids = [t["id"] for t in tool_catalog.TILES]
        self.assertEqual(len(ids), len(set(ids)))
        for t in tool_catalog.TILES:
            self.assertIn(t["via"], ("app", "cli", "key"), t["id"])
            self.assertRegex(t["color"], r"^#[0-9A-F]{6}$", t["id"])
            self.assertGreaterEqual(contrast_with_white(t["color"]), 3, t["id"])   # white letters stay readable
            self.assertEqual(screen.tool_name(t["id"]), t["id"])   # the signin card and the signed-in record keep the id
            if t["via"] == "app": self.assertTrue(t["apps"], t["id"])
            if t["via"] == "cli": self.assertEqual(t["bin"], t["argv"][0])

    def test_every_link_is_https(self):
        links = [u for t in tool_catalog.TILES for u in (t.get("claude"), t.get("where")) if u] + list(tool_catalog.SETTINGS.values())
        self.assertTrue(links)
        for u in links: self.assertTrue(screen.link(u), u)
        for t in tool_catalog.TILES:
            if t.get("claude"): self.assertRegex(t["claude"], r"^https://claude\.ai/directory/[0-9a-f-]{36}$")

    def test_the_plans_settings_pages_match_the_workers(self):
        self.assertEqual(tool_catalog.SETTINGS, codex_worker.SETTINGS)

    def test_what_the_page_shows_is_plain(self):
        for t in tool_catalog.public():
            shown = [t["name"], *t.get("steps", []), *(f["label"] for f in t.get("fields", []))]
            for s in shown: self.assertNotRegex(s, JARGON, t["id"])


class KeyTiles(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        for p in (mock.patch.object(keys, "FILE", os.path.join(d, "keys.json")),
                  mock.patch.object(keys, "SHARED_FILE", os.path.join(d, "shared-keys.json")),
                  mock.patch.object(screen, "DIR", os.path.join(d, "screen"))):
            p.start(); self.addCleanup(p.stop)

    def test_a_saved_key_reaches_the_workers(self):
        """keys.put takes each key tile's fields, and a hosted worker gets them (OPENAI_API_KEY too: the host's own
        is taken out, the person's saved one stays)."""
        hosted = {"PATH": "/usr/bin", "HOME": "/data/home", "LOTUS_TOOLS_HOME": "/data/home", "OPENAI_API_KEY": "made-up-host"}
        tiles = [t for t in tool_catalog.TILES if t["via"] == "key"]
        self.assertTrue(tiles)
        for t in tiles:
            fields = {f["env"]: f"made-up-{t['id']}" for f in t["fields"]}
            keys.put(t["connection"], fields)
            self.assertEqual(keys.names()[t["connection"]], sorted(fields))
            env = keys.worker_env(hosted)
            for name, value in fields.items(): self.assertEqual(env[name], value)


if __name__ == "__main__":
    unittest.main()
