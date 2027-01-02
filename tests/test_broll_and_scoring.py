"""Context scoring (Task 1), B-roll suggestions (Task 2) and AI model mapping (Task 3)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from studio import ai, broll, config, ctx, unknown_clips, virality


class BreakdownScoringTests(unittest.TestCase):
    def test_legacy_clip_keeps_its_score_and_gains_defaults(self):
        result = virality.normalise({"score": 72, "start": 0, "end": 30, "hook": "A hook", "reason": "Clear payoff."})
        self.assertEqual(result["score"], 72)                      # never quietly re-scored
        for key in virality.BREAKDOWN_FIELDS:
            self.assertIsInstance(result[key], int)
            self.assertGreaterEqual(result[key], 0)
            self.assertLessEqual(result[key], 100)
        self.assertEqual(result["moment_type"], "")

    def test_ai_context_breakdown_becomes_the_composite_score(self):
        raw = {"score": 50, "start": 0, "end": 30, "hook": "A hook", "reason": "ok",
               "hook_score": 90, "pacing_score": 80, "completeness_score": 95,
               "standalone_score": 85, "payoff_score": 90, "emotion_score": 40, "novelty_score": 70,
               "moment_type": "Surprising Fact", "opening_hook_type": "bold claim"}
        result = virality.normalise(raw, source="ai")
        self.assertEqual(result["score"], virality.composite(result))
        self.assertNotEqual(result["score"], 50)                   # the gut-feel number is replaced
        self.assertEqual(result["moment_type"], "surprising_fact")
        self.assertEqual(result["opening_hook_type"], "bold_claim")

    def test_partial_breakdown_does_not_replace_the_score(self):
        raw = {"score": 66, "start": 0, "end": 30, "hook": "A hook", "reason": "ok",
               "completeness_score": 10}
        self.assertEqual(virality.normalise(raw, source="ai")["score"], 66)

    def test_weights_sum_to_one(self):
        self.assertAlmostEqual(sum(virality.BREAKDOWN_WEIGHTS.values()), 1.0)

    def test_window_scoring_uses_composite_only_when_breakdown_supplied(self):
        score, _ = unknown_clips._composite_or(
            {"score": 60, "hook_score": 90, "completeness_score": 90, "payoff_score": 90}, 60)
        self.assertGreater(score, 60)
        self.assertEqual(unknown_clips._composite_or({"score": 60}, 60)[0], 60)

    def test_repeated_moment_is_caught_by_transcript_even_without_overlap(self):
        def clip(start, hook, title, text):
            return {"start": start, "end": start + 30, "hook": hook, "title": title,
                    "_tokens": unknown_clips._content_tokens([{"w": w} for w in text.split()])}
        first = clip(0, "One thing", "Alpha", "the rocket exploded over the harbor yesterday morning")
        repeat = clip(900, "Different words", "Beta", "rocket exploded harbor yesterday morning again")
        other = clip(1800, "Cooking show", "Gamma", "pancakes butter skillet breakfast syrup")
        self.assertTrue(unknown_clips._same_moment(first, repeat))
        self.assertFalse(unknown_clips._same_moment(first, other))


class BrollTests(unittest.TestCase):
    def _words(self):
        words, t = [], 0.0
        for w in "And today we visited the Burj Khalifa in Dubai and it cost exactly 85000 rupees".split():
            words.append({"w": w, "s": round(t, 2), "e": round(t + 0.4, 2)})
            t += 0.55
        words.append({"w": "wow!", "s": round(t, 2), "e": round(t + 0.4, 2)})
        return words

    def test_heuristic_finds_number_named_place_and_reaction(self):
        words = self._words()
        sug = broll.heuristic_suggest(words, words[-1]["e"] + 1)
        types = {s["type"] for s in sug}
        self.assertIn("emphasis", types)          # 85000
        self.assertIn("broll_image", types)       # Burj Khalifa / Dubai
        self.assertIn("zoom", types)              # wow!
        for s in sug:
            self.assertEqual(s["status"], "pending")
            self.assertLessEqual(s["end"], words[-1]["e"] + 1)

    def test_clean_suggestions_clamps_and_drops_garbage(self):
        out = broll.clean_suggestions([
            {"type": "image", "start": -3, "end": 4, "label": "Pic", "query": "a tower"},
            {"type": "nonsense", "start": 0, "end": 5, "label": "x"},
            {"type": "broll_image", "start": 1, "end": 5, "label": "no query at all"},
            {"type": "zoom", "start": 2, "end": 2.5, "label": "short"},      # extended to min duration
            "not a dict",
        ], 30, source="ai")
        self.assertEqual([s["type"] for s in out], ["broll_image", "zoom"])
        self.assertEqual(out[0]["start"], 0)                                 # clamped, not dropped
        self.assertGreaterEqual(out[1]["end"] - out[1]["start"], broll._MIN_DUR["zoom"])

    def test_approval_gates_rendering_and_media_must_exist(self):
        words = self._words()
        clip = {"start": 0, "end": words[-1]["e"] + 1,
                "broll": broll.heuristic_suggest(words, words[-1]["e"] + 1)}
        self.assertEqual(broll.approved_effects(clip), [])                    # nothing approved yet
        zoom = next(s for s in clip["broll"] if s["type"] == "zoom")
        image = next((s for s in clip["broll"] if s["type"] == "broll_image"), None)
        broll.set_status(clip, zoom["id"], "approved")
        if image:
            broll.set_status(clip, image["id"], "approved")                   # approved but no media yet
        approved = broll.approved_effects(clip)
        self.assertEqual([s["type"] for s in approved], ["zoom"])
        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp) / "tower.png"
            media.write_bytes(b"\x89PNG")
            broll.attach_media(clip, image["id"], str(media))
            self.assertIn("broll_image", [s["type"] for s in broll.approved_effects(clip)])
            merged = broll.merge_suggestions(clip["broll"], broll.heuristic_suggest(words, clip["end"]))
            kept = next(s for s in merged if s["id"] == image["id"])
            self.assertEqual(kept["status"], "approved")                      #decision survives a re-run
            self.assertEqual(kept["path"], str(media))

    def test_status_validation(self):
        clip = {"broll": [{"id": "br-x", "type": "zoom", "start": 0, "end": 2, "status": "pending", "path": ""}]}
        with self.assertRaises(ValueError):
            broll.set_status(clip, "br-x", "maybe")
        with self.assertRaises(ValueError):
            broll.set_status(clip, "br-missing", "approved")
        with self.assertRaises(ValueError):
            broll.attach_media(clip, "br-x", "/etc/passwd.txt")

    def test_render_effects_build_zoom_and_broll_filters(self):
        from studio import render
        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp) / "tower.png"
            media.write_bytes(b"\x89PNG")
            effects = [
                {"type": "zoom", "start": 1.0, "end": 3.0, "zoom": 1.3, "transition": "fade"},
                {"type": "broll_image", "start": 5.0, "end": 8.0, "path": str(media), "transition": "fade"},
                {"type": "broll_image", "start": 9.0, "end": 11.0, "path": "", "transition": "fade"},
            ]
            fc, more, last, n = render._apply_effects("[0:v]", "v0", effects, [], 3)
            self.assertIn("between(t,1.000,3.000)", fc)
            self.assertIn("crop=830:1476", fc)                                # 1080/1.3, 1920/1.3 centre crop
            self.assertIn("[3:v]", fc)                                        # media is input 3
            self.assertIn("-loop", more)
            self.assertEqual(last, "vb1")                                     # missing media skipped
            self.assertEqual(n, 4)

    def test_shift_for_segment_rebases_and_drops(self):
        sug = [{"id": "a", "start": 5.0, "end": 8.0, "type": "zoom"},
               {"id": "b", "start": 20.0, "end": 22.0, "type": "zoom"}]
        out = broll.shift_for_segment(sug, 4.0, 12.0)
        self.assertEqual([(s["id"], s["start"], s["end"]) for s in out], [("a", 1.0, 4.0)])


class ModelMappingTests(unittest.TestCase):
    """Task 3: the same model id under two providers must reach each provider's own key."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="uc-map-test-")
        self.addCleanup(self.tmp.cleanup)
        self.data_patch = mock.patch.object(config, "DATA_DIR", Path(self.tmp.name))
        self.data_patch.start()
        self.addCleanup(self.data_patch.stop)
        self.old_saved = ai._saved.copy()
        ai._saved.clear()
        self.addCleanup(lambda: (ai._saved.clear(), ai._saved.update(self.old_saved)))

    def _two_providers_same_model(self):
        with ctx.as_user("u_map"):
            ai.save("ollama", "llama3.1", "", "")
            vault = ai._vault()
            vault["providers"]["lmstudio"] = {"keys": ["lm-secret"], "models": ["llama3.1"],
                                              "base_url": "", "usable": {}}
            vault["fallbacks"] = ["lmstudio"]
            ai._write_vault(vault)

    def test_model_chain_keeps_duplicate_model_per_provider(self):
        self._two_providers_same_model()
        with ctx.as_user("u_map"):
            chain = ai.model_chain()
            self.assertIn(("ollama", "llama3.1"), chain)
            self.assertIn(("lmstudio", "llama3.1"), chain)
            self.assertEqual(ai.models(), ["llama3.1"])                       # legacy flat view unchanged
            warnings = ai.model_map()["warnings"]
            self.assertTrue(any("llama3.1" in w and "more than one provider" in w for w in warnings))

    def test_call_with_provider_hint_uses_that_providers_key(self):
        self._two_providers_same_model()
        calls = []

        def fake(model, prompt, schema, timeout=None, temperature=0.4, images=None,
                 tries=None, pid=None, key_override=None, base_override=None):
            calls.append((pid, key_override))
            return ["ok"], 1, 1

        with ctx.as_user("u_map"):
            with mock.patch.object(ai, "_openai", side_effect=fake):
                ai.call("llama3.1", "p", {}, provider="lmstudio")
                ai.call("llama3.1", "p", {}, provider="ollama")
        self.assertEqual(calls, [("lmstudio", "lm-secret"), ("ollama", "")])

    def test_brain_ask_ai_walks_routed_pairs_in_order(self):
        from studio import brain
        self._two_providers_same_model()
        seen = []

        def fake_call(model, prompt, schema, timeout=None, temperature=0.4, images=None,
                      thinking="", tries=None, provider=None):
            seen.append(provider)
            raise RuntimeError("HTTP 503 busy")

        with ctx.as_user("u_map"):
            with mock.patch.object(ai, "call", side_effect=fake_call), \
                    mock.patch.object(brain, "retry_wait", return_value=None):
                with self.assertRaises(RuntimeError):
                    brain.ask_ai("p", {}, purpose="test", quick=True)
        self.assertEqual(seen, ["ollama", "lmstudio"])                        # both copies actually tried


