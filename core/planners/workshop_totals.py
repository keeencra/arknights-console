"""Align the combined shopping list with the batches selected for this inventory."""

from collections import Counter

from core.planners.training import MaterialBudget
from core.services.workshop_data import extra_recipe


def _rank(row):
    return row["priority"], row.get("deadline"), row["kind"]


def _orders_match(targets, costs, orders):
    if costs is None or len(costs) != len(targets) or any(t["warnings"] for t in targets):
        return False
    remaining = Counter()
    for target, cost in zip(targets, costs, strict=True):
        for key, n in cost.items():
            remaining[_rank(target), target["name"], key] += n
    for order in orders:
        for key, n in order["item_costs"].items():
            remaining[_rank(order), order["operator"], key] -= n
    return not any(remaining.values())


def _project(report, supply, view, stock, costs):
    if not (view.get("current_day") and "growth_ranks" in view and stock
            and _orders_match(report["targets"], costs, supply["orders"])):
        return None
    recipes = supply["conversions"]
    names = set(recipes).union(*(rule["parts"] for rule in recipes.values()))
    ids = {name: supply["item_ids"][name] for name in names}
    rows = {row["name"]: row for row in view["rows"]}
    for name, key in ids.items():
        if type(stock.get(key)) is not int or stock[key] < 0:
            return None
        if name in rows and rows[name]["stock"] != stock[key]:
            return None

    batches = Counter()
    for job in view["workshop"]["jobs"]:
        if "category" not in job or "padding" in job:
            continue
        name = job["name"]
        if name not in recipes or type(job["count"]) is not int or job["count"] <= 0:
            return None
        rule = extra_recipe(name)
        if not rule or any(job[k] != rule[k] or recipes[name][k] != rule[k]
                           for k in ("category", "output", "parts", "cost")):
            return None
        batches[_rank(job), name] += job["count"]

    # A chip batch can satisfy two successive targets. Only the unused primary
    # output carries over. A manual needed for a higher tier is allocated first.
    products = {name for _, name in batches}
    order = sorted(products, key=lambda name: ids[name], reverse=True)
    if any(rule["category"] == "chip" and name in products and products.intersection(rule["parts"])
           for name, rule in recipes.items()):
        return None
    budget = MaterialBudget(stock, 0, 0, False)
    carry = Counter()
    split = {"training": Counter(), "modules": Counter()}
    targets = []
    for target, cost in zip(report["targets"], costs, strict=True):
        materials = [m for m in target["materials"] if m["name"] not in names]
        jobs = [j for j in target["jobs"] if j["name"] not in names]
        # Leave dualchip manufacture expanded as in the ordinary shopping list.
        need = Counter({m["name"]: m["required"] for m in target["materials"]
                        if m["name"] in names and not m["id"].startswith("33")})
        need.update({name: cost.get(key, 0) for name, key in ids.items() if key.startswith("33")})
        made = []
        for name in order:
            key = ids[name]
            missing = max(0, need[name] - max(0, stock[key] - budget.used[key]))
            used = min(missing, carry[name])
            carry[name] -= used
            need[name] -= used
            missing -= used
            rule = recipes[name]
            size = rule["output"]
            batch = _rank(target), name
            n = min(batches[batch], (missing + size - 1) // size)
            if n:
                batches[batch] -= n
                need[name] -= min(missing, n * size)
                carry[name] += max(0, n * size - missing)
                for part, amount in rule["parts"].items():
                    need[part] += amount * n
                made.append({"name": name, "count": n * size})
        for name in sorted(need):
            if amount := need[name]:
                key = ids[name]
                materials.append(budget.material(key, amount, budget.used[key]))
                budget.used[key] += amount
                split[target["kind"]][key] += amount
        targets.append({**target, "materials": materials, "jobs": [*reversed(made), *jobs]})
    if any(batches.values()) or any(carry.values()):
        return None
    for name, key in ids.items():
        if budget.used[key] != rows.get(name, {}).get("target", 0):
            return None
    totals = [m for m in report["totals"] if m["name"] not in names]
    for row in budget.totals():
        totals.append({**row, **{kind: counts[row["id"]] for kind, counts in split.items()}})
    return {"targets": targets, "totals": totals}


def reconcile(report, supply, view, stock, costs):
    """Replace both levels together, or preserve the original local estimate."""
    notes = report["workshop"]["notes"]
    result = _project(report, supply, view, stock, costs)
    if result is None:
        notes.append("本地库存或培养任务与加工计划未能对齐，备料表保留原试算。")
        return
    report.update(result)
    notes.append("备料表按已选转换和合成批次列出所需原料，未选合成的缺口按成品补齐。")
