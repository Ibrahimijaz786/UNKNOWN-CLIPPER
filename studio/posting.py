"""Post queue: decides when each finished clip goes to which account, posts it, and tracks views."""
import secrets
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import json
import os

from . import accounts, alerts, config, creators, ctx, jobs, live, media

_lock = threading.RLock()
_FILE = config.DATA_DIR / "posts.json"
try:
    _posts: list = json.loads(_FILE.read_text(encoding="utf-8")) if _FILE.exists() else []
except ValueError:
    _posts = []


def _mine() -> list:
    u = ctx.uid()
    return [p for p in _posts if p.get("user") == u]
OPEN = ("scheduled", "posting")


def _save():
    with _lock:
        tmp = _FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_posts, indent=1), encoding="utf-8")
        tmp.replace(_FILE)


def forget(uid: str):
    """Drop everything queued or recorded for a deleted account, so nothing is posted or retried for it any more."""
    with _lock:
        for p in _posts:
            if p.get("user") == uid:
                p["status"] = "deleted"          # the posting loop may be holding this one already: it then skips it
        _posts[:] = [p for p in _posts if p.get("user") != uid]
        _save()


def _day(t):
    return time.strftime("%Y-%m-%d", time.localtime(t))


AUDIENCE_TZ_DEFAULT = "America/New_York"


def _audience_tz():
    """The time zone the posting times are chosen for: the audience's, not the server's. The server may be in
    another country entirely, so an hour the AI picks only means something once it is read in this zone."""
    try:
        return ZoneInfo(str(accounts.settings().get("audience_tz") or AUDIENCE_TZ_DEFAULT))
    except Exception:  # noqa: BLE001
        return ZoneInfo(AUDIENCE_TZ_DEFAULT)


def _day_in(t, tz):
    """The calendar day a moment falls on in the audience's time zone."""
    return datetime.fromtimestamp(t, tz).strftime("%Y-%m-%d")


def _day_window(t, tz):
    """The first and the last second of the calendar day `t` falls on in the audience's time zone. A "day" for the
    daily limit is the audience's day, not 24 hours from whatever moment the page happened to send."""
    start = datetime.fromtimestamp(t, tz).replace(hour=0, minute=0, second=0, microsecond=0)
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


def _mirror(p, job=None):
    """Copy the post's state onto its clip so the clip card can show it."""
    job = job or jobs.get(p["job"])
    clip = next((c for c in job["clips"] if c["id"] == p["clip"]), None) if job else None
    if clip is not None:
        clip.setdefault("posts", {})[p["id"]] = {k: p.get(k) for k in ("account", "account_name", "platform", "status", "url", "due_at", "error", "processing")}
        jobs.save(job)


def sync_mirrors():
    """Posts are the truth; clip cards read the mirror on the clip. Rebuild any mirror a lost save
    dropped (one scheduled clip once showed 'Not posted yet' because its mirror write lost a
    concurrent-save race while the video was still rendering)."""
    by_user = {}
    for p in _posts:
        if p.get("status") in OPEN + ("posted", "failed") and p.get("user"):
            by_user.setdefault(p["user"], []).append(p)
    for uid, mine in by_user.items():
        with ctx.as_user(uid):
            jobs_by_id, changed = {}, []
            for p in mine:
                job = jobs_by_id.get(p["job"]) or jobs.get(p["job"])
                if not job:
                    continue
                jobs_by_id[p["job"]] = job
                clip = next((c for c in job["clips"] if c["id"] == p["clip"]), None)
                if clip is None:
                    continue
                want = {k: p.get(k) for k in ("account", "account_name", "platform", "status", "url", "due_at", "error", "processing")}
                if (clip.get("posts") or {}).get(p["id"]) != want:
                    clip.setdefault("posts", {})[p["id"]] = want
                    if job not in changed:
                        changed.append(job)
            for job in changed:
                jobs.save(job)


def _snap_hour(t, hours, tz):
    """The first time at or after `t` whose hour in `tz` is one of `hours` (looking up to two weeks ahead)."""
    base = datetime.fromtimestamp(t, tz)
    for off in range(0, 15):
        day = base.date() + timedelta(days=off)
        for h in sorted(set(hours)):
            cand = datetime(day.year, day.month, day.day, h, 0, 0, tzinfo=tz)
            if cand.timestamp() >= t:
                return cand.timestamp()
    return t


def _next_slot(account_id, gap_min, cap, hours=None, tz=None, exclude=()):
    """Earliest time that respects the gap between posts and the daily cap for this account.
    `hours`, when given, are the times of day the AI picked (0-23) in the audience's time zone `tz`: a post lands on
    the next one of those, and once that day's posts are used up it carries on with the same hours the next day.
    `exclude` holds waiting posts being re-planned that must not count yet."""
    tz = tz or _audience_tz()
    skip = set(exclude)
    mine = [p for p in _mine() if p["account"] == account_id and p["id"] not in skip
            and p["status"] in OPEN + ("posted",)]
    # no gap: as soon as it's made, whatever else is queued; with a gap: that long after the account's last post
    t = time.time() if not gap_min else max(time.time(), max((p.get("posted_at") or p["due_at"] for p in mine), default=0) + gap_min * 60)
    when = t
    for _ in range(400):
        when = _snap_hour(t, hours, tz) if hours else t
        if sum(1 for p in mine if _day_in(p.get("posted_at") or p["due_at"], tz) == _day_in(when, tz)) < cap:
            # Nothing else of this person's may sit within MIN_STAGGER_MIN of it: two clips in the same minute
            # compete with each other, and the second one is what gets buried.
            busy = [p for p in _mine()
                    if p["status"] in OPEN and p["id"] not in skip
                    and abs((p.get("posted_at") or p["due_at"]) - when) < MIN_STAGGER_MIN * 60]
            if not busy:
                return when
            t = when + MIN_STAGGER_MIN * 60
            continue
        lt = datetime.fromtimestamp(when, tz)
        if hours:   # the day's three slots are used: the first of the same hours tomorrow
            t = (datetime(lt.year, lt.month, lt.day, tzinfo=tz) + timedelta(days=1)).timestamp()
        else:       # a plain "next free time": 9:00 tomorrow
            t = (datetime(lt.year, lt.month, lt.day, 9, tzinfo=tz) + timedelta(days=1)).timestamp()
    return when


