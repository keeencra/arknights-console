"""Per-binding training drafts and versioned local plans."""

import hashlib
import json
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from core.automation.ledger import exclusive_run
from core.config import AccountConfig
from core.planners.modules import PlanError
from core.planners.training import Goal, TrainingPlan, catalog, estimate
from core.services.accounts import read_account_snapshot
from core.services.local_files import checked_path, save_model
from core.services.modules import plan_file
from core.services.overview import resolve_account_dir
from core.services.skland import attach


class Edit(TrainingPlan):
    account_id: str
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope: str
    version: int = Field(ge=0)
    saved_at: datetime | None
    plan: TrainingPlan


def _mastery(skills, i):
    if isinstance(skills, list) and i < len(skills):
        value = skills[i]
    elif isinstance(skills, dict):
        value = skills.get(str(i + 1))
    else:
        return None
    if isinstance(value, dict):
        value = value.get("mastery", value.get("specializeLevel"))
    return value if type(value) is int and 0 <= value <= 3 else None


def _options(box, saved: TrainingPlan) -> dict:
    db = catalog()["operators"]
    owned = {}
    for name, row in box.items():
        cid = row.get("char_id")
        if not isinstance(cid, str) or cid not in db or db[cid]["name"] != name:
            continue
        caps = db[cid]["caps"]
        if not 0 <= row["elite"] < len(caps) or not 1 <= row["level"] <= caps[row["elite"]]:
            continue
        owned[cid] = row
    ids = set(owned) | {goal.operator for goal in saved.targets}
    if ids - db.keys():
        raise PlanError("已保存目标缺少对应干员资料，请核对离线目录。")
    output = {}
    for cid in sorted(ids):
        op = owned.get(cid, {})
        spec = db[cid]
        skill = op.get("skill_level")
        output[cid] = {
            "owned": bool(op),
            "name": spec["name"],
            "caps": spec["caps"],
            "rarity": spec["rarity"],
            "elite": op.get("elite"),
            "level": op.get("level"),
            "skill": skill if type(skill) is int and 1 <= skill <= 7 else None,
            "trust": op.get("skland_trust"),
            "mastery": [_mastery(op.get("skills"), i) for i in range(3)],
            "skill_phases": [entry[0] for entry in spec["skills"]],
            "limits": [len(skill) for skill in spec["mastery"]],
        }
    return output


def report(
    account: AccountConfig | None, data: Path, edit: Edit | None = None, *, save: bool = False
) -> dict:
    if save and (account is None or edit is None):
        raise PlanError("演示仅供试算。")
    account_id = account.id if account else "demo-doctor"
    scope = plan_file(account, training=True) if account else "demo"
    with exclusive_run([], data) if save else nullcontext():
        empty = TrainingPlan(targets=[], reserve=0, exp_reserve=0, craft=False)
        record = Record(scope=scope, version=0, plan=empty, saved_at=None)
        if account:
            path = checked_path(data, scope)
            if path.exists():
                record = Record.model_validate_json(path.read_bytes())
                if record.scope != scope:
                    raise PlanError("档案与账号不一致，原计划已保留。")
            snap, box = read_account_snapshot(account.id, resolve_account_dir(account, data))
            sources = {
                key: {k: snap[key][k] for k in ("source", "present", "synced_at", "updated_at")}
                for key in ("box", "depot")
            }
            if snap["box"]["source"] != "maa_export":
                box = {}
            stock = {k: v for k, v in snap["depot_counts"].items() if type(v) is int}
        else:
            box = {
                "拉普兰德": {
                    "char_id": "char_140_whitew",
                    "elite": 1,
                    "level": 65,
                    "skill_level": 6,
                    "skills": [0, 0],
                },
                "阿米娅": {"char_id": "char_002_amiya", "elite": 1, "level": 50},
            }
            stock = {
                "4001": 240000,
                "3223": 0,
                "3222": 5,
                "2001": 5,
                "2002": 8,
                "2003": 20,
                "2004": 99,
                "30064": 2,
                "3303": 14,
            }
            sources = {key: {"source": "demo", "present": True} for key in ("box", "depot")}
            record.plan.targets = [
                Goal(
                    operator="char_140_whitew",
                    priority=1,
                    elite=2,
                    level=30,
                    skill=7,
                    mastery=[0, 1, 0],
                )
            ]
        cloud = attach(account, data, box) if account and box else None
        options = _options(box, record.plan)
        evidence = json.dumps([box, stock, sources], sort_keys=True).encode()

        def revision():
            return hashlib.sha256(record.model_dump_json().encode() + evidence).hexdigest()

        plan = record.plan
        if edit is not None:
            if edit.account_id != account_id or edit.revision != revision():
                raise PlanError("账号、练度、库存或计划已变化，请重新读取。")
            plan = TrainingPlan.model_validate(edit.model_dump(exclude={"account_id", "revision"}))
            plan.targets.sort(key=lambda g: g.priority)
            for goal in plan.targets:
                if (
                    not options.get(goal.operator, {}).get("owned")
                    and goal not in record.plan.targets
                ):
                    raise PlanError("未在本号导出中核对到干员，只能保留或移除原目标。")
        result = estimate(plan, options, stock)
        if save:
            record = Record(
                scope=scope, version=record.version + 1, saved_at=datetime.now(UTC), plan=plan
            )
            save_model(path, record)
            if Record.model_validate_json(path.read_bytes()) != record:
                raise PlanError("回读失败，请重新读取并核实。")
            options = _options(box, plan)
        return {
            "account_id": account_id,
            "revision": revision(),
            "saved_at": record.saved_at,
            "plan": plan.model_dump(exclude_defaults=True)
            | {"estimate_unknown": plan.estimate_unknown},
            "options": options,
            "sources": sources,
            "skland": cloud,
            **result,
        }
