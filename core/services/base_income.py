"""Local production readings for the linked role. Predictions never become stock."""

import re
import sqlite3
from copy import deepcopy
from datetime import UTC, datetime
from math import ceil

from core.planners.daily_budget import local
from core.planners.riic_adjust import _layout
from core.services import riic_field, skland

_UNAVAILABLE = (
    ValueError,
    TypeError,
    OSError,
    AttributeError,
    IndexError,
    KeyError,
    sqlite3.DatabaseError,
    OverflowError,
    skland.LinkError,
)
# The live action policy accepts timers up to 99:59:59 and single jobs of
# at most 99,999 items. Out-of-range observations cannot support a plan.
_MAX_TIMER = 359999
_MAX_COUNT = 99999


def _linked(account, data):
    if not account or not skland.eligible(account):
        raise ValueError("未绑定本号。")
    state = skland.Skland().status(account, data)
    if (
        not state["linked"]
        or state["account_id"] != account.id
        or state["revision"] != skland.scope(account)
        or state.get("error")
    ):
        raise ValueError("角色关联或刷新状态待核实。")
    return state["snapshot"]


def _stations(snap):
    groups, moods, _ = _layout(snap)
    raw = {r["slot"]: r for r in snap["rooms"]}
    seen = set()
    for kind in ("manufacture", "trading"):
        group = groups[kind]
        # _layout falls back to array order for unrecognised slots. With two
        # stations of one type that cannot establish the on-screen station ID.
        slots = [r["slot"].removeprefix("slot_") for r in group]
        numbers = [int(s) for s in slots if re.fullmatch("[0-9]{1,2}", s)]
        if (
            len(group) > 9
            or (len(group) > 1 and len(set(numbers)) != len(group))
            or seen.intersection(numbers)
        ):
            raise ValueError("无法核实生产站编号。")
        seen.update(numbers)
        for station, row in enumerate(group, 1):
            room = raw[row["slot"]]
            if kind == "trading" and room["product"] != "龙门币":
                continue
            product = "龙门商法" if kind == "trading" else room["product"]
            yield (
                {"room": room["kind"] + str(station), "station": station, "product": product},
                row,
                room,
                moods,
            )


def _scoped(account, snap):
    """Grant the chip category only to explicitly selected manufacturing slots."""
    p = account.autopilot.daily
    if not getattr(p, "growth_multi", False) or not p.growth_income:
        return snap
    chips = {
        r["slot"]: r["product"]
        for r in snap["rooms"]
        if r["kind"] == "制造站"
        and r["product"] in skland.PRODUCTS.values()
        and r["product"].endswith("双芯片")
    }
    scoped = {**snap, "_chip_slots": chips}
    for hint, row, _, _ in _stations(scoped):
        if row["slot"] in chips and hint["station"] not in p.growth_factories:
            raise ValueError("双芯片制造站未在本号协同范围内。")
    return scoped


def slots(account, data):
    """Physical identity for the journal. Never read the journal from here."""
    try:
        snap = _scoped(account, _linked(account, data))
        return {hint["room"]: row["slot"] for hint, row, _, _ in _stations(snap)}
    except _UNAVAILABLE:
        return {}


def current_layout(account, data, snapshot, db=None):
    """Project only settled recipe changes; a recipe receipt contains no new stock."""
    p = account.autopilot.daily
    if not getattr(p, "growth_multi", False) or not p.growth_income:
        return snapshot
    from core.automation import production_journal

    snap = _scoped(account, snapshot)
    recipes = production_journal.recipes(account, data, db=db)
    if recipes:
        snap = deepcopy(snap)
        stations = {
            hint["station"]: room
            for hint, _, room, _ in _stations(snap)
            if room["kind"] == "制造站"
        }
        for station, product in recipes.items():
            if (
                type(station) is not int
                or station not in p.growth_factories
                or station not in stations
                or product not in skland.PRODUCTS.values()
            ):
                raise ValueError("原制造站或当前配方与已核实记录不符。")
            room = stations[station]
            if room["product"] != product:
                room.update(product=product, stock=None, limit=None, remaining=None)
                room.pop("production", None)
                snap.pop("field_at", None)
                snap["riic_ts"] = None
        snap = _scoped(account, snap)
    # The ordinary overlay correctly rejects a changed recipe or chip category.
    # Rejoin a field scan only if it matches the verified layout in full.
    if recipes or snap["_chip_slots"]:
        return riic_field.overlay(
            data, account, skland.scope(account), snap, int(skland.time.time()), skland.FRESH
        )
    return snap


def layout(account, data, db=None):
    """Navigation hints only. A live read must re-identify the room and exact recipe."""
    try:
        snap = current_layout(account, data, _linked(account, data), db=db)
        return [hint for hint, *_ in _stations(snap)]
    except _UNAVAILABLE:
        return []


def _changed(account, data, stamp, db):
    from core.automation.ledger import Ledger, identity

    if db is None:
        ledger = Ledger(data)
        if not ledger.path.exists():
            return False
        with ledger._open() as connection:
            return _changed(account, data, stamp, connection)
    owner = identity(account)
    if db.execute("SELECT 1 FROM actions WHERE owner=? AND outcome='pending'", (owner,)).fetchone():
        return True
    row = db.execute(
        """SELECT resolved_at FROM actions WHERE owner=?
           AND outcome IN ('verified','manual_applied')
           AND (step IN ('base_shift','base_collect','base_drone')
                OR (step='growth_special' AND json_extract(facts,'$.job.kind')='factory'))
           ORDER BY rowid DESC LIMIT 1""",
        (owner,),
    ).fetchone()
    if not row:
        return False
    resolved = datetime.fromisoformat(row[0])
    return resolved.utcoffset() is None or resolved.timestamp() >= stamp


