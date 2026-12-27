"""Convert one saved training plan into an inventory-bound list of ordinary materials."""

import re
from collections import Counter
from datetime import UTC, datetime

from core.planners.monthly_card import BEIJING_TZ, game_date
from core.planners.training import TrainingPlan, catalog, item_name, steps_for
from core.services.items import MATERIAL_IDS
from core.services.local_files import checked_path
from core.services.materials import resource
from core.services.overview import resolve_account_dir


class NoMaterials(ValueError):
    """Completed targets are skipped without cancelling other daily actions."""


def recipe(name):
    """Only single-output ordinary materials. Chips, books and currencies are never products."""
    product = MATERIAL_IDS.get(name)
    raw = catalog()["recipes"].get(product)
    if raw is None:
        return None
    if (
        not isinstance(raw, dict)
        or type(raw.get("4001")) is not int
        or not 1 <= raw["4001"] <= 400
        or not 2 <= len(raw) <= 4
    ):
        raise ValueError("加工站配方或龙门币费用异常。")
    parts = {}
    for key, amount in raw.items():
        if key == "4001":
            continue
        label = item_name(key)
        if (
            MATERIAL_IDS.get(label) != key
            or int(key[-1]) + 1 != int(product[-1])
            or type(amount) is not int
            or not 1 <= amount <= 10
        ):
            raise ValueError("加工站原料不在普通养成材料范围内。")
        parts[label] = amount
    return {"cost": raw["4001"], "parts": parts}


def snapshot(account, data, now=None, db=None, *, for_execution=False):
    """Match a complete export and the saved plan before applying client receipts."""
    from core.automation.ledger import Ledger
    from core.automation.operator_policy import progress
    from core.services.training import report

    now = now or datetime.now(UTC)
    try:
        box = resource(checked_path(resolve_account_dir(account, data), "latest_OperBoxData.json"))
        saved = report(account, data)
        plan = TrainingPlan.model_validate(saved["plan"])
    except (TypeError, OSError, ValueError, OverflowError) as exc:
        raise ValueError("无法核实本号常规培养计划或干员导出，请重新试算。") from exc
    if not saved["saved_at"] or not plan.targets:
        raise ValueError("请先在「常规培养」中添加干员并保存本号计划。")
    at = verify_box(box, saved, now)

    p = account.autopilot.daily
    for goal in sorted(plan.targets, key=lambda g: g.priority):
        if for_execution and goal.priority > p.training_priority:
            continue
        op = saved["options"][goal.operator]
        verify_owner(box, goal.operator, op, op["level"])
        spec = catalog()["operators"][goal.operator]
        if (
            (op["skill"] or 1) > 1 + sum(phase <= op["elite"] for phase, _ in spec["skills"])
            or any(op["mastery"])
            and (op["elite"] != 2 or (op["skill"] or goal.current_skill) != 7)
        ):
            raise ValueError(f"{op['name']} 的技能或专精与精英阶段不符。")
        relevant = goal
        if for_execution and "mastery" not in p.training_actions:
            relevant = goal.model_copy(
                update={
                    "mastery": [0] * 3,
                    "skill": goal.skill if "skill" in p.training_actions else 0,
                }
            )
        _, unknown = steps_for(op, spec, relevant, False)
        if unknown:
            raise ValueError(f"{op['name']} 的{'、'.join(unknown)}待核实，估算不能用于托管。")
        op["skill"] = op["skill"] or goal.current_skill
        op["mastery"] = [
            n if n is not None else goal.current_mastery[i] for i, n in enumerate(op["mastery"])
        ]
    busy = progress(saved["options"], Ledger(data).training_history(account, db), at)
    return saved, plan, at, busy


def verify_box(box, saved, now):
    if (
        not isinstance(box, dict)
        or box.get("done") is not True
        or not isinstance(box.get("own_opers"), list)
    ):
        raise ValueError("需要本号完整的干员导出。")
    stamp = saved["sources"]["box"]["synced_at"]
    if not stamp or len(stamp) < 16 or box.get("syncTime") != stamp:
        raise ValueError("干员同步时间待核实。")
    at = datetime.fromisoformat(stamp)
    if at.tzinfo is None:
        at = at.replace(tzinfo=BEIJING_TZ)
    if at > now or game_date(at) != game_date(now):
        raise ValueError("请先更新本游戏日的干员练度，再按培养目标托管。")

    return at


