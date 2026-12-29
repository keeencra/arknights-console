"""Re-evaluate the account's combined budget after each verified operation."""

import hashlib
import json
from datetime import timedelta

from core.automation import (
    daily_policy,
    depot,
    growth_calendar,
    growth_priority,
    growth_rest,
    growth_special,
    growth_staffing,
    growth_supply,
    growth_training,
    material_policy,
    rotation,
    sanity_screen,
    training_supply,
)
from core.automation.session import ActionBlocked
from core.automation.shop_screen import require
from core.planners.monthly_card import game_date
from core.services.local_files import checked_path
from core.services.materials import resource
from core.services.overview import resolve_account_dir

STEP = "growth_sanity"
CHILDREN = {
    material_policy.FARM, material_policy.SCAN, material_policy.CRAFT,
    growth_special.STEP, growth_training.STEP, "sanity_clear", "expiring_medicine",
}


def _binding(account, data, now, supply, training, basis):
    """The approved resource set stays fixed while paid orders leave the queue."""
    p = account.autopilot.daily
    revision = growth_supply.revision(account, data, now)
    if supply and supply["revision"] != revision:
        raise ValueError("培养目标或练度在读取期间发生变化。")
    stamp = training_supply.box_digest(
        resource(checked_path(resolve_account_dir(account, data), "latest_OperBoxData.json"))
    )
    ids = supply["item_ids"] if supply else {}
    original = basis["items"] if basis else ids
    if not ids.items() <= original.items():
        raise ValueError("培养所需物品超出演练范围。")
    # Use the originally reviewed inventory manifest to bind icons, routes and
    # stage templates even after one operator has reached their target.
    manifest = {"item_ids": original, "names": list(original)}
    choices = material_policy.catalog(p, account.maa_dir, manifest)
    inputs = [revision, stamp, training["digest"] if training else None]
    medicine = sanity_screen.inputs(account, "expiring_medicine")[0] if p.expiring_medicine else None
    if medicine:
        inputs.append(medicine)
    for step in (STEP, material_policy.FARM, growth_special.STEP):
        if step == material_policy.FARM and not choices and not p.growth_activity:
            continue
        if getattr(p, step):
            inputs.append(depot.inputs(account, step, choices, manifest)[0])
    result = {"items": original, "box": stamp, "medicine": medicine}
    if p.growth_income:
        from core.automation import income_live

        result["income"] = income_live.binding(account, data)
        inputs.append(result["income"])
    if p.growth_staff or p.growth_workshop:
        from core.automation import staff_live

        result["staff"] = staff_live.binding(account, data)
        inputs.append(result["staff"])
    result["digest"] = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    return result


