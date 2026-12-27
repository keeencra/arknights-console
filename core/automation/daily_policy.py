"""Limits shared by the preview, the live executors and the SQLite write transaction."""

from __future__ import annotations

import json
import sqlite3

from core.automation import (
    base_policy,
    material_policy,
    module_policy,
    operator_policy,
    sanity_policy,
)
from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy

PROTECTED = {"资深干员", "高级资深干员", "支援机械"}
DAILY = {
    "recruit": "自动公招",
    **base_policy.BASE,
    "visit_friends": "访问好友",
    "collect_credit": "收取信用",
    "credit_shop": "信用商店购买",
    "depot_scan": "仓库识别与材料缺口",
    **{k: v for k, v in sanity_policy.COMBAT.items() if k != "sanity_clear"},
    "material_craft": "培养材料自动合成",
    "operator_training": "按目标培养干员",
    "module_training": "按目标培养模组",
    "sanity_clear": sanity_policy.COMBAT["sanity_clear"],
}


def usage(db: sqlite3.Connection | None, owner: str, day: str, now=None) -> dict:
    try:
        return _usage(db, owner, day, now)
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise ValueError("日常账本异常，无法确定剩余额度。") from exc


def _usage(db: sqlite3.Connection | None, owner: str, day: str, now) -> dict:
    state = {
        "combat": sanity_policy.initial(day),
        "base": base_policy.initial(now),
        "hired": [],
        "started": [],
        "visits": 0,
        "limited": False,
        "collected": False,
        "earned": None,
        "slots": [],
        "spent": 0,
        "crafted": 0,
        "craft_lmd": 0,
        "training_steps": 0,
        "training_lmd": 0,
        "module_steps": 0,
        "module_chapters": 0,
        "module_crystals": 0,
        "module_forms": 0,
        "module_pushes": 0,
        "module_stories": 0,
        "module_lmd": 0,
        "module_blocks": 0,
        "module_runs": 0,
        "module_tutorials": 0,
        "module_fixed": 0,
        "module_cross": 0,
        "module_role_unlocks": 0,
        "module_prts_runs": 0,
        "module_support_runs": 0,
        "module_generated_runs": 0,
        "module_complex_runs": 0,
        "module_optimized_runs": 0,
        "module_replacements": 0,
        "module_failures": 0,
        "module_switches": 0,
        "module_stalled": [],
        "manual": 0,
        "last_at": None,
    }
    if db is None:
        return state
    for row in db.execute(
        """SELECT step, facts, evidence, outcome, resolved_at, game_day FROM actions
           WHERE owner=? AND (game_day=? OR (step='annihilation' AND game_day BETWEEN ? AND ?))
           AND outcome IN ('verified','manual_applied')
           AND step IN ('recruit','visit_friends','collect_credit','credit_shop',
                        'annihilation','expiring_medicine','material_farm','sanity_clear','material_craft','operator_training',
                        'base_collect','base_shift','base_drone','base_clue','module_training')
           ORDER BY resolved_at, rowid""",
        (owner, day, state["combat"]["week"], day),
    ):
        step, facts, evidence, outcome, at, action_day = row
        f, e = json.loads(facts), json.loads(evidence)
        if not isinstance(f, dict) or not isinstance(e, dict):
            raise TypeError
        if step in sanity_policy.COMBAT:
            sanity_policy.record(state["combat"], step, f, action_day == day)
        if action_day != day:
            continue
        state["last_at"] = at
        state["manual"] += int(outcome == "manual_applied")
        if step == module_policy.STEP:
            module_policy.record(state, f, e, outcome == "manual_applied")
        elif step == operator_policy.STEP:
            if not number(f["cost"], 0, 10000000):
                raise ValueError
            state["training_steps"] += 1
            state["training_lmd"] += f["cost"]
        elif step == material_policy.CRAFT:
            if not number(f["cost"], 1, 400):
                raise ValueError
            state["crafted"] += 1
            state["craft_lmd"] += f["cost"]
        elif step in base_policy.BASE:
            base_policy.record(state["base"], step, f)
        elif step == "recruit":
            if not number(f["slot"], 1, 4):
                raise ValueError
            state[{"hire": "hired", "start": "started"}[f["kind"]]].append(f["slot"])
        elif step == "visit_friends":
            state["visits"] += 1
            state["limited"] |= e.get("limited") is True
        elif step == "collect_credit":
            state["collected"] = True
            if outcome == "verified":
                state["earned"] = e["after"] - f["before"]
        elif step == "credit_shop":
            if not number(f["slot"], 1, 10) or not number(f["cost"], 1):
                raise ValueError
            state["slots"].append(f["slot"])
            state["spent"] += f["cost"]
    return state


