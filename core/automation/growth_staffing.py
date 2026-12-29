"""Narrow a live RIIC shift to the next funded cultivation operation."""

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy

from core.automation import base_policy, growth_supply, rotation, training_supply
from core.automation.safety import SafetyViolationError
from core.planners import work_budget
from core.planners.staff_budget import Rota
from core.planners.training import catalog

_approved = ContextVar("growth_staff_batch", default=None)


@contextmanager
def verified_plan(account, assignments, *, templates=None, revision=None):
    """Keep the reviewed choices fixed while a released worker moves to a bed."""
    grant = (account, deepcopy(assignments), templates, revision)
    token = _approved.set(grant)
    try:
        yield
    finally:
        _approved.reset(token)


def authorize(account, data, facts):
    grant = _approved.get()
    if not grant or grant[0] is not account:
        raise SafetyViolationError("基建换班缺少当前培养任务的授权。")
    _, requests, templates, revision = grant
    p = account.autopilot.daily
    if isinstance(facts.get("staff"), dict) and facts["staff"].get("kind") in (
        "workshop", "workshop_dorm", "workshop_return",
    ):
        from core.automation import workshop_staff

        if not workshop_staff.authorized(p, requests):
            raise SafetyViolationError("加工站临时换班或休息位与当前授权不符。")
    elif not p.growth_staff:
        raise SafetyViolationError("基建换班缺少当前培养任务的授权。")
    if (facts.get("staff") not in requests or not templates or facts.get("templates") != templates
            or not revision or growth_supply.revision(account, data, rotation.utc_now()) != revision):
        raise SafetyViolationError("培养目标、布局或待换人员已变化，暂停提交。")


def _line(job):
    return {"room": f"制造站{job['station']}", "product": job.get("name") or "F_ASC",
            "station": job["station"], "seconds": job.get("seconds")}


def requests(p, supply, job, changed, *, onsite=False):
    if not p.growth_staff or not supply or not supply.get("staff") or not job:
        return []
    if job["kind"] == "factory" and p.growth_factory and getattr(p, "growth_multi", False):
        from core.planners import production_staff

        return production_staff.plan(p, supply, [_line(job)], changed)["requests"]
    rota = Rota(p, supply, changed)
    if job["kind"] == "mastery" and p.operator_training and "mastery" in p.training_actions:
        seconds = catalog()["operators"][job["operator"]]["mastery"][job["slot"] - 1][job["to"] - 1][1]
        task = work_budget.mastery({"priority": job["priority"], "operator": job["name"],
                                    "step": "当前专精", "seconds": seconds})
        return rota.train(task, job["name"], onsite=onsite)
    if job["kind"] == "factory" and p.growth_factory and job["station"] == p.growth_station:
        return rota.factory({"priority": p.growth_priority, "seconds": None})
    return []


def prepare(s, supply, job, usage, *, choices=None):
    """Returns True after a shift or a wait. The caller discards the old inventory in both cases."""
    from core.automation import depot, growth_factory, growth_special, staff_live

    p = s.account.autopilot.daily
    if not supply.get("staff"):
        staff_live.refresh(s)
        fresh = training_supply.load(s.account, s.ledger.data_dir)
        if depot.bound({k: v for k, v in fresh.items() if k != "staff"}) != depot.bound(supply):
            raise SafetyViolationError("基建复扫期间培养目标或练度变化，暂停排班。")
        if fresh.get("staff"):
            supply["staff"] = fresh["staff"]
    assignments = requests(p, supply, job, usage["base"]["rooms"], onsite=True)
    if not assignments:
        return False
    if len(assignments) > s.remaining:
        raise SafetyViolationError("本轮额度不足以同时换班和安排休息，未改动原班次。")
    if job["kind"] == "factory":
        _, templates, _ = depot.inputs(s.account, growth_special.STEP, choices, supply)
        if not growth_factory.available_for_shift(s, templates, job["station"]):
            return True
        if getattr(p, "growth_multi", False):
            from core.automation import production_staff

            return production_staff.prepare(s, supply, [_line(job)], usage, supply["staff"].get("originals"))
    if usage["base"]["period"] != base_policy.period():
        raise SafetyViolationError("已跨基建班次，重新核实排班。")
    with verified_plan(s.account, assignments, templates=s.growth_binding["staff"], revision=supply["revision"]):
        changed = staff_live.apply(s, assignments)
    return changed or bool(s.growth_wait)
