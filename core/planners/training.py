"""Local operator training estimates. No device actions or assigned resources."""

import json
from collections import Counter
from functools import cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from core.planners.modules import PlanError
from core.services.items import item_of


@cache
def catalog() -> dict:
    return json.loads(
        (Path(__file__).parents[1] / "services/training_catalog.json").read_text("utf8")
    )


class Goal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operator: str = Field(pattern=r"^char_[a-zA-Z0-9_]{1,80}$")
    priority: int = Field(ge=1, le=4)
    elite: int = Field(ge=0, le=2)
    level: int = Field(ge=1, le=90)
    skill: int = Field(ge=0, le=7)
    mastery: list[StrictInt] = Field(min_length=3, max_length=3)
    current_skill: int | None = Field(default=None, ge=1, le=7)
    current_mastery: list[StrictInt | None] = Field(
        default_factory=lambda: [None] * 3,
        min_length=3,
        max_length=3,
    )


class TrainingPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    targets: list[Goal] = Field(max_length=40)
    reserve: int = Field(ge=0, le=10**9)
    exp_reserve: int = Field(ge=0, le=10**9)
    craft: bool
    estimate_unknown: bool = False


def validate(goal: Goal, spec: dict):
    caps = spec["caps"]
    if goal.elite >= len(caps) or goal.level > caps[goal.elite]:
        raise PlanError("目标超过该干员的精英阶段或等级上限。")
    if goal.skill and (not spec["skills"] or goal.skill > len(spec["skills"]) + 1):
        raise PlanError("该干员没有对应的技能等级。")
    if goal.skill > 1 and goal.elite < spec["skills"][goal.skill - 2][0]:
        raise PlanError("技能等级需要更高的精英阶段。")
    for i, value in enumerate(goal.mastery):
        limit = len(spec["mastery"][i]) if i < len(spec["mastery"]) else 0
        if not 0 <= value <= limit:
            raise PlanError("专精等级或技能序号无效。")
    if any(goal.mastery) and (goal.elite != 2 or goal.skill != 7):
        raise PlanError("专精目标需要精二和技能七级。")


def steps_for(op: dict, spec: dict, goal: Goal, approximate: bool) -> tuple[list, list]:
    db = catalog()
    steps, uncertain = [], []
    for phase in range(op["elite"], goal.elite + 1):
        start = op["level"] if phase == op["elite"] else 1
        end = goal.level if phase == goal.elite else spec["caps"][phase]
        if start < end:
            span = slice(start - 1, end - 1)
            steps.append(
                (
                    f"精{phase} · {start} → {end} 级",
                    {
                        "4001": sum(db["lmd"][phase][span]),
                        "exp": sum(db["experience"][phase][span]),
                    },
                    0,
                )
            )
        if phase < goal.elite:
            steps.append((f"精英化 {phase + 1}", spec["promote"][phase], 0))
    skill = op["skill"] or goal.current_skill
    ceiling = 1 + sum(phase <= op["elite"] for phase, _ in spec["skills"])
    if op["skill"] is None and skill is not None and (not spec["skills"] or skill > ceiling):
        raise PlanError("补录的技能等级超出当前精英阶段。")
    if goal.skill > 1 and skill is None:
        uncertain.append("技能等级")
    if skill is not None or approximate:
        for level in range((skill or 1) + 1, goal.skill + 1):
            steps.append((f"技能 {level} 级", spec["skills"][level - 2][1], 0))
    for i, target in enumerate(goal.mastery):
        seen = op["mastery"][i]
        if seen is None and goal.current_mastery[i] is not None:
            seen = goal.current_mastery[i]
            if (
                i >= len(spec["mastery"])
                or not 0 <= seen <= len(spec["mastery"][i])
                or (seen > 0 and (op["elite"] != 2 or skill != 7))
            ):
                raise PlanError("请核对当前专精等级，已专精需要精二并确认技能七级。")
        if not target:
            continue
        if seen is None:
            uncertain.append(f"技能 {i + 1} 专精")
            if not approximate:
                continue
        for level in range((seen or 0) + 1, target + 1):
            costs, seconds = spec["mastery"][i][level - 1]
            steps.append((f"技能 {i + 1} · 专精 {level}", costs, seconds))
    return steps, uncertain


def item_name(item: str) -> str:
    return "作战记录经验" if item == "exp" else item_of(item).name


def estimate(plan: TrainingPlan, options: dict, stock: dict) -> dict:
    db = catalog()
    stock = stock.copy()
    records = db["records"]
    if all(k in stock for k in records):
        stock["exp"] = sum(stock[k] * xp for k, xp in records.items())
    else:
        stock.pop("exp", None)
    for item, reserve in (("4001", plan.reserve), ("exp", plan.exp_reserve)):
        if item in stock:
            stock[item] = max(0, stock[item] - reserve)

    used: Counter = Counter()
    rows = []
    seen = set()

    def material(item, count, before):
        available = max(0, stock[item] - before) if item in stock else None
        return {
            "id": item,
            "name": item_name(item),
            "required": count,
            "available": available,
            "gap": None if available is None else max(0, count - available),
        }

    def allocate(item, count, needs, jobs, path=()):
        # Only expand documented shortfalls. Missing inventory never implies zero.
        recipe = db["recipes"].get(item)
        if plan.craft and recipe and item in stock:
            if item in path:
                raise PlanError("检测到循环配方，已停止计算。")
            extra = max(0, count - max(0, stock[item] - used[item] - needs[item]))
            if extra:
                for part, n in recipe.items():
                    allocate(part, n * extra, needs, jobs, (*path, item))
                jobs.append({"name": item_name(item), "count": extra})
                count -= extra
        if count:
            needs[item] += count

    for goal in sorted(plan.targets, key=lambda t: t.priority):
        cid = goal.operator
        if cid in seen or cid not in options:
            raise PlanError("只能选择本号干员，每人最多一个目标。")
        seen.add(cid)
        spec, op = db["operators"][cid], options[cid]
        validate(goal, spec)
        if not op["owned"]:
            rows.append({"steps": [], "uncertain": ["干员导出"]})
            continue
        steps, uncertain = steps_for(op, spec, goal, plan.estimate_unknown)
        details = []
        for label, cost, seconds in steps:
            jobs, needs = [], Counter()
            for item, count in cost.items():
                allocate(item, count, needs, jobs)
            details.append(
                {
                    "label": label,
                    "seconds": seconds,
                    "jobs": jobs,
                    "materials": [material(k, n, used[k]) for k, n in needs.items()],
                }
            )
            used.update(needs)
        rows.append({"steps": details, "uncertain": uncertain})
    return {"rows": rows, "totals": [material(k, n, 0) for k, n in used.items()]}
