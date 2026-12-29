"""Rank two independent workshop counters and commit only the next checked bill."""

from collections import Counter
from math import ceil

from core.planners import workshop_padding as padding
from core.planners import workshop_recovery as recovery
from core.services import workshop_data

WORKER = padding.WORKER
LIMITS = {"因果": 40, "业报": 80}


def _prices(supply):
    """Derive replacement values only from fully priced, acyclic elite bills."""
    prices = dict(supply.get("drop_prices", {}))
    for _ in range(4):
        for name, bill in supply["recipes"].items():
            if "category" in bill or not bill["parts"].keys() <= prices.keys():
                continue
            cost = sum(prices[k] * n for k, n in bill["parts"].items())
            cost += prices.get("龙门币", 0) * bill["cost"]
            prices[name] = min(prices.get(name, cost), cost)
    return prices


def _counter_views(view, readings):
    for name, limit in LIMITS.items():
        before = readings.get(name, view.get("karma", {}).get(name))
        if type(before) is not int or not 0 <= before < limit:
            before = None
        yield {"name": name, "limit": limit, "before": before, "live": before is not None and name in readings,
               "target": "", "use": 0, "need": None, "hits": [], "value": None}


def _offers(supply, actor, meters, names, demand, prices, budget):
    """Compare conditional, useful output only. No stock is created by this quote."""
    scores, offers = {}, {}
    for name in names:
        effect = workshop_data.effect(actor, name, karma=supply.get("workshop_meters", {}))
        if not effect or "meter" not in effect or effect["cost"] > budget:
            continue
        meter = meters[effect["meter"]["name"]]
        pool = padding._useful(name, effect, demand)
        offers[name] = effect
        if not pool:
            continue
        value = sum(chance * prices.get(item, 0) for item, chance in pool.items())
        use = effect["mood"]
        score = value, use * sum(pool.values()), use
        if score <= scores.get(meter["name"], ()):
            continue
        scores[meter["name"]] = score
        before = meter["before"]
        hits = sorted(pool, key=lambda k: (-pool[k] * prices.get(k, 0), -pool[k], k))
        meter.update(target=name, hits=hits, use=use, value=round(value, 6) if value else None,
                     need=None if before is None else max(0, meter["limit"] - before - use))
    return offers, scores


def _surplus(supply, view, free, counts, causal):
    reserves = supply.get("karma_pad_reserves", {})
    spare = {k: max(0, (free or {}).get(k, 0) - n) for k, n in reserves.items()}
    if reserves:
        view["padding"] = {
            "worker": WORKER, "before": causal["before"], "live": causal["live"],
            "target": causal["target"], "need": causal["need"] or 0,
            "limit": supply["karma_pad_limit"], "used": supply.get("padded", 0), "note": "",
            "sources": [{"name": k, "stock": counts.get(k), "free": spare[k], "reserve": n}
                        for k, n in reserves.items()],
        }
    return spare


