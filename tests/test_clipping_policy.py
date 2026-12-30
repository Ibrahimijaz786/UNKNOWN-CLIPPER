"""Regression tests for the server-side clipping policy.

These tests use real SQL rows for the policy/usage tables, but no network or AI
service.  The user ids are private to this test module and are removed afterwards.
"""
import os
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("UNKNOWN_CLIPPER_DATA", tempfile.mkdtemp(prefix="uc-policy-test-"))
os.environ.setdefault("UNKNOWN_CLIPPER_ACCOUNTS", "1")
os.environ.setdefault("UNKNOWN_CLIPPER_VERIFY_EMAIL", "0")

import sqlalchemy as sa

from studio import admin, auth, clipping, ctx, db, jobs


class ClippingPolicyTests(unittest.TestCase):
    uid = "u_policy_test_user"
    admin = "u_policy_test_admin"

    def setUp(self):
        db.init()
        self.old_settings = clipping.settings()
        with db.engine.begin() as c:
            for table in (db.source_usage, db.clipping_whitelist, db.notices):
                c.execute(sa.delete(table).where(table.c.user_id.in_([self.uid, self.admin])))
            for uid, is_admin in ((self.uid, False), (self.admin, True)):
                c.execute(sa.delete(db.users).where(db.users.c.id == uid))
                c.execute(db.users.insert().values(
                    id=uid, email=uid + "@example.com", name=uid,
                    is_admin=is_admin, created_at=time.time()))
        clipping.update_settings({
            "creation_enabled": True, "whitelist_enabled": False,
            "monthly_limit": 3, "max_duration_seconds": 3600,
        })

    def tearDown(self):
        clipping.update_settings(self.old_settings)
        with db.engine.begin() as c:
            for table in (db.source_usage, db.clipping_whitelist, db.notices):
                c.execute(sa.delete(table).where(table.c.user_id.in_([self.uid, self.admin])))
            c.execute(sa.delete(db.users).where(db.users.c.id.in_([self.uid, self.admin])))

    def record(self, number, duration=10):
        clipping.record_source({
            "id": f"policy-test-job-{number}", "user": self.uid,
            "created": time.time(), "source": {"type": "url"}, "duration": duration,
        })

    def test_global_toggle_blocks_normal_user_but_not_admin(self):
        clipping.update_settings({"creation_enabled": False})
        with self.assertRaises(clipping.Refused) as caught:
            clipping.check_new_source(self.uid)
        self.assertEqual(caught.exception.status, 403)
        self.assertTrue(clipping.check_new_source(self.admin)["allowed"])

    def test_whitelist_and_every_batch_item_count(self):
        clipping.update_settings({"whitelist_enabled": True, "monthly_limit": 3})
        with self.assertRaises(clipping.Refused) as caught:
            clipping.check_new_source(self.uid)
        self.assertEqual(caught.exception.status, 403)
        clipping.set_whitelist(self.uid, True)
        self.record(1)
        self.record(2)
        with self.assertRaises(clipping.Refused) as caught:
            clipping.check_new_source(self.uid, count=2)
        self.assertEqual(caught.exception.status, 429)
        self.assertTrue(clipping.check_new_source(self.uid, count=1)["allowed"])
        self.record(3)
        status = clipping.status_for(auth.get_user(self.uid))
        self.assertFalse(status["can_create"])
        # An existing source can be reused without consuming another slot.
        self.assertTrue(clipping.check_existing({"user": self.uid, "duration": 10, "source": {}}))
        self.assertEqual(clipping.monthly_usage(self.uid), 3)

    def test_duration_refusal_has_status_and_deduplicated_notice(self):
        with self.assertRaises(clipping.Refused) as caught:
            clipping.check_new_source(self.uid, durations=[3601])
        self.assertEqual(caught.exception.status, 413)
        # A second refusal is harmless and does not spam the bell.
        with self.assertRaises(clipping.Refused):
            clipping.check_new_source(self.uid, durations=[3601])
        with db.engine.connect() as c:
            rows = c.execute(sa.select(db.notices).where(
                db.notices.c.user_id == self.uid,
                db.notices.c.title == "Source video is too long")).all()
        self.assertEqual(len(rows), 1)
        self.assertTrue(clipping.check_new_source(self.admin, durations=[7200])["allowed"])

    def test_real_job_creation_counts_each_item_without_double_counting(self):
        clipping.update_settings({"monthly_limit": 2, "whitelist_enabled": False})
        created = []
        look = {"layout": "blur"}
        try:
            with ctx.as_user(self.uid), \
                 mock.patch.object(jobs.creators, "campaign", return_value=None), \
                 mock.patch.object(jobs.templates, "pick", return_value=("b-bounce", look)), \
                 mock.patch.object(jobs.render, "needed_height", return_value=720), \
                 mock.patch.object(jobs, "save"), \
                 mock.patch.object(jobs, "jlog"):
                for number in range(2):
                    job = jobs.create({"type": "url", "url": f"https://example.com/{number}",
                                       "duration": 10}, {}, enqueue=False)
                    created.append(job["id"])
                self.assertEqual(clipping.monthly_usage(self.uid), 2)
                with self.assertRaises(clipping.Refused) as caught:
                    jobs.create({"type": "url", "url": "https://example.com/3", "duration": 10},
                                {}, enqueue=False)
                self.assertEqual(caught.exception.status, 429)
                self.assertEqual(clipping.monthly_usage(self.uid), 2)
        finally:
            with ctx.as_user(self.uid):
                for jid in created:
                    jobs.delete(jid, refund=True)

    def test_only_explicit_rollback_refunds_source_usage(self):
        self.record(10)
        self.record(11)
        with ctx.as_user(self.uid):
            # Deleting an ordinary job never gives its monthly slot back.
            jobs.delete("policy-test-job-10")
            self.assertEqual(clipping.monthly_usage(self.uid), 2)
            # Creation/upload rollback explicitly removes just that job's row.
            jobs.delete("policy-test-job-10", refund=True)
            self.assertEqual(clipping.monthly_usage(self.uid), 1)
        with db.engine.connect() as c:
            remaining = c.execute(sa.select(db.source_usage.c.job_id).where(
                db.source_usage.c.user_id == self.uid)).scalars().all()
        self.assertEqual(remaining, ["policy-test-job-11"])

    def test_quota_and_global_off_refusals_are_deduplicated(self):
        clipping.update_settings({"monthly_limit": 1, "creation_enabled": True})
        self.record(20)
        for _ in range(2):
            with self.assertRaises(clipping.Refused) as caught:
                clipping.check_new_source(self.uid)
            self.assertEqual(caught.exception.status, 429)
        clipping.update_settings({"creation_enabled": False})
        for _ in range(2):
            with self.assertRaises(clipping.Refused) as caught:
                clipping.check_new_source(self.uid)
            self.assertEqual(caught.exception.status, 403)
        with db.engine.connect() as c:
            rows = c.execute(sa.select(db.notices).where(
                db.notices.c.user_id == self.uid,
                db.notices.c.title.in_(["Monthly clipping limit reached", "Clipping is admin-only for now"]))).all()
        self.assertEqual(len(rows), 2)
        self.assertEqual({row.title for row in rows},
                         {"Monthly clipping limit reached", "Clipping is admin-only for now"})

    def test_requested_setting_aliases_are_persisted(self):
        clipping.update_settings({
            "monthly_count": 7, "max_duration": 7200,
            "admin_toggle": False, "whitelist": True,
        })
        saved = clipping.settings()
        self.assertEqual(saved["monthly_limit"], 7)
        self.assertEqual(saved["max_duration_seconds"], 7200)
        self.assertFalse(saved["creation_enabled"])
        self.assertTrue(saved["whitelist_enabled"])


