"""Availability is live evidence. It never narrows the signed list of allowed stages."""

from core.automation import growth_resources, opening_cache, stage_calendar
from core.automation.safety import SafetyViolationError
from core.planners.monthly_card import game_date


def closed(db, owner, day):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='growth_closures' AND type='table'").fetchone():
        return ()
    return tuple(r[0] for r in db.execute(
        "SELECT family FROM growth_closures WHERE owner=? AND day=?", (owner, day),
    ))


def mark_closed(db, owner, day, stage):
    key = stage_calendar.family(stage)
    if (not key or day != game_date() or key in closed(db, owner, day)
            or db.execute("SELECT 1 FROM actions WHERE outcome='pending'").fetchone()):
        raise SafetyViolationError("关卡关闭记录重复、跨日或有待核实操作。")
    _record(db, owner, day, key)


def _record(db, owner, day, key):
    db.execute("""CREATE TABLE IF NOT EXISTS growth_closures(
        owner TEXT, family TEXT, day TEXT NOT NULL, PRIMARY KEY(owner, family))""")
    db.execute("INSERT OR REPLACE INTO growth_closures VALUES(?,?,?)", (owner, key, day))


def defer_offer(db, owner, day, job, sold):
    key = f"{'event' if sold else 'funds'}:{job['activity']['id']}:{job['name']}"
    if (day != game_date() or key in closed(db, owner, day)
            or db.execute("SELECT 1 FROM actions WHERE outcome='pending'").fetchone()):
        raise SafetyViolationError("活动商品重复跳过、跨日或有待核实操作。")
    _record(db, owner, day, key)


def recheck_balance(db, owner, day, cid):
    # A verified material replay may have earned coins, even if it did not
    # produce the wanted material. Keep sold-out evidence, forget only funds.
    prefix = f"funds:{cid}:"
    for key in closed(db, owner, day):
        if key.startswith(prefix):
            db.execute("DELETE FROM growth_closures WHERE owner=? AND day=? AND family=?", (owner, day, key))


def _other_gaps(report, supply, eligible):
    """Keep working on the same priority while its records or cash are in production."""
    covered = report.get("income", {}).get("covered", {})
    ranks = report.get("growth_ranks", {})
    if not covered:
        return

    def unit(name):
        return growth_resources.EXP if name in supply["record_xp"] else name

    training = report["training"]
    if "special" in training:
        training["special"] = [job for job in training["special"] if unit(job["name"]) not in covered]
    if not report.get("choice"):
        return

    def needed(option):
        return any(unit(k) not in covered and ranks["gaps"].get(unit(k)) == ranks["farm"]
                   for k in option["drops"])

    if not needed(report["choice"]):
        other = min((c for c in eligible if needed(c)), key=lambda c: c["cost"], default=None)
        if other:
            report["choice"] = other
            report["reason"] = f"等待基建产出，先刷同优先级其他缺口 {other['stage']}。"


