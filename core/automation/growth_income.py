"""Inspect only relevant rooms, then authorize one exact action against a one-use scan."""

import hashlib
import json
from contextvars import ContextVar
from copy import deepcopy
from datetime import timedelta

from core.automation import (
    growth_priority,
    growth_special,
    material_policy,
    rotation,
    training_supply,
)
from core.automation.growth_resources import EXP, LMD
from core.automation.safety import SafetyViolationError
from core.automation.shop_screen import require
from core.planners.daily_budget import local
from core.planners.income_budget import GOLD, TRADE
from core.services import base_income

_approved = ContextVar("income_batch", default=None)
_JOB = ("kind", "product", "quantity", "station", "gold", "income")


def _scope_id(account):
    return hashlib.sha256(json.dumps(
        [account.id, account.emulator.model_dump(mode="json")], sort_keys=True,
    ).encode()).hexdigest()


def snapshot(account, data, now, db):
    """The latest field check supersedes a cloud estimate until a change or expiry."""
    from core.automation.ledger import Ledger, identity

    if db is None:
        ledger = Ledger(data)
        if ledger.path.exists():
            with ledger._open() as connection:
                return snapshot(account, data, now, connection)
    cloud = base_income.snapshot(account, data, now, db=db)
    if db is None or not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='income_observation'"
    ).fetchone():
        return cloud
    row = db.execute("SELECT details FROM income_observation WHERE owner=?", (identity(account),)).fetchone()
    if not row:
        return cloud
    try:
        live = json.loads(row[0])
        at = local(live["at"])
        if (timedelta() <= local(now) - at <= timedelta(seconds=material_policy.MAX_AGE)
                and (not cloud or at >= local(cloud["at"]))
                and live.pop("scope") == _scope_id(account)
                and live.pop("layout") == base_income.layout(account, data, **(
                    {"db": db} if account.autopilot.daily.growth_multi else {}
                ))
                and not base_income._changed(account, data, at.timestamp(), db)):
            return live
    except (TypeError, KeyError, ValueError, OverflowError):
        pass
    return cloud


def _next(p, report, supply, counts):
    first = growth_special.next_job(p, supply, report, counts, {"factory": 0, "red": 0, "event": 0})
    step = growth_priority.pick(report, first, p)
    ranks = report["growth_ranks"]
    if step == growth_special.STEP:
        return step, ranks["special"][first["name"]]
    return step, ranks.get({material_policy.FARM: "farm", material_policy.CRAFT: "craft"}.get(step))


def _scope(p, report, supply, counts):
    step, rank = _next(p, report, supply, counts)
    gaps = report["growth_ranks"].get("gaps", {})
    # A ready recipe retains precedence over optional production on a tie.
    keys = {key for key in (EXP, LMD) if key in gaps and (key == EXP or p.deliver_orders)
            and (not rank or gaps[key] < rank or gaps[key] == rank and step != material_policy.CRAFT)}
    if p.growth_multi and step == growth_special.STEP and report.get("factory_product"):
        keys.add(report["factory_product"])
    return keys


