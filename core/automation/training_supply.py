"""Convert saved cultivation goals into inventory-bound orders for ordinary materials."""

import hashlib
import heapq
import json
import re
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from itertools import count
from typing import NamedTuple

from core.planners import deadlines
from core.planners.monthly_card import BEIJING_TZ, game_date
from core.planners.training import TrainingPlan, catalog, item_name, steps_for, validate
from core.services.items import MATERIAL_IDS
from core.services.local_files import checked_path
from core.services.materials import resource
from core.services.overview import resolve_account_dir

_confirmed_box = ContextVar("confirmed_growth_box", default=None)


def box_digest(box):
    return hashlib.sha256(json.dumps(box, sort_keys=True).encode()).hexdigest()


@contextmanager
def confirmed_box(digest, until):
    """Only the active growth worker can reuse its unchanged, initially fresh export."""
    token = _confirmed_box.set((digest, datetime.fromisoformat(until)))
    try:
        yield
    finally:
        _confirmed_box.reset(token)


class NoMaterials(ValueError):
    """Completed targets are skipped without cancelling other daily actions."""


class TrainingInProgress(NoMaterials):
    """Payment was verified. Only a separate completion receipt can close the goal."""

    def __init__(self, order):
        super().__init__("专精已支付材料，仍须核实结训。")
        self.order = order


class SupplyStep(NamedTuple):
    operator: str
    priority: int
    label: str
    cost: dict[str, int]
    kind: str = "training"
    deadline: str | None = None


def module_costs(state):
    for job in state["steps"]:
        label = f"{job['code']} · 模组 {job['to']} 级"
        yield SupplyStep(job["name"], job["priority"], label, job["costs"], "modules", job.get("deadline"))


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
    busy = apply_progress(account, data, db, box, at, plan, saved["options"], for_execution=for_execution)
    return saved, plan, at, busy


def apply_progress(account, data, db, box, at, plan, options, *, for_execution=False):
    from core.automation.ledger import Ledger
    from core.automation.operator_policy import progress

    p = account.autopilot.daily
    for goal in sorted(plan.targets, key=lambda g: g.priority):
        if for_execution and (
            goal.priority > p.training_priority or p.growth_auto_train and goal.priority > p.growth_priority
        ):
            continue
        op = options[goal.operator]
        raw = verify_owner(box, goal.operator, op, op["level"])
        if goal.skill or any(goal.mastery):
            check_skill_fields(raw, goal)
        spec = catalog()["operators"][goal.operator]
        validate(goal, spec)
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
    return progress(options, Ledger(data).training_history(account, db), at)


def verify_box(box, saved, now):
    at = verified_time(box, now)
    if box["syncTime"] != saved["sources"]["box"]["synced_at"]:
        raise ValueError("干员同步时间待核实。")
    return at


def verified_time(box, now):
    if (
        not isinstance(box, dict)
        or box.get("done") is not True
        or not isinstance(box.get("own_opers"), list)
    ):
        raise ValueError("需要本号完整的干员导出。")
    stamp = box.get("syncTime")
    if not isinstance(stamp, str) or len(stamp) < 16:
        raise ValueError("干员同步时间待核实。")
    at = datetime.fromisoformat(stamp)
    if at.tzinfo is None:
        at = at.replace(tzinfo=BEIJING_TZ)
    grant = _confirmed_box.get()
    if grant and (now >= grant[1] or box_digest(box) != grant[0]):
        raise ValueError("跨天培养已到期或干员档案已变化，请重新演练。")
    if at > now or (not grant and game_date(at) != game_date(now)):
        raise ValueError("请先更新本游戏日的干员练度，再按培养目标托管。")

    return at


def check_skill_fields(raw, goal):
    def conflict(row, left, right):
        return isinstance(row, dict) and left in row and right in row and (
            type(row[left]) is not int or type(row[right]) is not int or row[left] != row[right]
        )

    skills = raw.get("skills")
    if conflict(raw, "skill_level", "skillLevel"):
        raise ValueError(f"{raw['name']} 的技能等级有冲突，请重新同步。")
    for i, target in enumerate(goal.mastery):
        if not target:
            continue
        if isinstance(skills, dict):
            skill = skills.get(str(i + 1))
        elif isinstance(skills, list) and i < len(skills):
            skill = skills[i]
        else:
            continue
        if conflict(skill, "mastery", "specializeLevel"):
            raise ValueError(f"{raw['name']} 的技能 {i + 1} 专精等级有冲突，请重新同步。")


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
        or entries[0].get("charId") not in (None, operator)
        or any(
            type(entries[0].get(k)) is not int or entries[0][k] != value
            for k, value in (("elite", op["elite"]), ("level", level))
        )
    ):
        raise ValueError(f"{op['name']} 的持有状态或练度待核实。")
    return entries[0]


