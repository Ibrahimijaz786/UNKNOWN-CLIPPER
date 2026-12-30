"""Regression tests for verified non-admin users creating clips."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("UNKNOWN_CLIPPER_DATA", tempfile.mkdtemp(prefix="uc-access-test-"))
os.environ.setdefault("UNKNOWN_CLIPPER_ACCOUNTS", "1")
os.environ.setdefault("UNKNOWN_CLIPPER_VERIFY_EMAIL", "0")

from studio import ctx, server


class ClipAccessTests(unittest.TestCase):
    def test_verified_normal_user_can_start_a_link_job(self):
        job = {"id": "job-access-test"}
        with ctx.as_user("u_test01"), \
             mock.patch.object(server, "_need_verified"), \
             mock.patch.object(server, "_quota"), \
             mock.patch.object(server, "_need_ai"), \
             mock.patch.object(server, "_throttle"), \
             mock.patch.object(server, "_job_slots"), \
             mock.patch.object(server.media, "site_allowed", return_value=True), \
             mock.patch.object(server.media, "source_kind", return_value=None), \
             mock.patch.object(server.jobs, "create", return_value=job) as create, \
             mock.patch.object(server.jobs, "public", return_value={"id": job["id"]}):
            result = server.create_from_link({"url": "https://example.com/video"})
        self.assertEqual(result, {"id": job["id"]})
        create.assert_called_once()

    def test_admin_helper_is_not_used_by_clip_routes(self):
        self.assertFalse(hasattr(server, "_need_admin"))
        source = Path(server.__file__).read_text(encoding="utf-8")
        self.assertNotIn("_need_admin(", source)


if __name__ == "__main__":
    unittest.main()
