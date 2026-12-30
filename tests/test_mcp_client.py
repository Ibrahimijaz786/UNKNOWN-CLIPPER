"""Standard-library tests for the optional MCP REST client."""
import json
import unittest
from unittest import mock

from mcp_server.client import ClipperClient


class _Response:
    def __init__(self, body, headers=None):
        self.body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.body


class McpClientTests(unittest.TestCase):
    def test_status_sends_token_and_bearer_headers(self):
        response = _Response(json.dumps({"ok": True}))
        with mock.patch("mcp_server.client.urlopen", return_value=response) as opened:
            client = ClipperClient(base_url="https://clipper.example", api_token="secret")
            self.assertEqual(client.get_status(), {"ok": True})
        request = opened.call_args.args[0]
        self.assertEqual(request.full_url, "https://clipper.example/api/bot/mcp/status")
        self.assertEqual(request.get_header("X-api-token"), "secret")
        self.assertEqual(request.get_header("Authorization"), "Bearer secret")

    def test_srt_export_escapes_ids_and_reads_attachment_name(self):
        response = _Response("1\n00:00:00,000 --> 00:00:01,000\nhello\n", {
            "Content-Disposition": "attachment; filename*=UTF-8''Route%20test.srt",
        })
        with mock.patch("mcp_server.client.urlopen", return_value=response) as opened:
            client = ClipperClient(base_url="https://clipper.example", api_token="secret")
            result = client.export_clip_srt("job id", "clip/1")
        request = opened.call_args.args[0]
        self.assertEqual(request.full_url,
                         "https://clipper.example/api/bot/mcp/jobs/job%20id/clips/clip%2F1/srt")
        self.assertEqual(result, {"filename": "Route test.srt",
                                  "content": "1\n00:00:00,000 --> 00:00:01,000\nhello\n"})

    def test_authentication_is_required(self):
        with self.assertRaises(ValueError):
            ClipperClient(base_url="https://clipper.example")


if __name__ == "__main__":
    unittest.main()
