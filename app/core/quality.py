"""How well the office does: pytest on the first try, after correction, run time.

S6-23 overall metrics; S6-24 the same metrics per model.
"""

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


def _run_model(items):
    """Model of a run: the engineer's, else the first agent's that recorded one."""
    for execution in items:
        if execution["agent_id"] == "software_engineer" and execution.get("model"):
            return execution["model"]
    for execution in items:
        if execution.get("model"):
            return execution["model"]
    return None


class _Totals:
    def __init__(self):
        self.runs = self.completed = self.failed = 0
        self.with_pytest = self.first_try = self.after_correction = 0
        self.durations = []

    def add(self, status, items):
        self.runs += 1
        self.completed += status == "completed"
        self.failed += status == "failed"
        tested = [e["sandbox_status"] for e in items
                  if e["agent_id"] == "software_engineer" and e["sandbox_status"]]
        if tested:
            self.with_pytest += 1
            if tested[0] == "passed":
                self.first_try += 1
            elif tested[-1] == "passed":
                self.after_correction += 1
        if status == "completed":
            starts = [s for s in (_parse(e["started_at"]) for e in items) if s]
            ends = [e for e in (_parse(e["finished_at"]) for e in items) if e]
            if starts and ends:
                self.durations.append((max(ends) - min(starts)).total_seconds())

    def as_dict(self):
        return {
            "runs": self.runs,
            "completed": self.completed,
            "failed": self.failed,
            "success_rate": _rate(self.completed, self.completed + self.failed),
            "pytest": {
                "runs": self.with_pytest,
                "passed_first_try": self.first_try,
                "passed_after_correction": self.after_correction,
                "not_passed": self.with_pytest - self.first_try - self.after_correction,
                "first_try_rate": _rate(self.first_try, self.with_pytest),
                "final_pass_rate": _rate(self.first_try + self.after_correction,
                                         self.with_pytest),
            },
            "average_run_seconds": (round(sum(self.durations) / len(self.durations), 1)
                                    if self.durations else None),
        }


def get_quality(days=DEFAULT_DAYS, now=None):
    """Metrics over orchestration runs (plan revisions) created in the last `days`."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    with get_connection() as connection:
        plans = [dict(row) for row in connection.execute(
            "SELECT plan_id, status, created_at FROM task_plan_revisions")]
        executions = [dict(row) for row in connection.execute("""
            SELECT plan_id, agent_id, model, sandbox_status, started_at, finished_at
            FROM agent_executions WHERE plan_id IS NOT NULL ORDER BY id""")]
    by_plan = {}
    for execution in executions:
        by_plan.setdefault(execution["plan_id"], []).append(execution)

    overall = _Totals()
    per_model = {}
    for plan in plans:
        created = _parse(plan["created_at"])
        if created is None or created < since:
            continue
        items = by_plan.get(plan["plan_id"], [])
        overall.add(plan["status"], items)
        per_model.setdefault(_run_model(items), _Totals()).add(plan["status"], items)

    by_model = [{"model": model, **totals.as_dict()} for model, totals in per_model.items()]
    by_model.sort(key=lambda item: (item["model"] is None, -item["runs"], item["model"] or ""))
    return {"days": days, **overall.as_dict(), "by_model": by_model}


def _run_summary(plan, items):
    tested = [e["sandbox_status"] for e in items
              if e["agent_id"] == "software_engineer" and e["sandbox_status"]]
    starts = [s for s in (_parse(e["started_at"]) for e in items) if s]
    ends = [e for e in (_parse(e["finished_at"]) for e in items) if e]
    finished = plan["status"] in ("completed", "failed")
    return {
        "plan_id": plan["plan_id"],
        "status": plan["status"],
        "model": _run_model(items),
        "pytest_first": tested[0] if tested else None,
        "pytest_final": tested[-1] if tested else None,
        "seconds": (round((max(ends) - min(starts)).total_seconds(), 1)
                    if finished and starts and ends else None),
    }


def compare_task_family(task_id):
    """S6-27: the task, its original and every copy, each with its latest run. None if missing."""
    with get_connection() as connection:
        tasks = {row["id"]: dict(row) for row in connection.execute(
            "SELECT id, title, status, model, duplicated_from FROM tasks")}
        if task_id not in tasks:
            return None
        root, seen = task_id, set()
        while tasks[root]["duplicated_from"] in tasks and root not in seen:
            seen.add(root)
            root = tasks[root]["duplicated_from"]
        children = {}
        for task in tasks.values():
            children.setdefault(task["duplicated_from"], []).append(task["id"])
        family, pending = [], [root]
        while pending:
            current = pending.pop()
            if current in family:
                continue
            family.append(current)
            pending.extend(children.get(current, []))
        family.sort()
        marks = ",".join("?" * len(family))
        plans = [dict(row) for row in connection.execute(
            f"SELECT plan_id, task_id, status FROM task_plan_revisions "
            f"WHERE task_id IN ({marks}) ORDER BY plan_id", family)]
        executions = [dict(row) for row in connection.execute(
            f"""SELECT plan_id, agent_id, model, sandbox_status, started_at, finished_at
                FROM agent_executions WHERE plan_id IN
                (SELECT plan_id FROM task_plan_revisions WHERE task_id IN ({marks}))
                ORDER BY id""", family)]
    by_plan = {}
    for execution in executions:
        by_plan.setdefault(execution["plan_id"], []).append(execution)
    runs = {}
    for plan in plans:
        runs.setdefault(plan["task_id"], []).append(plan)
    result = []
    for member in family:
        task = tasks[member]
        task_runs = runs.get(member, [])
        last = task_runs[-1] if task_runs else None
        result.append({
            "id": member,
            "title": task["title"],
            "status": task["status"],
            "model": task["model"],
            "duplicated_from": task["duplicated_from"],
            "runs": len(task_runs),
            "last_run": _run_summary(last, by_plan.get(last["plan_id"], [])) if last else None,
        })
    return {"task_id": task_id, "root_id": root, "tasks": result}
