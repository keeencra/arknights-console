"""A single dose is conditional on the next live, inventory-backed battle."""

from datetime import timedelta

from core.automation import (
    daily_policy,
    depot,
    growth_currency,
    growth_priority,
    growth_rest,
    growth_schedule,
    growth_special,
    growth_training,
    material_policy,
    medicine_screen,
    module_access,
    module_jobs,
    module_policy,
    rotation,
    sanity_policy,
    sanity_screen,
    training_supply,
)
from core.automation.safety import SafetyViolationError
from core.automation.sanity_daily import TERMINAL, Combat
from core.automation.shop_screen import require
from core.planners.monthly_card import game_date

STEP = "expiring_medicine"


def _check(ok):
    if not ok:
        raise SafetyViolationError("培养关卡、缺口、库存或今日额度已变化，禁止用药。")


def _module(account, data, db, owner, day, usage, need, origin):
    p = account.autopilot.daily
    _check(p.growth_auto_train and p.module_training and usage["module_runs"] < p.module_mission_runs)
    plan = growth_training.prepare(account, data, db=db, recovery=False)
    step, job = plan["queue"][0]
    state = plan["states"][module_policy.STEP]
    _check(step == module_policy.STEP and job and job == origin["job"]
           and plan["digest"] == origin["digest"] and state["digest"] == origin["templates"])
    supply = plan["supply"]
    digest = depot.inputs(account, growth_training.STEP, [], supply)[0]
    counts = material_policy.require_scan(db, owner, day, digest, origin["scan"], [])["counts"]
    _check(not growth_training.shortage(job, supply, counts))
    stage, cost = need["stage"], need["cost"]
    if need["source"] == "module_mission":
        i, progress = origin["mission"], origin["progress"]
        _check("mission" in p.module_actions and type(i) is int and 1 <= i <= job["missions"]
               and module_policy.valid_progress(progress, job, state["progress"].get(job["module"]))
               and progress[i - 1][0] < progress[i - 1][1]
               and module_policy.routes(p, job, state).get(i) == stage
               and module_policy.title(job, "mission", i, stage) not in usage["module_stalled"]
               and module_policy.available(state, p, usage, job, i))
        route = module_policy.route_for(p, job, i, state)
        _check(state["limits"].get(module_jobs.key(route), cost) == cost)
    else:
        _check(p.module_push and usage["module_pushes"] < p.module_push_limit
               and usage["module_prts_runs"] < p.module_prts_runs
               and ("mission" in p.module_actions or origin.get("unlock_role"))
               and origin["stage"] == stage and origin["node_type"] == "battle"
               and module_jobs.within(p, usage, origin["copilot"])
               and (not origin["cross"] or p.module_cross_chapter and usage["module_cross"] < p.module_cross_limit))
        intent = dict(origin, kind="prerequisite", sanity=cost, first=True, difficulty="normal", method="copilot")
        _check(module_access.check(state, p, module_access.title(intent), intent, planning=True))
    db.execute("UPDATE material_scan SET used=1 WHERE owner=?", (owner,))


def authorize(account, data, db, owner, day, facts, usage):
    """Consume the originating scan once under the same lock as the dose claim."""
    p = account.autopilot.daily
    try:
        _check(sanity_screen.inputs(account, STEP)[0] == facts["templates"])
        need, origin = facts["need"], facts["origin"]
        kind, stage = need["source"], need["stage"]
        if kind in ("module_mission", "module_prerequisite"):
            _module(account, data, db, owner, day, usage, need, origin)
            return
        _check(daily_policy.growth_remaining(p, usage))
        supply = training_supply.load(account, data, db=db)
        choices = material_policy.catalog(p, account.maa_dir, supply)
        step = material_policy.FARM if kind == material_policy.FARM else growth_special.STEP
        _check(origin["templates"] == depot.inputs(account, step, choices, supply)[0])
        report = growth_priority.authorize(p, db, owner, day, step, origin, supply, choices, usage)
        if step == material_policy.FARM:
            _check(not growth_schedule.natural_only(report.get("schedule")))
            _check(p.material_farm and sanity_policy.remaining(p, step, usage["combat"]))
            material_policy.consume(db, owner, day, p, stage, {**origin, "cost": need["cost"]},
                                    supply, choices=choices, spent=usage["special"]["event"])
            return
        account.autopilot.check_growth_shop()
        quota = daily_policy.special_usage(p, usage)
        job, quote = origin["job"], origin["quote"]
        _check(job["kind"] == kind and origin["action"] == "farm" and origin["game_day"] == day
               and origin["stage"] == stage and origin["cost"] == need["cost"]
               and growth_currency.valid_quote(p, job, quote, quota) and growth_currency.time_for_battle(quote)
               and growth_currency.gap(job, quote) == origin["gap"] > 0
               and growth_currency.remaining(p, kind, quota)
               and not growth_currency.select(p, quota, kind, origin["gap"], facts["before"], job=job, quote=quote)
               and any(r["stage"] == stage and r["cost"] == need["cost"]
                       for r in growth_currency.stages(p, kind, job)))
        if p.growth_penguin:
            preferred = growth_currency.select(p, quota, kind, origin["gap"], job=job, quote=quote)
            _check(preferred and preferred["stage"] == stage and preferred["cost"] == need["cost"])
        growth_special.consume(db, owner, day, p, stage, origin, supply, choices, quota)
    except SafetyViolationError:
        raise
    except (IndexError, KeyError, ValueError, TypeError, OSError) as exc:
        raise SafetyViolationError("无法核实用药对应的培养任务。") from exc