class BrollEndpointTests(unittest.TestCase):
    def setUp(self):
        from studio import server, jobs  # noqa: F401 - imported after deps are present
        self.server = server
        self.tmp = tempfile.TemporaryDirectory(prefix="uc-broll-test-")
        self.addCleanup(self.tmp.cleanup)
        self.words = [{"w": w, "s": float(i), "e": float(i) + 0.5}
                      for i, w in enumerate("we visited Burj Khalifa and paid 85000 rupees wow!".split())]
        self.clip = {"id": "c1", "status": "done", "start": 0.0, "end": 9.0, "title": "t", "hook": "h",
                     "score": 70, "edit_words": list(self.words)}
        self.job = {"id": "j1", "dir": self.tmp.name, "source": {"name": "x"}, "status": "done",
                    "clips": [self.clip]}

    def _call(self, fn, *args, **kw):
        with ctx.as_user("u_broll"), \
                mock.patch.object(self.server, "_clip_or_404", return_value=(self.job, self.clip)), \
                mock.patch.object(self.server, "_throttle", lambda *a, **k: None), \
                mock.patch.object(self.server.jobs, "save", lambda job: None), \
                mock.patch.object(self.server.jobs, "write_clip_sidecar", lambda job, clip: None):
            return fn(*args, **kw)

    def test_suggest_approve_attach_flow_and_no_path_leak(self):
        server = self.server
        out = self._call(server.clip_broll_suggest, "j1", "c1", {"source": "heuristic"})
        public_clip = out["clips"][0]
        self.assertTrue(public_clip["broll"])
        self.assertTrue(all(s["status"] == "pending" for s in public_clip["broll"]))
        sid = self.clip["broll"][0]["id"]
        media = Path(self.tmp.name) / "pic.png"
        media.write_bytes(b"\x89PNG")
        self._call(server.clip_broll_update, "j1", "c1", sid, {"status": "approved", "path": str(media)})
        found = broll.find_suggestion(self.clip, sid)
        self.assertEqual(found["status"], "approved")
        self.assertEqual(found["path"], str(media))
        out = self.server.jobs.public(self.job)
        row = next(s for s in out["clips"][0]["broll"] if s["id"] == sid)
        self.assertNotIn("path", row)                                         # server path never reaches the page
        self.assertTrue(row["has_media"])
        with self.assertRaises(server.HTTPException) as caught:
            self._call(server.clip_broll_update, "j1", "c1", sid, {"path": "/etc/hostname"})
        self.assertEqual(caught.exception.status_code, 400)


    def test_approve_pending_only_touches_pending(self):
        clip = {"broll": [{"id": "a", "status": "pending"}, {"id": "b", "status": "rejected"},
                          {"id": "c", "status": "pending"}, {"id": "d", "status": "applied"}]}
        self.assertEqual(broll.approve_pending(clip), 2)
        self.assertEqual([s["status"] for s in clip["broll"]], ["approved", "rejected", "approved", "applied"])

    def test_broll_auto_defaults_off(self):
        from studio import accounts
        self.assertIs(accounts.SETTING_DEFAULTS["broll_auto"], False)

    def test_suggest_auto_approves_and_rerenders_when_setting_on(self):
        server = self.server
        renders = []
        with mock.patch.object(server.accounts, "settings", return_value={"broll_auto": True}), \
                mock.patch.object(server.jobs, "request_render", lambda jid, cid, body: renders.append((jid, cid, body))):
            out = self._call(server.clip_broll_suggest, "j1", "c1", {"source": "heuristic"})
        public_clip = out["clips"][0]
        self.assertTrue(public_clip["broll"])
        self.assertTrue(all(s["status"] == "approved" for s in public_clip["broll"]))
        self.assertEqual(renders, [("j1", "c1", {})])   # drawable ideas -> re-rendered for the owner

    def test_suggest_stays_manual_when_setting_off(self):
        server = self.server
        renders = []
        with mock.patch.object(server.accounts, "settings", return_value={"broll_auto": False}), \
                mock.patch.object(server.jobs, "request_render", lambda jid, cid, body: renders.append((jid, cid, body))):
            out = self._call(server.clip_broll_suggest, "j1", "c1", {"source": "heuristic"})
        self.assertTrue(out["clips"][0]["broll"])
        self.assertTrue(all(s["status"] == "pending" for s in out["clips"][0]["broll"]))
        self.assertEqual(renders, [])


if __name__ == "__main__":
    unittest.main()