def allocate(p, supply, choices, counts, now, observed, *, ledger=None, db=None, spent=0, owner=None):
    from core.automation import growth_currency, growth_schedule, training_supply

    timed = any(order.get("deadline") for order in [*supply["orders"], *supply.get("work_items", ())])
    if timed or p.growth_income or p.growth_workshop:
        from core.planners.daily_budget import local

        energy, today = (ledger.growth_calendar_context(owner, now, p) if ledger and db is None
                         else growth_schedule.context(db, owner, now, p))
        if p.growth_workshop:
            supply = {**supply, "workshop_limit": max(0, p.craft_lmd_limit - today["fees"]),
                      "workshop_slots": max(0, p.craft_limit - today["craft"]),
                      "padded": today.get("padded", 0),
                      "workshop_shifted": energy.get("base", {}).get("rooms", []),
                      "workshop_rests": energy.get("base", {}).get("workshop_rests", {}),
                      "workshop_fee_cap": p.craft_lmd_limit,
                      "workshop_day": game_date(now), "workshop_cap": p.craft_limit, "workshop_now": local(now)}

    stages = [row["stage"] for row in choices]
    stages.extend(r["stage"] for r in growth_currency.stages(p, "red"))
    notice = None
    if p.growth_auto_open:
        if db is not None:
            notice = opening_cache.read(db, now)
        elif ledger is not None:
            notice = ledger.opening_notice(now)
    openings = stage_calendar.summary(p, stages, now, observed, notice["windows"] if notice else ())
    unavailable = {stage: row for row in openings if not row["open"] for stage in row["stages"]}
    eligible = [c for c in choices if c["stage"] not in unavailable]
    activity, offers = None, {}
    if p.growth_activity:
        from core.automation import activity_cache, activity_policy

        activity = (activity_cache.read(db, now) if db is not None else
                    ledger.activity_notice(now) if ledger else activity_cache.result())
        dynamic, offers = activity_policy.candidates(p, supply, activity, now, observed, spent)
        if timed:
            dynamic = growth_schedule.reachable(dynamic, activity, now, energy, p)
        eligible.extend(dynamic)
    if p.growth_penguin:
        from core.automation import growth_feedback, penguin_cache, penguin_plan

        if db is not None:
            statistics = penguin_cache.read(db, now, detail=True)
        elif ledger is not None:
            statistics = ledger.penguin_notice(now, detail=True)
        else:
            statistics = penguin_cache.result(detail=True)
        opportunities = offers
        if activity and any(key.startswith("funds:") for key in observed):
            # A low wallet prevents another visit until a verified event run.
            # A material stage may itself fund a pack. Sold-out items stay excluded.
            blocked = [key for key in observed if not key.startswith("funds:")]
            _, opportunities = activity_policy.candidates(p, supply, activity, now, blocked, spent)
        samples = (ledger.growth_samples(owner, now) if ledger and owner and db is None
                   else growth_feedback.read(db, owner, now))
        report = penguin_plan.plan(p, supply, eligible, counts, offers, spent, statistics,
                                   opportunities=opportunities, feedback=samples, now=now)
        samples.jobs(p, report, now)
        report["feedback"] = samples.summary()
    else:
        report = training_supply.allocate(supply, eligible, counts, offers=offers)
    if activity:
        report["activity"] = activity
    if p.growth_multi:
        from core.planners.multi_budget import select_factory

        if today["factory"] < p.growth_factory_limit:
            select_factory(p, supply, report, energy["base"], counts)
        if timed and (station := report.get("factory_station")) and station != p.growth_station:
            # The work forecast must not borrow a different line's measured cycle.
            chosen = p.model_copy(update={"growth_station": station})
            energy, today = (ledger.growth_calendar_context(owner, now, chosen) if ledger and db is None
                             else growth_schedule.context(db, owner, now, chosen))
    if timed:
        routes = []
        if p.growth_penguin and statistics["state"] == "ready":
            routes = list(penguin_plan._routes(supply, [*choices, *dynamic] if activity else choices,
                                               statistics["rows"], samples, opportunities, now))
        report["schedule"] = growth_schedule.schedule(
            p, supply, report, now, energy, today, routes, offers, observed, notice["windows"] if notice else (),
            eligible=eligible, counts=counts,
        )
    elif p.growth_income:
        from core.planners.income_budget import projection

        projection(p, supply, report, counts, now, energy["base"]).project(report)
    if report.get("workshop") and report.get("schedule"):
        report["schedule"]["workshop"] = report["workshop"]
    if p.growth_income:
        _other_gaps(report, supply, eligible)
    gaps = report["training"].get("farm_gaps", {})
    delayed = {}
    if p.material_farm and gaps:
        for option in choices:
            row = unavailable.get(option["stage"])
            if not row:
                continue
            for name in option["drops"]:
                if name in supply.get("record_xp", {}):
                    name = growth_resources.EXP
                if gaps.get(name, 0) > 0:
                    delayed[row["family"]] = row
                    break
    report.update(openings=openings, deferred=list(delayed.values()))
    if activity:
        report["deferred"].extend(activity_policy.next_openings(p, supply, report, now, observed, spent))
    if notice:
        report["notice"] = notice
    if delayed:
        note = "、".join(delayed) + " 暂未开放。"
        report["reason"] = report["reason"] + note if report["choice"] else note
    return report


def red_closure(report):
    return next((r for r in report.get("openings", ()) if r["family"] == "AP" and not r["open"]), None)


def stage_open(s, stage):
    from core.automation import rotation

    p = s.account.autopilot.daily
    if not (p.growth_resources and p.material_mode == "growth" and stage_calendar.family(stage)):
        return True
    now = rotation.utc_now()
    observed = s.ledger.closed_resources(s.account, game_date(now))
    windows = s.ledger.opening_notice(now)["windows"] if p.growth_auto_open else ()
    return stage_calendar.status(p, stage, now, observed, windows)["open"]


def observe(s, day, exc):
    """Only a recognized closure before a claim can be recovered automatically."""
    p = s.account.autopilot.daily
    if (s.pending or not p.growth_resources or p.material_mode != "growth"
            or day != game_date() or s.finish_requested()):
        raise exc
    s.home()
    s.ledger.record_closed(s.account, day, exc.stage)
    s.log(f"{exc.stage} 画面确认未开放，本号本游戏日跳过同类关卡，重新核对缺口。")
