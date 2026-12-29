"""Price only previously authorized supply alternatives, from the same inventory scan."""

from collections import defaultdict
from itertools import combinations

from core.automation import growth_resources, training_supply
from core.planners.drop_cost import EPS, Cover, Route, compare, subtract

# Bound work in the claim transaction even with a fully expanded roster.
MAX_SPLITS = 4


def _routes(supply, choices, rows, feedback, opportunities, now):
    by_stage = defaultdict(list)
    for row in rows:
        by_stage[row["stage_id"]].append(row)
    for option in choices:
        rates, samples = {}, {}
        for row in by_stage.get(option.get("stage_id"), ()):
            name = row["name"]
            if (row["stage"] != option["stage"] or row["cost"] != option["cost"]
                    or name not in option["drops"] or row["item_id"] != supply["item_ids"].get(name)
                    or row["times"] < 100 or row["quantity"] <= 0):
                continue
            xp = supply["record_xp"].get(name)
            key = growth_resources.EXP if xp else name
            average = feedback.material(option, row) if feedback else row["quantity"] / row["times"]
            rates[key] = rates.get(key, 0) + (xp or 1) * average
            samples[key] = min(samples.get(key, row["times"]), row["times"])
        if rates:
            if feedback and option.get("activity_id") and option.get("gain"):
                source = next((r for r in opportunities.values()
                               if r["activity"]["id"] == option["activity_id"]), None)
                if source:
                    estimate = feedback.currency({**source, "kind": "event"}, option, now)
                    if estimate:
                        # An incomplete estimated coin never pays for a whole pack.
                        option = {**option, "gain": int(estimate["gain"])}
            yield Route(option, rates, samples)


def _variants(supply, choices, counts, offers, base, cover):
    """Keep one authoritative allocation for inventory reservations and workshop jobs."""
    yield base
    if not supply["recipes"]:
        return
    products = [job["name"] for job in base["training"]["jobs"]
                if "padding" not in job and job["name"] in cover.unit and job["name"] not in offers]
    if not products:
        return
    # Include the all-direct option even when the plan has many independent recipes.
    sets = {tuple(products)}
    for n in range(1, min(len(products), MAX_SPLITS) + 1):
        sets.update(combinations(products[:MAX_SPLITS], n))
    for direct in sorted(sets):
        yield training_supply.allocate(supply, choices, counts, offers=offers,
                                       direct_drops=direct, compare=True)
    for job in base["training"]["jobs"]:
        name = job["name"]
        if (name in products[:MAX_SPLITS] and job["count"] > 1
                and any(counts.get(part, 0) for part in job["parts"])):
            yield training_supply.allocate(supply, choices, counts, offers=offers,
                                           direct_drops={name}, partial=name, compare=True)


def _gaps(report, cover):
    gaps = report["training"]["farm_gaps"]
    priced = {k: n for k, n in gaps.items() if k in cover.unit}
    return priced, {k: n for k, n in gaps.items() if k not in priced}


def _candidate(r, supply, choices):
    return next(opt for opt in choices if opt["stage"] == r["stage"] and opt.get("event") == r.get("event")
                and opt.get("activity_id") == r.get("activity_id")
                and opt["cost"] == r["cost"] and any(
                    (growth_resources.EXP if name in supply["record_xp"] else name) in r["materials"]
                    for name in opt["drops"]
                ))


def _choose(p, supply, choices, counts, offers, spent, base, cover, benefits):
    """Use only the earliest eligible priority for the first run, then value shared drops."""
    rank = base["growth_ranks"].get("farm")
    if rank is None:
        return base, []
    _, fixed = _gaps(base, cover)
    results = []
    for report in _variants(supply, choices, counts, offers, base, cover):
        ranks = report["growth_ranks"]
        if ranks.get("farm") != rank:
            continue
        gaps, unpriced = _gaps(report, cover)
        # Never make a route look cheaper by dropping a requirement without
        # a sample, charging unpriced LMD fees, or skipping a closed family.
        if fixed != unpriced or not gaps:
            continue
        focus = {name for name in gaps if ranks["gaps"][name] == rank}
        if not focus:
            continue
        options = compare(cover, gaps, focus, benefits, p.growth_event_limit - spent, p.growth_event_reserve)
        if options:
            results.append((options[0]["expected_sanity"], report["training"]["fees"], report, options))
    if not results:
        return base, []
    _, _, report, options = min(results, key=lambda result: result[:2])
    # Display the cheapest continuation per distinct first stage.
    per_stage = {}
    for _, _, _, rows in results:
        for row in rows:
            key = row["stage"], row.get("activity_id")
            if key not in per_stage or row["expected_sanity"] < per_stage[key]["expected_sanity"]:
                per_stage[key] = row
    best = options[0]
    report["choice"] = _candidate(best, supply, choices)
    report["reason"] = (
        f"P{rank[0]} · {'、'.join(best['materials'])}优先选 {best['stage']}，单场 {best['cost']} 理智。"
        + growth_resources.manual_note(report["training"]["manual_gaps"])
    )
    others = [r for k, r in per_stage.items() if k != (best["stage"], best.get("activity_id"))]
    return report, [best, *sorted(others, key=lambda r: r["expected_sanity"])[:5]]


