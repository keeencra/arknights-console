"""Arrange only the recipes already selected by the warehouse allocator."""

from collections import defaultdict, deque

from core.services import workshop_data

ROOM = "加工站"


def _seat(staff, view, actual):
    if actual:
        return actual["name"], actual["mood"]
    if view.get("restore"):
        name = view["restore"]["current"]
    else:
        names = staff.get("rooms", {}).get(ROOM, {}).get("staff", [])
        name = names[0] if len(names) == 1 else ""
    return name, staff.get("people", {}).get(name, {}).get("mood")


def _pick(people, current, product, demand, shortage, quotes, karma, prices):
    offers = []
    for name, op in people.items():
        mood = op.get("mood")
        place = op.get("room") or ""
        if op.get("tired") or op.get("duty"):
            continue
        if name != current and place and not (place.startswith("宿舍") and mood == 24):
            continue
        if name == current and mood is None:
            continue
        key = (name, product, bool(karma))
        if key not in quotes:
            quotes[key] = workshop_data.effect(op, product, karma=karma)
        effect = quotes[key]
        if not effect or mood is not None and mood < max(1, effect["mood"]):
            continue
        # Probability affects order and staff only. It cannot satisfy any bill.
        useful = sum(weight * prices.get(item, 1) for item, weight in effect["drops"].items()
                     if demand[item] > (effect.get("output", 1) if item == product else 0))
        rate = effect["rate"]
        meter = effect.get("meter") if karma is not None else None
        if meter and rate < 100:
            # Value progress only for picking the worker. Never book it as a drop.
            rate += (100 - rate) * meter["gain"] / meter["limit"]
        chance = rate * useful / 100
        probe = bool(meter and meter["before"] is None and current == name and useful)
        save_guarantee = bool(meter and rate == 100 and not useful)
        score = (effect["cost"] if shortage else 0, not probe, -chance, save_guarantee, -rate, effect["cost"],
                 effect["mood"], effect["conditional"], name != current, mood is None, -(mood or 0), name)
        offers.append((score, name, effect, chance))
    if not offers:
        return "", None, 0
    return min(offers, key=lambda x: x[0])[1:]


def roster(supply):
    staff = supply.get("staff") or {}
    people = {name: dict(op) for name, op in staff.get("people", {}).items()}
    current, mood = _seat(staff, supply["workshop"], supply.get("workshop_seat"))
    reserved = {o["operator"] for o in supply.get("work_items", ()) if o["kind"] == "training"}
    if supply.get("growth_dorms"):
        for record in supply.get("workshop", {}).get("beds", {}).values():
            reserved.update(n for n in record.get("current", ()) if n != "九色鹿")
    for edit in supply.get("originals", {}).values():
        reserved.update(edit.get("before", ()))
        reserved.update(edit.get("after", ()))
    for name in reserved - {current}:
        people.pop(name, None)
    if current in people:
        people[current].update(mood=mood, room=ROOM, tired=mood == 0)
    return current, people


