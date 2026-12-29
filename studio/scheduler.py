"""The once-a-day job that runs the growth evaluation.

`jobs.start()` starts this on server start. The time comes from `GROWTH_EVAL_CRON`
(default `0 3 * * *`, i.e. 03:00 UTC every day). The daily learning job is
switched OFF in this repo by default: set `GROWTH_AUTO=1` in the environment
to switch it on.

The cron field is read here, not by a library: this project ships no cron
dependency, and only the five usual fields are needed (`m h day month weekday`,
each `*`, a number, a list `1,2`, a range `1-5`, or a step like `*/15`).

Nothing here may throw into the caller: a failed run is printed and tried again
the next day, and `run_daily_job_now()` gives the dashboard the same run by hand.
"""
import threading
import time

from . import config

_stop = threading.Event()
_thread = None
_lock = threading.Lock()
_last = {"run_at": 0.0, "ok": None, "error": "", "policy_version": None}
SOONEST_CHECK = 20.0          # seconds between wake-ups (cheap; one loop for the whole process)


def _field(spec: str, low: int, high: int) -> set:
    """One cron field -> the set of numbers it allows."""
    out = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            try:
                step = max(1, int(step_s))
            except ValueError:
                step = 1
        if part in ("*", ""):
            start, end = low, high
        elif "-" in part:
            a, b = part.split("-", 1)
            start, end = int(a), int(b)
        else:
            start = end = int(part)
            if step > 1:            # "5/10" means 5,15,25...
                end = high
        out.update(range(start, end + 1, step))
    return {n for n in out if low <= n <= high}


def parse_cron(expr: str):
    """`0 3 * * *` -> a (minutes, hours, days, months, weekdays) matcher."""
    parts = (expr or "").split()
    if len(parts) != 5:
        raise ValueError(f"GROWTH_EVAL_CRON must have 5 fields, got {expr!r}")
    mins = _field(parts[0], 0, 59)
    hours = _field(parts[1], 0, 23)
    days = _field(parts[2], 1, 31)
    months = _field(parts[3], 1, 12)
    weekdays = _field(parts[4], 0, 6)          # 0 and 7 are Sunday; cron accepts 7
    if 7 in _field(parts[4], 0, 7):
        weekdays.add(0)
    return mins, hours, days, months, weekdays


def _matches(when: float, cron) -> bool:
    t = time.gmtime(when)
    mins, hours, days, months, weekdays = cron
    return (t.tm_min in mins and t.tm_hour in hours and t.tm_mday in days
            and t.tm_mon in months and (t.tm_wday + 1) % 7 in weekdays)


def next_run_after(when: float = None) -> float:
    """The next matching minute after `when` (UTC, whole minutes), or 0 if none in a year."""
    when = time.time() if when is None else when
    cron = parse_cron(config.env("GROWTH_EVAL_CRON", "0 3 * * *"))
    start = int(when // 60) * 60 + 60          # the next whole minute
    limit = start + 366 * 86400
    probe = start
    while probe < limit:
        if _matches(probe, cron):
            return float(probe)
        probe += 60
    return 0.0


def enabled() -> bool:
    # Growth Policy daily learning is off by default in this repo; only an explicit GROWTH_AUTO=1 turns it on.
    return config.env("GROWTH_AUTO", "0") == "1"


def _loop():
    while not _stop.is_set():
        try:
            if enabled():
                due = next_run_after()
                # Wake up a little early, then run once an hour at most: the check below
                # only fires when the current minute matches, so a missed minute (a restart
                # at 03:00) still runs as soon as the server is back.
                wait = max(SOONEST_CHECK, min(3600.0, (due - time.time()) if due else 3600.0))
                if _stop.wait(wait):
                    return
                if due and time.time() >= due and _matches(time.time(), parse_cron(config.env("GROWTH_EVAL_CRON", "0 3 * * *"))):
                    run_daily_job_now(reason="schedule")
            else:
                if _stop.wait(SOONEST_CHECK):
                    return
        except Exception as e:  # noqa: BLE001 - the loop must never die on a bad cron line
            print(f"[scheduler] {e}", flush=True)
            if _stop.wait(60):
                return


def start_scheduler() -> bool:
    """Start the daily loop once (safe to call again)."""
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return False
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="growth-scheduler", daemon=True)
        _thread.start()
    try:
        due = next_run_after()
        print(f"[scheduler] daily growth evaluation at {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(due))}"
              if due else "[scheduler] no matching time in GROWTH_EVAL_CRON", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[scheduler] {e}", flush=True)
    return True


def stop_scheduler():
    _stop.set()


def run_daily_job_now(reason: str = "manual") -> dict:
    """Run one evaluation now. Returns what happened, so the dashboard can show it."""
    from .growth_optimizer import run_daily_growth_evaluation
    t0 = time.time()
    try:
        report = run_daily_growth_evaluation()
        _last.update(run_at=t0, ok=True, error="", policy_version=getattr(report, "policy_version", None))
        print(f"[scheduler] growth evaluation ({reason}) done: policy v{getattr(report, 'policy_version', '?')}", flush=True)
        return {"ok": True, "run_at": t0, "report": report}
    except Exception as e:  # noqa: BLE001 - shown on the dashboard instead of killing the page
        _last.update(run_at=t0, ok=False, error=str(e))
        print(f"[scheduler] growth evaluation ({reason}) failed: {e}", flush=True)
        return {"ok": False, "run_at": t0, "error": str(e)}


def state() -> dict:
    """What the dashboard needs to show about the daily job."""
    try:
        due = next_run_after() if enabled() else 0.0
        cron = config.env("GROWTH_EVAL_CRON", "0 3 * * *")
    except Exception as e:  # noqa: BLE001
        due, cron = 0.0, f"invalid: {e}"
    return {
        "enabled": enabled(),
        "cron": cron,
        "next_run": due,
        "next_run_text": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(due)) if due else "",
        "running": bool(_thread and _thread.is_alive()),
        "last_run": _last["run_at"],
        "last_ok": _last["ok"],
        "last_error": _last["error"],
        "last_policy_version": _last["policy_version"],
    }