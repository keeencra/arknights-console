"""Inventory-safe chip and training-summary batches for one cultivation scan."""

from collections import Counter
from datetime import date, timedelta

from core.planners.daily_budget import local
from core.planners.drop_cost import Cover
from core.planners.monthly_card import game_date
from core.planners.training import item_name
from core.services import workshop_data
from core.services.items import ITEMS

BOOKS = tuple(item_name(str(key)) for key in (3301, 3302, 3303))


def extend(p, manifest):
    """Bind just the reachable input types. Do not recurse into a reverse chip trade."""
    if p.growth_karma:
        manifest["growth_karma"] = True
        if p.growth_karma_shifts:
            manifest["growth_karma_shifts"] = True
            if p.growth_dorms:
                manifest["growth_dorms"] = True
    if not (p.growth_book_craft or p.growth_chip_convert):
        return
    ids = manifest["item_ids"]
    keys = {name: key for key, (name, group, _) in ITEMS.items() if group in ("book", "chip")}
    formulas = {}
    pending = list(ids)
    while pending:
        product = pending.pop()
        rule = workshop_data.extra_recipe(product)
        if not rule or product in formulas:
            continue
        book = rule["category"] == "book"
        if not (p.growth_book_craft if book else p.growth_chip_convert):
            continue
        formulas[product] = {k: rule[k] for k in ("cost", "parts", "category", "output")}
        for name in rule["parts"]:
            ids[name] = keys[name]
            if book:
                pending.append(name)
    if formulas:
        ids[item_name("4001")] = "4001"  # Verify even a zero fee against the actual balance.
        manifest.update(names=list(ids), conversions=formulas)


def _books(gaps, spare, slots, cover, mood, chance):
    """Compare complete book chains using the shared drops of the same CA run."""
    low, mid, high = BOOKS
    d1, d2, d3 = (gaps[k] for k in BOOKS)
    direct = cover.first_cost(+gaps)
    for top in range(min(slots, d3) + 1):
        middle = d2 + max(0, top * 3 - spare[mid])
        for lower in range(min(slots - top, middle) + 1):
            used = lower * mood[0] + top * mood[1]
            if used > mood[2]:
                continue
            inputs = max(0, lower * 3 - spare[low])
            rest = +Counter({low: d1 + inputs, mid: middle - lower, high: d3 - top})
            price = cover.first_cost(rest)
            if direct is None:
                if inputs or middle - lower > d2:
                    continue  # No reliable comparison. Never farm speculative inputs.
                gain = (3 * top + d2 - rest[mid], 0)
            elif price is not None:
                # Only the first immediately payable roll can replace a whole
                # further run. The unmodified gaps still fund the fallback.
                expected = price
                for item, batches, part in ((mid, lower, low), (high, top, mid)):
                    if batches and spare[part] >= 3 and rest[item] and chance[item]:
                        with_hit = cover.first_cost(rest - Counter({item: 1}))
                        if with_hit is not None:
                            expected = min(expected, price - chance[item] * (price - with_hit))
                price = expected
                gain = (0, direct - expected)
            else:
                continue
            yield lower + top, used, gain, (lower, top, rest, direct, price)


