"""Per-character authorizations shared by the daily preview and the action journal."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from core.config import DailyPolicy
from core.planners.monthly_card import BEIJING_TZ

BASE = {
    "base_collect": "基建收菜",
    "base_shift": "基建自动换班",
    "base_drone": "无人机加速",
    "base_clue": "线索交流",
}
CLUES = {
    "self": "收取自产线索",
    "friends": "收取好友线索",
    "insert": "快速放入线索",
    "exchange": "开启线索交流",
}
SUPPLY = {"harvest": "制造站", "orders": "龙门商法"}
ROOM = re.compile(r"控制中枢|会客室|办公室|(?:宿舍|制造站|贸易站|发电站)[1-9]")


def period(now=None) -> str:
    local = (now or datetime.now(UTC)).astimezone(BEIJING_TZ) - timedelta(hours=4)
    return ("04:00", "12:00", "20:00")[local.hour // 8]


def initial(now=None):
    return {"period": period(now), "rooms": [], "supply": [], "drones": 0, "clues": []}


def record(state: dict, step: str, f: dict):
    kind = f["kind"]
    if step == "base_clue":
        if kind not in CLUES:
            raise ValueError
        state["clues"].append(kind)
    elif step == "base_drone":
        if not integer(f["cost"], 1, 200):
            raise ValueError
        state["drones"] += f["cost"]
    elif f["period"] == state["period"]:
        if step == "base_collect":
            if kind not in SUPPLY:
                raise ValueError
            state["supply"].append(kind)
        else:
            if not ROOM.fullmatch(f["room"]):
                raise ValueError
            state["rooms"].append(f["room"])


def targets(p: DailyPolicy, step: str, u: dict) -> list[str]:
    window = f"北京时间 {u['period']} 起的 8 小时班次"
    if step == "base_collect":
        items = []
        if "harvest" not in u["supply"]:
            items.append("收取制造站产物")
        if p.deliver_orders and "orders" not in u["supply"]:
            items.append("交付已核实的龙门商法订单，会消耗赤金")
        return [window, *items] if items else []
    if step == "base_shift":
        return [
            window,
            "全基建轮换" if p.full_rotation else "仅替换心情低于 5 的干员和补空位",
            "按本号档案和实际在岗逐间核对，安排疲劳干员休息",
            f"本班已换 {len(u['rooms'])} 间，每间最多提交一次",
        ]
    if step == "base_drone":
        if not p.drone_limit:
            raise ValueError("请先设置本号每日无人机上限，默认不消耗。")
        if u["drones"]:
            return []
        return [
            p.drone_product,
            f"每天一次，最多 {p.drone_limit} 架，保留 {p.drone_reserve} 架",
            "不改配方，不交付订单",
        ]
    return [label for k, label in CLUES.items() if k not in u["clues"]]


def integer(value, lo=0, hi=999999999):
    return type(value) is int and lo <= value <= hi


def crew(names):
    return (
        isinstance(names, list)
        and len(names) <= 5
        and all(isinstance(n, str) and n for n in names)
        and len(names) == len(set(names))
    )


def allowed(p, u, step, target, f):
    kind = f.get("kind")
    if step == "base_clue":
        return (
            kind in CLUES
            and target == CLUES[kind]
            and kind not in u["clues"]
            and (
                (kind in ("self", "friends") and f.get("new") is True)
                or (kind == "insert" and integer(f.get("placed"), 0, 6))
                or (kind == "exchange" and f.get("placed") == 7)
            )
        )
    if step == "base_drone":
        cost, before = f.get("cost"), f.get("before")
        return (
            kind == "accelerate"
            and target == p.drone_product
            and not u["drones"]
            and integer(before, 1, 200)
            and integer(cost, 1, p.drone_limit)
            and before - cost >= p.drone_reserve
        )
    if f.get("period") != u["period"]:
        return False
    if step == "base_collect":
        return (
            kind in SUPPLY
            and target == SUPPLY[kind]
            and kind not in u["supply"]
            and integer(f.get("money"))
            and integer(f.get("count"), 1, 9)
            and (kind == "harvest" or (p.deliver_orders and f.get("trade_checked") is True))
        )
    before, plan = f.get("before"), f.get("plan")
    return (
        kind == "shift"
        and ROOM.fullmatch(target)
        and target == f.get("room")
        and target not in u["rooms"]
        and f.get("full") is p.full_rotation
        and crew(before)
        and crew(plan)
        and len(plan) >= len(before)
        and set(plan) != set(before)
    )


def settled(step, target, f, e):
    if e.get("kind") != f["kind"]:
        return False
    if step == "base_shift":
        return (
            e.get("room") == target and crew(e.get("after")) and set(e["after"]) == set(f["plan"])
        )
    if step == "base_collect":
        if (
            e.get("money") != f["money"]
            or e.get("count") != f["count"]
            or not integer(e.get("after"))
        ):
            return False
        if f["kind"] == "orders":
            return e["after"] > f["money"] and e.get("income") == e["after"] - f["money"]
        return e["after"] == f["money"] and bool(e.get("notices"))
    if step == "base_drone":
        return (
            e.get("product") == target
            and e.get("cost") == f["cost"]
            and e.get("before") == f["before"]
            and integer(e.get("after"), 0, 200)
            and e["after"] == f["before"] - f["cost"]
            and e.get("confirmed") is True
        )
    if f["kind"] == "exchange":
        return e.get("active") is True and e.get("placed") == 7
    if f["kind"] == "insert":
        return integer(e.get("placed"), f["placed"] + 1, 7)
    return e.get("cleared") is True and e.get("received") is True
