"""UNKNOWN CLIPPER — Discord bot for Unknown Clipper.

Slash commands:
  /status   website up/down, users signed in, jobs running, AI + disk
  /ping     bot latency
  /addjob   start an Unknown Clipper job from a video link (acts as your linked account)
  /link     get a 6-digit code to link your Discord account to Unknown Clipper
  /unlink   remove the link
  /myjobs   your Unknown Clipper jobs
  /errors   latest clip errors reported by Unknown Clipper
  /job      inspect one job by its code: status, progress, clips
  /errorclip errors in one job's clips, by job code
  /help     this list

Background: posts new clip errors and up/down alerts to ADMIN_CHANNEL_ID (if set),
and rotates the bot's status line with live numbers. It also updates itself from GitHub
when a new bot.py is pushed (BOT_AUTO_UPDATE=0 disables; see README "Auto-update").

Configuration (environment variables, or a .env file beside bot.py):
  DISCORD_TOKEN       (required) bot token from discord.com/developers
  UNKNOWN_CLIPPER_BOT_TOKEN   (required; legacy PEAKCUT_BOT_TOKEN also accepted) token from the Unknown Clipper server (/root/data/bot.json)
  UNKNOWN_CLIPPER_URL         default https://unknownclipping.dpdns.org (legacy PEAKCUT_URL also accepted)
  ADMIN_CHANNEL_ID    channel id for error + up/down alerts (optional)
  GUILD_ID            your Discord server id — commands appear instantly (optional;
                      without it commands sync globally, which can take up to an hour)
  BOT_AUTO_UPDATE=0   disable self-update from GitHub (default on)
  UNKNOWN_CLIPPER_BOT_UPDATE_URL  raw bot.py URL to update from (forks/private mirrors)
"""
import asyncio
import hashlib
import logging
import os
import re
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import quote

# tiny .env loader (panel Variables are the normal way; this is for running locally)
_env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.exists(_env_path):
    for _ln in open(_env_path):
        _ln = _ln.strip()
        if _ln and not _ln.startswith("#") and "=" in _ln:
            _k, _v = _ln.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("unknown-clipper-bot")

TOKEN = os.environ.get("DISCORD_TOKEN", "").strip()
BOT_TOKEN = (os.environ.get("UNKNOWN_CLIPPER_BOT_TOKEN") or os.environ.get("PEAKCUT_BOT_TOKEN", "")).strip()
BASE = (os.environ.get("UNKNOWN_CLIPPER_URL") or os.environ.get("PEAKCUT_URL") or "https://unknownclipping.dpdns.org").rstrip("/")
_admin_id = (os.environ.get("ADMIN_CHANNEL_ID") or "").strip()
ADMIN_CHANNEL_ID = int(_admin_id) if _admin_id.isdigit() else 0
GUILD_ID = os.environ.get("GUILD_ID", "").strip()
GUILD = discord.Object(id=int(GUILD_ID)) if GUILD_ID.isdigit() else None

BOT_VERSION = "1.2.0"
UPDATE_URL = (os.environ.get("UNKNOWN_CLIPPER_BOT_UPDATE_URL") or
              "https://raw.githubusercontent.com/Ibrahimijaz786/UNKNOWN-CLIPPER/main/bot/bot.py").strip()
AUTO_UPDATE = (os.environ.get("BOT_AUTO_UPDATE") or "1").strip().lower() not in ("0", "off", "no", "false")
_BOT_PATH = Path(__file__).resolve()

if not TOKEN or not BOT_TOKEN:
    raise SystemExit("Set DISCORD_TOKEN and UNKNOWN_CLIPPER_BOT_TOKEN (legacy PEAKCUT_BOT_TOKEN also works; panel Variables or a .env file). See README.md.")

HEADERS = {"X-Bot-Token": BOT_TOKEN}
_session = None


def _get_session() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(headers=HEADERS)
    return _session


