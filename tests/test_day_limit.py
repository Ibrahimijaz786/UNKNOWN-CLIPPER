"""Daily posting limit: built-in default, the admin panel's stored default,
and the bulk apply that sets every account and re-times waiting posts."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from studio import accounts, ctx

ROOT = Path(__file__).parent.parent


class DayLimitDefaultTests(unittest.TestCase):
    def setUp(self):
        self._saved = accounts._day_limit_mem
        accounts._day_limit_mem = None
        self.addCleanup(lambda: setattr(accounts, "_day_limit_mem", self._saved))

    def test_builtin_default_is_ten(self):
        self.assertEqual(accounts.SETTING_DEFAULTS["day_limit"], 10)
        with mock.patch.object(accounts.config, "DATA_DIR", Path("/nonexistent-uc-test")):
            accounts._day_limit_mem = None
            self.assertEqual(accounts.day_limit_default(), 10)

    def test_admin_choice_persists_and_clamps(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(accounts.config, "DATA_DIR", Path(d)):
                accounts._day_limit_mem = None
                self.assertEqual(accounts.set_day_limit_default(25), 20)   # clamped to the 1..20 band
                accounts._day_limit_mem = None      # forget: prove it reads the file back
                self.assertEqual(accounts.day_limit_default(), 20)
                self.assertEqual(accounts.set_day_limit_default(4), 4)


class ApplyEverywhereTests(unittest.TestCase):
    def test_sets_limit_and_auto_schedule_on_each_account_and_reschedules(self):
        seen = []

        def fake_save(patch):
            seen.append((ctx.uid(), dict(patch)))

        with mock.patch("studio.auth.user_ids", return_value=["u1", "u2"]), \
                mock.patch.object(accounts, "save_settings", fake_save), \
                mock.patch("studio.posting.reschedule_waiting", side_effect=[3, 5]) as re_timed, \
                mock.patch.object(accounts, "set_day_limit_default", return_value=7) as set_default:
            out = accounts.apply_day_limit_everywhere(7)
        self.assertEqual(out, {"day_limit": 7, "users": 2, "moved": 8})
        set_default.assert_called_once_with(7)
        self.assertEqual(seen, [("u1", {"day_limit": 7, "auto_schedule": True}),
                                ("u2", {"day_limit": 7, "auto_schedule": True})])
        self.assertEqual(re_timed.call_count, 2)


class AdminPanelWiringTests(unittest.TestCase):
    def test_admin_panel_has_daily_limit_control(self):
        admin = (ROOT / "web" / "admin.html").read_text(encoding="utf-8")
        self.assertIn('id="daylimit-value"', admin)
        self.assertIn('data-act="daylimit-apply"', admin)
        self.assertIn("/api/admin/day-limit", admin)

    def test_server_has_day_limit_admin_routes(self):
        from studio import server
        self.assertTrue(hasattr(server, "admin_day_limit_get"))
        self.assertTrue(hasattr(server, "admin_day_limit_set"))


if __name__ == "__main__":
    unittest.main()
