"""Read both saved plans against one local snapshot. No draft or write path."""

from collections import Counter
from datetime import datetime
from pathlib import Path
from sqlite3 import DatabaseError

from core.config import AccountConfig
from core.planners.daily_budget import local
from core.planners.growth_budget import Kind, estimate
from core.services import growth_drops, modules, plan_data, training


def _time(value: str | datetime) -> str:
    stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    if stamp.tzinfo:
        stamp = stamp.astimezone()
    return stamp.strftime("%Y-%m-%d %H:%M:%S")


def _beijing(stamp):
    return local(stamp).strftime("%Y-%m-%d %H:%M")


def _schedule(account, data, targets, modules_plan, priority, first, craft, *, output=None,
              stock=None, raw_costs=None):
    """Use the read-only daily projection only when it covers the displayed scenario."""
    if not any(t.get("deadline") for t in targets) and not (
        account and (account.autopilot.daily.growth_income or account.autopilot.daily.growth_workshop)
    ):
        return None
    from core.automation import depot, growth_schedule, rotation, training_supply
    from core.automation.ledger import Ledger

    now = rotation.utc_now()
    orders = [
        {"kind": t["kind"], "operator": t["name"], "step": t["label"],
         "priority": t["priority"], "deadline": t.get("deadline")}
        for t in targets
    ]
    p = account.autopilot.daily if account else None
    mismatch = "请同步本号托管设置，启用培养总预算、资源补缺、刷材料和理智联动，并核对优先级、顺序与合成范围。"
    empty = growth_schedule.empty(orders, now, p.sanity_reserve if p else 0, mismatch)
    if (not account or not account.autopilot.enabled or not account.autopilot.expected_uid
            or not (p.material_mode == "growth" and p.growth_sanity and p.growth_resources
                    and (p.material_farm or p.growth_auto_train))
            or (priority, first, craft) != (p.growth_priority, p.growth_first, p.growth_expand)
            or any(t.priority <= priority and (t.priority > p.module_priority or t.level > p.module_max_level)
                   for t in modules_plan.targets)
            or (p.growth_auto_train and any(t["kind"] == "training" and t["priority"] > p.training_priority
                                           for t in targets))):
        return empty
    try:
        ledger = Ledger(data)
        if p.growth_workshop and output is not None:
            from core.automation import workshop_journal

            output["workshop"] = workshop_journal.snapshot(account, data)
        if p.growth_multi and output is not None:
            from core.automation import production_journal
            from core.planners.income_budget import projection

            # Keep the return list visible when the final paid level removes
            # the last order and there is no longer a material schedule.
            if edits := production_journal.state(account, data):
                data_only = {"originals": edits}
                current = {"rows": [], "training": {}}
                output["income"] = projection(p, data_only, current, {}, now, {}).view
        supply = training_supply.load(account, data, now)
        remaining = [order for order, target in zip(orders, targets, strict=True)
                     if target["materials"] or target["jobs"] or target["warnings"]]
        if not supply:
            return empty
        saved = [*supply["orders"], *(r for r in supply.get("work_items", ()) if "active" in r)]
        remaining_goals = growth_schedule.goals(remaining)
        if any(g not in remaining_goals for g in growth_schedule.goals(saved)):
            if output and output.get("workshop") and supply.get("conversions"):
                output["workshop"]["notes"].append("本地目标与托管任务不同，备料表保留原试算。")
            return empty
        view = depot.view(account, ledger, now, supply)
        plan = view.get("schedule")
        if output is not None and view.get("income"):
            output["income"] = view["income"]
        if output is not None and view.get("workshop"):
            output["workshop"] = view["workshop"]
            if p.growth_workshop and craft and supply.get("conversions"):
                from core.planners.workshop_totals import reconcile

                reconcile(output, supply, view, stock, raw_costs)
        if plan and plan.get("work") and not plan["days"]:
            return plan
        if not plan or not view["current_day"] or not plan["days"]:
            return growth_schedule.empty(
                orders, now, p.sanity_reserve, "请同步本游戏日完整的仓库库存，战前已使用的读数不能用于倒排。", plan,
            )
        notes = [f"倒排依据{view['source']}（北京时间 {_beijing(view['at'])}），备料清单沿用本地导出。"]
        if view.get("penguin", {}).get("state") == "ready" and any(day["runs"] for day in plan["days"]):
            notes.append("掉落统计来自企鹅物流数据统计（https://penguin-stats.io/），CC BY-NC 4.0。")
        return {**plan, "notes": [*notes, *plan["notes"]]}
    except training_supply.TrainingInProgress as exc:
        return growth_schedule.paid_report(account, ledger, now, exc.order)["schedule"] if empty else None
    except training_supply.NoMaterials:
        if not empty:
            return None
        return {**empty, "status": "ready", "expected_sanity": 0, "shortfall": 0,
                "message": "当前范围的目标已达成或已支付，无需继续备料。"}
    except (DatabaseError, OSError, ValueError, KeyError, TypeError, OverflowError):
        if not empty:
            return None
        return {**empty, "message": "请同步本号干员练度、培养计划和仓库库存，并核对托管设置。"}