def _read(s, layout, keys, counts, prior):
    from core.automation import income_live

    rooms = []
    at = local(rotation.utc_now())
    drones = {}
    policy = s.account.autopilot.daily
    previous = prior.get("drones") or {}
    rate_at = previous.get("rate_at") or previous.get("at")
    rate = previous.get("seconds_per_unit") if rate_at and at - local(rate_at) <= timedelta(minutes=15) else None
    for hint in sorted(layout, key=lambda h: h["product"] != TRADE):
        product = hint["product"]
        if policy.growth_multi and hint["station"] not in (
            policy.growth_trades if product == TRADE else policy.growth_factories
        ):
            continue
        if product == TRADE:
            if LMD not in keys:
                continue
        elif policy.growth_multi:
            need_gold = sum(r["orders"][0]["gold"] for r in rooms if r["orders"])
            if (keys == {LMD} and not (need_gold and need_gold + policy.growth_gold_reserve > counts.get(GOLD, 0))):
                continue
        elif product == GOLD:
            if not any(r["orders"] and r["orders"][0]["gold"] + policy.growth_gold_reserve >
                       counts.get(GOLD, 0) for r in rooms):
                continue
        elif EXP not in keys or product not in ("基础作战记录", "初级作战记录", "中级作战记录"):
            continue
        result = income_live.inspect(s, hint["station"], product)
        require(result["product"] == product and result["station"] == hint["station"],
                "基建实际配方或站点已变化。")
        checked = local(rotation.utc_now()).isoformat()
        orders = []
        if product == TRADE:
            gold = result["gold_stock"]
            require(material_policy.valid_count(gold) and counts.get(GOLD, gold) == gold
                    and result["money"] == counts.get(LMD), "订单余额与仓库读数不符，暂停提交。")
            counts[GOLD] = gold
            if result["ready"]:
                orders.append({"gold": result["gold"], "lmd": result["income"]})
        rooms.append({
            **hint, "at": checked, "ready": result["ready"], "queued": result["queue"],
            "remaining": result["remaining"], "efficiency": result["efficiency"],
            "idle": result["idle"], "boost_seconds": result["boost_seconds"], "orders": orders,
            "refill_off": result.get("refill_off", False) if product != TRADE else None,
            "staffed": result.get("staffed"), "level": result.get("factory_level"),
        })
        drones = {"at": checked, "count": result["drones"], "capacity": result["capacity"],
                  "seconds_per_unit": rate, "rate_at": rate_at}
    if not rooms:
        return None
    return {"source": "本号基建现场", "at": at.isoformat(), "rooms": rooms, "drones": drones}


def _relevant(report, row, relevant):
    if row["product"].endswith("双芯片"):
        return row["product"] in relevant and row["station"] == report.get("factory_station")
    unit = LMD if row["product"] in (TRADE, GOLD) else EXP
    return unit in relevant and row["rank"] == report["growth_ranks"]["gaps"].get(unit)


def _candidate(p, report, supply, counts, now):
    relevant = _scope(p, report, supply, counts)
    for row in report["income"]["actions"]:
        if row["kind"] in ("check", "staff") or not _relevant(report, row, relevant):
            continue
        if local(row["at"]) <= local(now):
            fields = (*_JOB, "previous") if row["kind"] == "switch" else _JOB
            return {k: row[k] for k in fields}
    return None


def authorize(account, data, db, owner, day, facts, usage):
    """Rebuild both the deficit and the station choice inside BEGIN IMMEDIATE."""
    grant = _approved.get()
    p = account.autopilot.daily
    if p.growth_multi:
        from core.automation import production_journal

        if facts.get("kind") == "restore":
            return production_journal.authorize_restore(account, facts)
        if production_journal.returning_batch(account, facts):
            return
    if not grant or grant[0] is not account or not p.growth_income:
        raise SafetyViolationError("基建产出缺少本次培养预算授权。")
    _, job, digest, token, revision, live = grant
    if facts.get("income_job") != job or facts.get("templates") != digest:
        raise SafetyViolationError("基建动作或授权范围已变化。")
    scan = material_policy.require_scan(db, owner, day, digest, token)
    now = rotation.utc_now()
    supply = training_supply.load(account, data, now, db=db)
    if (supply["revision"] != revision or not timedelta() <= local(now) - local(live["at"])
            <= timedelta(seconds=material_policy.MAX_AGE)):
        raise SafetyViolationError("培养目标或本次站点核实时间已变化。")
    if job["kind"] == "accelerate":
        # Re-price against the second countdown. A staffing change or a faster
        # station may have removed the need for the last drone (or all of them).
        live = deepcopy(live)
        room = next(r for r in live["rooms"] if r["station"] == job["station"]
                    and r["product"] == job["product"])
        if room["boost_seconds"] != facts["boost_seconds"]:
            raise SafetyViolationError("单架加速收益变化，需重新倒排。")
        room.update(at=local(now).isoformat(), remaining=facts["remaining"])
        live["drones"].update(count=facts["before"], at=local(now).isoformat())
    supply["income"] = live
    counts = scan["counts"]
    report = growth_special.claim_report(db, owner, day, p, scan, supply, usage["special"])
    if (not report.get("growth_ranks") or _candidate(p, report, supply, counts, now) != job
            or job["kind"] == "orders" and (facts.get("money") != counts[LMD]
                                           or facts.get("gold_stock") != counts[GOLD])):
        raise SafetyViolationError("生产、收取、加速或交付与本次培养缺口不符。")
    db.execute("UPDATE material_scan SET used=1 WHERE owner=?", (owner,))


