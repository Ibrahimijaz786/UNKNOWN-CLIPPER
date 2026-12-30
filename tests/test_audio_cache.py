"""A job downloads its audio once: audio_src.* is kept while the job is unfinished and
reused on retries/restarts instead of fetching a big video again and again."""
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from studio import media


class CachedAudioTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="uc-audiocache-")
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    def _wav(self, name="audio_src.wav"):
        p = self.d / name
        sf.write(str(p), np.zeros(16000, dtype="int16"), 16000)
        return p

    def test_whole_download_is_reused_without_any_network(self):
        if not shutil.which("ffprobe"):   # the cache check probes with ffprobe (a hard app requirement)
            self.skipTest("ffprobe not available")
        keep = self._wav()
        got = []
        out = media.download_audio("https://invalid.example/never-fetched", self.d, got.append)
        self.assertEqual(out, keep)
        self.assertEqual(got, [1.0])

    def test_partial_part_file_is_not_a_cache_hit(self):
        (self.d / "audio_src.m4a.part").write_bytes(b"x" * 2048)
        self.assertIsNone(media.cached_audio(self.d))

    def test_corrupt_file_is_not_reused(self):
        (self.d / "audio_src.m4a").write_bytes(b"this is not audio at all" * 100)
        self.assertIsNone(media.cached_audio(self.d))

    def test_nothing_downloaded_yet(self):
        self.assertIsNone(media.cached_audio(self.d))


if __name__ == "__main__":
    unittest.main()