def preview(account, ledger, now, row, refresh, basis=None):
    p = account.autopilot.daily
    training = None
    edits = {}
    workshop_return = None
    if p.growth_workshop:
        from core.automation import workshop_journal

        view = workshop_journal.snapshot(account, ledger.data_dir, revision=growth_supply.revision(
            account, ledger.data_dir, now,
        ))
        workshop_return = view["restore"] or view["beds"]
        row["targets"].append("加工站按培养优先级、时限和心情安排干员与宿舍，逐批验费验仓。"
                              f"每日最多 {p.craft_limit} 批、{p.craft_lmd_limit} 龙门币，达标后恢复原排班。")
        if p.growth_chip_convert:
            row["targets"].append("芯片与芯片组按配对职业 3 换 2，只动用预留后的余量。")
        if p.growth_book_craft:
            row["targets"].append("技巧概要每批低卷 3 合 1，逐批核对实际产量。")
        if p.growth_karma_shifts:
            row["targets"].append("九色鹿双保底与跨班加工 · 只用培养必需的高阶合成积累业报。"
                                  + ("多宿舍协同恢复，可安排待命恢复干员，心情够用时回岗，达标恢复原排班。"
                                     if p.growth_dorms else "允许安排宿舍和满心情回岗，复核库存与计数后再继续。"))
        if p.growth_karma_pad:
            reserves = "、".join(f"{k}留{n}" for k, n in p.karma_pad_reserves.items())
            row["targets"].append(f"九色鹿实读因果，只为培养缺口额外垫刀，每日最多 {p.karma_pad_limit} 批，"
                                  f"计入加工总额度。允许使用的余料 · {reserves}。")
        elif p.growth_karma:
            row["targets"].append("九色鹿当班实读因果与业报，不为积累计数多做一批。")
        if seat := view["restore"]:
            row["targets"].append(f"加工站待恢复 · {seat['current'] or '空岗'} → "
                                  f"{seat['original'] or '原空岗'}")
        row["targets"].extend(view["notes"])
    if p.growth_multi:
        from core.automation import production_journal

        edits = production_journal.state(account, ledger.data_dir, revision=growth_supply.revision(
            account, ledger.data_dir, now,
        ))
        row["targets"].append("多站协同 · 制造站 " + "、".join(map(str, p.growth_factories))
                              + (" · 贸易站 " + "、".join(map(str, p.growth_trades)) if p.deliver_orders else "")
                              + " · 允许空闲站切换至 " + ("、".join(p.growth_products) or "无普通配方")
                              + ("，含已授权双芯片。" if p.growth_factory else "。") + "达标后恢复原计划。")
        row["targets"].extend(f"{item['room']} 待恢复 · {item['current']} → {item['original']}"
                              for item in production_journal.public(edits))
    if p.growth_auto_train:
        training = growth_training.preview(account, ledger, now, row, refresh, linked=True)
        supply = training["supply"]
        if not supply and not training["queue"] and not edits and not workshop_return:
            raise training_supply.NoMaterials("本号培养目标已达成或已支付，无需继续刷取。")
    else:
        supply = training_supply.load(account, ledger.data_dir, now)
        row["materials"] = depot.view(account, ledger, now, supply)
    if p.material_craft and not p.growth_expand:
        raise ValueError("自动合成需先展开培养总预算的合成配方。")
    if schedule := (row.get("materials") or {}).get("schedule"):
        row["targets"].append(f"按北京时间 {schedule['deadline'][:16].replace('T', ' ')} 截止倒排。"
                              + schedule["message"])
    if p.growth_staff:
        row["targets"].append("按当前缺口安排训练协助、指定制造站和宿舍换班，每班每间最多一次，达标即停。")
        if not (supply or {}).get("staff"):
            row["targets"].append("本号排班或心情待核实，材料齐后先复扫岗位，现场核实前不换人。")
        elif training["queue"]:
            _, job = training["queue"][0]
            changes = growth_staffing.requests(p, supply, job, row["daily_usage"]["base"]["rooms"])
            row["targets"].extend(f"备齐后核实 {r['room']} · {r['name']} · 心情至少 {r['min_morale']}"
                                  for r in changes)
    if p.growth_income:
        scope = "授权站合计" if p.growth_multi else "原配方"
        drones = "授权站共享" if p.growth_multi else p.drone_product + " 每日最多加速一次，"
        row["targets"].append(f"按培养缺口逐站收货，{scope}每日最多新生产 {p.growth_production_limit} 件。"
                              + (f"交付后保留赤金 {p.growth_gold_reserve}。" if p.deliver_orders else "不交付。")
                              + (f"{drones}上限 {p.drone_limit} 架，"
                                 f"保留 {p.drone_reserve} 架。" if p.base_drone else "不加速。"))
    if supply and p.material_farm:
        if p.growth_penguin:
            row["targets"].append("按企鹅物流国服样本和本号已核实实收估算理智，逐场回仓重算。数据不足时沿用原选关。")
        choices = row["materials"]["choices"]
        if choices:
            row["targets"].append("可选材料关（按开放日筛选） · " + "、".join(
                f"{c['stage']}（{c['cost']} 理智）" for c in choices
            ))
        elif not (p.growth_special or p.material_craft or p.growth_auto_train or p.growth_income):
            raise ValueError("没有可核实的培养材料关卡，请检查清单和掉落表。")
    binding = _binding(account, ledger.data_dir, now, supply, training, basis)
    row.update(growth_binding=binding, daily_digest=binding["digest"])
    if basis is not None and basis != binding:
        raise ValueError("培养目标、练度或作战识别资源已变化。")


