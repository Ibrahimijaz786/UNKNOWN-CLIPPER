# Changelog

All notable changes to Unknown Clipper are recorded here. Dates match the Git tags. For the
short, user-facing version of each release, see the [GitHub Releases](https://github.com/Ibrahimijaz786/UNKNOWN-CLIPPER/releases)
notes, which are generated from these entries.

## Unreleased

- Discord bot hardening: the background alert loops (new clip errors, site up/down, presence) now log and self-restart after a bad tick instead of dying silently; slash commands sync once per process instead of on every reconnect; a bot that starts while the site is down alerts immediately; `/status` and the presence line never show blank values; the seen-errors memory is capped; and the bot logs with timestamps instead of bare prints.
- Discord bot auto-update: hosted bots now check GitHub every 30 minutes (and shortly after starting), back up and install a newer `bot.py` themselves — including changed requirements — then restart in place, so bot fixes no longer need a manual redeploy. Disable with `BOT_AUTO_UPDATE=0`.
- Discord bot: new `/job` and `/errorclip` commands inspect a job by its code — status, progress, every clip, and (for `/errorclip`) just the failed clips with their plain-English reason and tip. `/myjobs` gains progress bars and `/status` shows the app version. Backed by a small `GET /api/bot/job-inspect` endpoint.
- Discord bot v1.3.0: the hosted bot's custom build (paginated `/myjobs` and `/errors` with buttons, admin-role-scoped `/errors`) merged with the latest upstream bot (loop hardening, self-update, `/job`, `/errorclip`, progress bars) — customizations kept, and the merged file is now the upstream `bot.py`, so hosted bots auto-update safely from here on.
- Discord bot v1.3.1: startup hardening for hosted panels — tolerates runners that execute the file without `__file__`, accepts `DISCORD_BOT_TOKEN`/`TOKEN` and `UC_BOT_TOKEN` as alternative panel variable names, and reports a rejected token or a missing privileged intent as a plain error message instead of a traceback.
- Failed clips now have a Retry button right on their card, so a clip that could not be made can be re-made without opening it first. Update notices now reach every signed-in user (non-admins get a plain Refresh button in place of the Admin → Updates link), the "update ready" pop-up is shown only once per release instead of on every reload, and the admin dashboard Clipping policy menu has its shield icon again.
- B-roll auto-approve setting (Settings → B-roll): when on, clips get B-roll and zoom ideas automatically — before their first render, when you press Suggest B-roll (now auto-approved and re-rendered for you), or when you open a finished clip — instead of nothing being suggested until you ask. Off (the default), the Studio flow stays manual: you press Suggest B-roll, approve what you like, and re-render.
- Admin panel (Clipping policy tab): a Daily posting limit control (1–20 posts per day) — applying it sets the limit and Auto Schedule on every account, makes it the default for new accounts, and re-times everyone's waiting posts. The built-in default is now 10 a day (was 3).
- **Auto Schedule now honours the daily limit.** The best-hours picker asks the AI for as many well-spread hours as the day's limit (10 by default now) and pads short or bunched answers from an even spread instead of a fixed three a day, so raising the limit in Admin → Clipping policy actually posts more per day.

## 1.4.5 — 2027-01-01

- Jobs no longer fail with "The AI is not set up for this account" when the account has a key: the Clips scoring, cutting and verification batches now keep the job's account context on their worker threads (their AI keys are per account).

- Instagram posting: when a public HTTPS address is configured, posts now use the signed public-URL upload (Instagram fetches the file itself) instead of always using the resumable-bytes upload through the proxy, which Instagram rejects with a 400 on some apps.
- When every AI attempt fails, the job's error now includes the provider's actual last error (rate limit, quota, auth…) instead of a generic message, and AI-outage retries spread over about 30 minutes instead of about 1 minute.

- Long-video jobs download their audio only once: the downloaded audio is kept while the job is unfinished and reused on every retry and restart (it used to be deleted after transcription, so each retry of a big video fetched it again — about 1.3 GB per attempt on a 24-hour stream), and dropped when the job completes.

- What's new pop-up: always shows the current release's cards under the current version (it replayed the oldest unseen backlog — 1.2 cards on a 1.4.4 install); the "update ready" notice now retries after another pop-up closes instead of being swallowed.

## 1.4.4 — 2026-12-30

- YouTube cookies box: the grey hint text disappears when the box is clicked and returns when it is left empty; writing or pasting autosaves (600 ms debounce) with an honest status line — half-finished JSON waits quietly instead of erroring, the "N cookies saved" note updates without a reload, and loading a JSON/TXT file saves immediately.

- Documentation and discoverability overhaul: the "Professional AI clipping. Ordinary hardware."
  positioning, an unmeasured hardware tier table, a reproducible benchmark runner
  (`benchmarks/`), a clip-quality eval harness (`evals/`), GitHub issue/PR templates and CI
  workflows (`.github/`), and this changelog. No runtime behaviour changes.

## 1.4.3 — 2026-12-30

- Refreshing or opening a direct link to any settings page (YouTube cookies, MCP access,
  Auto Schedule included) now lands on that page instead of bouncing to Home.

## 1.4.2 — 2026-12-30

- Pasting or loading copied page HTML into the YouTube cookies box is refused and cleared,
  on the page and on the server, instead of filling the box with markup. Previously saved
  cookies are never replaced by a bad paste.

## 1.4.1 — 2026-12-30

- Settings → YouTube cookies now autosaves on paste/load with a visible "Saved N cookies"
  status.
- Admin → Updates shows the real version and the latest commit it last saw, and says when
  GitHub could not be checked instead of claiming everything is up to date.
- Fixes: Discover Follow no longer crashes during setup; uploaded clip music survives
  word-by-word Studio edits; Auto style waits for a real frame/thumbnail before choosing.

## 1.4 — 2026-12-30

- Follow-the-speaker layout (ready-made **Stand-up** style) that glides the vertical frame
  after a moving speaker, shot by shot.
- **Auto** brand kit: the AI looks at frames spread across the video (or its thumbnail) and
  picks the ready-made look that suits it; anything going wrong falls back to the usual look.
- Per-clip background music: upload your own song or pick a built-in free-to-use (CC0) track
  and set volume, ducking, start point and fades.
- Russian speech recognition (GigaAM v3 model, downloaded only when asked for) with Cyrillic
  captions, and Vietnamese caption support.

## 1.3 — 2026-12-30

- Context-aware viral scoring: moments are judged in context (story, argument, surprising
  fact, emotional beat) across their whole arc and scored on hook, pacing, completeness,
  standalone, payoff, emotion and novelty; the clip score is the weighted composite of that
  breakdown, and repeated tellings are filtered by transcript similarity as well as time overlap.
- B-roll & visual storytelling: the Studio's **Suggest B-roll** proposes contextual zooms,
  emphasis punch-ins, transitions and B-roll ideas with search queries. Nothing is inserted
  until the owner approves an idea (and attaches media for B-roll) and re-renders.
- Per-provider AI model routing: models are dispatched as (provider, model) pairs, so the same
  model id saved under two services always uses that service's own key; the AI page's model
  map flags duplicate model names and incomplete setups.

## 1.2 — 2026-12-30

- Per-user MCP access: every signed-in user can create a token under **Settings → MCP access**
  for the optional `mcp_server/` stdio server (status, clip jobs, SRT export). The raw token is
  shown once; only its SHA-256 hash is stored.

## 1.1 — 2026-12-29

- Tagged release of the Unknown Clipper fork (see git history and the `v1.1` tag for the full
  change list).

## 1.0 — 2026-12-29

- First tagged Unknown Clipper release: a PeakCut fork with Unknown Clipper naming and
  environment variables, a multi-key AI provider vault with automatic failover, a Discord bot,
  opt-in ClamAV/Cloudflare WARP server tools, and a minimal Docker Compose deployment
  (app/bot/security profiles). Core clipping, local speech-to-text, Arabic speech, caption
  handling and buffered review are shared with or extended from PeakCut.
