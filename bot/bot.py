"""UNKNOWN CLIPPER — Discord bot for Unknown Clipper.

Slash commands:
  /status   website up/down, users signed in, jobs running, AI + disk
  /ping     bot latency
  /addjob   start an Unknown Clipper job from a video link (acts as your linked account)
  /link     get a 6-digit code to link your Discord account to Unknown Clipper
  /unlink   remove the link
  /myjobs   your Unknown Clipper jobs
  /errors   latest clip errors reported by Unknown Clipper
  /help     this list

Background: posts new clip errors and up/down alerts to ADMIN_CHANNEL_ID (if set),
and rotates the bot's status line with live numbers.

Configuration (environment variables, or a .env file beside bot.py):
  DISCORD_TOKEN       (required) bot token from discord.com/developers
  UNKNOWN_CLIPPER_BOT_TOKEN   (required; legacy PEAKCUT_BOT_TOKEN also accepted) token from the Unknown Clipper server (/root/data/bot.json)
  UNKNOWN_CLIPPER_URL         default https://unknownclipping.dpdns.org (legacy PEAKCUT_URL also accepted)
  ADMIN_CHANNEL_ID    channel id for error + up/down alerts (optional)
  GUILD_ID            your Discord server id — commands appear instantly (optional;
                      without it commands sync globally, which can take up to an hour)
"""
import asyncio
import os
import time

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

TOKEN = os.environ.get("DISCORD_TOKEN", "").strip()
BOT_TOKEN = (os.environ.get("UNKNOWN_CLIPPER_BOT_TOKEN") or os.environ.get("PEAKCUT_BOT_TOKEN", "")).strip()
BASE = (os.environ.get("UNKNOWN_CLIPPER_URL") or os.environ.get("PEAKCUT_URL") or "https://unknownclipping.dpdns.org").rstrip("/")
_admin_id = (os.environ.get("ADMIN_CHANNEL_ID") or "").strip()
ADMIN_CHANNEL_ID = int(_admin_id) if _admin_id.isdigit() else 0
GUILD_ID = os.environ.get("GUILD_ID", "").strip()
GUILD = discord.Object(id=int(GUILD_ID)) if GUILD_ID.isdigit() else None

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
    emb = discord.Embed(title="UNKNOWN CLIPPER — Unknown Clipper status", color=0x22C55E if up else 0xEF4444)
    emb.add_field(name="Website", value=f"{'🟢 Online' if up else '🔴 **OFFLINE**'} ({ms} ms)" if up else "🔴 **OFFLINE**", inline=False)
    try:
        s = await unknown_clipper_status()
        emb.add_field(name="Users", value=f"Total **{s.get('users_total')}** · signed-in now **{s.get('users_signed_in')}** · "
                                          f"active this week **{s.get('users_active_7d')}** · signups today **{s.get('signups_today')}**", inline=False)
        emb.add_field(name="Jobs", value=f"🏃 running **{s.get('jobs_running')}** · 🕐 waiting **{s.get('jobs_waiting')}** · "
                                         f"🎬 clips rendering **{s.get('clips_making')}** · 🔴 live now **{s.get('live_now')}**", inline=False)
        emb.add_field(name="Server", value=f"AI: {s.get('ai_provider')} — {trunc(s.get('ai_model'), 60)}"
                                           f"{' ✅' if s.get('ai_ready') else ' ❌'} · disk free **{s.get('disk_free_gb')} GB**", inline=False)
    except ApiError as e:
        emb.add_field(name="API", value=f"⚠️ status API error: {trunc(e.detail, 150)}", inline=False)
    await interaction.followup.send(embed=emb)


@tree.command(name="ping", description="Bot latency", guild=GUILD)
async def cmd_ping(interaction: discord.Interaction):
    await interaction.response.send_message(f"🏓 {round(client.latency * 1000)} ms", ephemeral=True)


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
    emb = discord.Embed(title="🔗 Link your Unknown Clipper account", color=COL)
    emb.description = (f"Your 6-digit code:\n\n# {data.get('code')}\n\n"
                       f"Now open Unknown Clipper → **Settings (gear) → Security → Discord**, enter the code and press "
                       f"**Link Discord**. Valid {int(data.get('expires_in') or 600) // 60} minutes. "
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
                            f"🎞️ {j.get('clips')} clips{when}")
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
    emb = discord.Embed(title=f"🔴 Latest clip errors ({data.get('total')})", color=0xEF4444)
    for r in reps[:5]:
        emb.add_field(name=trunc(r.get("title") or r.get("clip_title") or "clip", 90), inline=False,
                      value=f"{trunc(r.get('error'), 220)}\n*{trunc(r.get('why') or r.get('tip'), 180)}*")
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
                        "New errors and up/down events are also auto-posted to the admin channel if one is configured.")
    await interaction.response.send_message(embed=emb, ephemeral=True)