def _current(s):
    now = rotation.utc_now()
    p = s.account.autopilot.daily
    data = s.ledger.data_dir
    if p.growth_auto_train:
        training = growth_training.prepare(s.account, data, now)
        supply = training["supply"]
    else:
        training = None
        supply = training_supply.load(s.account, data, now)
    if _binding(s.account, data, now, supply, training, s.growth_binding) != s.growth_binding:
        raise ActionBlocked("培养目标、干员档案或候选关资源变化，停止执行。")
    return training, supply


def _next_training(s, plan, counts, usage):
    """Do not defer a ready high-priority step just to fill a later stockpile."""
    if not plan or not plan["queue"]:
        return False, ""
    step, job = plan["queue"][0]
    if job and job["costs"] and growth_training.shortage(job, plan["supply"], counts):
        return False, ""
    p = s.account.autopilot.daily
    reason = growth_training.stop_reason(plan, p, usage)
    if reason:
        if not growth_training.stop_reason(plan, p, daily_policy.usage(None, "", game_date())):
            reason = growth_rest.reset(s, reason)
        return True, reason
    if not s.remaining:
        return True, growth_rest.reset(s, "已达到本轮提交上限")
    if (p.growth_staff and step == growth_training.OP and job["kind"] == "mastery"
            and growth_staffing.prepare(s, plan["supply"], job, usage)):
        return True, s.growth_wait["reason"] if s.growth_wait else ""
    s.step, s.daily_digest = growth_training.STEP, plan["digest"]
    before = s.verified_count
    message = growth_training.execute(s, single=True, counts=counts)
    if s.growth_block or s.growth_wait:
        return True, s.growth_block or message
    if not job or s.module_failure or before == s.verified_count:
        return True, message
    if step == growth_training.OP and job["kind"] == "mastery":
        return True, growth_rest.reset(s, message + " 等待专精训练")
    s.log(message)
    return True, ""


