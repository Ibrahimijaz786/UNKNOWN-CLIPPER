"""Focused regression tests for clip edit persistence and queue ownership."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("UNKNOWN_CLIPPER_DATA", tempfile.mkdtemp(prefix="uc-persistence-test-"))
os.environ.setdefault("UNKNOWN_CLIPPER_ACCOUNTS", "0")

from studio import jobs


class ClipPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        folder = Path(self.tmp.name)
        (folder / "clips").mkdir()
        self.job = {"id": "job1", "user": "u_test", "creator": None, "dir": str(folder),
                    "status": "done", "clips": []}
        self.clip = {"id": "clip01", "status": "done", "file": "clip01.mp4", "cover": "clip01.jpg",
                     "start": 0, "end": 4, "version": 1}
        self.job["clips"].append(self.clip)
        jobs._jobs[self.job["id"]] = self.job

    def tearDown(self):
        jobs._jobs.pop(self.job["id"], None)
        self.tmp.cleanup()

    def sidecar(self):
        return json.loads((Path(self.job["dir"]) / "clips" / "clip01.json").read_text())

    def test_request_edit_persists_job_and_matching_sidecar(self):
        with mock.patch.object(jobs._q, "put") as put, mock.patch.object(jobs.ctx, "bump"):
            jobs.request_edit(self.job["id"], "clip01", {"cuts": [[1, 2]]})
        saved = json.loads((Path(self.job["dir"]) / "job.json").read_text())
        self.assertEqual(saved["clips"][0]["edit_cuts"], [[1, 2]])
        self.assertEqual(saved["clips"][0]["edit_status"], "queued")
        self.assertEqual(self.sidecar()["edit_cuts"], [[1, 2]])
        self.assertEqual(self.sidecar()["edit_status"], "queued")
        put.assert_called_once_with(("edit", "job1", "clip01"))

    def test_invalid_edit_preserves_previous_metadata_and_queue(self):
        self.clip.update(edit_cuts=[[1, 2]], edit_segments=[[0, 1], [2, 4]], edit_status="done",
                         edit_version=2, edited_file="clip01.edited.mp4")
        original = json.loads(json.dumps(self.clip))
        with mock.patch.object(jobs._q, "put") as put:
            with self.assertRaisesRegex(ValueError, "Keep at least one"):
                jobs.request_edit(self.job["id"], "clip01", {"cuts": [[0, 4]]})
        self.assertEqual(self.clip, original)
        self.assertFalse((Path(self.job["dir"]) / "job.json").exists())
        put.assert_not_called()

    def test_worker_failure_updates_job_and_sidecar(self):
        self.clip.update(edit_cuts=[[1, 2]], edit_status="queued")
        jobs._jobs[self.job["id"]] = self.job
        token = jobs.ctx._uid.set(self.job["user"])
        try:
            calls = iter([("edit", "job1", "clip01")])
            def get_one(_quick_only=False):
                try:
                    return next(calls)
                except StopIteration:
                    raise RuntimeError("stop test worker")
            with mock.patch.object(jobs._q, "get", side_effect=get_one), \
                 mock.patch.object(jobs._q, "done") as done, \
                 mock.patch.object(jobs.editing, "render_edit", side_effect=RuntimeError("controlled")), \
                 mock.patch.object(jobs.ctx, "bump"):
                with self.assertRaisesRegex(RuntimeError, "stop test worker"):
                    jobs._worker()
        finally:
            jobs.ctx._uid.reset(token)
        self.assertEqual(self.clip["edit_status"], "error")
        self.assertIn("controlled", self.clip["edit_error"])
        self.assertEqual(self.sidecar()["edit_status"], "error")
        self.assertIn("controlled", self.sidecar()["edit_error"])
        done.assert_called_once_with("job1")

    def test_failed_raw_rerender_updates_sidecar(self):
        self.clip.update(start=0, end=4, score=70, hook="Hook", title="Title",
                         captions=True, options={})
        self.job.update(source_path="", options={})
        with mock.patch.object(jobs, "_wait_render_room"), \
             mock.patch.object(jobs.virality, "ensure", return_value=False), \
             mock.patch.object(jobs, "_clip_stage"), \
             mock.patch.object(jobs, "_piece_again", side_effect=RuntimeError("controlled render failure")), \
             mock.patch.object(jobs, "jlog"), mock.patch.object(jobs.creators, "log"), \
             mock.patch.object(jobs, "save"):
            jobs.render_one(self.job, self.clip, [])
        self.assertEqual(self.clip["status"], "error")
        self.assertEqual(self.sidecar()["status"], "error")
        self.assertIn("controlled render failure", self.sidecar()["error"])

    def test_rerender_validation_is_atomic_and_copies_do_not_inherit_cuts(self):
        self.clip.update(edit_cuts=[[1, 2]], edit_status="done", edit_version=2,
                         edited_file="clip01.edited.mp4")
        (Path(self.job["dir"]) / "clips" / "clip01.edited.mp4").write_bytes(b"edited")
        with mock.patch.object(jobs._q, "put"):
            with self.assertRaisesRegex(ValueError, "3 to 180"):
                jobs.request_render("job1", "clip01", {"end": 1})
        self.assertEqual(self.clip["edit_cuts"], [[1, 2]])
        self.assertEqual(self.clip["edit_version"], 2)
        self.assertTrue((Path(self.job["dir"]) / "clips" / "clip01.edited.mp4").exists())
        with mock.patch.object(jobs, "request_render") as render, mock.patch.object(jobs._q, "put"):
            jobs.copy_clip("job1", "clip01", {})
        copied = next(c for c in self.job["clips"] if c["id"] == "clip01-2")
        for key in jobs.EDIT_FIELDS:
            self.assertNotIn(key, copied)
        render.assert_called_once_with("job1", "clip01-2", {})


if __name__ == "__main__":
    unittest.main()
