"""A user's own YouTube cookies: parsed strictly, saved privately per user, never shared, cleared on demand."""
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

    def test_rejects_anything_that_is_not_a_cookies_file(self):
        with ctx.as_user(self.uid):
            for bad in ("", "   ", '{"name":"SID","value":"x"}', "<html>sign in</html>", "one\ttwo\tthree"):
                with self.assertRaises(ValueError):
                    accounts.set_yt_cookies(bad)
            self.assertFalse(accounts.yt_cookies_status()["has"])   # nothing half-saved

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


if __name__ == "__main__":
    unittest.main()
