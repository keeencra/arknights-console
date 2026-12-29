"""Local operator training estimates. No device actions or assigned resources."""

import json
from collections import Counter
from functools import cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from core.planners import deadlines
from core.planners.modules import PlanError
from core.services.items import item_of


@cache
def catalog() -> dict:
    return json.loads(
        (Path(__file__).parents[1] / "services/training_catalog.json").read_text("utf8")
    )


class Goal(deadlines.Target):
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


def level_cost(op, phase, start, end):
    """Apply only the level progress confirmed by a matching upgrade receipt."""
    db = catalog()
    span = slice(start - 1, end - 1)
    gains, prices = db["experience"][phase], db["lmd"][phase]
    xp = op.get("_verified_xp", 0) if phase == op["elite"] and start == op["level"] else 0
    if type(xp) is not int or not 0 <= xp < gains[start - 1]:
        raise PlanError("本级经验与升级回执不符。")
    return {
        "4001": sum(prices[span]) - prices[start - 1] * xp // gains[start - 1],
        "exp": sum(gains[span]) - xp,
    }


def steps_for(op: dict, spec: dict, goal: Goal, approximate: bool) -> tuple[list, list]:
    steps, uncertain = [], []
    for phase in range(op["elite"], goal.elite + 1):
        start = op["level"] if phase == op["elite"] else 1
        end = goal.level if phase == goal.elite else spec["caps"][phase]
        if start < end:
            steps.append((f"精{phase} · {start} → {end} 级", level_cost(op, phase, start, end), 0))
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


class MaterialBudget:
    """Allocate costs in order, expanding only known shortages against remaining stock."""

    def __init__(self, stock: dict, reserve: int, exp_reserve: int, craft: bool):
        self.stock = stock.copy()
        self.craft = craft
        self.used: Counter[str] = Counter()
        records = catalog()["records"]
        if all(k in stock for k in records):
            self.stock["exp"] = sum(stock[k] * xp for k, xp in records.items())
        else:
            self.stock.pop("exp", None)
        for item, floor in (("4001", reserve), ("exp", exp_reserve)):
            if item in self.stock:
                self.stock[item] = max(0, self.stock[item] - floor)

    def material(self, item: str, count: int, before: int = 0) -> dict:
        available = max(0, self.stock[item] - before) if item in self.stock else None
        return {
            "id": item,
            "name": item_name(item),
            "required": count,
            "available": available,
            "gap": None if available is None else max(0, count - available),
        }

    def allocate(self, cost: dict[str, int]) -> dict:
        jobs, needs = [], Counter()
        recipes = catalog()["recipes"]

        def include(item, count, path=()):
            recipe = recipes.get(item)
            if self.craft and recipe and item in self.stock:
                if item in path:
                    raise PlanError("检测到循环配方，已停止计算。")
                remaining = max(0, self.stock[item] - self.used[item] - needs[item])
                extra = max(0, count - remaining)
                if extra:
                    for part, n in recipe.items():
                        include(part, n * extra, (*path, item))
                    jobs.append({"name": item_name(item), "count": extra})
                    count -= extra
            if count:
                needs[item] += count

        for item, count in cost.items():
            include(item, count)
        materials = [self.material(k, n, self.used[k]) for k, n in needs.items()]
        self.used.update(needs)
        return {"materials": materials, "jobs": jobs}

    def totals(self) -> list[dict]:
        return [self.material(k, n) for k, n in self.used.items()]


def requirements(plan: TrainingPlan, options: dict):
    """Yield raw costs before allocating any shared materials."""
    db = catalog()
    seen = set()

    for goal in sorted(plan.targets, key=deadlines.key):
        cid = goal.operator
        if cid in seen or cid not in options:
            raise PlanError("只能选择本号干员，每人最多一个目标。")
        seen.add(cid)
        spec, op = db["operators"][cid], options[cid]
        validate(goal, spec)
        if not op["owned"]:
            yield goal, [], ["干员导出"]
            continue
        steps, uncertain = steps_for(op, spec, goal, plan.estimate_unknown)
        yield goal, steps, uncertain


def estimate(plan: TrainingPlan, options: dict, stock: dict) -> dict:
    budget = MaterialBudget(stock, plan.reserve, plan.exp_reserve, plan.craft)
    rows = []
    # The editor retains its insertion order within each priority.
    identify = any(goal.deadline for goal in plan.targets)
    for goal, steps, uncertain in requirements(plan, options):
        details = [
            {"label": label, "seconds": seconds, **budget.allocate(cost)}
            for label, cost, seconds in steps
        ]
        rows.append({"steps": details, "uncertain": uncertain,
                     **({"operator": goal.operator} if identify else {})})
    return {"rows": rows, "totals": budget.totals()}
