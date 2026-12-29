"""Allocate reversible one-seat changes in the order selected by the production budget."""

import re
from math import ceil

from core.planners import staff_skills
from core.planners.staff_budget import Rota, _assignment
from core.services.items import ITEMS

TRADE = "龙门商法"
CHIPS = {name for name, group, _ in ITEMS.values() if group == "chip" and name.endswith("双芯片")}
PRODUCTS = {
    "赤金": "F_GOLD",
    **{x + "作战记录": "F_EXP" for x in ("基础", "初级", "中级", "高级")},
    **dict.fromkeys((*CHIPS, "F_ASC"), "F_ASC"),
}


def station_enabled(p, room):
    if not (
        getattr(p, "growth_multi", False)
        and p.growth_income
        and isinstance(room, str)
        and re.fullmatch(r"(?:制造站|贸易站)[1-9]", room)
    ):
        return False
    station = int(room[-1])
    if room.startswith("贸易站"):
        return p.deliver_orders and station in p.growth_trades
    return station in p.growth_factories


def selected(p, room, product):
    if not station_enabled(p, room) or not isinstance(product, str):
        return False
    if room.startswith("贸易站"):
        return product == TRADE
    return product in PRODUCTS and (PRODUCTS[product] != "F_ASC" or p.growth_factory)


def _bonus(op, product):
    if product != TRADE:
        return staff_skills.factory(op, PRODUCTS[product])
    skills = [
        s
        for s in staff_skills._enabled(op, "trading")
        if s["fixed"] > 0 and (not s["products"] or "O_GOLD" in s["products"])
    ]
    return sum(s["fixed"] for s in skills), "、".join(s["name"] for s in skills)


def _crew(data, room):
    names = data.get("rooms", {}).get(room, {}).get("staff")
    people = data.get("people", {})
    if not names or len(names) != len(set(names)):
        return []
    for n in names:
        op = people.get(n, {})
        mood = op.get("mood")
        if op.get("room") != room or type(mood) not in (float, int) or not 0 <= mood <= 24:
            return []
    return names


def efficiency(p, supply, room, product):
    """Fixed, active on-duty bonuses only. Do not add these to observed efficiency."""
    if not selected(p, room, product):
        return None
    data = supply.get("staff") or {}
    names = _crew(data, room)
    if not names or all(data["people"][n]["tired"] or not data["people"][n]["mood"] for n in names):
        return None
    return sum(_bonus(data["people"][n], product)[0] for n in names)


def request(room, product, before, name, replace, *, restoring=False, minimum=10):
    after = sorted((set(before) - {replace}) | {name})
    return {
        "kind": "production",
        "room": room,
        "product": product,
        "before": sorted(before),
        "after": after,
        "restoring": restoring,
        "name": name,
        "replace": replace,
        "min_morale": minimum,
    }


def _bed(rota, tired, incoming):
    # Use a confirmed vacancy or the incoming worker's own bed. A temporary
    # assignment must not displace a third operator.
    if rota.p.growth_dorms:
        return rota._bed(tired, incoming)
    for label, row in sorted(rota.rooms.items()):
        if (
            label.startswith("宿舍")
            and label not in rota.changed
            and len(set(row["staff"]) - {incoming}) < row["limit"]
        ):
            return _assignment("dorm", label, tired)
    return None


def _duration(supply, job):
    seconds = job.get("seconds")
    if type(seconds) is int and seconds > 0:
        return seconds
    # A timer/efficiency for another recipe cannot decide how long to reserve the worker.
    for line in (supply.get("income") or {}).get("rooms", ()):
        if (line["room"], line["product"]) != (job["room"], job["product"]):
            continue
        if job.get("kind") == "produce":
            from core.planners.income_budget import duration

            cycle, count = duration(line), job.get("quantity")
            if type(cycle) is int and cycle > 0 and type(count) is int and count > 0:
                return count * cycle
        elif job.get("kind") in ("accelerate", "check"):
            left = line.get("remaining")
            if type(left) is int and left > 0:
                return left
    return None


