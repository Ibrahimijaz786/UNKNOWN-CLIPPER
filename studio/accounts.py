"""Each user's connected social accounts and personal settings (alerts, posting pause).

Stored under users/<user>/accounts. People connect YouTube, Instagram and TikTok with one click: they sign in on the
platform's own page and come back. For that, whoever runs the server registers one app with each platform once
(its id and secret), in .env or in the dashboard (Admin → Connected apps). Those belong to the server,
never to users."""
import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

import httpx

from . import config, ctx

_lock = threading.RLock()
_states: dict = {}   # one-time values for the connect redirects: state -> (user id, when, platform)

SECRET_KEYS = ("discord_webhook", "telegram_token")
# Who the Auto Schedule times are for. The server can be anywhere, so the audience's clock is what counts.
AUDIENCE_ZONES = {"America/New_York": "US Eastern (New York)", "America/Chicago": "US Central (Chicago)",
                  "America/Denver": "US Mountain (Denver)", "America/Los_Angeles": "US Pacific (Los Angeles)",
                  "America/Anchorage": "US Alaska", "Pacific/Honolulu": "US Hawaii"}
SETTING_DEFAULTS = {"discord_webhook": "", "telegram_token": "", "telegram_chat": "", "paused": False,
                    "digest_hour": 8, "last_digest": "", "tour_done": False, "os_seen": False, "rated": False,
                    "day_limit": 10, "auto_schedule": False, "broll_auto": False, "audience_tz": "America/New_York"}

YT_SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
# Instagram API with Unified Login: the login runs on facebook.com and every Instagram Graph call is served by
# graph.facebook.com (the old graph.instagram.com / api.instagram.com endpoints are no longer used).
FB = "https://graph.facebook.com/v21.0"
IG = FB
IG_OAUTH = "https://www.facebook.com/v21.0/dialog/oauth"
IG_UPLOAD = "https://rupload.facebook.com/ig-api-upload/v21.0"
IG_SCOPES = "instagram_basic,instagram_content_publish,instagram_manage_messages,pages_show_list,business_management"
TT = "https://open.tiktokapis.com/v2"
TT_SCOPES = "user.info.basic,video.publish"
PLATFORM_NAMES = {"youtube": "YouTube", "instagram": "Instagram", "tiktok": "TikTok"}


def _dir() -> Path:
    d = config.user_dir(ctx.uid()) / "accounts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read(name, default):
    f = _dir() / name
    if not f.exists():
        return default
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except ValueError:
        return default


def _write(name, data):
    with _lock:
        d = _dir()
        tmp = d / (name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        try:
            tmp.chmod(0o600)                 # these hold posting tokens: readable by the app only
        except OSError:
            pass
        tmp.replace(d / name)
        if name == "settings.json":
            _settings_mem[ctx.uid()] = {**SETTING_DEFAULTS, **data}
    ctx.bump()


# ------------------------------------------------------------------ the server's apps with each platform
# name -> (what the platform calls the id, what it calls the secret, .env names for both)
APPS = {"google": ("Client ID", "Client secret", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
        "instagram": ("Meta app ID", "Meta app secret", "UNKNOWN_CLIPPER_IG_APP_ID", "UNKNOWN_CLIPPER_IG_APP_SECRET"),
        "tiktok": ("Client key", "Client secret", "UNKNOWN_CLIPPER_TIKTOK_CLIENT_KEY", "UNKNOWN_CLIPPER_TIKTOK_CLIENT_SECRET")}
APP_FOR = {"youtube": "google", "instagram": "instagram", "tiktok": "tiktok"}
_apps_seen = {"at": None, "data": {}}


def _apps_file() -> Path:
    return config.DATA_DIR / "apps.json"


def _apps_saved() -> dict:
    f = _apps_file()
    try:
        at = f.stat().st_mtime_ns
    except OSError:
        at = 0
    if _apps_seen["at"] != at:
        try:
            data = json.loads(f.read_text(encoding="utf-8")) if at else {}
        except (OSError, ValueError):
            data = {}
        _apps_seen.update(at=at, data=data if isinstance(data, dict) else {})
    return _apps_seen["data"]


def app_keys(name: str) -> tuple:
    """(id, secret) of the server's app with this platform: what the dashboard saved, or else .env."""
    saved = _apps_saved().get(name) or {}
    if saved.get("id") and saved.get("secret"):
        return saved["id"], saved["secret"]
    if name == "google":
        return config.google_client()
    _l1, _l2, id_env, secret_env = APPS[name]
    return (config.env(id_env) or "").strip(), (config.env(secret_env) or "").strip()


def ig_config() -> str:
    """The Facebook login configuration id for Instagram (set in the dashboard or UNKNOWN_CLIPPER_IG_CONFIG_ID). When there
    is one, Instagram connects through Facebook login; without it, through Instagram's own login."""
    return str((_apps_saved().get("instagram") or {}).get("config") or config.env("UNKNOWN_CLIPPER_IG_CONFIG_ID") or "").strip()


def app_open(platform: str) -> bool:
    """Is this platform's app open to everyone? Yes unless an admin unticked it: until a platform approves an app
    only its testers can sign in, so ordinary users are then not offered a Connect button that would fail; admins
    always see it to test."""
    return bool((_apps_saved().get(APP_FOR[platform]) or {}).get("open", True))


def can_connect(platform: str) -> bool:
    return all(app_keys(APP_FOR[platform]))


def redirect_for(platform: str) -> str:
    return f"{config.PUBLIC_URL}/oauth/{platform}/callback"


def apps_public() -> dict:
    """For the setup panel: whether each app is set, never its secret."""
    out = {}
    for platform, name in APP_FOR.items():
        cid, secret = app_keys(name)
        out[platform] = {"ready": bool(cid and secret), "id_label": APPS[name][0], "secret_label": APPS[name][1],
                         "id_hint": cid[:6] + "…" if len(cid) > 10 else cid, "redirect": redirect_for(platform),
                         "https": config.PUBLIC_URL.startswith("https://"),
                         "from_dashboard": bool((_apps_saved().get(name) or {}).get("id")), "open": app_open(platform)}
    out["instagram"].update(config_label="Login configuration ID (Unified Login)", facebook=bool(ig_config()),
                            config_hint=ig_config()[:6] + "…" if len(ig_config()) > 10 else ig_config())
    return out


def save_app(platform: str, cid: str, secret: str, config_id=None, opened=None) -> dict:
    """Save the server's app for a platform, from the dashboard. An empty secret keeps the saved one."""
    if platform not in APP_FOR:
        raise ValueError("Unknown platform.")
    name = APP_FOR[platform]
    cid, secret = str(cid or "").strip()[:200], str(secret or "").strip()[:300]
    old = _apps_saved().get(name) or {}
    if not cid and not secret:
        raise ValueError(f"Paste the {APPS[name][0]} and {APPS[name][1]}.")
    cid = cid or old.get("id", "")                # only a new secret typed: keep the saved id
    if not re.fullmatch(r"[\w.\-]{4,200}", cid):
        raise ValueError(f"Paste the {APPS[name][0]} exactly as the platform shows it.")
    secret = secret or (old.get("secret") if old.get("id") == cid else "")
    if not secret:
        raise ValueError(f"Paste the {APPS[name][1]} too.")
    cfg = str(config_id if config_id is not None else old.get("config", "")).strip()[:60]
    if cfg and not re.fullmatch(r"\d{5,30}", cfg):
        raise ValueError("The login configuration ID is only digits. Paste it exactly as Meta shows it.")
    with _lock:
        data = dict(_apps_saved())
        was_open = (_apps_saved().get(name) or {}).get("open", True)
        data[name] = {"id": cid, "secret": secret, "open": bool(opened) if opened is not None else was_open,
                      **({"config": cfg} if cfg and platform == "instagram" else {})}
        tmp = _apps_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        tmp.replace(_apps_file())
        _apps_seen["at"] = None
    return apps_public()


def _new_state(platform: str) -> str:
    state = secrets.token_urlsafe(16)
    for k in [k for k, v in list(_states.items()) if time.time() - v[1] > 900]:
        _states.pop(k, None)
    _states[state] = (ctx.uid(), time.time(), platform)
    return state


def _take_state(state: str, platform: str):
    got = _states.pop(state or "", None)
    if not got or got[0] != ctx.uid() or got[2] != platform or time.time() - got[1] > 900:
        raise ValueError("This sign-in has expired. Press Connect again.")


def connect_url(platform: str) -> str:
    """Where the Connect button sends the browser: the platform's own sign-in page."""
    if platform not in APP_FOR:
        raise ValueError("Unknown platform.")
    if not can_connect(platform):
        raise ValueError(f"Connecting {PLATFORM_NAMES[platform]} isn't set up on this server yet.")
    cid, _ = app_keys(APP_FOR[platform])
    state, redirect = _new_state(platform), redirect_for(platform)
    if platform == "youtube":
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
            "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": YT_SCOPES,
            "access_type": "offline", "prompt": "consent", "state": state})
    if platform == "instagram":
        params = {"client_id": cid, "redirect_uri": redirect, "response_type": "code", "state": state}
        if ig_config():
            # Unified Login: the Facebook Login for Business configuration carries the permissions, so config_id
            # replaces scope; the login page leads with "Continue with Instagram".
            params.update(config_id=ig_config(), override_default_response_type="true")
        else:
            params["scope"] = IG_SCOPES
        return IG_OAUTH + "?" + urlencode(params)
    return "https://www.tiktok.com/v2/auth/authorize/?" + urlencode({
        "client_key": cid, "redirect_uri": redirect, "response_type": "code", "scope": TT_SCOPES, "state": state})