def _without_shop(name, cover, supply, choices, counts, offers):
    """Compare ingredient, direct and partial routes when valuing a finished pack."""
    regular = training_supply.allocate(supply, choices, counts, offers=offers)
    selected, missing = _gaps(regular, cover)
    if name not in cover.unit:
        return selected, missing
    best = cover.first_cost(selected)
    for partial in (None, name):
        plan = training_supply.allocate(supply, choices, counts, offers=offers,
                                        direct_drops={name}, partial=partial)
        priced, fixed = _gaps(plan, cover)
        cost = cover.first_cost(priced)
        if cost is not None and (not fixed and missing or fixed == missing and (best is None or cost < best)):
            selected, missing, best = priced, fixed, cost
    return selected, missing


def _exchange_value(cover, gaps, row, supply, choices, counts, offers):
    """Marginal cost avoided by one pack. No credit for material beyond the gap."""
    name, offer = row["name"], row["activity"]
    xp = supply["record_xp"].get(name)
    key = growth_resources.EXP if xp else name
    amount = offer["pack"] * (xp or 1)
    if name in supply["recipes"]:
        # The shop offers a finished product. Price the missing ingredients
        # using two normal allocations, before and after one whole pack.
        other = {k: v for k, v in offers.items() if k != name}
        gaps, fixed = _without_shop(name, cover, supply, choices, counts, other)
        held = counts | {name: counts[name] + amount}
        rest, pending = _without_shop(name, cover, supply, choices, held, other)
        if fixed != pending:
            return None
    else:
        if gaps.get(key, 0) < amount:
            return None
        rest = subtract(gaps, {key: amount})
    before = cover.first_cost(gaps)
    after = cover.first_cost(rest)
    if before is None or after is None:
        return None
    # For the first top-up run count useful co-drops toward other remaining
    # needs, never the units already covered by the proposed purchase.
    savings = {}
    for route in cover.routes:
        if route.stage.get("activity_id") == offer["id"]:
            remaining = cover.first_cost(subtract(rest, route.yields))
            if remaining is not None and remaining + EPS < after:
                savings[route.stage["stage"]] = round(min(route.stage["cost"], after - remaining), 5)
    return {"alternative": round(max(0, before - after), 5), "co_drops": savings}


def _shops(report, cover, supply, choices, counts, offers):
    gaps, _ = _gaps(report, cover)
    specials = report["training"].get("special", [])
    # Stay inside each rank and retain the positions of factory and red orders.
    slots = defaultdict(list)
    for i, row in enumerate(specials):
        if "activity" in row:
            value = _exchange_value(cover, gaps, row, supply, choices, counts, offers)
            if value is not None:
                row["economy"] = value
                rank = tuple(report["growth_ranks"]["special"][row["name"]])
                slots[rank].append(i)
    for indexes in slots.values():
        ranked = sorted((specials[i] for i in indexes),
                        key=lambda r: -r["economy"]["alternative"] / r["activity"]["price"])
        for i, row in zip(indexes, ranked, strict=True):
            specials[i] = row


def plan(p, supply, choices, counts, offers, spent, statistics, *, opportunities=None, feedback=None, now=None):
    """Rebuild on preview, after a scan, and under the transaction authorizing each claim."""
    if (supply.get("conversions") or supply.get("growth_karma")) and statistics["state"] == "ready":
        routes = list(_routes(supply, choices, statistics["rows"], feedback, opportunities or offers, now))
        supply = {**supply, "drop_prices": Cover(routes).unit,
                  "resource_routes": [r for r in routes if r.stage["stage"].startswith(("CA-", "PR-"))]}
    base = training_supply.allocate(supply, choices, counts, offers=offers, compare=True)
    report, candidates = base, []
    message = "未核实完整库存或没有待刷缺口。"
    if statistics["state"] != "ready":
        message = "未取得有效样本，沿用原选关规则。"
    elif "growth_ranks" in base:
        benefits = (offers if opportunities is None else opportunities).copy()
        cover = Cover(list(_routes(supply, choices, statistics["rows"], feedback, benefits, now)))
        for name, xp in supply["record_xp"].items():
            if name in benefits:
                benefits[name] = {**benefits[name], "unit": growth_resources.EXP, "multiplier": xp}
        report, candidates = _choose(p, supply, choices, counts, offers, spent, base, cover, benefits)
        _shops(report, cover, supply, choices, counts, offers)
        if candidates:
            message = "比较首场及后续补缺所需的预计理智。只计有样本的缺口，每场回仓重算。"
            if report["training"]["jobs"]:
                message += "已计入预留库存和待合成的原料缺口。"
        elif base["training"]["farm_gaps"]:
            message = "在先缺口缺少可比的授权关卡样本，沿用原选关规则。"
    if not p.growth_income:
        report.get("growth_ranks", {}).pop("gaps", None)
    report["penguin"] = {k: v for k, v in statistics.items() if k != "rows"}
    report["efficiency"] = {"message": message, "candidates": candidates}
    if candidates:
        best = candidates[0]
        report["efficiency"].update(stage=best["stage"], expected_sanity=best["expected_sanity"])
    return report
