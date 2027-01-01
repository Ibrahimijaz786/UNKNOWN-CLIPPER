"""Discord bot (bot/bot.py) pure helpers: the health-alert state machine, report
keys/dedupe memory, and display helpers. Skipped when discord.py is not installed
(the bot runs on its own host from bot/requirements.txt)."""
import asyncio
import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    import discord

    HAVE_DISCORD = hasattr(discord, "Client")
except Exception:
    HAVE_DISCORD = False


def _load_bot():
    # bot.py reads its tokens from the environment at import; set dummies for the
    # load, then restore the environment exactly (other tests share this process,
    # and e.g. the MCP client treats a bot token in the env as credentials).
    keys = ("DISCORD_TOKEN", "UNKNOWN_CLIPPER_BOT_TOKEN")
    saved = {k: os.environ.get(k) for k in keys}
    os.environ.setdefault("DISCORD_TOKEN", "test-token")
    os.environ.setdefault("UNKNOWN_CLIPPER_BOT_TOKEN", "test-bot-token")
    try:
        path = Path(__file__).parent.parent / "bot" / "bot.py"
        spec = importlib.util.spec_from_file_location("uc_bot_under_test", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@unittest.skipUnless(HAVE_DISCORD, "discord.py not installed (bot runs on its own host)")
class BotHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bot = _load_bot()

    def test_trunc(self):
        self.assertEqual(self.bot.trunc("abc", 10), "abc")
        self.assertEqual(self.bot.trunc(""), "")
        self.assertEqual(self.bot.trunc(None), "")
        t = self.bot.trunc("x" * 50, 10)
        self.assertEqual(len(t), 10)
        self.assertTrue(t.endswith("…"))

    def test_num_never_none_but_keeps_zero(self):
        self.assertEqual(self.bot.num(None), "?")
        self.assertEqual(self.bot.num(0), 0)
        self.assertEqual(self.bot.num(42), 42)

    def test_report_key(self):
        r = {"job": "j1", "clip": "clip03", "created": 10, "made_at": 20}
        self.assertEqual(self.bot._report_key(r), ("j1", "clip03", 10, 20))
        self.assertIsNone(self.bot._report_key("nope"))
        self.assertIsNone(self.bot._report_key(None))
        self.assertEqual(self.bot._report_key({}), (None, None, None, None))

    def test_remember_prunes_oldest(self):
        self.bot._seen_reports.clear()
        for i in range(2500):
            self.bot._remember(("j", i))
        self.assertLessEqual(len(self.bot._seen_reports), 2000)
        self.assertIn(("j", 2499), self.bot._seen_reports)
        self.assertNotIn(("j", 0), self.bot._seen_reports)
        self.bot._seen_reports.clear()

    def test_health_first_observation_down_alerts_now(self):
        st = {"up": None, "since": 0, "alerted_at": 0}
        self.assertEqual(self.bot.health_transition(st, False, 1000.0), ("down", 0))
        self.assertEqual(st["alerted_at"], 1000.0)
        self.assertEqual(self.bot.health_transition(st, False, 1060.0), (None, 0))
        self.assertEqual(self.bot.health_transition(st, False, 1900.0), ("still_down", 15))

    def test_health_recovery_reports_downtime(self):
        st = {"up": None, "since": 0, "alerted_at": 0}
        self.assertEqual(self.bot.health_transition(st, True, 100.0), (None, 0))
        self.assertEqual(self.bot.health_transition(st, False, 200.0), ("down", 0))
        self.assertEqual(self.bot.health_transition(st, True, 200.0 + 30 * 60), ("up", 30))
        self.assertEqual(self.bot.health_transition(st, True, 5000.0), (None, 0))

    def test_progress_bar(self):
        self.assertEqual(self.bot._progress_bar(0), "░" * 10 + " 0%")
        self.assertEqual(self.bot._progress_bar(0.5), "▓" * 5 + "░" * 5 + " 50%")
        self.assertEqual(self.bot._progress_bar(1), "▓" * 10 + " 100%")
        self.assertEqual(self.bot._progress_bar(2), "▓" * 10 + " 100%")
        self.assertEqual(self.bot._progress_bar(None), "░" * 10 + " 0%")
        self.assertEqual(self.bot._progress_bar("x"), "░" * 10 + " 0%")

    def test_error_clips_filter(self):
        data = {"clips": [{"id": "c1", "status": "done"}, {"id": "c2", "status": "error"},
                          {"id": "c3", "status": "rendering"}, "junk", {"id": "c4", "status": "error"}]}
        self.assertEqual([c["id"] for c in self.bot._error_clips(data)], ["c2", "c4"])
        self.assertEqual(self.bot._error_clips({}), [])
        self.assertEqual(self.bot._error_clips({"clips": None}), [])


def _fake_bot_source(version="9.9.9", extra=""):
    pad = "# padding line for size\n" * 400
    return f'"""fake bot"""\nimport discord\nBOT_VERSION = "{version}"\n{pad}{extra}\n'


@unittest.skipUnless(HAVE_DISCORD, "discord.py not installed (bot runs on its own host)")
class BotAutoUpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bot = _load_bot()

    def _setup(self, remote):
        """Point the bot at a temp bot.py; return (tmpdir, bot_path, fetch_calls, exec_calls)."""
        tmp = tempfile.TemporaryDirectory()
        target = Path(tmp.name) / "bot.py"
        target.write_text(_fake_bot_source("1.1.0"), encoding="utf-8")
        calls = {"fetch": [], "exec": []}

        async def fake_fetch(url):
            calls["fetch"].append(url)
            return remote if url == self.bot.UPDATE_URL else None

        def fake_execv(exe, args):
            calls["exec"].append((exe, args))
            raise OSError("test stop")   # _update_once catches this and returns True

        return tmp, target, calls, fake_fetch, fake_execv

    def _run_update(self, remote, env_extra=None):
        tmp, target, calls, fake_fetch, fake_execv = self._setup(remote)
        env = {k: v for k, v in (env_extra or {}).items()}
        with mock.patch.object(self.bot, "_BOT_PATH", target), \
             mock.patch.object(self.bot, "_fetch_text", fake_fetch), \
             mock.patch.object(self.bot.os, "execv", fake_execv), \
             mock.patch.dict(os.environ, env, clear=False):
            if "UC_BOT_LAST_EXEC" not in env:
                os.environ.pop("UC_BOT_LAST_EXEC", None)
            result = asyncio.run(self.bot._update_once())
        return tmp, target, calls, result

    def test_looks_like_bot_and_remote_version(self):
        self.assertTrue(self.bot._looks_like_bot(_fake_bot_source()))
        self.assertFalse(self.bot._looks_like_bot("hello"))
        self.assertFalse(self.bot._looks_like_bot(None))
        self.assertEqual(self.bot._remote_version(_fake_bot_source("2.3.4")), "2.3.4")
        self.assertEqual(self.bot._remote_version("nothing here"), "?")

    def test_sha_ignores_line_endings(self):
        self.assertEqual(self.bot._sha("a\r\nb"), self.bot._sha("a\nb"))
        self.assertNotEqual(self.bot._sha("a\nb"), self.bot._sha("a\nc"))

    def test_no_change_no_restart(self):
        tmp, target, calls, result = self._run_update(_fake_bot_source("1.1.0"))
        self.assertFalse(result)
        self.assertEqual(calls["exec"], [])
        self.assertEqual(list(Path(tmp.name).glob("bot.py.bak-*")), [])

    def test_update_writes_backs_up_and_restarts(self):
        remote = _fake_bot_source("9.9.9")
        tmp, target, calls, result = self._run_update(remote)
        self.assertTrue(result)
        self.assertEqual(target.read_text(encoding="utf-8"), remote)
        baks = list(Path(tmp.name).glob("bot.py.bak-*"))
        self.assertEqual(len(baks), 1)
        self.assertIn('BOT_VERSION = "1.1.0"', baks[0].read_text(encoding="utf-8"))
        self.assertEqual(len(calls["exec"]), 1)
        exe, args = calls["exec"][0]
        self.assertEqual(args[0], exe)
        self.assertEqual(args[1], str(target))

    def test_syntax_error_remote_is_refused(self):
        remote = _fake_bot_source("9.9.9", extra="def broken(:\n")
        tmp, target, calls, result = self._run_update(remote)
        self.assertFalse(result)
        self.assertIn('BOT_VERSION = "1.1.0"', target.read_text(encoding="utf-8"))
        self.assertEqual(calls["exec"], [])

    def test_junk_remote_is_refused(self):
        tmp, target, calls, result = self._run_update("not a bot at all")
        self.assertFalse(result)
        self.assertEqual(calls["exec"], [])

    def test_recent_restart_guard_blocks_loop(self):
        tmp, target, calls, result = self._run_update(
            _fake_bot_source("9.9.9"), env_extra={"UC_BOT_LAST_EXEC": str(time.time())})
        self.assertFalse(result)
        self.assertIn('BOT_VERSION = "1.1.0"', target.read_text(encoding="utf-8"))
        self.assertEqual(calls["exec"], [])

    def test_disabled_auto_update_never_fetches(self):
        fetched = []

        async def fake_fetch(url):
            fetched.append(url)
            return _fake_bot_source("9.9.9")

        with mock.patch.object(self.bot, "AUTO_UPDATE", False), \
             mock.patch.object(self.bot, "_fetch_text", fake_fetch):
            self.assertFalse(asyncio.run(self.bot._update_once()))
        self.assertEqual(fetched, [])


if __name__ == "__main__":
    unittest.main()
