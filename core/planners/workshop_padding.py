"""Allocate one measured causality roll. Speculative products never enter the bill."""

from collections import defaultdict
from itertools import product

from core.planners.daily_budget import MARGIN, local, reset
from core.services import workshop_data
from core.services.items import ITEMS, MATERIAL_IDS

WORKER = "九色鹿"
# Allow time for a fresh warehouse visit, meter reading and receipt per batch.
# This is a deadline guard, not an estimate of game production speed.
CHECK_SECONDS = 120


def recipes(reserves):
    from core.automation.training_supply import recipe

    for (name, source), bill in workshop_data.padding_recipes().items():
        if source in reserves:
            yield source, name, bill
    for source in sorted(reserves):
        key = MATERIAL_IDS.get(source)
        if not key or key[-1] not in "12":
            continue
        name = ITEMS[str(int(key) + 1)][0]
        rule = recipe(name)
        quote = workshop_data.recipe(name)
        if rule and quote and rule["parts"].keys() == {source} and quote["mood"] in (1, 2):
            yield source, name, {**rule, **quote}


def extend(policy, manifest):
    reserves = dict(sorted(policy.karma_pad_reserves.items()))
    ids = manifest["item_ids"]
    required = set(ids)
    keys = {name: key for key, (name, _, _) in ITEMS.items()}
    for source, name, _ in recipes(reserves):
        ids[source] = keys[source]
        ids[name] = keys[name]
    ids["龙门币"] = "4001"
    manifest.update(names=list(ids), karma_pad_reserves=reserves, karma_pad_limit=policy.karma_pad_limit,
                    padding_only=sorted(ids.keys() - required))


