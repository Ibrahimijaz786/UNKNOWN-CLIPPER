"""Discord bot (bot/bot.py) pure helpers: the health-alert state machine, report
keys/dedupe memory, and display helpers. Skipped when discord.py is not installed
(the bot runs on its own host from bot/requirements.txt)."""
import importlib.util
import os
import unittest
from pathlib import Path

try:
    import discord  # noqa: F401

    HAVE_DISCORD = True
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


if __name__ == "__main__":
    unittest.main()