def _wait(s, report, supply, counts, usage):
    from core.automation import growth_rest

    view = report["income"]
    step, rank = _next(s.account.autopilot.daily, report, supply, counts)
    if step not in (None, material_policy.FARM):
        return False
    gaps = report["growth_ranks"]["gaps"]
    drops = (report.get("choice") or {}).get("drops", ())
    units = {EXP if k in supply["record_xp"] else k for k in drops}
    covered = {k for k in view["covered"] if not rank or gaps[k] <= rank}
    now = local(rotation.utc_now())
    # A running trade has no guaranteed price. Keep the full CE budget, but
    # re-open the trade first if a live timer can get us there before cutoff.
    if (getattr(s, "growth_until", None) and LMD in gaps and (not rank or gaps[LMD] <= rank)
            and ("orders" not in usage["base"]["supply"] or s.account.autopilot.daily.growth_multi)
            and counts.get(GOLD, 0) > s.account.autopilot.daily.growth_gold_reserve
            and any(a["kind"] == "check" and a["rank"] == gaps[LMD] and local(a["at"]) > now
                    for a in view["actions"])):
        covered.add(LMD)
    if not covered or any(k not in covered and gaps.get(k) == rank for k in units):
        return False
    due = min((local(a["at"]) for a in view["actions"] if local(a["at"]) > now
               and (LMD if a["product"] in (TRADE, GOLD) else EXP) in covered), default=None)
    if not due or (getattr(s, "growth_until", None) and due >= local(s.growth_until)):
        return False
    growth_rest._schedule(s, due, f"等待基建产出，北京时间 {due:%m-%d %H:%M} 重新验仓和核对站点")
    return True


def prepare(s, report, supply, counts, choices, day, usage, red_wait):
    from core.automation import income_live
    from core.automation.ledger import identity

    p = s.account.autopilot.daily
    keys = _scope(p, report, supply, counts)
    if not keys:
        return False
    layout = base_income.layout(s.account, s.ledger.data_dir)
    live = _read(s, layout, keys, counts, supply.get("income") or {})
    if not live:
        return False
    owner = identity(s.account)
    with s.ledger._open(write=True) as db:
        db.execute("CREATE TABLE IF NOT EXISTS income_observation(owner TEXT PRIMARY KEY, details TEXT)")
        db.execute("INSERT OR REPLACE INTO income_observation VALUES(?,?)",
                   (owner, json.dumps({**live, "layout": layout, "scope": _scope_id(s.account)})))
    supply["income"] = live
    now = rotation.utc_now()
    current = material_policy.analyze(p, choices, counts, supply, now=now, ledger=s.ledger, owner=owner,
                                      closed=s.ledger.closed_resources(s.account, day), spent=usage["special"]["event"])
    growth_special.apply_wait(p, supply, current, counts, usage["special"], red_wait)
    require(current.get("growth_ranks"), "基建复核后无法确认培养缺口。")
    report.clear()
    report.update(current)
    if p.growth_multi:
        from core.automation import production_staff

        relevant = _scope(p, report, supply, counts)
        jobs = [row for row in report["income"]["actions"] if row["kind"] in ("produce", "check", "accelerate")
                and _relevant(report, row, relevant) and (local(row["at"]) <= local(now)
                    or row["product"] == TRADE and row["kind"] == "check")]
        if production_staff.prepare(s, supply, jobs, usage, supply["originals"]):
            return True
    job = _candidate(p, report, supply, counts, now)
    if not job and not _wait(s, report, supply, counts, usage):
        return False
    digest = s.growth_binding["income"]
    token = s.ledger.save_material_scan(s.account, day, digest, counts, choices, red_wait=red_wait)
    if job:
        marker = _approved.set((s.account, job.copy(), digest, token, supply["revision"], live))
        try:
            require(income_live.apply(s, job), "本次基建产出操作未提交。")
        finally:
            _approved.reset(marker)
    return True