def _iso(stamp):
    return local(datetime.fromtimestamp(stamp, UTC)).isoformat()


def _drones(snap, now):
    field = snap.get("field_at")
    labor = snap.get("labor") or {}
    stamp = skland.num(field or labor.get("at"))
    result = {
        "at": None,
        "count": None,
        "capacity": None,
        "seconds_per_unit": None,
        "remaining": None,
        "boost_seconds": None,
    }
    if not stamp or not 0 <= now - stamp <= skland.FRESH or (not field and stamp > snap["ts"]):
        return result
    count, capacity = map(skland.num, snap["drones"])
    if count is None or not capacity or not count <= capacity <= 200:
        return result
    result.update(at=_iso(stamp), count=count, capacity=capacity)
    remaining = skland.num(labor.get("remaining")) if not field else None
    if count == capacity:
        result["remaining"] = 0
    elif remaining and remaining <= _MAX_TIMER:
        # Observed mean until full, including the partly recovered first unit.
        result.update(remaining=remaining, seconds_per_unit=ceil(remaining / (capacity - count)))
    return result


def _orders(room, obs, at):
    ready, limit = skland.num(room.get("stock")), skland.num(room.get("limit"))
    if ready is not None and (ready > _MAX_COUNT or limit is not None and ready > limit):
        raise ValueError("可交付订单超出容量。")
    orders = obs.get("orders") or []
    if len(orders) != ready or not all(
        skland.num(o["gold"]) is not None
        and o["gold"] <= _MAX_COUNT
        and skland.num(o["lmd"])
        and o["lmd"] <= 999999999
        for o in orders
    ):
        orders = []
    end = skland.num(obs.get("end"))
    return {
        "ready": ready,
        "capacity": limit,
        "orders": [{"gold": o["gold"], "lmd": o["lmd"]} for o in orders],
        "remaining": end - at if end and 0 < end - at <= _MAX_TIMER and ready != limit else None,
    }


def _factory(room, obs, at):
    ready, queued = skland.num(obs.get("ready")), skland.num(obs.get("queued"))
    limit, weight = skland.num(room.get("limit")), skland.num(obs.get("unit_weight"))
    # Manufacturing stock is reported by weight. Only 'complete' counts finished pieces.
    capacity = limit // weight if limit and weight else None
    if capacity == 0 or any(n is not None and n > _MAX_COUNT for n in (ready, queued, capacity)):
        raise ValueError("制造站库存、队列或容量异常。")
    if capacity is not None and ready is not None and ready > capacity:
        raise ValueError("已完成件数超出容量。")
    end, speed = skland.num(obs.get("end")), obs.get("speed")
    cost = skland.num(obs.get("base_seconds")) or None
    if cost and cost > _MAX_TIMER:
        raise ValueError("制造站配方用时异常。")
    idle = None
    if ready or queued or (end and end > at) or room.get("stock") or room.get("remaining"):
        idle = False
    elif ready == queued == 0:
        idle = True
    result = {
        "ready": ready,
        "queued": queued,
        "idle": idle,
        "capacity": capacity,
        "base_seconds": cost,
    }
    if type(speed) in (int, float) and 0.0001 <= speed <= 10.99:
        result["efficiency"] = round((speed - 1) * 100, 2)
        if cost:
            cycle = cost / speed
            if cycle > _MAX_TIMER:
                raise ValueError("制造站实际用时异常。")
            result["seconds_per_unit"] = ceil(cycle)
            if queued and capacity and ready is not None and ready < capacity and end:
                # completeWorkTime is the end of work until full or the queue runs out.
                units = min(queued, capacity - ready)
                next_unit = ceil(end - at - (units - 1) * cycle)
                if 0 < next_unit <= ceil(cycle):
                    result["remaining"] = next_unit
    return result


def snapshot(account, data, now, db=None):
    """Return a role-bound, read-only observation. Each timer is relative to its own 'at'."""
    from core.services.growth_staff import _actual, _efficiency

    try:
        snap = current_layout(account, data, _linked(account, data), db=db)
        field = skland.num(snap.get("field_at"))
        stamp = field or skland.num(snap.get("riic_ts"))
        if (
            snap.get("field_invalid")
            or now.utcoffset() is None
            or not stamp
            or not 0 <= now.timestamp() - stamp <= skland.FRESH
            or not field
            and not stamp <= skland.num(snap["ts"]) <= now.timestamp()
        ):
            return {}
        actual = _actual(data, account, snap)
        drones = _drones(snap, now.timestamp())
        first = (
            min(stamp, datetime.fromisoformat(drones["at"]).timestamp()) if drones["at"] else stamp
        )
        if _changed(account, data, first, db):
            return {}
        rooms = []
        for hint, row, room, moods in _stations(snap):
            obs = {} if field else room.get("production", {})
            at = skland.num(obs.get("at", stamp))
            if not at or not field and not stamp <= at <= snap["ts"]:
                return {}
            hint.update(
                at=_iso(at),
                ready=None,
                queued=None,
                idle=None,
                capacity=None,
                efficiency=None,
                remaining=None,
                orders=[],
                seconds_per_unit=None,
                base_seconds=None,
            )
            if field:
                scan = actual.get(row["slot"])
                _efficiency(scan, hint["room"], row, {k: {"mood": v} for k, v in moods.items()})
                hint["efficiency"] = row.get("efficiency")
            elif room["kind"] == "贸易站":
                hint.update(_orders(room, obs, at))
            else:
                hint.update(_factory(room, obs, at))
            rooms.append(hint)
        return {
            "at": _iso(stamp),
            "source": "本号基建复扫" if field else "森空岛",
            "drones": drones,
            "rooms": rooms,
        }
    except _UNAVAILABLE:
        return {}
