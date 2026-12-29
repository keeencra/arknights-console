"""Inventory requirements outside ordinary workshop recipes for a combined budget."""

from collections import Counter, defaultdict

from core.planners.training import catalog, item_name
from core.services.items import MATERIAL_IDS, item_of

LMD = item_name("4001")
EXP = item_name("exp")
CATALYST = "32001"
RED_PRICES = {"芯片助剂": 90, "模组数据块": 120}


def special_sources(p, dual_parts):
    sources = {name: "red" for name in p.growth_red_items}
    sources.update(dict.fromkeys(p.growth_event_items, "event"))
    if p.growth_factory:
        sources.update({item_name(key): "factory" for key in dual_parts})
    return sources


def manifest(materials, totals, reserve, exp_reserve, has_recipes):
    """Only physical items are scanned. Bind conversions to the same supply digest."""
    ids = {name: MATERIAL_IDS[name] for name in materials}
    records, dual_parts = {}, {}
    db = catalog()
    if reserve or totals["4001"] or has_recipes:
        ids[LMD] = "4001"
    if exp_reserve or totals["exp"]:
        rates = db["records"]
        if set(rates) != {"2001", "2002", "2003", "2004"} or not all(
            type(v) is int and v > 0 for v in rates.values()
        ):
            raise ValueError("作战记录经验换算表异常，暂停备料。")
        for key, rate in rates.items():
            ids[item_name(key)] = key
            records[item_name(key)] = rate
    for key in totals:
        if key in ("4001", "exp") or item_of(key).group == "material":
            continue
        item = item_of(key)
        if item.group not in ("book", "chip", "mod"):
            raise ValueError(f"暂无法核对培养费用 {key}，暂停备料。")
        ids[item.name] = key
        if item.group == "chip" and key.endswith("3"):
            parts = db["recipes"].get(key)
            if parts != {key[:-1] + "2": 2, CATALYST: 1} or not all(
                type(v) is int for v in parts.values()
            ):
                raise ValueError(f"{item.name} 的制造配方异常，暂停备料。")
            dual_parts[key] = parts.copy()
            ids.update({item_name(part): part for part in parts})
    return {
        "resources": True,
        "exp_reserve": exp_reserve,
        "names": list(ids),
        "item_ids": ids,
        "record_xp": records,
        "dual_parts": dual_parts,
    }


def _shortages(demand, stock):
    """Assign the available balance once, in priority and plan order."""
    for rank, target in sorted(demand.items()):
        paid = min(stock, target)
        stock -= paid
        if paid < target:
            yield rank, target - paid


def rank_for(supply, order, timed):
    secondary = int(order["kind"] != supply["first"])
    if not timed:
        return order["priority"], secondary
    deadline = order.get("deadline")
    minute = int("".join(c for c in deadline if c.isdigit())) if deadline else 10**12
    return order["priority"], minute, secondary


def requirements(supply, counts, fees, buckets):
    """Reserve direct costs and components of only the still missing dualchips."""
    needs = defaultdict(Counter)
    for order in supply["orders"]:
        rank = rank_for(supply, order, buckets is not None)
        for key, amount in order["item_costs"].items():
            if item_of(key).group != "material":
                needs[key][rank] += amount
    if fees:
        needs["4001"].update(fees)
    reserves = {"4001": supply["reserve"], "exp": supply["exp_reserve"]}
    if "mod_unlock_token" in needs:
        reserves["mod_unlock_token"] = supply["module_block_reserve"]
    for key, reserve in reserves.items():
        if reserve:
            # The reserve is unavailable even to the first step using this balance.
            fallback = min(buckets) if buckets else (supply["priority"], 1)
            needs[key][min(needs[key], default=fallback)] += reserve

    # A dualchip already in stock needs neither a pack nor a catalyst. Its components
    # can be acquired separately, but cannot stand in for the finished item.
    for dual, parts in supply["dual_parts"].items():
        stock = counts.get(item_name(dual))
        if stock is None:
            continue
        for rank, gap in _shortages(needs[dual], stock):
            for part, amount in parts.items():
                needs[part][rank] += gap * amount
    return needs


def rows(supply, counts, fees, *, buckets=None, processing=None):
    """Yield a stock row, first uncovered priority, and manual-only flag per resource."""
    needs = requirements(supply, counts, fees, buckets)
    for name in processing or {}:
        needs.setdefault(supply["item_ids"][name], Counter())

    for key, demand in needs.items():
        name, target = item_name(key), sum(demand.values())
        if processing and name in processing:
            delta, gaps = processing[name]
            gap = sum(gaps.values())
            if buckets is not None:
                for rank, amount in gaps.items():
                    if amount:
                        buckets[rank]["gaps"][name] += amount
            rank = min((r for r in gaps if gaps[r]), default=None)
            yield {"name": name, "stock": counts[name], "target": target + delta, "gap": gap}, rank, False
            continue
        if key == "exp":
            rates = supply["record_xp"]
            stock = (
                sum(counts[k] * rate for k, rate in rates.items())
                if rates.keys() <= counts.keys() else None
            )
        else:
            stock = counts.get(name)
        gap = None if stock is None else max(0, target - stock)
        rank = next(_shortages(demand, stock))[0] if gap else None
        if buckets is not None and gap:
            for group, amount in _shortages(demand, stock):
                buckets[group]["gaps"][name] += amount
        manual = key in supply["dual_parts"] or key == CATALYST or item_of(key).group == "mod"
        yield {"name": name, "stock": stock, "target": target, "gap": gap}, rank, manual


def manual_note(gaps):
    if not gaps:
        return ""
    detail = "、".join(f"{name} × {qty}" for name, qty in gaps.items())
    note = f"需手动补齐 {detail}。"
    if any(name.endswith("双芯片") for name in gaps):
        note += "双芯片需在制造站生产，备齐芯片组和助剂后仍需核对成品。"
    return note
