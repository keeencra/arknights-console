"""Rebuild a static local preview using only the linked role's observed facilities."""

from collections import Counter, defaultdict
from math import ceil

from core.planners.riic_review import ROOMS, _minutes, rank, review, skills

KINDS = {
    ROOMS[k][0]: k
    for k in (
        "control",
        "trading",
        "manufacture",
        "power",
        "meeting",
        "hire",
        "dormitory",
        "training",
    )
}
WORK = ("control", "trading", "manufacture", "power", "meeting", "hire")
FORMULAS = {
    "赤金": "Pure Gold",
    "龙门币": "LMD",
    **{p + "作战记录": "Battle Record" for p in ("基础", "初级", "中级", "高级")},
}


def _layout(snapshot):
    groups = defaultdict(list)
    mood, protected, slots = {}, set(), set()
    if not isinstance(snapshot.get("tired"), list):
        raise ValueError("森空岛未返回疲劳名单，请先刷新本号。")  # noqa: TRY004
    for r in snapshot["rooms"]:
        kind = KINDS.get(r["kind"])
        slot, level = r["slot"], r["level"]
        if (
            not kind
            or not slot
            or slot in slots
            or type(level) is not int
            or not 1 <= level <= (5 if kind in ("control", "dormitory") else 3)
            or not isinstance(r["staff"], list)
        ):
            raise ValueError("房间位置、等级或在岗名单不完整，请更新森空岛数据。")
        slots.add(slot)
        for op in r["staff"]:
            name, value = op["name"], op["mood"]
            if not name or name in mood:
                raise ValueError("存在重复或未知的在岗人员，请刷新本号。")
            mood[name] = value
            if kind == "training" or value is None:
                protected.add(name)
        if kind == "training":
            continue
        cap = level if kind in ("control", "trading", "manufacture") else ROOMS[kind][1]
        if len(r["staff"]) > cap:
            raise ValueError("在岗人数与房间等级不符，请核对工位。")
        product = FORMULAS.get(r["product"], "")
        # Only a role-scoped multi-station projection may admit a chip line.
        # A regular RIIC schedule still rejects nonstandard recipes.
        chip = (
            kind == "manufacture"
            and slot in snapshot.get("_chip_slots", {})
            and snapshot["_chip_slots"][slot] == r["product"]
        )
        if chip:
            product = "F_ASC"
        if (kind == "trading" and product != "LMD") or (
            kind == "manufacture" and not chip and product not in ("Pure Gold", "Battle Record")
        ):
            raise ValueError(f"{r['kind']} {slot} 配方未知或暂不支持，未改动原排班。")
        groups[kind].append(
            {
                "slot": slot,
                "level": level,
                "limit": cap,
                "product": product,
                "staff": [o["name"] for o in r["staff"]],
            }
        )
    if (
        len(groups["control"]) != 1
        or any(not groups[k] for k in ("trading", "manufacture", "power"))
        or any(len(g) > 12 for g in groups.values())
    ):
        raise ValueError("缺少完整的控制中枢、贸易站、制造站或发电站。")
    # Left-side rooms are numbered by floor (top first), then left to right.
    # Skland's array order may change between reads of the same base.
    for k in ("manufacture", "trading", "power"):
        group = groups[k]
        indices = [r["slot"].removeprefix("slot_") for r in group]
        if all(n.isascii() and n.isdigit() and len(n) <= 2 for n in indices):

            def position(room):
                floor, col = divmod(int(room["slot"].removeprefix("slot_")), 10)
                return -floor, col

            group.sort(key=position)
    return groups, mood, protected


def _match(shift, groups):
    """Match production by recipe, not the order in which Skland returned rooms."""
    rows, removed = {}, []
    for kind in (*WORK, "dormitory"):
        old = [r for r in shift["rooms"] if r["kind"] == kind]
        for i, room in enumerate(groups[kind]):
            match = next((r for r in old if r["product"] == room["product"]), None)
            if match is not None:
                old.remove(match)
            rows[kind, i] = match["operators"] if match else []
        removed.extend(r["name"] for r in old)
    removed.extend(r["name"] for r in shift["rooms"] if r["kind"] not in (*WORK, "dormitory"))
    return rows, removed


