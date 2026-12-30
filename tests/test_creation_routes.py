"""Every source-creation entry point must honor the non-admin global switch."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("UNKNOWN_CLIPPER_DATA", tempfile.mkdtemp(prefix="uc-route-test-"))
os.environ.setdefault("UNKNOWN_CLIPPER_ACCOUNTS", "1")
os.environ.setdefault("UNKNOWN_CLIPPER_VERIFY_EMAIL", "0")

from fastapi import HTTPException

from studio import clipping, ctx, fetch_model, server, tools, transcribe


class CreationRouteTests(unittest.TestCase):
    uid = "u_route_policy_test"
    user = SimpleNamespace(id=uid, is_admin=False, disabled=False)

    def setUp(self):
        self.policy = {
            "creation_enabled": False, "whitelist_enabled": False,
            "monthly_limit": 3, "max_duration_seconds": 3600,
        }
        self.patches = [
            mock.patch.object(clipping, "_ensure", return_value=None),
            mock.patch.object(clipping, "_fresh_user", return_value=self.user),
            mock.patch.object(clipping, "_read_settings", return_value=self.policy),
            mock.patch.object(clipping, "_notify_refusal"),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()

    def common_patches(self):
        return [
            mock.patch.object(server, "_need_verified"),
            mock.patch.object(server, "_quota"),
            mock.patch.object(server, "_need_ai"),
            mock.patch.object(server, "_throttle"),
            mock.patch.object(server, "_job_slots"),
            mock.patch.object(server.media, "site_allowed", return_value=True),
            mock.patch.object(server.media, "source_kind", return_value=None),
            mock.patch.object(server.media, "expand_source", return_value=[]),
            mock.patch.dict(server.media._PREVIEWS, clear=True),
            mock.patch.object(server.config, "MAX_ACTIVE_JOBS_PER_USER", 10),
            mock.patch.object(server.jobs, "busy_count", return_value=0),
            mock.patch.object(server.jobs, "_create", return_value={"id": "route-job", "user": self.uid}),
            mock.patch.object(server.jobs, "public", side_effect=lambda job: job),
            mock.patch.object(server.jobs, "save"),
            mock.patch.object(server.jobs, "enqueue"),
            mock.patch.object(server.jobs, "retry"),
            mock.patch.object(server.jobs, "request_render"),
            mock.patch.object(server.jobs, "_source_files", return_value=True),
            mock.patch.object(server.creators, "get", return_value=None),
            mock.patch.object(server, "_malware_check", return_value=None),
            mock.patch.object(server.live, "start_session"),
        ]

    def assert_refused(self, callback, extra=()):
        with contextlib.ExitStack() as stack:
            for patch in [*self.common_patches(), *extra]:
                stack.enter_context(patch)
            with ctx.as_user(self.uid):
                with self.assertRaises(HTTPException) as caught:
                    callback()
            self.assertEqual(caught.exception.status_code, 403, caught.exception.detail)

    def test_link_and_batch_creation_are_blocked(self):
        self.assert_refused(lambda: server.create_from_link({"url": "https://example.com/video"}))
        extra = [
            mock.patch.object(server.media, "source_kind", return_value="playlist"),
            mock.patch.object(server.media, "expand_source", return_value=[
                {"url": "https://example.com/1", "title": "one", "duration": 10},
                {"url": "https://example.com/2", "title": "two", "duration": 10},
            ]),
        ]
        self.assert_refused(lambda: server.create_from_link({"url": "https://example.com/playlist"}), extra)

    def test_direct_file_and_chunked_upload_routes_are_blocked_before_work(self):
        upload = mock.Mock(filename="video.mp4", file=io.BytesIO(b"video"))
        self.assert_refused(lambda: server.create_from_file(file=upload))
        self.assert_refused(lambda: server.upload_start({"name": "video.mp4", "size": 5}))
        extra = [mock.patch.object(server, "_up_get", return_value={"user": self.uid})]
        self.assert_refused(lambda: server.upload_finish("a" * 24), extra)

    def test_retry_clip_anyway_and_render_reuse_no_bypass(self):
        job = {"id": "job", "user": self.uid, "kind": "video", "status": "error",
               "source": {"type": "url"}, "duration": 10, "clips": []}
        extra = [mock.patch.object(server.jobs, "get", return_value=job)]
        self.assert_refused(lambda: server.retry_job("job"), extra)

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "words.json").write_text("[]", encoding="utf-8")
            done = {**job, "status": "done"}
            extra = [
                mock.patch.object(server.jobs, "get", return_value=done),
                mock.patch.object(server.jobs, "job_dir", return_value=Path(tmp)),
            ]
            self.assert_refused(lambda: server.clip_anyway("job"), extra)

        clip = {"id": "clip", "status": "done"}
        rendering = {**job, "id": "job-test-123", "status": "done", "clips": [clip]}
        extra = [mock.patch.object(server.jobs, "get", return_value=rendering)]
        self.assert_refused(lambda: server.rerender("job-test-123", "clip", {}), extra)

    def test_bot_mcp_and_live_recording_are_blocked(self):
        extra = [
            mock.patch.object(server, "_bot_guard"),
            mock.patch.object(server.botlink, "by_discord", return_value={"u": self.uid}),
        ]
        self.assert_refused(lambda: server.bot_create_job(mock.Mock(), {
            "discord_id": "discord", "url": "https://example.com/video"}), extra)

        extra = [mock.patch.object(server, "_mcp_user", return_value=self.user)]
        self.assert_refused(lambda: server.mcp_add_job(mock.Mock(), {
            "url": "https://example.com/video"}), extra)

        creator = {"id": "creator", "name": "Creator", "channel": "https://example.com/channel",
                   "channels": {"youtube": "https://example.com/channel"}, "profiles": {}}
        extra = [mock.patch.object(server.creators, "get", return_value=creator)]
        self.assert_refused(lambda: server.go_live("creator", {}), extra)


class UploadRollbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.policy_patches = [
            mock.patch.object(clipping, "_ensure", return_value=None),
            mock.patch.object(clipping, "_fresh_user", return_value=SimpleNamespace(
                id="u_rollback_test", is_admin=False, disabled=False)),
            mock.patch.object(clipping, "_read_settings", return_value={
                "creation_enabled": True, "whitelist_enabled": False,
                "monthly_limit": 3, "max_duration_seconds": 3600}),
            mock.patch.object(clipping, "monthly_usage", return_value=0),
            mock.patch.object(clipping, "_notify_refusal"),
        ]
        for patch in self.policy_patches:
            patch.start()
        self.addCleanup(self._stop_policy_patches)
        self.uid = "u_rollback_test"
        self.job_dir = Path(self.tmp.name) / "job"
        self.job_dir.mkdir()
        (Path(self.tmp.name) / "tmp").mkdir()
        self.job = {"id": "job-test-123", "user": self.uid, "source": {}, "dir": str(self.job_dir)}

    def _stop_policy_patches(self):
        for patch in reversed(self.policy_patches):
            patch.stop()

    def patches(self, **extra):
        base = [
            mock.patch.object(server, "_need_verified"),
            mock.patch.object(server, "_need_ai"),
            mock.patch.object(server, "_job_slots"),
            mock.patch.object(server, "_check_new_source"),
            mock.patch.object(server, "_malware_check", return_value=None),
            mock.patch.object(server.config, "TMP_DIR", Path(self.tmp.name) / "tmp"),
            mock.patch.object(server.jobs, "create", return_value=self.job),
            mock.patch.object(server.jobs, "job_dir", return_value=self.job_dir),
            mock.patch.object(server.jobs, "delete"),
            mock.patch.object(server.jobs, "enqueue"),
            mock.patch.object(server.creators, "get", return_value=None),
        ]
        return [*base, *extra.values()]

    def creator_patch(self):
        return mock.patch.object(server.creators, "get", return_value={"id": "creator", "name": "Creator"})

    def test_direct_file_move_failure_refunds_the_source_slot(self):
        upload = mock.Mock(filename="video.mp4", file=io.BytesIO(b"video"))
        with ctx.as_user(self.uid), contextlib.ExitStack() as stack:
            for patch in [*self.patches(), self.creator_patch()]:
                stack.enter_context(patch)
            delete = stack.enter_context(mock.patch.object(server.jobs, "delete"))
            stack.enter_context(mock.patch.object(server.shutil, "move", side_effect=OSError("no room")))
            with self.assertRaises(OSError):
                server.create_from_file(file=upload, options="{}", creator="")
        delete.assert_called_once_with(self.job["id"], refund=True)

    def test_chunked_scan_failure_refunds_the_source_slot(self):
        upid = "a" * 24
        root = Path(self.tmp.name) / "uploads"
        folder = root / f"up-{upid}"
        folder.mkdir(parents=True)
        (folder / "00000.part").write_bytes(b"video")
        (folder / "meta.json").write_text(json.dumps({"user": self.uid}), encoding="utf-8")
        meta = {"user": self.uid, "name": "video.mp4", "ext": ".mp4", "size": 5,
                "part": 5, "parts": 1, "options": {}, "creator": ""}
        with ctx.as_user(self.uid), contextlib.ExitStack() as stack:
            for patch in self.patches(**{
                "up_get": mock.patch.object(server, "_up_get", return_value=meta),
                "up_root": mock.patch.object(server, "_up_root", return_value=root),
                "scan": mock.patch.object(server, "_malware_check", return_value="not a video"),
            }):
                stack.enter_context(patch)
            delete = stack.enter_context(mock.patch.object(server.jobs, "delete"))
            with self.assertRaises(HTTPException) as caught:
                server.upload_finish(upid)
        self.assertEqual(caught.exception.status_code, 400)
        delete.assert_called_once_with(self.job["id"], refund=True)


class LiveRollbackTests(unittest.TestCase):
    def test_session_construction_refusal_refunds_the_live_source_slot(self):
        uid = "u_live_rollback_test"
        job = {"id": "live-test-123", "user": uid, "source": {"type": "live"}, "dir": "/tmp/unused-live-test"}
        creator = {"id": "creator", "name": "Creator", "channel": "https://www.youtube.com/@creator",
                   "lang": "en"}
        with ctx.as_user(uid), \
             mock.patch.object(server.live, "active_for", return_value=False), \
             mock.patch.object(server.live, "active_mine", return_value=[]), \
             mock.patch.object(server.live, "_full", return_value=False), \
             mock.patch.object(server.live.media, "site_allowed", return_value=True), \
             mock.patch.object(server.live.media, "youtube_paused", return_value=False), \
             mock.patch.object(fetch_model, "known", return_value=True), \
             mock.patch.object(transcribe, "model_ready", return_value=True), \
             mock.patch.object(tools, "missing", return_value=[]), \
             mock.patch.object(server.live.jobs, "create", return_value=job), \
             mock.patch.object(server.live.jobs, "save"), \
             mock.patch.object(server.live.jobs, "delete") as delete, \
             mock.patch.object(server.live, "Session", side_effect=clipping.Refused("policy changed")):
            with self.assertRaises(clipping.Refused):
                server.live.start_session(creator)
        delete.assert_called_once_with(job["id"], refund=True)


if __name__ == "__main__":
    unittest.main()