def _options(items, stock, points, slots, money):
    """Enumerate one source together so alternatives cannot spend the same piece twice."""
    # Carbon has at most three alternatives. Limit the range even on a full depot.
    ranges = [range(min(stock // n, slots, points // gain) + 1) for _, n, gain, _, _ in items]
    for amounts in product(*ranges):
        count = sum(amounts)
        if count > slots:
            continue
        units = sum(x * item[1] for x, item in zip(amounts, items, strict=True))
        gain = sum(x * item[2] for x, item in zip(amounts, items, strict=True))
        fee = sum(x * item[3] for x, item in zip(amounts, items, strict=True))
        if units > stock or gain > points or fee > money:
            continue
        path = tuple(name for x, (name, *_) in zip(amounts, items, strict=True) for _ in range(x))
        # A natural bonus consumes the batch but does not advance the meter.
        # Compare expected attempts in units of 1/171. This represents both
        # 20/19 (5% bonus) and 10/9 (10%) exactly, independent of grouping.
        expected = sum(x * round(171 / (1 - item[4] / 100)) for x, item in zip(amounts, items, strict=True))
        yield gain, count, fee, units, expected, path


def _sequence(groups, free, prices, need, points, slots, money, *, accept=None):
    """Bounded inventory knapsack. Optional shift scheduling may reject an infeasible path."""
    if need > points or need > slots * 4 or slots <= 0 or money < 0:
        return None
    # Any larger overshoot can drop at least one whole recipe.
    points = min(need + 3, points)
    states = {(0, 0, 0): (0.0, 0, 0, 0, ())}
    for source, items in groups.items():
        # For the same progress and slots, lower cost and fewer ingredients
        # dominate. This also bounds work for a full 0 to 36 point comparison.
        options = {}
        for gain, count, fee, units, expected, path in _options(items, free[source], points, slots, money):
            key = gain, count, fee
            value = (units, expected, path)
            if key not in options or value < options[key]:
                options[key] = value
        following = {}
        for (gain, n, fee), (price, elite, tries, used, path) in states.items():
            for (more, count, cost), (units, expected, additions) in options.items():
                key = gain + more, n + count, fee + cost
                if key[0] > points or key[1] > slots or key[2] > money:
                    continue
                value = (round(price + units * prices.get(source, 0) + cost * prices.get("龙门币", 0), 10),
                         elite + (units if source in MATERIAL_IDS else 0), tries + expected,
                         used + units, path + tuple((source, name) for name in additions))
                if key not in following or value < following[key]:
                    following[key] = value
        # For equal gain and count, a cheaper plan with no higher replacement
        # cost or elite consumption dominates regardless of later ingredients.
        states, best = {}, {}
        for key in sorted(following):
            value = following[key]
            if key[:2] not in best or value[:2] < best[key[:2]]:
                states[key] = value
                best[key[:2]] = value[:2]
    # Preserve unpriced elite ingredients, then LMD and attempts. Excess points
    # carry over after the guaranteed batch. Never cross 40 on an extra roll.
    candidates = ((round(price, 8), elite, fee, tries / 171, gain, used, path)
                  for (gain, _, fee), (price, elite, tries, used, path) in states.items()
                  if gain >= need)
    if accept is None:
        return min(candidates, default=None)
    return next((row for row in sorted(candidates) if accept(row[-1])), None)


def _useful(name, quote, demand):
    return {item: chance / 100 for item, chance in quote["drops"].items()
            if demand[item] > (quote.get("output", 1) if item == name else 0)}


def _spare_slots(supply, rank, demands, goals):
    """Keep room for every earlier bill and for later deadlines before reset."""
    now = supply.get("workshop_now")
    if not now:
        return 0
    end = reset(now)
    last = max([rank, *(r for r, g in goals.items() if g.get("deadline") and local(g["deadline"]) <= end)])
    required = sum(sum(rows.values()) for key, rows in demands.items() if key <= last)
    until_reset = (end - now - MARGIN).total_seconds() // CHECK_SECONDS
    slots = min(supply.get("workshop_slots", 0), int(until_reset)) - required
    for key, goal in goals.items():
        if key < rank or not goal.get("deadline"):
            continue
        # The last verification and training action still have to fit, even if
        # another goal needs farming but has no workshop row of its own.
        seconds = (local(goal["deadline"]) - now - MARGIN).total_seconds()
        seconds -= sum(row.get("seconds", 0) for row in supply.get("work_items", ())
                       if row.get("priority", 0) <= key[0])
        batches = sum(sum(rows.values()) for earlier, rows in demands.items() if earlier <= key)
        slots = min(slots, int(seconds // CHECK_SECONDS) - batches)
    return slots


def groups_for(supply, reserves, spare, counts, demand):
    """Only observed surpluses, after the entire cultivation bill has been reserved."""
    level = (supply.get("staff") or {}).get("rooms", {}).get("加工站", {}).get("level")
    groups, rules = defaultdict(list), {}
    for source, name, bill in recipes(reserves):
        if not spare[source] or demand[name] or name not in counts:
            continue
        if level and bill["mood"].bit_length() > level and name not in ("碳素", "碳素组"):
            continue
        quantity = bill["parts"][source]
        if quantity <= spare[source]:
            groups[source].append((name, quantity, bill["mood"], bill["cost"], bill["rate"]))
            rules[source, name] = bill
    return groups, rules


def choose(supply, view, people, current, ready, demands, goals, demand, free, counts, money):
    """Select an existing order to inspect, a required precursor, or ONE funded extra roll."""
    reserves = supply["karma_pad_reserves"]
    spare = {k: max(0, (free or {}).get(k, 0) - n) for k, n in reserves.items()}
    actor = people.get(WORKER) or {}
    mood = actor.get("mood")
    live = supply.get("workshop_meters", {}).get("因果")
    before = live if live is not None else view.get("karma", {}).get("因果")
    if type(before) is not int or not 0 <= before < 40:
        before = None
    status = view["padding"] = {
        "worker": WORKER, "before": before, "live": before is not None and live == before,
        "target": "", "need": 0,
        "limit": supply["karma_pad_limit"], "used": supply.get("padded", 0),
        "sources": [{"name": k, "stock": counts.get(k), "free": spare[k], "reserve": n}
                    for k, n in reserves.items()],
    }

    def finish(note, selected=None):
        status["note"] = note
        view["notes"].append(note)
        return selected

    if free is None:
        return finish("余料或培养库存待核实，不安排垫刀。")
    rank = min(demands, default=None)
    if rank is None or not ready.intersection(demands[rank]):
        return finish("在先培养任务没有原料齐备的配方，不垫刀。")
    place = actor.get("room") or ""
    if (actor.get("tired") or actor.get("duty") or not mood or not 0 < mood <= 24
            or place and WORKER != current and not (place.startswith("宿舍") and mood == 24)):
        return finish("九色鹿的岗位或心情不适合垫刀，保留余料。")

    offers = {}
    prices = supply.get("drop_prices", {})
    for name in demands[rank]:
        if name not in ready:
            continue
        effect = workshop_data.effect(actor, name, karma={"因果": live})
        if (effect and effect.get("meter", {}).get("name") == "因果" and mood >= effect["mood"]
                and money >= effect["cost"]):
            offers[name] = effect
    if not offers:
        return finish("当前批次没有可用的因果配方或心情与费用不足。")
    # Conditional value of a hit. Unpriced pools use rarity and the chance of
    # covering an outstanding item, never a made-up sanity price.
    pools = {name: _useful(name, effect, demand) for name, effect in offers.items()}
    values = {name: (sum(prob * prices.get(item, 0) for item, prob in pool.items()),
                     sum(pool.values()) * offers[name]["mood"]) for name, pool in pools.items()}
    target = max(offers, key=lambda name: (*values[name], offers[name]["mood"]))
    if not any(values[target]):
        return finish("当前可加工配方的副产品不能补缺，跳过额外垫刀。")
    pool = pools[target]
    useful = sorted(pool, key=lambda k: (-pool[k] * prices.get(k, 0), -pool[k], k))
    hits = "、".join(useful[:3]) + ("等" if len(pool) > 3 else "")
    view["notes"].append(f"{target}的副产品有机会减少{hits}的缺口。保底不能指定品种。")
    use = offers[target]["mood"]
    need = 0 if before is None else max(0, 40 - use - before)
    status.update(target=target, need=need)
    selected = (rank, target, offers[target], None)
    if before is None:
        return finish(f"优先核对{target}的因果进度，实读前不消耗余料。", selected)
    if not need:
        if not status["live"]:
            return finish(f"历史因果预计足够，先核实进度再加工{target}。", selected)
        return finish(f"因果已够，优先加工{target}，副产品品种以实收为准。", selected)

    # Prefer a genuine, equally urgent bill as a precursor. It consumes no
    # discretionary allowance. Even this step is replanned after every receipt.
    precursors = [k for k, q in offers.items() if k != target and q["mood"] + use <= mood
                  and q["mood"] + before < 40 and q["cost"] + offers[target]["cost"] <= money]
    if precursors:
        part = min(precursors, key=lambda k: (abs(need - offers[k]["mood"]), values[k]))
        if not status["live"]:
            return finish(f"按历史因果预计可先做必需的{part}，现场核实后再决定顺序。", selected)
        return finish(f"先完成必做的{part}积累因果，再复核{target}，不占垫刀额度。",
                      (rank, part, offers[part], None))

    slots = min(status["limit"] - status["used"], _spare_slots(supply, rank, demands, goals))
    capacity = min(int(mood) - use, 39 - before)
    # Finish the job we just inspected if extra work is uneconomic. Swapping
    # away now would invalidate the reading and lead to another probe next run.
    if slots <= 0 or capacity < need:
        return finish("今日额度、截止前时间或可用心情不足以完成垫刀和目标，直接按培养计划加工。", selected)
    groups, rules = groups_for(supply, reserves, spare, counts, demand)
    sequence = _sequence(groups, spare, prices, need, capacity, slots,
                         money - sum(supply["recipes"][k]["cost"] * n
                                     for rows in demands.values() for k, n in rows.items()))
    if not sequence:
        return finish("扣除培养、保留量和加工费后无法完整垫到目标，保留余料。", selected)
    price, _, fee, _, gain, _, path = sequence
    if price and price >= values[target][0] * (1 - offers[target]["rate"] / 100):
        return finish("垫刀材料与费用的预计补回理智不低于保底增益，保留余料。", selected)
    source, name = path[0]
    bill = rules[source, name]
    if not status["live"]:
        return finish(f"按历史因果预排，{target}前预计垫刀 {len(path)} 批，先用{source} × "
                      f"{bill['parts'][source]}，共需心情 {gain}、加工费 {fee} 龙门币。实读后重新安排。", selected)
    effect = workshop_data.effect(actor, name, karma={"因果": live}, parts=bill["parts"])
    if (not effect or not workshop_data.valid_meter(effect.get("meter"))
            or effect["meter"]["name"] != "因果" or effect["mood"] != bill["mood"]):
        return finish("垫刀配方与九色鹿技能不匹配，跳过。", selected)
    pad = {"target": target, "reserve": {source: reserves[source]}}
    note = (f"为{target}垫刀，预计 {len(path)} 批、心情 {gain}、加工费 {fee} 龙门币。"
            f"先用{source} × {bill['parts'][source]}，每批按实际因果和库存重算。")
    return finish(note, (rank, name, effect, {"padding": pad, "parts": bill["parts"]}))