def verify_owner(box, operator, op, level):
    entries = [
        r
        for r in box["own_opers"]
        if isinstance(r, dict)
        and r.get("own") is not False
        and (r.get("name") == op["name"] or (r.get("id") or r.get("charId")) == operator)
    ]
    if (
        not op["owned"]
        or len(entries) != 1
        or entries[0].get("name") != op["name"]
        or (entries[0].get("id") or entries[0].get("charId")) != operator
        or any(
            type(entries[0].get(k)) is not int or entries[0][k] != value
            for k, value in (("elite", op["elite"]), ("level", level))
        )
    ):
        raise ValueError(f"{op['name']} 的持有状态或练度待核实。")
    return entries[0]


def load(account, data, now=None):
    if not account.autopilot.daily.uses_training():
        return None
    if account.autopilot.daily.material_mode == "modules":
        from core.automation import module_policy

        state = module_policy.snapshot(account, data, now)
        return _supply(
            account,
            state["revision"],
            state["at"],
            state["reserve"],
            account.autopilot.daily.module_expand,
            [
                (job["name"], job["priority"], f"{job['code']} · 模组 {job['to']} 级", job["costs"])
                for job in state["steps"]
            ],
        )
    saved, plan, at, _ = snapshot(account, data, now)
    costs = []
    for goal in sorted(plan.targets, key=lambda g: g.priority):
        op = saved["options"][goal.operator]
        spec = catalog()["operators"][goal.operator]
        steps, _ = steps_for(op, spec, goal, False)
        costs.extend((op["name"], goal.priority, label, cost) for label, cost, _ in steps)
    return _supply(account, saved["revision"], at, plan.reserve, plan.craft, costs)


def _supply(account, revision, at, reserve, expand, costs):
    orders, formulas, names = [], {}, []
    totals = Counter()

    def include(name, path=()):
        if name in path or len(path) > 6:
            raise ValueError("培养配方循环或层数异常。")
        if name in names:
            return
        names.append(name)
        rule = recipe(name) if expand else None
        if rule:
            formulas[name] = rule
            for part in rule["parts"]:
                include(part, (*path, name))

    for operator, priority, label, cost in costs:
        totals.update(cost)
        materials = {}
        for key, count in cost.items():
            name = item_name(key)
            if key == MATERIAL_IDS.get(name):
                materials[name] = count
                include(name)
        orders.append(
            {
                "operator": operator,
                "priority": priority,
                "step": label,
                "materials": materials,
                "costs": {item_name(k): n for k, n in cost.items()},
            }
        )
    if not names:
        raise NoMaterials("培养目标已达成或没有需要托管的普通材料。")
    return {
        "revision": revision,
        "synced_at": at.isoformat(),
        "orders": orders,
        "reserve": reserve,
        "lmd": totals["4001"],
        "expand": expand,
        "craft_only": account.autopilot.daily.material_craft
        and not account.autopilot.daily.material_farm,
        "names": names,
        "recipes": formulas,
    }


