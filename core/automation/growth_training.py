"""Interleave authorized training steps while retaining the two original receipt types."""

import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from core.automation import (
    depot,
    growth_supply,
    material_policy,
    module_policy,
    operator_policy,
    training_supply,
)
from core.automation.ledger import identity
from core.automation.safety import SafetyViolationError
from core.automation.session import ActionBlocked
from core.planners import deadlines
from core.planners.monthly_card import game_date
from core.planners.training import catalog, item_name
from core.services import modules, training

STEP = "growth_auto_train"
OP = operator_policy.STEP
MOD = module_policy.STEP


def prepare(account, data, now=None, db=None, *, refresh=False, recovery=True):
    """Bind both original plans but let verified receipts advance their live cursors."""
    p = account.autopilot.daily
    if not (p.growth_auto_train and p.growth_resources and p.material_mode == "growth"):
        raise ValueError("未启用按总预算培养。")
    now = now or datetime.now(UTC)
    paid = None
    try:
        supply = training_supply.load(account, data, now, db=db)
    except training_supply.NoMaterials as exc:
        # A paid mastery may still need its separate, cost-free completion.
        supply = None
        paid = getattr(exc, "order", None)
    states = {}
    if p.operator_training and training.read_record(account, data).plan.targets:
        states[OP] = operator_policy.prepare(account, data, now, db)
    if p.module_training and modules.read_book(account, data).plan.targets:
        projected = {}
        for job in states.get(OP, {}).get("jobs", []):
            after = operator_policy.after(job)
            if after["elite"] == 2 and job["kind"] in ("level", "elite"):
                projected[job["operator"]] = after["level"]
        states[MOD] = module_policy.prepare(
            account, data, now, db, refresh=refresh, recovery=recovery, projected=projected,
        )
    revision = growth_supply.revision(account, data, now)
    if supply and supply["revision"] != revision:
        raise ValueError("读取期间培养计划或练度已变化，请重新演练。")
    binding = [revision, p.model_dump(), {step: state["digest"] for step, state in states.items()}]
    digest = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    first = OP if p.growth_first == "training" else MOD
    queue = [(step, job) for step, state in states.items() for job in state["jobs"]]
    queue.sort(key=lambda entry: (deadlines.key(entry[1]), entry[0] != first))
    if recovery and states.get(MOD, {}).get("restore"):
        queue = [(MOD, None)]
    return {"states": states, "queue": queue, "digest": digest, "supply": supply, "paid": paid}


def describe(plan, p):
    if plan["queue"] == [(MOD, None)]:
        return ["先恢复上轮记录的阿米娅原职业，本轮不追加其他培养动作"]
    lines = []
    if supply := plan["supply"]:
        lines.append(f"共同保留 {supply['reserve']} 龙门币、{supply['exp_reserve']} 经验")
    waiting = plan["states"].get(MOD, {}).get("conditional", [])
    for step, job in [*plan["queue"], *((MOD, job) for job in waiting)]:
        condition = ""
        if step == OP:
            label = operator_policy.title(job)
            if job["kind"] == "level":
                label += "（缺少本级经验回执时按整级估算）"
        else:
            if job in waiting:
                condition = f"升至精二 {job['required']} 级后重新排队 · "
            action = "unlock" if not job["current"] else "upgrade"
            label = f"{module_policy.title(job, action)} · 信赖 ≥ {job['trust']}%"
            if action not in p.module_actions:
                lines.append(f"{deadlines.label(job)} · {condition}{job['name']} · {job['code']} · 仅模组任务")
                continue
        costs = "、".join(f"{item_name(k)} × {n}" for k, n in job["costs"].items())
        lines.append(f"{deadlines.label(job)} · {condition}{label}" + (f" · {costs}" if costs else ""))
    if state := plan["states"].get(MOD):
        lines.extend(module_policy.describe(state, p, prerequisites_only=True))
    return lines


def stop_reason(plan, p, usage):
    if not plan["queue"]:
        if plan["supply"]:
            return "暂无可执行的培养步骤，请核对授权、练度和模组前置条件。"
        return "本次范围内的培养目标已达成或已支付。"
    step, job = plan["queue"][0]
    if step == OP:
        if usage["training_steps"] >= p.training_limit:
            return "达到今日干员培养步数上限。"
        if usage["training_lmd"] + job["costs"].get("4001", 0) > p.training_lmd_limit:
            return "本步超过今日干员培养龙门币额度。"
    elif not module_policy.actionable(plan["states"][MOD], p, usage):
        return "当前模组步骤的额度不足或任务未推进。"
    return ""


def preview(account, ledger, now, row, refresh, *, linked=False):
    p = account.autopilot.daily
    plan = prepare(account, ledger.data_dir, now, refresh=refresh)
    row["daily_digest"] = plan["digest"]
    if plan["queue"] and plan["queue"] != [(MOD, None)]:
        row["growth_order"] = {
            "start": len(row["targets"]) + int(bool(plan["supply"])),
            "count": len(plan["queue"]),
        }
    row["targets"].extend(describe(plan, p))
    if plan["supply"]:
        row["materials"] = depot.view(account, ledger, now, plan["supply"])
    elif plan["paid"]:
        from core.automation.growth_schedule import paid_report

        row["materials"] = paid_report(account, ledger, now, plan["paid"])
    if not linked and plan["queue"] == [(MOD, None)]:
        row.update(spends_currency=False, uses_resources=False, summary="恢复阿米娅原职业")
    if not linked and (reason := stop_reason(plan, p, row["daily_usage"])):
        raise training_supply.NoMaterials(reason)
    module = plan["states"].get(MOD)
    if (module and (module["copilots"] or module["alternatives"] or module["push_jobs"])
            and (not account.maa_dir or not (Path(account.maa_dir) / "MaaCore.dll").is_file())):
        raise ValueError("执行模组作业需要本号独立 MAA 目录中的 MaaCore.dll。")
    if not account.maa_dir or any(not state["templates"] for state in plan["states"].values()):
        raise ValueError("已列出培养顺序，执行需本号独立的识别模板。")
    return plan


