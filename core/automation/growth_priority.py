"""Choose a single replenishment source for the earliest uncovered budget step."""

from core.automation import growth_special, material_policy
from core.automation.safety import SafetyViolationError


def _special_allowed(p, report, job):
    if not p.growth_special or not job:
        return False
    name, kind = job["name"], job["kind"]
    if not any(
        row["name"] == name and row["kind"] == kind and row["gap"] == job["gap"]
        for row in report["training"].get("special", ())
    ):
        return False
    return (
        (kind == "factory" and p.growth_factory
         and job["station"] in (p.growth_factories if p.growth_multi else [p.growth_station]))
        or (kind == "red" and name in p.growth_red_items)
        or (kind == "event" and (name in p.growth_event_items or p.growth_activity and job.get("activity")))
    )


def pick(report, special_job, p):
    """Compare the inventory-derived candidates. Callers enforce daily limits."""
    ranks = report.get("growth_ranks")
    if not (
        p.growth_sanity and p.sanity_clear and p.material_mode == "growth"
        and p.growth_resources and ranks
    ):
        return None

    # Stable ties: finish ready recipes first, then manufacture or check the
    # actual shop balance before committing sanity to ordinary farming.
    options = {}
    if p.material_craft and report["next_craft"]:
        options[material_policy.CRAFT] = ranks["craft"]
    if _special_allowed(p, report, special_job):
        options[growth_special.STEP] = ranks["special"][special_job["name"]]
    choice = report["choice"]
    if p.material_farm and choice and (
        material_policy.allowed_stage(p, choice["stage"]) or p.growth_activity and choice.get("activity_id")
    ):
        options[material_policy.FARM] = ranks["farm"]
    return min(options, key=options.get, default=None)


def authorize(p, db, owner, day, step, facts, supply, choices, usage):
    """Rebuild the queue under the claim transaction. The selected source consumes the scan."""
    scan = material_policy.require_scan(db, owner, day, facts.get("templates"), facts.get("scan"), choices)
    counts = scan["counts"]
    report = growth_special.claim_report(db, owner, day, p, scan, supply, usage["special"])
    # A daily cap can postpone an order, never promote a later one in its place.
    first = growth_special.next_job(p, supply, report, counts, {"factory": 0, "red": 0, "event": 0})
    expected = pick(report, first, p)
    if not expected or step != expected:
        raise SafetyViolationError("提交来源与本号当前库存缺口和培养优先级不符。")
    if step == growth_special.STEP:
        current = growth_special.next_job(p, supply, report, counts, usage["special"])
        submitted = facts.get("job")
        if not current or not isinstance(submitted, dict) or any(
            first[key] != current[key] or current[key] != submitted.get(key) for key in ("name", "kind")
        ):
            raise SafetyViolationError("在先专项补缺受今日额度限制或提交顺序已变化。")
    return report
