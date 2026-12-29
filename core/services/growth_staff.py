"""Project the linked role's local RIIC roster for the growth calendar. No device I/O."""

import json
import re
import sqlite3
from contextlib import nullcontext
from datetime import datetime

from core.automation import base_policy, training_supply
from core.planners.daily_budget import local
from core.planners.riic_adjust import _layout
from core.planners.riic_review import ROOMS, skills
from core.services import module_conditions, riic_field, skland
from core.services.local_files import checked_path
from core.services.materials import resource
from core.services.overview import resolve_account_dir


def _people(snap, raw):
    """Bind name, character ID and both progression fields before unlocking a skill."""
    box, ids = {}, set()
    for row in raw["own_opers"]:
        if row.get("own") is False:
            continue
        name = row["name"]
        key = row.get("id") or row.get("charId")
        if not name or name in box or not key or key in ids or row.get("charId") not in (None, key):
            raise ValueError("干员名称或编号缺失、重复或冲突。")
        ids.add(key)
        box[name] = {"char_id": key,
                     "elite": row.get("elite"), "level": row.get("level")}
    matched, seen = {}, set()
    ids.clear()
    for op in snap["chars"]:
        name = op["name"]
        if name in seen or op["id"] in ids:
            raise ValueError("角色明细出现重复干员。")
        seen.add(name)
        ids.add(op["id"])
        entry = box.get(name)
        if (entry and entry["char_id"] and op["id"] == entry["char_id"]
                and all(type(op[k]) is int and type(entry[k]) is int and entry[k] == op[k]
                        for k in ("elite", "level"))):
            matched[name] = entry
    roles = module_conditions.index()["operators"]
    tired = set(snap["tired"])
    people = {}
    for name, buffs in skills(matched).items():
        key = matched[name]["char_id"]
        role = roles.get(key, {}).get("role", "")
        # The default entry cannot identify Amiya's active form.
        people[name] = {
            "name": name, "room": "", "mood": None, "duty": "", "tired": name in tired,
            "role": "" if key == "char_002_amiya" else role,
            "skills": [b for b in buffs if b["status"] == "生效"
                       and b["room"] in ("training", "manufacture", "trading", "workshop", "dormitory")],
        }
    return people


def _actual(data, account, snap):
    """The field overlay retains staff but drops OCR efficiency. Rejoin only that exact scan."""
    if not snap.get("field_at"):
        return {}
    path = riic_field.location(data, account, skland.scope(account))
    record = resource(path, 131072) if path else None
    if not record or record.get("at") != snap["field_at"] or "changed_at" in record:
        return {}
    return {r["slot"]: r for r in record["rooms"]}


def _efficiency(scan, label, row, people):
    if (not scan or scan.get("label") != label or scan.get("product") != row["product"]
            or scan.get("level") != row["level"]
            or [op["name"] for op in scan["staff"]] != row["staff"]
            or any(people[op["name"]]["mood"] != op["mood"] for op in scan["staff"])):
        return
    value = scan.get("efficiency")
    if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]{1,3}(?:\.[0-9]+)?%?", value):
        # Same conventions as riic_day: +30% or a decimal multiplier such as 0.30.
        percent = float(value[:-1]) if value.endswith("%") else float(value) * 100
        if -100 < percent <= 999:
            row["efficiency"] = round(percent, 2)


def _assistant(account, data, now, cloud_at, db=None):
    from core.automation.ledger import Ledger, identity

    ledger = Ledger(data)
    if db is None and not ledger.path.exists():
        return None
    with (ledger._open() if db is None else nullcontext(db)) as connection:
        if connection.execute("SELECT 1 FROM actions WHERE owner=? AND outcome='pending'",
                      (identity(account),)).fetchone():
            raise ValueError("存在待核实操作。")
        row = connection.execute(
            """SELECT resolved_at,outcome,facts,evidence FROM actions
               WHERE owner=? AND account_id=? AND step='base_shift' AND target='训练室'
               ORDER BY rowid DESC LIMIT 1""", (identity(account), account.id)
        ).fetchone()
    if not row:
        return None
    stamp = datetime.fromisoformat(row["resolved_at"])
    if stamp.tzinfo is None or stamp > now:
        raise ValueError("训练室记录时间异常。")
    if stamp.timestamp() <= cloud_at or (now - stamp).total_seconds() > skland.FRESH:
        return None
    facts, evidence = json.loads(row["facts"]), json.loads(row["evidence"])
    if (row["outcome"] != "verified" or facts.get("staff", {}).get("kind") != "assistant"
            or not base_policy.settled("base_shift", "训练室", facts, evidence)):
        raise ValueError("训练室人员待核实。")
    return stamp.timestamp(), evidence["staff"][0]


def _workshop(account, data, now, snap, rooms, people, db):
    """A facility scan cannot refresh the separate workshop seat or its spent morale."""
    from core.automation.ledger import Ledger, identity

    row = snap.get("workshop")
    if not row or type(row.get("at")) is not int or not 0 <= now.timestamp() - row["at"] <= skland.FRESH:
        return
    slot, level, crew = row.get("slot"), row.get("level"), row.get("staff")
    if (not slot or any(r["slot"] == slot for r in snap["rooms"])
            or type(level) is not int or not 1 <= level <= 3
            or not isinstance(crew, list) or len(crew) > 1):
        return
    ledger = Ledger(data)
    if db is not None or ledger.path.exists():
        with (ledger._open() if db is None else nullcontext(db)) as connection:
            change = connection.execute(
                """SELECT resolved_at FROM actions WHERE owner=? AND account_id=?
                   AND (step='material_craft' OR (step='base_shift' AND target='加工站'))
                   AND outcome IN ('verified','manual_applied') ORDER BY rowid DESC LIMIT 1""",
                (identity(account), account.id),
            ).fetchone()
        if change:
            stamp = datetime.fromisoformat(change[0])
            if stamp.tzinfo is None or stamp.timestamp() >= row["at"]:
                return
    names = []
    for actor in crew:
        name, mood = actor.get("name"), actor.get("mood")
        if (name not in people or people[name]["room"] or type(mood) is not int
                or not 0 <= mood <= 24):
            return
        names.append(name)
        people[name].update(room="加工站", mood=mood)
    rooms["加工站"] = {"slot": slot, "level": level, "limit": 1, "product": "", "staff": names}


