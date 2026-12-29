"""Verify a single reversible production shift using the ordinary staff picker and receipts."""

from core.automation import base_policy, growth_staffing
from core.automation.safety import SafetyViolationError
from core.planners import production_staff as rota
from core.services import growth_staff


def _require(ok, message):
    if not ok:
        raise SafetyViolationError(message)


def _move(row):
    if not isinstance(row, dict) or row.keys() != {
        "kind",
        "room",
        "product",
        "name",
        "replace",
        "min_morale",
        "before",
        "after",
        "restoring",
    }:
        return False
    old, new = row["before"], row["after"]
    return (
        row["kind"] == "production"
        and type(row["restoring"]) is bool
        and base_policy.integer(row["min_morale"], 10, 24)
        and base_policy.crew(old)
        and base_policy.crew(new)
        and 1 <= len(old) == len(new) <= 3
        and base_policy.crew([row["name"], row["replace"]])
        and set(old) - set(new) == {row["replace"]}
        and set(new) - set(old) == {row["name"]}
    )


def authorized(p, request):
    return (
        p.growth_staff
        and p.base_shift
        and p.growth_sanity
        and p.growth_auto_train
        and _move(request)
        and rota.selected(p, request["room"], request["product"])
    )


def valid_shift(target, facts):
    """Additional checks after base_policy.staff_shift has validated one incoming seat."""
    move = facts.get("staff")
    if not _move(move) or move["room"] != target:
        return False
    if not (
        base_policy.crew(facts.get("before"))
        and set(move["before"]) == set(facts["before"])
        and base_policy.crew(facts.get("plan"))
        and set(move["after"]) == set(facts["plan"])
    ):
        return False
    old = facts.get("mood_before", {}).get(move["replace"])
    return (
        type(old) in (int, float)
        and 0 <= old <= 24
        and (move["restoring"] or facts.get("full") is True or old < 5)
    )


def _apply(s, supply, usage, assignments):
    from core.automation import staff_live

    _require(usage["base"]["period"] == base_policy.period(), "基建班次已变化，重新复扫生产站。")
    _require(len(assignments) <= s.remaining, "本轮额度不足以一并安排生产岗位和休息。")
    _require(
        supply.get("revision") and (s.growth_binding or {}).get("staff"),
        "培养目标或换班授权未核实。",
    )
    with growth_staffing.verified_plan(
        s.account, assignments, templates=s.growth_binding["staff"], revision=supply["revision"]
    ):
        changed = staff_live.apply(s, assignments)
    _require(changed, "未核实目标生产站的新班组，暂停后续生产。")
    return True


def _refresh(s, supply):
    from core.automation import rotation, staff_live

    staff_live.refresh(s)
    staff = growth_staff.snapshot(s.account, s.ledger.data_dir, rotation.utc_now())
    _require(staff, "岗位复扫后未能确认本号干员、技能和心情，未改动人员。")
    supply["staff"] = staff
    return staff


def prepare(s, supply, jobs, usage, originals, remember=None):
    """At most one production room plus a vacant bed. Replan after every change."""
    p = s.account.autopilot.daily
    if not p.growth_staff or not p.growth_multi or not jobs:
        return False
    jobs = [job for job in jobs if rota.selected(p, job.get("room"), job.get("product"))]
    if not jobs:
        return False
    if not supply.get("staff"):
        _refresh(s, supply)
    plan = rota.plan(p, supply, jobs, usage["base"]["rooms"], originals)
    actions = plan["requests"]
    if not actions:
        return False
    move = actions[0]
    assignments = actions[:2] if len(actions) > 1 and actions[1]["kind"] == "dorm" else [move]
    _apply(s, supply, usage, assignments)
    if remember is not None:
        remember(move["room"], move["before"], move["after"])
    return True


def restore(s, supply, usage, originals):
    """Only the exact inverse of a settled seat change, under the journal's restoration grant."""
    rows = [(room, item) for room, item in originals.items() if "before" in item]
    if not rows:
        return False, []
    p = s.account.autopilot.daily
    _require(
        p.growth_staff
        and p.growth_multi
        and p.base_shift
        and p.growth_income
        and p.growth_sanity
        and p.growth_auto_train,
        "原班组待恢复，换班授权未开启。",
    )
    for room, _ in rows:
        _require(rota.station_enabled(p, room), "原班组的站点授权已变化，未改动人员。")
    staff = _refresh(s, supply)
    for room, item in rows:
        current = staff["rooms"].get(room)
        _require(
            current
            and (not item.get("slot") or current["slot"] == item["slot"])
            and sorted(current["staff"]) == sorted(item["after"]),
            f"{room} 站点或当前班组已变化，保留原班组待核实。",
        )
        before, after = set(item["before"]), set(item["after"])
        _require(len(before - after) == len(after - before) == 1, "原班组与当前名单差异超出一席。")
        name, outgoing = next(iter(before - after)), next(iter(after - before))
        op = staff["people"].get(name)
        _require(op, f"{name} 的角色身份或练度已变化，暂停恢复。")
        place, mood = op["room"], op["mood"]
        _require(not place or place.startswith("宿舍"), f"{name} 已在其他房间工作，暂停恢复。")
        if op["tired"] or (place and mood != 24) or (mood is not None and mood < 10):
            continue
        move = rota.request(room, current["formula"], item["after"], name, outgoing, restoring=True)
        _require(authorized(p, move), "恢复原班组的站点或人员未获授权。")
        _apply(s, supply, usage, [move])
        return True, [room]
    return False, []
