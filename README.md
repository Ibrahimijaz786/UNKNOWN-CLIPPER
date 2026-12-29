# Unknown Clipper

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)

Turn long videos and live streams into captioned vertical clips, ready to post. Free and open source: run it on your own computer or server, with your own AI key.

Paste a YouTube, Twitch or Kick link (or upload a file) and Unknown Clipper finds the moments worth clipping, cuts them to 9:16, adds word-by-word captions and a hook, and can post them to your connected accounts. It can also record a creator's live stream and clip the highlights while the stream is still running.

Unknown Clipper is developed from [PeakCut](https://github.com/HaziqQasmi/peakcut) (MIT licence, see Licence below) — renamed, secured, and extended with automatic server-tool setup, upload malware scanning, a multi-key AI vault with automatic switching, a Discord bot, and one-click updates.

## What it does

- **Clips from any video.** Transcribes the audio, asks an AI which moments would hold a stranger's attention, and renders each one with captions in one of 10 ready-made styles, or a style of your own. Let it decide how many clips, how long and how good, or set that yourself, and tell the AI in your own words what to look for.
- **Layouts for every video.** Fill the screen, split two people, game with the facecam on top, or follow the speaker.
- **Fix it by hand.** Mark a part of the video to clip it yourself, re-trim a clip in seconds, or open it in the Studio for cuts, text and music.
- **Live clipping.** Records a stream into a rolling buffer and clips as it happens, using loudness, chat activity and the transcript. Clip any part from the live timeline, or pause the AI while the stream keeps recording.
- **Several languages.** Hears English and Arabic (with more speech models available). Captions can be translated into many languages — including Roman Urdu and Roman Hindi — with fonts for Urdu, Hindi, Cyrillic and Vietnamese.
- **Workspaces per creator.** Channels, clip settings, posting rules and an activity log for each creator you clip.
- **Posting.** Connect your own YouTube, Instagram and TikTok developer apps and post finished clips by hand, on a schedule, or by itself as they are made — with spacing and daily caps (see Posting your clips). Auto Schedule can also pick the best hours for your audience.
- **Discord bot.** See whether the site is up, start jobs, and get error alerts in Discord (`bot/` folder).
- **Server tools set themselves up.** On a Linux server the first start downloads ClamAV 1.5.5 and Cloudflare WARP by itself (see Server tools below).
- **No sign-in on your own computer.** It opens straight into the dashboard. On a shared server, switch accounts on (`UNKNOWN_CLIPPER_ACCOUNTS=1`) for email or Google sign-in and an admin dashboard.
- **Your own AI — with room for many keys.** Gemini, OpenAI, Grok, Groq, OpenRouter, Claude, DeepSeek, Mistral, NVIDIA, TokenHarbor, a local model through Ollama, or anything that speaks the OpenAI chat format. Keep several keys per service: Unknown Clipper tests each key's models once, remembers which ones work, and switches to the next working provider by itself when one goes down. A working AI key is needed: without one, no clips are made.

## Buffered quality review (optional)

Off by default. Turn it on for a streamer under their settings, How the AI decides. Instead of reacting to jumps and phrases, Unknown Clipper waits for a batch of 10 to 15 minutes, looks at frames and the transcript together, and makes at most one clip, only when two checks approve it. Many batches give no clip. It uses your own score, length and clips-per-hour settings. It needs an AI model that can look at pictures, and sends frames of the stream to your AI service, which usually costs more per check than words alone. The AI sees still frames, not video, so it can miss quick or quiet moments. A moment already clipped by hand is not clipped again.

## Quick start

You need Python 3.10 or newer and ffmpeg. On Windows: `winget install Gyan.FFmpeg`. On a Mac: `brew install ffmpeg`. On Linux: `sudo apt install ffmpeg`. Unknown Clipper finds ffmpeg by itself and tells you in the dashboard if it is missing.

Put Unknown Clipper in a short folder that stays put: `C:\unknown-clipper` on Windows, `~/unknown-clipper` on a Mac or Linux. Not inside a temporary folder or an AI assistant's workspace: those get cleaned up, and on Windows a folder that deep stops the speech model from loading (Windows can't open files whose full path is over 260 characters).

On Windows:

```
git clone https://github.com/Ibrahimijaz786/UNKNOWN-CLIPPER.git C:\unknown-clipper
cd C:\unknown-clipper
```

On a Mac or Linux:

```
git clone https://github.com/Ibrahimijaz786/UNKNOWN-CLIPPER.git ~/unknown-clipper
cd ~/unknown-clipper
pip install -r requirements.txt
```

(Install the requirements on Windows too, in the folder you cloned.)

Start the server:

```
python -m studio.server
```

The first start downloads the speech model by itself (about 480 MB, once). On a Linux server with apt, the first start also installs the server tools by itself in the background — ClamAV 1.5.5 and Cloudflare WARP (see Server tools below); that needs root or passwordless sudo once.

Open http://127.0.0.1:8765. There is no sign-in: it opens straight into the dashboard. Open the AI page (the AI card at the bottom of the sidebar), choose your AI service, paste your key and press Save and test (see Choose your AI).

Running it for other people? Set `UNKNOWN_CLIPPER_ACCOUNTS=1` in `.env` before exposing it: everyone then signs in with email or Google, and each person only sees their own videos, clips and accounts. Put it behind HTTPS (for example a reverse proxy with a certificate) on any public address.

## Choose your AI

Unknown Clipper needs a chat model that can return JSON. The easy way is in the dashboard: the AI page. Pick the service, paste your key, press Find models to choose from the service's own list, then Save and test. The key is kept in the data folder on your machine and is never shown again.

You can keep **more than one key per service** and keys for several services at once. When a key is first added, Unknown Clipper tests the service's models with it once and remembers which ones actually work — the model lists only ever offer models your keys can really use. If the chosen service goes down, Unknown Clipper switches to the next working one by itself. Switching services never deletes another service's saved keys.

If you prefer a file (or run a server), the same three things can go in `.env`. What is saved in the dashboard wins:

```
UNKNOWN_CLIPPER_AI_PROVIDER=gemini
UNKNOWN_CLIPPER_AI_MODELS=gemini-3.5-flash-lite,gemini-3.1-flash-lite
UNKNOWN_CLIPPER_AI_KEY=your-key-here
```

Which Gemini model. Older models may be refused for new keys: on the AI page, press Find models to see what yours can use.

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
| `together`, `fireworks`, `cerebras`, `nvidia` | Hosted open models | each service's own site |
| `moonshot`, `qwen` | Kimi, Qwen | each service's own site |
| `lmstudio` | A model on your own machine, no key | https://lmstudio.ai |
| `ollama` | A model on your own machine, no key | https://ollama.com |
| `custom` | Any OpenAI-compatible address: also set `UNKNOWN_CLIPPER_AI_BASE_URL` | |

`UNKNOWN_CLIPPER_AI_MODELS` is the model id exactly as the service names it. Model names change often, so check the service's current list. Several ids separated by commas are tried in order, which gives you a fallback.

A fast, inexpensive model is the right choice. A one-hour video is read in about four requests.

You pay the AI service directly for what you use. The AI page in the app shows how many requests and tokens each video took.

Speech to text does not use the AI service. It runs on your own machine, so audio never leaves it.

## Videos in Arabic

Unknown Clipper hears English by default. To clip videos in Arabic, add the Arabic speech model once in Settings → Speech models (about 107 MB), or choose Arabic under Options when adding a video and Unknown Clipper offers to download it. Set a creator's language on their Setup page so their live recordings use it too. It understands Modern Standard Arabic and everyday dialects, and the AI turns English words said in between back into English. Captions on the clips are in English.

## Settings

Everything is set through environment variables, normally in a `.env` file next to this README. `.env.example` lists every setting. The ones that matter first:

| Setting | What it is for |
| --- | --- |
| `UNKNOWN_CLIPPER_AI_PROVIDER`, `UNKNOWN_CLIPPER_AI_MODELS`, `UNKNOWN_CLIPPER_AI_KEY` | The AI that picks clips and writes titles (or set it in the dashboard) |
| `UNKNOWN_CLIPPER_ACCOUNTS` | `1` makes everyone sign in. Use it on any server other people can reach |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Connecting YouTube (and Sign in with Google). Or save them on Settings → Connected apps |
| `UNKNOWN_CLIPPER_SMTP_HOST`, `UNKNOWN_CLIPPER_SMTP_USER`, `UNKNOWN_CLIPPER_SMTP_PASSWORD`, `UNKNOWN_CLIPPER_MAIL_FROM` | Confirmation and password emails |
| `UNKNOWN_CLIPPER_DATA` | Where videos, clips and the database are kept (default `./data`) |
| `UNKNOWN_CLIPPER_AUTO_INSTALL_TOOLS` | `0` turns off the automatic ClamAV/WARP install on Linux servers |
| `UNKNOWN_CLIPPER_UPDATE_CHECK` | `0` turns off the update check on GitHub |
| `UNKNOWN_CLIPPER_YT_COOKIES` | Optional: path to a cookies file for age-gated/restricted YouTube videos. Keep the file private and never commit it |

