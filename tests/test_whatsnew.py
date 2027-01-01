"""The What's New pop-up must show THIS release's cards under THIS release's title.

Regression: on 1.4.4 the pop-up titled itself 1.2 and replayed the 1.2 cards, because
wnPopupList returned every card newer than the visitor's last-seen version (the whole
backlog) while the heading used WN_VER. It must return only WN_VER's cards, whatever
wn_seen holds. Also: checkRelease must not mark the update notice as told when another
dialog (that same pop-up) blocked it — the 15-second tick has to be able to retry.
"""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent


class WhatsNewTests(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        m = re.search(r'const WN_VER = "([^"]+)"', self.html)
        self.assertIsNotNone(m)
        self.wn_ver = m.group(1)

    def test_popup_list_is_only_the_current_version(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        snippet = self.html[self.html.index("const WN_VER"):self.html.index("const WN_ART")]
        driver = (
            "const postSoon = () => false;\n"   # snippet's wnList filters via postSoon (needs S in the page)
            "globalThis.localStorage = { getItem: () => '1.1', setItem: () => {} };\n"  # returning visitor from 1.1
            + snippet
            + "\nconsole.log(JSON.stringify(wnPopupList(false).map(x => x.v)));\n"
            + "console.log(JSON.stringify(wnPopupList(true).map(x => x.t)));\n"
        )
        with tempfile.TemporaryDirectory() as d:
            js = Path(d) / "whatsnew.js"
            js.write_text(driver, encoding="utf-8")
            out = subprocess.run([node, str(js)], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        versions = json.loads(out.stdout.splitlines()[0])
        titles = json.loads(out.stdout.splitlines()[1])
        self.assertTrue(versions, "current version should contribute popup cards")
        self.assertTrue(all(v == self.wn_ver for v in versions),
                        f"popup must only carry {self.wn_ver} cards, got {versions}")
        self.assertIn("Instagram posts go out again", titles)
        self.assertIn("Jobs no longer say the AI is not set up", titles)
        self.assertIn("Long videos download their audio once", titles)
        self.assertNotIn("Cookies box: click clears the hint, writing saves itself", titles)

    def test_update_notice_is_not_swallowed_by_an_open_dialog(self):
        seg = self.html[self.html.index("function checkRelease()"):][:900]
        shown_guard = seg.index("if (d.open) return;")
        marked_told = seg.index("S.relTold = r;")
        self.assertLess(shown_guard, marked_told,
                        "relTold must be set only after the dialog-open guard, so a blocked notice retries")


if __name__ == "__main__":
    unittest.main()
