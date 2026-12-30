"""Regression tests for Studio edits, exports and virality metadata.

Run with ``python -m unittest discover -s tests``; no web server or AI key is
needed for these unit tests.
"""
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from studio import editing, exports, virality


class EditTests(unittest.TestCase):
    def setUp(self):
        self.job = {"dir": "/tmp/uc-test-no-transcript"}
        self.clip = {
            "id": "clip01", "start": 10, "end": 20, "file": "clip01.mp4", "title": "A test",
            "edit_words": [
                {"w": "one", "s": 0, "e": .4}, {"w": "two", "s": .5, "e": .9},
                {"w": "three", "s": 2, "e": 2.4}, {"w": "four", "s": 5, "e": 5.4},
            ],
            "edit_cuts": [[.5, .9]],
        }

    def test_cuts_are_merged_and_complement_is_kept(self):
        self.assertEqual(editing.clean_cuts([[2, 3], [1, 2.1], [4, 5]], 10), [[1, 3], [4, 5]])
        self.assertEqual(editing.kept_segments(10, [[2, 3]]), [[0, 2], [3, 10]])
        with self.assertRaises(ValueError):
            editing.clean_cuts([[8, 12]], 10)

    def test_words_are_realigned_after_a_cut(self):
        words, segments, duration = editing.realigned_words(self.job, self.clip)
        self.assertEqual(segments, [[0, .5], [.9, 10]])
        self.assertEqual([w["w"] for w in words], ["one", "three", "four"])
        self.assertAlmostEqual(words[1]["s"], 1.6)
        self.assertAlmostEqual(duration, 9.6)
        self.assertNotIn("two", [w["w"] for w in words])

    def test_srt_and_both_xml_formats_are_cut_aware_and_parse(self):
        caption = exports.srt(self.job, self.clip)
        self.assertNotIn("two", caption)
        self.assertIn("00:00:01,600", caption)
        self.assertNotIn("one two", caption)
        self.assertEqual(caption.count("-->"), 3, caption)
        for kind, tag in (("fcpxml", "asset-clip"), ("xmeml", "clipitem")):
            payload = exports.make(kind, self.job, self.clip)
            root = ET.fromstring(payload)
            self.assertEqual(len(root.findall(".//" + tag)), 2)
            self.assertNotIn(b"/tmp/", payload)

    def test_srt_does_not_join_cues_across_a_short_cut(self):
        clip = {"start": 0, "end": 4, "edit_words": [
            {"w": "one", "s": 0, "e": .4}, {"w": "three", "s": .6, "e": 1},
            {"w": "four", "s": 1.2, "e": 1.6},
        ], "edit_cuts": [[.5, .6]]}
        caption = exports.srt(self.job, clip)
        self.assertNotIn("one three", caption)
        self.assertEqual(caption.count("-->"), 2, caption)

    def test_close_cues_never_overlap_after_a_cut(self):
        cues = exports._cues([
            {"w": "one", "s": 0, "e": .04, "_segment": 0},
            {"w": "three", "s": .05, "e": .1, "_segment": 1},
        ])
        self.assertEqual(len(cues), 2)
        self.assertLessEqual(cues[0][1], cues[1][0])
        self.assertGreater(cues[0][1], cues[0][0])

    def test_saved_empty_caption_list_does_not_resurrect_old_words(self):
        clip = {"start": 10, "end": 20, "edit_words": [],
                "heard": {"a": 10, "b": 20, "words": [{"w": "old", "s": 11, "e": 11.4}]}}
        self.assertEqual(editing.caption_words(self.job, clip), [])

    def test_source_rerender_maps_saved_words_to_each_segment(self):
        try:
            from studio import render
        except ImportError:
            self.skipTest("media Python dependencies are not installed")
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.mp4"
            source.write_bytes(b"source")
            clip = {"id": "clip01", "start": 12, "end": 16, "src": str(source), "src_offset": 10,
                    "edit_words": [{"w": "one", "s": .2, "e": .5}, {"w": "two", "s": 1.2, "e": 1.5},
                                   {"w": "three", "s": 2.2, "e": 2.5}, {"w": "four", "s": 3.2, "e": 3.5}],
                    "render_extras": {}, "render_hook": "Hook", "render_script": "", "render_cap_lang": ""}
            job = {"dir": tmp, "source_path": str(source), "width": 320, "height": 180}
            calls = []
            def fake_render(_src, out_dir, name, segment_clip, words, _width, _height, extras=None):
                calls.append((segment_clip["start"], segment_clip["end"], [dict(w) for w in words]))
                (out_dir / f"{name}.mp4").write_bytes(b"segment")
                return {"file": f"{name}.mp4"}
            def fake_run(cmd, cwd=None, timeout=None):
                Path(cmd[-1]).write_bytes(b"edited")
            with mock.patch.object(render, "render_clip", fake_render), mock.patch("studio.media.run", fake_run):
                ok = editing._render_from_source(job, clip, [[0, 1], [2, 4]], Path(tmp) / "edited.mp4")
            self.assertTrue(ok)
            self.assertEqual([(c[0], c[1]) for c in calls], [(2, 3), (4, 6)])
            self.assertEqual([[w["w"] for w in c[2]] for c in calls], [["one"], ["three", "four"]])
            self.assertEqual(calls[0][2][0]["s"], 2.2)
            self.assertEqual(calls[1][2][0]["s"], 4.2)

    def test_restore_all_removes_only_the_derivative(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "clips"
            folder.mkdir()
            raw = folder / "clip01.mp4"
            raw.write_bytes(b"raw")
            derivative = folder / "clip01.edited.mp4"
            derivative.write_bytes(b"edited")
            clip = {"id": "clip01", "start": 0, "end": 4, "file": raw.name,
                    "cover": "clip01.jpg", "edited_file": derivative.name,
                    "edited_cover": "clip01.edited.jpg", "edit_cuts": [[1, 2]], "edit_version": 3}
            editing.clear_edit(clip, {"dir": tmp})
            self.assertTrue(raw.exists())
            self.assertFalse(derivative.exists())
            self.assertEqual(clip["edit_cuts"], [])
            self.assertEqual(clip["edit_version"], 4)
            self.assertEqual(clip["edit_segments"], [[0.0, 4.0]])

    def test_bad_word_times_stay_inside_the_clip(self):
        clip = {"start": 0, "end": 1, "edit_words": [
            {"w": "late", "s": .8, "e": 1.4}, {"w": "overlap", "s": .9, "e": 1.1},
            {"w": "early", "s": -2, "e": .2},
        ]}
        words = editing.caption_words(self.job, clip)
        self.assertTrue(words)
        for word in words:
            self.assertGreaterEqual(word["s"], 0)
            self.assertLessEqual(word["e"], 1)
            self.assertGreater(word["e"], word["s"])

    def test_attachment_names_cannot_contain_paths(self):
        name = exports.export_name({"title": '../../A: title?'}, "srt", "clip01")
        self.assertNotIn("/", name)
        self.assertNotIn("..", name)
        self.assertTrue(name.endswith(".srt"))
        self.assertEqual(exports.export_name({}, "srt", "../../"), "clip.srt")

    def test_ffmpeg_segment_graph_if_ffmpeg_is_available(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe is not installed in the test sandbox")
        with tempfile.TemporaryDirectory() as tmp:
            raw, out = Path(tmp) / "raw.mp4", Path(tmp) / "edited.mp4"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=2:r=30",
                            "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-shortest", str(raw)], check=True, capture_output=True)
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-filter_complex", editing._render_filter([[0, .5], [.9, 2]]),
                            "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(out)],
                           check=True, capture_output=True)
            info = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(out)], text=True)
            self.assertAlmostEqual(float(info.strip()), 1.6, delta=.15)


class ViralityTests(unittest.TestCase):
    def test_legacy_defaults_are_bounded_integers(self):
        result = virality.normalise({"score": 72, "start": 0, "end": 30, "hook": "A hook", "reason": "Clear payoff."})
        for key in ("virality_score", "hook_score", "pacing_score"):
            self.assertIsInstance(result[key], int)
            self.assertGreaterEqual(result[key], 0)
            self.assertLessEqual(result[key], 100)
        self.assertEqual(result["reason"], "Clear payoff.")
        self.assertEqual(result["virality_source"], "legacy")

    def test_ai_values_are_clamped_and_reason_is_kept_crisp(self):
        result = virality.normalise({"score": 50, "virality_score": 140, "hook_score": -4, "pacing_score": "82",
                                     "virality_reason": "A strong opening and payoff."}, source="ai")
        self.assertEqual(result["virality_score"], 100)
        self.assertEqual(result["hook_score"], 0)
        self.assertEqual(result["pacing_score"], 82)
        self.assertEqual(result["reason"], "A strong opening and payoff.")


if __name__ == "__main__":
    unittest.main()
