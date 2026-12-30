"""Regression tests for private, per-user AI provider/key vaults."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from studio import ai, config, ctx


class AIUserVaultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="uc-ai-user-test-")
        self.addCleanup(self.tmp.cleanup)
        self.data_patch = mock.patch.object(config, "DATA_DIR", Path(self.tmp.name))
        self.data_patch.start()
        self.addCleanup(self.data_patch.stop)
        self.old_saved = ai._saved.copy()
        self.old_problems = ai._problems.copy()
        self.old_status = ai._status_cache.copy()
        self.old_problem = ai.problem.copy()
        ai._saved.clear()
        ai._problems.clear()
        ai._status_cache.clear()
        ai.problem.clear()
        ai.problem.update(text="", at=0.0)
        self.addCleanup(self._restore_ai_state)

    def _restore_ai_state(self):
        ai._saved.clear()
        ai._saved.update(self.old_saved)
        ai._problems.clear()
        ai._problems.update(self.old_problems)
        ai._status_cache.clear()
        ai._status_cache.update(self.old_status)
        ai.problem.clear()
        ai.problem.update(self.old_problem)

    def test_each_user_gets_a_private_vault_and_uses_only_own_key(self):
        calls = []

        def fake_openai(model, prompt, schema, timeout=None, temperature=0.4, images=None,
                        tries=None, pid=None, key_override=None, base_override=None):
            calls.append((model, pid, key_override))
            return ["ok"], 1, 1

        with ctx.as_user("u_alice"):
            ai.save("openai", "alice-model", "", "alice-key")
            alice_file = ai._file()
            self.assertTrue(ai.ready())
            self.assertEqual(ai.key(), "alice-key")
            with mock.patch.object(ai, "_openai", side_effect=fake_openai):
                ai.call("alice-model", "prompt", {})

        with ctx.as_user("u_bob"):
            self.assertFalse(ai.ready())
            self.assertEqual(ai.key(), "")
            self.assertEqual(ai.public()["vault"]["providers"], {})
            ai.save("openai", "bob-model", "", "bob-key")
            bob_file = ai._file()
            with mock.patch.object(ai, "_openai", side_effect=fake_openai):
                ai.call("bob-model", "prompt", {})

        self.assertNotEqual(alice_file, bob_file)
        self.assertNotIn("alice-key", bob_file.read_text(encoding="utf-8"))
        self.assertNotIn("bob-key", alice_file.read_text(encoding="utf-8"))
        self.assertEqual(calls, [("alice-model", "openai", "alice-key"),
                                 ("bob-model", "openai", "bob-key")])

        with ctx.as_user("u_alice"):
            self.assertEqual(ai.key(), "alice-key")
            self.assertEqual(ai.models(), ["alice-model"])

    def test_standard_user_does_not_inherit_legacy_server_key_but_admin_gets_private_copy(self):
        legacy = {"active": "nvidia", "fallbacks": [], "providers": {"nvidia": {
            "keys": ["server-key"], "models": ["nvidia/model"], "base_url": ""}}}
        legacy_file = Path(self.tmp.name) / "ai.json"
        legacy_file.write_text(json.dumps(legacy), encoding="utf-8")

        with mock.patch("studio.auth.get_user", return_value=SimpleNamespace(is_admin=False)):
            with ctx.as_user("u_standard"):
                self.assertFalse(ai.ready())
                self.assertEqual(ai.key(), "")
                self.assertFalse(ai._file().exists())

        ai._saved.clear()
        with mock.patch("studio.auth.get_user", return_value=SimpleNamespace(is_admin=True)):
            with ctx.as_user("u_admin"):
                self.assertEqual(ai.key(), "server-key")
                self.assertTrue(ai._file().exists())
                private_file = ai._file()
                self.assertNotEqual(private_file, legacy_file)

        self.assertEqual(json.loads(legacy_file.read_text(encoding="utf-8"))["providers"]["nvidia"]["keys"],
                         ["server-key"])

    def test_ai_errors_and_status_cache_are_isolated_by_user(self):
        with ctx.as_user("u_one"):
            with mock.patch.object(ai, "explain", return_value="one user's key failed"):
                ai.note_problem(RuntimeError("failed"))
            self.assertEqual(ai.problem_info()["text"], "one user's key failed")
            one_status_key = ai._status_key("nvidia")

        with ctx.as_user("u_two"):
            self.assertEqual(ai.problem_info()["text"], "")
            self.assertNotEqual(ai._status_key("nvidia"), one_status_key)
            ai.clear_problem()

        with ctx.as_user("u_one"):
            self.assertEqual(ai.problem_info()["text"], "one user's key failed")
            ai.clear_problem()
            self.assertEqual(ai.problem_info()["text"], "")

    def test_public_settings_contain_only_key_suffixes(self):
        with ctx.as_user("u_public"):
            ai.save("openai", "model-one", "", "alice-secret-1234")
            public = ai.public()
            encoded = json.dumps(public)
            self.assertNotIn("alice-secret-1234", encoded)
            self.assertEqual(public["key_hint"], "1234")
            self.assertEqual(public["vault"]["providers"]["openai"]["key_hints"], ["1234"])

    def test_fallback_profile_never_borrows_active_profile_key(self):
        with ctx.as_user("u_fallback"):
            ai.save("openai", "active-model", "", "active-secret")
            vault = ai._vault()
            vault["providers"]["anthropic"] = {"keys": [], "models": ["orphan-model"], "base_url": ""}
            ai._write_vault(vault)
            with mock.patch.object(ai, "_openai") as openai, mock.patch.object(ai, "_anthropic") as anthropic:
                with self.assertRaisesRegex(ValueError, "Save a key"):
                    ai.call("orphan-model", "prompt", {})
                openai.assert_not_called()
                anthropic.assert_not_called()

            vault = ai._vault()
            vault["providers"]["anthropic"]["keys"] = ["fallback-secret"]
            ai._write_vault(vault)
            calls = []

            def fake_anthropic(model, prompt, schema, timeout=None, temperature=0.4, images=None,
                               tries=None, pid=None, key_override=None, base_override=None):
                calls.append((model, key_override))
                return ["ok"], 1, 1

            with mock.patch.object(ai, "_anthropic", side_effect=fake_anthropic):
                ai.call("orphan-model", "prompt", {})
            self.assertEqual(calls, [("orphan-model", "fallback-secret")])

            vault = ai._vault()
            vault["providers"]["custom"] = {"keys": ["custom-secret"], "models": ["custom-model"], "base_url": ""}
            ai._write_vault(vault)
            with mock.patch.object(ai, "_openai") as openai:
                with self.assertRaisesRegex(ValueError, "address"):
                    ai.call("custom-model", "prompt", {})
                openai.assert_not_called()

    def test_provider_errors_redact_active_and_fallback_keys(self):
        with ctx.as_user("u_redaction"):
            ai.save("openai", "active-model", "", "active-secret-1234")
            vault = ai._vault()
            vault["providers"]["anthropic"] = {
                "keys": ["fallback-secret-5678"], "models": ["fallback-model"], "base_url": ""}
            ai._write_vault(vault)
            response = SimpleNamespace(
                text="rejected active-secret-1234 and fallback-secret-5678",
                status_code=401, headers={})
            with self.assertRaises(ai.AIError) as caught:
                ai._fail(response, "active-model", "active-secret-1234")
            self.assertNotIn("active-secret-1234", str(caught.exception))
            self.assertNotIn("fallback-secret-5678", str(caught.exception))
            self.assertIn("<key>", str(caught.exception))

    def test_background_watch_binds_each_account(self):
        seen = []

        def status(force=False):
            seen.append(ctx.uid_or_none())
            return {"providers": []}

        with mock.patch.object(config, "ACCOUNTS", True), \
                mock.patch("studio.auth.user_ids", return_value=["u_one", "u_two"]), \
                mock.patch.object(ai, "provider_status", side_effect=status):
            ai._watch_once()
        self.assertEqual(seen, ["u_one", "u_two"])
        self.assertIsNone(ctx.uid_or_none())

    def test_ctx_bind_keeps_background_call_with_submitting_user(self):
        with ctx.as_user("u_alice"):
            # Keep the submitting user's context when a worker thread runs the callback.
            ai.save("openai", "alice-model", "", "alice-key")
            bound = ctx.bind(lambda: ai.key())
        with ctx.as_user("u_bob"):
            self.assertEqual(bound(), "alice-key")

    def test_status_probes_keep_owner_in_worker_threads(self):
        seen = []

        def probe(pid, pr, model, prompt, schema, timeout=60, tries=None):
            seen.append((ctx.uid_or_none(), pid, pr["keys"][0]))
            return None

        with ctx.as_user("u_one"):
            ai.save("openai", "model-one", "", "key-one")
            with mock.patch.object(ai, "_ask_profile", side_effect=probe):
                ai.provider_status(force=True)
        with ctx.as_user("u_two"):
            ai.save("openai", "model-two", "", "key-two")
            with mock.patch.object(ai, "_ask_profile", side_effect=probe):
                ai.provider_status(force=True)

        self.assertEqual(seen, [("u_one", "openai", "key-one"), ("u_two", "openai", "key-two")])
        self.assertEqual(set(ai._status_cache), {("u_one", "openai"), ("u_two", "openai")})

    def test_unbound_accounts_on_fails_closed_with_explicit_server_opt_in(self):
        legacy = {"active": "openai", "fallbacks": [], "providers": {"openai": {
            "keys": ["legacy-server-key"], "models": ["legacy-model"], "base_url": ""}}}
        (Path(self.tmp.name) / "ai.json").write_text(json.dumps(legacy), encoding="utf-8")
        with mock.patch.object(config, "ACCOUNTS", True):
            self.assertIsNone(ctx.uid_or_none())
            self.assertFalse(ai.ready())
            self.assertEqual(ai.key(), "")
            self.assertEqual(ai.public()["vault"]["providers"], {})
            with self.assertRaises(ctx.NoUser):
                ai.save("openai", "new-model", "", "new-key")
            with ctx.as_server():
                self.assertEqual(ai.key(), "legacy-server-key")
                self.assertTrue(ai.ready())

    def test_standard_user_ai_route_does_not_require_admin(self):
        from studio import server
        user = SimpleNamespace(id="u_standard_route", is_admin=False, disabled=False)
        request = SimpleNamespace(state=SimpleNamespace(user=user))
        with ctx.as_user(user.id), \
                mock.patch.object(server, "_me", return_value=user), \
                mock.patch.object(server, "_admin", side_effect=AssertionError("admin check used")), \
                mock.patch.object(server.ai, "public", return_value={"ready": False}):
            self.assertEqual(server.ai_get(request), {"ready": False})
        with mock.patch.object(server, "_me", return_value=None):
            with self.assertRaises(server.HTTPException) as caught:
                server.ai_get(request)
        self.assertEqual(caught.exception.status_code, 401)


if __name__ == "__main__":
    unittest.main()