def _schedule_lines(plan):
    def amount(n):
        return f"{n:,}" if n is not None else "待核实"

    def stamp(value):
        return local(value).strftime("%Y-%m-%d %H:%M:%S") if value else "待核实"

    def duration(seconds):
        if seconds is None or seconds < 0:
            return "待核实"
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        spans = ((hours, "小时"), (minutes, "分"), (seconds, "秒"))
        return " ".join(f"{n} {unit}" for n, unit in spans if n) or "0 秒"

    lines = ["", "【按日培养计划】", f"北京时间 · 试算于 {_beijing(plan['as_of'])} · 04:00 切换游戏日"]
    for goal in plan["goals"]:
        due = _beijing(goal["deadline"]) + " 截止" if goal["deadline"] else "未设截止"
        lines.append(f"P{goal['priority']} · {goal['name']} · {due}")
    lines.extend([
        plan["message"],
        (f"当前估算理智 {amount(plan['available'])} · 自然恢复上限 {amount(plan['capacity'])} · "
         f"保留理智 {amount(plan['reserve'])}"),
        f"预计需要理智 {amount(plan['expected_sanity'])} · 到期预计缺少理智 {amount(plan['shortfall'])}",
        *plan["notes"],
    ])
    if work := plan.get("work"):
        rooms = {"unknown": "待核实", "idle": "空闲", "busy": "占用中"}
        kinds = {"mastery": "技能专精", "factory": "双芯片制造", "mission": "模组任务"}
        states = {"planned": "已规划", "active": "进行中", "unknown": "待核实", "risk": "有延期风险"}
        latest = "已支付" if all(t["status"] == "active" for t in work["tasks"]) else stamp(work["latest_supply"])
        lines.extend(["", "【设施与工序】", (f"材料最晚备齐 {latest} · "
                      f"工序预计完成 {stamp(work['finish'])}")])
        for room in work["rooms"]:
            line = f"{room['name']} · {rooms[room['state']]} · 核对时间 {stamp(room['at'])}"
            if room["state"] != "idle":
                line += f" · 预计空闲 {stamp(room['free_at'])}"
            lines.append(line)
        for task in work["tasks"]:
            count = f" × {task['count']}" if task["count"] > 1 else ""
            start = "开始" if task["status"] == "active" else "最迟开始"
            due = "目标截止 " + stamp(task["deadline"]) if task["deadline"] else "未设截止"
            lines.extend([
                (f"P{task['priority']} · {kinds[task['kind']]} · {task['name']}{count} · "
                f"{states[task['status']]}"),
                f"  {start} {stamp(task['start'])} · 预计完成 {stamp(task['finish'])} · {due}",
                f"  耗时 {duration(task['seconds'])} · 依据 {task['source'] or '待核实'}",
            ])
        if staff := work.get("staff"):
            mode = "已关联培养" if staff["linked"] else "仅试算"
            lines.extend(["", f"【基建排班】{mode} · 资料时间 {stamp(staff['at'])}"])
            for row in staff["shifts"]:
                mood = "待核实" if row["morale"] is None else f"{row['morale']:g}/24"
                if row["remaining"] is not None:
                    mood += f" → {row['remaining']:g}/24"
                bonus = f" · {row['skill']} +{row['bonus']}%" if row["bonus"] else ""
                lines.append(f"P{row['priority']} · {row['room']} · {row['name']} · 心情 {mood}{bonus}"
                             f" · {stamp(row['start'])} · {row['detail']}")
            lines.extend(staff["notes"])
        if plan["days"]:
            lines.extend(["", "【每日理智与行动】"])
    for day in plan["days"]:
        lines.append(f"{day['day']} · 至 {_beijing(day['until'])} · {day['runs']} 场 · "
                     f"自然恢复 {amount(day['natural'])} · 用药补充 {amount(day['medicine'])} · "
                     f"预计消耗 {amount(day['spent'])} 理智")
        lines.extend(f"  {row['stage']} × {row['runs']} 场（单场 {row['cost']} 理智）"
                     for row in day["stages"])
        lines.extend(f"  {action}" for action in day["actions"])
    return lines