def connect_finish(platform: str, code: str, state: str) -> dict:
    _take_state(state, platform)
    code = (code or "").split("#")[0]           # Instagram adds "#_" to the code
    if not code:
        raise ValueError("The platform did not send a sign-in code. Try again.")
    return {"youtube": _youtube_finish, "instagram": _instagram_finish, "tiktok": _tiktok_finish}[platform](code)


# ------------------------------------------------------------------ links the platforms can fetch a clip from
# Instagram takes a video by address, not as an upload. Each address works for one clip, for one hour, and is
# signed, so it cannot be guessed or changed to reach anything else.
def _link_key() -> bytes:
    f = config.DATA_DIR / "link.key"
    if not f.exists():
        with _lock:
            if not f.exists():
                f.write_bytes(secrets.token_bytes(32))
                try:
                    f.chmod(0o600)
                except OSError:
                    pass
    return f.read_bytes()


def clip_link(job_id: str, file_name: str, seconds: int = 3600) -> str:
    body = json.dumps([ctx.uid(), job_id, file_name, int(time.time() + seconds)], separators=(",", ":")).encode()
    b = base64.urlsafe_b64encode(body).decode().rstrip("=")
    sig = base64.urlsafe_b64encode(hmac.new(_link_key(), b.encode(), hashlib.sha256).digest()[:18]).decode().rstrip("=")
    return f"{config.PUBLIC_URL}/pub/{b}.{sig}.mp4"


def read_clip_link(token: str):
    """(user id, job id, file name) for a valid, unexpired link, else None."""
    try:
        b, sig = token.split(".")
        want = base64.urlsafe_b64encode(hmac.new(_link_key(), b.encode(), hashlib.sha256).digest()[:18]).decode().rstrip("=")
        if not hmac.compare_digest(sig, want):
            return None
        uid, job_id, name, until = json.loads(base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)))
        if time.time() > until or not re.fullmatch(r"[\w\-]+\.mp4", name):
            return None
        return uid, job_id, name
    except (ValueError, TypeError):
        return None


# ------------------------------------------------------------------ settings
_settings_mem: dict = {}


def settings() -> dict:
    u = ctx.uid()
    if u not in _settings_mem:
        raw = _read("settings.json", {})
        merged = {**SETTING_DEFAULTS, **raw}
        if "day_limit" not in raw:      # never chosen here: the admin panel's default applies
            merged["day_limit"] = day_limit_default()
        _settings_mem[u] = merged
    s = _settings_mem[u]
    v = s.get("auto_schedule")   # saved as a string ("False"/"True") by older versions: both are truthy, which
    if isinstance(v, str):       # left Auto Schedule stuck on. Read it as the on/off it was meant to be.
        s["auto_schedule"] = v.strip().lower() in ("1", "true", "yes", "on")
    elif not isinstance(v, bool):
        s["auto_schedule"] = bool(v)
    v = s.get("broll_auto")   # same on/off reading as Auto Schedule above
    if isinstance(v, str):
        s["broll_auto"] = v.strip().lower() in ("1", "true", "yes", "on")
    elif not isinstance(v, bool):
        s["broll_auto"] = bool(v)
    return dict(s)


def save_settings(patch: dict) -> dict:
    with _lock:
        s = settings()
        for k, v in patch.items():
            if k not in SETTING_DEFAULTS:
                continue
            if k in ("paused", "tour_done", "os_seen", "rated", "auto_schedule", "broll_auto"):
                v = bool(v)
            elif k == "digest_hour":
                v = max(0, min(23, int(v)))
            elif k == "day_limit":
                v = max(1, min(20, int(v)))  # most posts the schedule takes on one day
            elif k == "audience_tz":
                v = str(v).strip()
                if v not in AUDIENCE_ZONES:
                    raise ValueError("Pick the audience's time zone from the list.")
            else:
                v = str(v).strip()[:300]
                if k == "discord_webhook" and v and not v.startswith("https://discord.com/api/webhooks/"):
                    raise ValueError("That doesn't look like a Discord webhook link.")
                if k in SECRET_KEYS and v == "":
                    continue  # blank means "keep what is saved"
            s[k] = v
        _write("settings.json", s)
        return s


_day_limit_mem = None


def _day_limit_file() -> Path:
    return config.DATA_DIR / "day_limit.json"


def day_limit_default() -> int:
    """The daily posting limit a new (or never-changed) account starts with:
    the admin panel's choice when set, else the built-in default."""
    global _day_limit_mem
    if _day_limit_mem is None:
        n = SETTING_DEFAULTS["day_limit"]
        try:
            n = int(json.loads(_day_limit_file().read_text(encoding="utf-8")).get("day_limit", n))
        except Exception:
            pass
        _day_limit_mem = max(1, min(20, n))
    return _day_limit_mem


def set_day_limit_default(limit) -> int:
    """Store the admin panel's daily limit (1..20) as the default for accounts."""
    global _day_limit_mem
    n = max(1, min(20, int(limit)))
    _day_limit_file().write_text(json.dumps({"day_limit": n}), encoding="utf-8")
    _day_limit_mem = n
    return n


