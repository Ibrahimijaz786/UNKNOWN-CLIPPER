"""Server side of the Discord bot's job inspection: _bot_job_inspect behind
GET /api/bot/job-inspect \u2014 exact/prefix job-code matching and error enrichment
(the bot's /job and /errorclip commands)."""
import unittest
from unittest import mock

from fastapi import HTTPException

from studio import server


def _job(jid, status="done", clips=None, error=None):
    j = {"id": jid, "title": f"Job {jid}", "status": status, "stage": "Done", "progress": 1.0,
         "created": 1700000000, "clips": clips or []}
    if error:
        j["error"] = error
    return j


class BotJobInspectTests(unittest.TestCase):
    def setUp(self):
        self.jobs = [
            _job("20261231-170802-aaa", clips=[
                {"id": "clip01", "title": "Good", "status": "done", "score": 91},
                {"id": "clip02", "title": "Bad", "status": "error", "score": 70,
                 "error": "ffmpeg failed: Output file does not contain any stream"},
            ]),
            _job("20261231-170802-bbb", status="error", error="YouTube blocked the download", clips=[]),
            _job("20270101-120000-ccc", status="running", clips=[]),
        ]
        patcher = mock.patch.object(server.jobs, "all_jobs", return_value=self.jobs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_exact_match_with_error_clips(self):
        out = server._bot_job_inspect("20261231-170802-aaa")
        self.assertEqual(out["clips_done"], 1)
        self.assertEqual(out["clips_error"], 1)
        bad = out["clips"][1]
        self.assertEqual(bad["status"], "error")
        self.assertIn("ffmpeg", bad["error"])
        self.assertTrue(bad.get("why"))
        self.assertTrue(bad.get("tip"))
        self.assertNotIn("error", out["clips"][0])

    def test_unique_prefix_match(self):
        out = server._bot_job_inspect("20270101-12")
        self.assertEqual(out["id"], "20270101-120000-ccc")

    def test_ambiguous_prefix_is_400(self):
        with self.assertRaises(HTTPException) as cm:
            server._bot_job_inspect("20261231-170802-")
        self.assertEqual(cm.exception.status_code, 400)

    def test_missing_job_404_and_empty_400(self):
        with self.assertRaises(HTTPException) as cm:
            server._bot_job_inspect("does-not-exist")
        self.assertEqual(cm.exception.status_code, 404)
        with self.assertRaises(HTTPException) as cm:
            server._bot_job_inspect("  ")
        self.assertEqual(cm.exception.status_code, 400)

    def test_job_level_error_is_enriched(self):
        out = server._bot_job_inspect("20261231-170802-bbb")
        self.assertEqual(out["status"], "error")
        self.assertIn("YouTube blocked", out["error"])
        self.assertTrue(out.get("why"))
        self.assertTrue(out.get("tip"))


if __name__ == "__main__":
    unittest.main()
