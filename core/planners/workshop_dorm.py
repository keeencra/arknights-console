"""Compare verified dorm layouts without promising future mood or changing the roster."""

from math import ceil
from re import fullmatch

from core.automation import base_policy
from core.planners.workshop_padding import CHECK_SECONDS, WORKER
from core.services import dorm_recovery


def vacancy(staff, name, incoming, blocked):
    """Compare actual vacancies after a planned swap. Never evict a third person."""
    choices = []
    for label, row in staff["rooms"].items():
        if not fullmatch("宿舍[1-9]", label) or label in blocked or row.get("limit") != 5:
            continue
        crew = row.get("staff")
        if not base_policy.crew(crew) or name in crew:
            continue
        remaining = [n for n in crew if n != incoming]
        if len(remaining) == 5:
            continue
        data = {**staff, "rooms": {**staff["rooms"], label: {**row, "staff": remaining}}}
        rate = dorm_recovery.estimate(data, label, name)["rate"]
        if rate:
            choices.append((-rate, len(remaining), label))
    return min(choices)[2] if choices else ""


def _reserved(supply):
    staff = supply["staff"]
    view = supply.get("workshop", {})
    names = {WORKER, (view.get("restore") or {}).get("original")}
    names.update(item.get("operator") for item in supply.get("work_items", ()))
    names.add((supply.get("workshop_seat") or {}).get("name"))
    for changes in (staff.get("originals", {}), supply.get("originals", {})):
        for edit in changes.values():
            names.update(edit.get("before", ()))
            names.update(edit.get("after", ()))
    for record in view.get("beds", {}).values():
        names.update(record["original"])
        names.update(record["current"])
    for room in staff["rooms"].values():
        names.update(room.get("staff", ()))
    return names


def choices(supply, place):
    """Each room competes with and without one additional idle recovery worker."""
    staff = supply.get("staff") or {}
    if not supply.get("growth_dorms") or not staff.get("rooms"):
        return []
    waiting = place.startswith("宿舍")
    beds = supply.get("workshop", {}).get("beds", {})
    shifted = supply.get("workshop_shifted", ())
    reserved = _reserved(supply)
    helpers = sorted(set(dorm_recovery.candidates(staff)) - reserved)
    options = []
    for room, info in sorted(staff["rooms"].items()):
        if not fullmatch("宿舍[1-9]", room) or info.get("limit") != 5:
            continue
        crew = info.get("staff")
        if not base_policy.crew(crew) or len(crew) > 5:
            continue
        record = beds.get(room, {})
        if record and sorted(crew) != record["current"]:
            continue
        if waiting:
            if room != place or WORKER not in crew:
                continue
        elif room in shifted or WORKER in crew or len(crew) == 5:
            continue
        free = 5 - len(crew)
        estimate = dorm_recovery.estimate(staff, room, WORKER)
        if not estimate["rate"]:
            continue
        options.append(dict(estimate, room=room, free=free, helper=""))
        # A worker at the bench needs a bed of her own. Don't borrow a
        # second bed unless the current shift and original roster permit it.
        if (free < (1 if waiting else 2) or record.get("helpers")
                or room in shifted and supply.get("workshop_rests", {}).get(room) != sorted(crew)):
            continue
        best = None
        for helper in helpers:
            improved = dorm_recovery.estimate(staff, room, WORKER, helper=helper)
            if (helper in improved["helpers"] and improved["bonus"] > estimate["bonus"]
                    and (improved["rate"] or 0) > (best or estimate)["rate"]):
                best = dict(improved, room=room, free=free, helper=helper)
        if best:
            options.append(best)
    return options


def select(options, mood, goal):
    """Allow one checked visit to place a helper. Avoid a move on equal finish times."""
    def minutes(row):
        return ceil(60 * (goal - mood) / row["rate"]) + (CHECK_SECONDS // 60 if row["helper"] else 0)

    ordered = sorted(options, key=lambda r: (minutes(r), bool(r["helper"]), -r["free"], r["room"]))
    display = [{k: row[k] for k in ("room", "rate", "helper", "free")} | {"minutes": minutes(row)}
               for row in ordered]
    return {**ordered[0], "goal": goal, "options": display}


def helper_allowed(supply, room, name):
    """Recheck the proposed room and worker against the actual occupied bed."""
    actor = (supply.get("staff") or {}).get("people", {}).get(WORKER, {})
    mood = actor.get("mood")
    if (not name or actor.get("room") != room or not room.startswith("宿舍") or actor.get("duty")
            or type(mood) not in (int, float) or not 0 <= mood < 24):
        return False
    options = choices(supply, room)
    if not options:
        return False
    required = supply.get("dorm_goal", 24)
    return (base_policy.integer(required, 1, 24) and mood < required
            and select(options, mood, required)["helper"] == name)
