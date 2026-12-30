"""Everything only an admin may do: the numbers on /admin, and switching accounts off.

Who is an admin is the `is_admin` value on their row in the users table and nothing else. No email address is
special in the code. Role changes are restricted to the server command line and admin-only web routes:

    python -m studio.admin list
    python -m studio.admin grant someone@example.com
    python -m studio.admin revoke someone@example.com

Admins see accounts and AI use. They do not see anyone's videos, clips or connected accounts."""
import shutil
import sys
import time
from collections import defaultdict

import sqlalchemy as sa

from . import config, db

class Refused(ValueError):
    """Something an admin asked for that is not allowed. `status` is the HTTP status to answer with."""
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def _day(t):
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _log(c, admin_id: str, action: str, target_id: str = None, detail: str = ""):
    c.execute(db.admin_log.insert().values(t=time.time(), admin_id=admin_id, action=action[:30], target_id=target_id,
                                           detail=detail[:300]))


# ---------------------------------------------------------------- the dashboard
def overview() -> dict:
    from . import ai, auth, fetch_model, jobs, live, load, mailer, transcribe
    now = time.time()
    midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    d7, d30 = now - 7 * 86400, now - 30 * 86400
    u, g = db.users.c, db.usage.c
    tok = g.tokens_in + g.tokens_out
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.users).order_by(u.created_at.desc())).all()
        n_users = c.execute(sa.select(sa.func.count()).select_from(db.users)).scalar()
        verified = {r[0] for r in c.execute(sa.select(db.email_ok.c.user_id))}
        used = {r[0]: (r[1], int(r[2] or 0)) for r in c.execute(sa.select(g.user_id, sa.func.count(), sa.func.sum(tok)).group_by(g.user_id))}
        calls_today = c.execute(sa.select(sa.func.count()).select_from(db.usage).where(g.t >= midnight)).scalar()

        days = [_day(now - 86400 * i) for i in range(29, -1, -1)]
        daily = {d: {"day": d, "signups": 0, "tokens": 0, "calls": 0} for d in days}
        for (created,) in c.execute(sa.select(u.created_at).where(u.created_at >= now - 31 * 86400)):
            if _day(created) in daily:
                daily[_day(created)]["signups"] += 1
        # one grouped query, not every call of the month pulled into Python: each day is a [start, next start) window
        starts = [time.mktime(time.strptime(d, "%Y-%m-%d")) for d in days]
        windows = [(sa.and_(g.t >= s, g.t < e) if e else g.t >= s, d) for s, e, d in zip(starts, starts[1:] + [None], days)]
        day_of = sa.case(*windows, else_="")
        for d, n_calls, n_tok in c.execute(sa.select(day_of, sa.func.count(), sa.func.sum(tok)).where(g.t >= starts[0])
                                           .group_by(sa.literal_column("1"))):
            if d in daily:
                daily[d]["tokens"] += int(n_tok or 0); daily[d]["calls"] += int(n_calls)          # noqa: E702
        by_purpose = [[r[0], r[1], int(r[2] or 0)] for r in c.execute(
            sa.select(g.purpose, sa.func.count(), sa.func.sum(tok)).group_by(g.purpose).order_by(sa.func.sum(tok).desc()).limit(12))]
        emails = {r.id: r.email for r in rows}
        log = [{"t": r._mapping["t"], "admin": emails.get(r.admin_id, ""), "action": r.action, "target": emails.get(r.target_id, ""),
                "detail": r.detail} for r in c.execute(sa.select(db.admin_log).order_by(db.admin_log.c.t.desc()).limit(40))]

    all_jobs = jobs.all_jobs()
    on_air = live.active()
    now_box = {"videos_running": sum(1 for j in all_jobs if j["status"] == "running"),
               "videos_waiting": sum(1 for j in all_jobs if j["status"] == "queued"),
               "clips_making": sum(1 for j in all_jobs for k in j.get("clips", []) if k.get("status") in ("queued", "rendering")),
               "live": len(on_air), "live_people": len({(s.job or {}).get("user") for s in on_air}),
               "live_per_user": config.MAX_LIVE_PER_USER, "live_total": config.MAX_LIVE_TOTAL}
    vids, clips = defaultdict(int), defaultdict(int)
    for j in all_jobs:
        vids[j["user"]] += 1
        clips[j["user"]] += sum(1 for k in j["clips"] if k.get("status") == "done")
    verify_on = config.VERIFY_EMAIL
    users = _rows_cache["users"] = [{"id": r.id, "email": r.email, "name": r.name, "role": "admin" if r.is_admin else "user", "disabled": bool(r.disabled),
              "verified": (not verify_on) or r.id in verified, "google": bool(r.google_sub),
              "created_at": r.created_at, "last_seen": r.last_seen,
              "ai_calls": used.get(r.id, (0, 0))[0], "tokens": used.get(r.id, (0, 0))[1],
              "videos": vids[r.id], "clips": clips[r.id]} for r in rows]
    _rows_cache["t"] = time.time()
    return {
        "totals": {"users": int(n_users), "verified": sum(1 for x in users if x["verified"]),
                   "disabled": sum(1 for x in users if x["disabled"]), "admins": sum(1 for x in users if x["role"] == "admin"),
                   "signups_today": sum(1 for x in users if x["created_at"] >= midnight),
                   "signups_7d": sum(1 for x in users if x["created_at"] >= d7),
                   "signups_30d": sum(1 for x in users if x["created_at"] >= d30),
                   "active_7d": sum(1 for x in users if (x["last_seen"] or 0) >= d7),
                   "ai_calls": sum(v[0] for v in used.values()), "ai_calls_today": int(calls_today),
                   "tokens": sum(v[1] for v in used.values()),
                   "videos": len(all_jobs), "clips": sum(clips.values()), "recording": len(live.active()),
                   "working": sum(1 for j in all_jobs if j["status"] in ("queued", "running"))},
        "daily": list(daily.values()), "by_purpose": by_purpose, "log": log, "now": now_box,
        "server": {"speech_model": transcribe.model_ready(),
                   "speech_more": {m[0]: fetch_model.ready(k) for k, m in fetch_model.MODELS.items() if k != fetch_model.DEFAULT},
                   "ai_key": ai.ready(), "ai_provider": ai.label(),
                   "ai_model": (ai.models() or [""])[0], "google": auth.google_ready(), "mail": mailer.ready(),
                   "free_gb": round(shutil.disk_usage(config.DATA_DIR).free / 1e9, 1),
                   "load": load.state(), "running": jobs.running_now(), "waiting": jobs.waiting_total(),
                   "database": config.DATABASE_URL.split(":", 1)[0].split("+")[0]}}


