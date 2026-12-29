"""Daily sanity spending and weekly delegation limits, keyed by the ledger's game date."""

from __future__ import annotations

import re
from datetime import date, timedelta

from core.automation import material_policy
from core.config import DailyPolicy
from core.services.periods import weekly_ratio

COMBAT = {
    "annihilation": "每周剿灭",
    "expiring_medicine": "使用临期理智药",
    "material_farm": "指定关卡刷材料",
    "sanity_clear": "自动清理智",
}
STAGES = {"material_farm": "material_stage", "sanity_clear": "sanity_stage"}
GROWTH_MEDICINE = "培养缺理智时用药"


def initial(day: str) -> dict:
    d = date.fromisoformat(day)
    return {
        "week": (d - timedelta(days=d.weekday())).isoformat(),
        **dict.fromkeys(COMBAT, 0),
        "spent": 0,
        "restored": 0,
    }


def _int(n, low, high):
    return type(n) is int and low <= n <= high


def record(u: dict, step: str, f: dict, today: bool) -> None:
    u[step] += 1
    if step == "expiring_medicine":
        if not _int(f["gain"], 1, 999):
            raise ValueError
        u["restored"] += f["gain"]
    elif today:
        if not _int(f["cost"], 1, 99):
            raise ValueError
        u["spent"] += f["cost"]


def remaining(p: DailyPolicy, step: str, u: dict) -> int:
    limit = {
        "annihilation": p.annihilation_limit,
        "expiring_medicine": p.growth_medicine_limit if p.growth_sanity else 1,
        "material_farm": p.material_runs,
        "sanity_clear": p.sanity_runs,
    }[step]
    return max(0, limit - u[step])


def targets(p: DailyPolicy, step: str, u: dict) -> list[str]:
    left = remaining(p, step, u)
    if step == "expiring_medicine" and p.growth_sanity:
        if not p.expiring_medicine:
            return ["未授权培养用药，缺理智时只等自然恢复，禁止碎石"]
        extra = "临期用完可使用其他有明确期限的药" if p.growth_medicine_fallback else "仅允许临期药"
        return [
            f"下一场理智不足才用药，优先剩余 ≤ {p.expiry_hours} 小时的药剂，{extra}",
            f"今日还可用 {left} / {p.growth_medicine_limit} 瓶，每次一瓶，核实恢复量后重算，不溢出、不碎石",
        ]
    if not left:
        return []
    if step == "expiring_medicine":
        return [
            f"今日最多 1 瓶，剩余有效期不超过 {p.expiry_hours} 小时",
            "仅核实单瓶预选且恢复后不溢出时使用，禁止源石",
        ]
    if step == "annihilation":
        return [
            f"本周最多再委托 {left} 次，合成玉达上限即停",
            "终端推荐关卡，每次 1 张全权委托卡",
            f"每次最多 25 理智，保留 {p.sanity_reserve}",
        ]
    if step == material_policy.FARM and p.by_demand():
        return [
            "按需刷材料，每场重新核对仓库",
            *material_policy.targets(p),
            f"今日最多再刷 {left} 场，每场 ≤ {p.sanity_cost_limit} 理智，保留 {p.sanity_reserve}",
        ]
    stage = getattr(p, STAGES[step])
    if not stage:
        raise ValueError(f"请为「{COMBAT[step]}」指定完整关卡编号。")
    return [
        stage,
        f"今日最多再代理 {left} 次，逐次核对三星结算",
        f"每次最多 {p.sanity_cost_limit} 理智，保留 {p.sanity_reserve}",
        "按场次执行，不推算材料掉落" if step == "material_farm" else "剩余理智不足一场即停",
    ]


def affordable(p: DailyPolicy, step: str, before: int, cost: int) -> bool:
    return (
        _int(before, 0, 999)
        and _int(cost, 1, 25 if step == "annihilation" else p.sanity_cost_limit)
        and before - cost >= p.sanity_reserve
    )


