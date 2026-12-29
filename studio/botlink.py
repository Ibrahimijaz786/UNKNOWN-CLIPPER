"""UNKNOWN CLIPPER Discord bot glue: the bot token and Discord <-> Unknown Clipper account links.

Stored in DATA_DIR/bot.json (0600): {"token": ..., "pending": {code_hash: {d, n, exp}},
"links": {discord_id: {u, e, n, at}}}. The bot authenticates with the token (X-Bot-Token header);
a link is made when the user types the 6-digit code (shown by the bot in Discord) into their
Unknown Clipper settings page within 10 minutes.
"""
import hashlib
import json
import secrets
import threading
import time
from pathlib import Path

from . import config

_lock = threading.Lock()
TTL = 600


def _file() -> Path:
    return config.DATA_DIR / "bot.json"


def _load() -> dict:
    try:
        d = json.loads(_file().read_text())
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(d: dict):
    f = _file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d))
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(f)


def _data() -> dict:
    d = _load()
    if not d.get("token"):
        d["token"] = secrets.token_urlsafe(32)
        d.setdefault("pending", {})
        d.setdefault("links", {})
        _save(d)
    d.setdefault("pending", {})
    d.setdefault("links", {})
    return d


def token() -> str:
    with _lock:
        return _data()["token"]


def _hash(code: str) -> str:
    return hashlib.sha256(str(code).encode()).hexdigest()


def _prune(d: dict):
    now = time.time()
    for h in [h for h, p in d["pending"].items() if (p.get("exp") or 0) < now]:
        d["pending"].pop(h, None)


def start_link(discord_id: str, discord_name: str = "") -> tuple:
    """A fresh 6-digit code for this Discord user (any older code for them dies)."""
    code = f"{secrets.randbelow(1_000_000):06d}"
    with _lock:
        d = _data()
        _prune(d)
        for h in [h for h, p in d["pending"].items() if p.get("d") == discord_id]:
            d["pending"].pop(h, None)
        d["pending"][_hash(code)] = {"d": str(discord_id), "n": str(discord_name)[:80], "exp": time.time() + TTL}
        _save(d)
    return code, TTL


def complete_link(code: str, uid: str, email: str):
    """The website side: swap a valid code for a link. Returns the Discord id, or None."""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(code) != 6:
        return None
    with _lock:
        d = _data()
        _prune(d)
        p = d["pending"].pop(_hash(code), None)
        if not p:
            _save(d)
            return None
        did = p["d"]
        for other in [x for x, l in d["links"].items() if l.get("u") == uid]:
            d["links"].pop(other, None)
        d["links"][did] = {"u": uid, "e": email, "n": p.get("n", ""), "at": time.time()}
        _save(d)
        return did


def by_discord(discord_id: str):
    with _lock:
        l = _data()["links"].get(str(discord_id or ""))
        return dict(l) if l else None


def by_user(uid: str):
    with _lock:
        for did, l in _data()["links"].items():
            if l.get("u") == uid:
                return did, dict(l)
        return None, None


def unlink_discord(discord_id: str) -> bool:
    with _lock:
        d = _data()
        ok = d["links"].pop(str(discord_id or ""), None) is not None
        if ok:
            _save(d)
        return ok


def unlink_user(uid: str) -> bool:
    with _lock:
        d = _data()
        gone = [x for x, l in d["links"].items() if l.get("u") == uid]
        for x in gone:
            d["links"].pop(x, None)
        if gone:
            _save(d)
        return bool(gone)
