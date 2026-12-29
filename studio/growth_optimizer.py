"""Growth Optimizer: Daily self-improvement loop for clip performance optimization.

This module implements the core learning engine that:
1. Fetches daily performance metrics for published clips
2. Compares predicted vs actual performance
3. Updates growth policy using exploration/exploitation (Thompson sampling)
4. Generates daily learning reports
5. Handles auto-rollback on policy regression
"""
import json
import math
import random
import threading
import time
import traceback
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import sqlalchemy as sa

from . import config, db

# Configuration
GROWTH_EVAL_CRON = config.env("GROWTH_EVAL_CRON", "0 3 * * *")  # daily, 03:00 UTC
MIN_SAMPLES_FOR_POLICY = int(config.env("GROWTH_MIN_SAMPLES", "10"))
ROLLBACK_WINDOW_DAYS = int(config.env("GROWTH_ROLLBACK_WINDOW", "7"))
MIN_SAMPLES_FOR_ROLLBACK = int(config.env("GROWTH_MIN_SAMPLES_ROLLBACK", "5"))
EXPLORATION_RATE = float(config.env("GROWTH_EXPLORATION_RATE", "0.1"))
UCB_C = float(config.env("GROWTH_UCB_C", "1.4"))
ROLLOUT_THRESHOLD = float(config.env("GROWTH_ROLLOUT_THRESHOLD", "0.05"))  # 5% improvement needed

GROWTH_POLICY_FILE = config.DATA_DIR / "growth_policy.json"
GROWTH_REPORTS_DIR = config.DATA_DIR / "growth_reports"
GROWTH_HISTORY_FILE = config.DATA_DIR / "growth_policy_history.json"

_lock = threading.RLock()
_tables_ready = False


def _policy_from_dict(data: Dict[str, Any]) -> "GrowthPolicy":
    """A GrowthPolicy back from JSON: its variants come back as plain dicts, so rebuild them."""
    data = dict(data)
    variants = {}
    for key, v in (data.get("variants") or {}).items():
        v = dict(v) if isinstance(v, dict) else {"variant_id": key, "name": key, "params": {}}
        v.setdefault("variant_id", key)
        v.setdefault("name", key)
        v.setdefault("params", {})
        known = {f for f in PolicyVariant.__dataclass_fields__}
        variants[key] = PolicyVariant(**{k: val for k, val in v.items() if k in known})
    data["variants"] = variants
    known = {f for f in GrowthPolicy.__dataclass_fields__}
    return GrowthPolicy(**{k: val for k, val in data.items() if k in known})


def ensure_tables():
    """Create the growth tables once, whatever order the modules were imported in."""
    global _tables_ready
    with _lock:
        if _tables_ready:
            return
        init_growth_tables()
        _tables_ready = True

# ============================================================ Data Classes

@dataclass
class ClipPerformance:
    clip_id: str
    job_id: str
    policy_version: int
    hook_variant: str
    duration_bucket: str
    predicted_score: float
    actual_views_24h: int
    actual_views_7d: int
    actual_views_30d: int
    likes: int
    comments: int
    shares: int
    avg_view_duration: Optional[float] = None
    engagement_rate: float = 0.0
    ctr: float = 0.0  # click-through rate if available

@dataclass
class PolicyVariant:
    variant_id: str
    name: str
    params: Dict[str, Any]
    total_clips: int = 0
    total_views: int = 0
    total_engagement: float = 0.0
    avg_engagement: float = 0.0
    ucb_score: float = 0.0
    alpha: float = 1.0  # Thompson sampling alpha (successes + 1)
    beta: float = 1.0   # Thompson sampling beta (failures + 1)

@dataclass
class GrowthPolicy:
    version: int
    created_at: float
    active: bool
    variants: Dict[str, PolicyVariant] = field(default_factory=dict)
    default_variant: str = "balanced"
    exploration_rate: float = EXPLORATION_RATE
    ucb_c: float = UCB_C
    min_samples: int = MIN_SAMPLES_FOR_POLICY
    rollout_threshold: float = ROLLOUT_THRESHOLD
    created_by: str = "auto"
    notes: str = ""

@dataclass
class DailyLearningReport:
    date: str
    policy_version: int
    total_clips_analyzed: int
    total_views: int
    total_engagement: float
    top_winners: List[Dict[str, Any]]
    weakest_patterns: List[Dict[str, Any]]
    policy_changes: List[Dict[str, Any]]
    confidence_score: float
    next_day_adjustments: List[str]
    rollback_triggered: bool = False
    rollback_reason: str = ""