def apply_day_limit_everywhere(limit, auto_schedule=True) -> dict:
    """Set the daily posting limit on every account (the admin panel's Apply):
    stores the new default, writes the limit (and Auto Schedule) to each
    account, then re-times everyone's waiting posts. Returns the tally."""
    from . import auth, posting   # deferred: posting imports accounts
    n = set_day_limit_default(limit)
    moved = 0
    ids = auth.user_ids()
    for uid in ids:
        with ctx.as_user(uid):
            save_settings({"day_limit": n, "auto_schedule": bool(auto_schedule)})
            moved += posting.reschedule_waiting()
    return {"day_limit": n, "users": len(ids), "moved": moved}


def public_settings() -> dict:
    s = settings()
    return {k: (bool(v) if k in SECRET_KEYS else v) for k, v in s.items()}


# ------------------------------------------------------------------ a user's own YouTube cookies
# YouTube often refuses a server's downloads ("sign in to confirm you're not a bot") unless the request carries a
# signed-in browser session. So a user may save their own cookies in Settings, YouTube cookies, either as a
# Netscape cookies.txt file or as JSON from a cookie extractor. JSON is converted to Netscape format for yt-dlp.
# It is kept in their accounts folder, readable by the app only, never sent back to the browser, and used for
# their downloads and live resolves (see media.user_cookiefile).
YT_COOKIES_NAME = "yt_cookies.txt"
YT_COOKIES_MAX = 240_000          # characters; the server already caps request bodies at 256 KB


def _yt_cookies_path(uid: str | None = None) -> Path | None:
    u = uid or ctx.uid_or_none()
    if not u:
        return None
    try:
        return config.user_dir(u) / "accounts" / YT_COOKIES_NAME
    except ValueError:
        return None                 # a malformed id: no cookies for it, and certainly no crash


def _cookie_lines(text: str) -> list:
    """The well-formed cookie lines of a Netscape cookies.txt: comments, blank lines and malformed lines
    are dropped (yt-dlp would skip them anyway), so a paste with a stray line still saves the real cookies."""
    out = []
    for raw in text.lstrip("\ufeff").splitlines():
        line = raw.strip()
        if not line:
            continue
        body = line[len("#HttpOnly_"):] if line.startswith("#HttpOnly_") else line
        if body.startswith("#"):
            continue
        parts = body.split("\t", 6)
        if len(parts) < 7 or not parts[0].strip() or " " in parts[0] or not parts[5].strip():
            continue
        if parts[4].strip() and not parts[4].strip().lstrip("-").isdigit():
            continue
        out.append(line)
    return out