def arrange(supply, ready, jobs, demands, purchases, fees, counts, buckets, *, free=None):
    from core.automation.growth_resources import LMD, rank_for

    view = {**supply["workshop"], "jobs": [], "notes": list(supply["workshop"]["notes"])}
    current, people = roster(supply)
    # Reservations for earlier, blocked jobs reduce capacity, never the reading
    # that a currently possible craft must match on the operator screen.
    observed = {name: op.get("mood") for name, op in people.items()}
    goals = {rank_for(supply, row, bool(buckets)): row for row in supply["orders"]}
    demand = purchases + jobs
    for name, rule in supply.get("conversions", {}).items():
        demand[name] += jobs[name] * (rule["output"] - 1)
    karma = None
    if supply.get("growth_karma"):
        karma = {**view.get("karma", {}), **supply.get("workshop_meters", {})}
        ending = "。" if "karma_pad_reserves" in supply else "，不额外垫刀。"
        view["notes"].append("因果与业报按各自计数核对。历史回执只供预排，付款前重新读取" + ending)
    money = counts.get(LMD, 0) - supply["lmd"] - supply["reserve"]
    limit = supply.get("workshop_limit", money)
    budget = min(money, limit)
    forced = None
    if supply.get("growth_karma_shifts") and karma is not None:
        from core.planners import workshop_relay

        forced = workshop_relay.choose(supply, view, people, current, ready, demands, goals, demand,
                                       free, counts, budget, money - sum(fees.values()))
        if dorm := view["relay"].get("dorm"):
            # A later bill must not break the recovery rate or the roster
            # that the current shift is about to verify.
            residents = supply["staff"]["rooms"][dorm["room"]]["staff"]
            for name in set(residents) | {dorm["helper"]}:
                if name and name != "九色鹿":
                    people.pop(name, None)
            if view["relay"]["action"] in ("rest", "wait", "assist"):
                people["九色鹿"]["tired"] = True
        karma = dict(supply.get("workshop_meters", {}))
    elif "karma_pad_reserves" in supply and karma is not None:
        from core.planners import workshop_padding

        forced = workshop_padding.choose(supply, view, people, current, ready, demands, goals,
                                         demand, free, counts, budget)
        if forced:
            # Only a live reading can introduce a new bill. Suppress historical
            # 100% quotes on a target that is still waiting for inspection.
            karma = dict(supply.get("workshop_meters", {}))
    first, assigned, quotes = {}, set(), {}
    total_mood = 0
    for rank in sorted(demands):
        remaining = demands[rank].copy()
        allocations = []
        if forced and forced[0] == rank and forced[3]:
            remaining[forced[1]] = 1
            fees[rank] += forced[2]["cost"]
        while remaining:
            extra = None
            if forced and forced[0] == rank:
                _, name, effect, extra = forced
                worker = "九色鹿"
                if view.get("relay", {}).get("action") in ("wait", "rest", "assist"):
                    worker, effect = "", None
                forced = None
            else:
                offers = []
                for name in remaining:
                    available = name in ready and name not in assigned
                    progress = karma if available or karma is None else {}
                    worker, effect, useful = _pick(people, current, name, demand, budget < sum(fees.values()),
                                                  quotes, progress, supply.get("drop_prices", {}))
                    # Prefer ready jobs whose by-products could remove another shortage.
                    score = (not available, effect is None, -useful if available else 0, len(offers))
                    offers.append((score, name, worker, effect))
                _, name, worker, effect = min(offers, key=lambda x: x[0])
            rule = effect if extra else supply["recipes"][name]
            unit = effect or workshop_data.recipe(name) or workshop_data.extra_recipe(name)
            if not unit or unit["cost"] not in (0, rule["cost"]):
                raise ValueError(f"无法核对{name}的加工规则。")
            use = unit["mood"]
            mood = people[worker].get("mood") if worker else None
            n = remaining[name]
            meter = unit.get("meter") if karma is not None else None
            if meter and meter["before"] is not None:
                # The next roll can preserve, consume or increase this counter.
                n = 1
                karma.pop(meter["name"], None)
                quotes.clear()
            old = current
            place = people[worker].get("room") if worker else ""
            if worker:
                if mood is None:
                    n = 1  # The picker must confirm even the first unit.
                    people[worker]["tired"] = True
                elif use:
                    n = min(n, int(mood // use))
                    people[worker]["mood"] = mood - use * n
                if current in people and current != worker:
                    people[current]["room"] = ""
                current = worker
                people[current]["room"] = ROOM
            price = unit["cost"]
            fees[rank] -= n * (rule["cost"] - price)
            total_mood += use * n
            can = (bool(extra) or name in ready) and name not in assigned
            detail = "先核对原料和岗位" if not can else "原料已齐，逐批复核"
            if not worker:
                detail = "等待复扫或干员恢复心情"
            elif mood is None:
                detail = "进驻前核实候选心情"
            if worker and worker != old:
                if place and place.startswith("宿舍"):
                    detail += f"，从{place}核实心情后回岗" if mood != 24 else f"，从{place}满心情回岗"
                if old and (people.get(old, {}).get("mood") or 0) < max(5, use):
                    detail += f"，核实空床后安排{old}休息"
            if meter:
                detail += "，开工前实读" + meter["name"]
            elif effect and effect["conditional"]:
                detail += "，未计入条件加成"
            if can and not supply.get("workshop_slots", 1):
                detail += "，今日加工件数已用完"
            elif can and price > limit:
                detail += "，超出今日剩余加工费额度"
            elif price > money and can:
                detail += "，待补足加工费"
            if can and worker:
                mood = observed[worker]
            row = {"name": name, "count": n, "priority": rank[0], "deadline": goals[rank].get("deadline"),
                   "kind": goals[rank]["kind"],
                   "cost": price, "worker": worker, "mood": mood, "use": use, "detail": detail,
                   "rate": effect["rate"] if effect else None, "skill": effect["skill"] if effect else "",
                   "ready": can and bool(worker) and price <= budget and supply.get("workshop_slots", 1) > 0}
            if "category" in rule:
                row.update({k: rule[k] for k in ("category", "parts", "output")})
            if extra:
                row.update(extra)
                row["detail"] = f"为{extra['padding']['target']}垫刀，" + detail
            if meter:
                row["meter"] = meter
            view["jobs"].append(row)
            allocations.append(row)
            first.setdefault(name, row)
            assigned.add(name)
            if not extra:
                demand[name] -= n * rule.get("output", 1)
            remaining[name] -= n
            if not remaining[name]:
                del remaining[name]
        if rank in buckets:
            buckets[rank]["processing"] = allocations
    view.update(morale=total_mood, fees=sum(fees.values()))
    view["notes"].append("概率仅用于选人和排序，副产品不预抵缺口。加工后按实收复扫仓库。")
    if any(not row["worker"] for row in view["jobs"]):
        view["notes"].append("可用心情或人员不足，等待复核后继续，不预支恢复量。")
    return view, first


def reconcile_fees(report):
    """Credit only matching, staffed fee waivers in the local combined shopping list."""
    view = report.get("workshop")
    if not view or not any(job["cost"] == 0 and "category" not in job for job in view["jobs"]):
        return

    def key(goal, name):
        return goal["priority"], goal.get("deadline"), goal["kind"], name

    pending = defaultdict(deque)
    for job in view["jobs"]:
        if "category" in job or "padding" in job:
            continue
        discount = 0
        if job["cost"] == 0 and job["worker"] and job["mood"] is not None:
            discount = workshop_data.recipe(job["name"])["cost"]
        pending[key(job, job["name"])].append((job["count"], discount))
    changes = []
    mismatch = False
    for target in report["targets"]:
        saving = 0
        for job in target["jobs"]:
            if workshop_data.extra_recipe(job["name"]):
                continue
            queue = pending[key(target, job["name"])]
            remaining = job["count"]
            while remaining and queue:
                count, discount = queue.popleft()
                units = min(remaining, count)
                saving += units * discount
                remaining -= units
                if count > units:
                    queue.appendleft((count - units, discount))
            mismatch |= remaining > 0
        row = next((r for r in target["materials"] if r["id"] == "4001"), None)
        mismatch |= saving > (row["required"] if row else 0)
        if row:
            changes.append((row, target["kind"], saving))
    if mismatch or any(pending.values()):
        view["notes"].append("本地备料与当前加工任务不同，备料清单按原价保留加工费。")
        return
    total = next((r for r in report["totals"] if r["id"] == "4001"), None)
    if not total or not (saved := sum(n for _, _, n in changes)):
        view["notes"].append("免加工费人选的心情待核实，备料清单暂按原价计算。")
        return
    available = total["available"]
    for row, kind, amount in changes:
        total[kind] -= amount
        row["required"] -= amount
        if available is not None:
            row["available"] = available
            row["gap"] = max(0, row["required"] - available)
            available = max(0, available - row["required"])
    total["required"] -= saved
    if total["available"] is not None:
        total["gap"] = max(0, total["required"] - total["available"])
    view["notes"].append(f"备料清单已按当前排班预计减免 {saved:,} 龙门币，提交前逐件核价。")