def _reserved(job, supply):
    """Earlier orders keep their share even when waiting on a level or authorization."""
    held = Counter({
        "4001": supply["reserve"], "exp": supply["exp_reserve"],
        module_policy.BLOCK: supply["module_block_reserve"],
    })
    family = "modules" if "module" in job else "training"
    for order in supply["orders"]:
        if (
            order["kind"] == family and order["operator"] == job["name"]
            and deadlines.key(order) == deadlines.key(job) and order["item_costs"] == job["costs"]
            and (family == "training" or order["step"] == f"{job['code']} · 模组 {job['to']} 级")
        ):
            return held
        held.update(order["item_costs"])
    raise SafetyViolationError("当前培养步骤不在总预算中，请重新演练。")


def shortage(job, supply, counts, paid=None):
    """The next job needs finished items, not projected drops or unmade components."""
    held = _reserved(job, supply)
    for key, expected in job["costs"].items():
        name = item_name(key)
        amount = expected if paid is None else paid.get(key, 0)
        if key == "exp":
            rates = catalog()["records"]
            if not all(material_policy.valid_count(counts.get(item_name(k)), item_name(k)) for k in rates):
                return "作战记录数量待核实。"
            stock = sum(counts[item_name(k)] * v for k, v in rates.items())
            if paid is not None:
                amount = sum(paid[k] * v for k, v in rates.items())
        else:
            stock = counts.get(name)
            if not material_policy.valid_count(stock, name):
                return f"{name}库存待核实。"
        amount += held[key]
        if stock < amount:
            return f"{job['name']} 本步还缺{name} × {amount - stock}（含保留和在先目标），停止培养。"
    return ""


def authorize(account, data, db, step, facts):
    """Recompute the highest-priority payable step in the same transaction as its claim."""
    try:
        grant = facts["growth"]
        plan = prepare(account, data, db=db, recovery=facts.get("recovery") is True)
        if plan["digest"] != grant["digest"]:
            raise SafetyViolationError("总预算、练度或授权已变化。")
        if step == MOD and facts.get("kind") == "restore":
            # The regular module validator verifies the original role and its receipt.
            return
        expected, job = plan["queue"][0]
        if expected != step or job != facts["job"]:
            raise SafetyViolationError("本次操作不符合培养总预算的优先级。")
        if not job["costs"] or step == MOD and facts.get("kind") not in ("unlock", "upgrade"):
            return
        supply = plan["supply"]
        digest, _, _ = depot.inputs(account, STEP, [], supply)
        owner = identity(account)
        scan = material_policy.require_scan(db, owner, game_date(), digest, grant["scan"], [])
        counts = scan["counts"]
        if shortage(job, supply, counts, facts["paid"]) or any(
            counts.get(item_name(key)) != n for key, n in facts["stock"].items()
        ):
            raise SafetyViolationError("本步库存与培养确认页不一致，暂停培养。")
        db.execute("UPDATE material_scan SET used=1 WHERE owner=?", (owner,))
    except SafetyViolationError:
        raise
    except (ValueError, KeyError, IndexError, TypeError, OSError) as exc:
        raise SafetyViolationError("无法复核培养优先级、计划或当次仓库读数。") from exc


def execute(s, *, single=False, counts=None):
    from core.automation import module_daily, operator_daily

    parent, digest = s.step, s.daily_digest
    day = game_date()
    p = s.account.autopilot.daily
    messages = []
    while s.remaining and not s.finish_requested():
        plan = prepare(s.account, s.ledger.data_dir)
        if day != game_date() or plan["digest"] != digest:
            raise ActionBlocked("培养计划、练度、识别资源或游戏日已变化，请重新演练。")
        reason = stop_reason(plan, p, s.ledger.daily_usage(s.account, day))
        if reason:
            messages.append(reason)
            break
        step, job = plan["queue"][0]
        grant = {"digest": digest}
        before = s.verified_count
        try:
            if job and job["costs"]:
                supply = plan["supply"]
                if not supply:
                    raise ActionBlocked("缺少可核实的培养用料。")
                s.daily_digest, templates, icons = depot.inputs(s.account, STEP, [], supply)
                if counts is None:
                    token, _, _ = depot.scan(s, templates, icons, [], supply)
                else:
                    token, _, _ = depot.register(s, day, counts, [], supply)
                scan = s.ledger.material_scan(s.account)
                if not scan or scan["token"] != token:
                    raise ActionBlocked("本次仓库读数已变化。")
                if reason := shortage(job, supply, scan["counts"]):
                    messages.append(reason)
                    break
                grant["scan"] = token
            s.growth_grant = grant
            s.step, s.daily_digest = step, plan["states"][step]["digest"]
            executor = operator_daily if step == OP else module_daily
            messages.append(executor.execute(s, single=True))
        finally:
            s.step, s.daily_digest, s.growth_grant = parent, digest, None
        if single or s.verified_count == before or not job or s.module_failure:
            break
        if step == OP and job["kind"] == "mastery":
            messages.append("已开始专精，等待训练完成。")
            break
        if step == OP and job["kind"] == "finish":
            messages.append("已结训，后续专精将在下轮重新演练。")
            break
    return " ".join(messages) or "本轮培养额度已用尽或已请求停止。"