def allowed_items(p: DailyPolicy) -> list[str]:
    return [name for name in p.credit_items if name not in p.credit_excluded]


def targets(p: DailyPolicy, step: str, u: dict) -> list[str]:
    if step == module_policy.STEP:
        return module_policy.targets(p, u)
    if step == operator_policy.STEP:
        left = p.training_limit - u["training_steps"]
        if left <= 0:
            return []
        budget = max(0, p.training_lmd_limit - u["training_lmd"])
        return [f"今日最多再执行 {left} 步，最多再花 {budget} 龙门币",
                "已授权 " + "、".join(operator_policy.LABELS[k] for k in p.training_actions)]
    if step == material_policy.CRAFT:
        if not p.craft_lmd_limit:
            raise ValueError("请为自动合成设置每日龙门币上限。")
        left = p.craft_limit - u["crafted"]
        lmd = p.craft_lmd_limit - u["craft_lmd"]
        if left <= 0 or lmd < 100:
            return []
        return [f"今日最多再加工 {left} 件，最多支付 {lmd} 龙门币", "仅普通养成材料，逐件核对配方与库存"]
    if step == material_policy.SCAN:
        return ["只核对养成材料，不作战", *material_policy.targets(p)]
    if step in sanity_policy.COMBAT:
        return sanity_policy.targets(p, step, u["combat"])
    if step in base_policy.BASE:
        return base_policy.targets(p, step, u["base"])
    if step == "recruit":
        left = p.recruit_limit - len(u["started"])
        if left <= 0 and len(u["hired"]) >= 4:
            return []
        return [
            "聘用已完成候选人",
            f"今日还可开 {max(0, left)} 个槽位，9 小时",
            f"每次 1 张招聘许可，保留 {p.permit_reserve} 张",
            "保护五星及以上组合和支援机械，不刷新、不加急",
        ]
    if step == "visit_friends":
        left = p.visit_limit - u["visits"]
        return [f"今日最多再访 {left} 次，遇上限停止"] if left > 0 and not u["limited"] else []
    if step == "collect_credit":
        return [] if u["collected"] else ["信用交易所今日可收取的信用，仅一次"]
    items = allowed_items(p)
    if not items or not p.credit_limit:
        raise ValueError("请填写信用购买清单和每日额度，排除项优先。")
    left = p.credit_limit - u["spent"]
    if left <= 0 or len(u["slots"]) >= 10:
        return []
    return [
        "按顺序购买 " + "、".join(items),
        f"今日剩余额度 {left} 信用，保留 {p.credit_reserve}",
        f"单件 ≤ {p.max_price} 信用",
        f"至少降价 {p.min_discount}%" if p.min_discount else "允许原价",
        *(["排除 " + "、".join(p.credit_excluded)] if p.credit_excluded else []),
    ]


def number(n: object, minimum: int = 0, maximum: int = 99999) -> bool:
    return type(n) is int and minimum <= n <= maximum


def affordable(
    p: DailyPolicy, u: dict, name: str, slot: int, before: int, cost: int, discount: int
) -> bool:
    return (
        p.credit_shop
        and name in allowed_items(p)
        and number(slot, 1, 10)
        and slot not in u["slots"]
        and number(before)
        and number(cost, 1, p.max_price)
        and number(discount, p.min_discount, 99)
        and cost + u["spent"] <= p.credit_limit
        and before - cost >= p.credit_reserve
    )


