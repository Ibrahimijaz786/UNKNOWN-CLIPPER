"""Server-side clipping access, source limits and the admin user whitelist.

The browser can ask for a change, but only the admin routes in ``server.py``
can call the update functions.  Every creation path eventually goes through
``check_new_source``; source usage is stored per job so a batch item is counted
once and retrying the same job never consumes another slot.

The defaults are the policy requested for non-admin accounts: three source
videos in the server's current calendar month and a one-hour source duration.
Admins are exempt from those two non-admin limits.  A zero limit means
unlimited when an administrator deliberately configures it that way.
"""
import json
import math
import threading
import time

import sqlalchemy as sa

from . import auth, config, db


DEFAULTS = {
    "creation_enabled": True,       # false: only admins may create clips/videos
    "whitelist_enabled": False,     # true: only listed user ids may clip
    "monthly_limit": 3,             # source jobs per calendar month, non-admins
    "max_duration_seconds": 3600,   # source duration, non-admins; zero = unlimited
}
_KEY = "default"
_lock = threading.RLock()
_creation_lock = threading.RLock()
_ready = False
_backfilled = False


class Refused(ValueError):
    """A policy refusal with the HTTP status the web layer should return."""
    def __init__(self, message, status=403):
        super().__init__(message)
        self.status = status


def creation_lock():
    """The re-entrant lock shared by route batches and every jobs.create call.

    Checking a batch and writing its usage rows must be one critical section;
    otherwise two requests can both see the same free monthly slots.
    """
    return _creation_lock


def _ensure():
    global _ready
    if _ready:
        return
    with _lock:
        if not _ready:
            db.init()
            _ready = True


def _clean_number(value, name, maximum):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number.")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a number.")
    if not math.isfinite(number) or number < 0 or number > maximum:
        raise ValueError(f"{name} is outside the allowed range.")
    return int(number) if number.is_integer() else number


def _clean_settings(patch):
    if not isinstance(patch, dict):
        raise ValueError("Those settings aren't valid.")
    out = {}
    for key, value in patch.items():
        # Accept the descriptive aliases used by API clients as well as the
        # short names used by the admin page.
        if key in ("admin_only",):
            if not isinstance(value, bool):
                raise ValueError("The clipping creation switch must be on or off.")
            out["creation_enabled"] = not value
            continue
        if key in ("monthly_source_limit", "monthly_count"):
            key = "monthly_limit"
        if key in ("max_source_duration", "max_duration"):
            key = "max_duration_seconds"
        if key in ("clipping_enabled", "allow_non_admin", "admin_toggle"):
            key = "creation_enabled"
        if key == "whitelist":
            key = "whitelist_enabled"
        if key == "max_duration_minutes":
            out["max_duration_seconds"] = _clean_number(value, "Maximum duration", 10080) * 60
            continue
        if key not in DEFAULTS:
            continue
        if key in ("creation_enabled", "whitelist_enabled"):
            if not isinstance(value, bool):
                raise ValueError("Clipping switches must be on or off.")
            out[key] = value
        elif key == "monthly_limit":
            out[key] = _clean_number(value, "Monthly source limit", 100000)
        else:
            out[key] = _clean_number(value, "Maximum source duration", 604800)
    return out