class ApiError(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status
        self.detail = detail


async def api(method, path, timeout=30, **kw):
    try:
        async with _get_session().request(method, BASE + path, timeout=aiohttp.ClientTimeout(total=timeout), **kw) as r:
            try:
                data = await r.json(content_type=None)
            except Exception:
                data = None
            if r.status >= 400:
                detail = data.get("detail") if isinstance(data, dict) else None
                raise ApiError(r.status, str(detail or f"HTTP {r.status}"))
            return data if isinstance(data, dict) else {}
    except ApiError:
        raise
    except Exception as e:  # network down etc.
        raise ApiError(0, f"can't reach Unknown Clipper ({type(e).__name__})") from e


def trunc(s, n=200):
    s = str(s or "")
    return s if len(s) <= n else s[: n - 1] + "…"


def num(v):
    """A status-API number for display: the value, or '?' when the server left it out (never a bare None)."""
    return "?" if v is None else v


_status_cache = {"at": 0, "data": None}


async def unknown_clipper_status():
    if _status_cache["data"] and time.time() - _status_cache["at"] < 30:
        return _status_cache["data"]
    data = await api("GET", "/api/bot/status", timeout=25)
    _status_cache.update(at=time.time(), data=data)
    return data


async def site_ping():
    """(up, milliseconds) for the public login page, seen from this bot's host."""
    t0 = time.perf_counter()
    try:
        async with _get_session().get(BASE + "/login", timeout=aiohttp.ClientTimeout(total=15)) as r:
            return r.status == 200, round((time.perf_counter() - t0) * 1000)
    except Exception:
        return False, 0


def _progress_bar(p, cells=10):
    try:
        frac = max(0.0, min(1.0, float(p or 0)))
    except (TypeError, ValueError):
        frac = 0.0
    full = round(frac * cells)
    return "▓" * full + "░" * (cells - full) + f" {round(frac * 100)}%"


def _error_clips(data):
    return [c for c in (data.get("clips") or []) if isinstance(c, dict) and c.get("status") == "error"]


async def _fetch_job_inspect(job_id):
    return await api("GET", f"/api/bot/job-inspect?job_id={quote(str(job_id).strip())}", timeout=30)


intents = discord.Intents.default()
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)

COL = 0xF59E0B
EMOJI = {"done": "✅", "running": "🏃", "queued": "🕐", "error": "🔴", "rendering": "🎬"}


def not_linked_embed():
    return discord.Embed(
        title="🔗 Not linked yet",
        description=("Run **/link** to get a 6-digit code, then enter it on the Unknown Clipper website:\n"
                     "**Settings (gear) → Security → Discord → Link code**. "
                     "After that I can act on your Unknown Clipper account."),
        color=COL)


@tree.command(name="status", description="Is the Unknown Clipper website up? How many users and jobs?", guild=GUILD)
async def cmd_status(interaction: discord.Interaction):
    await interaction.response.defer()
    up, ms = await site_ping()
    emb = discord.Embed(title="Unknown Clipper status", color=0x22C55E if up else 0xEF4444)
    emb.add_field(name="Website", value=f"{'🟢 Online' if up else '🔴 **OFFLINE**'} ({ms} ms)" if up else "🔴 **OFFLINE**", inline=False)
    try:
        s = await unknown_clipper_status()
        emb.add_field(name="Users", value=f"Total **{num(s.get('users_total'))}** · signed-in now **{num(s.get('users_signed_in'))}** · "
                                          f"active this week **{num(s.get('users_active_7d'))}** · signups today **{num(s.get('signups_today'))}**", inline=False)
        emb.add_field(name="Jobs", value=f"🏃 running **{num(s.get('jobs_running'))}** · 🕐 waiting **{num(s.get('jobs_waiting'))}** · "
                                         f"🎬 clips rendering **{num(s.get('clips_making'))}** · 🔴 live now **{num(s.get('live_now'))}**", inline=False)
        emb.add_field(name="Server", value=f"AI: {s.get('ai_provider') or '?'} — {trunc(s.get('ai_model'), 60)}"
                                           f"{' ✅' if s.get('ai_ready') else ' ❌'} · disk free **{num(s.get('disk_free_gb'))} GB** · app v{s.get('release') or '?'}", inline=False)
    except ApiError as e:
        emb.add_field(name="API", value=f"⚠️ status API error: {trunc(e.detail, 150)}", inline=False)
    await interaction.followup.send(embed=emb)