# ---------------------------------------------------------------- clip error report
def clip_reports() -> dict:
    """Every clip that ended in error, across all users, with a plain-English
    reason why it failed and what to try next. Admin-only: sees every account."""
    from . import jobs

    emails = {}
    with db.engine.connect() as c:
        for r in c.execute(sa.select(db.users)):
            emails[r.id] = r.email

    out = []
    for j in jobs.all_jobs():
        # Job-level error: the whole video failed, possibly before any clips were made
        if j.get("status") == "error" and j.get("error"):
            err = j.get("error") or ""
            why, tip = _why_and_tip(err)
            out.append({
                "job": j["id"],
                "clip": "video",
                "user": j.get("user"),
                "email": emails.get(j.get("user"), ""),
                "title": j.get("title") or j.get("source", {}).get("name") or "",
                "uploader": j.get("uploader") or "",
                "clip_title": "Whole video",
                "start": None,
                "end": None,
                "error": err,
                "why": why,
                "tip": tip,
                "created": j.get("created"),
                "made_at": None,
            })
        # Clip-level errors: individual clips that failed to render
        for c in j.get("clips") or []:
            if c.get("status") != "error":
                continue
            err = c.get("error") or ""
            why, tip = _why_and_tip(err)
            out.append({
                "job": j["id"],
                "clip": c["id"],
                "user": j.get("user"),
                "email": emails.get(j.get("user"), ""),
                "title": j.get("title") or j.get("source", {}).get("name") or "",
                "uploader": j.get("uploader") or "",
                "clip_title": c.get("title") or c.get("hook") or "",
                "start": c.get("start"),
                "end": c.get("end"),
                "error": err,
                "why": why,
                "tip": tip,
                "created": j.get("created"),
                "made_at": c.get("made_at"),
            })
    out.sort(key=lambda x: -(x["created"] or 0))
    return {"reports": out, "total": len(out)}