def _json_flag(value, default=False) -> bool:
    """Read the boolean spellings used by browser-cookie JSON exporters."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off", ""}:
            return False
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    raise ValueError("Invalid boolean value in JSON cookies.")


def _json_expiration(value) -> int:
    """Convert numeric or ISO expirations to the Unix time used by Netscape files."""
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        raise ValueError("Invalid expiration in JSON cookies.")
    if isinstance(value, str):
        raw = value.strip()
        try:
            value = float(raw)
        except ValueError:
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return max(0, int(parsed.timestamp()))
            except (ValueError, OverflowError):
                raise ValueError("Invalid expiration in JSON cookies.") from None
    try:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError
        return max(0, int(number))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Invalid expiration in JSON cookies.") from None


def _json_cookie_lines(data) -> list:
    """Convert common extractor JSON exports to Netscape cookie lines.

    EditThisCookie and similar tools commonly return either a list or an object
    with a ``cookies`` list.  The stored representation remains Netscape because
    yt-dlp's ``cookiefile`` option does not accept JSON directly.
    """
    if isinstance(data, dict) and "cookies" in data:
        entries, defaults = data["cookies"], data
    elif isinstance(data, dict) and "name" in data and "value" in data:
        entries, defaults = [data], {}
    elif isinstance(data, list):
        entries, defaults = data, {}
    else:
        raise ValueError("JSON cookies must be an array or an object with a cookies array.")
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        raise ValueError("The cookies field in JSON must be an array.")

    lines = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        domain = entry.get("domain", defaults.get("domain"))
        name, value = entry.get("name"), entry.get("value")
        if domain is None or name is None or value is None:
            continue
        domain, name, value = str(domain).strip(), str(name).strip(), str(value)
        if not domain or not name or any(c in domain for c in " \t\r\n") or any(c in name + value for c in "\t\r\n"):
            continue
        domain_http_only = domain.startswith("#HttpOnly_")
        if domain_http_only:
            domain = domain[len("#HttpOnly_"):]
        if not domain:
            continue
        path = str(entry.get("path", defaults.get("path", "/")) or "/").strip()
        if not path.startswith("/") or any(c in path for c in "\t\r\n"):
            continue
        secure = _json_flag(entry.get("secure", defaults.get("secure")), False)
        http_only = _json_flag(entry.get("httpOnly", entry.get("httponly", defaults.get("httpOnly", defaults.get("httponly")))), domain_http_only) or domain_http_only
        host_value = entry.get("hostOnly", defaults.get("hostOnly"))
        include_value = entry.get("includeSubdomains", defaults.get("includeSubdomains"))
        if host_value is not None:
            host_only = _json_flag(host_value, not domain.startswith("."))
        elif include_value is not None:
            host_only = not _json_flag(include_value, domain.startswith("."))
        else:
            host_only = not domain.startswith(".")
        if host_only:
            domain, include = domain.lstrip("."), "FALSE"
        else:
            if not domain.startswith("."):
                domain = "." + domain
            include = "TRUE"
        expiry = entry.get("expirationDate", entry.get("expires", entry.get("expiry", entry.get(
            "expiration", defaults.get("expirationDate", defaults.get("expires", 0))))))
        expires = _json_expiration(expiry)
        prefix = "#HttpOnly_" if http_only else ""
        lines.append("\t".join((prefix + domain, include, path, "TRUE" if secure else "FALSE", str(expires), name, value)))
    if not lines:
        raise ValueError("No valid cookies were found in that JSON file. Use an extractor export with domain, name and value fields.")
    return lines


def _cookies_look_like_youtube(lines: list) -> bool:
    return any("youtube.com" in ln.split("\t", 1)[0] or "google.com" in ln.split("\t", 1)[0] for ln in lines)


def yt_cookies_status() -> dict:
    """What the browser may know: whether cookies are saved, how many, and when. Never the cookies themselves."""
    p = _yt_cookies_path()
    if p is None or not p.is_file():
        return {"has": False, "count": 0, "youtube": False, "updated": None}
    try:
        lines = _cookie_lines(p.read_text(encoding="utf-8", errors="ignore"))
        updated = int(p.stat().st_mtime)
    except OSError:
        return {"has": False, "count": 0, "youtube": False, "updated": None}
    return {"has": bool(lines), "count": len(lines), "youtube": _cookies_look_like_youtube(lines), "updated": updated}


def set_yt_cookies(text) -> dict:
    if isinstance(text, (dict, list)):
        try:
            text = json.dumps(text, ensure_ascii=False)
        except (TypeError, ValueError):
            raise ValueError("Those cookies could not be read as JSON.") from None
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Paste your cookies or choose a JSON/TXT file first, then save.")
    if len(text) > YT_COOKIES_MAX:
        raise ValueError("Those cookies are too big to save here. A JSON or cookies.txt export is usually only a few thousand characters.")
    stripped = text.lstrip("\ufeff \t\r\n")
    lowered = stripped.lower()
    if stripped.startswith("<") or "</textarea>" in lowered or "<svg" in lowered:
        # A page copied by accident (view-source, devtools, a chat snippet): never treat it as cookies, and
        # never let one stray tabbed line inside it slip through the Netscape parser below.
        raise ValueError("That looks like page HTML, not a cookies file. Nothing was saved. Paste your cookies JSON/TXT instead.")
    if stripped.startswith(("{", "[")):
        try:
            data = json.loads(stripped)
        except (TypeError, ValueError):
            raise ValueError("That JSON cookies file could not be read. Choose a valid extractor JSON export or a Netscape cookies.txt file.") from None
        lines = _json_cookie_lines(data)
    else:
        lines = _cookie_lines(text)
    if not lines:
        raise ValueError("That doesn't look like a cookies file. Choose a JSON extractor export or a Netscape cookies.txt file exported from youtube.com.")
    p = _yt_cookies_path()
    if p is None:
        raise ValueError("Sign in first, then save your cookies.")
    with _lock:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        body = "# Netscape HTTP Cookie File\n# This user's own YouTube sign-in, saved in Unknown Clipper Settings.\n" + "\n".join(lines) + "\n"
        tmp.write_text(body, encoding="utf-8")
        try:
            tmp.chmod(0o600)         # a sign-in session: readable by the app only
        except OSError:
            pass
        tmp.replace(p)
    ctx.bump()
    return yt_cookies_status()


def clear_yt_cookies() -> dict:
    p = _yt_cookies_path()
    if p is not None:
        try:
            p.unlink()
        except OSError:
            pass
    ctx.bump()
    return yt_cookies_status()


def user_yt_cookiefile(uid: str | None = None) -> str | None:
    """Path to this user's saved YouTube cookies, for yt-dlp's cookiefile. None when they have none."""
    p = _yt_cookies_path(uid)
    if p is None:
        return None
    try:
        if p.is_file() and p.stat().st_size > 0:
            return str(p)
    except OSError:
        pass
    return None


# ------------------------------------------------------------------ accounts
def _all() -> list:
    return [a for a in _read("accounts.json", []) if a.get("platform") in PLATFORM_NAMES]


def get(aid):
    return next((a for a in _all() if a["id"] == aid), None)


def list_accounts() -> list:
    return [{"id": a["id"], "platform": a["platform"], "label": PLATFORM_NAMES[a["platform"]], "name": a["name"],
             "added": a["added"], "detail": a.get("detail", ""), "needs_reauth": bool(a.get("needs_reauth"))} for a in _all()]


def _put(acc):
    with _lock:
        rest = [a for a in _all() if a["id"] != acc["id"]]
        _write("accounts.json", rest + [acc])


def remove(aid):
    with _lock:
        _write("accounts.json", [a for a in _all() if a["id"] != aid])


def _check(r, what):
    if r.status_code >= 400:
        raise RuntimeError(f"{what} failed ({r.status_code}): {r.text[:300]}")
    return r


# ------------------------------------------------------------------ YouTube
def youtube_ready() -> bool:
    return can_connect("youtube")


def _youtube_finish(code: str) -> dict:
    cid, secret = app_keys("google")
    tok = _check(httpx.post("https://oauth2.googleapis.com/token", data={
        "code": code, "client_id": cid, "client_secret": secret,
        "redirect_uri": redirect_for("youtube"), "grant_type": "authorization_code"}, timeout=30), "Google sign-in").json()
    if "refresh_token" not in tok:
        raise ValueError("Google did not return a long-lived sign-in. Remove Unknown Clipper's access in your Google account and connect again.")
    ch = _check(httpx.get("https://www.googleapis.com/youtube/v3/channels", params={"part": "snippet", "mine": "true"},
                          headers={"Authorization": f"Bearer {tok['access_token']}"}, timeout=30), "Reading the channel").json()
    if not ch.get("items"):
        raise ValueError("That Google account has no YouTube channel. Create one on YouTube, then connect again.")
    item = ch["items"][0]
    acc = {"id": f"yt_{item['id']}", "platform": "youtube", "name": item["snippet"]["title"], "added": time.time(),
           "refresh_token": tok["refresh_token"], "access_token": tok["access_token"],
           "expires": time.time() + tok.get("expires_in", 3600) - 60, "needs_reauth": False}
    _put(acc)
    return acc


def _yt_token(acc, proxy=None) -> str:
    if acc.get("expires", 0) > time.time():
        return acc["access_token"]
    cid, secret = app_keys("google")
    r = httpx.post("https://oauth2.googleapis.com/token", data={
        "client_id": cid, "client_secret": secret,
        "refresh_token": acc["refresh_token"], "grant_type": "refresh_token"}, timeout=30, proxy=proxy)
    if r.status_code >= 400:
        body = (r.text or "")[:300]
        if "invalid_grant" in body:
            # The saved sign-in is dead and no refresh can bring it back: it was revoked, the password changed, or
            # the Google app is still in "Testing", where Google ends every sign-in after seven days. Saying so once,
            # clearly, is better than failing every upload with a raw 400.
            name = acc.get("name") or "this YouTube channel"
            acc["needs_reauth"] = True
            acc.pop("access_token", None)
            acc["expires"] = 0
            _put(acc)
            raise ValueError(
                f"YouTube no longer accepts the saved sign-in for {name}. Connect that channel again to fix it: "
                "Settings → Accounts → YouTube → Connect. (Google ends a saved sign-in when it is revoked, the "
                "password changes, or the Google app is still in Testing mode, which expires after 7 days. "
                "Publishing the Google app, or connecting again, restores uploads.)")
        raise RuntimeError(f"Refreshing the YouTube sign-in failed ({r.status_code}): {body}")
    tok = r.json()
    acc.update(access_token=tok["access_token"], expires=time.time() + tok.get("expires_in", 3600) - 60,
               needs_reauth=False)
    _put(acc)
    return acc["access_token"]


def youtube_upload(acc, path: Path, title: str, description: str, tags: list, privacy: str, proxy=None):
    token = _yt_token(acc, proxy=proxy)
    meta = {"snippet": {"title": re.sub(r"[<>]", "", title)[:100] or "Clip", "description": re.sub(r"[<>]", "", description)[:4900],
                        "tags": tags[:15], "categoryId": "20"},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False, "embeddable": True,
                       "publicStatsViewable": True, "license": "youtube", "containsSyntheticMedia": False}}
    size = path.stat().st_size
    print(f"YouTube upload via {'WARP' if proxy else 'direct connection'}: {title[:50]}", flush=True)
    start = _check(httpx.post("https://www.googleapis.com/upload/youtube/v3/videos",
                              params={"uploadType": "resumable", "part": "snippet,status"}, json=meta,
                              headers={"Authorization": f"Bearer {token}", "X-Upload-Content-Type": "video/mp4",
                                       "X-Upload-Content-Length": str(size)}, timeout=60, proxy=proxy), "Starting the YouTube upload")
    with path.open("rb") as f:
        done = _check(httpx.put(start.headers["Location"], content=f.read(),
                                headers={"Authorization": f"Bearer {token}", "Content-Type": "video/mp4"}, timeout=900, proxy=proxy),
                      "Uploading to YouTube").json()
    return done["id"], f"https://www.youtube.com/shorts/{done['id']}"


def youtube_states(acc, ids: list, proxy=None) -> dict:
    """Read upload state directly; ``proxy`` is accepted only for old callers.

    Status polling is routine metadata, never an upload operation, so it does
    not open or use a WARP tunnel even if an old caller supplies one.
    """
    out = {}
    for i in range(0, len(ids), 50):
        r = _check(httpx.get("https://www.googleapis.com/youtube/v3/videos",
                             params={"part": "status,processingDetails", "id": ",".join(ids[i:i + 50])},
                             headers={"Authorization": f"Bearer {_yt_token(acc)}"}, timeout=30), "Checking the YouTube upload").json()
        seen = set()
        for it in r.get("items", []):
            st = it.get("status") or {}
            seen.add(it["id"])
            state = st.get("uploadStatus") or "uploaded"
            if (it.get("processingDetails") or {}).get("processingStatus") == "failed":
                state = "failed"
            out[it["id"]] = (state, st.get("failureReason") or st.get("rejectionReason") or "")
        for v in ids[i:i + 50]:
            if v not in seen:
                out[v] = ("deleted", "")
    return out


def youtube_views(acc, ids: list, proxy=None) -> dict:
    """Read views directly; view polling never uses the upload proxy."""
    out = {}
    for i in range(0, len(ids), 50):
        r = _check(httpx.get("https://www.googleapis.com/youtube/v3/videos",
                             params={"part": "statistics", "id": ",".join(ids[i:i + 50])},
                             headers={"Authorization": f"Bearer {_yt_token(acc)}"}, timeout=30), "Reading YouTube views").json()
        for it in r.get("items", []):
            out[it["id"]] = int(it["statistics"].get("viewCount", 0))
    return out


YOUTUBE_API_KEY = os.environ.get("UNKNOWN_CLIPPER_YOUTUBE_API_KEY", "")  # set in .env; never hardcode keys


def youtube_channel_stats_public(channel_id: str) -> dict:
    """Public channel statistics (subscribers, views, video count) using the YouTube Data API v3 key."""
    try:
        r = _check(httpx.get("https://www.googleapis.com/youtube/v3/channels",
                             params={"part": "statistics,snippet", "id": channel_id, "key": YOUTUBE_API_KEY},
                             timeout=30), "Reading YouTube channel stats").json()
        items = r.get("items", [])
        if not items:
            return {}
        it = items[0]
        stats = it.get("statistics", {})
        snippet = it.get("snippet", {})
        return {
            "title": snippet.get("title", ""),
            "subscribers": int(stats.get("subscriberCount", 0)) if stats.get("subscriberCount") is not None else None,
            "views": int(stats.get("viewCount", 0)) if stats.get("viewCount") is not None else None,
            "video_count": int(stats.get("videoCount", 0)) if stats.get("videoCount") is not None else None,
        }
    except Exception:  # noqa: BLE001
        return {}


def youtube_recent_videos_public(channel_id: str, max_results: int = 5) -> list:
    """Recent video IDs from a channel using the YouTube Data API v3 key."""
    try:
        r = _check(httpx.get("https://www.googleapis.com/youtube/v3/search",
                             params={"part": "id", "channelId": channel_id, "maxResults": max_results,
                                     "order": "date", "type": "video", "key": YOUTUBE_API_KEY},
                             timeout=30), "Reading YouTube recent videos").json()
        return [it["id"]["videoId"] for it in r.get("items", []) if it.get("id", {}).get("videoId")]
    except Exception:  # noqa: BLE001
        return []


def youtube_video_stats_public(video_ids: list) -> dict:
    """Public video statistics (views, likes, comments) using the YouTube Data API v3 key."""
    out = {}
    for i in range(0, len(video_ids), 50):
        try:
            r = _check(httpx.get("https://www.googleapis.com/youtube/v3/videos",
                                 params={"part": "statistics", "id": ",".join(video_ids[i:i + 50]),
                                         "key": YOUTUBE_API_KEY}, timeout=30), "Reading YouTube video stats").json()
            for it in r.get("items", []):
                s = it.get("statistics", {})
                out[it["id"]] = {
                    "views": int(s.get("viewCount", 0)) if s.get("viewCount") is not None else None,
                    "likes": int(s.get("likeCount", 0)) if s.get("likeCount") is not None else None,
                    "comments": int(s.get("commentCount", 0)) if s.get("commentCount") is not None else None,
                }
        except Exception:  # noqa: BLE001
            pass
    return out


INSTAGRAM_API_TOKEN = os.environ.get("UNKNOWN_CLIPPER_INSTAGRAM_API_TOKEN", "")  # set in .env; never hardcode tokens


def instagram_profile_stats(user_id: str, token: str | None = None) -> dict:
    """Public Instagram profile stats (followers, media count) using the Facebook Graph API."""
    tok = token or INSTAGRAM_API_TOKEN
    try:
        r = _check(httpx.get(f"{FB}/{user_id}",
                             params={"fields": "followers_count,media_count", "access_token": tok},
                             timeout=30), "Reading Instagram profile stats").json()
        return {
            "followers": int(r.get("followers_count", 0)) if r.get("followers_count") is not None else None,
            "posts": int(r.get("media_count", 0)) if r.get("media_count") is not None else None,
        }
    except Exception:  # noqa: BLE001
        return {}


def instagram_recent_media(user_id: str, token: str | None = None, max_results: int = 5) -> list:
    """Recent media IDs from an Instagram account using the Facebook Graph API."""
    tok = token or INSTAGRAM_API_TOKEN
    try:
        r = _check(httpx.get(f"{FB}/{user_id}/media",
                             params={"fields": "id", "limit": max_results, "access_token": tok},
                             timeout=30), "Reading Instagram recent media").json()
        return [it.get("id") for it in r.get("data", []) if it.get("id")]
    except Exception:  # noqa: BLE001
        return []


def instagram_media_insights(media_ids: list, token: str | None = None) -> dict:
    """Public media insights (plays, reach, likes) using the Facebook Graph API."""
    tok = token or INSTAGRAM_API_TOKEN
    out = {}
    for mid in media_ids:
        try:
            r = _check(httpx.get(f"{FB}/{mid}/insights",
                                 params={"metric": "plays,reach,likes", "access_token": tok},
                                 timeout=30), "Reading Instagram media insights").json()
            values = {}
            for item in r.get("data", []):
                metric = item.get("name", "")
                val_list = item.get("values", [])
                if val_list:
                    values[metric] = val_list[0].get("value")
            out[mid] = {
                "plays": values.get("plays"),
                "reach": values.get("reach"),
                "likes": values.get("likes"),
            }
        except Exception:  # noqa: BLE001
            pass
    return out


# ------------------------------------------------------------------ Instagram (Instagram Login, professional accounts)
def _instagram_finish_fb(code: str) -> dict:
    """Facebook login: the code becomes the person's access token (swapped for a 60-day one and renewed weekly), which
    names the Instagram accounts they shared; every one of them is connected, and the first is returned."""
    cid, secret = app_keys("instagram")
    tok = _check(httpx.get(f"{FB}/oauth/access_token", params={
        "client_id": cid, "client_secret": secret, "redirect_uri": redirect_for("instagram"), "code": code}, timeout=30),
        "Instagram sign-in").json()
    try:        # a person's token is swapped for a 60-day one; a business (system user) token never expires and stays as it is
        token = _fb_long(tok["access_token"], cid, secret)
    except Exception:  # noqa: BLE001
        token = tok["access_token"]
    ids, fb_user, scopes, page_ids = [], "", set(), []
    try:        # what was shared, from the token itself: Instagram accounts and Pages
        info = _check(httpx.get(f"{FB}/debug_token", params={"input_token": token, "access_token": f"{cid}|{secret}"}, timeout=30),
                      "Reading what was shared").json().get("data", {})
        fb_user = str(info.get("user_id") or "")
        scopes = set(info.get("scopes") or [])
        for g in info.get("granular_scopes") or []:
            sc = str(g.get("scope", ""))
            scopes.add(sc)
            if sc.startswith("instagram"):
                ids += [str(i) for i in g.get("target_ids") or []]
            elif sc.startswith("pages_"):
                page_ids += [str(i) for i in g.get("target_ids") or []]
    except Exception:  # noqa: BLE001
        pass
    fields = "instagram_business_account{id},connected_instagram_account{id}"
    pages = []
    try:        # the Pages the person manages, with the Instagram account linked to each
        pages = _check(httpx.get(f"{FB}/me/accounts", params={"fields": "id," + fields, "limit": 100, "access_token": token}, timeout=30),
                       "Reading the Instagram accounts").json().get("data", []) or []
    except Exception:  # noqa: BLE001
        pass
    seen = {str(p.get("id")) for p in pages}
    for pid in [p for p in dict.fromkeys(page_ids) if p not in seen][:20]:   # Pages shared through a business, not listed above
        try:
            pages.append(_check(httpx.get(f"{FB}/{pid}", params={"fields": "id," + fields, "access_token": token}, timeout=30),
                                "Reading a Page").json())
        except Exception:  # noqa: BLE001
            pass
    for p in pages:
        for k in ("instagram_business_account", "connected_instagram_account"):
            if (p.get(k) or {}).get("id"):
                ids.append(str(p[k]["id"]))
    ids = list(dict.fromkeys(ids))
    notes = []
    if not ids:     # a business (system user) sign-in: the Instagram account is an asset of that user, not behind a Page
        ids, notes = _ig_probe(token)
        if ids and ids[0] == "ig":      # only Instagram's own API knows this sign-in
            return _instagram_save(token)
    # what came back, for working out a failed connect (counts and permission names only, nothing personal)
    print(f"instagram connect: scopes={sorted(scopes)} pages={len(pages)} instagram={len(ids)} probe={notes}", flush=True)
    if not ids:
        why = f" (Meta shared: {', '.join(sorted(scopes)) or 'no permissions'}; Pages: {len(pages)}; {' '.join(notes)})"
        if scopes and not {"instagram_basic", "instagram_content_publish"} <= scopes:
            raise ValueError("Instagram was not shared. Connect again and leave every permission ticked." + why)
        if not pages:
            raise ValueError("No Instagram account was shared. Connect again and pick your Instagram account when Meta asks." + why)
        raise ValueError("The shared Facebook Page has no Instagram account linked. Link your Instagram Business or Creator "
                         "account to that Page (Instagram: Settings, Account type and tools, or the Page's settings), then connect again." + why)
    first = None
    for ig_id in ids[:5]:
        acc = _instagram_save_fb(token, ig_id, fb_user)
        first = first or acc
    return first


def _ig_probe(token: str):
    """Other places a Unified Login sign-in can name its Instagram accounts. Returns (ids, notes): notes say what
    each place returned (codes and counts only, nothing personal)."""
    ids, notes = [], []
    sub = "id,instagram_business_account{id},connected_instagram_account{id}"
    tries = [("me", f"{FB}/me", {"fields": "id"}),
             # where Meta's Unified login (every app made since late 2026) lists the Instagram accounts it shared
             ("assigned_ig", f"{FB}/me/assigned_instagram_accounts", {"fields": "id", "limit": 100}),
             ("assigned_pages", f"{FB}/me/assigned_pages", {"fields": sub}),
             ("ig_accounts", f"{FB}/me/instagram_accounts", {"fields": "id"}),
             ("ig_business", f"{FB}/me/instagram_business_accounts", {"fields": "id"})]
    for name, url, params in tries:
        try:
            r = httpx.get(url, params={**params, "access_token": token}, timeout=20)
        except Exception:  # noqa: BLE001
            notes.append(f"{name}:x"); continue
        try:
            j = r.json() or {}
        except Exception:  # noqa: BLE001
            j = {}
        if r.status_code >= 400:
            notes.append(f"{name}:{(j.get('error') or {}).get('code', r.status_code)}"); continue
        rows = j.get("data") if isinstance(j.get("data"), list) else None
        notes.append(f"{name}:{len(rows) if rows is not None else 'ok'}")
        for row in rows or []:
            if name == "assigned_pages":
                ids += [str((row.get(k) or {}).get("id")) for k in ("instagram_business_account", "connected_instagram_account")
                        if (row.get(k) or {}).get("id")]
            elif row.get("id"):
                ids.append(str(row["id"]))
    return list(dict.fromkeys(ids)), notes


def _fb_long(token: str, cid: str = "", secret: str = "") -> str:
    """A short-lived Facebook token swapped for a long-lived (60 day) one; the same call renews a long-lived one."""
    if not cid:
        cid, secret = app_keys("instagram")
    r = _check(httpx.get(f"{FB}/oauth/access_token", params={"grant_type": "fb_exchange_token", "client_id": cid,
                                                            "client_secret": secret, "fb_exchange_token": token}, timeout=30),
               "Keeping the Instagram sign-in").json()
    return r.get("access_token") or token


def _ig_page_token(user_token: str, ig_id: str) -> str:
    """The token of the Facebook Page the Instagram account is linked to. Publishing an Instagram post through
    Facebook's API is done with the Page's token, not the person's own token."""
    try:
        pages = httpx.get(f"{FB}/me/accounts", params={"fields": "id,access_token,instagram_business_account{id}",
                                                       "limit": 100, "access_token": user_token}, timeout=30).json().get("data") or []
    except Exception:  # noqa: BLE001
        return ""
    for p in pages:
        if str((p.get("instagram_business_account") or {}).get("id") or "") == str(ig_id):
            return str(p.get("access_token") or "")
    return ""


