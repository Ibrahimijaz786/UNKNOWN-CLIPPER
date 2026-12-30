"""Deep links and refreshes: fromPath in web/index.html must map every app address to its view.

Regression: /app/settings/ytcookies (and mcp, auto_schedule) were missing from the settings-tab list in
fromPath, so refreshing those pages fell through to Home and rewrote the address to /app.
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent


class RoutingTests(unittest.TestCase):
    def test_from_path_maps_addresses_to_views(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        snippet = html[html.index("const ROUTES"):html.index("function remember")]
        cases = [
            "/app", "/app/videos", "/app/settings", "/app/settings/", "/app/settings/ytcookies",
            "/app/settings/ytcookies/", "/app/settings/mcp", "/app/settings/auto_schedule",
            "/app/settings/profile", "/app/settings/apps", "/app/settings/ai", "/app/settings/templates",
            "/app/settings/sometab", "/app/styles", "/app/styles/new", "/app/live/mine",
            "/app/creators/abc123/setup", "/app/creators/abc123", "/app/campaigns/find",
        ]
        driver = (snippet + "\nfor (const p of " + json.dumps(cases)
                  + ") console.log(p + \"\\t\" + JSON.stringify(fromPath(p)));\n")
        with tempfile.TemporaryDirectory() as d:
            js = Path(d) / "routing.js"
            js.write_text(driver, encoding="utf-8")
            out = subprocess.run([node, str(js)], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        got = {}
        for line in out.stdout.splitlines():
            p, _, v = line.partition("\t")
            got[p] = json.loads(v)
        expect = {
            "/app": ["overview", "clips"],
            "/app/videos": ["library", "clips"],
            "/app/settings": ["settings", None],
            "/app/settings/": ["settings", None],
            "/app/settings/ytcookies": ["settings", "ytcookies"],
            "/app/settings/ytcookies/": ["settings", "ytcookies"],
            "/app/settings/mcp": ["settings", "mcp"],
            "/app/settings/auto_schedule": ["settings", "auto_schedule"],
            "/app/settings/profile": ["settings", "profile"],
            "/app/settings/apps": ["settings", "apps"],
            "/app/settings/ai": ["usage"],
            "/app/settings/templates": ["styles"],
            "/app/settings/sometab": ["settings", "sometab"],   # go() falls back to the first tab, in Settings
            "/app/styles": ["styles", ""],
            "/app/styles/new": ["styles", "new"],
            "/app/live/mine": ["discover", "mine"],
            "/app/creators/abc123/setup": ["c:abc123", "setup"],
            "/app/creators/abc123": ["c:abc123", "clips"],
            "/app/campaigns/find": ["campaigns", "find"],
        }
        for path, want in expect.items():
            with self.subTest(path=path):
                self.assertEqual(got.get(path), want)


if __name__ == "__main__":
    unittest.main()