@tree.command(name="ping", description="Bot latency", guild=GUILD)
async def cmd_ping(interaction: discord.Interaction):
    await interaction.response.send_message(f"🏓 {round(client.latency * 1000)} ms · bot v{BOT_VERSION}", ephemeral=True)


@tree.command(name="addjob", description="Start an Unknown Clipper job from a video link (acts as your linked account)", guild=GUILD)
@app_commands.describe(url="Full YouTube, Twitch or Kick video link", warp="Download through WARP (default off)")
async def cmd_addjob(interaction: discord.Interaction, url: str, warp: bool = False):
    await interaction.response.defer(ephemeral=True)
    try:
        data = await api("POST", "/api/bot/jobs", timeout=120,
                         json={"discord_id": str(interaction.user.id), "url": url, "options": {"warp": warp}})
    except ApiError as e:
        if e.status == 404 and "not_linked" in e.detail:
            await interaction.followup.send(embed=not_linked_embed(), ephemeral=True)
        elif e.status == 401:
            await interaction.followup.send("⚠️ Bot token mismatch — tell the admin to check UNKNOWN_CLIPPER_BOT_TOKEN.", ephemeral=True)
        else:
            await interaction.followup.send(f"⚠️ Unknown Clipper: {trunc(e.detail, 300)}", ephemeral=True)
        return
    jobs = data.get("jobs") or ([data["job"]] if data.get("job") else [])
    if not jobs:
        await interaction.followup.send("Unknown Clipper accepted the job — run /myjobs here to watch it.", ephemeral=True)
        return
    emb = discord.Embed(title="🎬 Job started on Unknown Clipper", color=0x22C55E)
    for j in jobs[:5]:
        emb.add_field(name=trunc(j.get("title") or j.get("id"), 90), inline=False,
                      value=f"{EMOJI.get(j.get('status'), '•')} {j.get('status')} · {trunc(j.get('stage'), 80)}\n"
                            f"Use **/myjobs** here or open Unknown Clipper to watch it.")
    await interaction.followup.send(embed=emb, ephemeral=True)