class AdminAccessTests(unittest.TestCase):
    """The web access dropdown changes both role and whitelist safely."""

    actor = "u_access_test_actor"
    target = "u_access_test_target"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="uc-access-test-")
        self.addCleanup(self.tmp.cleanup)
        engine = sa.create_engine("sqlite:///" + os.path.join(self.tmp.name, "access.db"), future=True)
        self.addCleanup(engine.dispose)
        engine_patch = mock.patch.object(db, "engine", engine)
        engine_patch.start()
        self.addCleanup(engine_patch.stop)
        db.init()
        for patch in (mock.patch.object(clipping, "_ensure", return_value=None),
                      mock.patch.object(clipping, "backfill", return_value=None)):
            patch.start()
            self.addCleanup(patch.stop)
        with db.engine.begin() as c:
            c.execute(db.users.insert(), [
                {"id": self.actor, "email": self.actor + "@example.com", "name": "Actor",
                 "is_admin": True, "created_at": time.time()},
                {"id": self.target, "email": self.target + "@example.com", "name": "Target",
                 "is_admin": False, "created_at": time.time()},
            ])
        clipping.update_settings({"creation_enabled": True, "whitelist_enabled": True,
                                  "monthly_limit": 3, "max_duration_seconds": 3600})

    def test_admin_whitelist_and_non_whitelist_choices(self):
        actor = auth.get_user(self.actor)
        admin.set_access(actor, self.target, "admin")
        self.assertTrue(auth.get_user(self.target).is_admin)
        admin.set_access(actor, self.target, "whitelist")
        self.assertFalse(auth.get_user(self.target).is_admin)
        self.assertIn(self.target, clipping.whitelist_ids())
        admin.set_access(actor, self.target, "non_whitelist")
        self.assertNotIn(self.target, clipping.whitelist_ids())
        state = clipping.admin_state()
        by_id = {u["id"]: u for u in state["users"]}
        self.assertEqual(by_id[self.actor]["access"], "admin")
        self.assertEqual(by_id[self.target]["access"], "non_whitelist")

    def test_last_admin_cannot_be_demoted(self):
        with self.assertRaises(admin.Refused) as caught:
            admin.set_access(auth.get_user(self.actor), self.actor, "whitelist")
        self.assertEqual(caught.exception.status, 400)
        self.assertTrue(auth.get_user(self.actor).is_admin)
        with self.assertRaises(admin.Refused):
            admin.set_admin(self.actor + "@example.com", False)
        self.assertTrue(auth.get_user(self.actor).is_admin)

    def test_demotion_deletes_sessions_and_clears_permission_cache(self):
        actor = auth.get_user(self.actor)
        admin.set_access(actor, self.target, "admin")
        token = auth.start_session(self.target)
        self.assertIsNotNone(auth.user_for(token))       # populate the in-memory permission cache
        admin.set_access(actor, self.target, "non_whitelist")
        self.assertIsNone(auth.user_for(token))
        with db.engine.connect() as c:
            remaining = c.execute(sa.select(sa.func.count()).select_from(db.sessions).where(
                db.sessions.c.user_id == self.target)).scalar()
        self.assertEqual(remaining, 0)

    def test_admin_bypass_and_unlimited_status_are_preserved(self):
        clipping.record_source({"id": "access-test-job", "user": self.target,
                                "created": time.time(), "source": {"type": "url"}, "duration": 10})
        self.assertTrue(clipping.check_new_source(self.actor, count=100, durations=[999999])["allowed"])
        status = clipping.status_for(auth.get_user(self.actor))
        self.assertIsNone(status["monthly_limit"])
        self.assertIsNone(status["max_duration_seconds"])


if __name__ == "__main__":
    unittest.main()
