# Unknown Clipper

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-blue.svg)]()
[![ffmpeg](https://img.shields.io/badge/ffmpeg-required-green.svg)]()

**AI clipping studio** — turn long videos and live streams into ready-to-post Shorts, Reels and TikToks.

Unknown Clipper watches/listen to a video, finds the moments most likely to stop a scroll, cuts them on exact
sentence boundaries, burns in styled captions, and can schedule them to your own YouTube, Instagram and TikTok
accounts.

## About this project

Unknown Clipper is made from the open-source **[PeakCut](https://github.com/haziqahmedqasmi/peakcut)** repository
(by [Haziq Qasmi](https://github.com/haziqahmedqasmi)), released under the MIT License. It has been reworked,
renamed and improved into a better, faster version of PeakCut — the **Unknown Clipper** you see here — with a
better clipper, many more caption styles, a multi-provider AI system with automatic failover, and a Discord bot.
Thank you to the PeakCut project and its contributors for the foundation this is built on.

This repository: <https://github.com/Ibrahimijaz786/UNKNOWN-CLIPPER>

## What's better in Unknown Clipper

- **Better clipper (three passes, kept honest)** — score windows → cut each window like an editor → an independent
  verify judge. The editor's score is the clip's score; the judge's score feeds the keep-bars and the ⭐ Recommended
  flag. Sentence-exact cuts, highlights that must actually be spoken, and near-duplicate suppression. Scoring and
  verification run in parallel batches, so very long videos (even 20+ hour streams) finish far faster than a
  one-part-at-a-time run.
- **Modes for every job** — Balanced (default), More (harvest everything decent) and Bangers / Max 70+ (only clips
  scoring 70 and up), with your own length and score settings on top.
- **Download rescue with WARP** — routes are tried in turn (direct, app clients, then a Cloudflare WARP tunnel) and the route that worked last time goes first; if YouTube blocks this server, downloads rescue themselves through WARP instead of failing. YouTube's own transcript is used when available instead of re-transcribing long videos.
- **10 AutoClip-inspired caption styles** — Spotlight Gold, Acid Pop, Pulse Clash, Porcelain Pill, Highlighter,
  Depth Titan, Ink Loop, Cyber Halo, Cover Issue and Cinema 24 — plus the classic styles, blur/zoom/crop/gameplay/
  podcast layouts and hook-text presets.
- **Multi-provider AI, with automatic failover** — save several API keys and providers (Gemini, OpenAI, Grok,
  Groq, OpenRouter, Claude, NVIDIA, Token Harbor, local Ollama, or any OpenAI-compatible service) without ever
  losing the keys saved for other providers. If the active provider stops answering, Unknown Clipper automatically
  switches to the next working one — no human input needed. Model lists only show models **proven usable with your
  key**: every model is tested once when a key is first added, and that proven list is saved and reused. The AI
  page shows per-provider status lights and re-checks them every 30 minutes, switching the primary when needed.
- **Posting and Auto Schedule** — connect your own YouTube, Instagram and TikTok accounts, schedule clips, or turn
  on Auto Schedule and let the AI pick the best posting times (up to 3 times a day, in your audience's time zone).
- **Live streams** — record Twitch, Kick and YouTube streams and clip them while (or after) they run. Replays work
  too, from a link or your own video files.
- **Discord bot — UNKNOWN CLIPPER** (`bot/`) — tells you in Discord whether the website is up, how many users are
  on it, and what is running; users can link their Discord account to their website account (`/link`) and start
  jobs from Discord (`/addjob`), check `/status` and `/myjobs`, see `/errors`, and get automatic alerts in an
  admin channel when a job errors or the site goes down/up.
- **Secured backend & malware-checked uploads** — salted scrypt password hashes, hashed sessions, HttpOnly/Secure cookies, strict security headers and request size caps; every upload must prove it is a real video (disguised programs/archives refused by their first bytes, container must match the name, a real video stream required) and is ClamAV-scanned where ClamAV is installed, with harmful files refused and deleted.
- **Renamed end to end** — the whole app, code and settings now use the Unknown Clipper name and the
  `UNKNOWN_CLIPPER_` environment prefix.

> **Switched off in this repo:** the Growth Policy daily-learning job is **off by default**
> (`GROWTH_AUTO=0` in `.env.example` — set it to `1` to enable it), and the Manage (social media stats) page is
> **disabled** (no menu entry; `/api/manage/social` answers 404). Everything else works as described above.

## Quick start

Requirements: **Python 3.12+**, **ffmpeg** on your PATH.

```bash
git clone https://github.com/Ibrahimijaz786/UNKNOWN-CLIPPER.git
cd UNKNOWN-CLIPPER
pip install -r requirements.txt
cp .env.example .env      # fill in your own values — never commit a filled .env
python -m studio.server   # run from the repo root
```

Then open <http://localhost:8765>. The first start downloads the speech model by itself (about 480 MB, once).
Add an AI key on the AI page (bottom of the sidebar) — you choose the provider and model, and only models that
work with your key are offered.

Notes:

- Runtime data (users, jobs, clips, settings, AI keys) lives in `./data/` — created on first run and git-ignored.
  **Never commit it**, your `.env`, cookies or keys.
- Age-restricted YouTube videos need a signed-in cookies file: export `cookies.txt` from your browser and point
  `UNKNOWN_CLIPPER_YT_COOKIES` at it (see `.env.example`).
- All settings use the `UNKNOWN_CLIPPER_` env prefix (see `.env.example`) — when upgrading an older deployment,
  rename its variables to the new prefix first.
- The Discord bot has its own setup guide in [`bot/README.md`](bot/README.md)
  (`UNKNOWN_CLIPPER_BOT_TOKEN` / `UNKNOWN_CLIPPER_URL`).

## Project layout

- `studio/` — the application (FastAPI server, clipper, renderer, scheduler, AI vault, live capture…)
- `web/` — the web UI (single-page app + landing/auth/admin pages)
- `bot/` — the UNKNOWN CLIPPER Discord bot (separate small deploy)

## License

Released under the **MIT License** — see [`LICENSE`](LICENSE) for the full text.

Unknown Clipper is based on the open-source [PeakCut](https://github.com/haziqahmedqasmi/peakcut) project by
Haziq Qasmi and contributors, also under the MIT License (`Copyright (c) 2026 PeakCut contributors`). The original
copyright notice is kept in `LICENSE`, as the MIT License requires. Thank you, PeakCut team, for building and
sharing the base this improved version stands on. ❤️