def _read_settings(conn=None):
    _ensure()
    def read(c):
        row = c.execute(sa.select(db.clipping_settings.c.value).where(
            db.clipping_settings.c.key == _KEY)).first()
        try:
            saved = json.loads(row[0]) if row else {}
        except (TypeError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        return {**DEFAULTS, **_clean_settings(saved)}
    if conn is not None:
        return read(conn)
    with db.engine.connect() as c:
        return read(c)


def settings():
    return _read_settings()


def update_settings(patch, conn=None):
    """Persist admin-approved policy values. No user-controlled route calls this."""
    # A batch holds this same re-entrant lock while it checks and records all
    # of its items.  Do not let an administrator change the policy halfway
    # through that critical section.
    with _creation_lock:
        return _update_settings(patch, conn)


def _update_settings(patch, conn=None):
    clean = _clean_settings(patch)
    if not clean:
        return _read_settings(conn)
    def write(c):
        current = _read_settings(c)
        current.update(clean)
        c.execute(sa.delete(db.clipping_settings).where(db.clipping_settings.c.key == _KEY))
        c.execute(db.clipping_settings.insert().values(key=_KEY, value=json.dumps(current, sort_keys=True),
                                                       updated_at=time.time()))
        return current
    if conn is not None:
        return write(conn)
    with db.engine.begin() as c:
        return write(c)


def _month_window(now=None):
    now = time.time() if now is None else float(now)
    lt = time.localtime(now)
    start = time.mktime((lt.tm_year, lt.tm_mon, 1, 0, 0, 0, 0, 0, -1))
    if lt.tm_mon == 12:
        end = time.mktime((lt.tm_year + 1, 1, 1, 0, 0, 0, 0, 0, -1))
    else:
        end = time.mktime((lt.tm_year, lt.tm_mon + 1, 1, 0, 0, 0, 0, 0, -1))
    return start, end


def backfill():
    """Add usage rows for jobs saved before this policy was introduced.

    This is idempotent.  It is called lazily as well as at startup so an old
    installation cannot bypass the monthly count by simply upgrading.
    """
    global _backfilled
    _ensure()
    with _lock:
        if _backfilled:
            return
        _backfilled = True
    from . import jobs
    with db.engine.begin() as c:
        for job in jobs.all_jobs():
            uid = job.get("user")
            jid = job.get("id")
            if not uid or not jid or job.get("kind", "video") not in ("video", "live"):
                continue
            try:
                created = float(job.get("created") or 0)
            except (TypeError, ValueError, OverflowError):
                continue
            if not created or c.execute(sa.select(db.source_usage.c.job_id).where(
                    db.source_usage.c.job_id == jid)).first():
                continue
            source = job.get("source") or {}
            try:
                duration = float(job.get("duration") or source.get("duration") or 0)
            except (TypeError, ValueError, OverflowError):
                duration = 0
            c.execute(db.source_usage.insert().values(
                job_id=jid, user_id=uid, created_at=created, kind=job.get("kind", "video"),
                source_type=str(source.get("type") or "")[:20], duration=max(0, duration)))


def record_source(job, conn=None):
    """Record one accepted source job, at most once for its lifetime."""
    _ensure()
    uid, jid = job.get("user"), job.get("id")
    if not uid or not jid:
        return
    source = job.get("source") or {}
    try:
        duration = float(job.get("duration") or source.get("duration") or 0)
    except (TypeError, ValueError, OverflowError):
        duration = 0
    values = {"job_id": jid, "user_id": uid, "created_at": float(job.get("created") or time.time()),
              "kind": job.get("kind", "video"), "source_type": str(source.get("type") or "")[:20],
              "duration": max(0, duration)}
    def write(c):
        if c.execute(sa.select(db.source_usage.c.job_id).where(db.source_usage.c.job_id == jid)).first():
            return
        c.execute(db.source_usage.insert().values(**values))
    if conn is not None:
        write(conn)
    else:
        with db.engine.begin() as c:
            write(c)


def remove_source(job_id):
    """Roll back usage only when a just-created job is discarded before use."""
    _ensure()
    with db.engine.begin() as c:
        c.execute(sa.delete(db.source_usage).where(db.source_usage.c.job_id == job_id))


def monthly_usage(uid, now=None):
    _ensure()
    backfill()
    start, end = _month_window(now)
    with db.engine.connect() as c:
        return int(c.execute(sa.select(sa.func.count()).select_from(db.source_usage).where(
            db.source_usage.c.user_id == uid,
            db.source_usage.c.created_at >= start,
            db.source_usage.c.created_at < end)).scalar() or 0)


def whitelist_ids():
    _ensure()
    with db.engine.connect() as c:
        return {r[0] for r in c.execute(sa.select(db.clipping_whitelist.c.user_id))}


def set_whitelist(uid, enabled, conn=None):
    with _creation_lock:
        return _set_whitelist(uid, enabled, conn)


def _set_whitelist(uid, enabled, conn=None):
    _ensure()
    if not isinstance(enabled, bool):
        raise ValueError("Whitelist access must be on or off.")
    def write(c):
        user = c.execute(sa.select(db.users.c.id).where(db.users.c.id == uid)).first()
        if not user:
            raise Refused("No such account", 404)
        if enabled:
            if not c.execute(sa.select(db.clipping_whitelist.c.user_id).where(
                    db.clipping_whitelist.c.user_id == uid)).first():
                c.execute(db.clipping_whitelist.insert().values(user_id=uid, added_at=time.time()))
        else:
            c.execute(sa.delete(db.clipping_whitelist).where(db.clipping_whitelist.c.user_id == uid))
        return enabled
    if conn is not None:
        return write(conn)
    with db.engine.begin() as c:
        return write(c)


def _fresh_user(uid):
    user = auth.get_user(uid)
    if not user or user.disabled:
        raise Refused("This account is not available.", 403)
    return user


def _notify_refusal(uid, title, body, ref):
    """Leave a bell notification as well as returning the HTTP error.

    The ref makes repeated clicks/background checks harmless: at most one
    notice for this policy state (or this user's current quota month).
    """
    try:
        from . import notices
        notices.add(uid, "account", title, body, "/app", ref=ref)
    except Exception:  # noqa: BLE001 - the refusal itself must still reach the caller
        pass


def _check_access(user, policy):
    if user.is_admin:
        return
    if not policy["creation_enabled"]:
        _notify_refusal(user.id, "Clipping is admin-only for now",
                        "The administrator has paused clipping for non-admin accounts.",
                        f"clipping-off-{time.strftime('%Y-%m')}")
        raise Refused("Clipping creation is currently limited to admins. Please try again when it is reopened.", 403)
    if policy["whitelist_enabled"] and user.id not in whitelist_ids():
        _notify_refusal(user.id, "Clipping access needs approval",
                        "Your account is not on the clipping whitelist. Contact the administrator.",
                        f"clipping-whitelist-{user.id}")
        raise Refused("Your account is not on the clipping whitelist. Contact the administrator if you need access.", 403)


def _check_duration(user, duration, policy):
    if user.is_admin:
        return
    try:
        seconds = float(duration or 0)
    except (TypeError, ValueError, OverflowError):
        return
    if not math.isfinite(seconds) or seconds <= 0:
        return
    limit = policy["max_duration_seconds"]
    if limit and seconds > float(limit):
        minutes = int(limit // 60) if limit >= 60 else limit
        _notify_refusal(user.id, "Source video is too long",
                        f"Non-admin source videos must be {minutes:g} minutes or shorter.", "clipping-duration")
        raise Refused(f"Source videos for non-admin accounts must be {minutes:g} minutes or shorter.", 413)


def check_new_source(uid, count=1, durations=None, check_quota=True):
    """Check access, the whole batch's monthly count and any known durations.

    ``count=0`` checks only access (useful before starting an automatic live
    recording).  Callers creating a batch pass every item's count and duration
    together, so a partially accepted batch cannot slip past the quota.
    """
    _ensure()
    user = _fresh_user(uid)
    policy = _read_settings()
    _check_access(user, policy)
    if user.is_admin:
        return {"allowed": True, "used": 0}
    try:
        count = int(count)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Bad source count.")
    if count < 0:
        raise ValueError("Bad source count.")
    if isinstance(durations, (int, float)) or durations is None:
        durations = [durations]
    for duration in durations or []:
        _check_duration(user, duration, policy)
    used = monthly_usage(uid) if count and check_quota else 0
    limit = policy["monthly_limit"]
    if count and check_quota and limit and used + count > float(limit):
        _notify_refusal(uid, "Monthly clipping limit reached",
                        f"You have used {used} of {limit:g} source videos this month. This batch needs {count}.",
                        f"clipping-quota-{uid}-{time.strftime('%Y-%m')}")
        raise Refused(f"You can add {limit:g} source videos per calendar month. You have used {used} this month; "
                      f"this batch needs {count}.", 429)
    return {"allowed": True, "used": used, "count": count}


def check_existing(job):
    """Check a clip-producing action on an already accepted source job.

    The source was counted when its job was created.  Retrying, Clip anyway,
    re-rendering and making a live clip therefore do not consume another monthly
    source slot, but the global creation switch and whitelist still apply.
    """
    _ensure()
    user = _fresh_user(job.get("user"))
    policy = _read_settings()
    _check_access(user, policy)
    source = job.get("source") or {}
    _check_duration(user, job.get("duration") or source.get("duration"), policy)
    return True


def check_source_duration(uid, duration):
    """Enforce the duration after metadata/probing when it was not known earlier."""
    _ensure()
    user = _fresh_user(uid)
    _check_duration(user, duration, _read_settings())


def duration_limit(uid):
    """Seconds a non-admin live/source recording may run; None means unlimited."""
    _ensure()
    user = _fresh_user(uid)
    if user.is_admin:
        return None
    value = _read_settings()["max_duration_seconds"]
    return float(value) if value else None


def status_for(user):
    """Safe, per-user policy information for the main panel (never the user list)."""
    _ensure()
    uid = user.id if hasattr(user, "id") else str(user)
    fresh = auth.get_user(uid) or user
    policy = _read_settings()
    admin = bool(getattr(fresh, "is_admin", False))
    listed = uid in whitelist_ids()
    used = monthly_usage(uid) if not admin else 0
    limit = policy["monthly_limit"]
    allowed = admin or (policy["creation_enabled"] and (not policy["whitelist_enabled"] or listed)
                        and (not limit or used < float(limit)))
    return {
        "is_admin": admin,
        "creation_enabled": policy["creation_enabled"],
        "whitelist_enabled": policy["whitelist_enabled"],
        "whitelisted": admin or listed,
        "can_create": allowed,
        "monthly_used": used,
        "monthly_limit": policy["monthly_limit"] if not admin else None,
        "max_duration_seconds": policy["max_duration_seconds"] if not admin else None,
        "month_start": _month_window()[0],
    }


def admin_state():
    """Admin-only policy, whitelist and account choices for the admin page."""
    _ensure()
    backfill()
    policy = _read_settings()
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.users).order_by(db.users.c.email)).all()
        listed = {r[0] for r in c.execute(sa.select(db.clipping_whitelist.c.user_id))}
        usage = {r.user_id: int(r.n or 0) for r in c.execute(
            sa.select(db.source_usage.c.user_id, sa.func.count().label("n")).group_by(db.source_usage.c.user_id))}
    start, end = _month_window()
    month = {}
    with db.engine.connect() as c:
        for r in c.execute(sa.select(db.source_usage.c.user_id, sa.func.count()).where(
                db.source_usage.c.created_at >= start, db.source_usage.c.created_at < end).group_by(db.source_usage.c.user_id)):
            month[r[0]] = int(r[1] or 0)
    users = [{"id": r.id, "email": r.email, "name": r.name or r.email.split("@")[0],
              "role": "admin" if r.is_admin else "user", "disabled": bool(r.disabled),
              "access": "admin" if r.is_admin else "whitelist" if r.id in listed else "non_whitelist",
              "whitelisted": r.id in listed, "monthly_used": month.get(r.id, 0)} for r in rows]
    return {**policy, "users": users, "whitelist": [u for u in users if u["whitelisted"]],
            "all_time_usage": usage}
