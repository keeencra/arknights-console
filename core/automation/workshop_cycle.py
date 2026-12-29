"""One verified seat change or one recipe per inventory observation."""

from datetime import timedelta

from core.automation import (
    base_policy,
    growth_rest,
    growth_supply,
    production_recovery,
    rotation,
    staff_live,
    workshop_journal,
    workshop_staff,
)
from core.automation.safety import SafetyViolationError
from core.automation.shop_screen import require
from core.planners.daily_budget import local
from core.planners.income_budget import shift
from core.planners.monthly_card import game_date
from core.services import growth_staff, workshop_data


def _check_beds(view, staff):
    for room, edit in view.get("beds", {}).items():
        crew = staff["rooms"].get(room, {}).get("staff")
        require(base_policy.crew(crew) and sorted(crew) == edit["current"],
                f"{room} 名单已变化，保留原排班。")


def inspect(s, supply):
    # An operator originally in a dorm can be resting without an open bed edit.
    # Poll the actual roster again at the scheduled wake, even in that case.
    deer = (supply.get("staff") or {}).get("people", {}).get(workshop_staff.DEER, {})
    resting = s.account.autopilot.daily.growth_karma_shifts and (deer.get("room") or "").startswith("宿舍")
    if not supply.get("staff") or supply["workshop"].get("beds") or resting:
        staff_live.refresh(s)
        supply["staff"] = growth_staff.snapshot(s.account, s.ledger.data_dir, rotation.utc_now())
    require(supply.get("staff"), "加工站人员和技能未核实，暂停合成。")
    _check_beds(supply["workshop"], supply["staff"])
    seat = workshop_staff.inspect(s, supply["staff"])
    state = supply["workshop"].get("restore")
    require(not state or seat["name"] == state["current"], "加工站已被手动调整，保留原排班待核实。")
    return seat


def first(report):
    name = (report.get("next_craft") or {}).get("name")
    return next((row for row in report["workshop"]["jobs"] if row["name"] == name), None)


def worker(row, supply):
    person = supply["staff"]["people"][row["worker"]]
    quote = workshop_data.effect(person, row["name"], parts=row.get("parts"))
    return {k: row[k] for k in ("mood", "use", "rate", "skill")} | {
        "name": row["worker"], "pool": sorted(quote["drops"]),
        **({"meter": row["meter"]} if "meter" in row else {}),
    }


def authorize(account, supply, report, facts):
    if report["workshop"].get("relay", {}).get("action") in ("rest", "wait", "assist"):
        raise SafetyViolationError("九色鹿需要休息或复核，禁止提交加工。")
    row = first(report)
    seat = workshop_journal.current(account, supply["revision"])
    if (not seat or not row or not row["ready"] or not row["worker"]
            or seat != {"name": row["worker"], "mood": row["mood"]}
            or facts.get("worker") != worker(row, supply) or facts["cost"] != row["cost"]
            or row.get("padding") != facts.get("padding")):
        raise SafetyViolationError("加工干员、心情或本次授权配方已变化。")
    person = supply["staff"]["people"][seat["name"]]
    progress = workshop_journal.meters(account, supply["revision"])
    quote = workshop_data.effect(person, row["name"], karma=progress, parts=row.get("parts"))
    if not quote or quote["mood"] != row["use"] or quote["cost"] != row["cost"]:
        raise SafetyViolationError("无法再次核实加工消耗。")
    meter = quote.get("meter")
    if (account.autopilot.daily.growth_karma and meter
            and (not workshop_data.valid_meter(meter) or row.get("meter") != meter or row["rate"] != quote["rate"])):
        raise SafetyViolationError("九色鹿计数尚未现场核实或已变化。")


def _bed(supply, usage, incoming):
    staff = supply["staff"]
    if supply.get("growth_dorms"):
        from core.planners.workshop_dorm import vacancy

        blocked = set(usage["base"]["rooms"]) | set(supply["workshop"].get("beds", {}))
        return vacancy(staff, supply["workshop_seat"]["name"], incoming, blocked)
    return next((room for room, info in sorted(staff["rooms"].items())
                 if room.startswith("宿舍") and room not in usage["base"]["rooms"]
                 and info["limit"] == 5 and len(set(info["staff"]) - {incoming}) < 5), "")


