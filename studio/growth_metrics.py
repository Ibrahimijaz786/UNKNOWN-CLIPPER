"""Fetch fresh performance numbers for published clips and store them so the daily growth
evaluation has something to learn from.

Posts live in the posting module (one per platform per clip) and carry `remote_id`; the
account helpers already know how to ask each platform for views/likes/comments. This module
joins those numbers with the clip's lineage (its policy version and creative variant) and
writes one row per clip into `clip_performance` (older rows for the same clip are replaced,
so running it again the same day is safe).
"""
import concurrent.futures as _cf
import json
import time

from . import config, ctx, db, growth_optimizer


def _user_ids():
    try:
        return [p.name for p in config.USERS_DIR.glob("*") if p.is_dir()]
    except OSError:
        return []


def _accounts_for(uid):
    f = config.DATA_DIR / "users" / uid / "accounts" / "accounts.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {a.get("platform"): a for a in data if isinstance(a, dict) and a.get("platform")}


def _lineage(clip_id):
    """The policy version and variant a clip was made with, if it was recorded."""
    if not clip_id:
        return {}
    try:
        from .growth_optimizer import clip_lineage_table
        with db.engine.connect() as c:
            row = c.execute(
                __import__("sqlalchemy").select(clip_lineage_table)
                .where(clip_lineage_table.c.clip_id == str(clip_id))
            ).first()
        if row:
            return {"policy_version": row.policy_version, "hook_variant": row.hook_variant,
                    "predicted_score": row.predicted_score}
    except Exception:  # noqa: BLE001 - no lineage is a normal cold-start case
        pass
    return {}


def collect_performance(uid=None) -> dict:
    """Refresh metrics for every posted clip of one user (or everyone). Best effort: one bad
    platform or post never stops the rest. Returns counts for the dashboard/API."""
    from . import accounts, posting
    opt = growth_optimizer.get_growth_optimizer()
    growth_optimizer.ensure_tables()
    summary = {"users": 0, "posts": 0, "recorded": 0, "errors": 0}
    timeout = 8.0
    for u in ([uid] if uid else _user_ids()):
        try:
            with ctx.as_user(u):
                posts = [p for p in posting._mine()
                         if p.get("status") == "posted" and p.get("remote_id")]
        except Exception:  # noqa: BLE001
            continue
        if not posts:
            continue
        summary["users"] += 1
        by_platform = {}
        for p in posts:
            by_platform.setdefault(p.get("platform"), []).append(p)
        accs = _accounts_for(u)

        yt_views = {}
        yt_likes = {}
        yt = accs.get("youtube")
        if yt and by_platform.get("youtube"):
            ids = [p["remote_id"] for p in by_platform["youtube"]][:50]
            try:
                yt_views = accounts.youtube_views(yt, ids) or {}
            except Exception:  # noqa: BLE001
                yt_views = {}
            try:  # likes/comments: the growth loop's engagement rate means nothing from views alone
                for rid, s in (accounts.youtube_video_stats_public(ids) or {}).items():
                    if s.get("likes") is not None or s.get("comments") is not None:
                        yt_likes[rid] = (int(s.get("likes") or 0), int(s.get("comments") or 0))
            except Exception:  # noqa: BLE001
                yt_likes = {}

        ig_stats = {}
        ig = accs.get("instagram")
        if ig and by_platform.get("instagram"):
            recent = sorted(by_platform["instagram"], key=lambda x: x.get("posted_at") or 0,
                            reverse=True)[:20]

            def one(p):
                got = {"views": None, "likes": None, "comments": None, "shares": None}
                try:  # views from the insights endpoint when this connection may read them
                    got["views"] = accounts.instagram_views(ig, p["remote_id"])
                except Exception:  # noqa: BLE001
                    pass
                try:  # likes/comments from basic media fields (no insights permission needed)
                    got.update(accounts.instagram_media_counts(ig, p["remote_id"]) or {})
                except Exception:  # noqa: BLE001
                    pass
                return p["remote_id"], got

            try:
                with _cf.ThreadPoolExecutor(max_workers=8) as pool:
                    for rid, got in pool.map(one, recent):
                        ig_stats[rid] = got
            except Exception:  # noqa: BLE001
                ig_stats = {}

        try:
            current_version = opt._get_current_policy().version
        except Exception:  # noqa: BLE001
            current_version = 0

        changed = False
        for p in posts:
            summary["posts"] += 1
            try:
                platform, rid = p.get("platform"), p.get("remote_id")
                views = int(p.get("views") or 0)
                likes = comments = shares = 0
                if platform == "youtube" and rid in yt_views:
                    views = int(yt_views.get(rid) or 0)
                if platform == "youtube" and rid in yt_likes:
                    likes, comments = yt_likes[rid]
                elif platform == "instagram" and rid in ig_stats:
                    s = ig_stats[rid]
                    if s.get("views") is not None:
                        views = int(s["views"])
                    if s.get("likes") is not None:
                        likes = int(s["likes"])
                    if s.get("comments") is not None:
                        comments = int(s["comments"])

                lin = _lineage(p.get("clip"))
                pv = int(lin.get("policy_version") or 0) or current_version
                hv = lin.get("hook_variant") or p.get("hook_variant") or "unknown"
                pred = lin.get("predicted_score")
                if pred is None:
                    pred = float(p.get("score") or 0) / 100.0
                age = max(0.0, time.time() - float(p.get("posted_at") or p.get("due_at") or time.time()))
                v24 = views if age <= 86400 else 0
                v7 = views if age <= 7 * 86400 else 0
                opt.record_performance(
                    f"{p.get('clip') or p.get('job') or p.get('id')}:{platform}", p.get("job") or "unknown",
                    pv, hv, "auto", float(pred), v24, v7, views, likes, comments, shares)
                if p.get("views") != views:
                    p["views"] = views
                    changed = True
                summary["recorded"] += 1
            except Exception:  # noqa: BLE001
                summary["errors"] += 1
        if changed:
            try:
                with ctx.as_user(u):
                    posting._save()
            except Exception:  # noqa: BLE001
                pass
    return summary
