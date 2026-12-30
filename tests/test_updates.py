"""Regression tests for the background Update now worker."""
import json
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from contextlib import ExitStack, contextmanager
from unittest import mock

from studio import config, updates


class ImmediateThread:
    """Run a queued worker inline so these tests never leave a thread behind."""

    def __init__(self, target, daemon=False):
        self.target = target
        self.daemon = daemon

    def start(self):
        self.target()


@contextmanager
def worker_patches(lock, can_install, download, immediate=True):
    with ExitStack() as stack:
        patches = [
            mock.patch.object(updates, "_inst", {"doing": "", "error": "", "failed": "", "restart": False}),
            mock.patch.object(updates, "_inst_lock", lock),
            mock.patch.object(updates, "_idle", return_value=True),
            mock.patch.object(updates, "can_install", return_value=can_install),
            mock.patch.object(updates, "_download", return_value=download),
            mock.patch.object(updates, "_restart", return_value=None),
            mock.patch.object(updates.time, "sleep", return_value=None),
        ]
        if immediate:
            patches.append(mock.patch.object(updates.threading, "Thread", ImmediateThread))
        for patch in patches:
            stack.enter_context(patch)
        yield


class UpdateWorkerTests(unittest.TestCase):
    def test_success_clears_progress_and_releases_lock(self):
        lock = threading.Lock()
        with worker_patches(lock, (True, ""), False):
            self.assertTrue(updates.install_soon())
            self.assertEqual(updates._inst["doing"], "")
            self.assertEqual(updates._inst["error"], "")
            self.assertFalse(lock.locked())

    def test_refusal_is_visible_and_does_not_stick(self):
        lock = threading.Lock()
        with worker_patches(lock, (False, "Tracked files were changed"), False):
            self.assertTrue(updates.install_soon())
            self.assertEqual(updates._inst["doing"], "")
            self.assertEqual(updates._inst["error"], "Tracked files were changed")
            self.assertFalse(updates._inst["restart"])
            self.assertFalse(lock.locked())

    def test_busy_lock_does_not_create_a_stuck_worker(self):
        lock = threading.Lock()
        lock.acquire()
        try:
            with worker_patches(lock, (True, ""), False):
                self.assertFalse(updates.install_soon())
                self.assertEqual(updates._inst["doing"], "")
                self.assertEqual(updates._inst["error"], "")
        finally:
            lock.release()

    def test_restart_state_is_reported_when_reloader_returns(self):
        lock = threading.Lock()
        with worker_patches(lock, (True, ""), True):
            self.assertTrue(updates.install())
            self.assertEqual(updates._inst["doing"], "")
            self.assertTrue(updates._inst["restart"])
            self.assertFalse(lock.locked())

    def test_concurrent_requests_start_only_one_worker(self):
        lock = threading.Lock()
        entered = threading.Event()
        finish = threading.Event()
        calls = []

        def download():
            calls.append(1)
            entered.set()
            finish.wait(5)
            return False

        with worker_patches(lock, (True, ""), False, immediate=False), mock.patch.object(updates, "_download", side_effect=download):
            self.assertTrue(updates.install_soon())
            self.assertTrue(entered.wait(3))
            self.assertFalse(updates.install_soon())
            finish.set()
            deadline = time.monotonic() + 5
            while (updates._inst["doing"] or lock.locked()) and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(updates._inst["doing"], "")
            self.assertEqual(updates._inst["error"], "")
            self.assertFalse(lock.locked())
            self.assertEqual(calls, [1])



# ---------------------------------------------------------- hand-made changes survive an update