def _next_slot_multi(account_ids, gap_min, cap, hours=None, tz=None, exclude=()):
    """Earliest time that works for every account at once: the same rules as _next_slot, applied to all of them
    together, so one clip going to several accounts at the same time is due at the same moment on each one.
    `exclude` holds waiting posts being re-planned (one clip's own posts) that must not count yet, so a clip's
    own posts do not stagger each other."""
    tz = tz or _audience_tz()
    skip = set(exclude)
    aids = list(dict.fromkeys(account_ids))
    per = {aid: [p for p in _mine() if p["account"] == aid and p["id"] not in skip
                 and p["status"] in OPEN + ("posted",)] for aid in aids}
    t = time.time()
    if gap_min:
        t = max([t] + [max((p.get("posted_at") or p["due_at"] for p in per[aid]), default=0) + gap_min * 60
                       for aid in aids])
    when = t
    for _ in range(400):
        when = _snap_hour(t, hours, tz) if hours else t
        # every account must still have room that day (the cap is per account, as in _next_slot)
        if all(sum(1 for p in per[aid] if _day_in(p.get("posted_at") or p["due_at"], tz) == _day_in(when, tz)) < cap
               for aid in aids):
            # Nothing else may sit within MIN_STAGGER_MIN of it, as in _next_slot.
            busy = [p for p in _mine()
                    if p["status"] in OPEN and p["id"] not in skip
                    and abs((p.get("posted_at") or p["due_at"]) - when) < MIN_STAGGER_MIN * 60]
            if not busy:
                return when
            t = when + MIN_STAGGER_MIN * 60
            continue
        lt = datetime.fromtimestamp(when, tz)
        if hours:   # the day's slots are used up for some account: the same hours tomorrow
            t = (datetime(lt.year, lt.month, lt.day, tzinfo=tz) + timedelta(days=1)).timestamp()
        else:       # a plain "next free time": 9:00 tomorrow
            t = (datetime(lt.year, lt.month, lt.day, 9, tzinfo=tz) + timedelta(days=1)).timestamp()
    return when


POST_HOURS_SCHEMA = {"type": "OBJECT", "properties": {"hours": {"type": "ARRAY", "items": {"type": "INTEGER"}}},
                     "required": ["hours"]}
# The daily limit's slots, spread the way a day is: morning, afternoon and evening/night, in the audience's
# time zone (US Eastern by default). At the classic three a day this is 8/14/20 ET (6 PM, 11 PM and 5 AM in
# Pakistan); a bigger limit spreads more slots over the waking day. These are the slots used when the AI is
# unavailable or answers with too few bunched-together hours.
DAY_HOURS = (8, 14, 20)


def day_hours(n: int) -> list:
    """`n` post slots spread evenly across the waking day (06:00-22:00) in the audience's time zone."""
    n = max(1, min(int(n or 3), 24)) or 3
    if n == 3:
        return list(DAY_HOURS)
    if n == 1:
        return [12]
    return sorted({round(6 + (22 - 6) * i / (n - 1)) for i in range(n)})
FALLBACK_HOURS = list(DAY_HOURS)
MIN_STAGGER_MIN = 15                     # never two posts in the same minute: at least this far apart
_hours_cache: dict = {}             # one video can make many clips: ask the AI about it once


def _ai_hours(job, tz=None, n=3):
    """Ask the AI for the day's best posting hours for this clip, in the audience's time zone: up to `n` hours
    (the day's limit), spread across the day. Cached per video so a video that makes fifty clips does not ask
    fifty times. Falls back to an even spread of US-friendly times."""
    try:
        n = max(1, min(int(n or 3), 24))
    except (TypeError, ValueError):
        n = 3
    key = f"{job.get('id') or ''}#{n}"
    if key in _hours_cache:
        return list(_hours_cache[key])
    tz = tz or _audience_tz()
    zone = getattr(tz, "key", str(tz))
    try:
        from . import brain
        src = job.get("source") or {}
        title = src.get("name") or (job.get("options") or {}).get("title") or "a short video"
        uploader = src.get("uploader") or src.get("channel") or job.get("creator") or ""
        prompt = (f"You schedule short vertical clips for social media (YouTube Shorts, Instagram Reels, TikTok).\n"
                  f"Clip from: {title}\nChannel: {uploader}\n"
                  f"The audience is in the United States, time zone {zone}. "
                  f"Pick the {n} best hours of the day (0-23, in that time zone) to post it for the most views: "
                  "spread them across the waking day, from morning to night, with good hours between them, "
                  "not bunched together. "
                  "Answer with the hours only, in the 'hours' list.")
        # Best hours are a nicety with good defaults behind them: one short try per model, never a minutes-long
        # retry ladder holding up the request that is scheduling the clip (a busy service took 4 minutes here).
        out, _model, _tokens = brain.ask_ai(prompt, schema=POST_HOURS_SCHEMA, purpose="best posting times", temperature=0.3, timeout=15, quick=True)
        hours = []
        for h in (out or {}).get("hours") or []:
            try:
                h = int(h)
            except (TypeError, ValueError):
                continue
            if 0 <= h <= 23 and h not in hours:
                hours.append(h)
        # Keep up to `n` hours spread across the day. An answer with too few hours, or bunched into one part of
        # the day, is topped up from the even spread instead of thrown away wholesale.
        spread = day_hours(n)
        hours = sorted(set(hours))[:n]
        if len(hours) < n or (len(hours) > 1 and (max(hours) - min(hours)) < 6):
            for h in spread:
                if len(hours) >= n:
                    break
                if h not in hours:
                    hours.append(h)
            hours = sorted(hours)[:n]
        if not hours:
            hours = spread
    except Exception:  # noqa: BLE001
        hours = day_hours(n)
    if key:
        _hours_cache[key] = hours
    return list(hours)