def _supply_step(s, supply, counts, usage, day, *, red_wait=None):
    from core.automation import (
        growth_schedule,
        production_recovery,
        sanity_daily,
        workshop,
        workshop_cycle,
        workshop_journal,
    )
    from core.automation.ledger import identity

    p = s.account.autopilot.daily
    choices = material_policy.catalog(p, s.account.maa_dir, supply)
    report = material_policy.analyze(p, choices, counts, supply, closed=s.ledger.closed_resources(s.account, day),
                                     ledger=s.ledger, owner=identity(s.account), spent=usage["special"]["event"])
    if not report.get("growth_ranks"):
        raise ActionBlocked(report["reason"] or "培养库存未核实。")
    growth_special.apply_wait(p, supply, report, counts, usage["special"], red_wait)
    if (p.growth_workshop and s.remaining and usage["crafted"] < p.craft_limit
            and "workshop_seat" not in supply and report["next_craft"]):
        first = growth_special.next_job(p, supply, report, counts, {"red": 0, "event": 0, "factory": 0})
        if growth_priority.pick(report, first, p) == material_policy.CRAFT:
            seat = workshop_cycle.inspect(s, supply)
            with workshop_journal.observed(s.account, supply["revision"], seat):
                return _supply_step(s, {**supply, "workshop_seat": seat}, counts, usage, day, red_wait=red_wait)
    if (p.growth_multi and not p.growth_auto_train and supply["originals"]
            and not report["training"]["jobs"] and all(r["gap"] == 0 for r in report["rows"])):
        depot.register(s, day, counts, choices, supply)
        return None, production_recovery.finish(s, "培养材料已备齐。")
    if p.growth_income and s.remaining:
        from core.automation import growth_income

        if growth_income.prepare(s, report, supply, counts, choices, day, usage, red_wait):
            return None, s.growth_wait["reason"] if s.growth_wait else ""
    deferred = report["deferred"]
    special = growth_special.next_job(p, supply, report, counts, {"red": 0, "event": 0, "factory": 0})
    step = growth_priority.pick(report, special, p)
    s.growth_forecast = report.get("schedule")
    if step == material_policy.FARM and growth_schedule.defer(s, s.growth_forecast):
        depot.register(s, day, counts, choices, supply)
        return None, s.growth_wait["reason"] + "。"
    if not step or not s.remaining:
        # Keep the final physical count visible even when the last permitted
        # run filled the gap. This parent digest cannot authorize a child.
        depot.register(s, day, counts, choices, supply)
        if not step:
            return None, growth_rest.opening(s, deferred, report["reason"] or "没有可执行的补缺动作，保留剩余理智。")
        return None, growth_rest.reset(s, "已达到本轮提交上限")
    if step == growth_special.STEP:
        job = growth_special.next_job(p, supply, report, counts, usage["special"])
        if not job or job["name"] != special["name"]:
            return None, growth_rest.reset(s, "在先制造或兑换已达今日额度", deferred)
        if p.growth_multi and job["kind"] == "factory" and not report.get("factory_station"):
            rooms = report["income"]["rooms"]
            waits = [r["remaining"] for r in rooms if r["product"] != "龙门商法" and r.get("remaining")]
            if waits:
                return None, production_recovery.due(s, min(waits), "双芯片等待授权制造站空闲")
            return None, production_recovery.next_shift(s, "未核实可用的双芯片站，保留在制订单")
        if (p.growth_staff and not p.growth_multi and job["kind"] == "factory"
                and growth_staffing.prepare(s, supply, job, usage, choices=choices)):
            return None, s.growth_wait["reason"] if s.growth_wait else ""
    elif step == material_policy.FARM:
        if not daily_policy.growth_remaining(p, usage):
            return None, growth_rest.reset(s, "培养作战已达每日上限")
        if usage["combat"][step] >= p.material_runs:
            red = [r for r in deferred if r["family"] == "AP"]
            return None, growth_rest.reset(s, "材料关已达每日上限", red)
    elif step == material_policy.CRAFT:
        cost = report["next_craft"]["cost"]
        if cost > p.craft_lmd_limit:
            return None, "单件合成费用超过每日额度，停止并保留理智。"
        if usage["crafted"] >= p.craft_limit or usage["craft_lmd"] + cost > p.craft_lmd_limit:
            return None, growth_rest.reset(s, "合成已达今日额度", deferred)
        if p.growth_workshop:
            require("workshop_seat" in supply, "加工站需要重新核实当班干员。")
            stop = workshop_cycle.prepare(s, supply, report, usage)
            if stop is not None:
                return None, stop
            row = workshop_cycle.first(report)
            readings = supply.get("workshop_meters", {})
            if (meter := row.get("meter")) and meter["name"] not in readings:
                _, templates, _ = depot.inputs(s.account, step, choices, supply)
                worker = workshop_cycle.worker(row, supply)
                if p.growth_karma_shifts:
                    measured = workshop.read_meters(s, templates, report["next_craft"], worker)
                else:
                    measured = {meter["name"]: workshop.read_meter(s, templates, report["next_craft"], worker)}
                require(meter["name"] in measured and all(
                    type(n) is int and 0 <= n < {"因果": 40, "业报": 80}.get(k, 0)
                    and (k not in readings or readings[k] == n) for k, n in measured.items()
                ) and game_date() == day
                        and not s.pending and not s.finish_requested(), "九色鹿计数或本轮授权待核实。")
                s.authorize()
                readings = {**readings, **measured}
                with workshop_journal.measured(s.account, supply["revision"], readings):
                    return _supply_step(s, {**supply, "workshop_meters": readings}, counts, usage, day,
                                        red_wait=red_wait)
    s.step = step
    s.daily_digest, templates, _ = depot.inputs(s.account, step, choices, supply)
    if step == growth_special.STEP:
        from core.automation.growth_shop import DailySpendLimit

        try:
            stock, message = growth_special.execute(s, linked_counts=counts, red_wait=red_wait)
        except growth_special.RedClosed as exc:
            require(red_wait is None, "红票报价状态反复变化，停止本次补缺。")
            return _supply_step(s, supply, counts, usage, day, red_wait=exc.args[0])
        except DailySpendLimit as exc:
            return None, growth_rest.reset(s, str(exc), deferred)
        s.log(message)
        return stock, s.growth_block or (growth_rest.opening(s, deferred, message) if s.growth_wait else "")
    token, _, _ = depot.register(s, day, counts, choices, supply, red_wait=red_wait)
    if step == material_policy.CRAFT:
        options = {"worker": workshop_cycle.worker(workshop_cycle.first(report), supply)} if p.growth_workshop else {}
        if p.growth_karma_shifts:
            options["readings"] = supply.get("workshop_meters", {})
        if not workshop._one(s, templates, report["next_craft"], token, day, **options):
            return None, "本步合成未提交，保留培养所需龙门币。"
    else:
        chosen = report["choice"]
        result = sanity_daily.Combat(s).farm(chosen["stage"], choice=chosen, token=token)
        s.home()
        s.log(result)
        if s.growth_wait or s.growth_block:
            return None, s.growth_block or growth_rest.opening(s, deferred, result)
    return None, ""