def authorize(p: DailyPolicy, u: dict, day: str, step: str, target: str, facts: dict) -> None:
    """Invoked under BEGIN IMMEDIATE. Never trust a remaining quota supplied by an executor."""
    slot, before = facts.get("slot"), facts.get("before")
    ok = False
    if step == module_policy.STEP:
        ok = module_policy.allowed(p, u, target, facts)
    elif step == operator_policy.STEP:
        ok = operator_policy.allowed(p, u, target, facts)
    elif step == material_policy.CRAFT:
        from core.automation.training_supply import allowed
        ok = allowed(p, u, target, facts)
    elif step in sanity_policy.COMBAT:
        ok = sanity_policy.allowed(p, u["combat"], step, target, facts)
    elif step in base_policy.BASE:
        ok = base_policy.allowed(p, u["base"], step, target, facts)
    elif step == "recruit":
        kind = facts.get("kind")
        tags = facts.get("tags")
        ok = (
            number(slot, 1, 4)
            and target == f"公招位 {slot}"
            and (
                (kind == "hire" and slot not in u["hired"] and number(facts.get("permits"), 0, 0))
                or (
                    kind == "start"
                    and slot not in u["started"]
                    and len(u["started"]) < p.recruit_limit
                    and number(before, p.permit_reserve + 1)
                    and number(facts.get("permits"), 1, 1)
                    and facts.get("minutes") == 540
                    and facts.get("rarity") in (3, 4)
                    and isinstance(tags, list)
                    and len(tags) <= 3
                    and all(isinstance(t, str) and t and t not in PROTECTED for t in tags)
                    and len(set(tags)) == len(tags)
                    and bool(tags) == (facts["rarity"] == 4)
                )
            )
        )
    elif step == "visit_friends":
        ok = (
            target == DAILY[step]
            and not u["limited"]
            and u["visits"] < p.visit_limit
            and number(facts.get("visit"), 1, 10)
            and facts["visit"] == u["visits"] + 1
        )
    elif step == "collect_credit":
        ok = target == DAILY[step] and not u["collected"] and number(before)
    elif step == "credit_shop":
        ok = (
            facts.get("currency") == "credit"
            and number(facts.get("quantity"), 1, 1)
            and affordable(p, u, target, slot, before, facts.get("cost"), facts.get("discount"))
        )
    if not ok or not getattr(p, step) or facts.get("game_day") != day:
        raise SafetyViolationError("日常操作未获授权、游戏日已变化或超出本号当日额度。")


def settled(step: str, target: str, facts: dict, e: dict) -> bool:
    if step == module_policy.STEP:
        return module_policy.settled(target, facts, e)
    if step == operator_policy.STEP:
        return operator_policy.settled(target, facts, e)
    if step == material_policy.CRAFT:
        from core.automation.training_supply import settled as crafted
        return crafted(target, facts, e)
    if step in sanity_policy.COMBAT:
        return sanity_policy.settled(step, target, facts, e)
    if step in base_policy.BASE:
        return base_policy.settled(step, target, facts, e)
    if step == "recruit":
        if e.get("slot") != facts["slot"] or e.get("kind") != facts["kind"]:
            return False
        if facts["kind"] == "hire":
            return e.get("empty") is True and e.get("hired") is True
        return (
            e.get("running") is True
            and e.get("minutes") == 540
            and isinstance(facts.get("tags"), list)
            and e.get("tags") == facts["tags"]
        )
    if step == "visit_friends":
        return (
            e.get("visit") == facts["visit"]
            and e.get("arrived") is True
            and type(e.get("limited")) is bool
        )
    if not number(e.get("after")) or e.get("before") != facts["before"]:
        return False
    if step == "collect_credit":
        return e["after"] > facts["before"] and e.get("cleared") is True
    return (
        step == "credit_shop"
        and e.get("item") == target
        and e.get("sold") is True
        and e.get("obtained") is True
        and e["after"] == facts["before"] - facts["cost"]
        and all(e.get(k) == facts[k] for k in ("cost", "currency", "slot", "discount", "quantity"))
    )
