"""Project workshop breaks without crediting future morale, stock or payment grants."""

from datetime import timedelta
from math import ceil

from core.planners.daily_budget import MARGIN, local, reset
from core.planners.workshop_padding import CHECK_SECONDS, WORKER

CHECK = timedelta(seconds=CHECK_SECONDS)


def dorm(supply, place):
    """Pick the fastest verified bed. Do not assume any furniture or skill bonus."""
    waiting = place.startswith("宿舍")
    candidates = []
    for name, room in (supply.get("staff") or {}).get("rooms", {}).items():
        if not name.startswith("宿舍") or room.get("limit") != 5:
            continue
        level = room.get("level")
        crew = room.get("staff")
        if (type(level) is not int or not 1 <= level <= 5 or not isinstance(crew, list)
                or len(set(crew)) != len(crew) or len(crew) > 5):
            continue
        if waiting:
            if name != place or WORKER not in crew:
                continue
        elif len(crew) == 5 or WORKER in crew or name in supply.get("workshop_shifted", ()):
            continue
        candidates.append((level, name))
    if not candidates:
        return "", None
    level, name = min(candidates, key=lambda item: (-item[0], item[1]))
    return name, (15 + level) / 10


def cutoff(supply, rank, demands, goals):
    """A later order with an earlier deadline also constrains discretionary delay."""
    deadlines = []
    for key, goal in goals.items():
        if key < rank or not goal.get("deadline"):
            continue
        seconds = sum(row.get("seconds", 0) for row in supply.get("work_items", ())
                      if row.get("priority", 0) <= key[0])
        others = sum(sum(rows.values()) for earlier, rows in demands.items() if earlier <= key) - 1
        deadlines.append(local(goal["deadline"]) - MARGIN - timedelta(seconds=seconds) - CHECK * others)
    return min(deadlines, default=None)


def reserve(supply, rank, demands, goals):
    """Ring-fence the current cultivation group and all tasks due today."""
    now = supply.get("workshop_now")
    last = max([rank, *(r for r, g in goals.items()
                        if now and g.get("deadline") and local(g["deadline"]) <= reset(now))])
    slots = cost = 0
    for key, jobs in demands.items():
        if key <= last:
            slots += sum(jobs.values())
            cost += sum(n * supply["recipes"][name]["cost"] for name, n in jobs.items())
    return slots, cost


def project(supply, bed, mood, waiting, deadline, target, bills, *, mandatory=(), reserve=(0, 0),
            options=(), later=(), hold=0):
    """Dry-run each break and game-day allowance. Reserve a payable final batch.

    Each extra batch leaves enough mood to finish the real target immediately
    if a subsequent scan invalidates the rest of the sequence. A new game day's
    allowance is projected only when a required dorm stay actually spans reset.
    """
    now = supply.get("workshop_now")
    if now is None:
        return None
    room, rate = bed
    at = now
    slots, fees = supply.get("workshop_slots", 0), supply.get("workshop_limit", 0)
    pads = supply.get("karma_pad_limit", 0) - supply.get("padded", 0)
    sleeps, first, dorm_plan = 0, None, None
    required = 24 if waiting else target["mood"] + (bills[0]["mood"] if bills else 0)
    if mandatory and not waiting:
        required = mandatory[0]["mood"]
    required = max(required, hold)
    # Earlier mandatory jobs are already counted in cutoff. They use real
    # morale and fees, but no discretionary batches or ingredients.
    if deadline:
        deadline += CHECK * len(mandatory)
    jobs = [*bills, *mandatory, target]
    occupied, assigned = {}, {}
    for index, paid in enumerate(jobs):
        extra = index < len(bills)
        use = paid["mood"] + (target["mood"] if extra else 0)
        if index == 0:
            use = max(use, hold)
        if waiting or mood < use:
            if not rate or not room:
                return None
            goal = 24
            if options:
                from core.planners.income_budget import shift
                from core.planners.workshop_dorm import select

                # A shift may use each room once. A helper remains in the
                # selected dorm until restoration, never in two beds at once.
                period = shift(at)
                available = [r for r in (later if sleeps else options)
                             if occupied.get(r["room"]) != period and
                             (not r["helper"] or assigned.get(r["helper"], r["room"]) == r["room"])]
                if not available:
                    return None
                goal = use
                if len({r["room"] for r in available}) == 1 and extra:
                    # Avoid spending the only bed on half a guaranteed run.
                    goal = max(goal, min(24, sum(job["mood"] for job in jobs[index:])))
                selected = select(available, mood, goal)
                occupied[selected["room"]] = period
                rate = selected["rate"]
                if selected["helper"] and selected["helper"] not in assigned:
                    assigned[selected["helper"]] = selected["room"]
                    at += CHECK
                if dorm_plan is None:
                    dorm_plan = selected
                    if index == 0:
                        required = goal
            due = at + timedelta(minutes=ceil((goal - mood) * 60 / rate))
            if due >= reset(at):
                slots = supply.get("workshop_cap", slots)
                fees = supply.get("workshop_fee_cap", fees)
                pads = supply.get("karma_pad_limit", 0)
            first = first or due
            sleeps += 1
            at, mood, waiting = due, goal, False
        if at + CHECK > reset(at) - MARGIN:
            return None
        if slots < 1 or fees < paid["cost"]:
            return None
        if extra:
            if (pads <= 0 or slots <= max(1, reserve[0])
                    or fees - paid["cost"] < max(target["cost"], reserve[1])):
                return None
            pads -= 1
        fees -= paid["cost"]
        mood -= paid["mood"]
        slots -= 1
        at += CHECK
        if deadline and at > deadline:
            return None
    if dorm_plan:
        room, rate = dorm_plan["room"], dorm_plan["rate"]
    return {**({"dorm": dorm_plan} if dorm_plan else {}),
            "room": room if sleeps else "", "rate": rate if sleeps else None,
            "required": required, "shifts": sleeps, "next_at": first.isoformat() if first else None,
            "extra": len(bills)}
