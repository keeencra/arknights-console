"""Plan module upgrades without authorizing or executing any game action."""

from collections import Counter
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from core.planners import deadlines
from core.services.items import item_of


class Target(deadlines.Target):
    module: str = Field(min_length=1, max_length=96)
    priority: int = Field(ge=1, le=4)
    level: int = Field(ge=1, le=3)


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reserve: int = Field(ge=0, le=2_147_483_647)
    targets: list[Target] = Field(max_length=120)
    confirmed: dict[str, int] = Field(default={}, max_length=120)

    @model_validator(mode="after")
    def validate_confirmed(self):
        if self.confirmed.keys() - {t.module for t in self.targets} or any(
            not 0 <= n <= 3 for n in self.confirmed.values()
        ):
            raise ValueError("补录等级只适用于本计划中的模组，范围 0 至 3。")
        return self


class PlanError(ValueError):
    """A validation message safe to show to the user."""


def requirements(plan: Plan, options: dict[str, dict]):
    """Yield only the incremental cost of each upgrade across priority tiers."""
    previous: dict[str, Target] = {}
    for target in sorted(plan.targets, key=deadlines.key):
        mid = target.module
        module = options.get(mid)
        if not module:
            raise PlanError("目录中没有该模组，请检查干员导出。")
        prior = previous.get(mid)
        if prior and (prior.priority == target.priority or prior.level >= target.level):
            raise PlanError("同一模组每档只能安排一次，后续档的目标等级须更高。")
        level = module["current"]
        if level is None:
            level = plan.confirmed.get(mid)
        start = max(level or 0, prior.level if prior else 0)
        previous[mid] = target
        cost: Counter[str] = Counter()
        upgrades = module["costs"][start:target.level]
        for upgrade in upgrades:
            cost.update(upgrade)
        yield {
            **target.model_dump(),
            "start": start,
            "unlisted": any(not cost for cost in upgrades),
            "trust": module["trust"][target.level - 1],
        }, cost


def estimate(plan: Plan, options: dict[str, dict], stock: dict[str, int]) -> dict[str, Any]:
    """Allocate the same units only once. Unknown stock stays unknown at every step."""
    used: Counter[str] = Counter()
    steps = []

    def budget(item: str, required: int, committed: int = 0) -> dict:
        available = stock.get(item)
        if available is not None:
            reserve = plan.reserve if item == "4001" else 0
            available = max(0, available - reserve - committed)
        return {
            "id": item, "name": item_of(item).name, "required": required,
            "available": available,
            "gap": None if available is None else max(0, required - available),
        }

    for step, cost in requirements(plan, options):
        steps.append({
            **step,
            "materials": [budget(item, count, used[item]) for item, count in cost.items()],
        })
        used.update(cost)
    return {
        "steps": steps,
        "totals": [budget(item, count) for item, count in used.items()],
    }