def _instagram_save_fb(token: str, ig_id: str, fb_user: str = "") -> dict:
    # account_type only exists on Instagram's own API; asking Facebook's for it fails the whole read
    me = _check(httpx.get(f"{FB}/{ig_id}", params={"fields": "id,username", "access_token": token}, timeout=30),
                "Reading the Instagram account").json()
    kind = str(me.get("account_type") or "")
    acc = {"id": f"ig_{me.get('id') or ig_id}", "platform": "instagram", "api": "facebook", "name": "@" + str(me.get("username") or ig_id),
           "added": time.time(), "user_id": str(me.get("id") or ig_id), "token": token, "token_time": time.time(),
           "fb_user": fb_user, "page_token": _ig_page_token(token, str(me.get("id") or ig_id)),
           "detail": {"BUSINESS": "Business account", "MEDIA_CREATOR": "Creator account"}.get(kind.upper(), "")}
    _put(acc)
    return acc


def meta_user(signed_request: str) -> str:
    """The Facebook user id inside a signed request from Meta (the removal and deletion callbacks), after checking
    it was signed with this app's secret. Raises ValueError if it was not."""
    try:
        sig, payload = (signed_request or "").split(".", 1)
        want = base64.urlsafe_b64encode(hmac.new(app_keys("instagram")[1].encode(), payload.encode(), hashlib.sha256).digest()).rstrip(b"=")
        if not hmac.compare_digest(sig.encode(), want):
            raise ValueError
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return str(data["user_id"])
    except Exception:  # noqa: BLE001
        raise ValueError("That request was not signed by Meta.") from None


