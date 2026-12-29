"""Translate the same inventory allocation used by the claim into a dated forecast."""

from collections import Counter
from datetime import timedelta
from math import ceil

from core.automation import growth_resources, stage_calendar
from core.planners import work_budget
from core.planners.daily_budget import MARGIN, TICK, Calendar, local, reset
from core.planners.daily_exchange import Exchanges
from core.planners.drop_cost import EPS, Cover, compare
from core.planners.monthly_card import game_date


def reachable(choices, notice, now, energy, p):
    """Never wait past event closure if recovery alone cannot fund the first run."""
    if energy["available"] is None or energy["capacity"] is None or p.expiring_medicine:
        return choices
    ends = {(e["id"], r["stage"]): local(r["end"]) - MARGIN
            for e in notice["events"] for r in e["stages"]}
    return [r for r in choices if r["cost"] + p.sanity_reserve <= max(
        energy["available"], min(energy["capacity"], energy["available"] +
                                 (ends[r["activity_id"], r["stage"]] - local(now)) // TICK),
    )]


def natural_only(plan):
    """Do not spend a bottle if today's entire funded plan fits without it."""
    return bool(plan and plan["status"] == "planned" and plan["days"] and plan["expected_sanity"]
                and plan["days"][0]["runs"] and not plan["days"][0]["medicine"])


def defer(s, plan):
    """Only a live cross-day grant may defer work to another game day."""
    from core.automation import growth_rest

    if (not plan or plan["status"] != "planned" or not getattr(s, "growth_until", None)
            or not plan["days"] or plan["days"][0]["runs"] or not plan["expected_sanity"]):
        return False
    due = reset(local(plan["as_of"]))
    next_day = next((local(r["day"]).replace(hour=4) for r in plan["days"][1:] if r["runs"]), None)
    if not next_day or next_day >= local(s.growth_until):
        return False
    growth_rest._schedule(s, due, "本游戏日倒排场次已完成，保留理智，04:00 重新验仓")
    return True


def check_detail(s, supply, choices, token, stage):
    """A first live reading can turn an unknown forecast into a safe wait."""
    from core.automation import growth_rest, material_policy, rotation
    from core.automation.ledger import identity
    from core.automation.safety import SafetyViolationError

    now = rotation.utc_now()
    scan = s.ledger.material_scan(s.account)
    if not scan or scan["token"] != token or scan["used"]:
        raise SafetyViolationError("重新倒排时战前库存已经变化。")
    p = s.account.autopilot.daily
    report = material_policy.analyze(
        p, choices, scan["counts"], supply, now=now, ledger=s.ledger, owner=identity(s.account),
        closed=s.ledger.closed_resources(s.account, game_date(now)),
        spent=s.ledger.daily_usage(s.account, game_date(now))["special"]["event"],
    )
    s.growth_forecast = report.get("schedule")
    if (report["choice"] or {}).get("stage") != stage:
        growth_rest._schedule(s, now + timedelta(minutes=1), "实测理智或开放时间改变选关，重新核对")
        return True
    return defer(s, s.growth_forecast)


def _name(order):
    if order["kind"] == "modules":
        return order["operator"] + " · " + order["step"].split(" · ")[0]
    return order["operator"]


def goals(orders):
    result, seen = [], set()
    for order in orders:
        name = _name(order)
        stamp = order.get("deadline")
        key = name, order["priority"], stamp
        if key not in seen:
            seen.add(key)
            result.append({"name": name, "priority": order["priority"],
                           "deadline": local(stamp).isoformat() if stamp else None})
    return result


def empty(orders, now, reserve, message, energy=None):
    targets = goals(orders)
    dated = [g for g in targets if g["deadline"]]
    if not dated:
        return None
    now = local(now)
    first = dated[0]
    return {
        "as_of": now.isoformat(), "deadline": first["deadline"], "priority": first["priority"],
        "targets": [g["name"] for g in dated if g["priority"] == first["priority"]
                    and g["deadline"] == first["deadline"]],
        "goals": targets, "reserve": reserve,
        "status": "overdue" if local(first["deadline"]) <= now else "unknown", "message": message,
        "available": (energy or {}).get("available"), "capacity": (energy or {}).get("capacity"),
        "shortfall": None, "expected_sanity": None, "notes": [], "days": [],
    }


def paid_report(account, ledger, now, order):
    from core.automation.ledger import identity

    p = account.autopilot.daily
    owner = identity(account) if account.autopilot.expected_uid else None
    energy, _ = ledger.growth_calendar_context(owner, now, p)
    history = energy["work"]
    task = work_budget.active(order, history)
    message = "专精已付款，倒计时结束后核实结训，无需再次备料。"
    plan = empty([order], now, p.sanity_reserve, message, energy)
    finish = local(task["finish"]) if task["finish"] else None
    if finish and finish > local(now) and plan["status"] != "overdue":
        plan["status"] = "risk" if finish > local(order["deadline"]) else "planned"
    elif not finish or finish <= local(now):
        plan["message"] = "专精已付款，等待核实结训，不重复支付。"
    plan.update(expected_sanity=0, shortfall=0, work={
        "rooms": [work_budget.room_info(history, "training", 0)], "tasks": [task],
        "latest_supply": None, "finish": task["finish"],
    })
    if p.growth_staff:
        from core.planners.staff_budget import Rota
        from core.services import growth_staff

        rota = Rota(p, {"staff": growth_staff.snapshot(account, ledger.data_dir, now)})
        rota.active(task, now)
        plan["work"]["staff"] = rota.describe([task])
    return {"rows": [], "choice": None, "choices": [], "current_day": False, "at": None,
            "source": "本号专精回执", "reason": plan["message"], "schedule": plan}


def context(db, owner, now, p):
    from core.automation import daily_policy, growth_energy, work_history

    energy = growth_energy.read(db, owner, now, p)
    energy["work"] = work_history.read(db, owner, now, p)
    has_actions = db is not None and owner and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='actions'").fetchone()
    u = daily_policy.usage(db if has_actions else None, owner, game_date(now), now)
    energy["work"]["shifted"] = u["base"]["rooms"]
    energy["base"] = u["base"]
    today = {
        "runs": min(daily_policy.growth_remaining(p, u), p.material_runs - u["combat"]["material_farm"]),
        "doses": p.growth_medicine_limit - u["combat"]["expiring_medicine"],
        "training": u["training_steps"], "mission": u["module_runs"],
        "craft": u["crafted"], "fees": u["craft_lmd"], "event": u["special"]["event"],
        "padded": u["padded"],
        "factory": u["special"]["factory"], "red": u["special"]["red"],
    }
    return energy, today


def _timeline(timeline, now, end, work):
    # Later tiers cannot buy earlier delivery by stealing resources reserved
    # for higher priorities. Bring the earlier work forward where necessary.
    result, due = [], None
    last = max((i for i, b in enumerate(timeline) if b["deadline"] and (
        b["gaps"] or b["craft"] or b.get("work"))), default=-1)
    work.protect(timeline[:last + 1])
    for bucket in reversed(timeline):
        if bucket["deadline"] and (bucket["gaps"] or bucket["craft"] or bucket.get("work")):
            stamp = local(bucket["deadline"])
            # Only an expired target rolls forward. A derived start of "now"
            # leaves no time for a material run, even if the target is hours away.
            if stamp <= now:
                stamp = reset(now)
            due = min(due, stamp) if due else stamp
        if due:
            cutoff = min(end, due)
            if bucket.get("work"):
                due = work.reserve(bucket, cutoff)
                cutoff = min(cutoff, due)
            result.append((bucket, cutoff))
    return reversed(result)


def _windows(p, calendar, events, closed, notices):
    event_slots = {(e["id"], s["stage"]): (local(s["start"]), local(s["end"]) - MARGIN)
                   for e in events for s in e["stages"]}
    cache = {}

    def windows(option, due):
        stage, cid = option["stage"], option.get("activity_id")
        key = stage_calendar.family(stage) or (stage if cid else "story"), cid, due
        if key not in cache:
            result = {}
            for i, slot in enumerate(calendar.days):
                start = slot.start
                finish = min(slot.end, due, reset(slot.start) - MARGIN)
                if start >= finish:
                    continue
                if cid:
                    if (cid, stage) not in event_slots:
                        continue
                    opens, ends = event_slots[cid, stage]
                    start, finish = max(start, opens), min(finish, ends)
                else:
                    status = stage_calendar.status(p, stage, start, closed if not i else (), notices)
                    if status and not status["open"]:
                        start = local(status["next_at"])
                    weekday = (start - timedelta(hours=4)).isoweekday()
                    if status and start < finish and weekday not in status["weekdays"]:
                        # A temporary opening can close between two game-day resets.
                        scope = "chips" if status["family"].startswith("PR-") else "supplies"
                        ranges = ([(p.growth_open_from, p.growth_open_until)] if p.growth_open_from
                                  else [(w["start"], w["end"]) for w in notices if w["scope"] in (scope, "both")])
                        stop = max((local(b) for a, b in ranges if local(a) <= start < local(b)), default=start)
                        finish = min(finish, stop - MARGIN)
                if start < finish:
                    result[i] = (start, finish)
            cache[key] = result
        return cache[key]
    return windows


def _advice(day, text):
    # Equal-sized orders in different tiers must each be counted.
    day.actions.append(text)


def _actions(cal, p, groups, training, today, end_days, notes, exchange, names, relay=None):
    """Quota-bounded follow-ups. Never assume a shop balance or make up a paid order."""
    used = [Counter(today) if not i else Counter() for i in range(len(cal.days))]
    jobs = {j["name"]: j for j in training["jobs"]}
    stock = exchange.stock.copy()
    credited = Counter()
    for (index, i), purchases in exchange.packs.items():
        for name, n in purchases.items():
            source = exchange.offers[name]
            row = source["activity"]
            spent = n * row["price"]
            used[i]["event"] += spent
            credited[index, source.get("unit", name)] += n * row["pack"] * source.get("multiplier", 1)
            end_days[index] = max(i, end_days[index])
            _advice(cal.days[i], f"实收活动币并核价后换 {name} × {n * row['pack']}（{spent} 活动币）")
            notes.add(f"{source['shop']} 至 {local(row['shop_end']):%m-%d %H:%M}，按整包和实有余币核对。")
    blocked = False
    previous = 0
    wake_day = None
    if relay and relay["target"]:
        _advice(cal.days[0], relay["note"])
        if relay["next_at"]:
            wake = local(relay["next_at"])
            wake_day = next((i for i, slot in enumerate(cal.days) if slot.start <= wake < slot.end), None)
            if wake_day is not None:
                bed = relay.get("dorm")
                condition = f"心情达到 {bed['goal']} 点再回岗" if bed else "满心情再回岗"
                _advice(cal.days[wake_day], f"{wake:%m-%d %H:%M} 复核{relay['room']}九色鹿心情、"
                        f"{relay['counter']}和{relay['target']}缺口，{condition}")
            else:
                notes.add(f"九色鹿预计 {wake:%m-%d %H:%M} 复核，已超出本次倒排范围。")
    for index, (bucket, due) in enumerate(groups):
        finish = end_days[index]
        for job in training.get("special", ()):
            name = job["name"]
            key = growth_resources.EXP if name.endswith("作战记录") else name
            if key not in bucket["gaps"]:
                continue
            source, kind = job.get("activity"), job["kind"]
            if source:
                limit = min(due, local(source["shop_end"]) - timedelta(minutes=1))
                notes.add(f"{job['shop']} 至 {local(source['shop_end']):%m-%d %H:%M}，按整包和实有余币核对。")
                pack, price = source["pack"], source["price"]
                unit = exchange.offers[name].get("multiplier", 1)
                remaining = max(0, bucket["gaps"][key] - credited[index, key])
                amount = min(job["gap"] // pack, remaining // (pack * unit), stock[name])
                for i, slot in enumerate(cal.days):
                    if slot.start >= limit or amount <= 0:
                        break
                    buy = min(amount, (p.growth_event_limit - used[i]["event"]) // price)
                    if buy > 0:
                        _advice(slot, f"核价后可换 {name} × {buy * pack}（{buy * price} 活动币）")
                        used[i]["event"] += price * buy
                        credited[index, key] += buy * pack * unit
                        amount -= buy
                        stock[name] -= buy
            elif kind != "factory":  # Work already reserves each chip against station time and daily limits.
                _advice(cal.days[0], f"核对{'红票' if kind == 'red' else '活动币'}余额与 {name} 兑换缺口")
        batches = bucket.get("processing") or [
            {"name": name, "count": n, "cost": jobs[name]["cost"]} for name, n in bucket["craft"].items()
        ]
        for batch in batches:
            name, n, price = batch["name"], batch["count"], batch["cost"]
            if (relay and relay["action"] in ("rest", "wait", "assist") and relay["target"] == name
                    and not batch.get("worker") and wake_day is not None):
                finish = max(finish, wake_day)
            for i in range(finish, len(cal.days)):
                slot = cal.days[i]
                if slot.start >= due:
                    break
                count = min(n, p.craft_limit - used[i]["craft"])
                if price:
                    count = min(count, (p.craft_lmd_limit - used[i]["fees"]) // price)
                if count > 0:
                    text = f"{'合成' if p.material_craft else '手动合成'} {name} × {count}"
                    if "category" in batch or "padding" in batch:
                        action = "转换" if batch.get("category") == "chip" else "合成"
                        part, = batch["parts"]
                        amount = count * batch["parts"][part]
                        text = f"{action} {name} × {count * batch.get('output', 1)}（{count} 批，用{part} × {amount}）"
                        if pad := batch.get("padding"):
                            text = f"为{pad['target']}垫刀 · " + text
                    if "worker" in batch:
                        text += (f" · {batch['worker'] or '待换班'} · 心情 {batch['use'] * count}"
                                 f" · 加工费 {price * count:,} 龙门币")
                        blocked |= not batch["worker"]
                    _advice(slot, text)
                    used[i]["craft"] += count
                    used[i]["fees"] += count * price
                    n -= count
                    finish = i
                if not n:
                    break
            blocked |= bool(n)
        previous = max(previous, finish)
        goals = "、".join(names[tuple(bucket["rank"])])
        action = "核对培养材料"
        if p.growth_auto_train:
            action = "备齐后按工序推进" if bucket.get("work") else "备齐后培养"
        when = f"（{local(bucket['deadline']):%m-%d %H:%M} 截止）" if bucket["deadline"] else ""
        _advice(cal.days[previous], f"P{bucket['rank'][0]} · {goals}{when} · {action}")
    if blocked:
        notes.add("截止前的合成、加工费或制造额度可能不足。")
    return blocked


def _distribute(cal, groups, routes, windows, report, exchange, notes):
    """Value shared drops once, carrying only projected surplus between deadlines."""
    surplus = Counter()
    unknown, expected, cut = set(), 0, False
    first = report.get("choice")
    for index, (bucket, due) in enumerate(groups):
        gaps = Counter(bucket["gaps"])
        for k in list(gaps):
            used = min(gaps[k], surplus[k])
            gaps[k] -= used
            surplus[k] -= used
        candidates = [r for r in routes if not gaps.keys().isdisjoint(r.yields) and windows(r.stage, due)]
        while any(n > EPS for n in gaps.values()):
            cover = Cover(candidates)
            priced = {k: v for k, v in gaps.items() if k in cover.unit and v > EPS}
            if not priced:
                break
            options = compare(cover, priced, set(priced), exchange.eligible(cal.now),
                              max(exchange.limits), exchange.reserve)
            if not options:
                break
            chosen = options[0]
            if first and report.get("growth_ranks", {}).get("farm") == bucket["rank"]:
                chosen = next((r for r in options if r["stage"] == first["stage"]
                               and r.get("activity_id") == first.get("activity_id")), chosen)
                first = None
            route = next(r for r in candidates if r.stage["stage"] == chosen["stage"]
                         and r.stage.get("activity_id") == chosen.get("activity_id"))
            option = route.stage
            runs = min(ceil((priced[k] - EPS) / gain) for k, gain in route.yields.items() if k in priced)
            spans = [(i, *span) for i, span in windows(option, due).items()]
            if chosen.get("shop_credit") and runs > 1:
                # Reprice this route after the first payable pack. Its reward can
                # remove the very material that would have justified another run.
                runs = 1
            # An earlier assignment can consume only the matching activity's window.
            placed = {**option, "_bucket": index}
            n = cal.place(placed, runs, spans)
            if n < runs:
                candidates.remove(route)
            if n:
                expected += n * option["cost"]
                if option.get("activity_id"):
                    notes.add(f"{option['stage']} 只排在活动开放时段，最迟 {spans[-1][2]:%m-%d %H:%M} 前复核。")
                for name, gain in route.yields.items():
                    left = gaps[name] - n * gain
                    surplus[name] += max(0, -left)
                    gaps[name] = max(0, left)
                if option.get("activity_id"):
                    for day, _, finish in spans:
                        plays = cal.days[day].plays
                        if plays and plays[-1][2] is placed:
                            exchange.apply(option, day, index, plays[-1][3], gaps, cover, exchange.eligible(finish))
        for name, n in gaps.items():
            if n <= EPS:
                continue
            prices = [r.stage["cost"] * ceil((n - EPS) / r.yields[name]) for r in routes if name in r.yields]
            if prices:
                expected += min(prices)
                cut = True
            elif not any(name in bucket["gaps"] and job["name"] == name and job["kind"] == "factory"
                         for job in report["training"].get("special", ())):
                unknown.add(name)
    if unknown:
        notes.add("缺少可核实的场均收益或需先核价、手动补齐：" + "、".join(sorted(unknown)) + "。")
    if cut:
        notes.add("有缺口无法排入开放时段或剩余场次，预估费用包含未排入的部分。")
    return None if unknown else expected, cut


def _today(cal, groups, eligible, report):
    """Prefer the earliest closing play in today's slots, within the chosen farm rank."""
    current = report.get("choice")
    rank = report.get("growth_ranks", {}).get("farm")
    if not current or not rank:
        return
    valid = {(r["stage"], r.get("activity_id")): r for r in eligible}
    for start, finish, placed, _ in sorted(cal.days[0].plays, key=lambda row: row[1]):
        if placed.get("_mission") or groups[placed["_bucket"]][0]["rank"] != rank or start > cal.now:
            continue
        key = placed["stage"], placed.get("activity_id")
        if key not in valid:
            continue
        if valid[key] == current:
            return
        report["choice"] = valid[key]
        report["reason"] = (f"P{rank[0]} · 今日先刷 {key[0]}，{finish:%m-%d %H:%M} 前复核。"
                            + growth_resources.manual_note(report["training"]["manual_gaps"]))
        if efficiency := report.get("efficiency"):
            efficiency["message"] = "以下为单场及后续理智比较，实际选关还考虑今日可用时段。"
        return


def _work_items(work, supply, timeline, training):
    buckets = {tuple(b["rank"]): b for b in timeline}
    for bucket in timeline:
        for job in training.get("special", ()):
            if job["kind"] == "factory" and bucket["gaps"].get(job["name"]):
                work.add(bucket, work_budget.factory(bucket, job["name"], work.history))
    for order in supply.get("work_items", ()):
        rank = growth_resources.rank_for(supply, order, True)
        bucket = buckets.setdefault(rank, {"rank": list(rank), "deadline": order.get("deadline"),
                                          "gaps": Counter(), "craft": Counter()})
        if "mission" in order:
            work.add(bucket, work_budget.mission(order, work.history), order["mission"])
        elif "active" in order:
            work.add(bucket, work_budget.active(order, work.history))
        else:
            work.add(bucket, work_budget.mastery(order))
    timeline = [buckets[rank] for rank in sorted(buckets)]
    work.arrange(supply, timeline)
    return timeline


def schedule(p, supply, report, now, energy, today, routes, offers, closed, notices, *, eligible=(), counts=None):
    now = local(now)
    orders = [*supply["orders"], *(r for r in supply.get("work_items", ()) if "active" in r)]
    orders.sort(key=lambda r: growth_resources.rank_for(supply, r, True))
    plan = empty(orders, now, p.sanity_reserve, "等待本号完整库存，再倒排每日补缺。", energy)
    timeline = report["training"].pop("timeline", None)
    if not plan:
        return plan
    incomplete = timeline is None
    if p.growth_income:
        from core.planners.income_budget import projection

        production = projection(p, supply, report, counts or {}, now, energy.get("base", {}))
        plan["income"] = report["income"] = production.view
    if incomplete and not supply.get("work_items"):
        return plan
    work_policy, history = p, energy.get("work", {})
    if p.growth_multi and (station := report.get("factory_station")):
        work_policy = p.model_copy(update={"growth_station": station})
        seen = next((r for r in supply["income"]["rooms"]
                     if r["station"] == station and r["product"] != "龙门商法"), None)
        if seen and seen.get("idle") and seen.get("at"):
            room = {"at": local(seen["at"]), "state": "idle", "free_at": None}
            history = {**history, "rooms": {**history.get("rooms", {}), "factory": room}}
    work = work_budget.Work(work_policy, history, today, now)
    timeline = _work_items(work, supply, timeline or [], report["training"])
    pending = {tuple(b["rank"]) for b in timeline if b["deadline"] and (b["gaps"] or b["craft"] or b.get("work"))}
    active = [o for o in orders if growth_resources.rank_for(supply, o, True) in pending]
    if active:
        # A paid or fully stocked target must not force early spending on later goals.
        focus = empty(active, now, p.sanity_reserve, "", energy)
        plan.update({key: focus[key] for key in ("deadline", "priority", "targets")})
    stamps = [local(o["deadline"]) for o in active]
    last = max(stamps, default=reset(now))
    cal = Calendar(now, last if last > now else reset(now), p, energy, today)
    notes = set()
    if last > cal.end:
        notes.add("本次只展开未来 90 个游戏日，较远的目标滚动重算。")
    if len(cal.days) > p.growth_days:
        notes.add(f"计划超出本次最多 {p.growth_days} 个游戏日的授权，超出部分仅供试算。")
    windows = _windows(p, cal, report.get("activity", {}).get("events", []), closed, notices)
    groups = list(_timeline(timeline, now, cal.end, work))
    if incomplete:
        if view := work.describe(groups, cal, notes):
            plan["work"] = view
            plan["notes"] = ["仅试排已知工序，仓库未核实前无法确认备料和完工时间。", *sorted(notes)]
        return plan
    work.book(groups, cal)
    arrivals = {}
    if p.growth_income:
        groups, arrivals = production.project(report, groups)
        days = {game_date(day.start): day for day in cal.days}
        for item in production.actions:
            at = local(item["at"])
            if slot := days.get(game_date(at)):
                _advice(slot, f"{at:%H:%M} P{item['priority']} · {item['room']} · {item['detail']}")
    benefits = {name: ({**source, "unit": growth_resources.EXP, "multiplier": supply["record_xp"][name]}
                       if name in supply["record_xp"] else source) for name, source in offers.items()}
    exchange = Exchanges(p, benefits, today, cal.days)
    expected, blocked = _distribute(cal, groups, routes, windows, report, exchange, notes)
    expected = None if work.unknown_cost or expected is None else expected + work.sanity
    if expected != 0:
        if not cal.known:
            notes.add("当前理智或自然恢复上限待核实，不能判断截止前能否补齐。")
        if p.expiring_medicine and not energy["medicines"]:
            notes.add("尚无当前可核实的药剂批次，未计入可用理智。")
    rows, shortage = cal.finish(windows)
    _today(cal, groups, eligible, report)
    end_days = [0] * len(groups)
    for index, at in arrivals.items():
        end_days[index] = list(days).index(game_date(at))
    for i, slot in enumerate(cal.days):
        for _, _, option, _ in slot.plays:
            if not option.get("_mission"):
                end_days[option["_bucket"]] = max(i, end_days[option["_bucket"]])
    names = {}
    for order in orders:
        rank = growth_resources.rank_for(supply, order, True)
        names.setdefault(rank, {})[_name(order)] = None
    blocked |= _actions(cal, p, groups, report["training"], today, end_days, notes, exchange, names,
                        report.get("workshop", {}).get("relay"))
    if view := work.describe(groups, cal, notes):
        plan["work"] = view
        blocked |= work.risk
    plan.update(days=rows, notes=sorted(notes), expected_sanity=expected,
                shortfall=shortage if expected is not None and not blocked else None)
    if not active:
        plan.update(status="ready", message="限期目标所需库存已备齐，无需再为这些目标刷取。", shortfall=0)
    elif min(stamps) <= now:
        plan.update(status="overdue", message="有目标已逾期，保留原优先级并继续补缺。")
    elif blocked or shortage:
        plan.update(status="risk", message="有目标可能赶不上截止时间，将按优先级尽力补缺。")
    elif work.unknown:
        plan.update(status="unknown", message="工时、任务进度或设施空档待核实，当前计划仅供试算。")
    elif expected is None or (not cal.known and expected > 0):
        plan.update(status="unknown", message="先核对余额、库存和可用来源，未核实部分不按零计算。")
    else:
        plan.update(status="planned", message="按开放时间和可恢复理智倒排，每场回仓后重新计算。")
    return plan