def _rest(s, row):
    now = local(rotation.utc_now())
    next_check = shift(now) + timedelta(hours=8)
    if row["deadline"]:
        due = local(row["deadline"])
        if now < due <= next_check:
            # Recheck sooner for an urgent order. Never infer a recovered mood.
            next_check = max(now + timedelta(minutes=1), min(
                now + timedelta(minutes=30), due - timedelta(minutes=10),
            ))
    return growth_rest._schedule(s, next_check, "等待加工干员恢复心情，届时复核岗位和材料缺口")


def _relay(s, supply, report, usage, row, plan):
    """Reversible release and rest, or a read-only wake. Neither can authorize a craft."""
    p, revision = s.account.autopilot.daily, supply["revision"]
    actor, actual = workshop_staff.DEER, supply["workshop_seat"]
    room, low = plan.get("room"), plan.get("required")
    dorm = plan.get("dorm")
    if dorm or plan["action"] == "assist":
        require(dorm and p.growth_dorms and supply.get("growth_dorms") and dorm["room"] == room
                and dorm["goal"] == low and plan["mood"] < low, "多宿舍恢复目标或授权已变化。")
    require(p.growth_karma and p.growth_karma_shifts and workshop_staff.enabled(p)
            and plan.get("worker") == actor and row and not row["worker"] and not row["ready"]
            and row["name"] == plan.get("target") and "padding" not in report["next_craft"]
            and base_policy.integer(low, 1, 24) and workshop_staff._bed(room)
            and actual == workshop_journal.current(s.account, revision)
            and not s.pending and not s.finish_requested(), "跨班休息计划、岗位或授权已变化。")
    now = local(rotation.utc_now())
    due = local(plan["next_at"]) if plan.get("next_at") else shift(now) + timedelta(hours=8)
    if row.get("deadline"):
        due = min(due, local(row["deadline"]) - timedelta(minutes=10))
    due = max(now + timedelta(minutes=1), due)
    if plan["action"] == "rest":
        require(actual["name"] == actor and base_policy.integer(actual.get("mood"), 0, low - 1),
                "跨班休息须先确认九色鹿在岗且心情不足。")
        if s.remaining < 2:
            return production_recovery.due(s, 60, "下轮一并安排九色鹿撤岗和宿舍休息")
        if room in usage["base"]["rooms"]:
            return production_recovery.next_shift(s, f"{room} 本班已换班，保留九色鹿当前岗位")
        staff_live.refresh(s)
        staff = growth_staff.snapshot(s.account, s.ledger.data_dir, rotation.utc_now())
        require(staff, "跨班休息前未能复核本号岗位和空床。")
        _check_beds(supply["workshop"], staff)
        person = staff["people"].get(actor)
        previous = supply["staff"]["rooms"].get(room, {}).get("staff")
        occupants = staff["rooms"].get(room, {}).get("staff")
        require(person and not person.get("duty") and person.get("room") in ("", workshop_staff.ROOM)
                and base_policy.crew(previous) and base_policy.crew(occupants) and len(occupants) < 5
                and sorted(occupants) == sorted(previous) and actor not in occupants,
                "九色鹿的岗位或已选宿舍空床发生变化，暂不撤岗。")
        if dorm:
            from core.planners import workshop_dorm

            options = workshop_dorm.choices({**supply, "staff": staff, "workshop_shifted": usage["base"]["rooms"]},
                                            workshop_staff.ROOM)
            require(options and workshop_dorm.select(options, actual["mood"], low) == dorm,
                    "宿舍氛围、恢复技能或可用空床已变化，暂不撤岗。")
        progress = workshop_journal.meters(s.account, revision)
        quote = workshop_data.effect(person, row["name"], karma=progress)
        meter = (quote or {}).get("meter")
        require(meter and meter["name"] == plan.get("counter") and low >= quote["mood"]
                and (actual["mood"] < quote["mood"]
                     or workshop_data.valid_meter(meter) and quote["rate"] < 100),
                "九色鹿的技能、当班计数或休息条件未核实，暂不撤岗。")
        with workshop_journal.moving(s.account, revision, actual, "", False, staff):
            require(workshop_staff.apply(s, {**supply, "staff": staff}, usage, actual, "", low,
                                         bed=room, relay=True), "未能核实九色鹿的跨班休息。")
        if dorm and dorm["helper"]:
            # Re-read the actual bed after the release. Never send the helper
            # on the basis of the pre-release roster.
            return "" if s.remaining else production_recovery.due(s, 60, "下轮复核宿舍与恢复干员")
    else:
        staff = supply["staff"]
        person = staff["people"].get(actor)
        occupants = staff["rooms"].get(room, {}).get("staff")
        require(actual["name"] != actor and person and person.get("room") == room
                and base_policy.crew(occupants) and actor in occupants
                and type(person.get("mood")) in (int, float) and 0 <= person["mood"] < 24,
                "九色鹿的休息岗位或心情已变化，重新核实排班。")
        if dorm:
            require(person["mood"] == plan["mood"] and not person.get("duty"),
                    "九色鹿心情或岗位已变化，重新安排宿舍。")
        if plan["action"] == "assist":
            if not s.remaining:
                return production_recovery.due(s, 60, "下轮复核恢复干员")
            checked = {**supply, "dorm_goal": low, "workshop_shifted": usage["base"]["rooms"],
                       "workshop_rests": usage["base"].get("workshop_rests", {})}
            require(workshop_staff.assist(s, checked, usage, room, dorm["helper"]),
                    "宿舍恢复干员没有核实入驻。")
            return "" if s.remaining else production_recovery.due(s, 60, "下轮复核实际恢复速度")
    return growth_rest._schedule(s, due, f"九色鹿在{room}恢复心情，届时重读岗位、库存和{plan['counter']}")