def forget_facebook_user(fb_user: str) -> int:
    """Remove every Instagram account connected by this Facebook person, for whoever in Unknown Clipper connected it."""
    if not fb_user:
        return 0
    n = 0
    users = config.DATA_DIR / "users"
    for d in users.iterdir() if users.is_dir() else []:
        f = d / "accounts" / "accounts.json"
        try:
            items = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        keep = [a for a in items if not (a.get("platform") == "instagram" and a.get("fb_user") == fb_user)]
        if len(keep) != len(items):
            with _lock:
                f.write_text(json.dumps(keep, indent=1), encoding="utf-8")
            n += len(items) - len(keep)
    return n


def _instagram_finish(code: str) -> dict:
    # Every Instagram connect now runs through Facebook Login (Unified Login): the code is swapped for the person's
    # token, and the Instagram account is the one linked to a Facebook Page they manage.
    return _instagram_finish_fb(code)


def _instagram_save(token: str) -> dict:
    """Save an account from a token pasted from the Meta dashboard. A Facebook user token finds the Instagram
    account behind the person's Pages; a token that already belongs to the Instagram account is read directly."""
    try:        # a token made in the dashboard's "Generate access tokens" lasts about an hour; the swap makes it 60 days
        token = _fb_long(token)
    except Exception:  # noqa: BLE001 - a token that cannot be swapped (a system user's) is used as it is
        pass
    try:
        pages = _check(httpx.get(f"{FB}/me/accounts", params={"fields": "instagram_business_account{id}",
                                                              "access_token": token, "limit": 100}, timeout=30),
                       "Reading the Instagram accounts").json().get("data") or []
        for p in pages:
            ig = (p.get("instagram_business_account") or {}).get("id")
            if ig:
                return _instagram_save_fb(token, str(ig))
    except Exception:  # noqa: BLE001
        pass
    me = _check(httpx.get(f"{FB}/me", params={"fields": "id,username", "access_token": token}, timeout=30),
                "Reading the Instagram account").json()
    ig_id = str(me.get("id") or "")
    if not ig_id:
        raise ValueError("That token does not name an Instagram account.")
    kind = str(me.get("account_type") or "")
    acc = {"id": f"ig_{ig_id}", "platform": "instagram", "api": "facebook", "name": "@" + str(me.get("username") or ig_id),
           "added": time.time(), "user_id": ig_id, "token": token, "token_time": time.time(), "fb_user": "",
           "page_token": _ig_page_token(token, ig_id),
           "detail": {"BUSINESS": "Business account", "MEDIA_CREATOR": "Creator account"}.get(kind.upper(), "")}
    _put(acc)
    return acc