MAX_AHEAD = 366 * 86400      # a post can be planned up to a year ahead


def _when(at) -> float:
    """A time picked by hand on the schedule: a Unix time, now or later (a minute's slack for a slow click)."""
    try:
        t = float(at)
    except (TypeError, ValueError):
        raise ValueError("Pick a date and time for this post.")
    if t != t or t < time.time() - 60:
        raise ValueError("That time has already passed. Pick a time from now on.")
    if t > time.time() + MAX_AHEAD:
        raise ValueError("Posts can be planned up to a year ahead.")
    return max(t, time.time())


def enqueue(job, clip, account_ids, now=False, at=None, day=None, gap_min=None, cap=None) -> list:
    c = creators.get(job["creator"]) or creators.DEFAULTS
    gap_min = c["post_gap_min"] if gap_min is None else gap_min    # a campaign's auto-post brings its own spacing
    cap = c["daily_cap"] if cap is None else cap
    at = None if now or at is None else _when(at)

    # Auto Schedule: the AI picks the day's best hours for this clip in the audience's time zone, so the
    # account posts up to the daily limit a day, spread out, and carries on the next day until every clip is out.
    auto_schedule = accounts.settings().get("auto_schedule", False)
    tz = _audience_tz() if auto_schedule else None
    if auto_schedule and not now and at is None:
        cap = min(cap, int(accounts.settings().get("day_limit", 3)))   # the daily limit a day, then the next day
        hours = _ai_hours(job, tz, cap)
    else:
        hours = None
    made = []
    with _lock:
        if day is not None and at is not None:  # added from a day on the calendar: that day's limit counts
            d0 = float(day)   # the limit is per platform: three a day means three on YouTube, three on Instagram, three on TikTok
            dcap = int(accounts.settings().get("day_limit", 3))
            # The day is the audience's day (US time by default), not 24 hours running from the chosen moment: a
            # post at 23:00 New York and one at 01:00 the next morning belong to two different days.
            lo, hi = _day_window(d0, _audience_tz())
            want = {}
            for aid in account_ids:
                a = accounts.get(aid)
                if a:
                    want[a["platform"]] = want.get(a["platform"], 0) + 1
            for plat, n in want.items():
                used = sum(1 for p in _mine() if p["status"] in OPEN + ("posted",) and p.get("platform") == plat
                           and lo <= (p.get("posted_at") or p["due_at"]) < hi)
                if used + n > dcap:
                    name = {"youtube": "YouTube", "instagram": "Instagram", "tiktok": "TikTok"}.get(plat, plat)
                    raise ValueError(f"{name} already has {used} of {dcap} posts on this day. Pick another day for {name}.")
        # One clip going to several accounts together gets one time for all of them; a single account
        # keeps the plain per-account slot below, and "now"/a picked time are already one time for all.
        shared_due = _next_slot_multi(account_ids, gap_min, cap, hours, tz) \
            if not now and at is None and len(account_ids) > 1 else None
        for aid in account_ids:
            acc = accounts.get(aid)
            if not acc:
                continue
            if any(p["job"] == job["id"] and p["clip"] == clip["id"] and p["account"] == aid
                   and p["status"] in OPEN + ("posted",) for p in _mine()):
                continue  # never post the same clip to the same account twice
            due = shared_due if shared_due is not None else time.time() if now else at if at is not None else _next_slot(aid, gap_min, cap, hours, tz)
            # Adaptive title. A clip usually already has a good title from the AI, and that one
            # wins: the learner only fills in a missing or generic one, and its candidates are
            # kept on the post so they can be looked at. UNKNOWN_CLIPPER_ADAPTIVE_TITLES=0 turns it off.
            post_title = clip.get("title") or clip.get("hook") or "Clip"
            post_candidates = []
            try:
                if os.environ.get("UNKNOWN_CLIPPER_ADAPTIVE_TITLES", "1") != "0":
                    from . import title_generator
                    _meta = title_generator.generate_clip_metadata({
                        "title": post_title, "description": clip.get("description") or "",
                        "hook": clip.get("hook") or "", "platform": acc["platform"],
                        "score": clip.get("score", 0), "policy_variant": clip.get("hook_variant"),
                    }, clip.get("hook_variant"))
                    _cands = (_meta or {}).get("title_candidates") or []
                    post_candidates = [c.get("title") for c in _cands if c.get("title")][:5]
                    _generic = not str(post_title).strip() or str(post_title).strip().lower() in ("clip", "untitled", "new clip")
                    _won = (_meta or {}).get("title") or ""
                    if _generic and _won.strip():
                        post_title = _won.strip()[:100]
            except Exception:  # noqa: BLE001 - the generator must never stop a post
                pass
            p = {"id": secrets.token_hex(8), "user": ctx.uid(), "job": job["id"], "clip": clip["id"], "creator": job["creator"],
                 "account": aid, "account_name": acc["name"], "platform": acc["platform"], "status": "scheduled",
                 "due_at": due, "created": time.time(), "title": post_title,
                 "score": clip.get("score", 0), "tries": 0, "url": "", "remote_id": "", "error": None, "views": None,
                 "now": bool(now)}     # "Post now" was pressed: it goes out even while posting is paused
            _posts.append(p)
            made.append(p)
        _save()
    for p in made:
        _mirror(p, job)
    return made