def _run_git(cwd, *args):
    r = subprocess.run(["git", "-c", "user.name=Tests", "-c", "user.email=tests@example.invalid", *args],
                       cwd=cwd, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {r.stderr}")
    return r.stdout.strip()


class PreserveLocalTests(unittest.TestCase):
    """A copy changed by hand can update from the page: the changes are backed up and put back, never thrown away."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="uc-update-test-")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.origin = root / "origin.git"
        self.work = root / "work"
        _run_git(root, "init", "--bare", "-b", "main", str(self.origin))
        _run_git(root, "clone", str(self.origin), str(self.work))
        (self.work / "a.txt").write_text("a1\n", encoding="utf-8")
        (self.work / "b.txt").write_text("b1\n", encoding="utf-8")
        (self.work / "requirements.txt").write_text("httpx\n", encoding="utf-8")
        (self.work / ".gitignore").write_text("backups/\n", encoding="utf-8")   # as in the real repository
        _run_git(self.work, "add", "-A")
        _run_git(self.work, "commit", "-m", "v1")
        _run_git(self.work, "push", "origin", "main")
        self.v1 = _run_git(self.work, "rev-parse", "HEAD")
        self.patches = [
            mock.patch.object(config, "ROOT", self.work),
            mock.patch.object(updates, "RUNNING", self.v1),
            mock.patch.object(updates, "_starts_ok", return_value=None),
            mock.patch.object(updates, "_inst", {"doing": "", "error": "", "failed": "", "restart": False, "note": "", "uptodate": False}),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def _upstream(self, fname, text):
        """Advance origin by one commit changing one file, then put this copy back on v1 (like a deployed server)."""
        (self.work / fname).write_text(text, encoding="utf-8")
        _run_git(self.work, "add", "-A")
        _run_git(self.work, "commit", "-m", "v2")
        _run_git(self.work, "push", "origin", "main")
        _run_git(self.work, "reset", "--hard", self.v1)

    def _preserved(self):
        return _run_git(self.work, "branch", "--list", "preserved/*")

    def test_changed_files_are_preserved_and_put_back(self):
        self._upstream("a.txt", "a2\n")
        (self.work / "b.txt").write_text("b-local\n", encoding="utf-8")   # changed by hand
        if not Path("/.dockerenv").exists():                               # Docker copies update from outside
            self.assertTrue(updates.can_install()[0])
        self.assertTrue(updates._download())
        self.assertEqual((self.work / "a.txt").read_text(encoding="utf-8"), "a2\n")        # new version in
        self.assertEqual((self.work / "b.txt").read_text(encoding="utf-8"), "b-local\n")    # hand-made change back
        self.assertIn("preserved/", self._preserved())
        backups = list((self.work / "backups").glob("*_preupdate"))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "b.txt").read_text(encoding="utf-8"), "b-local\n")   # and in the backup folder
        self.assertEqual(_run_git(self.work, "status", "--porcelain"), "")                  # tree clean afterwards

    def test_conflicting_change_is_kept_safe_and_new_version_stands(self):
        self._upstream("a.txt", "a-upstream\n")
        (self.work / "a.txt").write_text("a-local\n", encoding="utf-8")    # the same line, changed by hand
        self.assertTrue(updates._download())
        self.assertEqual((self.work / "a.txt").read_text(encoding="utf-8"), "a-upstream\n")  # new version, no conflict markers
        self.assertIn("preserved/", self._preserved())                                       # the change is not lost
        self.assertIn("saved", updates._inst["note"])
        self.assertEqual(_run_git(self.work, "status", "--porcelain"), "")

    def _upstream_adds(self, fname, text):
        """Advance origin by one commit adding a new file, then put this copy back on v1."""
        (self.work / fname).write_text(text, encoding="utf-8")
        _run_git(self.work, "add", "-A")
        _run_git(self.work, "commit", "-m", "v2")
        _run_git(self.work, "push", "origin", "main")
        _run_git(self.work, "reset", "--hard", self.v1)

    def test_untracked_file_upstream_also_adds_does_not_block_the_pull(self):
        self._upstream_adds("c.txt", "c-upstream\n")
        (self.work / "c.txt").write_text("c-local\n", encoding="utf-8")    # same path, made by hand, never committed
        self.assertTrue(updates._download())
        self.assertEqual((self.work / "c.txt").read_text(encoding="utf-8"), "c-upstream\n")   # the new version's file
        kept = list((self.work / "backups").glob("*_preupdate/untracked/c.txt"))
        self.assertEqual(len(kept), 1)                                                            # hand-made one kept safe
        self.assertEqual(kept[0].read_text(encoding="utf-8"), "c-local\n")

    def test_untracked_file_identical_to_upstream_just_updates(self):
        self._upstream_adds("c.txt", "c-same\n")
        (self.work / "c.txt").write_text("c-same\n", encoding="utf-8")      # identical to what upstream adds
        self.assertTrue(updates._download())
        self.assertEqual((self.work / "c.txt").read_text(encoding="utf-8"), "c-same\n")
        self.assertEqual(_run_git(self.work, "status", "--porcelain"), "")

    def test_second_update_after_changes_were_merged_back(self):
        """Keeping hand-made changes leaves this copy ahead of upstream (a merge commit): the next update must
        still work, merging the new upstream in instead of refusing to fast-forward."""
        self._upstream("a.txt", "a2\n")
        (self.work / "b.txt").write_text("b-local\n", encoding="utf-8")
        self.assertTrue(updates._download())
        merged_head = _run_git(self.work, "rev-parse", "HEAD")
        (self.work / "a.txt").write_text("a3\n", encoding="utf-8")          # upstream moves on again
        _run_git(self.work, "add", "-A")
        _run_git(self.work, "commit", "-m", "v3")
        _run_git(self.work, "push", "origin", "main")
        _run_git(self.work, "reset", "--hard", merged_head)                  # this copy stays where it was
        (self.work / "b.txt").write_text("b-local-2\n", encoding="utf-8")   # and is changed by hand again
        self.assertTrue(updates._download())
        self.assertEqual((self.work / "a.txt").read_text(encoding="utf-8"), "a3\n")
        self.assertEqual((self.work / "b.txt").read_text(encoding="utf-8"), "b-local-2\n")
        self.assertEqual(_run_git(self.work, "status", "--porcelain"), "")
        self.assertEqual(updates._inst["upstream"], _run_git(self.work, "rev-parse", "origin/main"))   # remembered for the check, even though HEAD kept the hand-made change

    def test_identical_changes_leave_head_on_upstream(self):
        """Hand-made changes that match the new version exactly must not leave a phantom update behind:
        this copy stays on the upstream commit itself."""
        self._upstream("b.txt", "b2\n")
        (self.work / "b.txt").write_text("b2\n", encoding="utf-8")   # the very same change, made by hand
        self.assertTrue(updates._download())
        self.assertEqual(_run_git(self.work, "rev-parse", "HEAD"), _run_git(self.work, "rev-parse", "origin/main"))
        self.assertIn("preserved/", self._preserved())              # still kept safe, just not left diverged

    def test_clean_copy_updates_as_before(self):
        self._upstream("a.txt", "a2\n")
        self.assertTrue(updates._download())
        self.assertEqual((self.work / "a.txt").read_text(encoding="utf-8"), "a2\n")
        self.assertEqual(self._preserved(), "")


class OutcomeNoteTests(unittest.TestCase):
    """After an update restarts the server, the outcome (e.g. where hand-made changes were backed up) is
    remembered in a file, because the new process has fresh memory."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="uc-outcome-test-")
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        self.patches = [
            mock.patch.object(config, "DATA_DIR", self.data),
            mock.patch.object(updates, "RUNNING", "abc1234"),
            mock.patch.object(updates, "_inst", {"doing": "", "error": "", "failed": "", "restart": False, "note": "", "uptodate": False}),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_saved_outcome_is_shown_by_a_fresh_process(self):
        updates._inst["note"] = "Backed up to backups/x_preupdate."
        with mock.patch.object(updates, "_git", return_value="abc1234"):
            updates._save_outcome()
        updates._inst["note"] = ""      # a fresh process after the restart
        self.assertEqual(updates.state()["note"], "Backed up to backups/x_preupdate.")

    def test_outcome_from_another_version_is_not_shown(self):
        (self.data / "update_outcome.json").write_text(
            json.dumps({"note": "old", "version": "zzz9999", "at": time.time()}), encoding="utf-8")
        self.assertEqual(updates.state()["note"], "")

    def test_clearing_removes_the_saved_outcome(self):
        with mock.patch.object(updates, "_git", return_value="abc1234"):
            updates._save_outcome()
        updates._clear_outcome()
        self.assertEqual(updates.state()["note"], "")


class LastUpstreamCheckTests(unittest.TestCase):
    """A copy that kept hand-made changes on top of the newest version is up to date, not 'update available'
    forever (its HEAD is a local commit GitHub has never seen, so the compare API cannot judge it)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="uc-lastupstream-test-")
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        self.patches = [
            mock.patch.object(config, "DATA_DIR", self.data),
            mock.patch.object(updates, "ON", True),
            mock.patch.object(updates, "RUNNING", "localmerge0"),
            mock.patch.object(updates, "newest", return_value="topsha2"),
            mock.patch.object(updates, "_what_changed", return_value=None),
            mock.patch.object(updates, "_state", {"checked": 0.0, "result": None, "seen": "", "notes": None}),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_remembered_upstream_means_up_to_date(self):
        (self.data / "update_outcome.json").write_text(json.dumps({"upstream": "topsha2"}), encoding="utf-8")
        self.assertIsNone(updates.check(force=True))

    def test_without_a_remembered_upstream_it_reports_what_it_can(self):
        found = updates.check(force=True)
        self.assertIsNotNone(found)
        self.assertIsNone(found["behind"])      # GitHub cannot compare against a local-only commit

class CheckHonestyTests(unittest.TestCase):
    """The Updates page must not claim 'up to date' on no evidence: when GitHub cannot be asked, state() says so,
    and when GitHub was asked, the page can show the latest commit it saw."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="uc-checkhonesty-test-")
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        self.here = "a" * 40
        self.patches = [
            mock.patch.object(config, "DATA_DIR", self.data),
            mock.patch.object(updates, "ON", True),
            mock.patch.object(updates, "RUNNING", self.here),
            mock.patch.object(updates, "current", return_value=self.here),
            mock.patch.object(updates, "_state", {"checked": 0.0, "result": None, "seen": "", "notes": None}),
            mock.patch.object(updates, "_inst", {"doing": "", "error": "", "failed": "", "restart": False, "note": "", "uptodate": False}),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_unreachable_github_is_reported_not_up_to_date(self):
        with mock.patch.object(updates, "newest", return_value=""):
            self.assertIsNone(updates.check(force=True))
        st = updates.state()
        self.assertTrue(st["tried"])
        self.assertFalse(st["reachable"])
        self.assertEqual(st["latest_known"], "")

    def test_failed_request_is_reported(self):
        with mock.patch.object(updates, "newest", side_effect=RuntimeError("offline")):
            self.assertIsNone(updates.check(force=True))
        st = updates.state()
        self.assertTrue(st["tried"])
        self.assertFalse(st["reachable"])

    def test_asked_and_equal_shows_the_latest_commit_seen(self):
        with mock.patch.object(updates, "newest", return_value=self.here):
            self.assertIsNone(updates.check(force=True))
        st = updates.state()
        self.assertTrue(st["reachable"])
        self.assertEqual(st["latest_known"], self.here[:7])


if __name__ == "__main__":
    unittest.main()