`.env`, the secrets folder and all user data are ignored by git. Keep keys there, never in the code.

## Posting your clips

Unknown Clipper can post finished clips for you, by hand, on a schedule, or by itself as they are made. You connect your own developer app for each network once, and people then connect their accounts with one click. In Settings → Connected apps, press Set up on each platform and follow the steps shown, or put the keys in `.env` (see `.env.example`):

| Network | Where to make the app | Keys in `.env` |
| --- | --- | --- |
| YouTube | Google Cloud console | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` |
| Instagram | Meta for Developers | `UNKNOWN_CLIPPER_IG_APP_ID`, `UNKNOWN_CLIPPER_IG_APP_SECRET`, `UNKNOWN_CLIPPER_IG_CONFIG_ID` |
| TikTok | TikTok for Developers | `UNKNOWN_CLIPPER_TIKTOK_CLIENT_KEY`, `UNKNOWN_CLIPPER_TIKTOK_CLIENT_SECRET` |

Until each network reviews your app, uploads may stay private and only test accounts can connect. Instagram fetches each clip from your server, so it needs Unknown Clipper on a public https address.

Good to know:

- **YouTube sign-ins and the 7-day rule.** If your Google app's OAuth consent screen is still in **Testing** mode, Google ends every saved sign-in after **7 days**, and uploads start failing until the channel is connected again. Publish the app (Google Cloud Console → APIs & Services → OAuth consent screen → **Publish app**, moving it to production) and sign-ins stop expiring. Unknown Clipper marks channels whose sign-in has ended with a "Reconnect needed" note, waiting posts recover by themselves once the channel is reconnected, and clips that already failed only because of the dead sign-in are put back to waiting automatically.
- Posts go out through the same checks as jobs started in the app, including the upload checks below.

## Server tools: ClamAV 1.5.5 and Cloudflare WARP, installed automatically

On a Linux server (apt-based), the first start downloads two server tools by itself, in the background, and repeats whenever one goes missing:

- **ClamAV 1.5.5** (the pinned version, or your distro's where 1.5.5 is not offered) for virus-scanning uploads, including a one-time download of its signatures.
- **Cloudflare WARP**, used automatically when YouTube blocks this server's own address, so downloads keep working.

It needs root or passwordless sudo, apt and network access once. To do it by hand instead, run `sudo bash install-tools.sh`. To turn the automatic install off, set `UNKNOWN_CLIPPER_AUTO_INSTALL_TOOLS=0`. On Windows and Mac this step is skipped — install ClamAV/WARP yourself there if you want them.

How the scanning works:

- **No ClamAV daemon is left running.** The standalone scanner runs only when someone uploads a file, scans that one file, then closes. Its signatures refresh at most weekly, during a check, when they are older than seven days.
- **Uploads are checked before they are kept:** known program/archive headers are refused outright, the file must really be the video kind its name claims (checked with ffprobe, including at the end of chunked uploads), and it must contain a real video stream. Non-admin uploads then also get the ClamAV scan; a file ClamAV flags is refused and deleted. The admin account's own uploads skip the ClamAV step; the built-in video checks still apply to them.
- Honest limit: ClamAV reads files the way its engine parses them, so a payload hidden inside a genuinely valid video container can slip past it (disguised programs and fake videos cannot). Treat uploads from people you don't trust accordingly.

## Discord bot

The `bot/` folder contains a Discord bot for Unknown Clipper: `/status` (is the site up, how many users, job and AI health), `/addjob <url>` (start a job from Discord as your linked account), `/link` and `/unlink` (link your Discord account to your Unknown Clipper account with a 6-digit code), `/myjobs`, `/errors` (latest clip failures in plain English), `/ping` and `/help`, plus automatic alerts to your admin channel when clips fail or the site goes down. Setup steps are in `bot/README.md`.

## Gaming streams: the facecam

For a streamer with a webcam on screen, choose the Gameplay + facecam layout in your style (Styles). The game then fills the whole vertical clip and the streamer's webcam is cut out of the stream and placed over it, so viewers see the play and the reaction at once.

Unknown Clipper finds the webcam by itself, wherever the streamer put it: any corner, halfway down either side, along the top or bottom, with a margin round it, or a phone held upright. When no webcam is found, the game simply fills the screen. By default the webcam sits flush against the left edge, clear of the like, comment and share buttons on the right of Shorts, Reels and TikTok, of the account name and description along the bottom, and of the heading and captions.

## Admins

This only matters with accounts switched on (`UNKNOWN_CLIPPER_ACCOUNTS=1`); without them you are the owner and can do everything. An account is an admin only when the database says so. No email address is special in the code and no web request can change a role. Do it on the machine that runs Unknown Clipper:

```
python -m studio.admin grant you@example.com
```

`revoke` and `list` work the same way. The admin dashboard is at `/admin` and answers "not found" to everyone else.

## How it is built

| Part | What it is |
| --- | --- |
| `studio/` | The server: FastAPI, the clip pipeline, live recording, accounts |
| `studio/ai.py` | The only file that talks to an AI service. Add a provider here |
| `web/` | The pages: landing, sign-in, the app, the admin dashboard (plain HTML, CSS and JavaScript, no build step) |
| `bot/` | The Discord bot |

Video work is done with ffmpeg and yt-dlp. Speech is transcribed with sherpa-onnx and NVIDIA's Parakeet model (English) and FastConformer Arabic model, both released by NVIDIA under the Creative Commons Attribution 4.0 licence (CC-BY-4.0). The Arabic model was converted for sherpa-onnx with `tools/export_arabic_model.py`. Caption fonts are under the SIL Open Font License (see `studio/fonts/`). Data is kept per user: accounts in the database, videos and clips in each user's own folder.

## Where your videos and clips are kept

Everything Unknown Clipper keeps is in one folder: videos, clips, recordings, creators, settings and the speech model. By default it is the `data` folder inside Unknown Clipper; Settings → Storage shows the folder and how much room its drive has. To keep it elsewhere, set `UNKNOWN_CLIPPER_DATA` in `.env` to another folder and restart. If the drive is nearly full, Unknown Clipper says so and stops taking new videos until there is room.

## Updating

Unknown Clipper checks GitHub once a minute while it runs. When a newer version is out, the dashboard shows a notice within a minute or two (no restart needed), with the version (from the `VERSION` file) and what changed. Press **Update now** on the notice to install it in place, or switch on Settings → Updates → Update automatically (off by default). It waits until nothing is recording or being made, and keeps the old version if the new one can't start.

Changed Unknown Clipper's code yourself? It still updates: your changes are saved first and put back on top of the new version. If they don't fit, or Unknown Clipper can't start with them, it runs the new version without them and the dashboard tells you where they are. Your `.env`, keys and clips are not touched. Only the two commit ids are sent to GitHub; set `UNKNOWN_CLIPPER_UPDATE_CHECK=0` to turn the check off.

Prefer the terminal? `git pull && pip install -r requirements.txt` in the Unknown Clipper folder, then restart it.

## How it behaves under load

The page asks the server one small question every few seconds. When nothing has changed, the answer comes straight from memory. Each person's videos wait in their own line and the lines take turns, so one person cannot hold everyone up. The server measures its own processor, memory and disk every second; extra work starts only while there is room, waits briefly when it is nearly full, and continues the moment it frees up. There are no limits on upload size, video length, recordings, creators or storage unless you set them in `.env`. Request sizes are always capped, so junk can't fill the memory, and uploads are virus-checked as described above.

## Security

With sign-in off, Unknown Clipper listens on this computer only (127.0.0.1), refuses changes sent by other websites, and only answers to its own address. Do not expose it to the internet that way: turn accounts on.

Passwords are stored only as salted scrypt hashes. Sessions are random tokens stored hashed; cookies are HTTP-only. Every route works out who is asking from the session, never from the request, so users only reach their own data. Only known video sites are fetched, and text from videos is treated as data when it is shown to the AI. Found a problem? Please report it privately to the maintainers instead of opening a public issue.

## Using it responsibly

Clip videos you made, or have permission to use. You are responsible for the rights to what you download, clip and post, and for following the terms of the sites you fetch from and post to.

## Licence

MIT. Caption fonts in `studio/fonts/` are under the SIL Open Font License, except Luckiest Guy (Apache 2.0); the licence texts are in the same folder.

Unknown Clipper is a modified version of PeakCut by Haziq Qasmi, under the MIT licence. The licence covers the code, not either project's name or logo.
