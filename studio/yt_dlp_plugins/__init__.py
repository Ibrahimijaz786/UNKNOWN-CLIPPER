"""yt-dlp plugins ported from ytdlnis (https://github.com/deniscerri/ytdlnis).

These are headless-portable postprocessors that yt-dlp can load via --plugin-dirs
or by importing directly. The Android-only loopback PoToken minting is NOT included
(ytdlnis's WebPoTokenServer requires an Android WebView); see media.py for what we
do instead on a headless VPS.
"""
