"""Regression tests for the background Update now worker."""
import threading
import time
import unittest
from contextlib import ExitStack, contextmanager
from unittest import mock

from studio import updates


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


if __name__ == "__main__":
    unittest.main()