def allocate(supply, choices, counts):
    """Protect direct needs before spending ingredients. Never count an unverified by-product."""
    if not supply:
        raise ValueError("缺少本号培养计划。")
    wanted, free, jobs, purchases = Counter(), counts.copy(), Counter(), Counter()
    missing, priority, job_order, ready = set(), {}, [], set()
    farmable = (
        {name for option in choices for name in option["drops"]}
        if not supply["craft_only"]
        else set()
    )
    for order in supply["orders"]:
        wanted.update(order["materials"])
    for name, n in wanted.items():
        if name in free:
            free[name] = max(0, free[name] - n)

    def need(name, qty, rank):
        if name not in counts:
            missing.add(name)
            return
        rule = supply["recipes"].get(name)
        if rule and name in farmable:
            # If the finished material drops, use existing spare parts before farming the rest.
            possible = min(free.get(k, 0) // n for k, n in rule["parts"].items())
            make = min(possible, qty)
        else:
            make = qty if rule else 0
        if make:
            if all(free.get(k, 0) >= n for k, n in rule["parts"].items()):
                ready.add(name)
            for part, n in rule["parts"].items():
                amount = n * make
                wanted[part] += amount
                spare = min(free.get(part, 0), amount)
                free[part] = free.get(part, 0) - spare
                if spare < amount:
                    need(part, amount - spare, rank)
            if not jobs[name]:
                job_order.append(name)
            jobs[name] += make
        if qty > make:
            purchases[name] += qty - make
            priority.setdefault(name, rank)

    direct = Counter()
    for order in supply["orders"]:
        for name, qty in order["materials"].items():
            left = max(0, counts.get(name, 0) - direct[name])
            direct[name] += qty
            if qty > left:
                need(name, qty - left, order["priority"])

    rows = [
        {
            "name": k,
            "stock": counts.get(k),
            "target": n,
            "gap": max(0, n - counts[k]) if k in counts else None,
        }
        for k, n in wanted.items()
    ]
    queue = [{"name": k, "count": jobs[k], **supply["recipes"][k]} for k in job_order]
    info = {k: supply[k] for k in ("synced_at", "orders", "reserve", "lmd", "expand")}
    info.update(jobs=queue, fees=sum(j["count"] * j["cost"] for j in queue))
    result = {"training": info, "rows": rows, "choice": None, "next_craft": None}
    if missing:
        result["reason"] = "培养材料待核实，暂停刷取和合成。" + "、".join(sorted(missing))
        return result

    # Only propose a job feasible now, with actual spare inventory after all direct reservations.
    for job in queue:
        if job["name"] in ready:
            name = job["name"]
            result["next_craft"] = {
                "name": name,
                "product_before": counts[name],
                "cost": job["cost"],
                "parts": job["parts"],
                "stock": {k: counts[k] for k in job["parts"]},
                "floor": info["reserve"] + info["lmd"],
            }
            break
    ranked = []
    for option in choices:
        hits = [name for name in option["drops"] if purchases[name]]
        if hits:
            key = min(hits, key=lambda k: (priority[k], -purchases[k]))
            ranked.append(
                ((-priority[key], purchases[key], len(hits), -option["cost"]), option, key)
            )
    if ranked:
        _, best, name = max(ranked, key=lambda entry: entry[0])
        result["choice"] = best
        result["reason"] = (
            f"P{priority[name]} · {name}还需刷取 {purchases[name]} 件，{best['stage']} 每场 {best['cost']} 理智。"
        )
    elif purchases:
        result["reason"] = "仍缺 " + "、".join(purchases) + "，没有符合限制的普通关卡。"
    elif queue:
        result["reason"] = "原料齐备，待加工站合成。"
    else:
        result["reason"] = "培养所需的普通材料已全部备齐。"
    return result


def allowed(p, usage, target, facts):
    rule = recipe(target)
    if (
        not p.uses_training()
        or not rule
        or facts.keys()
        != {
            "name",
            "product_before",
            "cost",
            "parts",
            "stock",
            "floor",
            "before",
            "quantity",
            "templates",
            "scan",
            "game_day",
        }
    ):
        return False
    if (
        not isinstance(facts["scan"], str)
        or not re.fullmatch("[0-9a-f]{32}", facts["scan"])
        or not isinstance(facts["stock"], dict)
        or not isinstance(facts["parts"], dict)
        or facts["stock"].keys() != rule["parts"].keys()
        or facts["parts"] != rule["parts"]
    ):
        return False
    values = [facts[k] for k in ("before", "floor", "product_before", "cost", "quantity")]
    return (
        all(
            type(n) is int and 0 <= n <= 10**10
            for n in [*values, *facts["stock"].values(), *facts["parts"].values()]
        )
        and facts["quantity"] == 1
        and facts["name"] == target
        and facts["cost"] == rule["cost"]
        and facts["before"] - facts["cost"] >= facts["floor"]
        and all(facts["stock"][k] >= n for k, n in rule["parts"].items())
        and usage["crafted"] < p.craft_limit
        and usage["craft_lmd"] + facts["cost"] <= p.craft_lmd_limit
    )


def settled(target, facts, evidence):
    remaining = evidence.get("stock")
    return (
        isinstance(remaining, dict)
        and all(type(n) is int for n in remaining.values())
        and all(type(evidence.get(k)) is int for k in ("after", "quantity", "product_after"))
        and evidence["quantity"] == 1
        and evidence.get("item") == target
        and evidence.get("receipt") is True
        and evidence.get("home") is True
        and evidence["after"] == facts["before"] - facts["cost"]
        and evidence["product_after"] == facts["product_before"] + 1
        and remaining == {k: facts["stock"][k] - n for k, n in facts["parts"].items()}
    )
