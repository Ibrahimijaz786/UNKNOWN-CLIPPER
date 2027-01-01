# UNKNOWN CLIPPER — Discord bot for Unknown Clipper

A Discord bot that watches your Unknown Clipper website and can even drive it:

- **/status** — is the site up? how many users are signed in / registered / active? jobs running? AI + disk health
- **/addjob** `<url>` — start a Unknown Clipper job from Discord (runs as *your* linked Unknown Clipper account)
- **/link** — get a 6-digit code, enter it on the website (Settings → Security → Discord) to link Discord ↔ Unknown Clipper
- **/unlink** — remove the link
- **/myjobs** — your latest Unknown Clipper jobs and their progress
- **/errors** — the latest clip failures, with Unknown Clipper's plain-English reason and tip
- **/ping**, **/help**
- **Automatic alerts** — new clip errors and website up/down events are posted to your admin channel as they happen; the bot's status line rotates live user/job numbers

Linking is safe: the code is shown only to you (in a private Discord reply), expires in 10 minutes, and jobs started through the bot go through exactly the same checks as jobs started on the website.

---

## Setup

### 1. Create the Discord bot

1. Go to <https://discord.com/developers/applications> → **New Application**, name it **UNKNOWN CLIPPER**.
2. Open the **Bot** tab → **Reset Token** → copy the token. **This is your `DISCORD_TOKEN` — keep it secret.**
   (No privileged intents are needed.)
3. Open **OAuth2 → URL Generator**:
   - Scopes: `bot` and `applications.commands`
   - Bot Permissions: **View Channel**, **Send Messages**, **Embed Links**
   - Copy the generated URL, open it, and invite the bot to your server.

### 2. Get the second token

The bot talks to your Unknown Clipper server with a private token. It has already been generated on your server — use the value provided with this bot delivery (it lives in `/root/data/bot.json` on the server; never post it publicly). **This is your `UNKNOWN_CLIPPER_BOT_TOKEN`.**

### 3. Run it on your panel (python egg)

1. Create a server with the **python generic** egg.
2. Upload `bot.py` and `requirements.txt` from this folder (or unzip the whole bundle).
3. Set the **Startup Command** to:
   ```
   pip install -r requirements.txt && python bot.py
   ```
   (If your panel already installs `requirements.txt` automatically, `python bot.py` alone is enough.)
4. In the panel **Variables** tab, set:
   | Variable | Value |
   |---|---|
   | `DISCORD_TOKEN` | from step 1 |
   | `UNKNOWN_CLIPPER_BOT_TOKEN` | from step 2 |
   | `UNKNOWN_CLIPPER_URL` | `https://unknownclipping.dpdns.org` |
   | `ADMIN_CHANNEL_ID` | ID of an admin-only channel for alerts (right-click channel → *Copy Channel ID*; enable **Developer Mode** in Discord settings first). Leave empty to disable auto-alerts. |
   | `GUILD_ID` | your server's ID (right-click server icon → *Copy Server ID*) — makes slash commands appear instantly |
| `ADMIN_ROLE_ID` | Discord role allowed to see ALL users' errors in `/errors` (optional; defaults to the server's admin role) |
5. **Start** the server. In the console you should see `Logged in as UNKNOWN CLIPPER…` and `Slash commands synced.`
6. In Discord, run **/status** — you should get the live site/users/jobs embed.

> Running it on your own machine instead? Copy `.env.example` to `.env`, fill it in, `pip install -r requirements.txt`, then `python bot.py`.

### 4. Link your account (one time, per user)

1. In Discord, run **/link** — the bot replies privately with a 6-digit code.
2. On the Unknown Clipper website: **Settings (gear) → Security → Discord** → enter the code → **Link Discord**.
3. Done: **/addjob**, **/myjobs** now act on your Unknown Clipper account.

---

## Commands

| Command | What it does |
|---|---|
| `/status` | Website up/down + response ms, users (total / signed-in / active this week / signups today), jobs running & waiting, clips rendering, live streams, AI provider + model, free disk |
| `/ping` | Bot latency |
| `/addjob <url> [warp]` | Start a job from a YouTube/Twitch/Kick link as your linked account (playlists/channels expand like the website) |
| `/link` | Get a fresh link code (valid 10 minutes) |
| `/unlink` | Remove your Discord ↔ Unknown Clipper link |
| `/myjobs` | Your latest jobs with status + progress, paginated (Prev/Next/Refresh buttons) |
| `/errors` | Your clip failures with reason + tip, paginated; members with the admin role see everyone's |
| `/job <job code>` | One job's status, progress and every clip (the code may be shortened when it matches only one job) |
| `/errorclip <job code>` | Just the failed clips of one job, with the plain-English reason + tip |
| `/help` | Command list |

**Automatic:** new clip errors → posted to `ADMIN_CHANNEL_ID` within ~60s (embeds include the video, clip, user email, error, why + tip). Website down → alert immediately, reminder every 15 min, recovery message when it's back. The bot's presence line rotates signed-in users / running jobs / your site address.

---

## Auto-update

The bot updates itself from GitHub. Every 30 minutes (and shortly after starting) it fetches the latest `bot.py` from the repo's `main` branch; when it differs from the running file it backs the current copy up to `bot.py.bak-<timestamp>` (keeping the last three), writes the new version, installs `requirements.txt` if it changed, posts a note to the admin channel (if set) and restarts itself in place. The downloaded file must look like `bot.py` and compile before anything is touched, and the bot never restarts more than once an hour. After the one manual redeploy that brings this feature in, future bot fixes only need a push to GitHub.

- Disable with `BOT_AUTO_UPDATE=0`.
- Point it at a fork or mirror with `UNKNOWN_CLIPPER_BOT_UPDATE_URL` (the raw `bot.py` URL; `requirements.txt` is fetched from the same place).

## Troubleshooting

- **Bot doesn't come online** — check the panel console: `Set DISCORD_TOKEN…` means Variables aren't set; a login error usually means a wrong/copied-with-spaces `DISCORD_TOKEN`.
- **Commands don't show in Discord** — set `GUILD_ID` and restart (global sync can take up to an hour). Make sure you invited the bot with the `applications.commands` scope.
- **“Bot token mismatch” / 401** — `UNKNOWN_CLIPPER_BOT_TOKEN` must match the server's token exactly (no quotes or spaces).
- **/addjob says “Not linked yet”** — run **/link** and finish on the website (Settings → Security → Discord) within 10 minutes.
- **No auto-alerts** — check `ADMIN_CHANNEL_ID` is the channel's ID (not the server's), and the bot role can view/send messages + embed links there.
- **Site shows OFFLINE but API answers** — the bot host may be blocked or slow reaching the site; `/status` still shows API numbers when available.

## Security notes

- Both tokens are passwords: anyone with `DISCORD_TOKEN` owns the bot; anyone with `UNKNOWN_CLIPPER_BOT_TOKEN` can act on linked accounts. Keep them in panel Variables only.
- Error alerts include user emails — post them only in an admin-only channel.
- Link codes expire in 10 minutes and are shown only to the requesting user.
