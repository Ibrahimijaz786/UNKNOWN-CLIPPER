"""UNKNOWN CLIPPER — Discord bot for Unknown Clipper.

Slash commands:
  /status   website up/down, users signed in, jobs running, AI + disk
  /ping     bot latency
  /addjob   start an Unknown Clipper job from a video link (acts as your linked account)
  /link     get a 6-digit code to link your Discord account to Unknown Clipper
  /unlink   remove the link
  /myjobs   your Unknown Clipper jobs (paginated + live refresh buttons)
  /errors   your own clip errors (linked users), or all errors (admin role only)
  /job      inspect one job by its code: status, progress, clips
  /errorclip errors in one job's clips, by job code
  /help     this list

Background: posts new clip errors and up/down alerts to ADMIN_CHANNEL_ID (if set),
rotates the bot's status line with live numbers, and updates itself from GitHub
when a new bot.py is pushed (BOT_AUTO_UPDATE=0 disables).

Configuration (environment variables, or a .env file beside bot.py):
  DISCORD_TOKEN       (required) bot token from discord.com/developers
  UNKNOWN_CLIPPER_BOT_TOKEN   (required; legacy PEAKCUT_BOT_TOKEN also accepted) token from the Unknown Clipper server (/root/data/bot.json)
  UNKNOWN_CLIPPER_URL         default https://unknownclipping.dpdns.org (legacy PEAKCUT_URL also accepted)
  ADMIN_CHANNEL_ID    channel id for error + up/down alerts (optional)
  ADMIN_ROLE_ID       Discord role id allowed to see ALL users' errors in /errors (optional; default is the server's admin role)
  GUILD_ID            your Discord server id — commands appear instantly (optional;
                      without it commands sync globally, which can take up to an hour)
  BOT_AUTO_UPDATE=0   disable self-update from GitHub (default on)
  UNKNOWN_CLIPPER_BOT_UPDATE_URL  raw bot.py URL to update from (forks/private mirrors)
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote, urlparse


try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass


# Tiny .env loader (panel Variables are the normal way; this is for running locally)
_bot_file = globals().get("__file__") or os.path.join(os.getcwd(), "bot.py")
_env_path = os.path.join(os.path.dirname(os.path.abspath(_bot_file)), ".env")
if os.path.exists(_env_path):
    with open(_env_path, encoding="utf-8") as _f:
        for _ln in _f:
            _ln = _ln.strip()
            if _ln and not _ln.startswith("#") and "=" in _ln:
                _k, _v = _ln.split("=", 1)
                os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))


import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("unknown-clipper")
logging.getLogger("discord.gateway").setLevel(logging.WARNING)


def _env_str(name: str, fallback_name: Optional[str] = None, default: str = "") -> str:
    val = os.environ.get(name, "").strip()
    if not val and fallback_name:
        val = os.environ.get(fallback_name, "").strip()
    return (val or default).strip().strip('"').strip("'")


def _env_int(name: str, default: int = 0) -> int:
    raw = os.environ.get(name, "").strip().strip('"').strip("'")
    if not raw:
        return default
    if not raw.isdigit():
        log.warning("%s '%s' is not numeric — using %s.", name, raw, default)
        return default
    return int(raw)


def _normalize_url(url: str) -> str:
    u = url.strip().rstrip("/")
    if u and not u.startswith(("http://", "https://")):
        u = "https://" + u
    return u


TOKEN = _env_str("DISCORD_TOKEN") or _env_str("DISCORD_BOT_TOKEN") or _env_str("TOKEN")
BOT_TOKEN = _env_str("UNKNOWN_CLIPPER_BOT_TOKEN", "PEAKCUT_BOT_TOKEN") or _env_str("UC_BOT_TOKEN")
BASE = _normalize_url(
    _env_str("UNKNOWN_CLIPPER_URL", "PEAKCUT_URL", "https://unknownclipping.dpdns.org")
)
BASE_HOST = urlparse(BASE).netloc or BASE

ADMIN_CHANNEL_ID = _env_int("ADMIN_CHANNEL_ID")
ADMIN_ROLE_ID = _env_int("ADMIN_ROLE_ID", default=1562124238242975814)
GUILD_ID_INT = _env_int("GUILD_ID")
GUILD = discord.Object(id=GUILD_ID_INT) if GUILD_ID_INT else None

BOT_VERSION = "1.3.1"
UPDATE_URL = _env_str(
    "UNKNOWN_CLIPPER_BOT_UPDATE_URL",
    default="https://raw.githubusercontent.com/Ibrahimijaz786/UNKNOWN-CLIPPER/main/bot/bot.py",
)
AUTO_UPDATE = _env_str("BOT_AUTO_UPDATE", default="1").lower() not in ("0", "off", "no", "false")
_BOT_PATH = Path(globals().get("__file__") or os.path.join(os.getcwd(), "bot.py")).resolve()

if not TOKEN:
    raise SystemExit("❌ Missing Discord bot token: set DISCORD_TOKEN (or DISCORD_BOT_TOKEN / TOKEN) in panel Variables or .env.")
if not BOT_TOKEN:
    raise SystemExit("❌ Missing Unknown Clipper bot token: set UNKNOWN_CLIPPER_BOT_TOKEN (or PEAKCUT_BOT_TOKEN / UC_BOT_TOKEN) in panel Variables or .env.")

HEADERS = {"X-Bot-Token": BOT_TOKEN}
COL = 0xF59E0B
COL_OK = 0x22C55E
COL_ERR = 0xEF4444
PAGE_SIZE = 5

EMOJI = {
    "done": "✅",
    "running": "🏃",
    "queued": "🕐",
    "error": "🔴",
    "rendering": "🎬",
}


class ApiError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def trunc(s: Any, n: int = 200) -> str:
    text = "" if s is None else str(s)
    return text if len(text) <= n else text[: n - 1] + "…"


def num(v: Any) -> Any:
    """A status-API number for display: the value, or '?' when the server left it out (never a bare None)."""
    return "?" if v is None else v


def _progress_bar(p: Any, cells: int = 10) -> str:
    try:
        frac = max(0.0, min(1.0, float(p or 0)))
    except (TypeError, ValueError):
        frac = 0.0
    full = round(frac * cells)
    return "▓" * full + "░" * (cells - full) + f" {round(frac * 100)}%"


def _error_clips(data: Dict[str, Any]) -> List[dict]:
    return [c for c in (data.get("clips") or []) if isinstance(c, dict) and c.get("status") == "error"]


def is_admin_member(user: Any) -> bool:
    roles = getattr(user, "roles", None)
    if not roles:
        return False
    return any(r.id == ADMIN_ROLE_ID for r in roles)


class UnknownClipperClient(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)
        self.session: Optional[aiohttp.ClientSession] = None

    async def get_session(self) -> aiohttp.ClientSession:
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(headers=HEADERS)
        return self.session

    async def setup_hook(self):
        await self.get_session()
        try:
            if GUILD:
                await self.tree.sync(guild=GUILD)
                log.info("✅ Slash commands synced to guild %s.", GUILD.id)
            else:
                await self.tree.sync()
                log.info("✅ Slash commands synced globally (may take up to 1 hour to appear).")
        except Exception as e:
            log.error("⚠️ Slash command sync failed (%s): %s", type(e).__name__, e)

    async def close(self):
        for loop in (errors_loop, health_loop, presence_loop, update_loop):
            if loop.is_running():
                loop.cancel()
        if self.session and not self.session.closed:
            await self.session.close()
        await super().close()


client = UnknownClipperClient()
tree = client.tree


async def api(method: str, path: str, timeout: int = 30, **kw) -> Dict[str, Any]:
    session = await client.get_session()
    try:
        async with session.request(
            method,
            BASE + path,
            timeout=aiohttp.ClientTimeout(total=timeout),
            **kw,
        ) as r:
            raw = await r.text()
            data = None
            if raw:
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    data = None

            if r.status >= 400:
                detail = (
                    data.get("detail")
                    if isinstance(data, dict) and data.get("detail")
                    else f"HTTP {r.status}"
                )
                raise ApiError(r.status, str(detail))

            if not isinstance(data, dict):
                raise ApiError(r.status, "Invalid JSON response from Unknown Clipper")
            return data
    except ApiError:
        raise
    except asyncio.TimeoutError as e:
        raise ApiError(0, "Unknown Clipper timed out") from e
    except Exception as e:
        raise ApiError(0, f"can't reach Unknown Clipper ({type(e).__name__})") from e


async def _fetch_job_inspect(job_id: Any) -> Dict[str, Any]:
    return await api("GET", f"/api/bot/job-inspect?job_id={quote(str(job_id).strip())}", timeout=30)


_status_cache: Dict[str, Any] = {"at": 0.0, "data": None}


async def site_status(force: bool = False) -> Dict[str, Any]:
    now = time.monotonic()
    if not force and _status_cache["data"] is not None and (now - _status_cache["at"]) < 20:
        return _status_cache["data"]
    data = await api("GET", "/api/bot/status", timeout=25)
    _status_cache["at"] = now
    _status_cache["data"] = data
    return data


async def site_ping() -> Tuple[bool, int]:
    session = await client.get_session()
    t0 = time.perf_counter()
    try:
        async with session.get(
            BASE + "/login",
            timeout=aiohttp.ClientTimeout(total=15),
        ) as r:
            return (200 <= r.status < 400), round((time.perf_counter() - t0) * 1000)
    except Exception:
        return False, 0


def not_linked_embed() -> discord.Embed:
    return discord.Embed(
        title="🔗 Not linked yet",
        description=(
            "Run **/link** to get a 6-digit code, then enter it on the Unknown Clipper website:\n"
            "**Settings (gear) → Security → Discord → Link code**.\n"
            "After that your Discord profile is linked to your Unknown Clipper account."
        ),
        color=COL,
    )


async def build_status_embed(force: bool = False) -> discord.Embed:
    up, ms = await site_ping()
    emb = discord.Embed(
        title="UNKNOWN CLIPPER — Status",
        color=COL_OK if up else COL_ERR,
        timestamp=discord.utils.utcnow(),
    )
    emb.add_field(
        name="Website",
        value=f"🟢 Online (`{ms} ms`)" if up else "🔴 **OFFLINE**",
        inline=False,
    )
    try:
        s = await site_status(force=force)
        emb.add_field(
            name="Users",
            value=(
                f"Total **{num(s.get('users_total'))}** · "
                f"signed-in now **{num(s.get('users_signed_in'))}** · "
                f"active 7d **{num(s.get('users_active_7d'))}** · "
                f"signups today **{num(s.get('signups_today'))}**"
            ),
            inline=False,
        )
        emb.add_field(
            name="Jobs",
            value=(
                f"🏃 running **{num(s.get('jobs_running'))}** · "
                f"🕐 waiting **{num(s.get('jobs_waiting'))}** · "
                f"🎬 rendering **{num(s.get('clips_making'))}** · "
                f"🔴 live **{num(s.get('live_now'))}**"
            ),
            inline=False,
        )
        emb.add_field(
            name="Server",
            value=(
                f"AI: {s.get('ai_provider') or '?'} — {trunc(s.get('ai_model') or '?', 60)}"
                f"{' ✅' if s.get('ai_ready') else ' ❌'} · "
                f"disk free **{num(s.get('disk_free_gb'))} GB** · app v{s.get('release') or '?'}"
            ),
            inline=False,
        )
    except ApiError as e:
        emb.add_field(name="API", value=f"⚠️ Status API error: {trunc(e.detail, 150)}", inline=False)

    emb.set_footer(text=BASE_HOST)
    return emb


async def build_myjobs_embed(
    user_id: int, page: int = 0
) -> Tuple[Optional[discord.Embed], Optional[str], int, int]:
    data = await api("GET", f"/api/bot/jobs?discord_id={user_id}", timeout=30)
    if not data.get("linked"):
        return not_linked_embed(), None, 0, 1

    jobs: List[dict] = data.get("jobs") or []
    if not jobs:
        return None, "No jobs yet — try **/addjob** with a video link.", 0, 1

    total_pages = max(1, (len(jobs) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    slice_jobs = jobs[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]

    emb = discord.Embed(
        title="🎬 Your Unknown Clipper Jobs",
        color=COL,
        description=f"Account: `{data.get('email', 'unknown')}`",
        timestamp=discord.utils.utcnow(),
    )
    for j in slice_jobs:
        when = f" · <t:{int(j['created'])}:R>" if j.get("created") else ""
        status = j.get("status") or "unknown"
        emb.add_field(
            name=trunc(j.get("title") or j.get("id") or "Job", 90),
            inline=False,
            value=(
                f"{EMOJI.get(status, '•')} **{status}** · "
                f"{trunc(j.get('stage') or '—', 70)} · "
                f"🎞️ {j.get('clips', 0)} clips · {_progress_bar(j.get('progress'))}{when}"
            ),
        )
    emb.set_footer(text=f"Page {page + 1}/{total_pages} · {len(jobs)} total job(s)")
    return emb, None, page, total_pages


def _report_belongs_to_user(
    report: dict,
    discord_id: int,
    email: str,
    job_ids: Set[str],
) -> bool:
    if report.get("discord_id") is not None and str(report.get("discord_id")) == str(discord_id):
        return True
    rep_email = (report.get("email") or "").strip().lower()
    if email and rep_email and rep_email == email:
        return True
    if report.get("job") and str(report.get("job")) in job_ids:
        return True
    return False


async def build_errors_embed(
    user_id: int, scope: str, page: int = 0
) -> Tuple[Optional[discord.Embed], Optional[str], int, int]:
    user_email = ""
    user_job_ids: Set[str] = set()

    if scope == "mine":
        job_data = await api("GET", f"/api/bot/jobs?discord_id={user_id}", timeout=25)
        if not job_data.get("linked"):
            return not_linked_embed(), None, 0, 1
        user_email = (job_data.get("email") or "").strip().lower()
        user_job_ids = {
            str(j.get("id"))
            for j in (job_data.get("jobs") or [])
            if j.get("id") is not None
        }

    data = await api("GET", "/api/bot/reports", timeout=30)
    reps: List[dict] = [r for r in (data.get("reports") or []) if isinstance(r, dict)]

    if scope == "mine":
        reps = [
            r for r in reps
            if _report_belongs_to_user(r, user_id, user_email, user_job_ids)
        ]
        if not reps:
            return (
                None,
                f"✅ No clip errors found for your account (`{user_email or 'linked'}`).",
                0,
                1,
            )

    if not reps:
        return None, "✅ No clip errors right now.", 0, 1

    total_count = len(reps) if scope == "mine" else (data.get("total") or len(reps))
    total_pages = max(1, (len(reps) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    slice_reps = reps[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]

    if scope == "mine":
        emb = discord.Embed(
            title=f"🔴 Your Clip Errors ({total_count})",
            color=COL_ERR,
            description=f"Account: `{user_email}`" if user_email else None,
            timestamp=discord.utils.utcnow(),
        )
    else:
        emb = discord.Embed(
            title=f"🔴 Latest Clip Errors ({total_count})",
            color=COL_ERR,
            timestamp=discord.utils.utcnow(),
        )

    for r in slice_reps:
        owner_tag = f"User: `{r.get('email')}`\n" if scope == "all" and r.get("email") else ""
        when = f"\nReported <t:{int(r['created'])}:R>" if r.get("created") else ""
        emb.add_field(
            name=trunc(r.get("title") or r.get("clip_title") or "clip", 90),
            inline=False,
            value=(
                f"{owner_tag}{trunc(r.get('error'), 220)}\n"
                f"*{trunc(r.get('why') or r.get('tip') or 'No extra details', 180)}*{when}"
            ),
        )
    emb.set_footer(text=f"Page {page + 1}/{total_pages}")
    return emb, None, page, total_pages


# ------------------------------------------------------------------ Interactive Views


class _BaseView(discord.ui.View):
    def __init__(self, timeout: float = 300):
        super().__init__(timeout=timeout)
        self.message: Optional[discord.Message] = None

    def _add_site_button(self):
        if BASE.startswith(("http://", "https://")):
            self.add_item(
                discord.ui.Button(
                    label="Open Unknown Clipper",
                    style=discord.ButtonStyle.link,
                    url=BASE,
                    row=1,
                )
            )

    async def on_timeout(self):
        for item in self.children:
            if isinstance(item, discord.ui.Button) and item.style != discord.ButtonStyle.link:
                item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class StatusView(_BaseView):
    def __init__(self):
        super().__init__(timeout=300)
        self._add_site_button()

    @discord.ui.button(label="Refresh", style=discord.ButtonStyle.secondary, emoji="🔄", row=0)
    async def refresh(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        emb = await build_status_embed(force=True)
        await interaction.edit_original_response(embed=emb, view=self)


class MyJobsView(_BaseView):
    def __init__(self, owner_id: int, page: int = 0, total_pages: int = 1):
        super().__init__(timeout=300)
        self.owner_id = owner_id
        self.page = page
        self.total_pages = total_pages
        self._sync_buttons()
        self._add_site_button()

    def _sync_buttons(self):
        show_paging = self.total_pages > 1
        self.prev_btn.disabled = (not show_paging) or (self.page <= 0)
        self.next_btn.disabled = (not show_paging) or (self.page >= self.total_pages - 1)

    async def _update(self, interaction: discord.Interaction, new_page: int):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Only the command owner can use these buttons.", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            emb, msg, self.page, self.total_pages = await build_myjobs_embed(self.owner_id, new_page)
            self._sync_buttons()
            if emb:
                await interaction.edit_original_response(embed=emb, content=None, view=self)
            else:
                await interaction.edit_original_response(embed=None, content=msg, view=self)
        except ApiError as e:
            await interaction.followup.send(f"⚠️ Unknown Clipper: {trunc(e.detail, 200)}", ephemeral=True)

    @discord.ui.button(label="Prev", style=discord.ButtonStyle.secondary, emoji="◀", row=0)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._update(interaction, self.page - 1)

    @discord.ui.button(label="Refresh", style=discord.ButtonStyle.secondary, emoji="🔄", row=0)
    async def refresh_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._update(interaction, self.page)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary, emoji="▶", row=0)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._update(interaction, self.page + 1)


class ErrorsView(_BaseView):
    def __init__(self, owner_id: int, scope: str, page: int = 0, total_pages: int = 1):
        super().__init__(timeout=300)
        self.owner_id = owner_id
        self.scope = scope
        self.page = page
        self.total_pages = total_pages
        self._sync_buttons()
        self._add_site_button()

    def _sync_buttons(self):
        show_paging = self.total_pages > 1
        self.prev_btn.disabled = (not show_paging) or (self.page <= 0)
        self.next_btn.disabled = (not show_paging) or (self.page >= self.total_pages - 1)

    async def _update(self, interaction: discord.Interaction, new_page: int):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Only the command owner can use these buttons.", ephemeral=True)
            return
        if self.scope == "all" and not is_admin_member(interaction.user):
            await interaction.response.send_message("⛔ Admin role required.", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            emb, msg, self.page, self.total_pages = await build_errors_embed(
                self.owner_id, self.scope, new_page
            )
            self._sync_buttons()
            if emb:
                await interaction.edit_original_response(embed=emb, content=None, view=self)
            else:
                await interaction.edit_original_response(embed=None, content=msg, view=self)
        except ApiError as e:
            await interaction.followup.send(f"⚠️ Unknown Clipper: {trunc(e.detail, 200)}", ephemeral=True)

    @discord.ui.button(label="Prev", style=discord.ButtonStyle.secondary, emoji="◀", row=0)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._update(interaction, self.page - 1)

    @discord.ui.button(label="Refresh", style=discord.ButtonStyle.secondary, emoji="🔄", row=0)
    async def refresh_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._update(interaction, self.page)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary, emoji="▶", row=0)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._update(interaction, self.page + 1)


# ------------------------------------------------------------------ Slash Commands


@tree.command(name="status", description="Is Unknown Clipper up? How many users and jobs?", guild=GUILD)
async def cmd_status(interaction: discord.Interaction):
    await interaction.response.defer()
    emb = await build_status_embed()
    view = StatusView()
    view.message = await interaction.followup.send(embed=emb, view=view)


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
    emb = discord.Embed(title="🎬 Job started on Unknown Clipper", color=COL_OK)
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


@tree.command(name="myjobs", description="Your latest Unknown Clipper jobs (paginated)", guild=GUILD)
async def cmd_myjobs(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    try:
        emb, msg, page, total_pages = await build_myjobs_embed(interaction.user.id, 0)
    except ApiError as e:
        await interaction.followup.send(f"⚠️ Unknown Clipper: {trunc(e.detail, 200)}", ephemeral=True)
        return
    view = MyJobsView(interaction.user.id, page, total_pages)
    if emb:
        view.message = await interaction.followup.send(embed=emb, view=view, ephemeral=True)
    else:
        view.message = await interaction.followup.send(content=msg, ephemeral=True)


@tree.command(name="errors", description="Clip errors: yours, or all errors with the admin role", guild=GUILD)
async def cmd_errors(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    scope = "all" if is_admin_member(interaction.user) else "mine"
    try:
        emb, msg, page, total_pages = await build_errors_embed(interaction.user.id, scope, 0)
    except ApiError as e:
        await interaction.followup.send(f"⚠️ Unknown Clipper: {trunc(e.detail, 200)}", ephemeral=True)
        return
    view = ErrorsView(interaction.user.id, scope, page, total_pages)
    if emb:
        view.message = await interaction.followup.send(embed=emb, view=view, ephemeral=True)
    else:
        view.message = await interaction.followup.send(content=msg, ephemeral=True)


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
    emb = discord.Embed(title=f"🔴 Clip errors in job {short}…", color=COL_ERR)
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
                        "**/status** — website up? users signed in? jobs running? (updates with the 🔄 button)\n"
                        "**/ping** — bot latency\n"
                        "**/addjob** `<url>` — start a job on Unknown Clipper as your linked account\n"
                        "**/link** — get a code to link Discord ↔ Unknown Clipper\n"
                        "**/unlink** — remove the link\n"
                        "**/myjobs** — your latest jobs (Prev/Next pages + Refresh)\n"
                        "**/errors** — your clip failures; the admin role sees everyone's\n"
                        "**/job** `<job code>` — one job's status, progress and clips\n"
                        "**/errorclip** `<job code>` — just the failed clips of one job, with reasons\n"
                        "New errors and up/down events are also auto-posted to the admin channel if one is configured.\n"
                        "The bot also updates itself from GitHub when a new version is pushed (BOT_AUTO_UPDATE=0 disables).")
    await interaction.response.send_message(embed=emb, ephemeral=True)


_startup_checked = False


@client.event
async def on_ready():
    global _startup_checked
    log.info("Logged in as %s | guild sync: %s", client.user, GUILD_ID_INT or "global")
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


_seen_reports: Dict[Any, None] = {}          # report key -> None, oldest first; capped so it cannot grow for months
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
        emb = discord.Embed(title="🔴 New clip error on Unknown Clipper", color=COL_ERR)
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
    None | "down" | "still_down" | "up" — what (if anything) to tell the admin channel.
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
        title, color = "🟢 Unknown Clipper is back online", COL_OK
        desc = f"It's responding again ({ms} ms). Downtime was about **{mins} min**."
    elif kind == "down":
        title, color = "🔴 Unknown Clipper appears DOWN", COL_ERR
        desc = "The login page stopped responding. Next check in 60s; I'll re-alert every 15 min while it's down."
    else:
        title, color = "🔴 Unknown Clipper still DOWN", COL_ERR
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
        s = await site_status()
    except ApiError:
        try:
            await client.change_presence(activity=discord.Activity(type=discord.ActivityType.watching, name=BASE_HOST))
        except Exception:
            pass
        return
    texts = [f"👥 {num(s.get('users_signed_in'))} signed in",
             f"🎬 {num(s.get('jobs_running'))} jobs running",
             f"👤 {num(s.get('users_total'))} users",
             BASE_HOST]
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
    try:
        client.run(TOKEN)
    except discord.LoginFailure:
        log.error("❌ Discord rejected the bot token (login failure) — re-copy the token from the Developer Portal into your panel Variables (or .env) and restart.")
        raise SystemExit(1)
    except discord.PrivilegedIntentsRequired:
        log.error("❌ Discord requires a privileged intent that is not enabled — in the Developer Portal (Bot section) enable the privileged gateway intents, then restart.")
        raise SystemExit(1)