def _checklist(data: dict, priority: int, first: Kind, craft: bool) -> str:
    """Render exactly the displayed scenario, without account identifiers or raw log data."""
    plans = data["plans"]
    sources = data["sources"]
    demo = sources["box"]["source"] == "demo"
    scope = "仅 P1" if priority == 1 else f"P1 至 P{priority}"
    order = "常规" if first == "training" else "模组"
    mode = "按剩余库存展开配方，含加工费" if craft else "按成品核算"
    lines = [
        "培养备料清单" + ("（演示样例）" if demo else ""),
        f"{scope} · 同档{order}优先 · {mode}",
        f"保留龙门币 {data['reserve']:,} · 保留经验 {data['exp_reserve']:,}",
    ]
    if not demo:
        for key, label in (("training", "常规培养"), ("modules", "模组培养")):
            saved = plans[key]["saved_at"]
            lines.append(f"{label} · {_time(saved) if saved else '尚未保存'}")
        for key, label in (("box", "干员"), ("depot", "仓库")):
            info = sources[key]
            if info["source"] != "maa_export":
                lines.append(f"{label} · 明细待核实")
            elif info["synced_at"]:
                lines.append(f"{label} · MAA 同步 {_time(info['synced_at'])}")
            else:
                at = _time(info["updated_at"]) if info["updated_at"] else "时间待核实"
                lines.append(f"{label} · 文件更新 {at}")
        if verified := sources["depot"].get("lmd_verified_at"):
            lines.append(f"龙门币 · 首页核对 {_time(verified)}")
        if data["skland"]:
            at = datetime.fromtimestamp(data["skland"]["at"])
            lines.append(f"森空岛 · {_time(at)} · 补充 {data['skland']['count']} 名干员")

    gaps, unknown, jobs, warnings = [], [], Counter(), []
    for row in data["totals"]:
        if row["gap"] is None:
            unknown.append(f"{row['name']} · 需要 {row['required']:,}，库存未知")
        elif row["gap"]:
            gaps.append(
                f"{row['name']} · 缺 {row['gap']:,}（常规 {row['training']:,}，"
                f"模组 {row['modules']:,}，可用 {row['available']:,}）"
            )
    for target in data["targets"]:
        for job in target["jobs"]:
            jobs[job["name"]] += job["count"]
        for message in target["warnings"]:
            warnings.append(f"P{target['priority']} {target['name']} · {target['label']} · {message}")

    for heading, rows in (
        ("已知库存缺口", gaps),
        ("库存待核实", unknown),
        ("计划合成", [f"{name} × {count:,}" for name, count in jobs.items()]),
        ("目标待核实", warnings),
    ):
        lines.extend(["", f"【{heading}】", *(rows or ["无"])])
    if schedule := data.get("schedule"):
        lines.extend(_schedule_lines(schedule))
    if workshop := data.get("workshop"):
        lines.extend(["", "【加工站】", f"预计加工费 {workshop['fees']:,} 龙门币，消耗心情 {workshop['morale']}。"])
        if relay := workshop.get("relay"):
            for meter in relay["meters"]:
                progress = meter["before"] if meter["before"] is not None else "待核实"
                source = "当班实读" if meter["live"] else "历史回执" if meter["before"] is not None else "待实读"
                hits = "、".join(meter["hits"]) or "暂无"
                lines.append(f"{meter['name']} {progress}/{meter['limit']} · {source} · "
                             f"{meter['target'] or '暂无目标'} · 可补缺口 {hits}")
            if relay["next_at"]:
                lines.append(f"九色鹿 · {relay['room']} · 预计休息 {relay['shifts']} 次，"
                             f"北京时间 {_beijing(relay['next_at'])} 复核心情和实际缺口。")
        for job in workshop["jobs"]:
            rate = f"{job['rate']:g}%" if job["rate"] is not None else "待核实"
            name = job["name"]
            if "category" in job or "padding" in job:
                part, = job["parts"]
                name = f"{part} × {job['count'] * job['parts'][part]} → {name}"
            if pad := job.get("padding"):
                name = f"为{pad['target']}垫刀 · {name}"
            lines.append(f"P{job['priority']} · {name} × {job['count'] * job.get('output', 1)}"
                         f" · {job['worker'] or '等待换班'} · 每批 {job['cost']} 龙门币、心情 {job['use']}"
                         f" · 副产品概率 {rate} · {job['detail']}")
            if meter := job.get("meter"):
                progress = meter["before"] if meter["before"] is not None else "待核实"
                lines.append(f"  {meter['name']} {progress}/{meter['limit']} · 当班复核")
        lines.extend(workshop["notes"])
        if original := workshop["restore"]:
            lines.append(f"当前 {original['current']} · 达标后恢复 {original['original'] or '原空岗'}")
        for receipt in workshop["receipts"]:
            drops = "、".join(f"{k} × {n}" for k, n in receipt["drops"].items())
            if pad := receipt.get("padding"):
                lines.append(f"为{pad['target']}垫刀 · 消耗" + "、".join(
                    f"{k} × {n}" for k, n in receipt["parts"].items()))
            lines.append(f"{_beijing(receipt['at'])} · {receipt['worker']} 加工 {receipt['name']} · "
                         f"{'副产品 ' + drops if drops else '无副产品'}")
            if meter := receipt.get("meter"):
                lines.append(f"  {meter['name']} {meter['before']} → {receipt['meter_after']} / {meter['limit']}")
    if income := data.get("income"):
        estimate = income["projected"]
        lines.extend(["", f"【基建产出】{income['source']} · {income['at'] or '时间待核实'}",
                      (f"预计回仓龙门币 {estimate['lmd']:,}、作战记录经验 {estimate['xp']:,}、"
                       f"赤金 {estimate['gold']:,}，实际入库后再培养。")])
        lines.extend(f"{row['at'][:16].replace('T', ' ')} P{row['priority']} · {row['room']} · {row['detail']}"
                     for row in income["actions"])
        lines.extend(income["notes"])
        if multi := income.get("multi"):
            lines.extend(multi["notes"])
            lines.extend(f"{r['room']} · 当前 {r['current']} · 待恢复 {r['original']}" for r in multi["restore"])
    history = data["drops"]["items"]
    if history:
        lines.extend(["", "【近 7 个游戏日的历史掉落】"])
        for row in data["totals"]:
            for record in history.get(row["id"], []):
                lines.append(
                    f"{row['name']} · {record['stage']} · 获得 {record['count']} 个 · "
                    f"{record['runs']} 场 · {record['sanity']} 理智 · "
                    f"最近掉落 {_time(record['last_at'])}"
                )
        lines.append("仅统计已匹配的结算。关卡开放情况和本次掉落请以游戏为准。")
    lines.extend(["", "本地试算，估算和未列费用见目标待核实项。未预扣实际库存。"])
    return "\r\n".join(lines) + "\r\n"