def _gold_prefix(supply, meter, offers, jobs, counts):
    """Hold back the selected gold recipe, use only complete, required T5 bills."""
    stock = Counter(counts)
    for order in supply["orders"]:
        stock.subtract(order["materials"])
    target = meter["target"]
    stock.subtract(supply["recipes"][target]["parts"])
    prefix = []
    steps = ceil(meter["need"] / 8)
    for name in sorted(offers, key=lambda k: k == target):
        if offers[name]["meter"]["name"] != "业报":
            continue
        parts = supply["recipes"][name]["parts"]
        n = min(steps - len(prefix), jobs[name] - int(name == target),
                min(max(0, stock[k]) // amount for k, amount in parts.items()))
        if n > 0:
            prefix.extend([name] * n)
            stock.subtract({k: amount * n for k, amount in parts.items()})
        if len(prefix) == steps:
            return prefix
    return []


def _path(supply, meter, effect, spare, counts, demand, prices, cash, project):
    """Fund the whole route from present stocks. Never synthesize a spare T5."""
    if not spare or meter["name"] != "因果" or not meter["need"] or cash < 0:
        return None
    groups, rules = padding.groups_for(supply, supply["karma_pad_reserves"], spare, counts, demand)
    if not groups:
        return None
    points = 39 - meter["before"]
    scheduled = None

    def fits(path):
        nonlocal scheduled
        # Inventory grouping is not a shift order. Trying the larger roll
        # first may start a break now instead of draining more mood before
        # sleep. A smaller roll first may fit today's remaining allowance.
        seen = set()
        for direction in (0, -1, 1):
            order = path if not direction else tuple(sorted(
                path, key=lambda k: (direction * rules[k]["mood"], rules[k]["cost"])))
            bills = [rules[key] for key in order]
            signature = tuple((b["mood"], b["cost"]) for b in bills)
            if signature in seen:
                continue
            seen.add(signature)
            if project(effect, bills) is not None:
                scheduled = order[0], bills
                return True
        return False

    # Try the exact zero-price, no-elite frontier first. Even a large depot
    # rarely needs the wider search in a transaction.
    free = {k: [row for row in rows if not row[3] and rules[k, row[0]].get("category") == "building"]
            for k, rows in groups.items() if not prices.get(k)}
    choice = padding._sequence(free, spare, prices, meter["need"], points, points, 0, accept=fits)
    if not choice:
        choice = padding._sequence(groups, spare, prices, meter["need"], points, points, cash, accept=fits)
    if not choice or scheduled is None:
        return None
    price = choice[0]
    if price and price >= (meter["value"] or 0) * (1 - effect["rate"] / 100):
        return None
    (source, name), bills = scheduled
    return source, name, bills, price


def choose(supply, view, people, current, ready, demands, goals, demand, free, counts, budget, cash):
    """Return the first operation. A wait keeps its real bill for priority selection only."""
    actor = people.get(WORKER) or {}
    mood, place = actor.get("mood"), actor.get("room") or ""
    meters = {m["name"]: m for m in _counter_views(view, supply.get("workshop_meters", {}))}
    result = view["relay"] = {
        "worker": WORKER, "mood": mood, "action": "normal", "target": "", "counter": "",
        "room": "", "required": 0, "shifts": 0, "next_at": None, "rate": None, "extra": 0,
        "meters": list(meters.values()),
    }
    spare = _surplus(supply, view, free, counts, meters["因果"])

    def finish(note, action="normal", name=None, effect=None, extra=None):
        result.update(action=action, note=note)
        view["notes"].append(note)
        if name:
            return rank, name, effect, extra

    rank = min(demands, default=None)
    if free is None or rank is None or not ready.intersection(demands[rank]):
        return finish("在先任务尚无原料齐备的配方，不为保底增加消耗。")
    in_bed = place.startswith("宿舍")
    if (actor.get("duty") or type(mood) not in (int, float) or not 0 <= mood <= 24
            or (place and not in_bed and current != WORKER)
            or (not in_bed and current != WORKER and actor.get("tired"))):
        return finish("九色鹿的岗位、心情或技能待核实，沿用正常加工顺序。")
    prices = _prices(supply)
    names = [name for name in demands[rank] if name in ready]
    offers, scores = _offers(supply, actor, meters, names, demand, prices, budget)
    coordinated = supply.get("growth_dorms", False)
    if not scores and coordinated and (in_bed or current == WORKER):
        from core.planners.workshop_budget import _pick

        # A real bill can still need the worker when no useful bonus remains.
        # Never turn this fallback into a discretionary padding request.
        if any(_pick(people, current, name, demand, False, {}, {}, prices)[0] for name in names):
            return finish("已有干员能完成所需加工，不为额外副产品安排换班。")
        for name, effect in offers.items():
            key = effect["meter"]["name"]
            if key not in scores:
                meters[key].update(target=name, use=effect["mood"])
                scores[key] = 0, 0, effect["mood"]
    if not scores:
        return finish("当前适用配方的副产品不能补缺或费用不足，不为保底调整宿舍。")
    waiting = in_bed and mood < 24 and not coordinated
    options = later = []
    if coordinated:
        from core.planners import workshop_dorm

        options = workshop_dorm.choices(supply, place)
        later = workshop_dorm.choices(supply, "") if in_bed else options
        bed = (options[0]["room"], options[0]["rate"]) if options else ("", None)
    else:
        bed = recovery.dorm(supply, place)
    due = recovery.cutoff(supply, rank, demands, goals)
    reserved = recovery.reserve(supply, rank, demands, goals)
    if in_bed and not bed[0]:
        return finish("九色鹿的宿舍名单待核实，不安排跨班。")

    def project(effect, bills, mandatory=()):
        # A fresh seat probe is impossible in the dorm. A registered short
        # rest may reserve enough morale to inspect the target and one pad,
        # but never authorizes either payment or an assumed counter value.
        hold = 0
        if coordinated and in_bed and not bills and not mandatory and effect["meter"]["name"] == "因果":
            prior = view.get("beds", {}).get(place, {}).get("required")
            if not prior and view.get("rest", {}).get("room") == place:
                prior = view["rest"]["required"]
            if (type(prior) is int and effect["mood"] < prior <= 24 and meters["因果"]["hits"]
                    and effect["meter"]["before"] is None and any(spare.values())):
                hold = prior
        plan = recovery.project(supply, bed, mood, waiting, due, effect, bills,
                                mandatory=mandatory, reserve=reserved, options=options, later=later, hold=hold)
        if hold and not plan:
            return recovery.project(supply, bed, mood, waiting, due, effect, bills,
                                    reserve=reserved, options=options, later=later)
        return plan

    # A second meter may be visible on the first screen. Otherwise the caller
    # probes its own recipe once. Historical data can never skip this step.
    order = sorted(scores, key=scores.get, reverse=True)
    for key in order:
        meter = meters[key]
        name = meter["target"]
        if not in_bed and mood >= meter["use"] and not meter["live"]:
            result.update(counter=key, target=name, required=meter["use"])
            if meter["before"] is not None and not supply.get("workshop_seat"):
                break  # Forecast the route, keeping the first payable bill unchanged.
            return finish(f"先核对{name}的{key}进度，再按两种保底的补缺价值排序。", "probe", name, offers[name])

    candidates = []
    for key in order:
        meter = meters[key]
        target = meter["target"]
        effect = offers[target]
        precursor, route, price, gold = None, None, 0, []
        # Count a required recipe on the same meter first. It is a normal
        # cultivation expense and never consumes the discretionary pad quota.
        plan = None
        if meter["need"] and key == "业报":
            gold = _gold_prefix(supply, meter, offers, demands[rank], counts)
            if gold:
                plan = project(effect, [], [offers[k] for k in gold])
            if plan:
                precursor = gold[0]
            else:
                gold = []
        elif meter["need"]:
            required = [k for k, q in offers.items()
                        if k != target and q["meter"]["name"] == key
                        and meter["before"] + q["mood"] < meter["limit"]
                        and q["cost"] + effect["cost"] <= budget and q["mood"] <= mood]
            for k in sorted(required, key=lambda k: (abs(meter["need"] - offers[k]["mood"]), k)):
                plan = project(effect, [], [offers[k]])
                if plan:
                    precursor = k
                    break
            if not precursor and (bed[0] or mood >= meter["need"] + meter["use"]):
                route = _path(supply, meter, effect, spare, counts, demand, prices, cash, project)
        plan = plan or project(effect, route[2] if route else [])
        if route:
            price = route[3]
        if not plan and (mood < meter["use"] or waiting):
            continue
        if mood < meter["use"] and not in_bed and current != WORKER:
            continue
        guaranteed = (meter["need"] == 0 or bool(route) or bool(gold)
                      or bool(precursor and offers[precursor]["mood"] >= meter["need"]))
        # Compare the actionable improvement, not the two raw meter numbers.
        # Avoid delaying an immediately useful order for an optional rest.
        rate = 1 if guaranteed else effect["rate"] / 100
        value, fallback, _ = scores[key]
        delayed = bool(plan and (waiting or mood < plan["required"]))
        score = (not delayed, value * rate - price, guaranteed, fallback * rate, -meter["use"])
        candidates.append((score, key, precursor, route, plan, len(gold)))
    if not candidates:
        return finish("没有可在截止前核实的恢复安排，保留余料并按正常排班加工。")
    _, key, precursor, route, plan, gold = max(candidates, key=lambda row: row[0])
    meter = meters[key]
    target = meter["target"]
    effect = offers[target]
    result.update(counter=key, target=target, required=meter["use"])
    if plan:
        result.update(plan)
    hits = "、".join(meter["hits"][:3])
    prefix = f"{key}优先留给{target}，副产品有机会补充{hits}。" if hits else f"只安排培养所需的{target}。"
    if waiting:
        return finish(prefix + f"等待九色鹿在{plan['room']}满心情后复核。", "wait", target, effect)
    if coordinated and plan and mood < plan["required"]:
        dorm = plan["dorm"]
        helper, room, goal = dorm["helper"], dorm["room"], dorm["goal"]
        if helper:
            prefix += f"核实空床后安排{helper}协助恢复。"
        note = prefix + f"九色鹿在{room}恢复到 {goal} 点心情后复核库存、计数和岗位。"
        action = "rest" if not in_bed else "assist" if helper else "wait"
        return finish(note, action, target, effect)
    if not meter["live"] and mood >= meter["use"]:
        return finish(prefix + "历史进度只用于预排，当班重新核实。", "probe", target, effect)
    if plan and mood < plan["required"]:
        return finish(prefix + f"先去{plan['room']}恢复心情，回岗后重新验仓和读数。", "rest", target, effect)
    if precursor:
        if gold:
            prefix += f"按未自然掉落估计，先完成 {gold} 批培养所需的高阶合成。"
        return finish(prefix + f"先做必需的{precursor}积累{key}。", "craft", precursor, offers[precursor])
    if route:
        source, name, bills, _ = route
        bill = bills[0]
        extra = {"parts": bill["parts"], "padding": {
            "target": target, "reserve": {source: supply["karma_pad_reserves"][source]}}}
        quote = workshop_data.effect(actor, name, parts=bill["parts"], karma=supply["workshop_meters"])
        if quote and workshop_data.valid_meter(quote.get("meter")) and quote["meter"]["name"] == "因果":
            return finish(prefix + f"先用{source} × {bill['parts'][source]}垫刀，逐批复核。", "pad",
                          name, quote, extra)
    note = ("本批可触发保底。" if meter["need"] == 0 else
            "只用必需的高阶合成积累业报。" if key == "业报" else "当前不额外垫刀，先完成所需加工。")
    return finish(prefix + note, "craft", target, effect)