@client.event
async def on_ready():
    print(f"Logged in as {client.user} | guild sync: {GUILD_ID or 'global'}")
    try:
        if GUILD:
            await tree.sync(guild=GUILD)
        else:
            await tree.sync()
        print("Slash commands synced.")
    except Exception as e:
        print("Command sync failed:", type(e).__name__, e)
    for loop in (errors_loop, health_loop, presence_loop):
        if not loop.is_running():
            loop.start()


@tree.error
async def on_tree_error(interaction: discord.Interaction, error):
    print("command error:", repr(error))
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


_seen_reports = set()
_reports_primed = False


def _report_key(r):
    return (r.get("job"), r.get("clip"), r.get("created"), r.get("made_at"))


@tasks.loop(seconds=60)
async def errors_loop():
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
    reps = data.get("reports") or []
    if not _reports_primed:                      # first run: remember current errors, don't spam the backlog
        _seen_reports.update(_report_key(r) for r in reps)
        _reports_primed = True
        return
    fresh = [r for r in reversed(reps) if _report_key(r) not in _seen_reports][:5]
    for r in fresh:
        _seen_reports.add(_report_key(r))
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
        except Exception as e:
            print("alert send failed:", type(e).__name__, e)


_health = {"up": None, "since": 0, "alerted_at": 0}


@tasks.loop(seconds=60)
async def health_loop():
    up, ms = await site_ping()
    now = time.time()
    if _health["up"] is None:
        _health.update(up=up, since=now)
        return
    if up and not _health["up"]:
        mins = round((now - _health["since"]) / 60)
        _health.update(up=True, since=now, alerted_at=0)
        ch = await _admin_channel()
        if ch:
            try:
                await ch.send(embed=discord.Embed(title="🟢 Unknown Clipper is back online", color=0x22C55E,
                                                  description=f"It's responding again ({ms} ms). Downtime was about **{mins} min**."))
            except Exception as e:
                print("alert send failed:", type(e).__name__, e)
    elif not up and _health["up"]:
        _health.update(up=False, since=now, alerted_at=now)
        ch = await _admin_channel()
        if ch:
            try:
                await ch.send(embed=discord.Embed(title="🔴 Unknown Clipper appears DOWN", color=0xEF4444,
                                                  description="The login page stopped responding. Next check in 60s; I'll re-alert every 15 min while it's down."))
            except Exception as e:
                print("alert send failed:", type(e).__name__, e)
    elif not up and now - _health["alerted_at"] >= 900:
        _health.update(alerted_at=now)
        ch = await _admin_channel()
        if ch:
            try:
                await ch.send(embed=discord.Embed(title="🔴 Unknown Clipper still DOWN", color=0xEF4444,
                                                  description=f"Down for about **{round((now - _health['since']) / 60)} min** so far."))
            except Exception as e:
                print("alert send failed:", type(e).__name__, e)


@tasks.loop(seconds=60)
async def presence_loop():
    try:
        s = await unknown_clipper_status()
    except ApiError:
        try:
            await client.change_presence(activity=discord.Activity(type=discord.ActivityType.watching, name=BASE.replace("https://", "")))
        except Exception:
            pass
        return
    texts = [f"👥 {s.get('users_signed_in')} signed in",
             f"🎬 {s.get('jobs_running')} jobs running",
             f"👤 {s.get('users_total')} users",
             BASE.replace("https://", "")]
    idx = int(time.time() // 60) % len(texts)
    try:
        await client.change_presence(activity=discord.Activity(type=discord.ActivityType.watching, name=texts[idx]))
    except Exception:
        pass


if __name__ == "__main__":
    client.run(TOKEN)
