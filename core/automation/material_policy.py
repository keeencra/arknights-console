"""Material goals, verified stage candidates and one-use, role-bound warehouse observations."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy
from core.planners.monthly_card import game_date
from core.services.items import ITEMS, MATERIAL_IDS
from core.services.materials import records, resource

SCAN = "depot_scan"
FARM = "material_farm"
CRAFT = "material_craft"
MAX_AGE = 300
STORY = re.compile(r"S?[0-9]{1,2}-[0-9]{1,3}")

# Known identities and possible item kinds only. A stage and its cost must still be
# present in this account's stages.json. CE entries often list only furniture.
RESOURCE_STAGES = {
    f"{prefix}-{level}": (f"{key}_{level}", frozenset(items))
    for prefix, key, levels in (
        ("CE", "wk_melee", [("4001",)] * 6),
        ("LS", "wk_kc", [
            ("2001", "2002"),
            ("2001", "2002"),
            ("2001", "2002", "2003"),
            ("2001", "2002", "2003", "2004"),
            ("2002", "2003", "2004"),
            ("2003", "2004"),
        ]),
        ("CA", "wk_fly", [
            ("3301",),
            ("3301",),
            ("3301", "3302"),
            ("3301", "3302", "3303"),
            ("3301", "3302", "3303"),
        ]),
        ("PR-A", "pro_a", [("3231", "3261"), ("3232", "3262")]),
        ("PR-B", "pro_b", [("3241", "3251"), ("3242", "3252")]),
        ("PR-C", "pro_c", [("3211", "3271"), ("3212", "3272")]),
        ("PR-D", "pro_d", [("3221", "3281"), ("3222", "3282")]),
    )
    for level, items in enumerate(levels, 1)
}


def enabled(p: DailyPolicy, step: str) -> bool:
    return step in (SCAN, CRAFT, "growth_special") or (step == FARM and p.by_demand())


def targets(p: DailyPolicy) -> list[str]:
    if p.material_mode == "growth" and p.uses_training():
        first = "常规培养" if p.growth_first == "training" else "模组培养"
        result = [
            f"培养总预算至 P{p.growth_priority}，同档{first}优先",
            f"模组至 P{min(p.growth_priority, p.module_priority)}，最高 {p.module_max_level} 级",
            "按配方补足原料，逐件复核" if p.growth_expand else "仅补成品缺口，不展开配方",
        ]
        if p.growth_resources:
            result.append("核对龙门币、作战记录、技巧概要和芯片，资源关逐场回仓确认")
        return result
    if p.material_mode == "modules" and p.uses_training():
        return [f"按本号模组计划分配材料，优先级至 P{p.module_priority}，最高 {p.module_max_level} 级"]
    if p.uses_training():
        return ["按本号已保存的常规培养计划分配材料，逐步复核库存"]
    if not p.material_goals:
        raise ValueError("请先设置材料目标库存。")
    return [f"{g.name} ≥ {g.target}" for g in p.material_goals]


def allowed_stage(p, code):
    return (
        isinstance(code, str)
        and (not p.material_stages or code in p.material_stages)
        and (
            STORY.fullmatch(code) is not None
            or p.material_mode == "growth" and p.growth_resources and code in RESOURCE_STAGES
        )
    )


def item_ids(p, supply):
    """Bind preview, icon files and drop matching to the same local item identities."""
    ids = MATERIAL_IDS
    if p.material_mode == "growth" and p.growth_resources and supply:
        ids = supply.get("item_ids")
        if not isinstance(ids, dict):
            raise ValueError("培养总预算缺少可核实的物品清单。")
    selected = {}
    for name in names(p, supply):
        key = ids.get(name)
        if not isinstance(key, str) or key not in ITEMS or ITEMS[key][0] != name:
            raise ValueError(f"无法核实{name}的仓库物品编号。")
        selected[name] = key
    return selected


def _resource_drops(stage, drops):
    expected_id, possible = RESOURCE_STAGES[stage["code"]]
    if stage.get("stageId") not in (None, expected_id):
        return set()
    if drops:
        # A conflicting class, tier or unrelated normal drop invalidates this mapping.
        return drops if drops <= possible else set()
    entries = stage.get("dropInfos", [])
    if stage.get("stageId") != expected_id or not isinstance(entries, list) or any(
        not isinstance(row, dict) or row.get("dropType") != "FURNITURE" for row in entries
    ):
        return set()
    return possible


def catalog(p: DailyPolicy, maa_dir: str | None, supply=None) -> list[dict]:
    """Never guess costs, drop rates or the content of ambiguous stage codes."""
    if not maa_dir:
        return []
    data = resource(Path(maa_dir) / "resource/stages.json", 32_000_000)
    wanted = {key: name for name, key in item_ids(p, supply).items()}
    variants: dict[str, set] = {}
    identities = {}
    for stage in records(data):
        code, cost = stage.get("code"), stage.get("apCost")
        if not allowed_stage(p, code):
            continue
        if stage.get("difficulty") not in (None, "NORMAL", "normal"):
            continue
        drops = {
            str(r.get("itemId")) for r in records(stage.get("dropInfos"))
            if r.get("dropType") == "NORMAL_DROP"
        }
        if code in RESOURCE_STAGES:
            drops = _resource_drops(stage, drops)
        else:
            if stage.get("stageId") and not str(stage["stageId"]).startswith(("main_", "sub_")):
                continue
            drops.intersection_update(MATERIAL_IDS.values())
        matched = tuple(name for key, name in wanted.items() if key in drops)
        if p.growth_penguin:
            sid = stage.get("stageId")
            identities.setdefault(code, set()).add(sid if isinstance(sid, str) else None)
        variants.setdefault(code, set()).add((cost if type(cost) is int else 0, matched))
    choices = []
    # For equivalent resource targets, keep an explicit candidate order. With
    # no preference use the highest eligible tier, never an estimated yield.
    def default_order(code):
        if code in RESOURCE_STAGES:
            return code[:-1], -int(code[-1])
        return code, 0

    for code in p.material_stages or sorted(variants, key=default_order):
        entries = variants.get(code, set())
        if len(entries) != 1:
            continue
        cost, matched = next(iter(entries))
        if matched and 0 < cost <= p.sanity_cost_limit:
            option = {"stage": code, "cost": cost, "drops": list(matched)}
            if len(identities.get(code, ())) == 1 and (sid := next(iter(identities[code]))):
                option["stage_id"] = sid
            choices.append(option)
    return choices


def valid_count(n, name=None) -> bool:
    return type(n) is int and 0 <= n <= (999_999_999 if name == "龙门币" else 999_999)


def names(p, supply):
    if p.uses_training():
        if not supply:
            raise ValueError("缺少本号培养计划。")
        return supply["names"]
    return [g.name for g in p.material_goals]


def analyze(p: DailyPolicy, choices: list[dict], counts: dict, supply=None, *, now=None, closed=(),
            ledger=None, db=None, spent=0, owner=None) -> dict:
    if p.uses_training():
        from core.automation import growth_calendar, rotation
        from core.automation.training_supply import allocate

        stock = {k: n for k, n in counts.items() if valid_count(n, k)}
        if p.growth_resources and p.material_mode == "growth":
            return growth_calendar.allocate(p, supply, choices, stock, now or rotation.utc_now(), closed,
                                            ledger=ledger, db=db, spent=spent, owner=owner)
        return allocate(supply, choices, stock)
    rows, gaps = [], {}
    for goal in p.material_goals:
        n = counts.get(goal.name)
        stock = n if valid_count(n) else None
        gap = max(0, goal.target - stock) if stock is not None else None
        rows.append({"name": goal.name, "stock": stock, "target": goal.target, "gap": gap})
        if gap:
            gaps[goal.name] = gap
    result = {"rows": rows, "choice": None, "reason": ""}
    if not rows or any(r["gap"] is None for r in rows):
        result["reason"] = "目标库存未全部核实，不安排作战。"
    elif not gaps:
        result["reason"] = "目标库存已全部达标。"
    else:
        ranked = []
        for option in choices:
            hits = [name for name in option["drops"] if name in gaps]
            if hits:
                primary = max(hits, key=gaps.get)
                ranked.append(((gaps[primary], len(hits), -option["cost"]), option, primary))
        if ranked:
            _, best, name = max(ranked, key=lambda item: item[0])
            result["choice"] = best
            result["reason"] = f"{name}缺 {gaps[name]} 件，{best['stage']} 每场 {best['cost']} 理智。"
        else:
            result["reason"] = "仍有缺口，未找到符合清单、掉落和理智上限的普通关卡。"
    return result


def save_scan(db, owner, day, digest, counts, choices, *, red_wait=None):
    if day != game_date() or not digest or not all(valid_count(n, k) for k, n in counts.items()):
        raise SafetyViolationError("仓库核对跨游戏日或读数异常。")
    token = uuid4().hex
    db.execute("""CREATE TABLE IF NOT EXISTS material_scan(
        owner TEXT PRIMARY KEY, token TEXT, day TEXT, at TEXT, digest TEXT, counts TEXT,
        choices TEXT, used INTEGER NOT NULL)""")
    db.execute(
        "INSERT OR REPLACE INTO material_scan VALUES(?,?,?,?,?,?,?,0)",
        (owner, token, day, datetime.now(UTC).isoformat(), digest, json.dumps(counts), json.dumps(choices)),
    )
    if red_wait:
        db.execute("""CREATE TABLE IF NOT EXISTS growth_red_wait(
            owner TEXT PRIMARY KEY, scan TEXT NOT NULL, details TEXT NOT NULL)""")
        db.execute("INSERT OR REPLACE INTO growth_red_wait VALUES(?,?,?)",
                   (owner, token, json.dumps(red_wait)))
    return token


def latest(db, owner):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='material_scan'").fetchone():
        return None
    row = db.execute("SELECT * FROM material_scan WHERE owner=?", (owner,)).fetchone()
    if not row:
        return None
    scan = dict(row)
    scan["counts"] = json.loads(scan["counts"])
    scan["choices"] = json.loads(scan["choices"])
    return scan


def require_scan(db, owner, day, digest, token, choices=None):
    """Check the one-use warehouse observation inside the caller's claim transaction."""
    try:
        scan = latest(db, owner)
        if not scan:
            raise SafetyViolationError("缺少本号本次仓库核对。")
        age = (datetime.now(UTC) - datetime.fromisoformat(scan["at"])).total_seconds()
    except (TypeError, ValueError, OverflowError) as exc:
        raise SafetyViolationError("本次仓库读数或核对时间异常。") from exc
    if (
        scan["used"] or scan["token"] != token
        or scan["day"] != day or day != game_date() or scan["digest"] != digest
        or not isinstance(scan["counts"], dict)
        or not all(valid_count(n, k) for k, n in scan["counts"].items())
        or (choices is not None and choices != scan["choices"])
        or not 0 <= age <= MAX_AGE
    ):
        raise SafetyViolationError("缺少本号本次仓库核对，或读数已使用、已过期。")
    return scan