def instagram_add(token: str) -> dict:
    """An account added with a token pasted from the Meta app dashboard (older way; Connect is the normal one)."""
    return _instagram_save(token.strip())


def _ig_host(acc) -> str:
    return FB if acc.get("api") == "facebook" else IG


def _ig_token(acc) -> str:
    if acc.get("api") == "facebook":
        if time.time() - acc.get("token_time", 0) > 7 * 86400:      # renewed weekly, so it never lapses while Unknown Clipper is used
            try:
                acc.update(token=_fb_long(acc["token"]), token_time=time.time())
                page = _ig_page_token(acc["token"], acc.get("user_id", ""))
                if page:
                    acc["page_token"] = page
                _put(acc)
            except Exception:  # noqa: BLE001 - keep using the current token until it truly expires
                pass
        # publishing uses the Page's token; the person's token is the fallback (older connections, read-only use)
        return acc.get("page_token") or acc["token"]
    if time.time() - acc.get("token_time", 0) > 7 * 86400:  # tokens last 60 days; refresh weekly
        try:
            r = _check(httpx.get(f"{IG}/refresh_access_token", params={"grant_type": "ig_refresh_token"},
                                 headers={"Authorization": f"Bearer {acc['token']}"}, timeout=30), "Refreshing").json()
            acc.update(token=r["access_token"], token_time=time.time())
            _put(acc)
        except Exception:  # noqa: BLE001 - keep using the current token until it truly expires
            pass
    return acc["token"]


def instagram_upload(acc, path: Path, caption: str, job_id: str = "", proxy=None):
    """A Reel. A public signed URL is used only on a direct upload; with WARP,
    send the bytes through the resumable endpoint so the file itself uses that
    tunnel. Status polling stays direct and is not part of the upload bytes."""
    token = _ig_token(acc)
    auth = {"Authorization": f"Bearer {token}"}
    uid, IG = acc["user_id"], _ig_host(acc)
    reachable = config.PUBLIC_URL.startswith("https://") and not any(h in config.PUBLIC_URL for h in ("localhost", "127.0.0.1", "[::1]", ".local", ".test"))
    if reachable and job_id:   # Meta fetches the signed public URL itself; no upload proxy needed
        box = _check(httpx.post(f"{IG}/{uid}/media", data={"media_type": "REELS", "video_url": clip_link(job_id, path.name),
                                                           "caption": caption[:2200], "share_to_feed": "true"},
                                headers=auth, timeout=60), "Starting the Instagram post").json()
    else:
        box = _check(httpx.post(f"{IG}/{uid}/media", data={"media_type": "REELS", "upload_type": "resumable",
                                                           "caption": caption[:2200], "share_to_feed": "true"},
                                headers=auth, timeout=60, proxy=proxy), "Starting the Instagram upload").json()
        with path.open("rb") as f:
            _check(httpx.post(f"{IG_UPLOAD}/{box['id']}", content=f.read(),
                              headers={"Authorization": f"OAuth {token}", "offset": "0",
                                       "file_size": str(path.stat().st_size)}, timeout=900, proxy=proxy),
                   "Uploading to Instagram (posting from a computer needs a public https address)")
    for _ in range(90):
        st = _check(httpx.get(f"{IG}/{box['id']}", params={"fields": "status_code,status"}, headers=auth, timeout=30),
                    "Checking the Instagram upload").json()
        if st.get("status_code") in ("FINISHED", "PUBLISHED"):
            break
        if st.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram rejected the video: {st.get('status', st['status_code'])}")
        time.sleep(6)
    else:
        raise RuntimeError("Instagram took too long to process the video.")
    pub = _check(httpx.post(f"{IG}/{uid}/media_publish", data={"creation_id": box["id"]}, headers=auth, timeout=60,
                            proxy=proxy), "Publishing on Instagram").json()
    link = ""
    try:
        link = httpx.get(f"{IG}/{pub['id']}", params={"fields": "permalink"}, headers=auth, timeout=30).json().get("permalink", "")
    except Exception:  # noqa: BLE001
        pass
    return pub["id"], link


def instagram_views(acc, media_id: str):
    r = httpx.get(f"{_ig_host(acc)}/{media_id}/insights", params={"metric": "views"},
                  headers={"Authorization": f"Bearer {_ig_token(acc)}"}, timeout=30)
    if r.status_code != 200:
        return None
    data = r.json().get("data", [])
    return int(data[0]["values"][0]["value"]) if data else None


def instagram_media_counts(acc, media_id: str) -> dict:
    """Likes and comments from the media's basic fields. Unlike the insights endpoint these
    need no insights permission, so they read on connections whose app was never granted it.
    Counts are None when they cannot be read."""
    r = httpx.get(f"{_ig_host(acc)}/{media_id}", params={"fields": "like_count,comments_count"},
                  headers={"Authorization": f"Bearer {_ig_token(acc)}"}, timeout=30)
    if r.status_code != 200:
        return {}
    d = r.json()
    return {"likes": d.get("like_count"), "comments": d.get("comments_count")}