def prepare(s, supply, report, usage):
    """Return a stop message, an empty string for a verified rotation, or None to craft."""
    row = first(report)
    relay = report["workshop"].get("relay", {})
    if relay.get("action") in ("rest", "wait", "assist"):
        return _relay(s, supply, report, usage, row, relay)
    require(row and (row["ready"] or not row["worker"]), "合成顺序或原料状态变化，请重新核实。")
    actual = supply["workshop_seat"]
    name, old = row["worker"], actual["name"]
    if not name:
        if old:
            quote = workshop_data.effect(supply["staff"]["people"][old], row["name"])
            low = max(1, quote["mood"])
            bed = _bed(supply, usage, "")
            if actual["mood"] < low and bed and s.remaining >= 2:
                with workshop_journal.moving(s.account, supply["revision"], actual, "", False, supply["staff"]):
                    require(workshop_staff.apply(s, supply, usage, actual, "", low, bed=bed),
                            "未核实加工干员休息安排。")
        return _rest(s, row)
    if name == old:
        return None
    bed = ""
    if old and actual["mood"] < max(5, row["use"]):
        bed = _bed(supply, usage, name)
        if not bed:
            return production_recovery.next_shift(s, "加工干员需要休息，等待可核实的宿舍空位")
        if s.remaining < 2:
            return production_recovery.due(s, 60, "下轮一并安排加工换班和宿舍休息")
    minimum = max(1, row["use"])
    returning = (name == workshop_staff.DEER and supply.get("growth_dorms")
                 and (supply["staff"]["people"][name].get("room") or "").startswith("宿舍")
                 and supply["staff"]["people"][name].get("mood") != 24)
    if returning:
        minimum = max(minimum, relay.get("required", 0))
        require(relay.get("action") in ("probe", "craft", "pad")
                and relay["mood"] == supply["staff"]["people"][name]["mood"] >= minimum,
                "九色鹿尚未达到本段加工所需心情。")
    with workshop_journal.moving(s.account, supply["revision"], actual, name, False, supply["staff"]):
        require(workshop_staff.apply(s, supply, usage, actual, name, minimum, bed=bed,
                                     **({"returning": True} if returning else {})),
                "加工干员换班未提交。")
    return ""


