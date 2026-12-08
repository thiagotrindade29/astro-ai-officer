"""How well the office does: pytest on the first try, after correction, run time (S6-23)."""

from datetime import datetime, timedelta, timezone

from app.memory.storage import get_connection

DEFAULT_DAYS = 30


def _parse(value):
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _rate(part, whole):
    return round(part / whole, 3) if whole else None


def get_quality(days=DEFAULT_DAYS, now=None):
    """Metrics over orchestration runs (plan revisions) created in the last `days`."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    with get_connection() as connection:
        plans = [dict(row) for row in connection.execute(
            "SELECT plan_id, status, created_at FROM task_plan_revisions")]
        executions = [dict(row) for row in connection.execute("""
            SELECT plan_id, agent_id, sandbox_status, started_at, finished_at
            FROM agent_executions WHERE plan_id IS NOT NULL ORDER BY id""")]
    by_plan = {}
    for execution in executions:
        by_plan.setdefault(execution["plan_id"], []).append(execution)

    runs = completed = failed = 0
    with_pytest = first_try = after_correction = 0
    durations = []
    for plan in plans:
        created = _parse(plan["created_at"])
        if created is None or created < since:
            continue
        runs += 1
        completed += plan["status"] == "completed"
        failed += plan["status"] == "failed"
        items = by_plan.get(plan["plan_id"], [])
        tested = [e["sandbox_status"] for e in items
                  if e["agent_id"] == "software_engineer" and e["sandbox_status"]]
        if tested:
            with_pytest += 1
            if tested[0] == "passed":
                first_try += 1
            elif tested[-1] == "passed":
                after_correction += 1
        if plan["status"] == "completed":
            starts = [_parse(e["started_at"]) for e in items]
            ends = [_parse(e["finished_at"]) for e in items]
            starts, ends = [s for s in starts if s], [e for e in ends if e]
            if starts and ends:
                durations.append((max(ends) - min(starts)).total_seconds())

    return {
        "days": days,
        "runs": runs,
        "completed": completed,
        "failed": failed,
        "success_rate": _rate(completed, completed + failed),
        "pytest": {
            "runs": with_pytest,
            "passed_first_try": first_try,
            "passed_after_correction": after_correction,
            "not_passed": with_pytest - first_try - after_correction,
            "first_try_rate": _rate(first_try, with_pytest),
            "final_pass_rate": _rate(first_try + after_correction, with_pytest),
        },
        "average_run_seconds": round(sum(durations) / len(durations), 1) if durations else None,
    }