def _ig_message_token(acc) -> str:
    """The token for Instagram Messaging: the Page's access token (needed to send DMs),
    or the person's own token as a fallback for older connections."""
    return acc.get("page_token") or _ig_token(acc)


def instagram_send_message(acc, recipient_id: str, text: str) -> dict:
    """Send an Instagram direct message through Meta's Graph API.

    recipient_id is the Page-scoped ID of the person you're messaging — the one
    who has messaged your connected Page (or their Instagram id once linked).
    text is the message, up to about 1000 characters. Returns the API response,
    or raises RuntimeError if the send failed.
    """
    token = _ig_message_token(acc)
    if not token:
        raise RuntimeError("This Instagram account has no access token. Connect it again.")
    body = {"recipient": {"id": str(recipient_id)}, "message": {"text": text[:1000]}}
    _check(httpx.post(f"{FB}/me/messages", json=body,
                      headers={"Authorization": f"Bearer {token}"}, timeout=30),
           "Sending the Instagram message")
    return {"ok": True}


# ------------------------------------------------------------------ TikTok (Login Kit + Content Posting API)
def _tt(r, what):
    """TikTok answers with an "error" object even on success; anything but "ok" is a failure."""
    try:
        data = r.json()
    except ValueError:
        data = {}
    err = data.get("error") if isinstance(data.get("error"), dict) else {}
    if r.status_code >= 400 or (err and err.get("code") not in (None, "ok")) or (isinstance(data.get("error"), str)):
        code = err.get("code") or data.get("error") or r.status_code
        msg = err.get("message") or data.get("error_description") or r.text[:200]
        e = RuntimeError(f"{what} failed ({code}): {msg}")
        e.code = code
        raise e
    return data


def _tt_tokens(form: dict) -> dict:
    cid, secret = app_keys("tiktok")
    return _tt(httpx.post(f"{TT}/oauth/token/", data={"client_key": cid, "client_secret": secret, **form},
                          headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=30), "TikTok sign-in")


def _tiktok_finish(code: str) -> dict:
    tok = _tt_tokens({"code": code, "grant_type": "authorization_code", "redirect_uri": redirect_for("tiktok")})
    if "video.publish" not in str(tok.get("scope", "")):
        raise ValueError("Unknown Clipper needs permission to post videos. Connect again and allow posting.")
    acc = {"id": f"tt_{tok['open_id']}", "platform": "tiktok", "name": "TikTok account", "added": time.time(),
           "open_id": tok["open_id"], "access_token": tok["access_token"], "refresh_token": tok["refresh_token"],
           "expires": time.time() + int(tok.get("expires_in", 7200)) - 120}
    try:
        info = _tiktok_creator(acc)
        acc["name"] = "@" + info["creator_username"] if info.get("creator_username") else info.get("creator_nickname") or acc["name"]
    except Exception:  # noqa: BLE001 - the name is only for showing
        pass
    _put(acc)
    return acc


def _tt_token(acc) -> str:
    if acc.get("expires", 0) > time.time():
        return acc["access_token"]
    tok = _tt_tokens({"grant_type": "refresh_token", "refresh_token": acc["refresh_token"]})
    # every refresh hands out a new refresh token and retires the old one: keep the new one straight away
    acc.update(access_token=tok["access_token"], refresh_token=tok.get("refresh_token", acc["refresh_token"]),
               expires=time.time() + int(tok.get("expires_in", 7200)) - 120)
    _put(acc)
    return acc["access_token"]


def _tt_post(acc, path_, body, what, proxy=None):
    return _tt(httpx.post(f"{TT}{path_}", json=body, timeout=60, proxy=proxy,
                          headers={"Authorization": f"Bearer {_tt_token(acc)}", "Content-Type": "application/json; charset=UTF-8"}),
               what).get("data") or {}


def _tiktok_creator(acc) -> dict:
    return _tt_post(acc, "/post/publish/creator_info/query/", {}, "Reading the TikTok account")


# Unknown Clipper's visibility setting -> what TikTok calls it, best first
TT_PRIVACY = {"public": ["PUBLIC_TO_EVERYONE", "FOLLOWER_OF_CREATOR", "MUTUAL_FOLLOW_FRIENDS"],
              "unlisted": ["MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR"], "private": ["SELF_ONLY"]}


def _tt_chunks(size: int) -> tuple:
    """(chunk size, how many). Up to 64 MB goes in one piece; bigger files in 10 MB pieces, the last one taking the rest."""
    if size <= 64_000_000:
        return size, 1
    return 10_000_000, size // 10_000_000


def tiktok_upload(acc, path: Path, caption: str, privacy: str = "public", proxy=None):
    info = _tiktok_creator(acc)
    options = info.get("privacy_level_options") or ["SELF_ONLY"]
    level = next((p for p in TT_PRIVACY.get(privacy, ["SELF_ONLY"]) if p in options), "SELF_ONLY" if "SELF_ONLY" in options else options[0])
    size = path.stat().st_size
    chunk, count = _tt_chunks(size)

    def init(lv):
        return _tt_post(acc, "/post/publish/video/init/", {
            "post_info": {"title": caption[:2200], "privacy_level": lv, "disable_duet": False, "disable_comment": False,
                          "disable_stitch": False, "video_cover_timestamp_ms": 1000},
            "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}},
            "Starting the TikTok post", proxy=proxy)
    note = ""
    try:
        box = init(level)
    except RuntimeError as e:
        # A TikTok app that has not passed TikTok's review can only post privately: post privately, and say so.
        if "unaudited" not in str(getattr(e, "code", "")) or level == "SELF_ONLY" or "SELF_ONLY" not in options:
            raise
        level, note = "SELF_ONLY", "Posted as private: this server's TikTok app hasn't passed TikTok's review yet."
        box = init(level)
    with path.open("rb") as f:
        for n in range(count):
            first = n * chunk
            last = size - 1 if n == count - 1 else first + chunk - 1
            part = f.read(last - first + 1)
            r = httpx.put(box["upload_url"], content=part, timeout=900, proxy=proxy, headers={
                "Content-Type": "video/mp4", "Content-Length": str(len(part)), "Content-Range": f"bytes {first}-{last}/{size}"})
            if r.status_code not in (200, 201, 206):
                raise RuntimeError(f"Uploading to TikTok failed ({r.status_code}): {r.text[:200]}")
    for _ in range(120):
        st = _tt_post(acc, "/post/publish/status/fetch/", {"publish_id": box["publish_id"]}, "Checking the TikTok post")
        if st.get("status") == "PUBLISH_COMPLETE":
            break
        if st.get("status") == "FAILED":
            raise RuntimeError(f"TikTok did not publish the video: {st.get('fail_reason') or 'no reason given'}")
        time.sleep(5)
    else:
        raise RuntimeError("TikTok took too long to publish the video.")
    ids = st.get("publicaly_available_post_id") or st.get("publicly_available_post_id") or []
    user = info.get("creator_username") or ""
    url = f"https://www.tiktok.com/@{user}/video/{ids[0]}" if ids and user else ""
    if note:
        acc["detail"] = "Posts are private until this server's TikTok app is reviewed"
        _put(acc)
    return str(ids[0]) if ids else box["publish_id"], url