def _restore_beds(s, revision, beds):
    account, data, day = s.account, s.ledger.data_dir, game_date()
    while beds:
        s.authorize()
        require(game_date() == day and not s.pending and not s.finish_requested(),
                "加工站休息位存在待核实操作或本轮已结束。")
        if not s.remaining:
            return production_recovery.due(s, 60, "下轮继续恢复加工站临时调整的宿舍")
        staff_live.refresh(s)
        staff = growth_staff.snapshot(account, data, rotation.utc_now())
        require(staff, "无法核对宿舍原班组。")
        for room, row in beds.items():
            info = staff["rooms"].get(room)
            require(info and sorted(info["staff"]) == row["current"], f"{room} 名单已变化，保留原排班。")
        # Release the temporary assistants first. Never remove an original resident.
        extra = [(room, name) for room, row in beds.items()
                 for name in row["current"] if name not in row["original"]]
        if extra:
            room, name = min(extra, key=lambda pair: pair[1] not in beds[pair[0]].get("helpers", ()))
            temporary = name in beds[room].get("helpers", ()) or (
                name == workshop_staff.DEER and beds[room].get("required"))
            if not temporary and staff["people"][name].get("mood") != 24:
                return production_recovery.next_shift(s, f"等待{name}在{room}恢复心情后再撤下")
            after = sorted(set(beds[room]["current"]) - {name})
        else:
            room = next(iter(beds))
            row = beds[room]
            name = next(n for n in row["original"] if n not in row["current"])
            actor = staff["people"].get(name)
            require(actor and not actor["room"] and not actor.get("duty"), f"{name} 非待命，暂停恢复{room}。")
            after = sorted([*row["current"], name])
        before = beds[room]["current"]
        usage = s.ledger.daily_usage(account, day)
        with workshop_journal.returning(account, revision, room, before, after):
            workshop_staff.restore_bed(s, {"revision": revision, "staff": staff, "workshop": {"beds": beds}},
                                       usage, room, before, after)
        remaining = workshop_journal.snapshot(account, data, revision=revision)["beds"]
        require(not s.pending and remaining != beds, "宿舍恢复回执不完整，停止重复提交。")
        beds = remaining
    return ""


def finish(s, message):
    if not s.account.autopilot.daily.growth_workshop:
        return production_recovery.finish(s, message)
    account, data = s.account, s.ledger.data_dir
    revision = growth_supply.revision(account, data, rotation.utc_now())
    view = workshop_journal.snapshot(account, data, revision=revision)
    state = view["restore"]
    if state:
        s.authorize()
        require(not s.pending and not s.finish_requested(), "暂停恢复加工站原排班。")
        if not s.remaining:
            return production_recovery.due(s, 60, "下轮恢复原加工排班")
        day = game_date()
        usage = s.ledger.daily_usage(account, day)
        if state["original"] and not view["beds"]:
            staff_live.refresh(s)
        supply = {"revision": revision, "workshop": view,
                  "staff": growth_staff.snapshot(account, data, rotation.utc_now())}
        actual = inspect(s, supply)
        original = state["original"]
        returning = False
        if original:
            person = supply["staff"]["people"].get(original)
            require(person, "未核实原加工干员，保留原排班。")
            room = person.get("room", "")
            if room == "加工站":  # Stale export. Seat and candidate are checked on screen again.
                person["room"] = ""
            else:
                require(not room or room.startswith("宿舍"), "原加工干员已有其他岗位，暂停恢复。")
            returning = (account.autopilot.daily.growth_dorms and original == workshop_staff.DEER
                         and room.startswith("宿舍") and base_policy.integer(person["mood"], 1, 23))
            if not returning and (person["tired"] or room.startswith("宿舍") and person["mood"] != 24):
                return production_recovery.next_shift(s, "等待原加工干员在宿舍恢复心情")
        require(day == game_date(), "游戏日变化，保留原排班。")
        with workshop_journal.moving(account, revision, actual, original, True, supply["staff"]):
            workshop_staff.apply(s, supply, usage, actual, original, 1, restoring=True,
                                 **({"returning": True} if returning else {}))
        view = workshop_journal.snapshot(account, data, revision=revision)
        require(not s.pending and not view["restore"],
                "加工站恢复回执未核实，暂停后续操作。")
        message += "已恢复加工站原排班。"
    if view["beds"]:
        if wait := _restore_beds(s, revision, view["beds"]):
            return wait
        message += "已恢复本轮调整的宿舍名单。"
    return production_recovery.finish(s, message)
