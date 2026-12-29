"""Build a single, revision-bound supply list from both plans, without archived inventory."""

import hashlib
import json

from core.automation import module_policy, training_supply
from core.planners import deadlines, modules, training
from core.services import modules as module_plans
from core.services import training as operator_plans
from core.services.accounts import roster_from_export
from core.services.local_files import checked_path
from core.services.materials import resource
from core.services.overview import resolve_account_dir
from core.services.skland import attach


def _snapshot(account, data, now):
    """Read the inputs once. The revision stays stable as paid steps leave the queue."""
    try:
        record = operator_plans.read_record(account, data)
        book = module_plans.read_book(account, data)
    except (OSError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("无法核实本号的常规或模组培养计划，请检查两份计划。") from exc
    if any(s.plan.targets and not s.saved_at for s in (record, book)):
        raise ValueError("培养计划缺少保存时间，请重新保存。")
    if not record.plan.targets and not book.plan.targets:
        raise ValueError("请先为本号保存常规培养或模组培养目标。")

    box = resource(checked_path(resolve_account_dir(account, data), "latest_OperBoxData.json"))
    at = training_supply.verified_time(box, now)
    try:
        roster = roster_from_export(box["own_opers"])
        attach(account, data, roster)
        fingerprint = hashlib.sha256(json.dumps([
            record.model_dump(mode="json"), book.model_dump(mode="json"), box, roster,
        ], sort_keys=True).encode()).hexdigest()
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("本号干员导出异常，请重新同步。") from exc
    return record.plan, book.plan, box, roster, at, fingerprint


def revision(account, data, now) -> str:
    return _snapshot(account, data, now)[-1]


def paid_goal(regular, busy):
    if busy:
        for goal in regular.targets:
            if goal.operator == busy["operator"] and goal.mastery[busy["slot"] - 1] >= busy["to"]:
                return {"kind": "training", "operator": busy["name"], "priority": goal.priority,
                        "deadline": goal.deadline, "step": f"技能 {busy['slot']} · 专精 {busy['to']}",
                        "active": [busy["operator"], busy["slot"], busy["to"]]}
    return None


def _missions(p, state):
    from core.services import module_conditions

    for job in state["steps"]:
        if job["current"] or not job["missions"]:
            continue
        mid = job["module"]
        progress = state["progress"].get(mid)
        routes = module_policy.routes(p, job)
        for i in range(1, job["missions"] + 1):
            current = progress[i - 1] if progress else None
            if current and current[0] == current[1]:
                continue
            stage = routes.get(i)
            cost = module_conditions.index()["stages"].get(stage, {}).get("cost")
            yield {"kind": "modules", "operator": job["name"], "priority": job["priority"],
                   "deadline": job.get("deadline"), "step": f"{job['code']} · 模组任务 {i}",
                   "mission": [mid, i, stage, cost], "progress": current}


def combined(account, data, now, db):
    p = account.autopilot.daily
    operators, modules_plan, box, roster, at, fingerprint = _snapshot(account, data, now)
    cap = min(p.module_priority, p.growth_priority)
    regular_cap = p.growth_priority
    if p.growth_auto_train:
        regular_cap = min(p.training_priority, regular_cap)
    regular = operators.model_copy(update={
        "targets": [g for g in operators.targets if g.priority <= regular_cap],
        "estimate_unknown": False,
    })
    upgrades = modules_plan.model_copy(update={
        "targets": [g for g in modules_plan.targets if g.priority <= cap],
    })
    if not regular.targets and not upgrades.targets:
        raise training_supply.NoMaterials("当前优先级范围内没有培养目标。")

    orders, work = [], []
    timed = p.growth_resources and any(g.deadline for g in [*regular.targets, *upgrades.targets])
    if regular.targets:
        options = operator_plans.plan_options(roster, regular)
        busy = training_supply.apply_progress(account, data, db, box, at, regular, options)
        if timed and (paid := paid_goal(regular, busy)):
            work.append(paid)
        for goal, steps, unknown in training.requirements(regular, options):
            name = options[goal.operator]["name"]
            if unknown:
                raise ValueError(f"{name} 的练度待核实，估算不能用于托管。")
            for label, cost, seconds in steps:
                if not cost or any(type(n) is not int or n <= 0 for n in cost.values()):
                    raise ValueError(f"{name} 的{label}缺少可靠费用。")
                orders.append(training_supply.SupplyStep(name, goal.priority, label, cost, deadline=goal.deadline))
                if timed and seconds:
                    work.append({"kind": "training", "operator": name, "priority": goal.priority,
                                 "deadline": goal.deadline, "step": label, "seconds": seconds})
    if upgrades.targets:
        options = module_plans.plan_options(roster, upgrades)
        # Check tier ordering before applying confirmed level changes and the policy cap.
        list(modules.requirements(upgrades, options))
        state = module_policy.progress_state(
            account, data, db, box, at, now, upgrades.model_dump(), options,
        )
        orders.extend(training_supply.module_costs(state))
        if timed:
            work.extend(_missions(p, state))

    orders.sort(key=lambda row: (deadlines.key(row), row.kind != p.growth_first))
    if not orders and work and work[0].get("active") and work[0].get("deadline"):
        raise training_supply.TrainingInProgress(work[0])
    supply = training_supply.build_supply(
        account, fingerprint, at, max(regular.reserve, upgrades.reserve), p.growth_expand, orders,
        exp_reserve=regular.exp_reserve,
    )
    supply.update(
        mode="growth", first=p.growth_first, priority=p.growth_priority,
        module_priority=cap, module_max_level=p.module_max_level,
    )
    if p.growth_resources:
        supply["training_priority"] = regular_cap
    if work:
        supply["work_items"] = work
    if timed or p.growth_staff or p.growth_multi or p.growth_workshop:
        from core.services import growth_staff

        # Read the same role-bound local layout on preview and before each step.
        # Missing morale is never treated as full morale.
        options = {"db": db} if p.growth_multi or p.growth_workshop else {}
        if staff := growth_staff.snapshot(account, data, now, **options):
            supply["staff"] = staff
    if p.growth_workshop:
        from core.automation import workshop_journal

        supply["workshop"] = workshop_journal.snapshot(account, data, db, revision=fingerprint)
        supply["workshop_limit"] = p.craft_lmd_limit
        if seat := workshop_journal.current(account, fingerprint):
            supply["workshop_seat"] = seat
        if p.growth_karma:
            supply["workshop_meters"] = workshop_journal.meters(account, fingerprint)
    if p.growth_income:
        from core.automation import growth_income

        supply["income"] = growth_income.snapshot(account, data, now, db)
    if p.growth_multi:
        from core.automation import production_journal

        supply["originals"] = production_journal.state(account, data, db, revision=fingerprint)
    return supply
