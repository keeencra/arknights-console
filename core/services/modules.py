"""Local, account-bound module plans. No MAA, device or network calls."""

from __future__ import annotations

import hashlib
import json
from contextlib import nullcontext
from datetime import UTC, datetime
from functools import cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from core.automation.ledger import exclusive_run
from core.config import AccountConfig
from core.planners.modules import Plan, PlanError, Target, estimate
from core.services.accounts import read_account_snapshot
from core.services.local_files import checked_path, save_model
from core.services.module_conditions import conditions
from core.services.overview import resolve_account_dir
from core.services.skland import attach


class Edit(Plan):
    account_id: str
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class Book(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope: str
    version: int = Field(ge=0)
    saved_at: datetime | None
    plan: Plan


@cache
def catalog() -> dict[str, dict]:
    return json.loads(Path(__file__).with_name("module_catalog.json").read_text("utf-8"))


def plan_file(account: AccountConfig, *, training: bool = False) -> str:
    # Rebinding a slot to another role or archive must not inherit its training goals.
    scope = [
        account.server.value, account.id, account.autopilot.expected_uid,
        account.maa_export_dir or "", account.maa_dir or "", account.maa_profile or "",
    ]
    key = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
    return f"state/{'training' if training else 'modules'}-{key}.json"


def _level(op: dict, module: str) -> int | None:
    # An unrelated equipped module or an absent list tells us nothing about this one.
    raw = op.get("modules")
    if isinstance(raw, dict):
        entry = raw.get(module)
        if entry is not None:
            if isinstance(entry,dict) and any(entry.get(key,module) != module for key in ("id","equipId")):
                return None
            raw = [dict(entry, id=module) if isinstance(entry, dict)
                   else {"id": module, "level": entry}]
        else:
            raw = [raw]
    entries = [*raw] if isinstance(raw, list) else []
    entries.append(op.get("module"))
    levels = set()
    for row in entries:
        if not isinstance(row, dict) or module not in (row.get("id"), row.get("equipId")):
            continue
        if any(row.get(key,module) != module for key in ("id","equipId")):
            return None
        value = row.get("level", row.get("stage"))
        if (type(value) is not int or not 0 <= value <= 3
                or type(row.get("stage",value)) is not int or row.get("stage",value) != value
                or ("locked" in row and row["locked"] is not (value == 0))):
            return None
        levels.add(value)
    return levels.pop() if len(levels) == 1 else None


def _options(roster: dict, saved: Plan) -> dict[str, dict]:
    by_id: dict[str, dict | None] = {}
    for name, op in roster.items():
        char = op.get("char_id")
        if isinstance(char, str) and char:
            by_id[char] = None if char in by_id else {**op, "name": name}
    retained = {t.module for t in saved.targets}
    options = {}
    for mid, spec in catalog().items():
        op = by_id.get(spec["operator"])
        if not op and mid not in retained:
            continue
        options[mid] = {
            **spec,
            "conditions": conditions(mid),
            "name": op["name"] if op else spec["operator"],
            "owned": bool(op),
            "elite": op["elite"] if op else None,
            "op_level": op["level"] if op else None,
            "current": _level(op, mid) if op else None,
            "current_trust": op.get("skland_trust") if op else None,
        }
    if retained - options.keys():
        raise PlanError("已保存的模组缺少对应资料，原计划已保留。")
    return options


def _demo():
    # No reference to configured accounts or their files.
    roster = {"示例辅助": {"char_id": "char_248_mgllan", "elite": 2, "level": 60}}
    stock = {"4001": 240000, "mod_unlock_token": 8, "30115": 2, "30125": 1}
    sources = {key: {"source": "demo", "present": True} for key in ("box", "depot")}
    plan = Plan(reserve=50000, targets=[
        Target(module="uniequip_002_mgllan", priority=1, level=1),
        Target(module="uniequip_002_mgllan", priority=2, level=3),
    ])
    return Book(scope="demo", version=0, saved_at=None, plan=plan), roster, stock, sources


def module_report(
    account: AccountConfig | None, data: Path, edit: Edit | None = None, *, save: bool = False
) -> dict:
    if save and (account is None or edit is None):
        raise PlanError("请先选择正式账号。")
    account_id = account.id if account else "demo-doctor"
    # Readers see either the old or the new complete document. Serialize only writers.
    with exclusive_run([], data) if save else nullcontext():
        if account is None:
            book, roster, stock, sources = _demo()
        else:
            scope = plan_file(account)
            path = checked_path(data, scope)
            if path.exists():
                book = Book.model_validate_json(path.read_bytes())
                if book.scope != scope:
                    raise PlanError("账号与计划不符，原文件已保留。")
            else:
                book = Book(scope=scope, version=0, saved_at=None, plan=Plan(reserve=0, targets=[]))
            snap, roster = read_account_snapshot(account.id, resolve_account_dir(account, data))
            if snap["box"]["source"] != "maa_export":
                roster = {}
            stock = {k: v for k, v in snap["depot_counts"].items() if type(v) is int}
            sources = {
                key: {k: snap[key][k] for k in ("source", "present", "synced_at", "updated_at")}
                for key in ("box", "depot")
            }

        cloud = attach(account, data, roster) if account and roster else None
        options = _options(roster, book.plan)
        fingerprint = json.dumps([options, stock, sources], sort_keys=True).encode()

        def revision() -> str:
            return hashlib.sha256(book.model_dump_json().encode() + fingerprint).hexdigest()

        plan = book.plan
        if edit is not None:
            if edit.account_id != account_id or edit.revision != revision():
                raise PlanError("账号、导出或计划已变化，请重新读取后再编辑。")
            plan = Plan(reserve=edit.reserve, confirmed=edit.confirmed,
                        targets=sorted(edit.targets, key=lambda t: t.priority))
            for target in plan.targets:
                if not options.get(target.module, {}).get("owned") and target not in book.plan.targets:
                    raise PlanError("仅能为本号导出中已持有的干员新增或修改模组目标。")
        result = estimate(plan, options, stock)
        if save:
            book = Book(scope=scope, version=book.version + 1, saved_at=datetime.now(UTC), plan=plan)
            save_model(path, book)
            if Book.model_validate_json(path.read_bytes()) != book:
                raise PlanError("保存后回读不一致，请重新核对。")
            options = _options(roster, plan)
            fingerprint = json.dumps([options, stock, sources], sort_keys=True).encode()
        return {
            "account_id": account_id,
            "revision": revision(),
            "saved_at": book.saved_at,
            "plan": plan.model_dump(),
            "sources": sources,
            "skland": cloud,
            "options": {
                mid: {k: v for k, v in info.items() if k not in ("costs", "trust")}
                for mid, info in options.items()
            },
            **result,
        }
