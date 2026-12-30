"""Per-user MCP tokens, revocation, and job-owner isolation."""
import os
import tempfile
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("UNKNOWN_CLIPPER_DATA", tempfile.mkdtemp(prefix="uc-mcp-auth-test-"))
os.environ.setdefault("UNKNOWN_CLIPPER_ACCOUNTS", "1")
os.environ.setdefault("UNKNOWN_CLIPPER_VERIFY_EMAIL", "0")

import sqlalchemy as sa

from studio import admin, auth, config, ctx, db, mcp_auth, server


class McpTokenTests(unittest.TestCase):
    def setUp(self):
        db.init()
        suffix = uuid.uuid4().hex[:10]
        self.alice = "u_mcp_alice_" + suffix
        self.bob = "u_mcp_bob_" + suffix
        self.verify_patch = mock.patch.object(config, "VERIFY_EMAIL", False)
        self.verify_patch.start()
        self.addCleanup(self.verify_patch.stop)
        password = auth.hash_password("old-password")
        with db.engine.begin() as c:
            for uid in (self.alice, self.bob):
                c.execute(db.users.insert().values(
                    id=uid, email=uid + "@example.com", name=uid,
                    password_hash=password, is_admin=False, disabled=False,
                    created_at=time.time()))

    def tearDown(self):
        with db.engine.begin() as c:
            for table in (db.mcp_tokens, db.sessions, db.email_ok, db.email_tokens, db.users):
                c.execute(sa.delete(table).where(table.c.user_id.in_([self.alice, self.bob])) if table is not db.users
                          else sa.delete(table).where(table.c.id.in_([self.alice, self.bob])))
        auth.forget(self.alice)
        auth.forget(self.bob)

    @staticmethod
    def request(token):
        return SimpleNamespace(headers={"x-api-token": token}, query_params={})

    def session_request(self, user):
        return SimpleNamespace(state=SimpleNamespace(user=user))

    def test_hashed_tokens_are_owner_scoped_and_revocable(self):
        created = mcp_auth.create_token(self.alice, "  AI client  ")
        raw = created["token"]
        self.assertTrue(raw.startswith("uc_mcp_"))
        self.assertEqual(created["name"], "AI client")
        with db.engine.connect() as c:
            row = c.execute(sa.select(db.mcp_tokens).where(db.mcp_tokens.c.id == created["id"])).first()
        self.assertNotEqual(row.token_hash, raw)
        self.assertNotIn(raw, row.token_hash)
        self.assertEqual(mcp_auth.user_for_token(raw).id, self.alice)
        metadata = mcp_auth.list_tokens(self.alice)
        self.assertEqual(len(metadata), 1)
        self.assertNotIn("token", metadata[0])
        self.assertNotIn("token_hash", metadata[0])
        self.assertNotIn(raw, str(metadata))
        self.assertEqual(mcp_auth.list_tokens(self.bob), [])
        self.assertFalse(mcp_auth.revoke_token(self.bob, created["id"]))
        self.assertIsNotNone(mcp_auth.user_for_token(raw))
        self.assertTrue(mcp_auth.revoke_token(self.alice, created["id"]))
        self.assertIsNone(mcp_auth.user_for_token(raw))
        self.assertFalse(mcp_auth.revoke_token(self.alice, created["id"]))

    def test_disabled_user_cannot_use_token(self):
        raw = mcp_auth.create_token(self.alice)["token"]
        actor = SimpleNamespace(id="u_mcp_test_admin", is_admin=True)
        with mock.patch.object(admin, "_log"):
            admin.set_disabled(actor, self.alice, True)
        self.assertIsNone(mcp_auth.user_for_token(raw))
        # Re-enabling the account must not resurrect the revoked credential.
        with db.engine.begin() as c:
            c.execute(db.users.update().where(db.users.c.id == self.alice).values(disabled=False))
        self.assertIsNone(mcp_auth.user_for_token(raw))

    def test_password_change_revokes_tokens(self):
        raw = mcp_auth.create_token(self.alice)["token"]
        auth.change_password(self.alice, "old-password", "new-password")
        self.assertIsNone(mcp_auth.user_for_token(raw))

    def test_standard_user_session_routes_and_cross_user_revoke(self):
        alice = auth.get_user(self.alice)
        bob = auth.get_user(self.bob)
        self.assertFalse(alice.is_admin)
        with mock.patch.object(server, "_me", return_value=alice), \
                mock.patch.object(server, "_admin", side_effect=AssertionError("admin check used")):
            created = server.mcp_token_create(self.session_request(alice), {"name": "Standard client"})
            listed = server.mcp_token_list(self.session_request(alice))
        self.assertEqual(listed["tokens"][0]["id"], created["id"])
        with mock.patch.object(server, "_me", return_value=bob):
            with self.assertRaises(server.HTTPException) as caught:
                server.mcp_token_revoke(self.session_request(bob), created["id"])
        self.assertEqual(caught.exception.status_code, 404)
        self.assertIsNotNone(mcp_auth.user_for_token(created["token"]))
        with mock.patch.object(server, "_me", return_value=alice):
            self.assertEqual(server.mcp_token_revoke(self.session_request(alice), created["id"]), {"ok": True})
        self.assertIsNone(mcp_auth.user_for_token(created["token"]))

    def test_mcp_job_routes_use_token_owner_not_supplied_user_id(self):
        alice_raw = mcp_auth.create_token(self.alice)["token"]
        bob_raw = mcp_auth.create_token(self.bob)["token"]
        seen = []
        with mock.patch.object(server.jobs, "list_jobs", side_effect=lambda: seen.append(ctx.uid()) or []):
            self.assertEqual(server.mcp_list_jobs(self.request(alice_raw)), [])
            self.assertEqual(server.mcp_list_jobs(self.request(bob_raw)), [])
        self.assertEqual(seen, [self.alice, self.bob])

        job = {"id": "job-mcp-isolation", "user": self.alice}
        with mock.patch.object(server.jobs, "get", side_effect=lambda _jid: job if ctx.uid() == self.alice else None), \
                mock.patch.object(server.jobs, "public", return_value={"id": job["id"]}):
            self.assertEqual(server.mcp_get_job(self.request(alice_raw), job["id"]), {"id": job["id"]})
            with self.assertRaises(server.HTTPException) as caught:
                server.mcp_get_job(self.request(bob_raw), job["id"])
        self.assertEqual(caught.exception.status_code, 404)

    def test_mcp_route_surface_is_limited_to_status_and_jobs(self):
        paths = {route.path for route in server.app.routes if route.path.startswith("/api/bot/mcp/")}
        self.assertEqual(paths, {
            "/api/bot/mcp/status", "/api/bot/mcp/jobs", "/api/bot/mcp/jobs/{jid}",
            "/api/bot/mcp/jobs/{jid}/clips/{cid}/srt",
        })
        self.assertFalse(any("/ai" in path or "key" in path for path in paths))

    def test_unverified_or_missing_token_is_rejected(self):
        with self.assertRaises(server.HTTPException) as caught:
            server.mcp_list_jobs(self.request("not-a-token"))
        self.assertEqual(caught.exception.status_code, 401)
        with mock.patch.object(config, "VERIFY_EMAIL", True), \
                mock.patch.object(auth, "is_verified", return_value=False):
            # The route-level check is explicit even if verification changes later.
            user = auth.get_user(self.alice)
            with mock.patch.object(mcp_auth, "user_for_token", return_value=user):
                with self.assertRaises(server.HTTPException) as caught:
                    server.mcp_list_jobs(self.request("valid-but-unverified"))
            self.assertEqual(caught.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
