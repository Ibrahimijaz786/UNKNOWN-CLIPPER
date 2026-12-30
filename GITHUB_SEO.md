# GitHub metadata and announcement drafts

## Suggested GitHub About description

Self-hosted AI clipper with live rolling buffers, auto-posting, Premiere/DaVinci exports, AI scoring, MCP and multi-key failover.

Character count: 129 (including spaces and punctuation). Keep the final description under GitHub's 160-character limit.

## GitHub homepage

https://unknownclipping.dpdns.org

## Latest feature update

- **Admin-only posting-app controls:** **Set up** and **Test** now live in **Admin → Connected apps**. Normal users see **Connect** and their connected accounts in **Settings → Connected apps**, with their own **Disconnect** action; server setup and test controls are not shown to them.
- **YouTube JSON and TXT cookies:** **Settings → YouTube cookies** accepts extractor JSON arrays or `{"cookies":[...]}` objects and Netscape `cookies.txt`. JSON is converted privately to the per-user Netscape file used by yt-dlp; TXT support remains, and saved cookies stay private and take precedence over the server-wide fallback.
- **PeakCut-style workflows:** Unknown Clipper also supports cut-aware XML exports for Premiere Pro/DaVinci Resolve (import the export into your editor), hands-free scheduled/automatic posting to connected YouTube, Instagram and TikTok accounts, and live rolling-buffer clipping.

## Recommended GitHub topics

```text
video-clipper, ai-shorts, self-hosted, yt-dlp, ffmpeg, twitch-clips, youtube-shorts, peakcut, roman-urdu, discord-bot, ai-video, video-editing, premiere-pro, davinci-resolve, mcp, mcp-server, docker, fastapi, sherpa-onnx, open-source
```

Add or remove topics to match the repository's actual feature set; do not add topics that imply a hosted service or a loudness-only fallback.

## Reddit announcement draft

**Suggested title:** Unknown Clipper: self-hosted AI clips from long streams, with captions and multi-key AI failover

**Body:**

I built Unknown Clipper, a free and open-source PeakCut fork for turning long YouTube, Twitch and Kick videos or live streams into captioned 9:16 clips.

It includes a multi-key AI provider vault with automatic failover, Roman Urdu/Roman Hindi caption support, Arabic speech recognition, an optional Discord bot, and a lean Dockerfile with Compose profiles for the app, bot and optional ClamAV sidecar.

Hosted AI providers need your own API key. Ollama, LM Studio and custom OpenAI-compatible endpoints can run without one. There is no loudness-only fallback: without a working AI provider, clips are not made.

Repository: https://github.com/Ibrahimijaz786/UNKNOWN-CLIPPER

ClamAV and Cloudflare WARP are optional and off by default. Please follow the subreddit's self-promotion rules before posting.

## AlternativeTo listing blurb

Unknown Clipper is a free, open-source, self-hosted alternative to hosted AI clipping tools. Paste a YouTube, Twitch or Kick link or upload a video to generate captioned vertical clips with AI-selected moments, hooks and metadata. It supports multiple AI keys and automatic provider failover, Roman Urdu and Roman Hindi captions, Arabic speech recognition, live-stream clipping and an optional Discord bot. Run it with Python/ffmpeg or Docker Compose. Hosted AI providers require your own API key; local Ollama, LM Studio and custom endpoints can be used without one. ClamAV and Cloudflare WARP are optional, not required.

## Manual publishing steps

1. The README now displays the real screenshots in `docs/assets/`; replace them only with genuine interface captures and keep private details and key hints out.
2. Paste the About description and topics into GitHub repository Settings → About after checking the character count, and set the homepage to `https://unknownclipping.dpdns.org`.
3. Review and post the Reddit and AlternativeTo drafts yourself; they have not been published.
