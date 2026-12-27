"""One interrupted daily rotation, never an execution grant. Writers hold exclusive_run."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from core.automation import (
    base_policy,
    cert_policy,
    daily_policy,
    event_rotation,
    reward_policy,
    rotation,
)
from core.automation.daily_policy import DAILY
from core.automation.ledger import REWARD_TARGETS, Ledger
from core.config import AppConfig
from core.planners.monthly_card import game_date


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: str
    step: str
    digest: str
    stages: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def from_row(cls, row):
        return cls(
            account_id=row["account_id"],
            step=row["step"],
            digest=row.get("daily_digest") or row.get("reward_digest") or "",
            stages={k: row.get("job_hashes", {}).get(k, "") for k in row["targets"]}
            if row["step"] in event_rotation.BATTLES else {},
        )

    def permits(self, item: Item) -> bool:
        # A partial event clear may only remove stages. Every remaining job stays frozen.
        return (
            self.account_id == item.account_id and self.step == item.step
            and self.digest == item.digest
            and all(self.stages.get(stage) == digest for stage, digest in item.stages.items())
        )


def fingerprint(config: AppConfig) -> str:
    data = json.dumps(config.model_dump(mode="json"), sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


class Checkpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(default_factory=lambda: uuid4().hex, pattern="^[a-f0-9]{32}$")
    updated: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))
    config_hash: str
    day: str
    shift: str
    items: list[Item] = Field(min_length=1)


def _read(ledger: Ledger, config: AppConfig):
    stored = ledger.rotation_checkpoint()
    if not stored:
        return None
    doc, cursor, spent = stored
    cp = Checkpoint.model_validate_json(doc)
    if not config.rotation.resume_tasks or cp.config_hash != fingerprint(config):
        raise RuntimeError("轮换配置已变化，请重新演练完整计划。")
    if cp.day != game_date() or (
        any(i.step in ("base_collect", "base_shift") for i in cp.items)
        and cp.shift != base_policy.period()
    ):
        raise RuntimeError("断点已跨游戏日或基建班次，请重新演练完整计划。")
    if ledger.pending():
        raise RuntimeError("请先核实上次提交，断点不会自动重放。")
    accounts = {
        a.id: a for a in config.active_accounts() if a.autopilot.enabled and a.autopilot.rotate
    }
    if any(i.account_id not in accounts for i in cp.items):
        raise ValueError("断点账号无效。")
    # A receipt can be committed just before a crash, or reconciled manually afterwards.
    # Recalculate before offering a resume. Reading status must never clear the checkpoint.
    receipts, usage, left = {}, {}, []
    for item in cp.items:
        key = item.account_id
        account = accounts[key]
        if item.step == cert_policy.STEP:
            if not cert_policy.selected(account.autopilot):
                raise ValueError("凭证轮换未启用。")
            month = cert_policy.scope(account.autopilot, ledger.cert_usage(account, cp.day[:7]))
            if not cert_policy.actionable(month):
                continue
        if item.step in event_rotation.ROUTED and event_rotation.selected(account.autopilot):
            if event_rotation.route(account, {"step": item.step, "summary": ""}, ledger, rotation.utc_now(), None):
                continue
        elif item.step in event_rotation.STEPS:
            raise ValueError("活动轮换未启用。")
        if item.step in REWARD_TARGETS:
            if item.step == "claim_event" and not reward_policy.active(
                account.autopilot.reward_event, rotation.utc_now()
            ):
                continue
            if key not in receipts:
                receipts[key] = ledger.reward_receipts(account, cp.day)
            if item.step in receipts[key]:
                continue
        elif item.step in DAILY:
            if key not in usage:
                usage[key] = ledger.daily_usage(account, cp.day)
            if not daily_policy.targets(account.autopilot.daily, item.step, usage[key]):
                continue
        left.append(item)
    if not left:
        return None
    cp.items = left
    remaining = config.safety.max_actions_per_run - spent
    if remaining <= 0:
        raise RuntimeError("原批次已用尽提交额度，不能续跑。")
    keys = [(i.account_id, i.step) for i in cp.items]
    if len(keys) != len(set(keys)) or any(
        s not in DAILY and s not in REWARD_TARGETS and s not in event_rotation.STEPS
        and s != cert_policy.STEP for _, s in keys
    ):
        raise ValueError("断点任务无效。")
    summary = {
        "available": True,
        "version": cp.version,
        "day": cp.day,
        "updated": cp.updated.isoformat(),
        "remaining": len(keys),
        "budget": remaining,
        "account_id": keys[0][0],
        "step": keys[0][1],
    }
    return cp, cursor, summary


def status(ledger: Ledger, config: AppConfig):
    if not config.rotation.resume_tasks:
        return None
    try:
        record = _read(ledger, config)
        return record[2] if record else None
    except RuntimeError as exc:
        return {"available": False, "reason": str(exc)}
    except (OSError, ValueError, sqlite3.Error):
        return {"available": False, "reason": "无法核实轮换断点，请检查本地台账。"}


def preview(ledger: Ledger, config: AppConfig, actions: list[dict], queue: dict):
    record = _read(ledger, config)
    if not record:
        raise ValueError("没有可用的日常断点。")
    cp, _, summary = record
    rows = {(r["account_id"], r["step"]): r for r in actions}
    selected = []
    for item in cp.items:
        row = rows.get((item.account_id, item.step))
        if not row:
            raise ValueError("原任务范围已变化。")
        if row.get("blocked_code") == "already_claimed":
            continue
        if not row.get("blocked_reason") and not item.permits(Item.from_row(row)):
            raise ValueError("日常识别资源已变化，请重新演练完整轮换。")
        selected.append(row)
    queue["checkpoint"] = summary
    queue["queue"] = [
        a for a in queue["queue"] if any(r["account_id"] == a["id"] for r in selected)
    ]
    return selected


class Writer:
    def __init__(self, ledger: Ledger, config: AppConfig, plan: dict, budget):
        self.ledger = ledger
        self.cursor = None
        queue = plan["rotation"]
        if queue["mode"] == "resume":
            record = _read(ledger, config)
            if not record or record[2] != queue["checkpoint"]:
                raise RuntimeError("断点或提交额度已变化，请重新演练。")
            cp, self.cursor, summary = record
            budget.remaining = summary["budget"]
            self.items = [Item.from_row(r) for r in plan["actions"]]
            if not self.items or any(not any(prev.permits(i) for prev in cp.items) for i in self.items):
                raise RuntimeError("断点任务已变化。")
            self.shift = cp.shift
        else:
            self.items = [Item.from_row(r) for r in plan["actions"] if not r.get("blocked_reason")]
            self.shift = base_policy.period()
        self.config_hash = fingerprint(config)
        self.day = plan["game_date"]
        self.save()

    def save(self):
        doc = (
            Checkpoint(
                config_hash=self.config_hash, day=self.day, shift=self.shift, items=self.items
            ).model_dump_json()
            if self.items
            else None
        )
        self.cursor = self.ledger.save_rotation_checkpoint(doc, self.cursor)

    def complete(self, row):
        self.items = [
            i for i in self.items if (i.account_id, i.step) != (row["account_id"], row["step"])
        ]
        self.save()