def report(
    account: AccountConfig | None, data: Path, *, priority: int, first: Kind, craft: bool,
    accounts: tuple[AccountConfig, ...] = (),
) -> dict:
    if account is None:
        record, box, stock, sources = training.demo()
        book, extra_box, extra_stock, _ = modules.demo()
        box.update(extra_box)
        stock.update(extra_stock)
        cloud = None
    else:
        record = training.read_record(account, data)
        book = modules.read_book(account, data)
        box, stock, sources, cloud = plan_data.snapshot(account, data)
    raw_costs = []
    result = estimate(
        record.plan, training.plan_options(box, record.plan),
        book.plan, modules.plan_options(box, book.plan), stock,
        priority=priority, first=first, craft=craft, raw_costs=raw_costs,
    )
    data_view = {
        "account_id": account.id if account else "demo-doctor",
        "sources": sources,
        "skland": cloud,
        "plans": {
            kind: {
                "saved_at": saved.saved_at,
                "count": len(saved.plan.targets),
                "reserve": saved.plan.reserve,
            }
            for kind, saved in (("training", record), ("modules", book))
        },
        **result,
    }
    if schedule := _schedule(account, data, result["targets"], book.plan, priority, first, craft,
                             output=data_view, stock=stock, raw_costs=raw_costs):
        data_view["schedule"] = schedule
    if data_view.get("workshop"):
        from core.planners.workshop_budget import reconcile_fees

        reconcile_fees(data_view)
    data_view["drops"] = growth_drops.summary(account, data_view["totals"], accounts)
    data_view["checklist"] = _checklist(data_view, priority, first, craft)
    return data_view