def execute(s):
    from core.automation import growth_medicine, workshop_cycle

    parent, digest = s.step, s.daily_digest
    day = game_date()
    s.growth_wait, s.growth_block, s.growth_dose = None, "", None
    restored = None
    counts = None
    try:
        while not s.finish_requested():
            s.step, s.daily_digest = parent, digest
            s.authorize()
            require(day == game_date() and not s.pending, "游戏日变化或存在待核实记录。")
            try:
                plan, supply = _current(s)
            except training_supply.NoMaterials as exc:
                return str(exc)
            if not supply and not (plan and plan["queue"]):
                return workshop_cycle.finish(s, "培养目标已达成，停止刷取和培养。")
            now = rotation.utc_now()
            if growth_rest.next_reset(now) - now <= timedelta(minutes=10):
                return growth_rest.reset(s, "临近游戏日切换，暂停新操作")
            usage = s.ledger.daily_usage(s.account, day)
            s.growth_timed = bool(supply and any(
                o.get("deadline") for o in [*supply["orders"], *supply.get("work_items", ())]
            ))
            s.growth_forecast = None
            before = s.verified_count
            if supply and counts is None:
                _, templates, icons = depot.inputs(s.account, STEP, [], supply)
                counts = depot.observe(s, templates, icons, supply)
            trained, stop = _next_training(s, plan, counts, usage)
            if trained:
                counts = None
            else:
                try:
                    counts, stop = _supply_step(s, supply, counts, usage, day)
                except growth_special.OfferDeferred as exc:
                    s.log(str(exc))
                    counts = None
                    continue
                except sanity_screen.StageClosed as exc:
                    if s.step not in (material_policy.FARM, growth_special.STEP):
                        raise
                    growth_calendar.observe(s, day, exc)
                    counts = None
                    continue
            if s.growth_dose and s.growth_wait:
                if s.verified_count != before:
                    return stop
                if s.growth_dose["source"] in (material_policy.FARM, "red") and not growth_calendar.stage_open(
                    s, s.growth_dose["stage"]
                ):
                    s.growth_wait = s.growth_dose = counts = None
                    continue
                # All source routes return to the verified home before the
                # medicine panel can be opened. Never reuse a post-dose scan.
                restored, message = growth_medicine.try_one(s, day, restored)
                if restored is not None:
                    s.log(message)
                    counts = None
                    continue
                if s.growth_wait and s.growth_wait.get("opening"):
                    return "本次未用药。" + s.growth_wait["reason"] + "。"
                return message or stop
            restored = None
            if stop:
                return stop
            if before == s.verified_count:
                return "当前步骤未能推进，停止并保留剩余理智。"
        return "已请求停止，本次不再提交。"
    finally:
        s.growth_assistant = None
        s.growth_timed = False
        s.growth_forecast = None
        s.step, s.daily_digest = parent, digest
