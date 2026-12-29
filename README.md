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
better clipper, Max 70+ mode, WARP download rescue, many more caption styles, multi-provider AI with automatic
failover, a Discord bot, a secured backend with malware-checked uploads, and one-click updates.
Thank you to the PeakCut project and its contributors for the foundation this is built on.

This repository: <https://github.com/Ibrahimijaz786/UNKNOWN-CLIPPER>

## What's in Unknown Clipper 1.0

**Version 1.0** is a reworked, secured and much bigger version of PeakCut. It comes with all of this:

- **Better clipper and clipping logic (three passes, kept honest)** — score windows → cut each window like an editor → an independent verify judge. The editor's score is the clip's score; the judge's score feeds the keep-bars and the ⭐ Recommended flag. Sentence-exact cuts, highlights that must actually be spoken, and near-duplicate suppression. Scoring and verification run in parallel batches, so very long videos (even 20+ hour streams) finish far faster than a one-part-at-a-time run.
- **Modes for every job, including Max 70+** — Balanced (default), More (harvest everything decent) and Bangers / Max 70+ (only clips scoring 70 and up), with your own length and score settings on top. Every clip shows its score.
- **Better downloading process, with WARP download rescue** — downloads try each route in turn (direct, app player clients with minted PO tokens, then a Cloudflare WARP tunnel), the route that worked last time goes first, and a route YouTube refuses is paused instead of failing the job. If YouTube blocks or slows this server, the download rescues itself through WARP automatically; WARP can also be switched on per job. YouTube's own transcript is used when available instead of re-transcribing long videos.
- **Server tools download themselves: ClamAV 1.5.5 + Cloudflare WARP** — on a Linux server, the first start downloads ClamAV 1.5.5 (virus scanning for uploads; the distro's version where 1.5.5 is not offered) and Cloudflare WARP in the background, downloads ClamAV's signatures once and leaves no ClamAV daemon running — the standalone scanner runs only when someone uploads a file, then closes (admin uploads skip that step; the built-in video checks still apply to everyone). It needs root or passwordless sudo, apt and network, and repeats whenever a tool is missing. Set `UNKNOWN_CLIPPER_AUTO_INSTALL_TOOLS=0` to opt out, or run `sudo bash install-tools.sh` by hand. Windows/macOS skip this — install ClamAV/WARP manually there if you want them.
- **10 AutoClip-inspired caption styles, plus languages** — Spotlight Gold, Acid Pop, Pulse Clash, Porcelain Pill, Highlighter, Depth Titan, Ink Loop, Cyber Halo, Cover Issue and Cinema 24 — plus the classic styles, blur/zoom/crop/gameplay/podcast layouts and hook-text presets. Spoken language and caption language are picked per video or streamer, including Hinglish (Roman Urdu/Hindi), Urdu, Hindi, Spanish and more.
- **Many AI providers at once, with automatic failover** — save several API keys and providers (Gemini, OpenAI, Grok, Groq, OpenRouter, Claude, NVIDIA, Token Harbor, DeepSeek, Mistral, Together, Kimi, Qwen, local Ollama, or any OpenAI-compatible service) without ever losing the keys saved for other providers. If the active provider stops answering, Unknown Clipper automatically switches to the next working one — no human input needed. Model lists only show models **proven usable with your key**: every model is tested once when a key is first added, and that proven list is saved and reused. The AI page shows per-provider status lights and re-checks them every 30 minutes, switching the primary when needed.
- **Posting, Auto Schedule and target-audience times** — connect your own YouTube, Instagram and TikTok accounts and schedule clips, or turn on Auto Schedule and let the AI pick the three best posting times a day (up to 3 posts a day) in your **target audience's time zone** (US Eastern, Central, Mountain, Pacific, Alaska or Hawaii), so clips land in their morning, afternoon and evening.
- **Live streams** — record Twitch, Kick and YouTube streams and clip them while (or after) they run. Replays work too, from a link or your own video files.
- **Discord bot — UNKNOWN CLIPPER** (`bot/`) — tells you in Discord whether the website is up, how many users are on it, and what is running; users can link their Discord account to their website account (`/link`) and start jobs from Discord (`/addjob`), check `/status` and `/myjobs`, see `/errors`, and get automatic alerts in an admin channel when a job errors or the site goes down/up.
- **One-click updates, in Settings → Updates** — Unknown Clipper looks for a new version on GitHub every minute and shows the release version (**1.0**) there. Press **Update now** on the notice, or switch on automatic updates and a new version installs itself while nothing is recording or being made, then restarts. Settings, keys, videos and clips are kept. The "What's new" pop-up on open (16 feature cards, scrollable) and its full page in Settings tell you what each release brings.
- **Admin panel & Reports** — admins get an overview (sign-ups, videos, AI calls and tokens), every account's usage, user Feedback, and a **Reports** tab listing every clip that failed to render, why it failed and what to try next — plus a permanent activity log.
- **Secured backend** — passwords are kept only as salted scrypt hashes and login sessions only as hashes, never in plain text. Session cookies are HttpOnly, SameSite and Secure on HTTPS; pages send strict security headers (CSP with script hashes, clickjacking/sniffing/HSTS protection); requests are size-capped (uploads have their own larger cap) and AI endpoints are throttled; the admin panel and the AI key settings are admin-only; and error messages shown to users have server file paths stripped out.
- **Malware protection on uploads** — every uploaded video, the admin's included, must prove it really is a video before any clipping starts, on both the single-file and the in-pieces upload: programs and archives disguised as videos are refused by their first bytes, the container inside must match the file name, a real video stream must be found by ffprobe, and other people's files are virus-scanned with ClamAV 1.5.5 (downloaded automatically on Linux servers, above; it runs only for that upload and then closes, and the admin's own uploads skip that step). Harmful files are refused and deleted.
- **Renamed end to end** — the whole app, code and settings use the Unknown Clipper name and the `UNKNOWN_CLIPPER_` environment prefix.

> **Switched off in this repo:** the Growth Policy daily-learning job is **off by default**
> (`GROWTH_AUTO=0` in `.env.example` — set it to `1` to enable it), and the Manage (social media stats) page is
> **disabled** (no menu entry; `/api/manage/social` answers 404). Everything else works as described above.

## Quick start

Requirements: **Python 3.12+**, **ffmpeg** on your PATH. On a Linux server, ClamAV 1.5.5 and Cloudflare WARP are downloaded by the server itself on the first start (see above).

```bash
git clone https://github.com/Ibrahimijaz786/UNKNOWN-CLIPPER.git
cd UNKNOWN-CLIPPER
pip install -r requirements.txt
cp .env.example .env      # fill in your own values — never commit a filled .env
python -m studio.server   # run from the repo root
```

Then open <http://localhost:8765>. The first start downloads the speech model by itself (about 480 MB, once) — and, on a Linux server with apt, ClamAV and WARP in the background too (see above).
Add an AI key on the AI page (bottom of the sidebar) — you choose the provider and model, and only models that
work with your key are offered.

Notes:

- Runtime data (users, jobs, clips, settings, AI keys) lives in `./data/` — created on first run and git-ignored.
  **Never commit it**, your `.env`, cookies or keys.
- **Server tools (Linux):** ClamAV 1.5.5 and Cloudflare WARP download themselves on the first start — root or passwordless sudo, apt and network needed. Opt out with `UNKNOWN_CLIPPER_AUTO_INSTALL_TOOLS=0`, or run `sudo bash install-tools.sh` by hand.
- Age-restricted YouTube videos need a signed-in cookies file: export `cookies.txt` from your browser and point
  `UNKNOWN_CLIPPER_YT_COOKIES` at it (see `.env.example`).
- All settings use the `UNKNOWN_CLIPPER_` env prefix (see `.env.example`) — when upgrading an older deployment,
  rename its variables to the new prefix first.
- The Discord bot has its own setup guide in [`bot/README.md`](bot/README.md)
  (`UNKNOWN_CLIPPER_BOT_TOKEN` / `UNKNOWN_CLIPPER_URL`).

## Project layout

- `studio/` — the application (FastAPI server, clipper, renderer, scheduler, AI vault, live capture, server-tool auto-install…)
- `web/` — the web UI (single-page app + landing/auth/admin pages)
- `bot/` — the UNKNOWN CLIPPER Discord bot (separate small deploy)

## License

Released under the **MIT License** — see [`LICENSE`](LICENSE) for the full text.

Unknown Clipper is based on the open-source [PeakCut](https://github.com/haziqahmedqasmi/peakcut) project by
Haziq Qasmi and contributors, also under the MIT License (`Copyright (c) 2026 PeakCut contributors`). The original
copyright notice is kept in `LICENSE`, as the MIT License requires. Thank you, PeakCut team, for building and
sharing the base this improved version stands on. ❤️
