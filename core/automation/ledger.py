"""Durable, single-use claims for game actions. A crash never releases a claim."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import unicodedata
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.automation.safety import SafetyViolationError
from core.config import AccountConfig
from core.planners.monthly_card import game_date


def identity(account: AccountConfig) -> str:
    return f"{account.server.value}:{account.autopilot.expected_uid}"


def game_label(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).upper().split())


@contextmanager
def exclusive_run(accounts: list[AccountConfig], data_dir: Path) -> Iterator[None]:
    """Serialize clients targeting the same device, UID, MAA install or journal."""
    keys = {"data:" + str(data_dir.resolve()).casefold()}
    for account in accounts:
        keys.add("uid:" + identity(account))
        keys.add("serial:" + str(account.emulator.adb_endpoint).casefold())
        if account.maa_dir:
            keys.add("maa:" + str(Path(account.maa_dir).resolve()).casefold())
    directory = Path(tempfile.gettempdir()) / "arknights-console-device-locks"
    directory.mkdir(exist_ok=True)
    with ExitStack() as stack:
        for key in sorted(keys):
            lock = directory / (hashlib.sha256(key.encode()).hexdigest() + ".lock")
            stream = stack.enter_context(lock.open("a+b"))
            stream.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise SafetyViolationError("其他客户端正在使用该账号、设备或数据目录。") from exc
        yield


class Ledger:
    def __init__(self, data_dir: Path):
        self.path = data_dir / "state" / "autopilot.sqlite3"

    @contextmanager
    def _open(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        uri = self.path.resolve().as_uri() + ("?mode=rwc" if write else "?mode=ro")
        db = sqlite3.connect(uri, uri=True, timeout=2)
        db.row_factory = sqlite3.Row
        try:
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("""CREATE TABLE IF NOT EXISTS actions(
                        id TEXT PRIMARY KEY, account_id TEXT, owner TEXT, step TEXT, target TEXT,
                        event TEXT, game_day TEXT, created_at TEXT, facts TEXT,
                        outcome TEXT NOT NULL, resolved_at TEXT, evidence TEXT)""")
                yield db
        finally:
            db.close()

    def pending(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        with self._open() as db:
            rows = db.execute("""SELECT id, account_id, owner, step, target, created_at, facts
                FROM actions WHERE outcome='pending' ORDER BY created_at""").fetchall()
        return [{**row, "facts": json.loads(row["facts"])} for row in rows]

    def sss_rewards(self, account: AccountConfig, start: datetime, now: datetime) -> dict | None:
        """Only one verified receipt can establish both current-period reward counters."""
        if not self.path.exists() or not account.autopilot.expected_uid:
            return None
        try:
            with self._open() as db:
                row = db.execute(
                    """SELECT evidence, resolved_at FROM actions
                    WHERE account_id=? AND owner=? AND step='sss_delegate' AND outcome='verified'
                    AND created_at >= ? AND resolved_at >= created_at AND resolved_at <= ?
                    ORDER BY resolved_at DESC, rowid DESC LIMIT 1""",
                    (account.id, identity(account), start.astimezone(UTC).isoformat(), now.astimezone(UTC).isoformat()),
                ).fetchone()
            if row:
                evidence = json.loads(row["evidence"])
                strip, device = evidence["strip"], evidence["device"]
                if type(strip) is int and type(device) is int and 0 <= strip <= 60 and 0 <= device <= 24:
                    return {"strip": strip, "device": device, "at": row["resolved_at"],
                            "complete": (strip, device) == (60, 24)}
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            return None
        return None

    def review(self, account: AccountConfig) -> dict[str, Any]:
        """Read submissions only. Never infer a settlement from a preview or a task log."""
        policy = account.autopilot
        result: dict[str, Any] = {"receipts": [], "stages": {}}
        if not self.path.exists() or not policy.expected_uid:
            return result
        args = (account.id, identity(account))
        with self._open() as db:
            rows = db.execute(
                """SELECT step,target,event,created_at,resolved_at,outcome,facts,evidence
                   FROM actions WHERE account_id=? AND owner=?
                   ORDER BY created_at DESC, rowid DESC LIMIT 50""", args
            ).fetchall()
            if policy.event_name and policy.event_stages:
                stages = db.execute(
                    """SELECT target,outcome FROM actions WHERE account_id=? AND owner=?
                       AND event=? AND step='event_clear' ORDER BY created_at DESC, rowid DESC""",
                    (*args, game_label(policy.event_name)),
                )
                for stage in stages:
                    if stage["target"] in policy.event_stages:
                        result["stages"].setdefault(stage["target"], stage["outcome"])
        for row in rows:
            receipt = dict(row)
            for key in ("facts", "evidence"):
                decoded = json.loads(receipt[key] or "{}")
                if not isinstance(decoded, dict):
                    raise TypeError("Invalid receipt")
                receipt[key] = {
                    k: v for k, v in decoded.items()
                    if k in {"before", "after", "cost", "quantity", "cards", "device", "strip", "stars"}
                    and type(v) is int
                }
                if decoded.get("currency") in ("green", "yellow", "event"):
                    receipt[key]["currency"] = decoded["currency"]
            result["receipts"].append(receipt)
        return result

    def _battle_history(self, account: AccountConfig, start: datetime | None = None,
                        synced: datetime | None = None) -> tuple[set[str], set[str], int]:
        done: set[str] = set()
        verified: set[str] = set()
        today = 0
        day = game_date()
        if self.path.exists():
            with self._open() as db:
                rows = db.execute(
                    """SELECT account_id,target,event,game_day,outcome,step,evidence,created_at,resolved_at FROM actions
                    WHERE owner=? AND step IN ('event_clear','event_farm')
                    AND outcome IN ('verified', 'manual_applied')""",
                    (identity(account),),
                ).fetchall()
            stale = False
            for row in rows:
                if row["game_day"] == day:
                    today += 1
                if game_label(row["event"]) == game_label(account.autopilot.event_name):
                    done.add(row["target"])
                    if synced and (not row["resolved_at"] or datetime.fromisoformat(row["resolved_at"]) >= synced):
                        stale = True
                    if row["account_id"] != account.id or row["outcome"] != "verified":
                        continue
                    if start and datetime.fromisoformat(row["created_at"]) < start:
                        continue
                    evidence = json.loads(row["evidence"])
                    if (isinstance(evidence, dict) and evidence.get("stage") == row["target"]
                            and evidence.get("stars") == 3 and evidence.get("difficulty") == "normal"):
                        verified.add(row["target"])
            if stale:
                verified.clear()
        return done, verified, today

    def farmable(self, account: AccountConfig, start: datetime | None = None,
                 synced: datetime | None = None) -> set[str]:
        _, verified, today = self._battle_history(account, start, synced)
        policy = account.autopilot
        if policy.event_clear_mode == "daily_cap" and today >= policy.max_auto_stages_per_day:
            return set()
        return {stage for stage in verified.intersection(policy.event_stages)
                if "-EX-" not in stage and "-S-" not in stage}

    def stages(self, account: AccountConfig, *, choose_one: bool = False) -> list[str]:
        """An adaptive round may choose one confirmed candidate while daily capacity remains."""
        policy = account.autopilot
        stages = []
        for stage in dict.fromkeys(policy.event_stages):
            tier = "ex" if "-EX-" in stage else "s" if "-S-" in stage else "normal"
            if tier in policy.event_clear_tiers:
                stages.append(stage)
        done, _, today = self._battle_history(account)
        stages = [stage for stage in stages if stage not in done]
        if policy.event_clear_mode == "daily_cap":
            remaining = max(0, policy.max_auto_stages_per_day - today)
            if not choose_one or not remaining:
                stages = stages[:remaining]
        return stages

    def claim(self, account: AccountConfig, step: str, target: str, facts: dict[str, Any]) -> str:
        token = uuid4().hex
        with self._open(write=True) as db:
            if db.execute("SELECT 1 FROM actions WHERE outcome='pending'").fetchone():
                raise SafetyViolationError("上次提交结果待核实，已禁止重放。")
            db.execute(
                """INSERT INTO actions(id, account_id, owner, step, target, event,
                game_day, created_at, facts, outcome) VALUES(?,?,?,?,?,?,?,?,?,'pending')""",
                (
                    token,
                    account.id,
                    identity(account),
                    step,
                    target,
                    game_label(account.autopilot.event_name),
                    game_date(),
                    datetime.now(UTC).isoformat(),
                    json.dumps(facts, ensure_ascii=False),
                ),
            )
        return token

    def close(self, token: str, outcome: str, evidence: dict[str, Any]) -> None:
        if outcome not in ("verified", "manual_applied", "manual_not_applied") or not evidence:
            raise SafetyViolationError("缺少必要的结果核验信息。")
        with self._open(write=True) as db:
            row = db.execute(
                """UPDATE actions SET outcome=?, resolved_at=?, evidence=?
                WHERE id=? AND outcome='pending'""",
                (
                    outcome,
                    datetime.now(UTC).isoformat(),
                    json.dumps(evidence, ensure_ascii=False),
                    token,
                ),
            )
            if row.rowcount != 1:
                raise SafetyViolationError("待核实记录不存在或已经处理，请刷新。")
