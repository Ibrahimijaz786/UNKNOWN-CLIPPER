"""Regression coverage for per-user connected accounts and admin-only app setup."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("UNKNOWN_CLIPPER_DATA", tempfile.mkdtemp(prefix="uc-connected-apps-test-"))
os.environ.setdefault("UNKNOWN_CLIPPER_ACCOUNTS", "1")
os.environ.setdefault("UNKNOWN_CLIPPER_VERIFY_EMAIL", "0")

from fastapi import HTTPException
from studio import accounts, config, ctx, server


ROOT = Path(__file__).resolve().parents[1]


class ConnectedAppTests(unittest.TestCase):
    def test_account_list_and_remove_are_scoped_to_the_current_user(self):
        with tempfile.TemporaryDirectory(prefix="uc-account-scope-test-") as tmp:
            with mock.patch.object(config, "USERS_DIR", Path(tmp) / "users"), \
                 mock.patch.object(config, "DATA_DIR", Path(tmp)):
                alice = "u_connected_alice"
                bob = "u_connected_bob"
                alice_account = {"id": "yt_alice_channel", "platform": "youtube", "name": "Alice channel",
                                 "added": 1, "refresh_token": "not-public"}
                bob_account = {"id": "tt_bob_channel", "platform": "tiktok", "name": "Bob channel", "added": 2}
                with ctx.as_user(alice):
                    accounts._put(alice_account)
                with ctx.as_user(bob):
                    accounts._put(bob_account)

                with ctx.as_user(bob):
                    self.assertEqual([a["id"] for a in server.list_accounts()], [bob_account["id"]])
                    # A guessed/foreign account id cannot remove Alice's account through the API route.
                    server.remove_account(alice_account["id"])
                with ctx.as_user(alice):
                    public = server.list_accounts()
                    self.assertEqual([a["id"] for a in public], [alice_account["id"]])
                    self.assertNotIn("refresh_token", public[0])
                with ctx.as_user(bob):
                    self.assertEqual([a["id"] for a in server.list_accounts()], [bob_account["id"]])
                    server.remove_account(bob_account["id"])
                    self.assertEqual(server.list_accounts(), [])
                with ctx.as_user(alice):
                    self.assertEqual([a["id"] for a in server.list_accounts()], [alice_account["id"]])
                    server.remove_account(alice_account["id"])
                    self.assertEqual(server.list_accounts(), [])

    def test_app_setup_and_oauth_url_routes_reject_non_admins(self):
        request = SimpleNamespace(state=SimpleNamespace(
            user=SimpleNamespace(id="u_connected_normal", is_admin=False, disabled=False)))
        calls = (
            lambda: server.apps_get(request),
            lambda: server.apps_put(request, {}),
            lambda: server.oauth_url(request, "youtube"),
        )
        for call in calls:
            with self.subTest(call=call), self.assertRaises(HTTPException) as caught:
                call()
            self.assertEqual(caught.exception.status_code, 404)

    def test_admin_can_read_app_settings_and_oauth_url(self):
        request = SimpleNamespace(state=SimpleNamespace(
            user=SimpleNamespace(id="u_connected_admin", is_admin=True, disabled=False)))
        with mock.patch.object(accounts, "apps_public", return_value={}):
            self.assertEqual(server.apps_get(request), {})
        with mock.patch.object(accounts, "can_connect", return_value=True), \
             mock.patch.object(accounts, "connect_url", return_value="https://example.test/oauth"):
            result = server.oauth_url(request, "youtube")
        self.assertEqual(result["url"], "https://example.test/oauth")
        self.assertTrue(result["ready"])

    def test_top_update_banner_reaches_every_signed_in_user(self):
        index = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('const upBar = !me?.is_admin ? "" :', index)
        self.assertIn('data-act="updateadmin"', index)   # admins still get the restart link
        self.assertIn('data-act="uprefresh"', index)     # everyone else gets a plain Refresh

    def test_normal_settings_have_connect_but_no_app_admin_controls(self):
        index = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        start = index.index('    if (tab === "apps") {')
        end = index.index('    if (tab === "ytcookies") {', start)
        normal = index[start:end]
        for forbidden in ('data-act="appsetup"', 'data-act="apptest"', 'data-act="appsave"',
                          '"/api/apps"', '"/api/oauth-url/'):
            self.assertNotIn(forbidden, normal)
        self.assertIn('href="/oauth/', normal)
        self.assertIn("Add another", normal)
        self.assertIn('data-act="accremove"', normal)
        self.assertNotIn('data-act="appsetup"', index)
        self.assertNotIn('data-act="apptest"', index)
        self.assertNotIn('data-act="appsave"', index)
        self.assertNotIn('.appsetup', index)   # the old normal-page setup panel is gone too

        admin = (ROOT / "web" / "admin.html").read_text(encoding="utf-8")
        for required in ('apps:["Connected apps"', 'data-act="appsetup"', 'data-act="apptest"',
                         'data-act="appsave"', 'if (S.tab === "apps")', 'async function loadApps()'):
            self.assertIn(required, admin)


if __name__ == "__main__":
    unittest.main()
