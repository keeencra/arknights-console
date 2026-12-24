"""Offline staffing, unlocked skills and time-weighted production checks."""

from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

from core.planners.training import catalog

ROOMS = {
    "control": ("控制中枢", 5),
    "trading": ("贸易站", 3),
    "manufacture": ("制造站", 3),
    "power": ("发电站", 1),
    "meeting": ("会客室", 2),
    "hire": ("办公室", 1),
    "dormitory": ("宿舍", 5),
    "training": ("训练室", 2),
    "processing": ("加工站", 1),
    "recycle": ("回收站", 1),
    "workshop": ("加工站", 1),
}
PRODUCTS = {"Pure Gold": ("赤金", 20), "Battle Record": ("经验", 8000), "LMD": ("龙门币", 10265)}
# This is one developing base preset. A facility count alone never implies a station level.
DEVELOPING = {"control": (3,), "trading": (1,), "manufacture": (2, 1, 1)}
WANG = "control_prod_tra_spd[000]"
_FIXED = {
    "manu_prod_spd",
    "manu_prod_spd&limit",
    "manu_prod_spd&limit&cost",
    "manu_formula_spd",
    "manu_formula_spd&limit&cost",
    "manu_formula_spd&cost",
    "trade_ord_spd",
    "trade_ord_spd&limit",
    "trade_ord_spd&cost",
    "power_rec_spd",
}
_POWER = {
    "manu_prod_spd&power[000]": 5,
    "manu_prod_spd&power[010]": 10,
    "manu_prod_spd&power[020]": 15,
}


def skills(box: dict) -> dict:
    db = catalog()
    names = {v["name"]: k for k, v in db["operators"].items()}
    result = {}
    for name, op in box.items():
        char = op.get("char_id") or names.get(name)
        if not isinstance(char, str) or char != names.get(name):
            continue
        spec = db["operators"][char]
        elite, level = op.get("elite", 0), op.get("level", 0)
        if not 0 <= elite < len(spec["caps"]) or not 1 <= level <= spec["caps"][elite]:
            continue
        entries = []
        for slot in spec["slots"]:
            available = [bid for e, lv, bid in slot if (e, lv) <= (elite, level)]
            for e, lv, bid in slot:
                label, room, efficiency, targets = db["buffs"][bid]
                kind = bid.split("[")[0]
                enabled = bid in available
                entries.append(
                    {
                        "id": bid,
                        "name": label,
                        "room": room,
                        "elite": e,
                        "level": lv,
                        "status": ("生效" if bid == available[-1] else "已替换")
                        if enabled
                        else "未解锁",
                        "fixed": efficiency if kind in _FIXED else 0,
                        "products": targets,
                    }
                )
        result[name] = entries
    return result


def bonus(buff: dict, product: str) -> int:
    if product in ("Pure Gold", "Battle Record"):
        target = "F_GOLD" if product == "Pure Gold" else "F_EXP"
        if buff["products"] and target not in buff["products"]:
            return 0
    return buff["fixed"]


def capacity(kind: str, index: int, *, developing: bool) -> int:
    if developing and kind in DEVELOPING:
        return DEVELOPING[kind][index]
    return ROOMS[kind][1]


def control_target(buff_id: str, counts: tuple[int, int, int] | None) -> str | None:
    if buff_id == WANG and counts is not None:
        trading, manufacture, power = counts
        return "trading" if trading + power >= manufacture else "manufacture"
    if buff_id.startswith("control_tra_spd["):
        return "trading"
    if buff_id.startswith("control_prod_spd["):
        return "manufacture"
    return None


def rank(roster: dict, facility: str, product: str, pool: list, box: dict) -> list[str]:
    fallback = {
        name: score
        for name, elite, score in pool
        if name in box and box[name].get("elite", 0) >= elite
    }

    def score(name):
        matches = [
            s for s in roster.get(name, []) if s["room"] == facility and s["status"] == "生效"
        ]
        fixed = sum(bonus(s, product) for s in matches)
        if facility == "control":
            fixed += sum(
                s["id"] == WANG or s["id"].startswith(("control_tra_spd[", "control_prod_spd["))
                for s in matches
            )
        return (-fixed, not matches, -fallback.get(name, 0), name)

    return sorted(roster, key=score)


def _minutes(raw: str) -> int:
    if not isinstance(raw, str) or len(raw) != 5:
        raise ValueError("班表时间须使用 HH:MM。")
    if raw == "24:00":
        return 1440
    try:
        value = datetime.strptime(raw, "%H:%M")
    except ValueError as exc:
        raise ValueError("班表时间无效。") from exc
    return value.hour * 60 + value.minute


