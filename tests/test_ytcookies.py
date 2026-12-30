"""A user's own YouTube cookies: parsed strictly, saved privately per user, never shared, cleared on demand."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from studio import accounts, config, ctx, media


GOOD = (
    "# Netscape HTTP Cookie File\n"
    "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t1893456000\tSID\tabc123\n"
    ".youtube.com\tTRUE\t/\tFALSE\t1893456000\tVISITOR_INFO1_LIVE\txyz\n"
    ".google.com\tTRUE\t/\tTRUE\t1893456000\tNID\tzzz\n"
    "\n"
    "# a comment\n"
    "garbage line without tabs\n"
)

EXTRACTOR_JSON = json.dumps([
    {
        "domain": ".youtube.com", "path": "/", "secure": True, "httpOnly": True,
        "hostOnly": False, "expirationDate": 1893456000.75, "name": "SID", "value": "abc123",
    },
    {
        "domain": "google.com", "path": "/", "secure": False, "httpOnly": False,
        "hostOnly": True, "expirationDate": 0, "name": "NID", "value": "zzz",
    },
])


class YtCookiesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="uc-ytcookies-test-")
        self.addCleanup(self.tmp.cleanup)
        self.patches = [
            mock.patch.object(config, "USERS_DIR", Path(self.tmp.name) / "users"),
            mock.patch.object(config, "DATA_DIR", Path(self.tmp.name)),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.uid = "u_cookie_test"

    def test_save_status_and_clear(self):
        with ctx.as_user(self.uid):
            self.assertEqual(accounts.yt_cookies_status(),
                             {"has": False, "count": 0, "youtube": False, "updated": None})
            st = accounts.set_yt_cookies(GOOD)
            self.assertTrue(st["has"])
            self.assertEqual(st["count"], 3)          # the garbage and comment lines are not cookies
            self.assertTrue(st["youtube"])
            self.assertIsInstance(st["updated"], int)
            path = accounts.user_yt_cookiefile()
            self.assertTrue(path and Path(path).name == "yt_cookies.txt")
            text = Path(path).read_text(encoding="utf-8")
            self.assertTrue(text.startswith("# Netscape HTTP Cookie File\n"))
            self.assertIn("#HttpOnly_.youtube.com", text)   # the HttpOnly prefix survives the round trip
            self.assertNotIn("garbage line", text)
            st = accounts.clear_yt_cookies()
            self.assertFalse(st["has"])
            self.assertIsNone(accounts.user_yt_cookiefile())

    def test_accepts_extractor_json_and_converts_it_for_yt_dlp(self):
        with ctx.as_user(self.uid):
            st = accounts.set_yt_cookies(EXTRACTOR_JSON)
            self.assertEqual(st["count"], 2)
            self.assertTrue(st["youtube"])
            path = accounts.user_yt_cookiefile()
            self.assertTrue(path and Path(path).name == "yt_cookies.txt")
            text = Path(path).read_text(encoding="utf-8")
            self.assertIn("#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t1893456000\tSID\tabc123", text)
            self.assertIn("google.com\tFALSE\t/\tFALSE\t0\tNID\tzzz", text)
            self.assertNotIn("expirationDate", text)

    def test_accepts_wrapped_json_and_json_objects_from_the_api(self):
        wrapped = json.dumps({"cookies": [{
            "domain": ".youtube.com", "name": "SID", "value": "abc123",
            "expires": "2030-01-01T00:00:00Z", "secure": "true", "httpOnly": "true",
        }]})
        with ctx.as_user(self.uid):
            st = accounts.set_yt_cookies(wrapped)
            self.assertEqual(st["count"], 1)
            text = Path(accounts.user_yt_cookiefile()).read_text(encoding="utf-8")
            self.assertIn("#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t1893456000\tSID\tabc123", text)
            # The route also accepts an already-decoded JSON content value.
            st = accounts.set_yt_cookies(json.loads(EXTRACTOR_JSON))
            self.assertEqual(st["count"], 2)

    def test_invalid_json_does_not_replace_saved_cookies(self):
        with ctx.as_user(self.uid):
            accounts.set_yt_cookies(GOOD)
            before = Path(accounts.user_yt_cookiefile()).read_bytes()
            for bad in ("[{", '{"cookies": [}', '{"name":"SID","value":"x"}', "[]"):
                with self.assertRaises(ValueError):
                    accounts.set_yt_cookies(bad)
                self.assertEqual(Path(accounts.user_yt_cookiefile()).read_bytes(), before)

    def test_rejects_anything_that_is_not_a_cookies_file(self):
        with ctx.as_user(self.uid):
            for bad in ("", "   ", '{"name":"SID","value":"x"}', "<html>sign in</html>", "one\ttwo\tthree"):
                with self.assertRaises(ValueError):
                    accounts.set_yt_cookies(bad)
            self.assertFalse(accounts.yt_cookies_status()["has"])   # nothing half-saved

    def test_html_page_code_is_rejected_and_saved_cookies_kept(self):
        # The settings box filled with a copied chunk of the page itself: it must never be saved as cookies,
        # not even the one well-formed tabbed line hiding inside it, and good cookies saved before stay put.
        html = ('<p class="help" id="ytc_status">Pasting or loading a file saves automatically.</p>\n'
                '<div class="row"><button class="btn" data-act="ytc-pick">'
                '<svg viewBox="0 0 256 256"><path d="M1,2"/></svg>Load</button></div>')
        sneaky = "<div>\n.youtube.com\tTRUE\t/\tTRUE\t1893456000\tSID\tabc123\n</div>"
        with ctx.as_user(self.uid):
            accounts.set_yt_cookies(GOOD)
            before = Path(accounts.user_yt_cookiefile()).read_bytes()
            for bad in (html, sneaky):
                with self.assertRaises(ValueError):
                    accounts.set_yt_cookies(bad)
                self.assertEqual(Path(accounts.user_yt_cookiefile()).read_bytes(), before)

    def test_oversized_is_rejected(self):
        with ctx.as_user(self.uid):
            with self.assertRaises(ValueError):
                accounts.set_yt_cookies(GOOD + "x" * (accounts.YT_COOKIES_MAX + 1))

    def test_users_are_kept_apart_and_media_uses_their_own(self):
        with ctx.as_user(self.uid):
            accounts.set_yt_cookies(GOOD)
            mine = accounts.user_yt_cookiefile()
        with ctx.as_user("u_other_cook"):
            self.assertIsNone(accounts.user_yt_cookiefile())                 # theirs: none saved
            self.assertNotEqual(media._yt_base_opts().get("cookiefile"), mine)  # never another user's file
        with ctx.as_user(self.uid):
            self.assertEqual(media._yt_base_opts().get("cookiefile"), mine)     # theirs wins over the server-wide one
            accounts.clear_yt_cookies()

    def test_no_user_or_bad_id_gets_no_cookies(self):
        self.assertIsNone(accounts.user_yt_cookiefile("u_missing_1"))   # valid shape, nothing saved
        self.assertIsNone(accounts.user_yt_cookiefile("bad id!"))       # malformed: no crash


class YtCookiesUiTests(unittest.TestCase):
    """The settings box wiring (web/index.html): grey hint hides on click, autosave on every
    write, JSON files allowed, and the saved-count note refreshes without a reload."""

    def setUp(self):
        self.html = (Path(__file__).parent.parent / "web" / "index.html").read_text(encoding="utf-8")

    def test_hint_text_hides_on_click_and_returns_when_empty(self):
        self.assertIn("#ytc_text::placeholder", self.html)               # grey hint text
        self.assertIn('ta.addEventListener("focus"', self.html)          # click/focus hides it
        self.assertIn("if (!ta.value) ta.placeholder = ph;", self.html)  # blur restores it when empty

    def test_autosave_on_every_write_and_json_files_allowed(self):
        self.assertIn('ta.addEventListener("input", scheduleSave)', self.html)  # saves as you write/paste
        self.assertIn('accept=".json,.txt', self.html)                            # JSON (and TXT) files
        self.assertIn("saveCookies(true)", self.html)                             # a loaded file saves at once
        self.assertIn("jsonIncomplete", self.html)                                # half-typed JSON waits quietly
        self.assertIn('id="ytc_note"', self.html)                                 # saved-count note can refresh


if __name__ == "__main__":
    unittest.main()