@dataclass
class ClipLineage:
    clip_id: str
    job_id: str
    source_asset_id: str
    policy_version: int
    hook_variant: str
    predicted_score: float
    features_json: Dict[str, Any]
    created_at: float

# ============================================================ Database Setup

# Extend database schema for growth tracking
growth_policy_table = sa.Table(
    "growth_policy", db.meta,
    sa.Column("version", sa.Integer, primary_key=True),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("active", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("policy_json", sa.Text, nullable=False),  # Full policy as JSON
    sa.Column("created_by", sa.String(80)),
    sa.Column("notes", sa.Text, server_default=""),
)

learning_report_table = sa.Table(
    "learning_report", db.meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("date", sa.String(10), nullable=False, unique=True),  # YYYY-MM-DD
    sa.Column("policy_version", sa.Integer, nullable=False),
    sa.Column("report_json", sa.Text, nullable=False),  # Full report as JSON
)

clip_lineage_table = sa.Table(
    "clip_lineage", db.meta,
    sa.Column("clip_id", sa.String(80), primary_key=True),
    # No foreign key: the jobs table may not be registered when this module loads, and a
    # lineage row is still worth keeping on its own.
    sa.Column("job_id", sa.String(80), nullable=False, index=True),
    sa.Column("source_asset_id", sa.String(120)),
    sa.Column("policy_version", sa.Integer, nullable=False),
    sa.Column("hook_variant", sa.String(80)),
    sa.Column("predicted_score", sa.Float),
    sa.Column("features_json", sa.Text),  # JSON string
    sa.Column("created_at", sa.Float, nullable=False),
)

clip_performance_table = sa.Table(
    "clip_performance", db.meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("clip_id", sa.String(80), nullable=False, index=True),
    sa.Column("job_id", sa.String(80), nullable=False, index=True),
    sa.Column("policy_version", sa.Integer, nullable=False),
    sa.Column("hook_variant", sa.String(80)),
    sa.Column("duration_bucket", sa.String(20)),
    sa.Column("predicted_score", sa.Float),
    sa.Column("actual_views_24h", sa.Integer, default=0),
    sa.Column("actual_views_7d", sa.Integer, default=0),
    sa.Column("actual_views_30d", sa.Integer, default=0),
    sa.Column("likes", sa.Integer, default=0),
    sa.Column("comments", sa.Integer, default=0),
    sa.Column("shares", sa.Integer, default=0),
    sa.Column("avg_view_duration", sa.Float),
    sa.Column("engagement_rate", sa.Float, default=0.0),
    sa.Column("ctr", sa.Float, default=0.0),
    sa.Column("recorded_at", sa.Float, nullable=False),
    sa.Index("perf_clip_version", "clip_id", "policy_version"),
)

def init_growth_tables():
    """Create growth tracking tables."""
    growth_policy_table.create(db.engine, checkfirst=True)
    learning_report_table.create(db.engine, checkfirst=True)
    clip_lineage_table.create(db.engine, checkfirst=True)
    clip_performance_table.create(db.engine, checkfirst=True)

# ============================================================ Core Logic

class GrowthOptimizer:
    """Core growth optimization engine."""

    def __init__(self):
        self._policy_cache: Optional[GrowthPolicy] = None
        self._policy_lock = threading.RLock()

    def _get_current_policy(self) -> GrowthPolicy:
        """Load the active growth policy from database."""
        with self._policy_lock:
            if self._policy_cache is not None:
                return self._policy_cache

            ensure_tables()
            with db.engine.connect() as conn:
                row = conn.execute(
                    sa.select(growth_policy_table).where(growth_policy_table.c.active == True)
                ).first()
                if row:
                    policy = _policy_from_dict(json.loads(row.policy_json))
                    policy.version = row.version
                    self._policy_cache = policy
                    return policy

            # No active policy, create default
            return self._create_default_policy()

    def _create_default_policy(self) -> GrowthPolicy:
        """Create a balanced default policy."""
        policy = GrowthPolicy(
            version=1,
            created_at=time.time(),
            active=True,
            variants={
                "balanced": PolicyVariant(
                    variant_id="balanced",
                    name="Balanced",
                    params={
                        "duration_bucket": "30-60",
                        "hook_style": "curiosity_gap",
                        "pacing": "medium",
                        "visual_framing": "center",
                        "audio_cues": "subtle",
                    },
                ),
                "viral_hook": PolicyVariant(
                    variant_id="viral_hook",
                    name="Viral Hook",
                    params={
                        "duration_bucket": "15-30",
                        "hook_style": "shock_value",
                        "pacing": "fast",
                        "visual_framing": "dynamic",
                        "audio_cues": "emphasized",
                    },
                ),
                "educational": PolicyVariant(
                    variant_id="educational",
                    name="Educational",
                    params={
                        "duration_bucket": "60-90",
                        "hook_style": "how_to",
                        "pacing": "slow",
                        "visual_framing": "clean",
                        "audio_cues": "clear",
                    },
                ),
                "storytelling": PolicyVariant(
                    variant_id="storytelling",
                    name="Storytelling",
                    params={
                        "duration_bucket": "45-60",
                        "hook_style": "narrative_hook",
                        "pacing": "medium",
                        "visual_framing": "cinematic",
                        "audio_cues": "ambient",
                    },
                ),
            },
            default_variant="balanced",
            exploration_rate=EXPLORATION_RATE,
            ucb_c=UCB_C,
            min_samples=MIN_SAMPLES_FOR_POLICY,
            rollout_threshold=ROLLOUT_THRESHOLD,
            created_by="auto",
            notes="Default balanced policy with exploration",
        )
        self._save_policy(policy)
        return policy

    def _save_policy(self, policy: GrowthPolicy):
        """Persist policy to database."""
        ensure_tables()
        with db.engine.begin() as conn:
            # Deactivate previous active policy
            conn.execute(
                growth_policy_table.update()
                .where(growth_policy_table.c.active == True)
                .values(active=False)
            )
            # A version is written once: replace it if this is the same version again.
            conn.execute(
                growth_policy_table.delete().where(growth_policy_table.c.version == policy.version)
            )
            conn.execute(
                growth_policy_table.insert().values(
                    version=policy.version,
                    created_at=policy.created_at,
                    active=True,
                    policy_json=json.dumps(asdict(policy), default=str),
                    created_by=policy.created_by,
                    notes=policy.notes,
                )
            )
        with self._policy_lock:
            self._policy_cache = policy

    def _invalidate_cache(self):
        with self._policy_lock:
            self._policy_cache = None

    # ========================================================= Policy Selection (Thompson Sampling + UCB)

    def select_variant(self, context: Optional[Dict[str, Any]] = None) -> PolicyVariant:
        """Select a policy variant using Thompson Sampling with UCB exploration."""
        policy = self._get_current_policy()
        variants = list(policy.variants.values())

        if not variants:
            return policy.variants[policy.default_variant]

        # Thompson Sampling: sample from Beta(alpha, beta) for each variant
        samples = []
        for v in variants:
            sample = random.betavariate(v.alpha, v.beta)
            samples.append((sample, v))

        # Sort by sample (descending)
        samples.sort(key=lambda x: x[0], reverse=True)

        # UCB bonus for less-explored variants (unexplored ones get priority)
        total_clips = sum(v.total_clips for v in variants)
        for v in variants:
            if total_clips > 0 and v.total_clips > 0:
                ucb_bonus = policy.ucb_c * math.sqrt(math.log(max(total_clips, 2)) / v.total_clips)
                v.ucb_score = v.avg_engagement + ucb_bonus
            else:
                v.ucb_score = float('inf')

        # Explore with probability exploration_rate, taking the best UCB variant rather than a
        # random one, so exploration goes to the variants we know least about. Otherwise the
        # best Thompson sample wins.
        if random.random() < policy.exploration_rate:
            return max(variants, key=lambda v: v.ucb_score)
        return samples[0][1]

    def record_clip_lineage(self, clip_id: str, job_id: str, source_asset_id: str,
                            policy_version: int, hook_variant: str, predicted_score: float,
                            features: Dict[str, Any]):
        """Record lineage metadata for a generated clip."""
        lineage = ClipLineage(
            clip_id=clip_id,
            job_id=job_id,
            source_asset_id=source_asset_id,
            policy_version=policy_version,
            hook_variant=hook_variant,
            predicted_score=predicted_score,
            features_json=features,
            created_at=time.time(),
        )
        with db.engine.begin() as conn:
            conn.execute(
                clip_lineage_table.insert().values(
                    clip_id=lineage.clip_id,
                    job_id=lineage.job_id,
                    source_asset_id=lineage.source_asset_id,
                    policy_version=lineage.policy_version,
                    hook_variant=lineage.hook_variant,
                    predicted_score=lineage.predicted_score,
                    features_json=json.dumps(lineage.features_json),
                    created_at=lineage.created_at,
                )
            )

    def record_performance(self, clip_id: str, job_id: str, policy_version: int,
                           hook_variant: str, duration_bucket: str, predicted_score: float,
                           views_24h: int, views_7d: int, views_30d: int,
                           likes: int, comments: int, shares: int,
                           avg_view_duration: Optional[float] = None):
        """Record actual performance metrics for a clip."""
        engagement = likes + comments + shares
        views_30d = max(views_30d, 1)
        engagement_rate = engagement / views_30d if views_30d > 0 else 0.0

        perf = ClipPerformance(
            clip_id=clip_id,
            job_id=job_id,
            policy_version=policy_version,
            hook_variant=hook_variant,
            duration_bucket=duration_bucket,
            predicted_score=predicted_score,
            actual_views_24h=views_24h,
            actual_views_7d=views_7d,
            actual_views_30d=views_30d,
            likes=likes,
            comments=comments,
            shares=shares,
            avg_view_duration=avg_view_duration,
            engagement_rate=engagement_rate,
            ctr=0.0,  # Could be calculated if impressions available
        )

        with db.engine.begin() as conn:
            # One row per clip: a second collection on the same day refreshes it instead of
            # adding a duplicate that the daily average would count twice.
            conn.execute(clip_performance_table.delete().where(clip_performance_table.c.clip_id == perf.clip_id))
            conn.execute(
                clip_performance_table.insert().values(
                    clip_id=perf.clip_id,
                    job_id=perf.job_id,
                    policy_version=perf.policy_version,
                    hook_variant=perf.hook_variant,
                    duration_bucket=perf.duration_bucket,
                    predicted_score=perf.predicted_score,
                    actual_views_24h=perf.actual_views_24h,
                    actual_views_7d=perf.actual_views_7d,
                    actual_views_30d=perf.actual_views_30d,
                    likes=perf.likes,
                    comments=perf.comments,
                    shares=perf.shares,
                    avg_view_duration=perf.avg_view_duration,
                    engagement_rate=perf.engagement_rate,
                    ctr=perf.ctr,
                    recorded_at=time.time(),
                )
            )

        # Update variant statistics
        self._update_variant_stats(perf)

    def _update_variant_stats(self, perf: ClipPerformance):
        """Rebuild variant alpha/beta from the performance table.

        record_performance replaces a clip's row when fresh numbers arrive, and the daily
        collection re-records every published clip, so adding each call on top would
        inflate the totals without bound (they once claimed ~770 clips over ~40 rows).
        Recomputing from the table makes the stats a pure function of the rows: a
        re-recorded clip changes its numbers, never its count. A clip counts as a
        success when its engagement rate is above zero and beats the median rate
        across all recorded clips; the median sits at zero while most records have
        no engagement yet, so any engagement then counts."""
        policy = self._get_current_policy()
        ensure_tables()
        with db.engine.connect() as conn:
            rows = conn.execute(sa.select(clip_performance_table)).fetchall()
        rates = sorted((r.engagement_rate or 0.0) for r in rows)
        threshold = rates[len(rates) // 2] if rates else 0.0
        by_variant = {}
        for r in rows:
            by_variant.setdefault(r.hook_variant, []).append(r)
        for key, variant in policy.variants.items():
            mine = by_variant.get(key, [])
            successes = sum(1 for r in mine
                            if (r.engagement_rate or 0.0) > threshold and (r.engagement_rate or 0.0) > 0)
            variant.total_clips = len(mine)
            variant.total_views = sum(r.actual_views_30d or 0 for r in mine)
            variant.alpha = 1.0 + successes
            variant.beta = 1.0 + (len(mine) - successes)
            variant.total_engagement = sum(r.engagement_rate or 0.0 for r in mine)
            variant.avg_engagement = variant.total_engagement / len(mine) if mine else 0.0
        self._save_policy(policy)

    # ========================================================= Daily Evaluation Loop

    def run_daily_evaluation(self) -> DailyLearningReport:
        """Run the daily evaluation and policy optimization loop."""
        report_date = datetime.utcnow().strftime("%Y-%m-%d")
        print(f"[GrowthOptimizer] Running daily evaluation for {report_date}")
        try:                                   # fresh views/likes/comments first
            from . import growth_metrics
            growth_metrics.collect_performance()
        except Exception:  # noqa: BLE001 - best effort; the report still runs
            pass

        policy = self._get_current_policy()
        report = DailyLearningReport(
            date=report_date,
            policy_version=policy.version,
            total_clips_analyzed=0,
            total_views=0,
            total_engagement=0.0,
            top_winners=[],
            weakest_patterns=[],
            policy_changes=[],
            confidence_score=0.0,
            next_day_adjustments=[],
        )

        # Fetch performance data for recent clips (last 30 days)
        cutoff = time.time() - 30 * 86400
        performances = self._fetch_recent_performances(cutoff)

        if len(performances) < policy.min_samples:
            report.confidence_score = 0.0
            report.next_day_adjustments.append(
                f"Insufficient data ({len(performances)}/{policy.min_samples} clips). Need more samples."
            )
            self._save_report(report)
            return report

        report.total_clips_analyzed = len(performances)
        report.total_views = sum(p.actual_views_30d for p in performances)
        report.total_engagement = sum(p.engagement_rate for p in performances)

        # Analyze by variant
        variant_stats = self._analyze_variants(performances)
        report.top_winners = self._get_top_winners(variant_stats)
        report.weakest_patterns = self._get_weakest_patterns(variant_stats)

        # Evaluate policy changes
        new_policy = self._evaluate_policy_changes(policy, variant_stats, performances)
        if new_policy.version != policy.version:
            self._promote_policy(new_policy)
            report.policy_changes.append({
                "from_version": policy.version,
                "to_version": new_policy.version,
                "reason": f"Promoted based on {len(performances)} samples",
                "changes": self._summarize_changes(policy, new_policy),
            })
            self._invalidate_cache()

        # Check for rollback
        if self._should_rollback():
            self._rollback_policy()
            report.rollback_triggered = True
            report.rollback_reason = "Policy degraded engagement over rollback window"
            report.policy_changes.append({
                "action": "rollback",
                "reason": report.rollback_reason,
            })

        # Calculate confidence score
        report.confidence_score = self._calculate_confidence(performances)

        # Generate next-day adjustments
        report.next_day_adjustments = self._generate_adjustments(variant_stats, performances)

        self._save_report(report)
        print(f"[GrowthOptimizer] Daily evaluation complete. Policy v{report.policy_version}")
        return report

    def _fetch_recent_performances(self, cutoff: float) -> List[ClipPerformance]:
        """Fetch performance data for clips published after cutoff."""
        performances = []
        with db.engine.connect() as conn:
            rows = conn.execute(
                sa.select(clip_performance_table).where(
                    clip_performance_table.c.recorded_at >= cutoff
                )
            ).fetchall()

            for row in rows:
                perf = ClipPerformance(
                    clip_id=row.clip_id,
                    job_id=row.job_id,
                    policy_version=row.policy_version,
                    hook_variant=row.hook_variant,
                    duration_bucket=row.duration_bucket,
                    predicted_score=row.predicted_score,
                    actual_views_24h=row.actual_views_24h,
                    actual_views_7d=row.actual_views_7d,
                    actual_views_30d=row.actual_views_30d,
                    likes=row.likes,
                    comments=row.comments,
                    shares=row.shares,
                    avg_view_duration=row.avg_view_duration,
                    engagement_rate=row.engagement_rate,
                    ctr=row.ctr,
                )
                performances.append(perf)
        return performances

    def _analyze_variants(self, performances: List[ClipPerformance]) -> Dict[str, Dict]:
        """Analyze performance by variant."""
        stats = {}
        for p in performances:
            v = p.hook_variant
            if v not in stats:
                stats[v] = {
                    "count": 0,
                    "total_views": 0,
                    "total_engagement": 0.0,
                    "total_likes": 0,
                    "total_comments": 0,
                    "total_shares": 0,
                    "predicted_scores": [],
                    "actual_engagements": [],
                }
            s = stats[v]
            s["count"] += 1
            s["total_views"] += p.actual_views_30d
            s["total_engagement"] += p.engagement_rate
            s["total_likes"] += p.likes
            s["total_comments"] += p.comments
            s["total_shares"] += p.shares
            s["predicted_scores"].append(p.predicted_score)
            s["actual_engagements"].append(p.engagement_rate)

        # Compute aggregates
        for v, s in stats.items():
            s["avg_engagement"] = s["total_engagement"] / s["count"] if s["count"] > 0 else 0
            s["avg_predicted"] = sum(s["predicted_scores"]) / len(s["predicted_scores"]) if s["predicted_scores"] else 0
            s["prediction_accuracy"] = 1.0 - abs(s["avg_predicted"] - s["avg_engagement"]) if s["predicted_scores"] else 0

        return stats

    def _get_top_winners(self, variant_stats: Dict, top_n: int = 3) -> List[Dict]:
        """Get top performing variants."""
        sorted_variants = sorted(
            variant_stats.items(),
            key=lambda x: x[1]["avg_engagement"],
            reverse=True
        )
        return [
            {
                "variant": v,
                "avg_engagement": s["avg_engagement"],
                "count": s["count"],
                "total_views": s["total_views"],
                "prediction_accuracy": s["prediction_accuracy"],
            }
            for v, s in sorted_variants[:top_n]
        ]

    def _get_weakest_patterns(self, variant_stats: Dict, bottom_n: int = 3) -> List[Dict]:
        """Get worst performing variants."""
        sorted_variants = sorted(
            variant_stats.items(),
            key=lambda x: x[1]["avg_engagement"]
        )
        return [
            {
                "variant": v,
                "avg_engagement": s["avg_engagement"],
                "count": s["count"],
                "prediction_accuracy": s["prediction_accuracy"],
            }
            for v, s in sorted_variants[:bottom_n]
        ]

    def _evaluate_policy_changes(self, policy: GrowthPolicy,
                                 variant_stats: Dict,
                                 performances: List[ClipPerformance]) -> GrowthPolicy:
        """Evaluate if policy should be updated based on performance data."""
        new_policy = GrowthPolicy(
            version=policy.version,
            created_at=time.time(),
            active=False,
            variants={k: PolicyVariant(**asdict(v)) for k, v in policy.variants.items()},
            default_variant=policy.default_variant,
            exploration_rate=policy.exploration_rate,
            ucb_c=policy.ucb_c,
            min_samples=policy.min_samples,
            rollout_threshold=policy.rollout_threshold,
            created_by="auto",
            notes=f"Auto-evaluation from {len(performances)} clips",
        )

        changed = False

        # Find best performing variant (only real variants: clips recorded without lineage
        # land under "unknown", which is not a variant a policy could ever select)
        known = {k: s for k, s in variant_stats.items() if k in policy.variants}
        best_variant = max(known.items(),
                           key=lambda x: x[1]["avg_engagement"])[0] if known else None
        current_default = policy.default_variant

        # If best variant significantly outperforms default, consider switching
        best_stats = known.get(best_variant, {})
        default_stats = variant_stats.get(current_default, {})

        if (best_variant and default_stats and
            best_stats["avg_engagement"] > default_stats.get("avg_engagement", 0) * (1 + policy.rollout_threshold) and
            best_stats["count"] >= policy.min_samples):
            new_policy.default_variant = best_variant
            new_policy.notes += f"; Switched default to {best_variant} ({best_stats['avg_engagement']:.3f} engagement)"
            changed = True

        # Adjust exploration rate based on confidence
        total_clips = sum(s["count"] for s in variant_stats.values())
        if total_clips > 100:
            rate = max(0.05, policy.exploration_rate * 0.95)
        elif total_clips < 30:
            rate = min(0.3, policy.exploration_rate * 1.05)
        else:
            rate = policy.exploration_rate
        if abs(rate - policy.exploration_rate) > 1e-6:
            new_policy.exploration_rate = rate
            changed = True

        # Only a real change starts a new version, so a quiet day does not pile up versions.
        if changed:
            new_policy.version = policy.version + 1
            new_policy.active = False
        else:
            new_policy.version = policy.version
            new_policy.notes = "No change: the current policy is still the best known"

        return new_policy

    def _promote_policy(self, policy: GrowthPolicy):
        """Activate a new policy version."""
        policy.active = True
        self._save_policy(policy)

    def _should_rollback(self) -> bool:
        """Check if current policy should be rolled back due to regression."""
        with db.engine.connect() as conn:
            # Get last ROLLOUT_WINDOW_DAYS of reports
            cutoff_date = (datetime.utcnow() - timedelta(days=ROLLBACK_WINDOW_DAYS)).strftime("%Y-%m-%d")
            rows = conn.execute(
                sa.select(learning_report_table.c.report_json)
                .where(learning_report_table.c.date >= cutoff_date)
                .order_by(learning_report_table.c.date.desc())
            ).fetchall()

            if len(rows) < MIN_SAMPLES_FOR_ROLLBACK:
                return False

            # Rows came back newest first; a regression is a steady fall over time, so read
            # them oldest first: every day no better than the one before, and the last day
            # more than 15% below the first.
            engagements = []
            for row in reversed(rows):
                report = json.loads(row.report_json)
                clips = report.get("total_clips_analyzed") or 0
                if clips > 0:
                    engagements.append(report.get("total_engagement", 0) / clips)

            if len(engagements) < MIN_SAMPLES_FOR_ROLLBACK:
                return False

            decreasing = all(engagements[i] >= engagements[i + 1] for i in range(len(engagements) - 1))
            significant_drop = engagements[0] > 0 and (engagements[0] - engagements[-1]) / engagements[0] > 0.15

            return decreasing and significant_drop

    def _rollback_policy(self):
        """Rollback to previous policy version."""
        with db.engine.begin() as conn:
            # Find previous active policy
            rows = conn.execute(
                sa.select(growth_policy_table)
                .where(growth_policy_table.c.active == False)
                .order_by(growth_policy_table.c.version.desc())
            ).fetchall()

            if rows:
                prev_policy = json.loads(rows[0].policy_json)
                prev_policy["active"] = True
                prev_policy["version"] = max(
                    conn.execute(sa.select(sa.func.max(growth_policy_table.c.version))).scalar() or 0,
                    1
                ) + 1
                prev_policy["created_at"] = time.time()
                prev_policy["notes"] = "Rolled back due to engagement regression"
                self._save_policy(_policy_from_dict(prev_policy))

    def _calculate_confidence(self, performances: List[ClipPerformance]) -> float:
        """Calculate confidence score based on sample size and consistency."""
        n = len(performances)
        if n < MIN_SAMPLES_FOR_POLICY:
            return n / MIN_SAMPLES_FOR_POLICY * 0.5

        # Consistency: low variance in engagement rates
        engagements = [p.engagement_rate for p in performances]
        if not engagements:
            return 0.0

        mean_eng = sum(engagements) / len(engagements)
        variance = sum((e - mean_eng) ** 2 for e in engagements) / len(engagements)
        consistency = 1.0 / (1.0 + variance * 100)  # Higher variance = lower confidence

        # Sample size confidence
        sample_conf = min(1.0, len(performances) / 100.0)

        return (consistency + sample_conf) / 2.0

    def _generate_adjustments(self, variant_stats: Dict,
                              performances: List[ClipPerformance]) -> List[str]:
        """Generate actionable adjustments for next day."""
        adjustments = []

        # Check for underperforming variants
        for variant, stats in variant_stats.items():
            if stats["avg_engagement"] < 0.02 and stats["count"] >= 5:
                adjustments.append(
                    f"Variant '{variant}' underperforming ({stats['avg_engagement']:.2%} engagement). "
                    f"Consider adjusting hook style or duration."
                )

        # Check prediction accuracy
        for variant, stats in variant_stats.items():
            if stats["prediction_accuracy"] < 0.6 and stats["count"] >= 5:
                adjustments.append(
                    f"Prediction accuracy low for '{variant}' ({stats['prediction_accuracy']:.1%}). "
                    f"Review predicted_score calibration."
                )

        # Overall volume check
        total_clips = sum(s["count"] for s in variant_stats.values())
        if total_clips < 20:
            adjustments.append(
                "Low clip volume. Consider increasing input sources or lowering quality thresholds."
            )

        if not adjustments:
            adjustments.append("Performance stable. Continue current strategy with minor exploration.")

        return adjustments

    def _summarize_changes(self, old: GrowthPolicy, new: GrowthPolicy) -> List[str]:
        changes = []
        if old.default_variant != new.default_variant:
            changes.append(f"Default variant: {old.default_variant} -> {new.default_variant}")
        if abs(old.exploration_rate - new.exploration_rate) > 0.01:
            changes.append(f"Exploration rate: {old.exploration_rate:.2f} -> {new.exploration_rate:.2f}")
        return changes

    def _save_report(self, report: DailyLearningReport):
        """Save learning report to database."""
        GROWTH_REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        report_file = GROWTH_REPORTS_DIR / f"{report.date}.json"
        report_file.write_text(json.dumps(asdict(report), default=str, indent=2))

        with db.engine.begin() as conn:
            # One report per day: running the evaluation again (a manual run after the
            # scheduled one) replaces that day's row instead of failing on the unique date.
            conn.execute(learning_report_table.delete().where(learning_report_table.c.date == report.date))
            conn.execute(
                learning_report_table.insert().values(
                    date=report.date,
                    policy_version=report.policy_version,
                    report_json=json.dumps(asdict(report), default=str),
                )
            )

    def get_latest_report(self) -> Optional[DailyLearningReport]:
        """Get the most recent learning report."""
        with db.engine.connect() as conn:
            row = conn.execute(
                sa.select(learning_report_table.c.report_json)
                .order_by(learning_report_table.c.date.desc())
                .limit(1)
            ).first()
            if row:
                return DailyLearningReport(**json.loads(row.report_json))
        return None

    def get_policy_history(self) -> List[Dict]:
        """Get policy version history."""
        with db.engine.connect() as conn:
            rows = conn.execute(
                sa.select(growth_policy_table.c.version, growth_policy_table.c.created_at,
                          growth_policy_table.c.active, growth_policy_table.c.notes)
                .order_by(growth_policy_table.c.version.desc())
            ).fetchall()
            return [
                {"version": r.version, "created_at": r.created_at,
                 "active": r.active, "notes": r.notes}
                for r in rows
            ]

    def rollback_to_version(self, version: int) -> bool:
        """Manually rollback to a specific policy version."""
        with db.engine.begin() as conn:
            row = conn.execute(
                sa.select(growth_policy_table).where(growth_policy_table.c.version == version)
            ).first()
            if not row:
                return False

            policy_data = json.loads(row.policy_json)
            policy_data["active"] = True
            policy_data["version"] = self._get_current_policy().version + 1
            policy_data["created_at"] = time.time()
            policy_data["notes"] = f"Manual rollback to v{version}"

            self._save_policy(_policy_from_dict(policy_data))
            self._invalidate_cache()
            return True


# ============================================================ Global Instance & Helpers

_growth_optimizer: Optional[GrowthOptimizer] = None
_optimizer_lock = threading.Lock()

def get_growth_optimizer() -> GrowthOptimizer:
    global _growth_optimizer
    with _optimizer_lock:
        if _growth_optimizer is None:
            _growth_optimizer = GrowthOptimizer()
        ensure_tables()
        return _growth_optimizer

def run_daily_growth_evaluation() -> DailyLearningReport:
    """Entry point for daily cron job."""
    optimizer = get_growth_optimizer()
    return optimizer.run_daily_evaluation()

def record_clip_lineage(clip_id: str, job_id: str, source_asset_id: str,
                        policy_version: int, hook_variant: str,
                        predicted_score: float, features: Dict[str, Any]):
    """Record lineage when a clip is generated."""
    optimizer = get_growth_optimizer()
    optimizer.record_clip_lineage(
        clip_id, job_id, source_asset_id, policy_version,
        hook_variant, predicted_score, features
    )

def record_clip_performance(clip_id: str, job_id: str, policy_version: int,
                            hook_variant: str, duration_bucket: str, predicted_score: float,
                            views_24h: int, views_7d: int, views_30d: int,
                            likes: int, comments: int, shares: int,
                            avg_view_duration: Optional[float] = None):
    """Record actual performance after clip is published."""
    optimizer = get_growth_optimizer()
    optimizer.record_performance(
        clip_id, job_id, policy_version, hook_variant,
        "auto", predicted_score,  # duration_bucket auto
        views_24h, views_7d, views_30d, likes, comments, shares,
        avg_view_duration=avg_view_duration,
    )


# ============================================================ Scheduler Integration

def start_growth_scheduler():
    """Start the daily growth evaluation. The loop itself lives in scheduler.py."""
    from . import scheduler as _scheduler
    return _scheduler.start_scheduler()
