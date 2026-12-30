"""WARP must be an explicit, short-lived operation scope, not a hidden fallback."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from studio import accounts, media


PROXY = "socks5://127.0.0.1:40000"
URL = "https://www.youtube.com/watch?v=test"


class WarpTests(unittest.TestCase):
    def setUp(self):
        self.old = {k: getattr(media, k) for k in
                    ("_WARP_COUNT", "_WARP_PROXY", "_WARP_OWNED", "_WARP_GENERATION")}
        media._WARP_COUNT, media._WARP_PROXY, media._WARP_OWNED, media._WARP_GENERATION = 0, None, False, 0
        self.owned = True
        self.patches = [
            mock.patch.object(media, "_warp_usable", return_value=True),
            mock.patch.object(media, "_warp_alive", return_value=True),
            mock.patch.object(media, "_warp_connect", side_effect=self.connect),
            mock.patch.object(media, "_warp_cli", return_value=(0, "")),
        ]
        self.mocks = [patch.start() for patch in self.patches]
        self.connect_mock = self.mocks[2]
        self.cli_mock = self.mocks[3]

    def connect(self):
        media._WARP_OWNED = self.owned
        return PROXY

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        for key, value in self.old.items():
            setattr(media, key, value)

    def test_nested_leases_disconnect_only_after_the_last_one(self):
        with media.warp_session() as first:
            self.assertEqual(first, PROXY)
            with media.warp_session() as second:
                self.assertEqual(second, PROXY)
            self.cli_mock.assert_not_called()
        self.cli_mock.assert_called_once_with("disconnect", timeout=30)
        self.assertEqual(media._WARP_COUNT, 0)

    def test_unavailable_warp_falls_back_without_disconnecting(self):
        self.connect_mock.side_effect = RuntimeError("not connected")
        with media.warp_session() as proxy:
            self.assertIsNone(proxy)
        self.cli_mock.assert_not_called()

    def test_externally_owned_tunnel_is_left_connected(self):
        self.owned = False
        with media.warp_session() as proxy:
            self.assertEqual(proxy, PROXY)
        self.cli_mock.assert_not_called()

    def test_metadata_is_direct_even_for_a_warp_job(self):
        with mock.patch.object(media, "_yt", return_value={"title": "x", "duration": 1}) as yt, \
             mock.patch.object(media, "warp_session") as session:
            media.info(URL, warp=True)
        yt.assert_called_once()
        session.assert_not_called()

    def test_direct_refusal_does_not_start_a_hidden_warp_fallback(self):
        with mock.patch.object(media, "_load_yt_bypass_config"), \
             mock.patch.object(media, "is_youtube", return_value=True), \
             mock.patch.object(media, "youtube_paused", return_value=False), \
             mock.patch.object(media, "_routes", return_value=["direct"]), \
             mock.patch.object(media, "_yt_routes", side_effect=media.YouTubeBlocked("blocked")):
            with self.assertRaises(media.YouTubeBlocked):
                media._yt(URL, lambda x: x)
        self.connect_mock.assert_not_called()

    def test_explicit_proxy_selects_warp_routes(self):
        with mock.patch.object(media, "_load_yt_bypass_config"), \
             mock.patch.object(media, "is_youtube", return_value=True), \
             mock.patch.object(media, "_warp_routes", return_value=["warp"]), \
             mock.patch.object(media, "_routes", return_value=["direct"]), \
             mock.patch.object(media, "_yt_routes", return_value="ok") as routes:
            self.assertEqual(media._yt(URL, lambda x: x, proxy=PROXY), "ok")
        self.assertEqual(routes.call_args.args[1], ["warp", "direct"])

    def test_youtube_status_and_views_ignore_legacy_proxy_argument(self):
        response = mock.Mock(status_code=200)
        response.json.return_value = {"items": []}
        acc = {"id": "acc"}
        with mock.patch.object(accounts, "_yt_token", return_value="token") as token, \
             mock.patch.object(accounts.httpx, "get", return_value=response) as get:
            accounts.youtube_states(acc, ["video"], proxy=PROXY)
            accounts.youtube_views(acc, ["video"], proxy=PROXY)
        self.assertEqual(token.call_args_list, [mock.call(acc), mock.call(acc)])
        for call in get.call_args_list:
            self.assertNotIn("proxy", call.kwargs)

    def test_youtube_upload_uses_the_explicit_proxy_for_both_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "clip.mp4"
            path.write_bytes(b"video")
            start = mock.Mock(status_code=200, headers={"Location": "https://upload.example"})
            done = mock.Mock(status_code=200)
            done.json.return_value = {"id": "video-id"}
            with mock.patch.object(accounts, "_yt_token", return_value="token") as token, \
                 mock.patch.object(accounts.httpx, "post", return_value=start) as post, \
                 mock.patch.object(accounts.httpx, "put", return_value=done) as put:
                accounts.youtube_upload({}, path, "title", "description", [], "private", proxy=PROXY)
        token.assert_called_once_with({}, proxy=PROXY)
        self.assertEqual(post.call_args.kwargs["proxy"], PROXY)
        self.assertEqual(put.call_args.kwargs["proxy"], PROXY)


if __name__ == "__main__":
    unittest.main()