def _staff(value) -> list[str]:
    if (
        not isinstance(value, list)
        or len(value) > 64
        or not all(isinstance(s, str) and 0 < len(s.strip()) <= 80 for s in value)
    ):
        raise ValueError("排班中的干员名单无效。")
    return [name.strip() for name in value]


def review(
    doc: dict,
    box: dict,
    roster: dict | None = None,
    *,
    developing: bool = False,
    limits: dict[str, list[int]] | None = None,
    active_mood: tuple[int, dict] | None = None,
) -> dict[str, Any]:
    plans = doc.get("plans")
    if not isinstance(plans, list) or not 1 <= len(plans) <= 12:
        raise ValueError("需要 1 至 12 个班次。")
    if roster is None:
        roster = skills(box)
    coverage = [0] * 1440
    blockers, notes, shifts = [], [], []
    reference = None
    if doc.get("groups"):
        blockers.append("方案包含动态编组")
    totals = Counter()
    variable = False
    attendance = Counter()
    partners = defaultdict(set)
    for i, plan in enumerate(plans, 1):
        if not isinstance(plan, dict) or not isinstance(plan.get("rooms", {}), dict):
            # Treat malformed documents as user-input validation errors throughout.
            raise ValueError("请检查班次及房间格式。")  # noqa: TRY004
        periods = plan.get("period", [])
        if plan.get("groups"):
            blockers.append(f"第 {i} 班包含动态编组")
        if not isinstance(periods, list) or len(periods) > 24:
            raise ValueError("班次时段格式异常。")
        minutes = 0
        for segment in periods:
            if not isinstance(segment, list) or len(segment) != 2:
                raise ValueError("每个时段需要开始和结束时间。")
            start, end = map(_minutes, segment)
            if start >= 1440 or start == end:
                raise ValueError("无效的班次起止时间。")
            duration = end - start if end > start else 1440 + end - start
            for minute in range(start, start + duration):
                coverage[minute % 1440] += 1
            minutes += duration
        if not periods:
            blockers.append(f"第 {i} 班缺少时段")
        facilities = plan.get("rooms", {})
        rooms, used, lines = [], set(), []
        for kind, group in facilities.items():
            if kind not in ROOMS:
                blockers.append(f"第 {i} 班包含未支持的设施")
                continue
            if not isinstance(group, list) or len(group) > 12:
                raise ValueError("房间列表格式异常。")
            title = ROOMS[kind][0]
            for index, room in enumerate(group, 1):
                limit = (
                    limits[kind][index - 1]
                    if limits is not None
                    else capacity(kind, index - 1, developing=developing)
                )
                if not isinstance(room, dict):
                    raise ValueError("房间配置格式异常。")  # noqa: TRY004
                label = f"{title} {index}"
                prefix = f"第 {i} 班 · {label}"
                names = _staff(room.get("operators", []))
                candidates = _staff(room.get("candidates", []))
                if len(names) > limit:
                    blockers.append(f"{prefix} 超过人数上限")
                if candidates or any(
                    room.get(k)
                    for k in (
                        "autofill",
                        "operatorsA",
                        "operatorsB",
                        "autoFill",
                        "group",
                        "groups",
                        "useGroups",
                        "skip",
                        "use_groups",
                    )
                ):
                    blockers.append(f"{prefix} 有候补、编组或动态选人")
                for name in names + candidates:
                    if name not in box:
                        blockers.append(f"{prefix} 未在本号确认 {name}")
                for name in names:
                    if name in used:
                        blockers.append(f"{prefix} 重复进驻 {name}")
                    used.add(name)
                    partners[name].update(n for n in names if n != name)
                product = room.get("product", "LMD" if kind == "trading" else "")
                if not isinstance(product, str):
                    raise ValueError("房间产物无效。")  # noqa: TRY004
                if kind in ("manufacture", "trading"):
                    lines.append((kind, index, product))
                    if len(names) != limit:
                        blockers.append(f"{prefix} 需核对满员情况")
                    if not (
                        product == "LMD"
                        if kind == "trading"
                        else product in ("Pure Gold", "Battle Record")
                    ):
                        blockers.append(f"{prefix} 产物不支持试算")
                if kind in ("control", "meeting", "hire", "power") and len(names) < limit:
                    notes.append(f"{prefix} 缺 {limit - len(names)} 人")
                rooms.append(
                    {
                        "kind": kind,
                        "name": label,
                        "operators": names,
                        "candidates": candidates,
                        "product": product,
                        "percent": None,
                    }
                )
        if not lines:
            blockers.append(f"第 {i} 班未列生产设施")
        signature = sorted(lines)
        if reference is not None and signature != reference:
            blockers.append(f"第 {i} 班产线或配方与首班不一致")
        reference = signature if reference is None else reference
        attendance.update(
            {n for room in rooms if room["kind"] != "dormitory" for n in room["operators"]}
        )
        control = [
            s["id"]
            for r in rooms
            if r["kind"] == "control"
            for n in r["operators"]
            for s in roster.get(n, [])
            if s["status"] == "生效" and s["room"] == "control"
        ]
        counts = None
        if all(k in facilities for k in ("trading", "manufacture", "power")):
            counts = (
                len(facilities["trading"]),
                len(facilities["manufacture"]),
                len(facilities["power"]),
            )
        if WANG in control and counts is None:
            blockers.append(f"第 {i} 班缺少完整的贸易、制造、发电站列表，无法判断权变")
        # Identical control-center bonuses do not stack, even with different skill names.
        effects = {control_target(b, counts) for b in control}
        trade_bonus = 7 if "trading" in effects else 0
        manufacture_bonus = 2 if "manufacture" in effects else 0
        linkage = []
        if WANG in control and counts is not None:
            linkage.append(f"权变 · 外势 {counts[0] + counts[2]} / 实地 {counts[1]}")
        if trade_bonus:
            linkage.append("贸易站订单 +7%")
        if manufacture_bonus:
            linkage.append("制造站生产力 +2%")
        for room in rooms:
            kind, product = room["kind"], room["product"]
            if kind not in ("manufacture", "trading") or product not in PRODUCTS:
                continue
            buffs = [
                s
                for n in room["operators"]
                for s in roster.get(n, [])
                if s["status"] == "生效" and s["room"] == kind
            ]
            fixed = sum(bonus(s, product) for s in buffs)
            if kind == "trading":
                if "拉普兰德" in room["operators"] and any(
                    s["id"] == "trade_ord_spd&cost_P[000]" for s in buffs
                ):
                    fixed += 65
                fixed += trade_bonus
            else:
                power = sum(_POWER.get(s["id"], 0) for s in buffs)
                if power:
                    fixed = len(facilities.get("power", [])) * power
                fixed += manufacture_bonus
            pct = 100 + len(room["operators"]) + fixed
            room["percent"] = pct
            # 模糊视线 depends on missing morale, not a constant production bonus.
            if kind == "manufacture" and not power:
                for n in room["operators"]:
                    if not any(
                        s["id"] == "manu_prod_spd_reduce[000]" and s["status"] == "生效"
                        for s in roster.get(n, [])
                    ):
                        continue
                    variable = True
                    mood = (
                        active_mood[1].get(n) if active_mood and active_mood[0] == i - 1 else None
                    )
                    if mood is None:
                        room["percent_range"] = [pct, pct + 30]
                        room["percent"] = None
                        room["effect"] = f"{n} · 模糊视线随心情变化，满心情 +30%"
                    else:
                        boost = max(0, 30 - 5 * int((24 - mood) // 4))
                        room["percent"] = pct + boost
                        room["effect"] = f"{n} · 模糊视线 · 心情 {mood:g} · 生产力 +{boost}%"
            item, base = PRODUCTS[product]
            totals[item] += base * pct * minutes / 144000
        shifts.append(
            {
                "name": str(plan.get("name") or f"第 {i} 班")[:80],
                "period": periods,
                "minutes": minutes,
                "rooms": rooms,
                "count": len(used),
                "linkage": linkage,
            }
        )
    missing, overlap = coverage.count(0), sum(n > 1 for n in coverage)
    if missing or overlap:
        blockers.append(f"全日空档 {missing} 分钟，重叠 {overlap} 分钟")
    full = sorted(n for n, count in attendance.items() if count == len(plans))
    if full:
        blockers.append("全天无休息时段 " + "、".join(full))
    if len(roster) < len(box):
        notes.append("部分干员的编号、名称或练度无法核实，未用于自动选人和技能加成")
    return {
        "shifts": shifts,
        "issues": list(dict.fromkeys(blockers)),
        "notes": notes,
        "minutes": 1440 - missing,
        "overlap": overlap,
        "developing": developing,
        "daily": None
        if blockers or developing or variable
        else {k: round(v, 2) for k, v in totals.items()},
        "skills": roster,
        "partners": {n: sorted(peers) for n, peers in partners.items()},
    }