def adjust_riic(original: dict, box: dict, snapshot: dict, minute: int) -> dict:
    """Rotate from the current shift, without assuming mood regeneration or known idle AP."""
    source = original["review"]
    shifts = source["shifts"]
    if source["minutes"] != 1440 or source["overlap"] or len(shifts) < 2:
        raise ValueError("自动调整需要至少两个班次，全天覆盖且没有重叠。")
    if any(len(s["period"]) != 1 for s in shifts):
        raise ValueError("自动调整仅支持每班一个连续时段。")
    groups, mood, protected = _layout(snapshot)
    roster = skills(box)
    matched = {
        c["name"]
        for c in snapshot["chars"]
        if c["name"] in roster
        and (c["id"], c["elite"], c["level"])
        == (box[c["name"]].get("char_id"), box[c["name"]]["elite"], box[c["name"]]["level"])
    }
    if not matched:
        raise ValueError("森空岛与本号干员明细没有一致的编号和练度，请先同步。")
    active = next(
        i
        for i, s in enumerate(shifts)
        if (minute - _minutes(s["period"][0][0])) % 1440 < s["minutes"]
    )
    order = sorted(
        range(len(shifts)),
        key=lambda i: (i != active, (_minutes(shifts[i]["period"][0][0]) - minute) % 1440),
    )
    tired = set(snapshot["tired"])
    pool = matched - protected - tired
    spent, attendance = Counter(), Counter()
    limits = {k: [r["limit"] for r in g] for k, g in groups.items() if g}
    plans = [None] * len(shifts)
    checks = [None] * len(shifts)
    removed, gaps = set(), []
    ranks = {}
    # A rest slot covers one shift. It is not evidence of restored mood.
    rested = set()
    for i in order:
        shift = shifts[i]
        hours = ceil(shift["minutes"] / 60)
        # Conservative whole shift even mid-shift. No forecast credit for a future dorm stay.
        available = {
            n
            for n in pool
            if attendance[n] < len(shifts) - 1
            and spent[n] + hours <= 16
            and (n not in mood or mood[n] >= spent[n] + hours + 1)
        }
        preferred, dropped = _match(shift, groups)
        removed.update(dropped)
        rooms = {
            k: [
                {
                    "operators": [],
                    "autofill": False,
                    **({"product": r["product"]} if r["product"] else {}),
                }
                for r in g
            ]
            for k, g in groups.items()
            if g
        }
        jobs = [(k, j, r) for k in WORK for j, r in enumerate(groups[k])]
        used, changes = set(), []
        # Reserve all valid choices before replacing anyone, so an early vacancy cannot
        # take a later room's specialist or silently duplicate them.
        for kind, j, room in jobs:
            selected = rooms[kind][j]["operators"]
            for n in preferred[kind, j]:
                if n in available and n not in used and len(selected) < room["limit"]:
                    selected.append(n)
                    used.add(n)
        for kind, j, room in jobs:
            selected = rooms[kind][j]["operators"]
            key = kind, room["product"]
            if key not in ranks:
                ranks[key] = rank({n: roster[n] for n in pool}, *key, [], box)
            candidates = [n for n in ranks[key] if n in available and n not in used]

            def priority(n, kind=kind, room=room):
                trained = any(s["room"] == kind and s["status"] == "生效" for s in roster[n])
                return not trained, n not in mood, n not in room["staff"], attendance[n]

            selected.extend(sorted(candidates, key=priority)[: room["limit"] - len(selected)])
            used.update(selected)
            if len(selected) < room["limit"]:
                gaps.append(f"第 {i + 1} 班 · {room['slot']} 人手不足，请人工核对。")
        attendance.update(used)
        spent.update(dict.fromkeys(used, hours))
        low = {n for n, v in mood.items() if v is not None and v - spent[n] < hours + 1}
        rested.difference_update(used)
        eligible = matched - protected - used
        rest = sorted(
            (tired | low) & eligible,
            key=lambda n: (n in rested, n not in tired, mood.get(n, 0), n),
        )
        required = set(rest) - rested
        resting = set()
        for j, room in enumerate(groups["dormitory"]):
            selected = rooms["dormitory"][j]["operators"]
            for n in [*rest, *preferred["dormitory", j], *room["staff"]]:
                if len(selected) == room["limit"]:
                    break
                if n in eligible and n not in resting:
                    selected.append(n)
                    resting.add(n)
        missing = required - resting
        if missing:
            gaps.append(f"第 {i + 1} 班 · 宿舍床位不足，{len(missing)} 人待安排休息。")
        rested.update(resting)
        for (kind, j), prior in preferred.items():
            after = rooms[kind][j]["operators"]
            if after != prior:
                changes.append({"slot": groups[kind][j]["slot"], "before": prior, "after": after})
        checks[i] = {
            "changes": changes,
            "unknown": sorted(used - mood.keys()),
            "resting": sorted(resting & set(rest)),
            "unplaced": sorted(missing),
        }
        plans[i] = {
            "name": shift["name"],
            "period": shift["period"],
            "rooms": rooms,
            "drones": {"enable": False},
        }
    doc = {"title": "森空岛调整 · " + original["title"][:80], "plans": plans}
    developing = any(r["level"] < 3 for k in ("manufacture", "trading") for r in groups[k])
    report = review(
        doc,
        box,
        roster,
        developing=developing or source["developing"],
        limits=limits,
        active_mood=(active, mood),
    )
    report["issues"].extend(gaps)
    report["daily"] = None
    for shift in report["shifts"]:
        for room in shift["rooms"]:
            kind, idx = room["kind"], int(room["name"].split()[-1]) - 1
            actual = groups[kind][idx]
            room.update(slot=actual["slot"], level=actual["level"], limit=actual["limit"])
    if "duration_start" in source:
        report["notes"].append(f"原文件只有时长，首班按 {source['duration_start']} 试排。")
    return {
        **original,
        "review": report,
        "recommended_tasks": [],
        "schedule": doc,
        "adjustment": {
            "at": snapshot.get("field_at", snapshot["ts"]),
            "field": bool(snapshot.get("field_at")),
            "production_at": snapshot.get("field_at") or snapshot.get("riic_ts"),
            "active": active,
            "checks": checks,
            "excluded": sorted(removed),
            "tired": sorted(tired),
            "protected": sorted(protected),
            "moods": mood,
        },
    }