def _why_and_tip(err: str) -> tuple:
    e = (err or "").lower()
    if "youtube" in e or "fetch" in e or "download" in e or "refused" in e or "blocked" in e:
        return ("The server couldn't download that part of the video (YouTube or the network refused it).",
                "Press Save and re-make on the clip, or try again in a few minutes.")
    if "no longer kept" in e or "no longer here" in e or "not found" in e or "source" in e:
        return ("The source video was removed from disk, so the clip can't be remade from it.",
                "Re-add the video to Unknown Clipper, then make new clips from it.")
    if "timed out" in e or "too long" in e or "stopped" in e or "took too long" in e:
        return ("The clip took too long to render and was stopped.",
                "Try a shorter clip, or a lower quality, then Save and re-make.")
    if "timestamp" in e or "invalid clip" in e or "must be before" in e:
        return ("The clip's start and end times don't line up with the video.",
                "Open the clip, re-trim it to a valid stretch, then Save and re-make.")
    if "nospeech" in e or "nobody talks" in e or "no speech" in e:
        return ("No speech was detected in that moment (music, a break screen, or silence).",
                "Pick a different moment where someone is talking.")
    if "cancel" in e:
        return ("The clip was cancelled before it finished rendering.",
                "Press Save and re-make if you still want this clip.")
    if "permission" in e or "access" in e or "denied" in e:
        return ("The server couldn't read the video file (permissions or the file is in use).",
                "Close anything using the file, then Save and re-make.")
    if "ai" in e or "gemini" in e or "brain" in e or "model" in e:
        return ("The AI didn't answer in time for that clip.",
                "Try again — if it keeps happening, check your AI key in Settings.")
    return ("The render failed. See the error text for what went wrong.",
            "Open the clip and press Save and re-make to try again.")


_rows_cache = {"t": 0.0, "users": []}
PER_PAGE = 50
SORTS = ("created_at", "last_seen", "tokens", "ai_calls", "videos", "clips")