def load(account, data, now=None, *, db=None):
    if not account.autopilot.daily.uses_training():
        return None
    if account.autopilot.daily.material_mode == "growth":
        from core.automation.growth_supply import combined

        return combined(account, data, now or datetime.now(UTC), db)
    if account.autopilot.daily.material_mode == "modules":
        from core.automation import module_policy

        state = module_policy.snapshot(account, data, now, db)
        return build_supply(
            account,
            state["revision"],
            state["at"],
            state["reserve"],
            account.autopilot.daily.module_expand,
            module_costs(state),
        )
    saved, plan, at, _ = snapshot(account, data, now, db)
    costs = []
    for goal in sorted(plan.targets, key=deadlines.key):
        op = saved["options"][goal.operator]
        spec = catalog()["operators"][goal.operator]
        steps, _ = steps_for(op, spec, goal, False)
        costs.extend(SupplyStep(op["name"], goal.priority, label, cost, deadline=goal.deadline)
                     for label, cost, _ in steps)
    return build_supply(account, saved["revision"], at, plan.reserve, plan.craft, costs)


def build_supply(account, revision, at, reserve, expand, costs, *, exp_reserve=0):
    from core.automation import growth_resources

    policy = account.autopilot.daily
    growth = policy.material_mode == "growth"
    resources = growth and policy.growth_resources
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

    for operator, priority, label, cost, kind, deadline in costs:
        totals.update(cost)
        materials = {}
        for key, amount in cost.items():
            name = item_name(key)
            if key == MATERIAL_IDS.get(name):
                materials[name] = amount
                include(name)
        orders.append(
            {
                "operator": operator,
                **({"kind": kind} if growth else {}),
                **({"item_costs": dict(cost)} if resources else {}),
                "priority": priority,
                **deadlines.fields(deadline),
                "step": label,
                "materials": materials,
                "costs": {item_name(k): n for k, n in cost.items()},
            }
        )
    extra = {}
    if resources:
        if not orders:
            raise NoMaterials("培养目标已达成或已支付，无需继续备料。")
        extra = growth_resources.manifest(names, totals, reserve, exp_reserve, bool(formulas))
        if policy.growth_workshop:
            from core.planners.workshop_routes import extend

            extend(policy, extra)
            if policy.growth_karma_pad:
                from core.planners import workshop_padding

                workshop_padding.extend(policy, extra)
        extra["module_block_reserve"] = policy.module_block_reserve
        if policy.growth_sanity:
            extra["growth_sanity"] = True
        if policy.growth_income and policy.deliver_orders and growth_resources.LMD in extra["item_ids"]:
            extra["item_ids"]["赤金"] = "3003"
            extra["names"].append("赤金")
        if policy.growth_special:
            extra["special_sources"] = growth_resources.special_sources(policy, extra["dual_parts"])
            if policy.growth_activity and policy.growth_event_limit:
                from core.automation import activity_policy

                extra["activity_items"] = activity_policy.authorized_items(account.autopilot, extra["item_ids"])
    elif not names:
        raise NoMaterials("培养目标已达成或没有需要托管的普通材料。")
    return {
        "revision": revision,
        "synced_at": at.isoformat(),
        "orders": orders,
        "reserve": reserve,
        "lmd": totals["4001"],
        "expand": expand,
        "craft_only": policy.material_craft and not policy.material_farm,
        "names": names,
        "recipes": formulas,
        **extra,
    }


def _craft_quantity(name, qty, free, recipes, farmable):
    """Keep the craftable portion when only a higher-tier drop is in the stage list."""
    def reachable(n):
        layer = {name: n}
        available = True
        while layer:
            # Validated recipes go down exactly one tier. Sum shared parts before using stock.
            parts = Counter()
            for product, units in layer.items():
                for part, amount in recipes[product]["parts"].items():
                    parts[part] += units * amount
            layer = {}
            for part, amount in parts.items():
                if part not in free:
                    return None
                gap = amount - free[part]
                if gap > 0 and part not in farmable:
                    if part in recipes:
                        layer[part] = gap
                    else:
                        available = False
        return available

    low, high = 0, qty
    while low < high:
        attempt = (low + high + 1) // 2
        possible = reachable(attempt)
        if possible is None:
            # Let the allocation pass report the missing observation, never infer zero.
            return qty
        if possible:
            low = attempt
        else:
            high = attempt - 1
    return low