def _chips(options, gaps, rank, slots, morale, cover):
    """One state per consumed batch and morale count. Different PR pairs do not share drops."""
    states = {(0, 0): (0, 0.0, ())}
    for name, limit, cost in options:
        size = sum(amount for key, amount in gaps[name].items() if key >= rank)
        before = cover.first_cost({name: size})
        prices = {}
        for n in range(1, min(slots, limit, size // 2) + 1):
            after = cover.first_cost(+Counter({name: size - 2 * n}))
            prices[n] = (2 * n, 0.0) if before is None else (0, before - after)
        following = states.copy()
        for (total, mood), (unpriced, saved, batches) in states.items():
            for n, (units, value) in prices.items():
                key = total + n, mood + n * cost
                if key[0] > slots or key[1] > morale:
                    break
                candidate = (unpriced + units, saved + value, (*batches, (name, n)))
                if key not in following or candidate[:2] > following[key][:2]:
                    following[key] = candidate
        states = following
    return states


def _select(chips, books, slots, morale):
    """Maximize covered unsampled demand, then measured savings, then minimize work."""
    best = None
    for count, cost, (units, value), choice in books:
        for (used, mood), (unknown, saved, batches) in chips.items():
            if count + used > slots or cost + mood > morale:
                continue
            score = (unknown + units, round(saved + value, 7), -used - count, -mood - cost)
            if best is None or score > best[0]:
                best = score, batches, saved, choice
    return best[1:]


def _capacity(supply, due):
    # At most one full day's worth of choices per rolling comparison.
    cap = supply.get("workshop_cap", 50)
    if not due or "workshop_day" not in supply:
        return 50
    day = game_date(local(due) - timedelta(seconds=1))
    extra = max(0, (date.fromisoformat(day) - date.fromisoformat(supply["workshop_day"])).days)
    return min(50, supply.get("workshop_slots", cap) + extra * cap)


def _morale(supply):
    """Use only staff who can actually be picked for the workshop."""
    from core.planners.workshop_budget import roster

    current, people = roster(supply)
    available = []
    for name, actor in people.items():
        room = actor.get("room") or ""
        mood = actor.get("mood")
        if actor.get("duty") or actor.get("tired"):
            continue
        if name != current and room and not (room.startswith("宿舍") and mood == 24):
            continue
        if mood is None or mood > 0:
            available.append((actor, mood))
    return available


def allocate(supply, counts, buckets, processing, jobs, ready, job_rank):
    """Return per-resource changes and the remaining stage gaps by rank."""
    from core.automation import growth_resources

    needs = growth_resources.requirements(supply, counts, {}, buckets or None)
    formulas = supply["conversions"]
    names = sorted(set(formulas).union(*(f["parts"] for f in formulas.values())))
    spare, gaps, delta = Counter(), {}, Counter()
    for name in names:
        demand = needs[supply["item_ids"][name]]
        spare[name] = max(0, counts[name] - sum(demand.values()))
        gaps[name] = Counter(dict(growth_resources._shortages(demand, counts[name])))
    ranks = {growth_resources.rank_for(supply, o, bool(buckets)): o.get("deadline") for o in supply["orders"]}
    cover = Cover(supply.get("resource_routes", ()))
    notes = []
    people = _morale(supply)
    remaining = sum(mood if mood is not None else 2 for _, mood in people)
    level = ((supply.get("staff") or {}).get("rooms", {}).get("加工站") or {}).get("level")
    spent = 0
    _, mid, high = BOOKS
    chance = Counter()
    karma = None
    if supply.get("growth_karma"):
        karma = {**supply["workshop"].get("karma", {}), **supply.get("workshop_meters", {})}
    for product in (mid, high):
        if product in formulas:
            for actor, mood in people:
                quote = workshop_data.effect(actor, product, karma=karma)
                if mood is not None and mood >= quote["mood"]:
                    chance[product] = max(chance[product], quote["rate"] / 100)

    def use(product):
        return min((workshop_data.effect(actor, product)["mood"] for actor, _ in people), default=2)

    def add(name, n, rank):
        nonlocal spent, remaining
        if not n:
            return
        rule = formulas[name]
        for part, amount in rule["parts"].items():
            if spare[part] >= amount:
                ready.add(name)
            spare[part] = max(0, spare[part] - n * amount)
            delta[part] += n * amount
        delta[name] -= n * rule["output"]
        processing.setdefault(rank, Counter())[name] += n
        if rank in buckets:
            buckets[rank]["craft"][name] += n
        jobs[name] += n
        job_rank.setdefault(name, rank)
        remaining -= use(name) * n
        spent += n

    for rank, due in sorted(ranks.items()):
        slots = max(0, _capacity(supply, due) - spent)
        # Without a near deadline we may plan a rest. arrange() leaves the
        # actual worker blank until the picker verifies sufficient morale.
        urgent = due and supply.get("workshop_now") and local(due) <= supply["workshop_now"] + timedelta(hours=8)
        capacity = remaining if urgent else max(remaining, 2 * slots)
        if not slots or capacity <= 0:
            continue
        candidates = []
        for name, rule in sorted(formulas.items()):
            if rule["category"] != "chip" or not gaps[name][rank]:
                continue
            part, = rule["parts"]
            if level is not None and level < (3 if name.endswith("组") else 2):
                notes.append(f"{name}转换尚未达到加工站等级，保留刷取缺口。")
                continue
            limit = min(spare[part] // 3, (gaps[name][rank] + 1) // 2)
            if limit:
                candidates.append((name, limit, use(name)))
        chips = _chips(candidates, gaps, rank, slots, capacity, cover)
        required = Counter({k: gaps[k][rank] for k in BOOKS if k in gaps})
        if required[mid] or required[high]:
            books = _books(required, spare, slots, cover, (use(mid), use(high), capacity), chance if not spent else Counter())
        else:
            books = [(0, 0, (0, 0), None)]
        batches, saving, books = _select(chips, books, slots, capacity)
        for name, n in batches:
            add(name, n, rank)
            part, = formulas[name]["parts"]
            credit = n * 2
            for key in sorted(k for k in gaps[name] if k >= rank):
                used = min(credit, gaps[name][key])
                gaps[name][key] -= used
                credit -= used
            notes.append(f"P{rank[0]} · 用富余{part} × {n * 3} 转换{name} × {n * 2}，已保留培养和双芯片用料。")
        if saving > 0:
            notes.append(f"P{rank[0]} · 按芯片关样本，本次转换预计节省 {saving:.2f} 理智。")
        if not books:
            continue
        lower, top, rest, before, after = books
        add(mid, lower, rank)
        add(high, top, rank)
        for name in required:
            gaps[name][rank] = rest[name]
        if before is not None and after is not None:
            notes.append(f"P{rank[0]} · 技巧概要直接刷取约 {before:g} 理智，选定方案约 {after:g} 理智。")
        elif lower or top:
            notes.append(f"P{rank[0]} · 技巧概要缺少可比掉落样本，只用现有余量合成。")
    return {name: (delta[name], gaps[name]) for name in names if delta[name] or gaps[name]}, notes