def user_list(q: str = "", show: str = "all", sort: str = "created_at", page: int = 1) -> dict:
    """One page of accounts, searched and filtered across every account (not only the ones on screen).
    The numbers behind it are worked out at most every 20 seconds."""
    if time.time() - _rows_cache["t"] > 20:
        overview()
    rows = _rows_cache["users"]
    q = (q or "").strip().lower()[:100]
    if q:
        rows = [x for x in rows if q in x["email"].lower() or q in (x["name"] or "").lower() or q == x["id"].lower()]
    rows = {"disabled": [x for x in rows if x["disabled"]],
            "admins": [x for x in rows if x["role"] == "admin"]}.get(show, rows)
    sort = sort if sort in SORTS else "created_at"
    rows = sorted(rows, key=lambda x: x[sort] or 0, reverse=True)
    pages = max(1, -(-len(rows) // PER_PAGE))
    page = max(1, min(int(page or 1), pages))
    return {"users": rows[(page - 1) * PER_PAGE: page * PER_PAGE], "total": len(rows), "all": len(_rows_cache["users"]),
            "page": page, "pages": pages}


def user_detail(uid: str) -> dict:
    """One account's AI use. Not their videos, clips or connected accounts."""
    g = db.usage.c
    tok = g.tokens_in + g.tokens_out
    with db.engine.connect() as c:
        r = c.execute(sa.select(db.users).where(db.users.c.id == uid)).first()
        if not r:
            raise Refused("No such account", 404)
        recent = [{"t": x._mapping["t"], "tokens": int(x.tokens_in) + int(x.tokens_out), "purpose": x.purpose}
                  for x in c.execute(sa.select(db.usage).where(g.user_id == uid).order_by(g.t.desc()).limit(40))]
        by_purpose = [[x[0], int(x[1] or 0), x[2]] for x in c.execute(
            sa.select(g.purpose, sa.func.sum(tok), sa.func.count()).where(g.user_id == uid)
            .group_by(g.purpose).order_by(sa.func.sum(tok).desc()))]
        devices = c.execute(sa.select(sa.func.count()).select_from(db.sessions).where(
            db.sessions.c.user_id == uid, db.sessions.c.expires_at > time.time())).scalar()
    return {"id": r.id, "email": r.email, "name": r.name, "role": "admin" if r.is_admin else "user", "disabled": bool(r.disabled),
            "created_at": r.created_at, "last_seen": r.last_seen,
            "signed_in_devices": int(devices), "recent": recent, "by_purpose": by_purpose}


# ---------------------------------------------------------------- actions
def set_disabled(admin, uid: str, off) -> dict:
    if not isinstance(off, bool):
        raise Refused("Bad request.")
    with db.engine.begin() as c:
        target = c.execute(sa.select(db.users).where(db.users.c.id == uid)).first()
        if not target:
            raise Refused("No such account", 404)
        if target.id == admin.id:
            raise Refused("You can't disable your own account.")
        if target.is_admin:
            raise Refused("Admin accounts can't be disabled from here.")
        c.execute(db.users.update().where(db.users.c.id == uid).values(disabled=off))
        if off:
            c.execute(db.sessions.delete().where(db.sessions.c.user_id == uid))   # signed out everywhere, at once
            # Do not let an old MCP credential become valid again if the account is re-enabled.
            c.execute(db.mcp_tokens.update().where(db.mcp_tokens.c.user_id == uid,
                                                   db.mcp_tokens.c.revoked_at.is_(None)).values(revoked_at=time.time()))
        _log(c, admin.id, "disable" if off else "enable", uid)
    from . import auth
    auth.forget(uid)
    return {"ok": True, "disabled": off}


# ---------------------------------------------------------------- account access
ACCESS_CHOICES = {"admin", "whitelist", "non_whitelist"}


def _prevent_last_admin_removal(c, uid: str):
    other_admin = c.execute(sa.select(sa.func.count()).select_from(db.users).where(
        db.users.c.is_admin == sa.true(), db.users.c.id != uid)).scalar()
    if not other_admin:
        raise Refused("Keep at least one admin account.")


def set_access(admin, uid: str, access: str) -> dict:
    """Set one account's role/whitelist choice in a single transaction.

    ``admin`` grants admin access, ``whitelist`` makes a normal whitelisted
    user, and ``non_whitelist`` makes a normal user without whitelist access.
    An admin keeps any existing whitelist row while admin (admins bypass the
    whitelist anyway); choosing one of the other options makes that choice
    explicit.  The last admin cannot be demoted.
    """
    if access not in ACCESS_CHOICES:
        raise Refused("Choose Admin, Whitelisted, or Not whitelisted.")
    with db.engine.begin() as c:
        target = c.execute(sa.select(db.users).where(db.users.c.id == uid)).first()
        if not target:
            raise Refused("No such account", 404)
        make_admin = access == "admin"
        if target.is_admin and not make_admin:
            _prevent_last_admin_removal(c, uid)
        c.execute(db.users.update().where(db.users.c.id == uid).values(is_admin=make_admin))
        if access == "whitelist":
            if not c.execute(sa.select(db.clipping_whitelist.c.user_id).where(
                    db.clipping_whitelist.c.user_id == uid)).first():
                c.execute(db.clipping_whitelist.insert().values(user_id=uid, added_at=time.time()))
        elif access == "non_whitelist":
            c.execute(sa.delete(db.clipping_whitelist).where(db.clipping_whitelist.c.user_id == uid))
        if target.is_admin and not make_admin:
            # An old admin session must not retain elevated permissions after
            # demotion.  Other role/whitelist changes also clear the cache.
            c.execute(sa.delete(db.sessions).where(db.sessions.c.user_id == uid))
        _log(c, admin.id, "clipping_access", uid, access)
    from . import auth
    auth.forget(uid)
    return {"ok": True, "user_id": uid, "access": access}


# ---------------------------------------------------------------- by hand, on the server
def set_admin(email: str, on: bool) -> bool:
    email = email.strip().lower()
    with db.engine.begin() as c:
        r = c.execute(sa.select(db.users).where(db.users.c.email == email)).first()
        if not r:
            return False
        if r.is_admin and not on:
            _prevent_last_admin_removal(c, r.id)
        c.execute(db.users.update().where(db.users.c.id == r.id).values(is_admin=on))
        if not on:
            c.execute(db.sessions.delete().where(db.sessions.c.user_id == r.id))
        _log(c, r.id, "role:admin" if on else "role:user", r.id, "set from the server command line")
    from . import auth
    auth.forget(r.id)
    return True


def _cli(argv):
    db.init()
    if argv[:1] == ["list"]:
        with db.engine.connect() as c:
            for r in c.execute(sa.select(db.users).order_by(db.users.c.created_at)):
                print(f"{'admin' if r.is_admin else 'user ':5}  {'disabled' if r.disabled else '        '}  {r.email}")
        return 0
    if len(argv) == 2 and argv[0] in ("grant", "revoke"):
        try:
            changed = set_admin(argv[1], argv[0] == "grant")
        except Refused as e:
            print(str(e))
            return 1
        if not changed:
            print(f"No account with the email {argv[1]}. They need to sign up first.")
            return 1
        print(f"{argv[1]} is now {'an admin' if argv[0] == 'grant' else 'a normal user'}.")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