def on_clip_ready(job, clip):
    """Called once when a clip first finishes rendering. A clip made for a campaign with auto-post on goes by the
    campaign's settings (from a video, an upload or a recording alike); otherwise by its streamer's auto-post."""
    e = creators.campaign(None, job.get("campaign")) if job.get("campaign") else None
    ap = (e or {}).get("autopost") or {}
    if e and e.get("ready", True) and ap.get("on") and ap.get("accounts"):
        if clip.get("score", 0) <= 0:
            return  # hand-made clips (score 0) wait for you to press Post; no minimum-score rule any more
        mine = {a["id"] for a in accounts.list_accounts()}
        made = enqueue(job, clip, [a for a in ap["accounts"] if a in mine], gap_min=ap["gap_min"], cap=ap["cap"])
        if made and job.get("creator"):
            creators.log(job["creator"], f"{e['name']}: queued for {len(made)} account(s): {clip.get('title') or clip.get('hook')}")
        return
    c = creators.get(job["creator"])
    if c and c["autopost"] and c["accounts"]:
        if clip.get("score", 0) <= 0:
            return  # hand-made clips (score 0) wait for you to press Post; no minimum-score rule any more
        made = enqueue(job, clip, c["accounts"])
        if made:
            creators.log(c["id"], f"Queued for {len(made)} account(s): {clip.get('title') or clip.get('hook')}")
        return
    # Fallback: Auto Schedule is on but no creator/campaign has auto-post accounts.
    # Post to every connected account whose platform is in auto_schedule_platforms,
    # so each video goes to both Instagram and YouTube together.
    s = accounts.settings()
    if bool(s.get("auto_schedule", False)):
        user = job.get("user")
        if user:
            with ctx.as_user(user):
                mine = {a["id"]: a for a in accounts.list_accounts()}
        else:
            mine = {}
        platforms = set(s.get("auto_schedule_platforms", ["youtube", "instagram"]))
        account_ids = [aid for aid, a in mine.items() if a.get("platform") in platforms]
        if account_ids:
            # Auto Schedule means every finished, scored clip is scheduled. The minimum-score rule belongs to a
            # creator/campaign auto-post setting (the branches above, set in that creator's page), not to this
            # global switch: here it silently used the default of 75, so a video with no creator scheduled only
            # its top clips (the 73s and below were left behind with no word). Hand-made clips score 0 and still
            # wait for Post, exactly as in the branches above.
            if clip.get("score", 0) <= 0:
                return
            made = enqueue(job, clip, account_ids)
            if made:
                creators.log(job.get("creator") or "auto", f"Auto-queued for {len(made)} account(s): {clip.get('title') or clip.get('hook')}")


def _caption(clip, creator):
    # A description the person wrote themselves is posted as it is, without the AI's hashtags added to it, and
    # one that already ends with its hashtags does not get them twice.
    tags = "" if clip.get("fixed_description") or clip.get("hashtags_in_description") else " ".join("#" + h for h in clip.get("hashtags", []))
    return "\n\n".join(x for x in (clip.get("description", ""), tags, creator.get("post_footer", "")) if x)


_yt_pause = [0.0]          # YouTube posts wait until this time (the app's daily allowance from Google is used up)


