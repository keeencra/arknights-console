"""Material goals, ordinary story drops and one-use, role-bound warehouse observations."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy
from core.planners.monthly_card import game_date
from core.services.items import MATERIAL_IDS
from core.services.materials import records, resource

SCAN = "depot_scan"
FARM = "material_farm"
CRAFT = "material_craft"
MAX_AGE = 300


def enabled(p: DailyPolicy, step: str) -> bool:
    return step in (SCAN, CRAFT) or (step == FARM and p.by_demand())


def targets(p: DailyPolicy) -> list[str]:
    if p.material_mode == "modules" and p.uses_training():
        return [f"按本号模组计划分配材料，优先级至 P{p.module_priority}，最高 {p.module_max_level} 级"]
    if p.uses_training():
        return ["按本号已保存的常规培养计划分配材料，逐步复核库存"]
    if not p.material_goals:
        raise ValueError("请先设置材料目标库存。")
    return [f"{g.name} ≥ {g.target}" for g in p.material_goals]


def catalog(p: DailyPolicy, maa_dir: str | None, supply=None) -> list[dict]:
    """Never guess costs, drop rates or the content of ambiguous stage codes."""
    if not maa_dir:
        return []
    data = resource(Path(maa_dir) / "resource/stages.json", 32_000_000)
    wanted = {MATERIAL_IDS[name]: name for name in names(p, supply)}
    variants: dict[str, set] = {}
    for stage in records(data):
        code, cost = stage.get("code"), stage.get("apCost")
        if not isinstance(code, str) or not re.fullmatch(r"S?[0-9]{1,2}-[0-9]{1,3}", code):
            continue
        if p.material_stages and code not in p.material_stages:
            continue
        if stage.get("stageId") and not str(stage["stageId"]).startswith(("main_", "sub_")):
            continue
        if stage.get("difficulty") not in (None, "NORMAL", "normal"):
            continue
        drops = {
            str(r.get("itemId")) for r in records(stage.get("dropInfos"))
            if r.get("dropType") == "NORMAL_DROP"
        }
        matched = tuple(name for key, name in wanted.items() if key in drops)
        variants.setdefault(code, set()).add((cost if type(cost) is int else 0, matched))
    choices = []
    for code in p.material_stages or sorted(variants):
        entries = variants.get(code, set())
        if len(entries) != 1:
            continue
        cost, matched = next(iter(entries))
        if matched and 0 < cost <= p.sanity_cost_limit:
            choices.append({"stage": code, "cost": cost, "drops": list(matched)})
    return choices


def valid_count(n) -> bool:
    return type(n) is int and 0 <= n <= 999999


def names(p, supply):
    if p.uses_training():
        if not supply:
            raise ValueError("缺少本号培养计划。")
        return supply["names"]
    return [g.name for g in p.material_goals]


def analyze(p: DailyPolicy, choices: list[dict], counts: dict, supply=None) -> dict:
    if p.uses_training():
        from core.automation.training_supply import allocate

        return allocate(supply, choices, {k: n for k, n in counts.items() if valid_count(n)})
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


def save_scan(db, owner, day, digest, counts, choices):
    if day != game_date() or not digest or not all(valid_count(n) for n in counts.values()):
        raise SafetyViolationError("仓库核对跨游戏日或读数异常。")
    token = uuid4().hex
    db.execute("""CREATE TABLE IF NOT EXISTS material_scan(
        owner TEXT PRIMARY KEY, token TEXT, day TEXT, at TEXT, digest TEXT, counts TEXT,
        choices TEXT, used INTEGER NOT NULL)""")
    db.execute(
        "INSERT OR REPLACE INTO material_scan VALUES(?,?,?,?,?,?,?,0)",
        (owner, token, day, datetime.now(UTC).isoformat(), digest, json.dumps(counts), json.dumps(choices)),
    )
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


def consume(db, owner, day, p, target, facts, supply=None, *, craft=False, choices=None):
    """Reserve the scan in the same transaction as the combat or workshop claim."""
    scan = latest(db, owner)
    if (
        not scan or scan["used"] or scan["token"] != facts.get("scan")
        or scan["day"] != day or scan["digest"] != facts.get("templates")
        or (choices is not None and choices != scan["choices"])
        or not 0 <= (datetime.now(UTC) - datetime.fromisoformat(scan["at"])).total_seconds() <= MAX_AGE
    ):
        raise SafetyViolationError("缺少本号本次仓库核对，或读数已使用、已过期。")
    result = analyze(p, scan["choices"], scan["counts"], supply)
    if craft:
        job = result.get("next_craft")
        if not job or target != job["name"] or any(facts.get(k) != v for k, v in job.items()):
            raise SafetyViolationError("合成目标、库存或费用与本号培养计划不一致。")
        db.execute("UPDATE material_scan SET used=1 WHERE owner=?", (owner,))
        return
    choice = result["choice"]
    if (
        not choice or choice["stage"] != target or choice["cost"] != facts.get("cost")
        or (p.material_stages and target not in p.material_stages)
    ):
        raise SafetyViolationError("目标关卡与库存缺口或理智费用不符。")
    db.execute("UPDATE material_scan SET used=1 WHERE owner=?", (owner,))