@tree.command(name="link", description="Link your Discord account to your Unknown Clipper account", guild=GUILD)
async def cmd_link(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    try:
        cur = await api("GET", f"/api/bot/linked?discord_id={interaction.user.id}", timeout=20)
        if cur.get("linked"):
            await interaction.followup.send(f"✅ Already linked to **{cur.get('email')}**. "
                                            f"Use /unlink if you want to change that.", ephemeral=True)
            return
        data = await api("POST", "/api/bot/link/start", timeout=20,
                         json={"discord_id": str(interaction.user.id), "discord_name": str(interaction.user)})
    except ApiError as e:
        await interaction.followup.send(f"⚠️ Unknown Clipper: {trunc(e.detail, 200)}", ephemeral=True)
        return
    try:
        mins = max(1, round(int(float(data.get('expires_in') or 600)) / 60))
    except (TypeError, ValueError):
        mins = 10
    emb = discord.Embed(title="🔗 Link your Unknown Clipper account", color=COL)
    emb.description = (f"Your 6-digit code:\n\n# {data.get('code')}\n\n"
                       f"Now open Unknown Clipper → **Settings (gear) → Security → Discord**, enter the code and press "
                       f"**Link Discord**. Valid {mins} minutes. "
                       "Keep it secret — whoever enters it links *their* website account to *this* Discord profile.")
    await interaction.followup.send(embed=emb, ephemeral=True)


@tree.command(name="unlink", description="Remove the link between your Discord and Unknown Clipper accounts", guild=GUILD)
async def cmd_unlink(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    try:
        data = await api("POST", "/api/bot/unlink", timeout=20, json={"discord_id": str(interaction.user.id)})
    except ApiError as e:
        await interaction.followup.send(f"⚠️ Unknown Clipper: {trunc(e.detail, 200)}", ephemeral=True)
        return
    await interaction.followup.send("🔓 Unlinked. Run /link any time to link again." if data.get("ok")
                                    else "You weren't linked.", ephemeral=True)


@tree.command(name="myjobs", description="Your latest Unknown Clipper jobs", guild=GUILD)
async def cmd_myjobs(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    try:
        data = await api("GET", f"/api/bot/jobs?discord_id={interaction.user.id}", timeout=30)
    except ApiError as e:
        await interaction.followup.send(f"⚠️ Unknown Clipper: {trunc(e.detail, 200)}", ephemeral=True)
        return
    if not data.get("linked"):
        await interaction.followup.send(embed=not_linked_embed(), ephemeral=True)
        return
    jobs = data.get("jobs") or []
    if not jobs:
        await interaction.followup.send("No jobs yet — try **/addjob** with a video link.", ephemeral=True)
        return
    emb = discord.Embed(title="🎬 Your Unknown Clipper jobs", color=COL,
                        description=f"Account: {data.get('email')}")
    for j in jobs[:5]:
        when = f" · <t:{int(j['created'])}:R>" if j.get("created") else ""
        emb.add_field(name=trunc(j.get("title") or j.get("id"), 90), inline=False,
                      value=f"{EMOJI.get(j.get('status'), '•')} **{j.get('status')}** · {trunc(j.get('stage'), 70)} · "
                            f"🎞️ {j.get('clips')} clips · {_progress_bar(j.get('progress'))}{when}")
    await interaction.followup.send(embed=emb, ephemeral=True)


@tree.command(name="errors", description="Latest clip errors Unknown Clipper reported", guild=GUILD)
async def cmd_errors(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    try:
        data = await api("GET", "/api/bot/reports", timeout=30)
    except ApiError as e:
        await interaction.followup.send(f"⚠️ Unknown Clipper: {trunc(e.detail, 200)}", ephemeral=True)
        return
    reps = data.get("reports") or []
    if not reps:
        await interaction.followup.send("✅ No clip errors right now.", ephemeral=True)
        return
    emb = discord.Embed(title=f"🔴 Latest clip errors ({data.get('total') or len(reps)})", color=0xEF4444)
    for r in reps[:5]:
        emb.add_field(name=trunc(r.get("title") or r.get("clip_title") or "clip", 90), inline=False,
                      value=f"{trunc(r.get('error'), 220)}\n*{trunc(r.get('why') or r.get('tip'), 180)}*")
    await interaction.followup.send(embed=emb, ephemeral=True)


@tree.command(name="job", description="Inspect one Unknown Clipper job by its job code", guild=GUILD)
@app_commands.describe(job_id="Job code from Unknown Clipper (full ID, or enough characters to be unique)")
async def cmd_job(interaction: discord.Interaction, job_id: str):
    await interaction.response.defer(ephemeral=True)
    try:
        data = await _fetch_job_inspect(job_id)
    except ApiError as e:
        await interaction.followup.send(f"⚠️ Unknown Clipper: {trunc(e.detail, 250)}", ephemeral=True)
        return
    clips = data.get("clips") or []
    when = f" · <t:{int(data['created'])}:R>" if data.get("created") else ""
    emb = discord.Embed(title=f"🎬 {trunc(data.get('title') or data.get('id') or 'Job', 90)}", color=COL)
    emb.add_field(name="Job", inline=False, value=(
        f"{EMOJI.get(data.get('status'), '•')} **{data.get('status')}** · {trunc(data.get('stage'), 80)}\n"
        f"{_progress_bar(data.get('progress'))} · 🎞️ {num(data.get('clips_done'))}/{len(clips)} clips done"
        f" · 🔴 {num(data.get('clips_error'))} errors{when}\n"
        f"Job code: `{data.get('id')}`"))
    if clips:
        lines = []
        for c in clips[:10]:
            score = f" · {c.get('score')}" if c.get("score") is not None else ""
            lines.append(f"{EMOJI.get(c.get('status'), '•')} `{c.get('id')}` {trunc(c.get('title') or '', 48)}{score}")
        if len(clips) > 10:
            lines.append(f"…and {len(clips) - 10} more (run /errorclip for failures)")
        emb.add_field(name="Clips", value=trunc("\n".join(lines), 1000), inline=False)
    if data.get("error"):
        emb.add_field(name="Job error", value=f"{trunc(data.get('error'), 300)}\n*{trunc(data.get('why') or data.get('tip'), 180)}*", inline=False)
    await interaction.followup.send(embed=emb, ephemeral=True)


@tree.command(name="errorclip", description="Errors in one job's clips, by job code", guild=GUILD)
@app_commands.describe(job_id="Job code from Unknown Clipper (full ID, or enough characters to be unique)")
async def cmd_errorclip(interaction: discord.Interaction, job_id: str):
    await interaction.response.defer(ephemeral=True)
    try:
        data = await _fetch_job_inspect(job_id)
    except ApiError as e:
        await interaction.followup.send(f"⚠️ Unknown Clipper: {trunc(e.detail, 250)}", ephemeral=True)
        return
    errs = _error_clips(data)
    short = str(data.get("id") or job_id)[:20]
    if not errs and not data.get("error"):
        await interaction.followup.send(
            f"✅ No clip errors in job `{data.get('id')}` ({trunc(data.get('title') or '', 60)} · "
            f"{num(data.get('clips_done'))} done, {len(data.get('clips') or [])} clips).", ephemeral=True)
        return
    emb = discord.Embed(title=f"🔴 Clip errors in job {short}…", color=0xEF4444)
    if data.get("error"):
        emb.add_field(name="Whole job failed", inline=False,
                      value=f"{trunc(data.get('error'), 300)}\n*{trunc(data.get('why') or data.get('tip'), 180)}*")
    for c in errs[:5]:
        score = f" · score {c.get('score')}" if c.get("score") is not None else ""
        emb.add_field(name=trunc(c.get("title") or c.get("id") or "clip", 90), inline=False,
                      value=f"`{c.get('id')}`{score}\n{trunc(c.get('error'), 220)}\n*{trunc(c.get('why') or c.get('tip'), 180)}*")
    if len(errs) > 5:
        emb.add_field(name="More", value=f"…and {len(errs) - 5} more errored clips in this job. Open the job on Unknown Clipper for the full list.", inline=False)
    await interaction.followup.send(embed=emb, ephemeral=True)


@tree.command(name="help", description="What can this bot do?", guild=GUILD)
async def cmd_help(interaction: discord.Interaction):
    emb = discord.Embed(title="UNKNOWN CLIPPER — commands", color=COL, description=
                        "**/status** — website up? users signed in? jobs running?\n"
                        "**/ping** — bot latency\n"
                        "**/addjob** `<url>` — start a job on Unknown Clipper as your linked account\n"
                        "**/link** — get a code to link Discord ↔ Unknown Clipper\n"
                        "**/unlink** — remove the link\n"
                        "**/myjobs** — your latest jobs\n"
                        "**/errors** — latest clip failures (with reason + tip)\n"
                        "**/job** `<job code>` — one job's status, progress and clips\n"
                        "**/errorclip** `<job code>` — just the failed clips of one job, with reasons\n"
                        "New errors and up/down events are also auto-posted to the admin channel if one is configured.\n"
                        "**Auto-update:** the bot checks GitHub for a newer bot.py every 30 minutes and restarts itself when one is pushed (disable with BOT_AUTO_UPDATE=0).")
    await interaction.response.send_message(embed=emb, ephemeral=True)


_synced = False
_startup_checked = False


@client.event
async def on_ready():
    global _synced, _startup_checked
    log.info("Logged in as %s | guild sync: %s", client.user, GUILD_ID or "global")
    if not _synced:                       # once per process: on_ready fires again on every reconnect,
        _synced = True                    # and re-syncing then only earns Discord rate limits
        try:
            if GUILD:
                await tree.sync(guild=GUILD)
            else:
                await tree.sync()
            log.info("Slash commands synced.")
        except Exception:
            log.exception("Command sync failed")
    for loop in (errors_loop, health_loop, presence_loop):
        if not loop.is_running():
            loop.start()
    if AUTO_UPDATE:
        if not update_loop.is_running():
            update_loop.start()
        if not _startup_checked:
            _startup_checked = True
            asyncio.create_task(_update_soon())


@tree.error
async def on_tree_error(interaction: discord.Interaction, error):
    log.error("command error: %r", error)
    try:
        if interaction.response.is_done():
            await interaction.followup.send("⚠️ Something went wrong — check the bot console logs.", ephemeral=True)
        else:
            await interaction.response.send_message("⚠️ Something went wrong — check the bot console logs.", ephemeral=True)
    except Exception:
        pass


# ------------------------------------------------------------------ background alerts

async def _admin_channel():
    if not ADMIN_CHANNEL_ID:
        return None
    ch = client.get_channel(ADMIN_CHANNEL_ID)
    if ch is None:
        try:
            ch = await client.fetch_channel(ADMIN_CHANNEL_ID)
        except Exception:
            ch = None
    return ch


_seen_reports = {}          # report key -> None, oldest first; capped so it cannot grow for months
_reports_primed = False


def _remember(key):
    _seen_reports[key] = None
    while len(_seen_reports) > 2000:
        _seen_reports.pop(next(iter(_seen_reports)))


def _report_key(r):
    if not isinstance(r, dict):
        return None
    return (r.get("job"), r.get("clip"), r.get("created"), r.get("made_at"))


async def _errors_tick():
    if not ADMIN_CHANNEL_ID:
        return
    ch = await _admin_channel()
    if ch is None:
        return
    global _reports_primed
    try:
        data = await api("GET", "/api/bot/reports", timeout=30)
    except ApiError:
        return
    reps = [r for r in (data.get("reports") or []) if isinstance(r, dict)]
    if not _reports_primed:                      # first run: remember current errors, don't spam the backlog
        for r in reps:
            k = _report_key(r)
            if k is not None:
                _remember(k)
        _reports_primed = True
        return
    fresh = []
    for r in reversed(reps):
        k = _report_key(r)
        if k is None or k in _seen_reports:
            continue
        fresh.append(r)
        if len(fresh) >= 5:
            break
    for r in fresh:
        _remember(_report_key(r))
        emb = discord.Embed(title="🔴 New clip error on Unknown Clipper", color=0xEF4444)
        emb.add_field(name="Video", value=trunc(r.get("title") or "?", 120) or "?", inline=False)
        emb.add_field(name="Clip", value=trunc(r.get("clip_title") or r.get("clip") or "whole video", 120) or "?", inline=False)
        if r.get("email"):
            emb.add_field(name="User", value=trunc(r.get("email"), 80), inline=False)
        emb.add_field(name="Error", value=trunc(r.get("error"), 400), inline=False)
        if r.get("why"):
            emb.add_field(name="Why", value=trunc(r.get("why"), 250), inline=False)
        if r.get("tip"):
            emb.add_field(name="Try", value=trunc(r.get("tip"), 250), inline=False)
        try:
            await ch.send(embed=emb)
        except Exception:
            log.warning("alert send failed", exc_info=True)


@tasks.loop(seconds=60)
async def errors_loop():
    try:
        await _errors_tick()
    except Exception:
        log.exception("errors_loop tick failed; will retry next minute")


@errors_loop.error
async def _errors_loop_error(error):
    log.error("errors_loop stopped (%r); restarting it", error)
    try:
        errors_loop.restart()
    except Exception:
        pass


_health = {"up": None, "since": 0, "alerted_at": 0}


def health_transition(state, up, now):
    """One health observation. Mutates state; returns (kind, minutes) with kind in
    None | "down" | "still_down" | "up" \u2014 what (if anything) to tell the admin channel.
    The first observation counts as a transition, so a bot that starts mid-outage still
    sends the initial DOWN alert instead of a stray "still down" note a minute later."""
    if state["up"] is None:
        state.update(up=up, since=now, alerted_at=now if not up else 0)
        return ("down", 0) if not up else (None, 0)
    if up and not state["up"]:
        mins = round((now - state["since"]) / 60)
        state.update(up=True, since=now, alerted_at=0)
        return ("up", mins)
    if not up and state["up"]:
        state.update(up=False, since=now, alerted_at=now)
        return ("down", 0)
    if not up and now - state["alerted_at"] >= 900:
        state.update(alerted_at=now)
        return ("still_down", round((now - state["since"]) / 60))
    return (None, 0)


async def _health_tick():
    up, ms = await site_ping()
    kind, mins = health_transition(_health, up, time.time())
    if kind is None:
        return
    ch = await _admin_channel()
    if ch is None:
        return
    if kind == "up":
        title, color = "🟢 Unknown Clipper is back online", 0x22C55E
        desc = f"It's responding again ({ms} ms). Downtime was about **{mins} min**."
    elif kind == "down":
        title, color = "🔴 Unknown Clipper appears DOWN", 0xEF4444
        desc = "The login page stopped responding. Next check in 60s; I'll re-alert every 15 min while it's down."
    else:
        title, color = "🔴 Unknown Clipper still DOWN", 0xEF4444
        desc = f"Down for about **{mins} min** so far."
    try:
        await ch.send(embed=discord.Embed(title=title, color=color, description=desc))
    except Exception:
        log.warning("alert send failed", exc_info=True)


@tasks.loop(seconds=60)
async def health_loop():
    try:
        await _health_tick()
    except Exception:
        log.exception("health_loop tick failed; will retry next minute")


@health_loop.error
async def _health_loop_error(error):
    log.error("health_loop stopped (%r); restarting it", error)
    try:
        health_loop.restart()
    except Exception:
        pass


async def _presence_tick():
    try:
        s = await unknown_clipper_status()
    except ApiError:
        try:
            await client.change_presence(activity=discord.Activity(type=discord.ActivityType.watching, name=BASE.replace("https://", "")))
        except Exception:
            pass
        return
    texts = [f"👥 {num(s.get('users_signed_in'))} signed in",
             f"🎬 {num(s.get('jobs_running'))} jobs running",
             f"👤 {num(s.get('users_total'))} users",
             BASE.replace("https://", "")]
    idx = int(time.time() // 60) % len(texts)
    try:
        await client.change_presence(activity=discord.Activity(type=discord.ActivityType.watching, name=texts[idx]))
    except Exception:
        pass


@tasks.loop(seconds=60)
async def presence_loop():
    try:
        await _presence_tick()
    except Exception:
        log.exception("presence_loop tick failed; will retry next minute")


@presence_loop.error
async def _presence_loop_error(error):
    log.error("presence_loop stopped (%r); restarting it", error)
    try:
        presence_loop.restart()
    except Exception:
        pass


# ------------------------------------------------------------------ auto-update
# The bot updates itself from GitHub: every 30 minutes (and shortly after starting)
# it fetches bot.py from UPDATE_URL; when the content differs from this file it backs
# the current copy up to bot.py.bak-<stamp>, writes the new one atomically, installs
# changed requirements, announces in the admin channel and re-executes this process.
# Set BOT_AUTO_UPDATE=0 to disable.

def _norm(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _sha(text):
    return hashlib.sha256(_norm(text).encode("utf-8")).hexdigest()


def _looks_like_bot(text):
    return bool(text) and len(text) > 3000 and "BOT_VERSION" in text and "import discord" in text


def _remote_version(text):
    m = re.search(r'^BOT_VERSION\s*=\s*"([^"]+)"', text or "", re.M)
    return m.group(1) if m else "?"


async def _fetch_text(url):
    """Plain GET with no bot headers (the update source never sees our tokens)."""
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(url, timeout=aiohttp.ClientTimeout(total=30)) as r:
                return await r.text() if r.status == 200 else None
    except Exception:
        return None


def _prune_backups(keep=3):
    try:
        baks = sorted(_BOT_PATH.parent.glob(_BOT_PATH.name + ".bak-*"))
        for old in (baks[:-keep] if keep else baks):
            old.unlink(missing_ok=True)
    except OSError:
        pass


async def _sync_requirements():
    url = UPDATE_URL.rsplit("/", 1)[0] + "/requirements.txt"
    remote = await _fetch_text(url)
    if not remote:
        return
    req_path = _BOT_PATH.with_name("requirements.txt")
    try:
        local = req_path.read_text(encoding="utf-8") if req_path.exists() else ""
    except OSError:
        local = ""
    if _norm(remote) == _norm(local):
        return
    try:
        req_path.write_text(_norm(remote), encoding="utf-8")
    except OSError:
        log.warning("auto-update: cannot write requirements.txt", exc_info=True)
        return
    log.info("auto-update: requirements changed; installing from %s", req_path)
    try:
        if os.name == "nt":
            proc = await asyncio.create_subprocess_shell(
                f'"{sys.executable}" -m pip install -r "{req_path}"',
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        else:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "pip", "install", "-r", str(req_path),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await asyncio.wait_for(proc.communicate(), timeout=600)
        log.info("auto-update: pip install finished (rc=%s)", proc.returncode)
    except Exception:
        log.warning("auto-update: pip install failed; continuing with existing packages", exc_info=True)


async def _announce_update(version):
    ch = await _admin_channel()
    if ch is None:
        return
    try:
        await ch.send(embed=discord.Embed(
            title="🔄 Discord bot updated", color=COL,
            description=f"The bot updated itself to v{version} from GitHub and is restarting now."))
    except Exception:
        log.warning("auto-update announcement failed", exc_info=True)


async def _update_once():
    """Fetch bot.py; if it changed, back up, install, announce and re-execute. Returns True when an update was applied."""
    if not AUTO_UPDATE:
        return False
    remote = await _fetch_text(UPDATE_URL)
    if not remote:
        log.debug("auto-update: nothing fetched from %s (offline, 404, or private repo)", UPDATE_URL)
        return False
    if not _looks_like_bot(remote):
        log.warning("auto-update: fetched content does not look like bot.py; keeping current version")
        return False
    try:
        local = _BOT_PATH.read_text(encoding="utf-8")
    except OSError:
        log.warning("auto-update: cannot read own file %s", _BOT_PATH, exc_info=True)
        return False
    if _sha(remote) == _sha(local):
        return False
    try:
        compile(remote, str(_BOT_PATH), "exec")
    except SyntaxError:
        log.error("auto-update: remote bot.py does not compile; keeping current version")
        return False
    try:
        last_exec = float(os.environ.get("UC_BOT_LAST_EXEC") or 0)
    except ValueError:
        last_exec = 0
    if last_exec and time.time() - last_exec < 3600:
        log.warning("auto-update: files still differ <1h after the last restart; not restarting again yet")
        return False
    version = _remote_version(remote)
    await _sync_requirements()
    try:
        stamp = time.strftime("%Y%m%d_%H%M%S")
        shutil.copy2(_BOT_PATH, _BOT_PATH.with_name(_BOT_PATH.name + f".bak-{stamp}"))
        _prune_backups()
        tmp = _BOT_PATH.with_name(_BOT_PATH.name + ".tmp")
        tmp.write_text(_norm(remote), encoding="utf-8")
        os.replace(tmp, _BOT_PATH)
    except OSError:
        log.exception("auto-update: could not write the new bot.py")
        return False
    log.info("auto-update: bot.py updated to v%s; restarting", version)
    await _announce_update(version)
    os.environ["UC_BOT_LAST_EXEC"] = str(time.time())
    try:
        os.execv(sys.executable, [sys.executable, str(_BOT_PATH), *sys.argv[1:]])
    except OSError:
        log.exception("auto-update: restart failed; restart the bot manually to load the new code")
    return True


async def _update_soon():
    try:
        await asyncio.sleep(20)
        await _update_once()
    except Exception:
        log.exception("startup auto-update check failed")


@tasks.loop(minutes=30)
async def update_loop():
    try:
        await _update_once()
    except Exception:
        log.exception("update_loop tick failed; will retry in 30 minutes")


@update_loop.error
async def _update_loop_error(error):
    log.error("update_loop stopped (%r); restarting it", error)
    try:
        update_loop.restart()
    except Exception:
        pass


if __name__ == "__main__":
    client.run(TOKEN)