def _pacific_midnight() -> float:
    """The next midnight in California, when Google's daily API allowance resets."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("America/Los_Angeles"))
    return (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp()


def _post(p):
    if p.get("platform") == "youtube" and time.time() < _yt_pause[0]:
        p.update(due_at=_yt_pause[0] + 60)
        _save()
        return
    job = jobs.get(p["job"])
    clip = next((c for c in job["clips"] if c["id"] == p["clip"]), None) if job else None
    acc = accounts.get(p["account"])
    try:
        if clip and (clip.get("status") in ("queued", "rendering") or clip.get("edit_status") in ("queued", "rendering")):
            # the clip is being made again with new changes: post the new version once it's ready
            p.update(status="scheduled", due_at=time.time() + 30)
            _save()
            return
        if not clip or clip.get("status") != "done":
            raise RuntimeError("The clip no longer exists or is not finished.")
        if not acc:
            raise RuntimeError("That account was disconnected.")
        media_name, _cover = jobs.clip_media(clip)
        if not media_name:
            raise RuntimeError("The clip file is missing.")
        path = Path(job["dir"]) / "clips" / Path(media_name).name
        creator = creators.get(job["creator"]) or dict(creators.DEFAULTS, name="clips")
        title, cap = clip.get("title") or clip.get("hook") or "Clip", _caption(clip, creator)
        with media.warp_session() as wp:   # only the upload operation uses WARP; status/view checks below stay direct
            if acc["platform"] == "youtube":
                rid, url = accounts.youtube_upload(acc, path, title, cap + "\n\n#Shorts", clip.get("hashtags", []), creator["privacy"], proxy=wp)
            elif acc["platform"] == "instagram":
                rid, url = accounts.instagram_upload(acc, path, f"{title}\n\n{cap}", job["id"], proxy=wp)
            elif acc["platform"] == "tiktok":
                rid, url = accounts.tiktok_upload(acc, path, f"{title}\n\n{cap}", creator["privacy"], proxy=wp)
            else:
                raise RuntimeError("That kind of account is no longer supported.")
        if acc["platform"] == "youtube":
            # the file is there, but YouTube still processes it (its link shows "processing" until then): the post
            # stays "posting" and becomes "posted" once YouTube says it's ready to watch (_processing below)
            p.update(status="posting", processing=True, uploaded_at=time.time(), remote_id=rid, url=url, error=None)
        else:
            p.update(status="posted", posted_at=time.time(), remote_id=rid, url=url, error=None)
            creators.log(p["creator"], f"Posted to {acc['name']}: {title}")
    except Exception as e:  # noqa: BLE001
        if "quotaExceeded" in str(e) or "dailyLimitExceeded" in str(e):
            # the app's own daily allowance from Google (every channel together) is used up: every YouTube post waits
            # until it resets (midnight Pacific time), then goes out in order. Nothing fails.
            _yt_pause[0] = _pacific_midnight()
            p.update(status="scheduled", due_at=_yt_pause[0] + 60,
                     error="YouTube's daily upload allowance is used up. It will post after it resets.")
            _save()
            _mirror(p)
            return
        if ("uploadLimitExceeded" in str(e) or "exceeded the number of videos" in str(e)) and p.get("waited", 0) < 3:
            # YouTube's own limit on how many videos this channel may upload in a day: trying again in 10 minutes
            # only fails again, so this clip waits for tomorrow (up to three days), and the card says why.
            p["waited"] = p.get("waited", 0) + 1
            lt = time.localtime(time.time() + 86400)
            p.update(status="scheduled", due_at=time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 9, 0, 0, 0, 0, -1)),
                     error="YouTube's daily upload limit for this channel was reached. It will post tomorrow.")
            _save()
            _mirror(p)
            return
        if _dead_token(str(e)):
            # The channel's saved sign-in has ended (revoked, password changed, or the Google app is still in
            # Testing, where sign-ins end after seven days). Nothing was uploaded, so the post quietly waits
            # and tries again in half an hour instead of burning its tries and failing: reconnecting the
            # channel brings it (and older failed posts) back properly.
            p.update(status="scheduled", due_at=time.time() + 1800, error=str(e)[:600])
            _save()
            _mirror(p)
            return
        p["tries"] += 1
        _s = str(e)
        p["error"] = _s if len(_s) <= 600 else _s[:600]
        if p["tries"] < 3 and clip and acc:
            p.update(status="scheduled", due_at=time.time() + 600)  # try again in 10 minutes
        else:
            p["status"] = "failed"
            creators.log(p["creator"], f"Post failed on {p['account_name']}: {p['error']}")
            alerts.notify(f"post failed on {p['account_name']} ({p['title']}): {p['error'][:200]}", kind="post")
    _save()
    _mirror(p)


def _go(p):
    try:
        with ctx.as_user(p["user"]):
            _post(p)
    except Exception:  # noqa: BLE001
        pass


def _run():
    # Posts go out on time: the queue is looked at every 3 seconds, and each due post uploads on its own thread,
    # so nine posts planned for 6 pm all start at 6 pm instead of waiting behind each other's uploads.
    while True:
        time.sleep(3)
        due = [p for p in list(_posts) if p["status"] == "scheduled" and p["due_at"] <= time.time() and p.get("user")]
        for p in due:
            try:
                with ctx.as_user(p["user"]):
                    if accounts.settings()["paused"] and not p.get("now"):
                        continue        # paused stops the queue; a clip you pressed "Post now" on still goes
                    with _lock:
                        if p["status"] != "scheduled":
                            continue
                        p["status"] = "posting"
                threading.Thread(target=_go, args=(p,), daemon=True).start()
            except Exception:  # noqa: BLE001
                pass


PROCESSING_MAX = 3 * 3600      # YouTube is still busy after this long: counted as posted (the video is there)
REASONS = {"duplicate": "YouTube found it's the same as a video already on the channel.",
           "length": "YouTube says the video is too long.", "copyright": "YouTube rejected it for copyright.",
           "uploadAborted": "The upload stopped before it finished.", "tooSmall": "YouTube says the file is too small.",
           "codec": "YouTube couldn't read the video."}


def _processing():
    """Every 20 seconds: YouTube uploads still being processed by YouTube become posted once it's done, or failed
    (with YouTube's reason) if it turned them down."""
    while True:
        time.sleep(20)
        check_processing()


GONE_CHECK, _gone_at = 6 * 3600, [0.0]


def check_gone(days=14):
    """Every few hours: YouTube posts from the last two weeks that YouTube no longer has (deleted on the channel, or
    taken down) stop showing as posted, and say what happened."""
    recent = [p for p in list(_posts) if p.get("platform") == "youtube" and p["status"] == "posted" and p.get("remote_id")
              and p.get("user") and time.time() - float(p.get("posted_at") or 0) < days * 86400]
    changed = False
    for uid in {p["user"] for p in recent}:
        try:
            with ctx.as_user(uid):
                for aid in {p["account"] for p in recent if p["user"] == uid}:
                    acc = accounts.get(aid)
                    ps = [p for p in recent if p["user"] == uid and p["account"] == aid]
                    if not acc:
                        continue
                    states = accounts.youtube_states(acc, [p["remote_id"] for p in ps])
                    for p in ps:
                        state, why = states.get(p["remote_id"], ("processed", ""))
                        if state in ("deleted", "rejected"):
                            p.update(status="failed", removed=True, error=REASONS.get(why) or "This video is no longer on YouTube: it was deleted on the channel or taken down by YouTube.")
                            _mirror(p)
                            changed = True
        except Exception:  # noqa: BLE001 - looked at again next time
            pass
    if changed:
        _save()


def check_processing():
    if time.time() - _gone_at[0] > GONE_CHECK:
        _gone_at[0] = time.time()
        try:
            check_gone()
        except Exception:  # noqa: BLE001
            pass
    """YouTube uploads still being processed: posted once YouTube is done, failed if it turned them down."""
    waiting = [p for p in list(_posts) if p["status"] == "posting" and p.get("processing") and p.get("user")]
    for uid in {p["user"] for p in waiting}:
        try:
            with ctx.as_user(uid):
                mine = [p for p in waiting if p["user"] == uid]
                for aid in {p["account"] for p in mine}:
                    acc = accounts.get(aid)
                    ps = [p for p in mine if p["account"] == aid]
                    if not acc:
                        for p in ps:
                            p.update(status="failed", processing=False, error="That account was disconnected.")
                            _mirror(p)
                        continue
                    states = accounts.youtube_states(acc, [p["remote_id"] for p in ps])
                    for p in ps:
                        state, why = states.get(p["remote_id"], ("uploaded", ""))
                        late = time.time() - p.get("uploaded_at", time.time()) > PROCESSING_MAX
                        if state == "processed" or (state == "uploaded" and late):
                            p.update(status="posted", processing=False, posted_at=time.time(), error=None)
                            creators.log(p["creator"], f"Posted to {p['account_name']}: {p.get('title', '')}")
                        elif state in ("failed", "rejected", "deleted"):
                            msg = REASONS.get(why) or ("The video was deleted on YouTube." if state == "deleted" else f"YouTube couldn't finish the video ({why or state}).")
                            p.update(status="failed", processing=False, error=msg)
                            creators.log(p["creator"], f"Post failed on {p['account_name']}: {msg}")
                            alerts.notify(f"post failed on {p['account_name']} ({p.get('title', '')}): {msg}", kind="post")
                        else:
                            continue
                        _mirror(p)
        except Exception:  # noqa: BLE001 - asked again in 20 seconds
            pass
    if waiting:
        _save()


def _stats_for(recent):
    for aid in {p["account"] for p in recent if p["platform"] == "youtube"}:
        acc = accounts.get(aid)
        if acc:
            views = accounts.youtube_views(acc, [p["remote_id"] for p in recent if p["account"] == aid])
            for p in recent:
                if p["account"] == aid and p["remote_id"] in views:
                    p["views"] = views[p["remote_id"]]
    for p in recent:
        acc = accounts.get(p["account"]) if p["platform"] == "instagram" else None
        if acc:
            v = accounts.instagram_views(acc, p["remote_id"])
            if v is not None:
                p["views"] = v


def _stats():
    while True:
        for uid in {p.get("user") for p in _posts if p.get("user")}:
            try:
                with ctx.as_user(uid):
                    _stats_for([p for p in _mine() if p["status"] == "posted" and time.time() - p["posted_at"] < 14 * 86400])
            except Exception:  # noqa: BLE001
                pass
        _save()
        time.sleep(1800)


def cancel(pid):
    with _lock:
        p = next((p for p in _mine() if p["id"] == pid), None)
        if not p or p["status"] != "scheduled":
            raise ValueError("Only posts that are still waiting can be cancelled.")
        p["status"] = "cancelled"
        _save()
    _mirror(p)


def retry(pid):
    with _lock:
        p = next((p for p in _mine() if p["id"] == pid), None)
        if not p or p["status"] not in ("failed", "cancelled"):
            raise ValueError("Only failed or cancelled posts can be retried.")
        p.update(status="scheduled", due_at=time.time(), tries=0, error=None)
        _save()
    _mirror(p)


_DEAD_TOKEN = ("no longer accepts the saved sign-in", "Connect that channel again")


def _dead_token(err) -> bool:
    return any(m in (err or "") for m in _DEAD_TOKEN)


def retry_reauth(account_id):
    """Bring back posts that died only because this channel's saved sign-in had ended. Called right after
    the channel is reconnected: failed ones (which never reached the platform) go back to waiting, and
    still-waiting ones lose the stale error and the tries they burned while the sign-in was dead.

    The second marker matches errors stored before the full message was kept (only its tail survived)."""
    changed = []
    with _lock:
        for p in _posts:
            if p.get("account") != account_id or p.get("remote_id") or not _dead_token(p.get("error")):
                continue
            if p["status"] == "failed":
                p.update(status="scheduled", due_at=time.time() + 60, tries=0, error=None)
            elif p["status"] == "scheduled":
                p.update(tries=0, error=None)
            else:
                continue
            changed.append(p)
        if changed:
            _save()
    for p in changed:
        _mirror(p)
    return len(changed)


def move(pid, at):
    """Give a waiting post a new time, picked on the schedule. The gap and daily cap do not apply: the time was chosen."""
    t = _when(at)
    with _lock:
        p = next((p for p in _mine() if p["id"] == pid), None)
        if not p or p["status"] != "scheduled":
            raise ValueError("Only posts that are still waiting can be moved.")
        p.update(due_at=t, waited=0)
        _save()
    _mirror(p)
    return _row(p, {})


def post_now(pid):
    """Send a waiting post straight away, even while posting is paused (the same as pressing Post now on a clip)."""
    with _lock:
        p = next((p for p in _mine() if p["id"] == pid), None)
        if not p or p["status"] != "scheduled":
            raise ValueError("Only posts that are still waiting can be posted now.")
        p.update(due_at=time.time(), now=True)
        _save()
    _mirror(p)


def reschedule_waiting() -> int:
    """Give every waiting post a new time by the current rules: three a day, on the AI's hours in the audience's time
    zone, carrying on the next day. Posts that already went out are left alone. The posts of one clip going to
    several accounts are re-planned together onto one shared time. Returns how many were moved."""
    s = accounts.settings()
    auto = bool(s.get("auto_schedule", False))
    tz = _audience_tz()
    day_limit = int(s.get("day_limit", 3))
    with _lock:
        waiting = sorted((p for p in _mine() if p["status"] == "scheduled"), key=lambda p: p.get("created", 0))
    groups = {}
    for p in waiting:
        groups.setdefault((p.get("job"), p.get("clip")), []).append(p)
    pending = {p["id"] for p in waiting}
    moved = 0
    for group in groups.values():
        job = jobs.get(group[0].get("job"))
        if not job:
            continue
        c = creators.get(group[0].get("creator")) or creators.DEFAULTS
        cap = min(c["daily_cap"], day_limit) if auto else c["daily_cap"]
        hours = _ai_hours(job, tz, cap) if auto else None
        aids = list(dict.fromkeys(p["account"] for p in group))
        if len(group) > 1 and len(aids) > 1:
            due = _next_slot_multi(aids, c["post_gap_min"], cap, hours, tz, exclude=pending)
        else:
            due = _next_slot(group[0]["account"], c["post_gap_min"], cap, hours, tz, exclude=pending)
        for p in group:
            pending.discard(p["id"])        # the group now holds its new slot for the ones after it
        with _lock:
            for p in group:
                p.update(due_at=due, waited=0)
        moved += len(group)
    if moved:
        _save()
        for p in waiting:
            _mirror(p)
        ctx.bump()
    return moved


def sync_waiting() -> list:
    """Align the waiting posts of each clip that goes to several accounts onto one shared time.

    Only clips whose waiting posts currently disagree are re-planned (with _next_slot_multi, in the order they
    were queued, respecting each account's cap and gap, the AI hours and the stagger against other clips);
    clips already in sync are left exactly as they are, and anything already posted is never touched.
    Returns [{post, clip, platform, account, old, new}] for every post that moved."""
    s = accounts.settings()
    auto = bool(s.get("auto_schedule", False))
    tz = _audience_tz()
    day_limit = int(s.get("day_limit", 3))
    with _lock:
        waiting = sorted((p for p in _mine() if p["status"] == "scheduled"), key=lambda p: p.get("created", 0))
    groups = {}
    for p in waiting:
        groups.setdefault((p.get("job"), p.get("clip")), []).append(p)
    mismatched = [g for g in groups.values()
                  if len({p["account"] for p in g}) > 1 and len({p["due_at"] for p in g}) > 1]
    pending = {p["id"] for g in mismatched for p in g}
    changes = []
    for group in mismatched:
        job = jobs.get(group[0].get("job"))
        if not job:
            continue
        c = creators.get(group[0].get("creator")) or creators.DEFAULTS
        cap = min(c["daily_cap"], day_limit) if auto else c["daily_cap"]
        hours = _ai_hours(job, tz, cap) if auto else None
        aids = list(dict.fromkeys(p["account"] for p in group))
        due = _next_slot_multi(aids, c["post_gap_min"], cap, hours, tz, exclude=pending)
        for p in group:
            changes.append({"post": p["id"], "clip": p["clip"], "platform": p.get("platform"),
                            "account": p.get("account_name") or p["account"], "old": p["due_at"], "new": due})
            p.update(due_at=due, waited=0)
            pending.discard(p["id"])        # this clip now holds its slot for the ones after it
    if changes:
        _save()
        by_id = {p["id"]: p for p in _posts}
        for ch in changes:
            _mirror(by_id[ch["post"]])
        ctx.bump()
    return changes


def waiting() -> int:
    """How many of the signed-in user's posts are still to go out: the count beside Schedule in the sidebar."""
    return sum(1 for p in _mine() if p["status"] in OPEN)


def posted() -> int:
    """How many of the signed-in user's posts have gone out: the sidebar turns its dot green when this grows."""
    return sum(1 for p in _mine() if p["status"] == "posted")


def _row(p, names) -> dict:
    """One post as the schedule shows it: never the owner's id, plus the clip's cover picture when it still exists."""
    r = {k: v for k, v in p.items() if k not in ("user", "remote_id", "tries", "waited")}
    r["creator_name"] = names.get(p.get("creator"), "")
    r["at"] = p.get("posted_at") if p["status"] == "posted" and p.get("posted_at") else p["due_at"]
    job = jobs.get(p["job"])
    clip = next((c for c in job["clips"] if c["id"] == p["clip"]), None) if job else None
    _media_name, cover = jobs.clip_media(clip) if clip else ("", "")
    r["cover"] = (f"/media/{job['id']}/{cover}?v={clip.get('version', 0)}.{clip.get('edit_version', 0)}"
                  if clip and cover else "")
    r["clip_ok"] = bool(clip and clip.get("status") == "done")
    return r


def schedule(start, end) -> dict:
    """Every post of the signed-in user whose time falls in [start, end): waiting ones by when they go out, posted
    ones by when they went out. Cancelled ones are included so the page can show them when asked."""
    try:
        start, end = float(start), float(end)
    except (TypeError, ValueError):
        raise ValueError("Pick the days to show.")
    if not (start == start and end == end) or end <= start or end - start > 62 * 86400:
        raise ValueError("Show at most two months at a time.")
    names = {c["id"]: c["name"] for c in creators.all_creators()}
    rows = []
    for p in _mine():
        t = p.get("posted_at") if p["status"] == "posted" and p.get("posted_at") else p["due_at"]
        if start <= t < end:
            rows.append(_row(p, names))
    rows.sort(key=lambda r: r["at"])
    return {"posts": rows, "paused": accounts.settings()["paused"],
            "accounts": [{"id": a["id"], "platform": a["platform"], "name": a["name"]} for a in accounts.list_accounts()],
            "waiting": waiting(), "day_limit": int(accounts.settings().get("day_limit", 3))}


def overview() -> dict:
    today = _day(time.time())
    _posts = _mine()  # everything below is about the signed-in user only
    rows = []
    all_cs, all_js = creators.all_creators(), jobs.list_jobs()
    for c in all_cs:
        js = [j for j in all_js if j["creator"] == c["id"]]
        clips = [k for j in js for k in j["clips"] if k.get("status") == "done"]
        ps = [p for p in _posts if p["creator"] == c["id"]]
        views = sum(p["views"] or 0 for p in ps)
        rows.append({
            "id": c["id"], "name": c["name"],
            "state": "recording" if live.active_for(c["id"]) else "waiting" if c["auto_watch"] and c["channel"] else "idle",
            "autopost": c["autopost"] and bool(c["accounts"]),
            "clips_today": sum(1 for k in clips if _day(k.get("made_at", 0)) == today), "clips_total": len(clips),
            "posted_today": sum(1 for p in ps if p["status"] == "posted" and _day(p["posted_at"]) == today),
            "posted_total": sum(1 for p in ps if p["status"] == "posted"),
            "queued": sum(1 for p in ps if p["status"] in OPEN), "failed": sum(1 for p in ps if p["status"] == "failed"),
            "views": views, "earnings": round(views / 1000 * c["rate_per_1k"], 2)})
    names = {c["id"]: c["name"] for c in all_cs}
    queue = sorted((p for p in _posts if p["status"] in OPEN), key=lambda p: p["due_at"])
    done = sorted((p for p in _posts if p["status"] in ("posted", "failed")), key=lambda p: -(p.get("posted_at") or p["due_at"]))[:15]
    show = [{**{k: v for k, v in p.items() if k != "user"}, "creator_name": names.get(p["creator"], "")} for p in queue + done]
    # last 14 days, oldest first, for the home graph
    days = [_day(time.time() - 86400 * i) for i in range(13, -1, -1)]
    made, posted, views = {d: 0 for d in days}, {d: 0 for d in days}, {d: 0 for d in days}
    for j in all_js:
        for k in j["clips"]:
            d = _day(k.get("made_at") or j["created"])
            if k.get("status") == "done" and d in made:
                made[d] += 1
    for p in _posts:
        if p["status"] == "posted" and _day(p["posted_at"]) in posted:
            posted[_day(p["posted_at"])] += 1
            views[_day(p["posted_at"])] += p["views"] or 0
    daily = [{"day": d, "clips": made[d], "posted": posted[d], "views": views[d]} for d in days]
    return {"paused": accounts.settings()["paused"], "creators": rows, "posts": show, "daily": daily,
            "alerts": alerts.configured(), "recording": len(live.active_mine())}


def digest_text() -> str:
    o = overview()
    lines = ["Unknown Clipper daily summary"]
    for r in o["creators"]:
        lines.append(f"- {r['name']}: {r['state']}, {r['clips_today']} clips today, {r['posted_today']} posted today, "
                     f"{r['queued']} waiting, {r['failed']} failed, {r['views']} views")
    if not o["creators"]:
        lines.append("No creators set up yet.")
    if o["paused"]:
        lines.append("Posting is paused.")
    return "\n".join(lines)


def start():
    with _lock:
        for p in _posts:
            if p["status"] == "posting" and not p.get("processing"):  # interrupted mid-upload last time
                p.update(status="failed", error="The studio closed during this upload. Check the account, then retry.")
        _save()
    jobs.on_clip_ready.append(on_clip_ready)
    threading.Thread(target=_run, daemon=True).start()
    threading.Thread(target=_stats, daemon=True).start()
    threading.Thread(target=_processing, daemon=True).start()
    threading.Thread(target=alerts.digest_loop, args=(digest_text,), daemon=True).start()
    threading.Thread(target=alerts.keep_awake_loop,
                     args=(lambda: bool(live.active()) or any(p["status"] in OPEN for p in _posts),), daemon=True).start()
