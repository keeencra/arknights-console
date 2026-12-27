"""Local execution snapshots. Never use reports for authorization or game receipts."""

from __future__ import annotations

import sqlite3
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, NonNegativeInt

from core.automation.ledger import Ledger
from core.planners.monthly_card import game_date


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: str
    step: str
    outcome: Literal[
        "verified",
        "observed",
        "already_claimed",
        "skipped",
        "blocked",
        "partial",
        "failed",
        "pending",
        "stopped",
    ]
    verified_count: int = Field(ge=0)
    round: int = 0
    pending_id: str | None = None
    issue: Literal["offline", "budget", "interrupted", "startup"] | None = None
    at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))


class Incident(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: str
    step: str
    kind: Literal["transport", "network", "crash", "stalled", "restored"]
    at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))


class Run(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(default_factory=lambda: uuid4().hex, pattern=r"^[a-f0-9]{32}$")
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    mode: Literal["daily", "reward", "all", "batch", "rotation", "timed", "timer", "resume"]
    state: Literal[
        "running",
        "completed",
        "partial",
        "not_executed",
        "stopped",
        "failed",
        "pending",
        "missed",
        "cancelled",
    ] = "running"
    slot: AwareDatetime | None = None
    planned: dict[str, NonNegativeInt] = {}
    retries: dict[str, NonNegativeInt] = {}
    tasks: list[Task] = []
    incidents: list[Incident] = []

    @classmethod
    def start(cls, plan: dict, started_at: str) -> Run:
        mode = (
            "timed"
            if plan.get("slot")
            else "resume"
            if (plan.get("rotation") or {}).get("mode") == "resume"
            else "rotation"
            if plan.get("rotation")
            else "batch"
            if plan.get("batch")
            else "daily"
            if plan.get("daily_account_id")
            else "reward"
            if plan.get("reward_account_id")
            else "all"
        )
        return cls(
            started_at=started_at,
            mode=mode,
            slot=plan.get("slot"),
            planned=Counter(a["account_id"] for a in plan["actions"]),
        )

    def summary(self, active_id: str | None) -> dict:
        # Another process may still own an open run. Missing closure proves neither failure nor success.
        state = "unconfirmed" if not self.finished_at and active_id != self.id else self.state
        problem = next(
            (
                t
                for kind in ("pending", "failed", "stopped", "blocked", "partial", "skipped")
                for t in self.tasks
                if t.outcome == kind
            ),
            None,
        )
        return {
            "id": self.id,
            "day": game_date(self.started_at),
            "mode": self.mode,
            "state": state,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "slot": self.slot,
            "total": None if self.mode == "batch" else sum(self.planned.values()),
            "processed": len(self.tasks),
            "verified": sum(t.verified_count for t in self.tasks),
            "retries": sum(self.retries.values()),
            "incidents": [event.model_dump() for event in self.incidents],
            "account_id": problem.account_id if problem else None,
            "step": problem.step if problem else None,
            "issue": problem.issue if problem else None,
        }


class Archive:
    """A separate, best-effort database. One id per actual dispatch, including same-second runs."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.path = data_dir / "state" / "autopilot-reports.sqlite3"

    def save(self, run: Run):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=0.3)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS runs(
                       id TEXT PRIMARY KEY, day TEXT NOT NULL, updated TEXT NOT NULL,
                       closed INTEGER NOT NULL, doc TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS by_day ON runs(day, updated)")
            db.execute("CREATE INDEX IF NOT EXISTS recent ON runs(updated)")
            db.execute(
                """INSERT INTO runs VALUES(?,?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET updated=excluded.updated,
                       closed=excluded.closed, doc=excluded.doc WHERE runs.closed=0""",
                (
                    run.id,
                    game_date(run.started_at),
                    datetime.now(UTC).isoformat(),
                    int(bool(run.finished_at)),
                    run.model_dump_json(),
                ),
            )

    def _load(self, day: str | None) -> tuple[list[Run], int]:
        if not self.path.exists():
            return [], 0
        runs, damaged = [], 0
        with closing(
            sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.3)
        ) as db:
            rows = db.execute(
                "SELECT id,day,closed,doc FROM runs "
                + (
                    "WHERE day=? ORDER BY updated DESC" if day else "ORDER BY updated DESC LIMIT 10"
                ),
                (day,) if day else (),
            )
            for key, stored_day, closed, raw in rows:
                try:
                    r = Run.model_validate_json(raw)
                    if (
                        r.id != key
                        or game_date(r.started_at) != stored_day
                        or any(t.account_id not in r.planned for t in r.tasks)
                        or any(e.account_id not in r.planned for e in r.incidents)
                        or any(
                            (t.outcome == "verified" and not t.verified_count)
                            or (
                                t.outcome
                                in ("observed", "already_claimed", "skipped", "blocked", "failed")
                                and t.verified_count
                            )
                            for t in r.tasks
                        )
                        or not r.retries.keys() <= r.planned.keys()
                        or (r.mode == "timer") != (r.state in ("missed", "cancelled"))
                        or (r.mode == "timer" and (r.tasks or not r.slot))
                        or bool(r.finished_at) != bool(closed)
                        or (r.state == "running") == bool(closed)
                        or (
                            r.state == "completed"
                            and (
                                not r.tasks
                                or (r.mode != "batch" and len(r.tasks) != sum(r.planned.values()))
                                or any(
                                    t.outcome not in ("verified", "observed", "already_claimed")
                                    for t in r.tasks
                                )
                            )
                        )
                    ):
                        raise ValueError("inconsistent run")
                    runs.append(r)
                except ValueError:
                    damaged += 1
        return runs, damaged

    def notices(self, active_id: str | None) -> tuple[list[dict], int]:
        runs, damaged = self._load(None)
        tokens = {t.pending_id for r in runs for t in r.tasks if t.pending_id}
        try:
            reviewed = Ledger(self.data_dir).review_outcomes(tokens)
        except (OSError, sqlite3.Error):
            reviewed = {}
        return [self._summary(r, active_id, reviewed) for r in runs if r.id != active_id], damaged

    @staticmethod
    def _summary(run, active_id, reviewed):
        row = run.summary(active_id)
        pending = [t for t in run.tasks if t.outcome == "pending"]
        if row["state"] == "pending" and pending and all(t.pending_id in reviewed for t in pending):
            row["state"] = "reviewed"
        return row

    def report(self, day: str, active_id: str | None) -> dict:
        runs, damaged = self._load(day)
        warnings = []
        if damaged:
            warnings.append(f"{damaged} 份记录损坏，已跳过，汇总可能不全。")
        tokens = {t.pending_id for r in runs for t in r.tasks if t.pending_id}
        try:
            reviewed = Ledger(self.data_dir).review_outcomes(tokens)
        except (OSError, sqlite3.Error):
            reviewed = {}
            warnings.append("无法读取人工核对结论，相关操作仍按待核实显示。")
        accounts, rows = {}, []
        totals = {
            "runs": 0,
            "completed": 0,
            "alerts": 0,
            "processed": 0,
            "verified": 0,
            "skipped": 0,
            "pending": 0,
            "reviewed": 0,
            "retries": 0,
        }
        for run in runs:
            row = self._summary(run, active_id, reviewed)
            totals["runs"] += int(run.mode != "timer")
            totals["completed"] += int(row["state"] == "completed")
            totals["alerts"] += int(row["state"] not in ("completed", "running"))
            totals["retries"] += row["retries"]
            for key in run.planned:
                entry = accounts.setdefault(
                    key,
                    {
                        "account_id": key,
                        "processed": 0,
                        "verified": 0,
                        "skipped": 0,
                        "pending": 0,
                        "reviewed": 0,
                        "retries": 0,
                    },
                )
                entry["retries"] += run.retries.get(key, 0)
            row["tasks"] = []
            for task in run.tasks:
                conclusion = reviewed.get(task.pending_id)
                row["tasks"].append(
                    {**task.model_dump(exclude={"pending_id"}), "review": conclusion}
                )
                for counts in (totals, accounts[task.account_id]):
                    counts["processed"] += 1
                    counts["verified"] += task.verified_count
                    counts["skipped"] += int(task.outcome in ("skipped", "already_claimed"))
                    counts["pending"] += int(task.outcome == "pending" and not conclusion)
                    counts["reviewed"] += int(bool(conclusion))
            rows.append(row)
        return {
            "day": day,
            "generated_at": datetime.now(UTC),
            "totals": totals,
            "accounts": list(accounts.values()),
            "runs": rows,
            "warnings": warnings,
        }
