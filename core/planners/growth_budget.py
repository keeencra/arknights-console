"""Allocate one account's stock across operator and module goals without persisting it."""

from collections import Counter
from typing import Literal

from core.planners import deadlines, modules, training

Kind = Literal["training", "modules"]


def _operator_targets(plan: training.TrainingPlan, options: dict):
    for goal, steps, uncertain in training.requirements(plan, options):
        op = options[goal.operator]
        warnings = []
        if not op["owned"]:
            warnings.append("干员明细缺失，未计入费用。")
        elif uncertain:
            mode = "已按最低等级估算" if plan.estimate_unknown else "未计入相关费用"
            warnings.append(f"{'、'.join(uncertain)}待核实，{mode}。")
        label = f"精{goal.elite} · {goal.level} 级"
        if goal.skill:
            label += f" · 技能 {goal.skill} 级"
        for i, level in enumerate(goal.mastery, start=1):
            if level:
                label += f" · 技能 {i} 专精 {level}"
        cost = Counter()
        for _, materials, _ in steps:
            cost.update(materials)
        yield {
            "kind": "training", "name": op["name"], "priority": goal.priority,
            **deadlines.fields(goal.deadline),
            "label": label, "warnings": warnings,
        }, cost


def _module_targets(plan: modules.Plan, options: dict):
    for step, cost in modules.requirements(plan, options):
        mid = step["module"]
        mod = options[mid]
        warnings = []
        if not mod["owned"]:
            warnings.append("干员明细缺失，请核实持有情况。")
        if mod["current"] is None and mid not in plan.confirmed:
            warnings.append("模组等级未知，按未解锁起算。")
        if step["unlisted"]:
            warnings.append("部分等级未列费用，仅计入已知材料。")
        yield {
            "kind": "modules", "name": mod["name"], "priority": step["priority"],
            **deadlines.fields(step.get("deadline")),
            "label": f"{mod['code']} · 目标 {step['level']} 级", "warnings": warnings,
        }, cost


def estimate(
    operators: training.TrainingPlan, operator_options: dict,
    upgrades: modules.Plan, module_options: dict, stock: dict[str, int],
    *, priority: int, first: Kind, craft: bool, raw_costs: list | None = None,
) -> dict:
    reserve = max(operators.reserve, upgrades.reserve)
    budget = training.MaterialBudget(stock, reserve, operators.exp_reserve, craft)
    entries = [
        *_operator_targets(operators, operator_options),
        *_module_targets(upgrades, module_options),
    ]
    # Stable sort keeps the original order within each plan and tier.
    entries.sort(key=lambda entry: (*deadlines.key(entry[0]), entry[0]["kind"] != first))
    split = {"training": Counter(), "modules": Counter()}
    targets = []
    for target, cost in entries:
        if target["priority"] > priority:
            break
        if raw_costs is not None:
            raw_costs.append(dict(cost))
        allocation = budget.allocate(cost)
        for material in allocation["materials"]:
            split[target["kind"]][material["id"]] += material["required"]
        targets.append({**target, **allocation})
    return {
        "reserve": reserve,
        "exp_reserve": operators.exp_reserve,
        "targets": targets,
        "totals": [
            {**row, **{kind: counts[row["id"]] for kind, counts in split.items()}}
            for row in budget.totals()
        ],
    }
