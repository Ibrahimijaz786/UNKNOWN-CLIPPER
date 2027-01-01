# Unknown Clipper

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)](LICENSE) [![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)

**Unknown Clipper turns long videos and live streams into captioned 9:16 clips for Shorts, Reels and TikTok.**
**It is free, open-source and self-hosted, built on [PeakCut](https://github.com/haziqahmedqasmi/PeakCut), with a multi-key AI vault, Discord bot and flexible deployment options.**

## Professional AI clipping. Ordinary hardware.

Unknown Clipper is a free, open-source (MIT), local-first AI clipper made for ordinary PCs: no subscription, no cloud queue, no mandatory GPU. Speech is transcribed on your own machine, an AI (hosted, or a local model such as Ollama) picks the moments, and you get captioned 9:16 clips for Shorts, Reels and TikTok.

- [Hardware benchmarks](benchmarks/README.md) — run them on your machine; published results are marked pending until real runs land
- [Clip-quality evals](evals/README.md) — how clip quality is compared, with no scores published before measured runs
- [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security policy](SECURITY.md)

Repository: https://github.com/Ibrahimijaz786/UNKNOWN-CLIPPER

## Previews

![Multi-provider AI vault with primary and fallback services](docs/assets/ai-vault.png)

![Hinglish (Roman Urdu/Hindi) caption language option](docs/assets/caption-languages.png)

Real interface captures; private account details and API key hints are excluded. See [docs/assets/README.md](docs/assets/README.md) for asset notes.

## Quick start

You need Python 3.10 or newer and `ffmpeg`/`ffprobe`. On Windows, install FFmpeg with `winget install Gyan.FFmpeg`; on macOS, use `brew install ffmpeg`; on Debian/Ubuntu Linux, use `sudo apt install ffmpeg`. Unknown Clipper checks for them and reports a missing binary in the dashboard.

Use a short, permanent folder: `C:\unknown-clipper` on Windows or `~/unknown-clipper` on macOS/Linux. Avoid temporary folders and AI-assistant workspaces, which may be cleaned up. On Windows, very long paths can prevent the speech model from loading.

### Linux and macOS

```bash
git clone https://github.com/Ibrahimijaz786/UNKNOWN-CLIPPER.git ~/unknown-clipper
cd ~/unknown-clipper
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env       # optional; edit it with your settings
python -m studio.server
```

### Windows

```powershell
git clone https://github.com/Ibrahimijaz786/UNKNOWN-CLIPPER.git C:\unknown-clipper
cd C:\unknown-clipper
pip install -r requirements.txt
copy .env.example .env     # optional
python -m studio.server
```

The first start downloads the speech model once (about 480 MB). Open http://127.0.0.1:8765 and open the AI page to choose a provider and test it. ClamAV and Cloudflare WARP are **not** installed automatically by default; see [Server tools](#server-tools-clamav-and-cloudflare-warp-opt-in).

Running it for other people? Set `UNKNOWN_CLIPPER_ACCOUNTS=1` in `.env` before exposing it. Everyone then signs in with email or Google, and each person only sees their own videos, clips and accounts. Put a public deployment behind HTTPS.

## Run with Docker

Docker Engine and Docker Compose v2.24 or newer are recommended (the Compose file uses optional `env_file` syntax). The image contains Python 3.11, ffmpeg/ffprobe, Deno for yt-dlp's YouTube JavaScript runtime, Noto fonts and the pinned Python requirements; the app does not install ClamAV/WARP unless you explicitly enable that option.

```bash
cp .env.example .env       # recommended; edit AI and other settings
# For the optional bot, also add the variables from bot/.env.example to .env.
docker compose up -d --build
```

Open http://localhost:8765. The Compose file reads `.env` when present and persists application data, configuration, models and downloads in named volumes. If you change `UNKNOWN_CLIPPER_DATA`, also adjust the corresponding volume mount.

Optional profiles:

```bash
# Discord bot; add DISCORD_TOKEN and UNKNOWN_CLIPPER_BOT_TOKEN to .env first.
docker compose --profile bot up -d --build

# Optional ClamAV sidecar with persistent signatures.
docker compose --profile security up -d
```

The bot reaches the app at `http://app:8765` by default; set `UNKNOWN_CLIPPER_URL` in `.env` if you need a public or different address. The ClamAV sidecar is optional and is not required by the app. Update a container deployment with `git pull && docker compose up -d --build`; the app does not update itself inside Docker.

## What it does

- **Clips from videos and streams.** Paste a YouTube, Twitch or Kick link, or upload a file. Unknown Clipper transcribes the audio, asks an AI which moments would hold a stranger's attention, cuts them to 9:16, and adds word-by-word captions, a hook, title, description and hashtags.
- **Layouts and editing.** Choose ready-made styles or a custom style, fill the screen, split two people, use gameplay with facecam, or follow the speaker. Trim clips, mark a part to clip yourself, cut words or phrases in the Studio with reversible strike-through edits, and export the result without overwriting the raw clip.
- **Virality and exports.** Persisted AI virality, hook and pacing scores include a short reason and safe defaults for older models; since 1.3 the score is a weighted composite of a context breakdown (hook, pacing, completeness, standalone, payoff, emotion, novelty) when the model supplies one. Download cut-aware SRT captions, Resolve/Final Cut FCPXML, or Premiere/Final Cut Pro 7 xmeml XML from a clip card or the Studio.
- **Live clipping.** Record a stream into a rolling buffer and clip highlights while it runs, using the transcript, loudness and chat activity. You can also pause AI clipping while recording continues.
- **Context-aware moment scoring.** The clip scout judges each moment in context — story, argument, surprising fact or emotional beat, followed across its whole arc — and scores hook, pacing, completeness, standalone, payoff, emotion and novelty separately. The clip's score is the weighted composite of that breakdown, moments that start mid-thought, end before their payoff, or merely repeat an earlier telling are scored down, and repeated tellings are filtered out by transcript similarity as well as time overlap. The Studio shows the full breakdown per clip.
- **B-roll & visual storytelling (with your approval).** From a clip's Studio panel, "Suggest B-roll" proposes contextual zooms, emphasis punch-ins, transitions and B-roll image/video ideas (with search queries) where the picture should change. Nothing is inserted until you approve a suggestion — attach your own picture or short video to a B-roll idea, approve it, and re-render; pending or rejected ideas never reach the render.
- **Follow the speaker, Auto styles, and music under clips (v1.4).** The **Follow the speaker** layout (ready-made **Stand-up** style) glides the vertical frame after a moving speaker on stage, shot by shot, instead of locking the middle of the frame. Choosing **Auto** as a video's style lets the AI look at a picture of the video (frames spread across it, or its thumbnail) and pick the ready-made look that suits it — every clip gets the same look, and anything going wrong falls back to the usual look. And from a clip's Studio panel you can put **background music** under it: upload your own song or pick from the built-in library of free-to-use (CC0) tracks, then set its volume, how much the clip's own sound is turned down while it plays, where in the song it starts, and its fades.
- **Cookies autosave, honest Updates, and fixes (v1.4.1–v1.4.5).** Pasting or loading your YouTube cookies in Settings now saves them straight away, with "Saved N cookies" shown under the box (v1.4.1); page HTML pasted by accident is refused and cleared instead of filling the box (v1.4.2); refreshing or opening a direct link to any settings page — YouTube cookies included — stays on that page (v1.4.3). Also fixed: Discover Follow crashing during setup, uploaded clip music vanishing in word-by-word Studio edits, and Auto style choosing before a real picture of the video exists. The Admin → Updates page now shows the real version and the latest commit it last saw, and says when it could not reach GitHub instead of claiming everything is up to date. v1.4.5 fixes Instagram posting (posts go out when a public address is set), stops jobs failing with "the AI is not set up" on accounts that have a key — AI failures now show the provider's real error and retry over about 30 minutes — and makes long-video jobs download their audio only once.
- **Languages and captions.** English is the default speech language. Arabic, Hindi and Russian speech are supported with additional speech models (Russian: GigaAM v3 by Sber, downloaded only when asked for). Captions can be translated into Urdu script, Roman Urdu/Hinglish, Roman Hindi, Russian (Cyrillic, drawn with fonts that have its letters) and Vietnamese (drawn with a font that has its letters) and the other listed languages, with word timings preserved; Urdu, Hindi, Cyrillic and Vietnamese caption fonts are bundled. **Native Urdu speech recognition is not currently included**: the speech models are English, Arabic, Hindi and Russian. Arabic speech currently produces English captions by default.
- **Workspaces and posting.** Keep channels, clip settings, posting rules and an activity log per creator. Connect your YouTube, Instagram and TikTok accounts to post by hand, on a schedule, or automatically as clips are made, with spacing and daily caps; admins configure the server’s developer apps in **Admin → Connected apps**.
- **Discord bot.** The `bot/` folder provides `/status`, `/addjob`, account linking, `/myjobs`, `/errors`, `/ping`, `/help`, and optional admin alerts.
- **Buffered quality review (optional).** Off by default. For a streamer under **How the AI decides**, Unknown Clipper can wait for a batch of 10–15 minutes, review frames and transcript together, and make at most one clip only when two checks approve it. It needs a vision-capable AI model; frames are still images, so quick or quiet moments can be missed.
- **Your own AI, with a multi-key vault.** Keep several keys per provider and several providers at once. Unknown Clipper tests models, remembers which ones work, and switches to the next working provider when one goes down. Switching providers never erases the other saved keys. Models are routed per provider — the same model id saved under two services always uses that service's own key and address — and the AI page reports a model map warning about duplicate model names and incomplete setups. Local Ollama, LM Studio and custom OpenAI-compatible endpoints can select moments and write clip text without an API key; hosted providers remain optional.
- **Custom clip-selection guidance.** Creator and campaign **What to look for** settings, and the API's `options.focus` field (up to 300 characters), tell the AI which moments to prefer. This is clip-selection guidance, not an unrestricted prompt editor: it does not override the clipping rules or the required output format.
- **Local hardware acceleration.** Speech recognition can use CUDA through the optional ASR worker, and rendering tries Intel Quick Sync (QSV) before falling back to x264 when supported. These are optional hardware paths, not a guarantee that every AI call or processing step uses a GPU.
- **No automatic watermark.** The renderer does not add an Unknown Clipper watermark by default. Campaign logos and overlay text are optional, user-added branding rather than an automatic watermark.
- **No sign-in on your own computer.** The default dashboard opens directly. On a shared server, enable accounts for email/Google sign-in and an admin dashboard.

## See it in 60 seconds

1. Paste a YouTube, Twitch or Kick link (or upload a file) on the dashboard.
2. Pick the spoken language and a layout or style, then start the job.
3. Unknown Clipper transcribes the audio locally, the AI picks the moments that would hold a stranger's attention, and captioned 9:16 clips appear with hooks, titles, descriptions and hashtags.
4. Download a clip, trim it word-by-word in the Studio, export SRT/XML if you need it, or post it to a connected account.

> **Demo assets pending.** The 60-second demo video/GIF and before-and-after clips are Roadmap item 4 (see [Roadmap](#roadmap)) and are not published yet. Until they land, the honest demo is the [Quick start](#quick-start) below plus the real screenshots above — no fabricated demo media is linked from this page.

## Unknown Clipper vs OpusClip and other hosted AI clippers

Hosted tools such as OpusClip sell convenience and cloud processing. Unknown Clipper sells control: you run it, on hardware you already own. Plans, prices and features on hosted services change often — check the vendor's current offer before comparing. Unknown Clipper publishes **no comparative quality scores** until the [eval harness](evals/README.md) has measured runs on identical sources.

| Capability | Unknown Clipper | Hosted AI clippers (verify current terms) |
| --- | --- | --- |
| Cost model | Free and open-source (MIT). You pay only your chosen AI provider's usage (or nothing with a local model); no Unknown Clipper subscription | Subscription plans; cloud credits/processing included per plan |
| Where it runs | Your PC or server; speech-to-text is local; Docker and bare-metal installs | Vendor's cloud; upload your video to their servers |
| Hardware | Designed for ordinary PCs — see the [hardware tiers](#hardware-ordinary-hardware-is-the-point); a GPU is optional, never required | Any browser-capable device; the vendor's GPUs do the work |
| Speech languages | English by default; Arabic, Hindi and Russian models available | Varies by plan/vendor; check the current language list |
| Caption languages | English, Urdu script, Roman Urdu/Hinglish, Roman Hindi, Hindi, Spanish, Portuguese, French, German, Italian, Indonesian, Turkish, Russian and Vietnamese (`studio/brain.py` `CAP_LANGS`), word timings preserved | Varies; Roman Urdu/Hinglish captions are a specialty here |
| Watermark | None by default; branding is opt-in and yours | Depends on plan; free tiers often watermark (verify) |
| Editing & exports | Studio word-level cuts, B-roll with approval, background music, SRT + Premiere xmeml + Resolve FCPXML exports | Varies by plan; editor integrations differ |
| Source code | Open source; self-host, fork, audit | Closed hosted service |
| Availability | Your machine must stay on while it works; you own the queue and the data | Available anywhere; vendor uptime and limits apply |

Comparable free/open alternatives to evaluate alongside Unknown Clipper: PeakCut (the upstream this fork builds on) and other self-hosted `ffmpeg`/`yt-dlp` pipelines. The [eval harness](evals/README.md) is the place comparative numbers will come from — measured, or not at all.

## Hardware: ordinary hardware is the point

Unknown Clipper's speech recognition runs locally (sherpa-onnx), so a normal laptop can do the heavy lifting; a GPU only speeds parts up. These five tiers are the project's benchmark targets. **No measured results are published yet** — the tables below are the template the [benchmark runner](benchmarks/README.md) fills in. Until measured runs land, treat **8 GB RAM** as the practical recommendation and the 4 GB tier as "try it and report back" rather than a promise.

| Tier | What to expect | Status |
| --- | --- | --- |
| 4 GB RAM, CPU only | Minimum to try; close other apps while it works | `pending benchmark run` |
| 8 GB RAM, CPU only | Practical starting point for ordinary hardware | `pending benchmark run` |
| 8 GB RAM + integrated graphics | Intel Quick Sync rendering is tried automatically when the CPU supports it | `pending benchmark run` |
| 16 GB RAM, CPU only | Comfortable headroom for long videos and live recording | `pending benchmark run` |
| GPU-assisted | Optional CUDA speech recognition via `UNKNOWN_CLIPPER_ASR_PROVIDER=cuda` or the ASR worker | `pending benchmark run` |

### Benchmark metrics (per 10 minutes of source video)

Measured with [`benchmarks/run_benchmark.py`](benchmarks/README.md) on identical source audio:

| Metric | 4 GB RAM, CPU only | 8 GB RAM, CPU only | 8 GB RAM + integrated graphics | 16 GB RAM, CPU only | GPU-assisted |
| --- | --- | --- | --- | --- | --- |
| Processing time | `pending benchmark run` | `pending benchmark run` | `pending benchmark run` | `pending benchmark run` | `pending benchmark run` |
| Peak RAM | `pending benchmark run` | `pending benchmark run` | `pending benchmark run` | `pending benchmark run` | `pending benchmark run` |
| CPU usage | `pending benchmark run` | `pending benchmark run` | `pending benchmark run` | `pending benchmark run` | `pending benchmark run` |
| Disk required | `pending benchmark run` | `pending benchmark run` | `pending benchmark run` | `pending benchmark run` | `pending benchmark run` |
| Model download size | English ≈ 480 MB (one-time, all tiers) | English ≈ 480 MB (one-time, all tiers) | English ≈ 480 MB (one-time, all tiers) | English ≈ 480 MB (one-time, all tiers) | English ≈ 480 MB (one-time, all tiers) |
| Offline / air-gapped | Partial: speech is local; moment selection needs an AI provider — a local Ollama/LM Studio/custom model can run fully offline, a hosted API cannot | Partial (same) | Partial (same) | Partial (same) | Partial (same) |

One-time speech-model downloads (fetched once, then reused offline): English Parakeet TDT 0.6B v2 (NVIDIA, CC-BY-4.0, ≈480 MB), Arabic FastConformer (NVIDIA, CC-BY-4.0, ≈107 MB), Hindi Whisper small (OpenAI, MIT, ≈640 MB), Russian GigaAM v3 (Sber, MIT, ≈170 MB, downloaded only when asked for). Run the numbers on your own machine:

```bash
python benchmarks/run_benchmark.py --source your-video.mp4 --tier "8 GB RAM, CPU only" --out benchmarks/results/my-run.json
```

## Getting Unknown Clipper

| Way | What you get | Notes |
| --- | --- | --- |
| Source install ([Quick start](#quick-start)) | The full app from this repository, Python 3.10+ and `ffmpeg` | The reference way to run; updates itself from Admin → Updates |
| Docker ([Run with Docker](#run-with-docker)) | The same app in a container (Python 3.11 image) | Good for servers; update with `git pull && docker compose up -d --build` |
| GitHub Releases | Tagged source packages with SHA-256 checksums for `v1.0`–`v1.4.3` and later | Built by [`.github/workflows/release-packages.yml`](.github/workflows/release-packages.yml) |
| Ready-to-install desktop builds | — | `[Planned]` Roadmap item 2 (one-click install/setup); nothing to download yet |

## Unknown Clipper vs PeakCut

The PeakCut column describes the current [upstream PeakCut repository](https://github.com/haziqahmedqasmi/PeakCut) and its README; upstream features can change. Unknown Clipper is a fork, so shared capabilities are marked as shared rather than presented as unique.

| Capability | Unknown Clipper | PeakCut (upstream) |
| --- | --- | --- |
| AI key failover vault | Multiple keys per provider, tested model lists and automatic provider switching | The upstream README describes bring-your-own AI; the multi-key vault is an extension in this fork |
| No-key mode | Local `ollama`, `lmstudio` and `custom` providers can run without a key; hosted providers need a working key. There is no loudness-only fallback | Local no-key provider options are listed; hosted providers require a key |
| Discord bot | Included in `bot/` with status, job, linking and alert commands | Not listed in the current upstream README |
| Roman Urdu / Roman Hindi captions | Explicit Roman-letter/Hinglish caption support with word timings preserved | Roman-letter/Hinglish support is present in upstream code at the audited commit |
| Arabic speech | Arabic speech model is supported; captions default to English | Arabic speech and English captions are documented |
| Russian speech / Cyrillic captions | Supported in this fork: GigaAM v3 speech model (downloaded only when asked for) and Cyrillic caption words drawn with fonts that have its letters | Upstream documents Russian speech and includes Cyrillic caption/font support |
| Vietnamese captions | Supported in this fork: `vi` caption language drawn with the bundled Be Vietnam Pro font | Upstream code includes Vietnamese caption and font support |
| Buffered vision review | Optional frame + transcript review with two approvals | Optional buffered quality review is documented |
| ClamAV / Cloudflare WARP | Opt-in installation with `UNKNOWN_CLIPPER_AUTO_INSTALL_TOOLS=1`, or run `install-tools.sh` manually | Not listed in the current upstream README |
| Text-Based Editing | Clickable word timestamps, reversible word/phrase strike-through cuts, non-destructive FFmpeg re-rendering and realigned captions | Upstream mentions Studio cuts, text and music, but not this word-level reversible workflow |
| AI Virality / Hook / Pacing Scoring | Persisted integer scores from 0–100, a crisp reason, legacy defaults, clip-card breakdowns and virality sorting. Since 1.3 the score is the weighted composite of a context breakdown (completeness, standalone, payoff, emotion, novelty alongside hook and pacing), with transcript-similarity repeat filtering | Not listed in the current upstream README |
| AI B-roll & visual storytelling | Suggested zooms, emphasis punch-ins, transitions and B-roll image/video ideas with search queries; nothing is drawn until the owner approves it (and attaches media for B-roll), then re-renders | Not listed in the current upstream README |
| Premiere / DaVinci XML, FCPXML and SRT exports | Cut-aware SRT, Premiere xmeml XML and Resolve/Final Cut FCPXML with realigned timings and safe attachment names | Not listed in the current upstream README |
| MCP server (`mcp_server/`) | Optional standalone FastMCP wrapper for per-user clipper status, jobs and SRT export | Not listed in the current upstream README |
| Docker Compose | Minimal app image with optional `bot`, `security`, and standalone `mcp` profiles | Upstream documents a Compose deployment with PostgreSQL and Caddy |

### PeakCut-style workflows

Unknown Clipper also supports these PeakCut-style workflows:

- **Premiere Pro / DaVinci Resolve:** download cut-aware **xmeml XML** for Premiere Pro or **FCPXML** for DaVinci Resolve/Final Cut, plus SRT captions, and import them into your editor. This is an XML export/import workflow, not a direct one-click connection to either application.
- **Hands-free social auto-posting:** connect YouTube, Instagram and TikTok accounts, then post finished clips by hand, on a schedule, or automatically as clips are made, with spacing and daily caps.
- **Live rolling buffer:** record a stream into a rolling buffer and clip highlights while it runs, using transcript, loudness and chat activity.

## Choose your AI

Unknown Clipper needs a chat model that can return JSON. The easiest setup is in the dashboard: open the AI page, choose a service, paste a key if required, press **Find models**, choose a model, then **Save and test**. Keys are stored in the data folder and are not shown again.

### No API key and loudness-only behavior

**Hosted providers require a working API key.** You can run without an API key only by configuring a local/no-key provider such as `ollama`, `lmstudio`, or a `custom` OpenAI-compatible endpoint. In that case the local model still selects moments and writes clip text; no key is needed by that provider.

There is **no loudness-only clipping fallback** in this codebase. If no working AI provider is configured, job creation, upload start and live recording are refused instead of silently picking the loudest moments. Add a working hosted key or a local AI model when you want AI-selected moments, smarter hook/topic selection, titles, descriptions and hashtags. Providers such as Token Harbor, NVIDIA NIM and OpenRouter may offer free or low-cost tiers; check their current pricing and limits.

For a local provider, for example:

```ini
UNKNOWN_CLIPPER_AI_PROVIDER=ollama
UNKNOWN_CLIPPER_AI_MODELS=llama3.1
# No UNKNOWN_CLIPPER_AI_KEY is required for Ollama.
```

For a hosted provider, the equivalent `.env` settings are:

```ini
UNKNOWN_CLIPPER_AI_PROVIDER=gemini
UNKNOWN_CLIPPER_AI_MODELS=gemini-3.5-flash-lite,gemini-3.1-flash-lite
UNKNOWN_CLIPPER_AI_KEY=your-key-here
```

What is saved in the dashboard wins over `.env`. `UNKNOWN_CLIPPER_AI_MODELS` uses the model id exactly as the service names it; several comma-separated ids are tried in order as a fallback. Model names and availability change often, so use **Find models** to see what your key can actually use.

| `UNKNOWN_CLIPPER_AI_PROVIDER` | Service | Where to get a key |
| --- | --- | --- |
| `gemini` | Google Gemini | https://aistudio.google.com/apikey |
| `openai` | OpenAI | https://platform.openai.com/api-keys |
| `xai` | Grok (xAI) | https://console.x.ai |
| `groq` | Groq | https://console.groq.com/keys |
| `openrouter` | OpenRouter (many models, one key) | https://openrouter.ai/keys |
| `anthropic` | Claude | https://console.anthropic.com |
| `deepseek` | DeepSeek | https://platform.deepseek.com/api_keys |
| `mistral` | Mistral | https://console.mistral.ai/api-keys |
| `together`, `fireworks`, `cerebras`, `nvidia` | Hosted open models | Each service's own site; NVIDIA's key portal is https://build.nvidia.com |
| `moonshot`, `qwen` | Kimi, Qwen | Each service's own site |
| `tokenharbor` | Token Harbor | https://tokenharbor.ai/dashboard/api-keys |
| `lmstudio` | A model on your own machine, no key | https://lmstudio.ai |
| `ollama` | A model on your own machine, no key | https://ollama.com |
| `custom` | Any OpenAI-compatible address; also set `UNKNOWN_CLIPPER_AI_BASE_URL` | Optional, depending on the endpoint |

You pay the AI provider directly for what you use. The AI page shows requests and tokens by video and purpose. Speech-to-text runs on your own machine; the separate optional AI audio-listening pass, when enabled, sends the selected clip's audio to a Gemini-compatible service.

### Local GPU acceleration

CUDA speech recognition is available through `UNKNOWN_CLIPPER_ASR_PROVIDER=cuda` on a compatible GPU machine, or through the optional `studio.asr_worker` service with `UNKNOWN_CLIPPER_ASR_URL` on the main server. Rendering also tries Intel Quick Sync (`h264_qsv`) when supported and falls back to x264 if QSV cannot be used. GPU acceleration is therefore available for speech and rendering paths, but it is not universal: hosted AI calls still use the provider, and CPU fallback remains available.

### How multi-key AI failover works

1. Add one or more keys for a provider. Adding a key never replaces the provider's other keys or another provider's saved configuration.
2. Unknown Clipper tests the available models once with the key and remembers the models that answer. The model picker only offers models proven usable by that key.
3. The active provider is tried first, followed by saved fallback providers and other usable saved providers. If one goes down, calls move to the next working provider.
4. Saving a different provider or key in the dashboard preserves the rest of the vault. Only proven models are shown as usable; an untested model is not presented as a guarantee.

## Self-hosted processing and limits

You can run Unknown Clipper without a hosted SaaS plan, but **self-hosted processing is not automatically unlimited**. The default active-job cap is five videos per user (`UNKNOWN_CLIPPER_MAX_JOBS_PER_USER=5`; setting it to `0` removes that explicit cap), and CPU, memory, disk and live-render limits still apply.

With accounts enabled, the default non-admin clipping policy is **three source videos per calendar month and a one-hour source-duration limit**. Admins are exempt from those two non-admin limits, and an administrator can change the policy; the no-accounts/local-owner mode is also admin. Zero policy limits can be configured deliberately for unlimited source count or duration. These application policies are separate from machine resource limits.

## Videos in Arabic and caption languages

Unknown Clipper hears English by default. To clip Arabic speech, add the Arabic speech model once in **Settings → Speech models** (about 107 MB), or choose Arabic under Options when adding a video and Unknown Clipper offers to download it. Set a creator's language on their Setup page so live recordings use it too. It understands Modern Standard Arabic and everyday dialects, and the AI turns English words mixed into Arabic speech back into English. Captions on Arabic clips are English by default.

Roman Urdu and Roman Hindi (Hinglish) captions preserve the spoken words and their timings instead of translating them into English. Urdu and Hindi script captions, plus translations into the other caption languages listed in the app, are also supported. **Urdu-script captions do not mean native Urdu speech recognition**: the current speech-model list contains English, Arabic, Hindi and Russian. Arabic is not currently one of the Arabic-script caption output choices; it is handled through speech recognition and English captions.

## Settings

Everything is set through environment variables, normally in a `.env` file next to this README. `.env.example` lists the settings. The ones that matter first:

| Setting | What it is for |
| --- | --- |
| `UNKNOWN_CLIPPER_AI_PROVIDER`, `UNKNOWN_CLIPPER_AI_MODELS`, `UNKNOWN_CLIPPER_AI_KEY` | The AI that picks clips and writes titles; local no-key providers do not need `UNKNOWN_CLIPPER_AI_KEY` |
| `UNKNOWN_CLIPPER_AI_AHEAD` | How many video parts may be picked by the AI at once (default `3`, clamped to `1`–`8`; `1` keeps sequential picking) |
| `UNKNOWN_CLIPPER_ACCOUNTS` | `1` makes everyone sign in. Use it on any server other people can reach |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Connecting YouTube and Sign in with Google; or save them on **Admin → Connected apps** |
| `UNKNOWN_CLIPPER_SMTP_HOST`, `UNKNOWN_CLIPPER_SMTP_USER`, `UNKNOWN_CLIPPER_SMTP_PASSWORD`, `UNKNOWN_CLIPPER_MAIL_FROM` | Confirmation and password emails |
| `UNKNOWN_CLIPPER_DATA` | Where videos, clips and the database are kept (default `./data`) |
| `UNKNOWN_CLIPPER_AUTO_INSTALL_TOOLS` | `0` (default) disables automatic ClamAV/WARP installation; `1` explicitly enables it on Linux |
| `UNKNOWN_CLIPPER_UPDATE_CHECK` | `0` turns off the update check on GitHub |
| `UNKNOWN_CLIPPER_YT_COOKIES` | Optional server-wide fallback path to a private Netscape cookies.txt file for YouTube downloads; a user’s own saved cookies take precedence. Keep it private and never commit it |

`.env`, secrets and user data are ignored by git. Keep keys there, never in the code.

## YouTube cookies

YouTube can refuse server downloads with “sign in to confirm you're not a bot”. Each user can save their own cookies in **Settings → YouTube cookies**. Paste or load either:

- a JSON export from a cookie extractor (an array, or an object with a `cookies` array), or
- a Netscape `cookies.txt` export.

Common extractor fields and numeric or ISO expiration dates are normalized. JSON is converted to the Netscape format required by yt-dlp and stored as a private per-user `yt_cookies.txt` file; TXT remains supported. Cookie contents are never sent back to the browser. They are used for that user's downloads and live resolves and take precedence over the server-wide fallback. **Remove saved cookies** returns to that fallback.

Administrators can set `UNKNOWN_CLIPPER_YT_COOKIES` to a private Netscape file path for the server-wide fallback. Never commit cookie files, account tokens, or other secrets.

## Server tools: ClamAV and Cloudflare WARP (opt-in)

On an apt-based Linux server, automatic installation is **off by default**. Set `UNKNOWN_CLIPPER_AUTO_INSTALL_TOOLS=1` to opt in, or run the manual installer:

```bash
sudo bash install-tools.sh
```

Admins can install, remove, and switch both tools under **Admin → Server tools**. The panel shows package installation, service activity, registration/connection, and the current version. Turning WARP off immediately disables its YouTube route; turning it on starts and configures it first. ClamAV's panel switch controls its optional upload scan, while the built-in file/video checks remain mandatory.

When explicitly enabled, startup checks for missing tools in the background and can install:

- **ClamAV 1.5.5** (or the distribution's version where 1.5.5 is not offered) for virus-scanning uploads, including a one-time signature download.
- **Cloudflare WARP**, used for YouTube downloads when the admin enables it in **Admin → Server tools**.

It needs root or passwordless sudo, apt and network access once. On Windows and macOS this step is skipped; install ClamAV/WARP yourself if you want them. With the flag unset or `0`, startup does not download these tools.

How scanning works:

- **No ClamAV daemon is left running by the native installer.** The standalone scanner runs only when someone uploads a file, scans that one file, then closes. Signatures refresh at most weekly during a check when they are older than seven days.
- **Built-in upload checks always apply:** known program/archive headers are refused, the file must match the video kind its name claims (checked with ffprobe, including at the end of chunked uploads), and it must contain a real video stream. Non-admin uploads also get a ClamAV scan when `clamscan` is installed; a flagged file is refused and deleted. Admin uploads skip the ClamAV step but not the built-in video checks.
- **Honest limit:** ClamAV reads files the way its engine parses them, so a payload hidden inside a genuinely valid video container can slip past it. Disguised programs and fake videos cannot be assumed safe either. Treat uploads from people you do not trust accordingly; neither ClamAV nor the built-in checks are infallible.

The optional Compose `security` profile runs the official ClamAV sidecar with a persistent signature volume. It is not required for the app, and the app's current upload scanner uses local `clamscan` when available rather than automatically connecting to that sidecar.

## Studio edits, virality and exports

Open a finished clip in the Studio. Click a word to strike it through, or Shift-click another word to cut a phrase; click a timestamp to play from there. **Apply cuts & re-render** creates a separate edited MP4. Undo, Restore all, and removing cuts never overwrite the original render. Caption words remain in their original Roman Urdu/Hindi spelling, and SRT/XML timings are moved to the edited timeline. New renders keep the source inputs needed to redraw captions; an older clip without those inputs must be made again before word removal, rather than silently leaving cut words burned in.

Each clip carries integer `virality_score`, `hook_score` and `pacing_score` values from 0 to 100 plus a crisp one-to-two-sentence `reason`. New AI clip prompts and schemas require the breakdown; older providers get one legacy-schema attempt and older models/job files receive bounded deterministic defaults instead of failing. Clip cards have separate selection and virality badges, an expandable hook/pacing/reason breakdown, and a persistent **Sort by Virality Score** toggle. **Score again** asks for a fresh breakdown when AI is configured.

Since 1.3 the clip scout also judges each moment **in context** — what kind of moment it is (story, argument, surprising fact, emotional, funny, and so on), whether its first 2 seconds earn the watch, and whether the whole arc (setup, payoff, first reaction) is inside the clip. The AI returns `moment_type`, `opening_hook_type` and a context breakdown (`completeness_score`, `standalone_score`, `payoff_score`, `emotion_score`, `novelty_score`); when at least three are supplied, the clip's score and the independent check's `verified_score` are the weighted composite of the breakdown instead of one gut-feel number, and moments that start mid-thought, end before their payoff, or merely repeat an earlier telling are scored down. Repeated tellings are also filtered deterministically by transcript similarity on top of time overlap. The Studio shows the breakdown per clip. Older models that omit the breakdown keep the previous behaviour: their overall score stands and missing fields get conservative defaults.

**B-roll & visual storytelling.** In the Studio, **Suggest B-roll** asks the configured AI (or, when none is configured or it fails, a deterministic heuristic over numbers, named entities, emotional peaks and pauses) where the picture should change, and stores each idea on the clip as `pending`: a contextual zoom, an emphasis punch-in, a transition at a pause/topic change, or a B-roll image/video with a search query. Nothing is inserted until you **Approve** an idea — attach your own picture or short video file to a B-roll idea first if it has one (**Attach**), then **Re-render with approved**; pending or rejected ideas never reach the render, and approved media ideas without a file draw nothing. Approved zooms and B-roll are drawn under the captions, and their times follow the clip when Studio word-cuts re-render kept segments. The endpoints are `POST /api/jobs/{jid}/clips/{cid}/broll` (`{source: auto|ai|heuristic}`), `PUT .../broll/{sid}` (`{status: pending|approved|rejected}`, or `{path}` for media already inside the job/data folders), and `POST .../broll/{sid}/file` (multipart upload, max 25 MB).

The Studio offers SRT, FCPXML and xmeml downloads; clip cards also link to SRT and FCPXML. Exports use the same cuts as the edited video, have realigned timestamps, sanitized media/attachment filenames, proper UTF-8 `Content-Disposition` headers, and do not expose server paths. The JSON endpoints are `/api/jobs/{jid}/clips/{cid}/words`, `PUT .../edit`, `POST .../virality`, and `GET .../export.srt`, `.../export.fcpxml`, `.../export.xmeml`.

## Optional MCP server

`mcp_server/` is a separate, optional FastMCP/official Python SDK stdio server with `get_status`, `add_clip_job`, `list_jobs`, `get_job`, and `export_clip_srt` REST wrappers. `get_status` reports the token owner's active queue and public provider ids/labels/readiness; `add_clip_job` accepts a URL plus an optional `options` object (for example `max_clips`, `lang`, `cap_lang` and `focus`; `focus` supplies clip-selection guidance). `list_jobs` and `get_job` return finished clips sorted by virality score. Each signed-in user, including a standard/non-admin user, can create a token under **Settings → MCP access**. Copy the raw token once; the app stores only its SHA-256 hash and shows metadata, never the raw token again. Configure the client with `UNKNOWN_CLIPPER_URL` and `UNKNOWN_CLIPPER_MCP_TOKEN`; the existing Discord bot token remains an alternative for a linked account. MCP access is limited to status and clipper-job operations (create/list/get jobs and SRT export); provider settings, models, addresses, keys and key management are never exposed. Revoking a token, changing the password, or disabling the account stops its access. See [mcp_server/README.md](mcp_server/README.md) for client configuration and a Cloudflare Quick Tunnel note. The opt-in Compose profile is `mcp`; it is not part of the default containers.

### Run `mcp_server/`

From the repository root, create an isolated environment and start the stdio server:

```bash
python -m venv .venv-mcp
. .venv-mcp/bin/activate  # macOS/Linux; Windows: .venv-mcp\Scripts\activate
pip install -r mcp_server/requirements.txt
python -m mcp_server.server
```

Set `UNKNOWN_CLIPPER_URL` to the app address and `UNKNOWN_CLIPPER_MCP_TOKEN` to the token created in **Settings → MCP access**. The server uses stdio and does not open a public port itself.

### Claude Desktop / Cursor configuration

Save this JSON as `claude_desktop_config.json`, or as Cursor's `.cursor/mcp.json`. Replace both repository-path placeholders and the token placeholder. The command points to the virtual-environment interpreter created above; on Windows, use the absolute path to `.venv-mcp\Scripts\python.exe` instead.

```json
{
  "mcpServers": {
    "unknown-clipper": {
      "command": "/absolute/path/to/UNKNOWN-CLIPPER/.venv-mcp/bin/python",
      "args": ["-m", "mcp_server.server"],
      "cwd": "/absolute/path/to/UNKNOWN-CLIPPER",
      "env": {
        "UNKNOWN_CLIPPER_URL": "http://127.0.0.1:8765",
        "UNKNOWN_CLIPPER_MCP_TOKEN": "YOUR_PER_USER_MCP_TOKEN"
      }
    }
  }
}
```

Never commit the real token. See [mcp_server/README.md](mcp_server/README.md) for Discord-bot authentication, tool arguments, and the optional Compose profile.

## Posting your clips

Unknown Clipper can post finished clips by hand, on a schedule, or automatically as they are made. Administrators configure each network’s server app in **Admin → Connected apps**, where **Set up** and **Test** are available. Normal users use **Settings → Connected apps** to press **Connect** and see their connected accounts, including their own **Disconnect** action; server setup and test controls are not shown to them. Keys can also be put in `.env`:

| Network | Where to make the app | Keys in `.env` |
| --- | --- | --- |
| YouTube | Google Cloud console | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` |
| Instagram | Meta for Developers | `UNKNOWN_CLIPPER_IG_APP_ID`, `UNKNOWN_CLIPPER_IG_APP_SECRET`, `UNKNOWN_CLIPPER_IG_CONFIG_ID` |
| TikTok | TikTok for Developers | `UNKNOWN_CLIPPER_TIKTOK_CLIENT_KEY`, `UNKNOWN_CLIPPER_TIKTOK_CLIENT_SECRET` |

Until each network reviews your app, uploads may stay private and only test accounts can connect. Instagram fetches each clip from your server, so it needs Unknown Clipper on a public HTTPS address.

**YouTube sign-ins and the 7-day rule:** if your Google app's OAuth consent screen is still in **Testing** mode, Google ends every saved sign-in after **7 days**, and uploads start failing until the channel is connected again. Publish the app (Google Cloud Console → APIs & Services → OAuth consent screen → **Publish app**, moving it to production) and sign-ins stop expiring. Unknown Clipper marks channels whose sign-in has ended with a **Reconnect needed** note; waiting posts recover after reconnecting, and clips that failed only because of the dead sign-in are put back to waiting automatically.

## Discord bot

The `bot/` folder contains a Discord bot for Unknown Clipper: `/status` (site, users, job and AI health), `/addjob <url>` (start a job as your linked account), `/link` and `/unlink` (link accounts with a 6-digit code), `/myjobs`, `/errors` (latest clip failures), `/ping` and `/help`, plus automatic alerts to an admin channel when clips fail or the site goes down. Setup and token security are documented in [bot/README.md](bot/README.md).

## Gaming streams: the facecam

For a streamer with a webcam on screen, choose the **Gameplay + facecam** layout in your style. The game fills the vertical clip and the streamer's webcam is cut out and placed over it, so viewers see the play and reaction at once. Unknown Clipper looks for the webcam in common positions; when none is found, the game simply fills the screen. By default the webcam sits clear of the like/comment/share buttons and the bottom account/description area.

## Admins

This only matters with accounts switched on (`UNKNOWN_CLIPPER_ACCOUNTS=1`); without them you are the owner and can do everything. An account is an admin only when the database says so. No email address is special in the code and no web request can change a role. On the machine that runs Unknown Clipper:

```bash
python -m studio.admin grant you@example.com
```

`revoke` and `list` work the same way. The admin dashboard is at `/admin` and answers “not found” to everyone else.

## How it is built

| Part | What it is |
| --- | --- |
| `studio/` | The server: FastAPI, the clip pipeline, live recording, accounts |
| `studio/ai.py` | The file that talks to AI services and manages the provider vault |
| `studio/unknown_clips.py` | Three-pass clip selection, scoring and verification |
| `studio/editing.py`, `studio/exports.py`, `studio/virality.py` | Non-destructive cuts, realigned SRT/XML exports and virality metadata |
| `studio/broll.py` | B-roll, zoom, emphasis and transition suggestions (pending until approved) and their render effects |
| `studio/track.py`, `studio/autostyle.py`, `studio/music.py` | Follow-the-speaker framing, the Auto brand kit that picks a look from a picture of the video, and per-clip background music (uploads and the built-in CC0 library in `studio/library/`) |
| `mcp_server/` | Optional standalone FastMCP REST wrapper and opt-in Compose profile |
| `web/` | Landing, sign-in, app and admin pages (plain HTML, CSS and JavaScript; no build step) |
| `bot/` | The Discord bot |
| `Dockerfile`, `docker-compose.yml` | Lean app/bot images and optional Compose profiles |

Video work uses ffmpeg and yt-dlp. Speech is transcribed with sherpa-onnx and NVIDIA's Parakeet model (English) and FastConformer Arabic model, both released by NVIDIA under CC-BY-4.0. The Arabic model was converted for sherpa-onnx with `tools/export_arabic_model.py`. Caption fonts are under the SIL Open Font License (see `studio/fonts/`). Data is kept per user: accounts in the database, videos and clips in each user's own folder.

## Where your videos and clips are kept

Everything Unknown Clipper keeps is in one folder: videos, clips, recordings, creators, settings and the speech model. By default it is the `data` folder inside Unknown Clipper; **Settings → Storage** shows the folder and how much room its drive has. To keep it elsewhere, set `UNKNOWN_CLIPPER_DATA` in `.env` to another folder and restart. If the drive is nearly full, Unknown Clipper says so and stops taking new videos until there is room.

## Updating

Unknown Clipper checks GitHub once a minute while it runs. When a newer version is out, the dashboard shows a notice within a minute or two (no restart needed), with the version from `VERSION` and what changed. Open **Admin → Updates** to press **Update now** or switch on **Update automatically** (off by default). It waits until nothing is recording or being made and keeps the old version if the new one cannot start.

Changed Unknown Clipper's code yourself? It still updates: your changes are saved first and put back on top of the new version. If they do not fit, or the new version cannot start, it runs the new version without them and the dashboard tells you where they are. Your `.env`, keys and clips are not touched. Only the two commit ids are sent to GitHub; set `UNKNOWN_CLIPPER_UPDATE_CHECK=0` to turn the check off.

Prefer the terminal? Run `git pull && pip install -r requirements.txt` in the Unknown Clipper folder, then restart it. With Docker, use `git pull && docker compose up -d --build` instead.

## How it behaves under load

The page asks the server one small question every few seconds. When nothing has changed, the answer comes straight from memory. Each person's videos wait in their own line and the lines take turns, so one person cannot hold everyone up. The server measures its own processor, memory and disk every second; extra work starts only while there is room, waits briefly when it is nearly full, and continues when it frees up. The default active-job cap is five videos per user (`UNKNOWN_CLIPPER_MAX_JOBS_PER_USER=5`; `0` removes that explicit cap). Upload-size, video-length, recording-length, creator-count and storage environment caps are unlimited unless you set them in `.env`, but the separate non-admin source policy described above and machine resource limits still apply. Request sizes are always capped, so junk cannot fill the memory, and uploads are checked as described above.

## Security

With sign-in off, Unknown Clipper listens on this computer only (`127.0.0.1`), refuses changes sent by other websites, and only answers to its own address. Do not expose it to the internet that way: turn accounts on. The Docker image listens on `0.0.0.0` inside the container and publishes the configured port; put it behind HTTPS and enable accounts on a public server.

Passwords are stored only as salted scrypt hashes. Sessions are random tokens stored hashed; cookies are HTTP-only. Every route works out who is asking from the session, never from the request, so users only reach their own data. Only known video sites are fetched, and text from videos is treated as data when it is shown to the AI. Found a problem? Please report it privately to the maintainers instead of opening a public issue.

## Using it responsibly

Clip videos you made, or have permission to use. You are responsible for the rights to what you download, clip and post, and for following the terms of the sites you fetch from and post to.

## Roadmap

In this order:

1. **Benchmark dashboard + runner** — [`benchmarks/run_benchmark.py`](benchmarks/README.md) exists; measured results per tier are `pending benchmark run` until people publish runs.
2. **One-click install/setup** — `[Planned]` ready-to-install builds and a guided first-run setup, so beginners do not need a terminal.
3. **AI clip-quality eval suite** — [`evals/`](evals/README.md) harness exists; comparative scores are published only after measured runs on identical sources.
4. **Before/after + 60-second demo assets** — `[Planned]` a real demo video/GIF and before-and-after clips (see [See it in 60 seconds](#see-it-in-60-seconds)).
5. **Community contributions & testimonials** — `[Planned]` contributions welcome now via [CONTRIBUTING.md](CONTRIBUTING.md); testimonials are published only when real users provide them.

## FAQ

### Can I run Unknown Clipper without an AI API key?

**Not with a hosted API provider; yes with a local/no-key provider.** Ollama, LM Studio and a custom OpenAI-compatible endpoint can run without a key. Hosted services such as Token Harbor, NVIDIA NIM, OpenRouter, Gemini and OpenAI require a working key. There is no loudness-only fallback: without a working AI provider, no clips are made. Add a key or local model for smarter moment, hook and topic selection.

### How is Unknown Clipper different from PeakCut?

Unknown Clipper is a PeakCut fork with Unknown Clipper naming and environment variables, a multi-key AI vault with automatic failover, a Discord bot, opt-in ClamAV/WARP setup and a minimal Compose app/bot/security setup. Core clipping, local speech, Arabic speech, caption handling and buffered review are shared with or extended from PeakCut rather than unique to this fork.

### Does Unknown Clipper support Roman Urdu, Roman Hindi, and Arabic captions?

It supports **Roman Urdu and Roman Hindi (Hinglish)** captions with word timings preserved, plus **Urdu-script** and Hindi-script caption options. It does **not** currently include a native Urdu speech-recognition model; the speech models are English, Arabic, Hindi and Russian. It supports **Arabic speech**, but Arabic clips currently produce **English captions by default**, not Arabic-script captions.

### How does multi-key AI failover work?

You can save multiple keys per provider and multiple providers. Unknown Clipper tests models, remembers which ones work, tries the active provider first and then saved fallbacks, and switches to the next working provider when one goes down. Adding or switching keys does not erase the other saved keys.

### Can I export clips to Premiere Pro or DaVinci Resolve?

Yes. Download **SRT** for captions, **FCPXML** for DaVinci Resolve/Final Cut, or **Premiere xmeml XML** for Premiere Pro/Final Cut Pro 7. Exports follow the saved cuts and use realigned timestamps. The XML references the raw clip's MP4 filename, not a server path; place that MP4 beside the export or update its path in your editor.

### Can AI agents control Unknown Clipper via MCP?

Yes, through the optional `mcp_server/` stdio server. Create a per-user token in **Settings → MCP access**, configure `UNKNOWN_CLIPPER_URL` and `UNKNOWN_CLIPPER_MCP_TOKEN`, then use the Claude Desktop/Cursor snippet above. Agents can check status, create/list/get jobs and export SRT; they cannot manage AI keys or provider settings.

### Are ClamAV and Cloudflare WARP required?

No. They are optional and installation is off by default. Enable `UNKNOWN_CLIPPER_AUTO_INSTALL_TOOLS=1` or run `sudo bash install-tools.sh` if you want them. Built-in video checks still apply without them, and ClamAV scanning is not infallible.

## Licence

MIT. Caption fonts in `studio/fonts/` are under the SIL Open Font License, except Luckiest Guy (Apache 2.0); the licence texts are in the same folder.

Unknown Clipper is a modified version of [PeakCut](https://github.com/haziqahmedqasmi/PeakCut) by Haziq Qasmi, under the MIT licence. The licence covers the code, not either project's name or logo.