def allocate(supply, choices, counts, *, offers=None, direct_drops=(), partial=None, compare=False):
    """Protect direct needs before spending ingredients. Never count an unverified by-product."""
    from core.automation import growth_resources

    if not supply:
        raise ValueError("缺少本号培养计划。")
    growth = supply.get("mode") == "growth"
    resources = growth and supply.get("resources")
    timed = resources and any(o.get("deadline") for o in [*supply["orders"], *supply.get("work_items", ())])
    buckets = {}
    if timed:
        for order in supply["orders"]:
            rank = growth_resources.rank_for(supply, order, True)
            buckets.setdefault(rank, {"rank": list(rank), "deadline": order.get("deadline"),
                                      "gaps": Counter(), "craft": Counter()})
    offers = offers or {}
    fees, manual, special = Counter(), {}, []
    processing = {}
    if resources:
        from core.automation.material_policy import valid_count

        counts = {k: n for k, n in counts.items() if valid_count(n, k)}
    deferred, sequence, job_rank = [], count(), {}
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

    def need(name, qty, rank, *, alternative=False):
        if name not in counts:
            missing.add(name)
            return
        rule = supply["recipes"].get(name)
        # For a finished shop material reserve what we can already craft, then
        # route only whole missing packs to the shop. Expand the remainder.
        if rule and name in offers:
            pack = offers[name]["activity"]["pack"]
            ready_units = _craft_quantity(name, qty, free, supply["recipes"], set())
            buy = ((qty - ready_units) // pack) * pack
            if buy:
                purchases[name] += buy
                if timed:
                    buckets[rank]["gaps"][name] += buy
                priority[name] = min(rank, priority.get(name, rank))
                qty -= buy
                if not qty:
                    return
        if growth and rule and name in farmable:
            # Reserve scarce ingredients for jobs without a direct stage first.
            if not alternative:
                heapq.heappush(deferred, (rank, next(sequence), name, qty))
                return
            make = _craft_quantity(name, qty, free, supply["recipes"], farmable)
            if name in direct_drops:
                # Keep ready crafts and optionally finish one partially stocked
                # unit before buying the remainder with direct stage drops.
                money = counts.get(growth_resources.LMD, 0) - supply["lmd"] - supply["reserve"] - sum(fees.values())
                held = _craft_quantity(name, qty, free, supply["recipes"], set())
                extra = int(name == partial and jobs[name] == 0)
                make = min(make, held + extra, max(0, money) // rule["cost"])
        elif rule and name in farmable:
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
            job_rank[name] = min(rank, job_rank.get(name, rank))
            jobs[name] += make
            if timed:
                buckets[rank]["craft"][name] += make
            if resources:
                fees[rank] += make * rule["cost"]
                if "workshop" in supply:
                    processing.setdefault(rank, Counter())[name] += make
        if qty > make:
            purchases[name] += qty - make
            if timed:
                buckets[rank]["gaps"][name] += qty - make
            priority[name] = min(rank, priority.get(name, rank))

    direct = Counter()
    for order in supply["orders"]:
        for name, qty in order["materials"].items():
            left = max(0, counts.get(name, 0) - direct[name])
            direct[name] += qty
            if qty > left:
                rank = growth_resources.rank_for(supply, order, timed) if growth else (order["priority"], 0)
                need(name, qty - left, rank)

    while deferred:
        rank, _, name, qty = heapq.heappop(deferred)
        need(name, qty, rank, alternative=True)
    if growth:
        job_order.sort(key=lambda name: (job_rank[name], int(MATERIAL_IDS[name][-1])))

    adjusted, route_notes = {}, []
    if supply.get("conversions") and "workshop" in supply:
        from core.planners import workshop_routes

        missing.update(supply["item_ids"].keys() - counts.keys() - set(supply.get("padding_only", ())))
        if not missing:
            adjusted, route_notes = workshop_routes.allocate(
                supply, counts, buckets, processing, jobs, ready, job_rank,
            )
            job_order.extend(name for name in jobs if name in supply["conversions"])
            supply = {**supply, "recipes": {**supply["recipes"], **supply["conversions"]}}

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
    workshop, first_batch = None, {}
    if resources and "workshop" in supply:
        from core.planners.workshop_budget import arrange

        remaining = purchases.copy()
        for name, (_, gaps) in adjusted.items():
            remaining[name] += sum(gaps.values())
        workshop, first_batch = arrange(supply, ready, jobs, processing, remaining, fees, counts, buckets,
                                        free=free if not missing else None)
        workshop["notes"].extend(route_notes)
        positions = {k: i for i, k in enumerate(first_batch)}
        queue.sort(key=lambda job: positions[job["name"]])
        if workshop["jobs"] and (pad := workshop["jobs"][0].get("padding")):
            row = workshop["jobs"][0]
            name = row["name"]
            queue.insert(0, {k: row[k] for k in ("name", "parts", "cost", "count", "category", "output", "padding")
                             if k in row})
            job_rank[name] = job_rank[pad["target"]]
            ready.add(name)
    info = {k: supply[k] for k in ("synced_at", "orders", "reserve", "lmd", "expand")}
    info.update(jobs=queue, fees=sum(j["count"] * j["cost"] for j in queue))
    if growth:
        for k in ("mode", "first", "priority", "module_priority", "module_max_level"):
            info[k] = supply[k]
        if resources:
            for row, rank, manual_only in growth_resources.rows(
                supply, counts, fees, buckets=buckets if timed else None, processing=adjusted,
            ):
                rows.append(row)
                name, gap = row["name"], row["gap"]
                if gap is None:
                    if name == growth_resources.EXP:
                        missing.update(supply["record_xp"].keys() - counts.keys())
                    else:
                        missing.add(name)
                elif gap and manual_only and name in offers and gap >= offers[name]["activity"]["pack"]:
                    special.append((rank, {"name": name, "kind": "event", "gap": gap, **offers[name]}))
                elif gap and manual_only and name in supply.get("special_sources", {}):
                    kind = supply["special_sources"][name]
                    special.append((rank, {"name": name, "kind": kind, "gap": gap}))
                elif gap and manual_only:
                    manual[name] = gap
                elif gap:
                    purchases[name] = gap
                    priority[name] = rank
            for name, source in offers.items():
                key, units = name, purchases.get(name, 0)
                if name in supply["record_xp"]:
                    key = growth_resources.EXP
                    units = purchases.get(key, 0) // supply["record_xp"][name]
                if units >= source["activity"]["pack"]:
                    special.append((priority[key], {"name": name, "kind": "event", "gap": units, **source}))
            info.update(
                resources=True, exp_reserve=supply["exp_reserve"], manual_gaps=manual,
                training_priority=supply["training_priority"],
                module_block_reserve=supply["module_block_reserve"],
            )
            if "special_sources" in supply:
                info["special"] = [] if missing else [r for _, r in sorted(special, key=lambda pair: pair[0])]
        info["farm_gaps"] = {} if missing else dict(purchases)
        if timed and not missing:
            info["timeline"] = [buckets[k] for k in sorted(buckets)]
    result = {"training": info, "rows": rows, "choice": None, "next_craft": None}
    if workshop is not None:
        result["workshop"] = workshop
        info["fees"] = workshop["fees"]
    if missing:
        if workshop is not None:
            workshop.update(jobs=[], fees=0, morale=0)
            info["fees"] = 0
            workshop["notes"].append("待仓库读数齐全后再排加工顺序。")
        action = "刷取、合成与专项补缺" if "special_sources" in supply else "刷取和合成"
        result["reason"] = "、".join(sorted(missing)) + f"库存待核实，暂停{action}。"
        result["reason"] += growth_resources.manual_note(manual)
        return result

    # Reuse the first uncovered rank from the same inventory allocation. In
    # particular a catalyst inherits only the ranks of still missing dualchips.
    ranks = None
    if resources and supply.get("growth_sanity"):
        ranks = {"special": {row["name"]: list(rank) for rank, row in special}}
        if compare or "income" in supply:
            ranks["gaps"] = {name: list(rank) for name, rank in priority.items()}
        result["growth_ranks"] = ranks

    # Only propose a job feasible now, with actual spare inventory after all direct reservations.
    for job in queue:
        if job["name"] in ready:
            name = job["name"]
            floor = info["reserve"] + info["lmd"]
            price = first_batch.get(name, job)["cost"]
            if resources and counts[growth_resources.LMD] < floor + price:
                break
            result["next_craft"] = {
                "name": name,
                "product_before": counts[name],
                "cost": price,
                "parts": job["parts"],
                "stock": {k: counts[k] for k in job["parts"]},
                "floor": floor,
            }
            if "category" in job:
                result["next_craft"].update(category=job["category"], output=job["output"])
            if "padding" in job:
                result["next_craft"]["padding"] = job["padding"]
            if ranks is not None:
                ranks["craft"] = list(job_rank[name])
            break
    ranked = []
    for option in choices:
        drops = option["drops"]
        if resources:
            drops = dict.fromkeys(
                growth_resources.EXP if name in supply["record_xp"] else name
                for name in drops if name in supply["item_ids"]
            )
        hits = [name for name in drops if purchases[name]]
        if hits:
            key = min(hits, key=lambda k: (priority[k], -purchases[k]))
            order_key = tuple(-v for v in priority[key])
            resource = resources and option["stage"].startswith(("CE-", "LS-", "CA-", "PR-"))
            tie = 0 if resource else -option["cost"]
            ranked.append(((*order_key, int("event" in option), purchases[key], len(hits), tie), option, key))
    if growth and supply["craft_only"] and purchases:
        result["reason"] = "仅授权合成，仍缺 " + "、".join(purchases) + "。"
    elif ranked:
        _, best, name = max(ranked, key=lambda entry: entry[0])
        result["choice"] = best
        if ranks is not None:
            ranks["farm"] = list(priority[name])
        unit = "" if name in (growth_resources.LMD, growth_resources.EXP) else " 件"
        result["reason"] = (
            f"P{priority[name][0]} · {name}还需刷取 {purchases[name]}{unit}，"
            f"{best['stage']} 每场 {best['cost']} 理智。"
        )
    elif purchases:
        stage = "关卡" if resources else "普通关卡"
        result["reason"] = "仍缺 " + "、".join(purchases) + f"，没有符合限制的{stage}。"
    elif queue:
        result["reason"] = "原料齐备，待加工站合成。"
    elif resources:
        result["reason"] = "" if manual or special else "培养所需材料和资源已全部备齐。"
    else:
        result["reason"] = "培养所需的普通材料已全部备齐。"
    result["reason"] += growth_resources.manual_note(manual)
    if special:
        result["reason"] += "待专项补缺，逐件制造或逐份兑换后回仓核实。"
    return result


def allowed(p, usage, target, facts):
    rule = recipe(target)
    extra = set()
    if p.growth_workshop:
        from core.automation.workshop import valid_pad, valid_worker
        from core.services import workshop_data

        quote = workshop_data.recipe(target)
        if "padding" in facts:
            if (not p.growth_karma_pad or not p.growth_karma or usage.get("padded", 0) >= p.karma_pad_limit
                    or usage["crafted"] + 1 >= p.craft_limit):
                return False
            if not quote:
                rule = quote = workshop_data.padding_recipe(target, facts.get("parts"))
                if not rule:
                    return False
                extra.update(("category", "output"))
            if (not valid_pad(facts, quote) or not rule
                    or any(k not in p.karma_pad_reserves or p.karma_pad_reserves[k] != n
                           for k, n in facts["padding"]["reserve"].items())):
                return False
            extra.add("padding")
        elif quote is None:
            rule = quote = workshop_data.extra_recipe(target)
            if (not rule or not (p.growth_chip_convert if rule["category"] == "chip" else p.growth_book_craft)
                    or facts.get("category") != rule["category"]
                    or type(facts.get("output")) is not int or facts["output"] != rule["output"]):
                return False
            extra.update(("category", "output"))
        if not quote or not valid_worker(facts.get("worker"), quote):
            return False
        if "meter" in facts["worker"] and not p.growth_karma:
            return False
    if (
        not p.uses_training()
        or not rule
        or facts.keys()
        != ({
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
        } | ({"worker"} if p.growth_workshop else set()) | extra)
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
        and (facts["cost"] == rule["cost"] or p.growth_workshop and facts["cost"] == 0)
        and facts["before"] - facts["cost"] >= facts["floor"]
        and all(facts["stock"][k] >= n for k, n in rule["parts"].items())
        and usage["crafted"] < p.craft_limit
        and usage["craft_lmd"] + facts["cost"] <= p.craft_lmd_limit
    )


def settled(target, facts, evidence):
    if "worker" in facts:
        from core.automation.workshop import settled as processed

        return processed(target, facts, evidence)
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