def consume(db, owner, day, p, target, facts, supply=None, *, craft=False, choices=None, spent=0):
    """Reserve the scan in the same transaction as the combat or workshop claim."""
    from core.automation import growth_calendar

    scan = require_scan(db, owner, day, facts.get("templates"), facts.get("scan"), choices)
    result = analyze(p, scan["choices"], scan["counts"], supply,
                     closed=growth_calendar.closed(db, owner, day), db=db, spent=spent, owner=owner)
    if craft:
        job = result.get("next_craft")
        if supply and supply.get("resources") and facts.get("before") != scan["counts"].get("龙门币"):
            raise SafetyViolationError("加工站与当次仓库的龙门币余额不一致。")
        if not job or target != job["name"] or any(facts.get(k) != v for k, v in job.items()):
            raise SafetyViolationError("合成目标、库存或费用与本号培养计划不一致。")
        db.execute("UPDATE material_scan SET used=1 WHERE owner=?", (owner,))
        return
    choice = result["choice"]
    if (
        not choice or choice["stage"] != target or choice["cost"] != facts.get("cost")
        or choice.get("activity_id") != facts.get("activity_id")
        or not (p.growth_activity and choice.get("activity_id") or allowed_stage(p, target))
    ):
        raise SafetyViolationError("目标关卡与库存缺口或理智费用不符。")
    db.execute("UPDATE material_scan SET used=1 WHERE owner=?", (owner,))
