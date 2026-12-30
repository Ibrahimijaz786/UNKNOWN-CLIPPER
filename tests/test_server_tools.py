"""Regression tests for the admin-managed WARP and ClamAV controls."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("UNKNOWN_CLIPPER_DATA", tempfile.mkdtemp(prefix="uc-tools-test-"))
os.environ.setdefault("UNKNOWN_CLIPPER_ACCOUNTS", "1")
os.environ.setdefault("UNKNOWN_CLIPPER_VERIFY_EMAIL", "0")

from fastapi import HTTPException
from studio import server, server_tools


class ServerToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="uc-tools-state-")
        self.state_patch = mock.patch.object(server_tools, "_state_file", return_value=Path(self.tmp.name) / "tools.json")
        self.state_patch.start()

    def tearDown(self):
        self.state_patch.stop()
        self.tmp.cleanup()

    def test_enabled_state_is_saved_per_deployment(self):
        self.assertTrue(server_tools.warp_enabled())
        server_tools._write_enabled("warp", False)
        server_tools._write_enabled("clamav", False)
        self.assertFalse(server_tools.warp_enabled())
        self.assertFalse(server_tools.clam_enabled())
        server_tools._write_enabled("warp", True)
        self.assertTrue(server_tools.warp_enabled())
        self.assertFalse(server_tools.clam_enabled())

    def test_status_does_not_return_warp_account_details(self):
        with mock.patch.object(server_tools.ensure_tools, "warp_present", return_value=True), \
             mock.patch.object(server_tools, "_warp_info", return_value={"registered": True, "connected": True, "service": "active"}), \
             mock.patch.object(server_tools, "_warp_version", return_value="2026.1"), \
             mock.patch.object(server_tools.ensure_tools, "clam_exe", return_value=None):
            result = server_tools.status()
        self.assertTrue(result["tools"]["warp"]["active"])
        self.assertFalse(result["tools"]["clamav"]["installed"])
        self.assertNotIn("license", json.dumps(result).lower())
        self.assertNotIn("account id", json.dumps(result).lower())

    def test_remove_requires_explicit_confirmation(self):
        with mock.patch.object(server_tools, "_write_enabled") as write:
            with self.assertRaises(server_tools.ToolError) as caught:
                server_tools.perform_action("warp", "remove", confirm=False)
        self.assertEqual(caught.exception.status, 400)
        write.assert_not_called()

    def test_warp_off_disables_app_use_before_stopping_service(self):
        with mock.patch.object(server_tools, "_write_enabled") as write, \
             mock.patch.object(server_tools, "_warp_off") as off:
            server_tools._set_enabled("warp", False)
        write.assert_called_once_with("warp", False)
        off.assert_called_once_with()

    def test_turning_on_requires_an_installed_tool(self):
        with mock.patch.object(server_tools.ensure_tools, "warp_present", return_value=False):
            with self.assertRaises(server_tools.ToolError) as caught:
                server_tools._set_enabled("warp", True)
        self.assertEqual(caught.exception.status, 400)

    def test_failed_warp_on_rolls_back_saved_state(self):
        with mock.patch.object(server_tools.ensure_tools, "warp_present", return_value=True), \
             mock.patch.object(server_tools, "_warp_on", side_effect=server_tools.ToolError(500, "not ready")), \
             mock.patch.object(server_tools, "_warp_off") as off:
            with self.assertRaises(server_tools.ToolError):
                server_tools._set_enabled("warp", True)
        self.assertFalse(server_tools.warp_enabled())
        off.assert_called_once_with()

    def test_admin_tool_routes_reject_non_admins(self):
        request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(is_admin=False, disabled=False)))
        with self.assertRaises(HTTPException) as caught:
            server.admin_server_tools(request)
        self.assertEqual(caught.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