def _rooms(snap, people, actual, assistant, cloud_fresh):
    groups, moods, _ = _layout(snap)
    products = {r["slot"]: r["product"] for r in snap["rooms"]}
    comfort = {r["slot"]: r.get("comfort") for r in snap["rooms"] if r["kind"] == "宿舍"}
    rooms = {}
    for kind, group in groups.items():
        for i, row in enumerate(group, 1):
            label = ROOMS[kind][0] + (str(i) if kind in ("manufacture", "trading", "power", "dormitory") else "")
            if label in rooms:
                raise ValueError("同一设施存在多项记录。")
            rooms[label] = row
            if kind in ("manufacture", "trading"):
                row["formula"] = "龙门商法" if kind == "trading" else products[row["slot"]]
            if kind == "dormitory":
                value = comfort.get(row["slot"])
                if cloud_fresh and type(value) is int and 0 <= value <= 5000:
                    row["comfort"] = min(value, row["level"] * 1000)
                scan = actual.get(row["slot"])
                if (scan and isinstance(scan.get("dorm_sample"), dict) and scan.get("label") == label
                        and scan.get("level") == row["level"]
                        and scan["dorm_sample"].get("at") == snap.get("field_at")
                        and [p["name"] for p in scan["staff"]] == row["staff"]):
                    row["dorm_sample"] = scan["dorm_sample"]
            for name in row["staff"]:
                people[name]["room"] = label
    for name, value in moods.items():
        if value is not None and (type(value) not in (float, int) or not 0 <= value <= 24):
            raise ValueError("干员心情异常。")
        people[name]["mood"] = value
    for label, row in rooms.items():
        if label.startswith(("制造站", "贸易站")):
            _efficiency(actual.get(row["slot"]), label, row, people)

    # The full-base scan does not include training. It must never refresh the
    # training timestamp or turn an unknown assignment into an idle helper.
    training = [r for r in snap["rooms"] if r["kind"] == "训练室"]
    if not training:
        return rooms
    room, = training
    crew = {}
    for op in room["staff"]:
        duty, name = op.get("duty"), op["name"]
        if duty not in ("协助", "受训") or duty in crew:
            raise ValueError("训练室职责待核实。")
        people[name].update(room="训练室", duty=duty)
        crew[duty] = name
    if not cloud_fresh:
        return rooms
    if assistant:
        at, actor = assistant
        name = actor["name"]
        current = people[name]
        previous = current["room"]
        if previous and previous != "训练室":
            if not previous.startswith("宿舍") or snap.get("field_at", 0) > at:
                raise ValueError("训练协助与现场岗位冲突。")
            rooms[previous]["staff"].remove(name)
        if crew.get("受训") == name or crew.get("协助", name) != name:
            raise ValueError("训练协助与在岗人员冲突。")
        current.update(room="训练室", duty="协助", mood=actor["mood"])
        crew["协助"] = name
    rooms["训练室"] = {"slot": room["slot"], "level": room["level"], "limit": 2,
                     "product": "", "staff": list(crew.values())}
    return rooms


def snapshot(account, data, now, db=None):
    """Return only the non-sensitive scheduling fields of a recent account-bound observation."""
    try:
        if not account or not skland.eligible(account) or now.utcoffset() is None:
            return {}
        status = skland.Skland().status(account, data)
        if (not status["linked"] or status["account_id"] != account.id
                or status["revision"] != skland.scope(account)):
            return {}
        snap = status["snapshot"]
        if getattr(account.autopilot.daily, "growth_multi", False):
            from core.services.base_income import current_layout

            snap = current_layout(account, data, snap, db=db)
        stamp = snap.get("field_at") or snap.get("riic_ts")
        if (snap.get("field_invalid") or type(stamp) is not int
                or not 0 <= now.timestamp() - stamp <= skland.FRESH):
            return {}
        cloud = snap.get("riic_ts")
        cloud_fresh = type(cloud) is int and 0 <= now.timestamp() - cloud <= skland.FRESH
        raw = resource(checked_path(resolve_account_dir(account, data), "latest_OperBoxData.json"))
        training_supply.verified_time(raw, now)
        people = _people(snap, raw)
        if not people:
            return {}
        actual = _actual(data, account, snap)
        assistant = _assistant(account, data, now, cloud or 0, db=db)
        rooms = _rooms(snap, people, actual, assistant, cloud_fresh)
        _workshop(account, data, now, snap, rooms, people, db)
        observed = datetime.fromtimestamp(stamp, tz=now.tzinfo)
        result = {"at": local(observed).isoformat(), "people": people, "rooms": rooms}
        if getattr(account.autopilot.daily, "growth_multi", False):
            from core.automation import production_journal

            changes = production_journal.state(account, data, db=db)
            result["originals"] = {room: {"before": item["before"], "after": item["after"]}
                                   for room, item in changes.items() if "before" in item}
        return result
    except (ValueError, TypeError, OSError, AttributeError, IndexError, KeyError,
            sqlite3.DatabaseError, OverflowError, skland.LinkError):
        return {}
