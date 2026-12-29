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
    if (step in ("base_collect", "base_drone")
            and (f.get("multi") is True or kind in ("switch", "restore"))
            and kind != "produce"):
        from core.automation import income_policy

        job = f["income_job"]
        if not (income_policy.valid_job(job) and job["kind"] == kind):
            raise ValueError
        if step == "base_drone" or f["period"] == state["period"]:
            state.setdefault(income_policy.ROOM_KEYS[kind], []).append(income_policy.room_id(job))
        if kind in income_policy.CHANGE:
            return
    if step == "base_clue":
        if kind not in CLUES:
            raise ValueError
        state["clues"].append(kind)
    elif step == "base_drone":
        if not integer(f["cost"], 1, 200):
            raise ValueError
        state["drones"] += f["cost"]
    elif step == "base_collect" and kind == "produce":
        from core.automation.income_policy import valid_job

        job = f["income_job"]
        if not valid_job(job) or job["kind"] != kind:
            raise ValueError
        state["produced"] = state.get("produced", 0) + job["quantity"]
        if f["period"] == state["period"]:
            state.setdefault("production_rooms", []).append(job["station"])
    elif f["period"] == state["period"]:
        if step == "base_collect":
            if kind not in SUPPLY:
                raise ValueError
            if kind not in state["supply"]:
                state["supply"].append(kind)
        else:
            if not ROOM.fullmatch(f["room"]) and not (
                f["room"] in ("训练室", "加工站") and staff_shift(f["room"], f)
            ):
                raise ValueError
            if f["room"] not in state["rooms"]:
                state["rooms"].append(f["room"])
            # A verified rest permits a single additional helper in that exact
            # room. Any intervening shift consumes the exception.
            state.get("workshop_rests", {}).pop(f["room"], None)
            row = f.get("staff")
            if (isinstance(row, dict) and row.get("kind") == "workshop_dorm"
                    and "relay" in row and staff_shift(f["room"], f)):
                state.setdefault("workshop_rests", {})[f["room"]] = sorted(f["plan"])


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


def staff_shift(target, facts):
    """A linked shift covers exactly one selected seat, never an arbitrary room rotation."""
    request = facts.get("staff")
    if not isinstance(request, dict) or request.get("room") != target:
        return False
    kind, name, original = request.get("kind"), request.get("name"), request.get("replace") or ""
    if kind in ("workshop", "workshop_dorm", "workshop_return"):
        from core.automation import workshop_staff

        return workshop_staff.valid_shift(target, facts)
    minimum = request.get("min_morale")
    before, plan, incoming = facts.get("before"), facts.get("plan"), facts.get("incoming")
    if not (crew(before) and crew(plan) and crew([name]) and name not in before
            and type(original) is str and integer(minimum, 0, 24)
            and set(plan) == (set(before) - {original}) | {name}
            and isinstance(incoming, list) and len(incoming) == 1
            and isinstance(incoming[0], dict) and incoming[0].get("name") == name):
        return False
    mood = incoming[0].get("mood")
    if not integer(mood, minimum, 24):
        return False
    if kind == "assistant":
        trainee = request.get("trainee")
        return (target == "训练室" and not original and not before and mood > 0
                and crew([name, trainee]))
    old = facts.get("mood_before")
    if original and not (
        original in before and isinstance(old, dict)
        and type(old.get(original)) in (int, float) and 0 <= old[original] <= 24
    ):
        return False
    if kind == "production":
        from core.automation.production_staff import valid_shift

        return valid_shift(target, facts)
    if kind == "factory":
        return (bool(re.fullmatch(r"制造站[1-9]", target)) and mood >= 10
                and (not original or old[original] < 5 or facts.get("full") is True))
    return (kind == "dorm" and bool(re.fullmatch(r"宿舍[1-9]", target)) and mood < 23
            and (not original or old[original] >= 23))


def allowed(p, u, step, target, f):
    kind = f.get("kind")
    if "income_job" in f or step in ("base_collect", "base_drone") and p.growth_income:
        from core.automation import income_policy

        return income_policy.allowed(p, u, step, target, f)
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
    linked = "staff" in f
    if p.growth_workshop and not linked:
        return False
    if linked and isinstance(f.get("staff"), dict) and f["staff"].get("kind") in (
        "workshop", "workshop_dorm", "workshop_return",
    ):
        from core.automation import workshop_staff

        request = f["staff"]
        if {"helper", "returning", "retiring"} & request.keys() and not workshop_staff.dorms_enabled(p):
            return False
        return (step == "base_shift" and kind == "shift" and workshop_staff.enabled(p)
                and target == f.get("room") and f.get("full") is p.full_rotation
                and (target == "加工站" or request["kind"] == "workshop_return" or target not in u["rooms"]
                     or request.get("helper") is True and u.get("workshop_rests", {}).get(target) == before)
                and staff_shift(target, f))
    restoring = False
    if linked and not (
        p.growth_staff and p.growth_sanity and p.base_shift and staff_shift(target, f)
        and (f["staff"]["kind"] != "factory" or (
            not p.growth_multi and p.growth_factory and target == f"制造站{p.growth_station}"
        ))
        and (f["staff"]["kind"] != "assistant"
             or (p.growth_auto_train and p.operator_training and "mastery" in p.training_actions))
    ):
        return False
    if linked and f["staff"]["kind"] == "production":
        from core.automation.production_staff import authorized

        if not authorized(p, f["staff"]):
            return False
        restoring = f["staff"].get("restoring") is True
    return (
        kind == "shift"
        and (ROOM.fullmatch(target) or linked and target == "训练室")
        and target == f.get("room")
        and (target not in u["rooms"] or restoring)
        and f.get("full") is p.full_rotation
        and crew(before)
        and crew(plan)
        and len(plan) >= len(before)
        and set(plan) != set(before)
    )


def settled(step, target, f, e):
    if e.get("kind") != f["kind"]:
        return False
    if "income_job" in f or f["kind"] == "produce":
        from core.automation import income_policy

        return income_policy.settled(step, target, f, e)
    if step == "base_shift":
        if "staff" in f or target in ("训练室", "加工站"):
            if not staff_shift(target, f) or not isinstance(e.get("staff"), list):
                return False
            staff = e["staff"]
            if (not all(isinstance(person, dict) and integer(person.get("mood"), 0, 24) for person in staff)
                    or not crew([person.get("name") for person in staff])
                    or {person["name"] for person in staff} != set(f["plan"])
                    or (target in ("训练室", "加工站") and e.get("home") is not True)):
                return False
            if target == "加工站" and staff != f["incoming"]:
                return False
            request = f["staff"]
            if request["kind"] == "workshop_dorm" and request.get("helper") is True:
                from core.automation.workshop_staff import DEER

                moods = {person["name"]: person["mood"] for person in staff}
                for name, value in ((DEER, request["deer_mood"]), (request["name"], f["incoming"][0]["mood"])):
                    if not value <= moods[name] <= value + 1:
                        return False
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