def _pick(rota, item, remaining):
    p = rota.p
    room, product = item["room"], item["product"]
    crew = item["staff"]
    scores = {n: _bonus(rota.people[n], product)[0] for n in crew}
    replaceable = set(crew) - rota.reserved
    if not replaceable:
        return []
    seconds = item["seconds"]
    minimum = max(10, min(24, ceil(seconds / 3600))) if seconds else 10
    threshold = minimum if p.full_rotation else 5
    old = min(replaceable, key=lambda n: (rota.mood[n] >= threshold, scores[n], rota.mood[n], n))
    tired = rota.mood[old] < threshold
    if not tired and not p.full_rotation:
        return []
    options = []
    for name, op in rota._pool():
        mood = op["mood"]
        if name == rota.preferred or op.get("duty") or (mood is not None and mood < minimum):
            continue
        rate, label = _bonus(op, product)
        if (not tired and rate <= scores[old]) or (rota.mood[old] >= 10 and rate < scores[old]):
            continue
        bed = _bed(rota, old, name) if rota.mood[old] < 10 else None
        if rota.mood[old] < 10 and not bed:
            continue
        # Preserve a specialist for a later line when equally effective here.
        opportunity = max((_bonus(op, other)[0] for other in remaining), default=0)
        score = (mood is not None, rate, -opportunity, mood or 0, name)
        options.append((score, label, bed))
    if not options:
        return []
    (_, rate, _, _, name), skill, bed = max(options)
    move = request(room, product, crew, name, old, minimum=minimum)
    rota.reserved.update((name, old))
    if bed:
        rota.changed.add(bed["room"])
    detail = f"{name} 接替 {old}，需心情 ≥ {minimum}"
    if skill:
        detail += f"，{skill} +{rate}%"
    if bed:
        detail += f"，{old} 转入{bed['room']}休息"
    item.update(assignment=move, detail=detail, next_bonus=item["bonus"] + rate - scores[old])
    return [move, bed] if bed else [move]


def plan(p, supply, jobs, changed=(), originals=None):
    """Reserve each operator once. Only existing seats can later be restored exactly."""
    data = supply.get("staff") or {}
    notes, requests, rooms = [], [], []
    result = {"at": data.get("at"), "rooms": rooms, "requests": requests, "notes": notes}
    if not getattr(p, "growth_multi", False) or not p.growth_income:
        return result
    if not data:
        notes.append("岗位或心情待复扫，暂不换班。")
        return result
    originals = {
        r: v
        for r, v in (originals or data.get("originals", {})).items()
        if "before" in v and "after" in v
    }
    rota = Rota(p, supply, changed)
    for original in originals.values():
        for team in ("before", "after"):
            rota.reserved.update(original[team])
    wanted = {}
    for job in jobs:
        room, product = job.get("room"), job.get("product")
        if selected(p, room, product) and (
            job.get("station") is None
            or type(job["station"]) is int
            and job["station"] == int(room[-1])
        ):
            wanted.setdefault(room, job)
    for room, job in wanted.items():
        product = job["product"]
        crew = _crew(data, room)
        if not crew:
            notes.append(f"{room} 原班组为空或心情待核实，保留原岗位。")
            continue
        skills = [_bonus(rota.people[n], product) for n in crew]
        item = {
            "room": room,
            "station": int(room[-1]),
            "product": product,
            "staff": list(crew),
            "morale": {n: rota.mood[n] for n in crew},
            "bonus": sum(k for k, _ in skills),
            "skills": [label for _, label in skills if label],
            "assignment": None,
            "seconds": _duration(supply, job),
            "detail": "沿用在岗班组",
        }
        rooms.append(item)
        if not p.growth_staff or room in rota.changed or room in originals:
            continue
        remaining = {
            j["product"]
            for label, j in wanted.items()
            if label != room and label not in rota.changed and label not in originals
        }
        assignments = _pick(rota, item, remaining)
        if assignments:
            requests.extend(assignments)
        elif min(item["morale"].values()) < 5:
            notes.append(f"{room} 心情偏低，没有可核实的替班人选或空床。")
        rota.changed.add(room)
    return result