def allowed(p: DailyPolicy, u: dict, step: str, target: str, f: dict) -> bool:
    if not remaining(p, step, u) or not _int(f.get("quantity"), 1, 1):
        return False
    common = {"templates", "game_day", "quantity", "before", "method"}
    detail = {
        "expiring_medicine": {"minutes_left", "stock", "capacity", "gain"},
        "annihilation": {"cards", "cost", "weekly", "cap"},
    }.get(step, {"cost", "difficulty"})
    demand = step == material_policy.FARM and p.by_demand()
    linked = step == "expiring_medicine" and p.growth_sanity
    if linked:
        detail.update(("need", "origin"))
    if demand:
        detail.add("scan")
        if p.growth_activity:
            detail.add("activity_id")
    if f.keys() - common - detail:
        return False
    before = f.get("before")
    if step == "expiring_medicine":
        minutes = 14_400_000 if linked and p.growth_medicine_fallback else p.expiry_hours * 60
        return (
            target == (GROWTH_MEDICINE if linked else COMBAT[step])
            and f.get("method") == "medicine"
            and _int(f.get("minutes_left"), 1, minutes)
            and _int(f.get("stock"), 1, 9999)
            and _int(f.get("capacity"), 1, 999)
            and _int(before, 0, 999)
            and _int(f.get("gain"), 1, f["capacity"] - before)
            and (not linked or valid_need(p, f))
        )
    if not affordable(p, step, before, f.get("cost")):
        return False
    if step == "annihilation":
        n, cap = f.get("weekly"), f.get("cap")
        return (
            target == COMBAT[step]
            and f.get("method") == "delegate"
            and _int(f.get("cards"), 1, 1)
            and _int(cap, 1200, 1800)
            and _int(n, 0, cap - 1)
            and weekly_ratio(f"{n}/{cap}", entire=True) == (n, cap)
        )
    if demand:
        from core.automation import activity_policy

        if (
            not isinstance(f.get("scan"), str) or not re.fullmatch(r"[0-9a-f]{32}", f["scan"])
            or not (activity_policy.stage_id(p, target, f["activity_id"]) if "activity_id" in f
                    else material_policy.allowed_stage(p, target))
        ):
            return False
    elif not target or target != getattr(p, STAGES[step]):
        return False
    return (
        f.get("method") == "auto_deploy"
        and f.get("difficulty") == "normal"
    )


def valid_need(p, f):
    need, origin = f.get("need"), f.get("origin")
    return (
        isinstance(need, dict) and need.keys() == {"stage", "source", "cost", "reserve", "gap"}
        and isinstance(origin, dict) and isinstance(origin.get("scan"), str)
        and re.fullmatch(r"[0-9a-f]{32}", origin["scan"]) is not None
        and need["source"] in ("material_farm", "red", "event", "module_mission", "module_prerequisite")
        and isinstance(need["stage"], str) and bool(need["stage"])
        and _int(need["cost"], 1, p.sanity_cost_limit)
        and _int(need["reserve"], p.sanity_reserve, p.sanity_reserve)
        and _int(need["gap"], 1, f["capacity"] - f["before"])
        and need["gap"] == need["cost"] + p.sanity_reserve - f["before"]
    )


def settled(step: str, target: str, f: dict, e: dict) -> bool:
    after = e.get("after")
    if not _int(after, 0, 999) or not _int(e.get("quantity"), 1, 1):
        return False
    if step == "expiring_medicine":
        return e.get("closed") is True and after == f["before"] + f["gain"]
    if after != f["before"] - f["cost"]:
        return False
    if step == "annihilation":
        return (
            e.get("delegated") is True
            and e.get("cap") == f["cap"]
            and _int(e.get("weekly"), f["weekly"] + 1, f["cap"])
        )
    return e.get("stage") == target and e.get("stars") == 3 and e.get("difficulty") == "normal"