def try_one(s, day, restored):
    """Return a new sanity reading to force a fresh decision, or keep the natural wake."""
    request, s.growth_dose = s.growth_dose, None
    p = s.account.autopilot.daily
    require(p.growth_sanity and p.expiring_medicine and not s.pending and day == game_date(),
            "按需用药授权、游戏日或待核实状态变化。")
    if restored is not None:
        require(request["observed"] >= restored, "用药后关卡理智与回执冲突，禁止再次用药。")
    if s.finish_requested() or s.module_failure:
        s.growth_wait = None
        return None, "已停止培养，本轮不用药。"
    now = rotation.utc_now()
    if growth_rest.next_reset(now) - now <= timedelta(minutes=10):
        return None, growth_rest.reset(s, "临近换日，保留药剂")
    if request["source"] == material_policy.FARM and growth_schedule.natural_only(getattr(s, "growth_forecast", None)):
        return None, "当日倒排场次可由自然恢复覆盖，保留药剂，等待恢复后重新核对。"
    required = 2
    if (request["source"].startswith("module_") and p.module_switch_form
            and module_access.desired(request["origin"]["job"])):
        required += 1 + int(p.module_restore_form)
    if s.remaining < required:
        return None, "未留足用药和后续作战的提交次数，保留药剂。"
    usage = s.ledger.daily_usage(s.account, day)
    if not sanity_policy.remaining(p, STEP, usage["combat"]):
        return None, "今日用药额度已用完，等待自然恢复。"
    s.step = STEP
    s.daily_digest = s.growth_binding["medicine"]
    route = Combat(s)
    terminal = route.terminal()
    before, cap = terminal.sanity()
    require(cap == request["capacity"] and before >= request["observed"], "关卡与终端理智读数冲突。")
    minimum = request["minimum"] + p.sanity_reserve
    if before >= minimum:
        s.home()
        s.growth_wait = None
        return before, "终端理智已够一场，跳过用药，重新核对培养缺口。"
    target = request["cost"] + p.sanity_reserve
    need = {k: request[k] for k in ("stage", "cost", "source", "reserve")}
    need["gap"] = target - before
    point = terminal.label({f"{before}/{cap}", f"理智{before}/{cap}"}, sanity_screen.SANITY)
    s.tap(terminal.frame, *point, wait=1.5)
    page = sanity_screen.CombatScreen(s.capture(medicine_dialog=True), route.templates, bill=True)
    page, selected = medicine_screen.choose(
        s, page, before, cap, target, p.expiry_hours, p.growth_medicine_fallback,
    )
    if getattr(s, "growth_timed", False):
        from core.automation import growth_energy

        batches = growth_energy.observe_medicines(page, before, cap)
        s.ledger.observe_growth_energy(s.account, before, cap, batches)
    now = rotation.utc_now()
    if growth_rest.next_reset(now) - now <= timedelta(minutes=10):
        selected = None
    if selected:
        point, facts = selected
        require(s.remaining >= required and game_date() == day and not s.finish_requested(),
                "用药前提交额度、游戏日或授权状态变化。")
        route.begin(sanity_policy.GROWTH_MEDICINE, before, **facts, need=need, origin=request["origin"])
    else:
        point = page.xy(110, 360)
    back = route.tap(page, point)
    require(any(t in back.text for t in TERMINAL) and back.match("UseMedicine")[0] < 0.70,
            "未核实关闭用药页并返回终端。")
    after, limit = back.sanity()
    require(cap == limit, "用药前后理智上限变化。")
    if not selected:
        require(before == after, "未确认用药但理智发生变化，停止核对。")
        s.home()
        if growth_rest.next_reset(now) - now <= timedelta(minutes=10):
            return None, growth_rest.reset(s, "临近换日，保留药剂")
        growth_rest.recovery(s, after, limit, request["minimum"])
        return None, "没有符合授权且不会溢出的理智药，等待自然恢复。"
    s.verified({"quantity": 1, "closed": True, "after": after})
    s.home()
    s.growth_wait = None
    return after, f"{need['stage']} 含保留额还差 {need['gap']} 理智，已核实用药 1 瓶，理智 {before} → {after}。"
