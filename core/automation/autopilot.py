"""Bind each live run to a short-lived, single-use preview and verified game results."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.adapters.emulator import Resolution
from core.automation import (
    base_policy,
    cert_policy,
    checkpoints,
    daily_policy,
    depot,
    event_rotation,
    growth_sanity,
    growth_special,
    growth_training,
    material_policy,
    module_policy,
    operator_policy,
    reward_policy,
    rotation,
    sanity_policy,
    training_supply,
)
from core.automation.continuity import Batch, BatchOptions, event_scope, extra_actions, freeze_extra
from core.automation.copilot import validate_job
from core.automation.daily_screen import execute_daily, resources
from core.automation.ledger import REWARD_TARGETS, Ledger, exclusive_run, identity
from core.automation.monitor import Monitor
from core.automation.recovery import Recovery
from core.automation.rewards import claim_reward, load_templates
from core.automation.safety import AutopilotSafetyGuard, SafetyViolationError
from core.automation.session import ActionBlocked, Budget, LiveSession
from core.automation.startup import Unavailable
from core.config import AccountConfig, AppConfig, EmulatorType, ServerRegion
from core.planners.monthly_card import BEIJING_TZ, game_date

PREVIEW_TTL = 300


def _build_account_actions(acc: AccountConfig) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    policy = acc.autopilot
    if not policy.enabled:
        return actions

    tier_labels = {"normal": "普通关", "ex": "EX关", "s": "S关"}
    tiers_txt = " + ".join(tier_labels.get(t, t) for t in policy.event_clear_tiers) or "普通关"

    if policy.allow_event_clear and policy.event_clear_mode != "off":
        pace = (
            "尽快全部打完"
            if policy.event_clear_mode == "rush_all"
            else f"每日上限 {policy.max_auto_stages_per_day} 关"
        )
        actions.append(
            {
                "account_id": acc.id,
                "account_name": acc.name,
                "step": "event_clear",
                "summary": f"活动关卡自动推图（{pace} · 范围：{tiers_txt}）",
                "risk": "medium",
                "spends_currency": False,
            }
        )
    if policy.allow_activity_shop and policy.activity_shop_mode != "off":
        shop_mode_map = {
            "priority_only": "高优先级预设",
            "clear_all": "按勾选清单尽量搬空",
            "custom": "自定义清单",
        }
        shop_mode = shop_mode_map.get(policy.activity_shop_mode, policy.activity_shop_mode)
        furn_txt = "含家具" if "furniture" in policy.activity_shop_items else "不含家具"
        if policy.activity_shop_t4t5_whitelist:
            wl = "、".join(policy.activity_shop_t4t5_whitelist[:4])
            more = (
                f" 等{len(policy.activity_shop_t4t5_whitelist)}种"
                if len(policy.activity_shop_t4t5_whitelist) > 4
                else ""
            )
            mat_txt = f"T4/T5指定({wl}{more})"
        else:
            has_t5 = "t5_materials" in policy.activity_shop_items
            has_t4 = "t4_materials" in policy.activity_shop_items
            mat_txt = (
                "T4+T5全换"
                if (has_t4 and has_t5)
                else ("仅换T5" if has_t5 else ("仅换T4" if has_t4 else "不换T4/T5"))
            )
        if policy.activity_shop_names:
            mat_txt = "仅限指定商品 " + "、".join(policy.activity_shop_names)
        if policy.activity_shop_excluded:
            mat_txt += "，排除 " + "、".join(policy.activity_shop_excluded)
        post_act = (
            "搬空后建议切回常驻"
            if policy.post_shop_clear_action == "restore_normal"
            else "搬空后建议继续刷活动材料"
        )
        actions.append(
            {
                "account_id": acc.id,
                "account_name": acc.name,
                "step": "activity_shop_redeem",
                "summary": f"活动商店兑换（{shop_mode} · {furn_txt} · {mat_txt} · {post_act}）",
                "risk": "high",
                "spends_currency": True,
            }
        )
    if policy.allow_cert_redeem and (
        policy.green_cert_mode != "off" or policy.yellow_cert_mode != "off"
    ):
        green_map = {
            "off": "绿票不换",
            "tier1": f"绿票一层({len(policy.green_cert_items)}项)",
            "tier1_tier2": f"绿票一二层({len(policy.green_cert_items)}项)",
            "all": "绿票按勾选清单兑换各层",
            "custom": f"绿票自定义({len(policy.green_cert_items)}项)",
        }
        green_txt = green_map.get(policy.green_cert_mode, policy.green_cert_mode)
        if policy.green_cert_reserve > 0 and policy.green_cert_mode != "off":
            green_txt += f"/留≥{policy.green_cert_reserve}"
        yellow_txt = (
            f"黄票满258换38抽（保留≥{policy.yellow_cert_reserve}）"
            if policy.yellow_cert_mode == "pulls_258"
            else "黄票不自动换"
        )
        actions.append(
            {
                "account_id": acc.id,
                "account_name": acc.name,
                "step": "cert_redeem",
                "summary": f"凭证商店兑换（{green_txt} · {yellow_txt}）",
                "risk": "high",
                "spends_currency": True,
            }
        )
    if policy.allow_sss:
        actions.append(
            {
                "account_id": acc.id,
                "account_name": acc.name,
                "step": "sss_delegate",
                "summary": "保全派驻全权委托一次（消耗 2 张常态事务代理卡）",
                "risk": "medium",
                "spends_currency": False,
            }
        )
    for step in daily_policy.DAILY:
        if step in ("base_collect", "base_drone") and policy.daily.growth_income:
            continue
        if step == "base_shift" and (policy.daily.growth_staff or policy.daily.growth_workshop):
            continue
        if policy.daily.growth_sanity and step in growth_sanity.CHILDREN:
            continue
        if policy.daily.growth_auto_train and step in (operator_policy.STEP, module_policy.STEP):
            continue
        if getattr(policy.daily, step):
            combat = step in sanity_policy.COMBAT
            linked = step == growth_sanity.STEP
            combined = step == growth_training.STEP or (linked and policy.daily.growth_auto_train)
            training = step in (operator_policy.STEP, module_policy.STEP) or combined
            operators = step == operator_policy.STEP or (combined and policy.daily.operator_training)
            modules = step == module_policy.STEP or (combined and policy.daily.module_training)
            special = step == growth_special.STEP or linked
            high_risk = combat or training or special or step in ("credit_shop", "base_drone", material_policy.CRAFT)
            medium_risk = step in base_policy.BASE or step == "recruit"
            title = daily_policy.title(policy.daily, step)
            actions.append({
                "account_id": acc.id,
                "account_name": acc.name,
                "step": step,
                "summary": title,
                "risk": "high" if high_risk else "medium" if medium_risk else "low",
                "uses_resources": combat or training or special or step in ("base_drone", "base_clue", material_policy.CRAFT)
                or (step == "base_collect" and policy.daily.deliver_orders),
                "spends_currency": step in ("credit_shop", material_policy.CRAFT)
                or (linked and policy.daily.material_craft)
                or (special and bool(policy.daily.growth_red_items or policy.daily.growth_event_items
                                     or policy.daily.growth_activity and policy.daily.growth_event_limit))
                or (operators and bool({"level", "elite"}.intersection(policy.daily.training_actions)))
                or (modules and bool(
                    {"unlock", "upgrade"}.intersection(policy.daily.module_actions)
                    or ("mission" in policy.daily.module_actions and policy.daily.module_unlock_kinds)
                )),
            })
    priority = {growth_sanity.STEP: 0, "annihilation": 1}
    actions.sort(key=lambda row: priority.get(row["step"], 2))
    for step, target in REWARD_TARGETS.items():
        if step.removeprefix("claim_") in policy.reward_claims:
            actions.append({
                "account_id": acc.id,
                "account_name": acc.name,
                "step": step,
                "summary": {
                    "claim_signin": "游戏内自动签到",
                    "claim_mail": "收取所有邮件附件",
                    "claim_event": f"领取活动任务奖励 · {policy.reward_event.name}",
                }.get(step, f"收集{target}奖励"),
                "risk": "low",
                "spends_currency": False,
            })
    return actions


def _event_jobs(account: AccountConfig, stages: list[str]) -> dict[str, bytes]:
    """Freeze the reviewed script bytes. Never re-open a job for execution."""
    policy = account.autopilot
    if not policy.copilot_dir:
        return {}
    if not account.maa_dir:
        raise ValueError("本地首通作业需要配置 MAA 目录。")
    maa = Path(account.maa_dir).resolve()
    if not (maa / "MaaCore.dll").is_file() or not (maa / "resource").is_dir():
        raise ValueError("未找到 MaaCore.dll 或 MAA 资源目录。")
    root = Path(policy.copilot_dir).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("本地作业目录不存在。")
    jobs = {}
    for stage in stages:
        path = (root / f"{stage}.json").resolve()
        if path.parent != root or not path.is_file():
            raise ValueError(f"缺少当前作业目录下的 {stage}.json。")
        with path.open("rb") as stream:
            data = stream.read(2 * 1024 * 1024 + 1)
        validate_job(stage, data, account.maa_dir)
        jobs[stage] = data
    return jobs


def _targets(account: AccountConfig, step: str, ledger: Ledger, limit: int, *, adaptive: bool = False) -> list[str]:
    policy = account.autopilot
    if step == "event_clear":
        if not policy.event_name.strip() or not policy.event_stages:
            raise ValueError("请先指定活动名称及关卡清单。")
        return ledger.stages(account, choose_one=True) if adaptive else ledger.stages(account)[:limit]
    if step == "activity_shop_redeem":
        if not policy.event_name.strip() or not policy.max_event_spend:
            raise ValueError("请指定活动名称和本轮活动币额度。")
        if not policy.activity_shop_items:
            raise ValueError("未选择活动商品。")
        return [
            policy.activity_shop_name or policy.event_name,
            f"活动币上限 {policy.max_event_spend}",
            *policy.activity_shop_items,
            *policy.activity_shop_t4t5_whitelist,
            *(f"仅限商品 · {item}" for item in policy.activity_shop_names),
            *(f"禁止兑换 · {item}" for item in policy.activity_shop_excluded),
        ]
    if step == "cert_redeem":
        targets = []
        if policy.green_cert_mode != "off" and policy.max_green_spend and policy.green_cert_items:
            targets.append(
                f"绿票上限 {policy.max_green_spend}，至少保留 {policy.green_cert_reserve}"
            )
            if not cert_policy.has_green(policy, set()):
                raise ValueError("绿票商品与允许的最高层不符。")
            targets.extend(cert_policy.green_targets(policy))
        if policy.yellow_cert_mode == "pulls_258":
            if limit < 5:
                raise ValueError("黄票整套兑换需要至少五笔操作额度。")
            targets.append(f"黄票一套 258，至少保留 {policy.yellow_cert_reserve}")
        if not targets:
            raise ValueError("请设置本轮绿票额度或选择黄票整套兑换。")
        return targets
    if step == "sss_scan" and policy.sss_map.strip():
        return [policy.sss_map]
    if step == "sss_delegate" and policy.sss_map.strip():
        return [policy.sss_map, "最多使用 2 张常态事务代理卡"]
    raise ValueError("请指定保全派驻目标地图。")


def _prepare(
    config: AppConfig,
    data_dir: Path,
    batch: BatchOptions | None = None,
    reward_account_id: str | None = None,
    daily_account_id: str | None = None,
    rotation_mode: rotation.Mode | None = None,
    *, match_modules: bool = False, growth_account_id: str | None = None, growth_basis=None,
) -> tuple[dict[str, Any], dict[str, dict[str, bytes]]]:
    ledger = Ledger(data_dir)
    pending = ledger.pending()
    accounts = [a for a in config.active_accounts() if a.autopilot.enabled]
    timed = rotation_mode == "timed"
    if rotation_mode and (batch or daily_account_id is not None or reward_account_id is not None):
        raise ValueError("日常轮换不能与单号或连续计划混用。")
    if reward_account_id is not None and (
        batch or not any(a.id == reward_account_id and a.autopilot.reward_claims for a in accounts)
    ):
        raise ValueError("单号领奖仅限已加入且勾选领奖的账号，不能与连续托管混用。")
    if daily_account_id is not None and (
        batch or reward_account_id is not None or not any(
            a.id == daily_account_id and (a.autopilot.reward_claims or any(
                getattr(a.autopilot.daily, k) for k in daily_policy.DAILY
            )) for a in accounts
        )
    ):
        raise ValueError("单号日常仅限已勾选日常项目的托管账号，不能与其他范围混用。")
    scope = daily_account_id if daily_account_id is not None else reward_account_id
    planned: list[dict[str, Any]] = []
    jobs: dict[str, dict[str, bytes]] = {}
    day = game_date()
    now = rotation.utc_now()
    growth = None
    if growth_account_id is not None:
        selected = next((a for a in accounts if a.id == growth_account_id), None)
        if (
            not selected or not selected.autopilot.daily.growth_sanity or batch or rotation_mode
            or daily_account_id is not None or reward_account_id is not None
        ):
            raise ValueError("跨天培养只允许本号的理智联动计划，不能合并其他任务。")
        scope = growth_account_id
        days = selected.autopilot.daily.growth_days
        growth = {"account_id": scope, "days": days, "until": (now + timedelta(days=days)).isoformat()}
    queue = rotation.describe(config, rotation_mode, now) if rotation_mode else None
    for account in (rotation.members(config) if rotation_mode else accounts):
        if scope is not None and account.id != scope:
            continue
        policy = account.autopilot
        serial = account.emulator.adb_endpoint or ""
        extras = extra_actions(account, batch) if batch else []
        regular = [] if batch and batch.strategy == "inspect" else _build_account_actions(account)
        if growth:
            regular = [r for r in regular if r["step"] == growth_sanity.STEP]
        elif reward_account_id is not None:
            regular = [row for row in regular if row["step"] in REWARD_TARGETS]
        elif daily_account_id is not None or rotation_mode:
            rotation_tasks = [r for r in regular if r["step"] == cert_policy.STEP
                              and rotation_mode and cert_policy.selected(policy)]
            if rotation_mode and event_rotation.selected(policy):
                rotation_tasks.extend(event_rotation.actions(account, regular))
            regular = [row for row in regular if row["step"] in daily_policy.DAILY or row["step"] in REWARD_TARGETS]
            if rotation_tasks:
                idx = next((i for i, a in enumerate(regular)
                            if a["step"] in sanity_policy.STAGES or a["step"] in REWARD_TARGETS), len(regular))
                regular[idx:idx] = rotation_tasks
        claimed = ledger.reward_receipts(account, day) if not timed and any(
            row["step"] in REWARD_TARGETS for row in regular
        ) else {}
        for row in extras + regular:
            planned.append(row)
            row.update(
                supported=False, expected_uid=policy.expected_uid, endpoint=serial, targets=[]
            )
            code = "blocked"
            try:
                step = row["step"]
                if step in REWARD_TARGETS:
                    reason = reward_policy.preview(policy, row, now, queue["slots"] if timed else None)
                    if reason or step in claimed:
                        code = "already_claimed"
                        raise ValueError(reason or "本游戏日已领过该类奖励，跳过。")
                if step == cert_policy.STEP and policy.cert_rotation:
                    reason = cert_policy.preview(account, ledger, row, day, queue["slots"] if timed else None,
                                                 config.safety.max_actions_per_run)
                    if reason:
                        code = "already_claimed"
                        raise ValueError(reason)
                if rotation_mode and event_rotation.selected(policy) and step in event_rotation.ROUTED:
                    reason = event_rotation.route(account, row, ledger, now, queue["slots"] if timed else None)
                    if reason:
                        code = "already_claimed"
                        raise ValueError(reason)
                if step in daily_policy.DAILY:
                    # A timed grant must show and bind even actions completed today that
                    # could become eligible after the next daily/shift/weekly reset.
                    row["daily_usage"] = daily_policy.usage(None, "", day) if timed else ledger.daily_usage(account, day)
                    row["targets"] = daily_policy.targets(policy.daily, step, row["daily_usage"])
                    if not row["targets"]:
                        code = "already_claimed"
                        if step == "annihilation":
                            raise ValueError("本周已达剿灭委托次数上限，跳过。")
                        if step == "base_collect":
                            raise ValueError("本班已完成勾选的基建待办，跳过。")
                        raise ValueError("本游戏日已完成或已达额度，跳过。")
                if step == module_policy.STEP:
                    if pending:
                        raise ValueError("有尚未核实的提交。请先核对游戏内结果。")
                    if config.demo_mode and (policy.daily.module_unlock_roles or any(r.mode != "proxy" for r in policy.daily.module_routes)):
                        raise ValueError("演示模式不联网匹配模组作业。")
                    state = module_policy.prepare(account, data_dir, now, refresh=match_modules, recovery=True)
                    if state["restore"]:
                        row.update(targets=[], summary="恢复阿米娅原职业", spends_currency=False, uses_resources=False)
                    elif not {"unlock", "upgrade"}.intersection(policy.daily.module_actions):
                        row["spends_currency"] = any(
                            nav["kind"] in policy.daily.module_unlock_kinds and nav["title"] not in state["opened"]
                            for nav in state["navigation"].values()
                        )
                    row["daily_digest"] = state["digest"]
                    row["targets"].extend(module_policy.describe(state, policy.daily))
                    if any(not job.get("complex") for group in state["alternatives"].values() for job in group):
                        row["targets"].append(
                            f"每个任务每日最多换 {policy.daily.module_switch_limit} 次。"
                            + ("明确失败可切换。" if policy.daily.module_switch_failure else "")
                            + ("进度未变且允许覆盖时可调整作业。" if policy.daily.module_switch_stalled else "")
                            + "结果不明时不重放。"
                        )
                    if (state["copilots"] or state["alternatives"] or state["push_jobs"]) and (
                        not account.maa_dir or not (Path(account.maa_dir) / "MaaCore.dll").is_file()
                    ):
                        raise ValueError("执行 PRTS 或本地生成的作业需要本号独立 MAA 目录中的 MaaCore.dll。")
                    if not state["jobs"] and not state["restore"]:
                        code = "already_claimed"
                        raise ValueError("无可执行的模组步骤，请核对已达目标、练度、任务关卡和授权。")
                    if not state["restore"] and {"unlock", "upgrade"}.intersection(policy.daily.module_actions) and not policy.daily.module_lmd_limit:
                        raise ValueError("解锁或升级模组需要设置每日模组龙门币上限。")
                    if not module_policy.actionable(state, policy.daily, row["daily_usage"]):
                        code = "already_claimed"
                        raise ValueError("模组剩余额度不足，或本日作战任务未推进，跳过。")
                    if not state["templates"]:
                        raise ValueError("已列出模组计划，执行需要本号独立 MAA 目录中的识别模板。")
                if step == operator_policy.STEP:
                    state = operator_policy.prepare(account, data_dir, now)
                    if not state["jobs"]:
                        code = "already_claimed"
                        raise ValueError("没有可执行的培养步骤，请核对已达目标、前置条件与训练室占用。")
                    row["daily_digest"] = state["digest"]
                    row["targets"].extend(operator_policy.describe(state))
                    if row["spends_currency"] and not policy.daily.training_lmd_limit:
                        raise ValueError("已勾选升级或精英化，请先设置养成龙门币上限。")
                if policy.daily.material_mode == "growth" and (
                    step in (growth_training.STEP, growth_sanity.STEP) or material_policy.enabled(policy.daily, step)
                ):
                    from core.services.plan_data import ensure_unique_source

                    ensure_unique_source(account, config.accounts, data_dir)
                if step == growth_sanity.STEP:
                    if pending or config.demo_mode:
                        raise ValueError("有待核实的操作或处于演示模式，停止培养。")
                    if growth:
                        recovery = ("缺理智先按授权用药，无可用药等自然恢复" if policy.daily.expiring_medicine
                                    else "缺理智等自然恢复")
                        row["targets"].insert(0, f"仅本号，立即开始，最长 {growth['days']} 天。{recovery}，日限额到 04:00 重算。")
                    try:
                        growth_sanity.preview(account, ledger, now, row, match_modules, growth_basis)
                    except training_supply.NoMaterials:
                        code = "already_claimed"
                        raise
                if step == growth_training.STEP:
                    if pending:
                        raise ValueError("有尚未核实的提交。请先核对游戏内结果。")
                    if config.demo_mode:
                        raise ValueError("演示模式不可操作游戏。")
                    try:
                        growth_training.preview(account, ledger, now, row, match_modules)
                    except training_supply.NoMaterials:
                        code = "already_claimed"
                        raise
                if material_policy.enabled(policy.daily, step):
                    try:
                        supply = training_supply.load(account, data_dir, now)
                    except training_supply.NoMaterials:
                        code = "already_claimed"
                        raise
                    row["materials"] = depot.view(account, ledger, now, supply)
                    if step == growth_special.STEP and not growth_special.relevant(supply):
                        code = "already_claimed"
                        raise ValueError("当前目标不需要已授权的双芯片或兑换商品。")
                    if step == material_policy.CRAFT and not supply["expand"]:
                        raise ValueError("请先在常规培养中勾选「展开已知缺口的合成配方」并保存。")
                    if step == material_policy.FARM and supply and not row["materials"]["choices"]:
                        code = "already_claimed"
                        raise ValueError("本号没有可用的培养材料关卡，跳过刷取。请核对掉落表和候选清单。")
                if config.demo_mode:
                    raise ValueError("演示模式不可操作游戏。")
                if row["spends_currency"] and not config.safety.allow_spend_currency:
                    raise ValueError("未开启全局货币支出授权。")
                if account.emulator.type == EmulatorType.NONE or account.server not in (
                    ServerRegion.OFFICIAL,
                    ServerRegion.BILIBILI,
                ):
                    code = "unsupported"
                    raise ValueError("需要中文官服或 B 服及可用的模拟器适配器。")
                if not policy.expected_uid or not re.fullmatch(
                    r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,126}", serial
                ):
                    raise ValueError("请绑定首页游戏 UID 和明确的 ADB 设备地址。")
                if rotation_mode:
                    rotation.validate_binding(account, config)
                if any(
                    a.id != account.id
                    and (
                        identity(a) == identity(account)
                        or (a.emulator.adb_endpoint or "").casefold() == serial.casefold()
                    )
                    for a in (config.active_accounts() if rotation_mode else accounts)
                ):
                    raise ValueError("多个启用托管的账号共用 UID 或设备，请核对绑定。")
                w, h = account.emulator.expected_resolution
                if w < 1280 or h < 720 or not Resolution(w, h).is_standard_16_9():
                    raise ValueError("请设置设备实际使用的 16:9 横屏分辨率，最低 1280×720。")
                if pending:
                    raise ValueError("有尚未核实的提交。请先核对游戏内结果。")
                if step in event_rotation.BATTLES and any(
                    not re.fullmatch(r"[A-Z][A-Z0-9]{0,7}-(?:(?:S|EX)-)?[0-9]{1,3}", stage)
                    for stage in policy.event_stages
                ):
                    raise ValueError("关卡编号无效，请使用普通、EX 或 S 区的完整关卡号。")
                if batch and (row["step"].startswith("event_") or row["step"] == "activity_shop_redeem"):
                    row["event_scope"] = event_scope(account, datetime.now(UTC))
                if row.get("cert_months"):
                    targets = row["targets"]
                elif rotation_mode and step in event_rotation.BATTLES:
                    from core.automation.sanity_screen import inputs
                    targets = row["targets"]
                    row["daily_digest"], _ = inputs(account, step)
                elif step in base_policy.BASE:
                    from core.automation.base_daily import inputs
                    targets = row["targets"]
                    row["daily_digest"], *_, total = inputs(account, data_dir, step)
                    if step == "base_shift" and len(row["daily_usage"]["base"]["rooms"]) >= total:
                        code = "already_claimed"
                        raise ValueError("本班所有排班房间均已换班，跳过。")
                    if total:
                        targets.append(f"按本号 {total} 间房的布局逐间复核")
                elif step in (operator_policy.STEP, module_policy.STEP, growth_training.STEP, growth_sanity.STEP):
                    targets = row["targets"]
                elif material_policy.enabled(policy.daily, step):
                    targets = row["targets"]
                    row["daily_digest"], _, _ = depot.inputs(account, step, row["materials"]["choices"], supply)
                elif step in sanity_policy.COMBAT:
                    from core.automation.sanity_screen import inputs
                    targets = row["targets"]
                    row["daily_digest"], _ = inputs(account, step)
                elif step in daily_policy.DAILY:
                    targets = row["targets"]
                    row["daily_digest"], _, _ = resources(account.maa_dir, step)
                elif step in REWARD_TARGETS:
                    targets = row["targets"]
                    row["reward_digest"], _ = load_templates(account.maa_dir, step)
                elif row["step"] in ("event_scan", "event_farm"):
                    targets = freeze_extra(account, row, ledger, data_dir)
                else:
                    targets = _targets(account, row["step"], ledger, config.safety.max_actions_per_run,
                                       adaptive=batch is not None)
                if batch and row["step"] == "sss_delegate":
                    row["summary"] = "保全派驻全权委托 · 每次消耗 2 张常态事务代理卡"
                    targets[1] = f"最多 {batch.delegations} 次，合计最多 {batch.delegations * 2} 张常态事务代理卡"
                if not targets:
                    raise ValueError("授权范围内没有剩余关卡或已达到每日上限。")
                row["targets"] = targets
                if row["step"] == "event_clear":
                    jobs[account.id] = _event_jobs(account, targets)
                    row["method"] = "copilot" if jobs[account.id] else "proxy"
                    row["job_hashes"] = {
                        k: hashlib.sha256(v).hexdigest() for k, v in jobs[account.id].items()
                    }
                    row["summary"] += f" · {policy.event_name} · " + (
                        "本地作业自动编队" if jobs[account.id] else "已解锁代理作战"
                    )
                row["supported"] = True
                if config.safety.read_only_mode:
                    raise ValueError("只读模式下仅可演练。")
            except (ValueError, OSError) as exc:
                row.update(blocked_code=code, blocked_reason=str(exc))
    if rotation_mode == "resume":
        planned = checkpoints.preview(ledger, config, planned, queue)
    return {
        "mode": "dry-run",
        **({"growth": growth} if growth else {}),
        "rotation": queue,
        "reward_account_id": reward_account_id,
        "daily_account_id": daily_account_id,
        "batch": batch.model_dump() if batch else None,
        "generated_at": now.isoformat(),
        "game_date": day,
        "plan_id": secrets.token_urlsafe(24),
        "expires_at": (now + timedelta(seconds=PREVIEW_TTL)).isoformat(),
        "read_only_mode": config.safety.read_only_mode,
        "allow_spend_currency": config.safety.allow_spend_currency,
        "max_actions_per_run": config.safety.max_actions_per_run,
        "total_actions": len(planned),
        "executable_actions": sum(not a.get("blocked_reason") for a in planned),
        "actions": planned,
    }, jobs


def build_autopilot_plan(
    config: AppConfig, data_dir: Path, batch: BatchOptions | None = None,
    reward_account_id: str | None = None,
    daily_account_id: str | None = None,
    rotation_mode: rotation.Mode | None = None,
    growth_account_id: str | None = None,
) -> dict[str, Any]:
    plan, _ = _prepare(config, data_dir, batch, reward_account_id, daily_account_id, rotation_mode,
                       match_modules=rotation_mode != "resume", growth_account_id=growth_account_id)
    report_path = data_dir / "reports" / "autopilot_last_plan.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    # A saved report must never be usable to confirm a running instance's preview.
    report = {k: v for k, v in plan.items() if k != "plan_id"}
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return plan


def _confirmation_actions(plan):
    """Compare the entire forecast except its copy of this preview's generation time."""
    actions = []
    for row in plan["actions"]:
        materials = row.get("materials")
        if isinstance(materials, dict) and materials.get("schedule"):
            schedule = materials["schedule"].copy()
            generated = datetime.fromisoformat(plan["generated_at"]).astimezone(BEIJING_TZ)
            if schedule.pop("as_of", None) != generated.isoformat():
                raise RuntimeError("培养倒排时间与演练时间不符，请重新演练。")
            row = row | {"materials": materials | {"schedule": schedule}}
        actions.append(row)
    return actions


def _executor(step: str) -> Callable[[LiveSession], str]:
    if step == growth_sanity.STEP:
        return growth_sanity.execute
    if step == growth_special.STEP:
        return growth_special.execute
    if step == growth_training.STEP:
        return growth_training.execute
    if step == module_policy.STEP:
        from core.automation.module_daily import execute
        return execute
    if step == operator_policy.STEP:
        from core.automation.operator_daily import execute
        return execute
    if step == material_policy.CRAFT:
        from core.automation.workshop import execute
        return execute
    if step == material_policy.SCAN:
        return depot.inspect
    if step in base_policy.BASE:
        from core.automation.base_daily import execute_base
        return execute_base
    if step in sanity_policy.COMBAT:
        from core.automation.sanity_daily import execute_combat
        return execute_combat
    if step in daily_policy.DAILY:
        return execute_daily
    if step in REWARD_TARGETS:
        return claim_reward

    from core.automation.battles import (
        event_clear,
        scan_event_progress,
        scan_sss_progress,
        sss_delegate,
    )
    from core.automation.purchases import activity_shop_redeem, cert_redeem

    return {
        "event_clear": event_clear,
        "event_farm": event_clear,
        "event_scan": scan_event_progress,
        "sss_scan": scan_sss_progress,
        "sss_delegate": sss_delegate,
        "activity_shop_redeem": activity_shop_redeem,
        "cert_redeem": cert_redeem,
    }[step]


class AutopilotManager:
    def __init__(self) -> None:
        self.monitor = Monitor()
        self._lock = threading.RLock()
        self._logs: list[dict[str, str]] = []
        self._last_plan: dict[str, Any] | None = None
        self._inputs: AppConfig | None = None
        self._expires = 0.0
        self._last_error: str | None = None
        self._state = "idle"
        self._current: str | None = None
        self._current_account: str | None = None
        self._active_session: LiveSession | None = None
        self._results: list[dict[str, Any]] = []
        self._last_run_at: str | None = None
        self._worker: threading.Thread | None = None
        self._batch: dict | None = None
        self._growth_wait: dict | None = None
        self._finish = threading.Event()

    def finish_batch(self) -> None:
        with self._lock:
            if self._state != "running" or not self._batch:
                raise RuntimeError("没有正在执行的连续托管。")
            self._finish.set()
            self._batch["finishing"] = True

    def _publish(self, progress: dict) -> None:
        with self._lock:
            self._batch = progress

    def _log(self, level: str, message: str) -> None:
        with self._lock:
            self._logs.append(
                {"time": datetime.now(UTC).isoformat(), "level": level, "message": message}
            )
            del self._logs[:-80]

    def invalidate(self) -> None:
        with self._lock:
            self._last_plan = self._inputs = None

    def expire_preview(self) -> None:
        """Preserve a stale-plan conflict for a submit racing a settings change."""
        with self._lock:
            self._expires = 0

    def dry_run(
        self, config: AppConfig, data_dir: Path, guard: AutopilotSafetyGuard,
        batch: BatchOptions | None = None,
        reward_account_id: str | None = None,
        daily_account_id: str | None = None,
        rotation_mode: rotation.Mode | None = None,
        growth_account_id: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._state == "running":
                raise RuntimeError("执行尚未结束。")
            self.invalidate()
            snapshot = config.model_copy(deep=True)
            plan = build_autopilot_plan(snapshot, data_dir, batch, reward_account_id, daily_account_id,
                                        rotation_mode, growth_account_id)
            guard.record_audit(
                "autopilot_dry_run",
                mode="dry-run",
                outcome="ok",
                detail={"total": plan["total_actions"], "executable": plan["executable_actions"]},
            )
            self._last_plan = plan
            self._inputs = snapshot
            self._expires = time.monotonic() + PREVIEW_TTL
            self._last_error = None
            if self._state == "not_executed":
                self._state = "idle"
            self._log(
                "info",
                f"演练 {plan['total_actions']} 项，可执行 {plan['executable_actions']} 项。未操作游戏。",
            )
            return plan

    def _confirm(
        self,
        config: AppConfig,
        data_dir: Path,
        guard: AutopilotSafetyGuard,
        plan_id: str,
        confirm: bool,
        confirm_spend: bool,
        confirm_batch: bool,
        confirm_rotation: bool = False,
        confirm_growth: bool = False,
    ):
        guard.assert_can_apply()
        if config.demo_mode:
            raise SafetyViolationError("演示模式禁止执行。")
        plan = self._last_plan
        if not plan:
            if not config.safety.require_dry_run_before_apply and not any(
                _build_account_actions(a) for a in config.active_accounts()
            ):
                raise RuntimeError("计划为空，未执行任何游戏操作。")
            raise SafetyViolationError("请先按当前配置生成演练计划。")
        if config != self._inputs or time.monotonic() >= self._expires:
            self.invalidate()
            raise RuntimeError("配置已变化或演练已过期，请重新演练。")
        if not plan["executable_actions"]:
            for row in plan["actions"]:
                guard.record_audit(
                    row["step"], mode="apply", outcome=row["blocked_code"], detail=row
                )
            raise RuntimeError("当前计划没有可执行动作，未执行任何游戏操作。")
        if (
            not confirm
            or not plan_id
            or not secrets.compare_digest(plan_id.encode(), plan["plan_id"].encode())
        ):
            raise SafetyViolationError("必须核对并确认本轮演练。")
        batch = BatchOptions.model_validate(plan["batch"]) if plan.get("batch") else None
        if batch and not confirm_batch:
            raise SafetyViolationError("连续执行须单独确认轮数、时限、调整策略和共享额度。")
        queue = plan.get("rotation")
        if plan.get("growth") and not confirm_growth:
            raise SafetyViolationError("请单独确认本号跨天培养的范围、截止时间及每日额度。")
        if queue:
            if not confirm_rotation:
                raise SafetyViolationError("请单独确认轮换顺序、启动权限、定时范围和重试次数。")
            if any(a.get("blocked_reason") and a.get("blocked_code") != "already_claimed" for a in plan["actions"]):
                raise RuntimeError("轮换存在未通过检查的账号或任务，请调整后重新演练。")
            if queue["mode"] == "timed" and (not queue["slots"] or
                    datetime.fromisoformat(queue["slots"][0]) <= rotation.utc_now()):
                raise RuntimeError("未选择未来时间或首个时点已过，请重新演练。")
        if (
            any(
                (a["spends_currency"] or a.get("uses_resources") or a["step"] in ("sss_delegate", "event_farm", "recruit"))
                and not a.get("blocked_reason")
                for a in plan["actions"]
            )
            and not confirm_spend
        ):
            raise SafetyViolationError("本次涉及理智、理智药、委托卡、代币、采购凭证等凭证、代理卡、招聘许可、信用、龙门币、作战记录、养成材料、芯片组、芯片助剂、模组数据块、数据增补条与增补仪、合成原料、赤金、无人机或线索，请单独确认消耗。")
        self.invalidate()
        fresh, jobs = _prepare(config, data_dir, batch, plan["reward_account_id"], plan["daily_account_id"],
                               queue["mode"] if queue else None,
                               growth_account_id=plan.get("growth", {}).get("account_id"))
        if (_confirmation_actions(fresh) != _confirmation_actions(plan)
                or plan["game_date"] != fresh["game_date"]
                or queue and queue["mode"] == "resume" and fresh["rotation"] != queue):
            raise RuntimeError("作业、关卡进度、游戏日期或待核实记录已变化，请重新演练。")
        return plan, jobs

    def start_apply(
        self,
        config: AppConfig,
        data_dir: Path,
        guard: AutopilotSafetyGuard,
        *,
        plan_id: str = "",
        confirm: bool = False,
        confirm_spend: bool = False,
        confirm_batch: bool = False,
        confirm_rotation: bool = False,
        confirm_growth: bool = False,
        arm: Callable | None = None,
        valid: Callable[[], bool] | None = None,
        release: Callable[[], None],
    ) -> str:
        with self._lock:
            if self._state == "running":
                raise RuntimeError("正在执行，不能重复提交。")
            try:
                plan, jobs = self._confirm(config, data_dir, guard, plan_id, confirm, confirm_spend,
                                           confirm_batch, confirm_rotation, confirm_growth)
            except (SafetyViolationError, RuntimeError) as exc:
                self._last_error = str(exc)
                self._state = "not_executed"
                self._log("warn", str(exc))
                guard.record_audit(
                    "autopilot_run",
                    mode="apply",
                    outcome="not_executed",
                    detail={"reason": str(exc), "executed": 0},
                )
                raise
            if plan.get("growth") or plan.get("rotation") and plan["rotation"]["mode"] == "timed":
                if not arm or not valid or not valid():
                    raise RuntimeError("尚未保存计划或配置已变化。")
                arm(config.model_copy(deep=True), plan, valid)
                self._log("info", "已确认本号跨天培养，准备复核库存。" if plan.get("growth")
                          else "已确认定时轮换，等待首个北京时间时点。")
                release()
                return "armed"
            self._start(config, data_dir, guard, plan, jobs, release, valid)
            return "running"

    def start_growth_due(self, config, data_dir, guard, approved, release, valid):
        with self._lock:
            scope = approved["growth"]
            previous, = approved["actions"]
            guard.assert_can_apply(spends_currency=previous["spends_currency"])
            if not valid() or config.demo_mode or self._state == "running":
                raise RuntimeError("跨天培养授权或运行状态已变化。")
            basis = previous["growth_binding"]
            with training_supply.confirmed_box(basis["box"], scope["until"]):
                plan, jobs = _prepare(config, data_dir, growth_account_id=scope["account_id"],
                                      growth_basis=basis)
            if not valid():
                raise RuntimeError("重算期间跨天培养授权已失效。")
            current, = plan["actions"]
            if current.get("blocked_code") != "already_claimed" and (
                current.get("blocked_reason") or any(previous.get(k) != current.get(k) for k in (
                    "step", "account_id", "expected_uid", "endpoint", "daily_digest",
                    "growth_binding", "uses_resources", "spends_currency",
                ))
            ):
                raise RuntimeError("跨天培养目标、资源或账号绑定已变化，请重新演练。")
            plan["growth"] = scope
            self.invalidate()
            self._start(config, data_dir, guard, plan, jobs, release, valid)

    def start_due(self, config, data_dir, guard, approved, slot, release, valid):
        with self._lock:
            guard.assert_can_apply()
            if not valid() or config.demo_mode or self._state == "running":
                raise RuntimeError("定时授权或运行状态已变化。")
            plan, jobs = _prepare(config, data_dir, rotation_mode="now")
            rotation.check_due(approved, plan, slot)
            plan["slot"] = slot
            self.invalidate()
            self._log("info", f"到达定时轮换时点 {slot}，已按当前回执重算额度。")
            self._start(config, data_dir, guard, plan, jobs, release, valid)

    def _start(self, config, data_dir, guard, plan, jobs, release, valid):
        self._results = []
        self._batch = None
        self._growth_wait = None
        self._finish.clear()
        self._last_error = None
        self._last_run_at = datetime.now(UTC).isoformat()
        self._worker = threading.Thread(
            target=self._execute,
            daemon=False,
            args=(config.model_copy(deep=True), data_dir, guard, plan, jobs, release, valid),
            name="ark-console-autopilot",
        )
        self._state = "running"
        self.monitor.start(data_dir, plan, self._last_run_at)
        try:
            self._worker.start()
        except Exception:
            self._state = "failed"
            self.monitor.finish(config, self._state)
            raise

    def _record(
        self,
        row: dict[str, Any],
        guard: AutopilotSafetyGuard,
        outcome: str,
        message: str,
        count: int,
        pending_id: str | None = None,
        issue: str | None = None,
    ) -> None:
        result = {
            "account_id": row["account_id"],
            "step": row["step"],
            "outcome": outcome,
            "message": message,
            "verified_count": count,
            "pending_id": pending_id,
        }
        with self._lock:
            if self._batch:
                result["round"] = self._batch["round"]
            self._results.append(result)
            self.monitor.record(result, issue or ("startup" if self._current == "startup" else None))
            self._active_session = None
            self._current_account = self._current = None
            self._log(
                "info" if outcome == "verified" else "warn", f"[{row['account_name']}] {message}"
            )
        guard.record_audit(row["step"], mode="summary", outcome=outcome, detail=result)

    def _execute(
        self,
        config: AppConfig,
        data_dir: Path,
        guard: AutopilotSafetyGuard,
        plan: dict[str, Any],
        jobs: dict[str, dict[str, bytes]],
        release: Callable[[], None],
        valid: Callable[[], bool] | None = None,
    ) -> None:
        ledger = Ledger(data_dir)
        budget = Budget(config.safety.max_actions_per_run)
        accounts = {a.id: a for a in config.active_accounts()}
        sessions: dict[str, LiveSession] = {}
        unavailable: set[str] = set()
        state, error = "failed", None
        batch = None

        def check_daily() -> None:
            if not valid or not valid() or game_date() != plan["game_date"]:
                raise ActionBlocked("执行授权或游戏日已变化，请重新演练。")

        try:
            if plan.get("batch"):
                if not valid:
                    raise ActionBlocked("缺少持续授权核对，未执行。")
                batch = Batch(BatchOptions.model_validate(plan["batch"]), plan, config, data_dir,
                              guard, valid, self._publish, lambda msg: self._log("info", msg), self._finish)
                batch.report(budget)
            eligible = {a["account_id"] for a in plan["actions"] if not a.get("blocked_reason")}
            growth = plan.get("growth")
            grant = training_supply.confirmed_box(
                plan["actions"][0]["growth_binding"]["box"], growth["until"],
            ) if growth and eligible else nullcontext()
            with grant, exclusive_run([accounts[k] for k in eligible], data_dir):
                if ledger.pending():
                    raise ActionBlocked("上次提交尚未核实，请先核对。")
                if plan.get("slot"):
                    check_daily()
                    if not ledger.claim_rotation(plan["slot"], rotation.members(config)):
                        raise ActionBlocked("该时段已被领取，不重复执行。")
                checkpoint = None
                if plan.get("rotation") and config.rotation.resume_tasks:
                    check_daily()
                    checkpoint = checkpoints.Writer(ledger, config, plan, budget)
                    if plan["rotation"]["mode"] == "resume":
                        self._log("info", f"已从轮换断点恢复，原批次剩余 {budget.remaining} 次提交。")
                elif plan.get("rotation") and ledger.rotation_checkpoint():
                    ledger.save_rotation_checkpoint(None)
                schedule = batch.schedule(accounts, sessions, budget) if batch else plan["actions"]
                for row in schedule:
                    if row.get("blocked_reason"):
                        outcome = "already_claimed" if row["blocked_code"] == "already_claimed" else "blocked"
                        self._record(row, guard, outcome, row["blocked_reason"], 0)
                        continue
                    if not budget.remaining:
                        self._record(row, guard, "skipped", "已达到本轮执行上限。", 0, issue="budget")
                        continue
                    key, step = row["account_id"], row["step"]
                    if key in unavailable:
                        self._record(row, guard, "skipped", "本号连接失败，跳过剩余日常。", 0, issue="offline")
                        continue
                    with self._lock:
                        self._current_account = key
                        self._current = "startup" if plan.get("rotation") and key not in sessions else step
                        self.monitor.step()
                    session = None
                    try:
                        guard.assert_can_apply(spends_currency=row["spends_currency"])
                        if growth:
                            check_daily()
                        if game_date() != plan["game_date"]:
                            raise ActionBlocked("已进入新的游戏日，请重新演练。")
                        if step == "claim_event" and not reward_policy.active(
                            accounts[key].autopilot.reward_event, rotation.utc_now()
                        ):
                            if checkpoint:
                                checkpoint.complete(row)
                            self._record(row, guard, "observed", "已过领奖截止时间，未进入活动。", 0)
                            continue

                        def authorize_daily(item=row, account=accounts[key]):
                            check_daily()
                            if item.get("cert_months"):
                                guard.assert_can_apply(spends_currency=True)
                                if item["cert_months"][0]["period"] != game_date()[:7]:
                                    raise ActionBlocked("凭证商店已重置，请重新演练。")
                            if item.get("event_window") and not event_rotation.eligible(
                                account.autopilot, item["step"], rotation.utc_now(), item["sold_out"]
                            ):
                                raise ActionBlocked("活动时段已切换，本轮不追加新任务，请重新演练。")

                        if row.get("event_window"):
                            authorize_daily()
                            if not event_rotation.eligible(accounts[key].autopilot, step, rotation.utc_now(),
                                                           ledger.event_usage(accounts[key])["sold_out"]):
                                raise ActionBlocked("本期售罄状态已变化，请重新演练。")
                        if key not in sessions:
                            startup = Recovery(
                                config.rotation, check_daily,
                                lambda delay, account_id=key: self.monitor.retry(account_id, delay),
                                lambda kind, account_id=key: self.monitor.incident(
                                    account_id, self._current or "startup", kind
                                ),
                            ) if plan.get("rotation") else None
                            if startup:
                                self._log("info", f"[{row['account_name']}] 开始核对轮换设备和登录状态。")
                            sessions[key] = LiveSession(
                                accounts[key],
                                guard,
                                ledger,
                                budget,
                                lambda msg: self._log("info", msg),
                                **({"prepare": startup.prepare} if startup else {}),
                            )
                            if startup:
                                sessions[key].read_retry = startup.retry
                                with self._lock:
                                    self._current = step
                                    self.monitor.step()
                        session = sessions[key]
                        session.step = step
                        session.growth_binding = row.get("growth_binding")
                        session.growth_until = growth["until"] if growth else None
                        session.verified_count = 0
                        with self._lock:
                            self._active_session = session
                        session.finish_requested = self._finish.is_set if batch else lambda: False
                        session.reward_digest = row.get("reward_digest", "")
                        session.daily_digest = row.get("daily_digest", "")
                        session.rotation_event = row if row.get("event_window") and step in event_rotation.STEPS else None
                        session.cert_month = row["cert_months"][0] if row.get("cert_months") else None
                        session.base_period = row["daily_usage"]["base"]["period"] if step in base_policy.BASE else ""
                        if batch:
                            session.authorize = lambda acc=accounts[key], item=row: batch.check_row(acc, item)
                            session.first_only = step == "event_clear" and batch.options.strategy == "progress"
                            session.farm_check = lambda target, acc=accounts[key], item=row: batch.guard_farm(acc, item, target)
                            session.authorize()
                            guard.record_audit("autopilot_decision", mode="apply", outcome="selected",
                                               detail=batch.decisions[-1])
                        elif plan.get("rotation") or step in REWARD_TARGETS or step in daily_policy.DAILY or session.cert_month:
                            session.authorize = authorize_daily
                            session.authorize()
                        session.stages = row["targets"] if step in ("event_clear", "event_farm") else []
                        session.jobs = jobs.get(key, {})
                        executor = _executor(step)
                        message = (session.recovery.execute(session, executor)
                                   if plan.get("rotation") else executor(session))
                        if session.pending:
                            raise ActionBlocked("动作已提交，未取得可核实结果。")
                        if step == growth_sanity.STEP and session.growth_wait:
                            wait = session.growth_wait
                            if growth and datetime.fromisoformat(wait["next_at"]) < datetime.fromisoformat(growth["until"]):
                                self._growth_wait = wait
                                message += f"下次核对 {wait['next_at']}。"
                            elif growth and wait.get("watch"):
                                self._growth_wait = wait
                                message += "已知开放时间超出授权期，期间仅留意新的全开放公告。"
                            else:
                                message += "本轮结束，未安排后续唤醒。"
                        if session.shop_cleared and step == event_rotation.SHOP and session.rotation_event:
                            ledger.mark_sold_out(session.account)
                            message += (" 下轮恢复常规刷图。" if session.account.autopilot.post_shop_clear_action
                                        == "restore_normal" else " 关卡关闭前继续活动刷图。")
                        elif session.shop_cleared and step == "activity_shop_redeem":
                            message += " 已核实搬空，" + (
                                "建议切回常驻。"
                                if session.account.autopilot.post_shop_clear_action
                                == "restore_normal"
                                else "建议继续刷活动材料。"
                            )
                        count = session.verified_count
                        observed = (step in ("event_scan", "sss_scan") or step in REWARD_TARGETS
                                    or step in daily_policy.DAILY or bool(session.rotation_event or session.cert_month))
                        outcome = "verified" if count else ("observed" if observed else "skipped")
                        if step in (module_policy.STEP, growth_training.STEP, growth_sanity.STEP) and session.module_failure:
                            outcome = "partial"
                        if step == "event_clear" and 0 < count < len(session.stages):
                            outcome = "partial"
                            message += " 剩余关卡未执行。"
                        if (session.rotation_event and step == "event_farm"
                                and not budget.remaining and count < row["farm_runs"]):
                            outcome = "partial"
                            message += " 本轮提交额度已用尽。"
                        if checkpoint and outcome in ("observed", "verified"):
                            checkpoint.complete(row)
                        self._record(row, guard, outcome, message, count)
                    except Unavailable as exc:
                        if ledger.pending() or guard.emergency_stop.is_triggered:
                            raise
                        check_daily()
                        unavailable.add(key)
                        count = session.verified_count if session else 0
                        self._record(row, guard, "partial" if count else "skipped", str(exc), count, issue="offline")
                    except Exception as exc:
                        count = session.verified_count if session else 0
                        outcome = (
                            "partial"
                            if count
                            else (
                                "blocked"
                                if isinstance(exc, (ActionBlocked, SafetyViolationError))
                                else "failed"
                            )
                        )
                        if guard.emergency_stop.is_triggered:
                            outcome = "stopped"
                        if session and session.pending:
                            outcome = "pending"
                        self._record(
                            row,
                            guard,
                            outcome,
                            str(exc) or "执行中断。",
                            count,
                            session.pending_id if session else None,
                        )
                        raise
            state = (
                "completed"
                if self._results and all(r["outcome"] in ("verified", "observed", "already_claimed") for r in self._results)
                else (
                    "partial" if any(r["verified_count"] for r in self._results) else "not_executed"
                )
            )
        except Exception as exc:
            error = str(exc) or "任务中断，请核实游戏状态。"
            if not isinstance(exc, (ActionBlocked, SafetyViolationError)):
                logging.getLogger(__name__).exception("Autopilot worker stopped")
            self._log("error", error)
            if guard.emergency_stop.is_triggered:
                state = "stopped"
            elif any(r["verified_count"] for r in self._results):
                state = "partial"
            elif isinstance(exc, (ActionBlocked, SafetyViolationError)):
                state = "not_executed"
        finally:
            try:
                if ledger.pending():
                    state = "pending"
                if batch:
                    batch.reason = error or batch.reason
                    batch.report(budget)
                for row in ([] if batch else plan["actions"][len(self._results) :]):
                    self._record(row, guard, "skipped", "前序任务中断，未继续执行。", 0, issue="interrupted")
                guard.record_audit(
                    "autopilot_run",
                    mode="apply",
                    outcome=state,
                    detail={
                        "verified_count": sum(r["verified_count"] for r in self._results),
                        "error": error,
                    },
                )
            except (ValueError, OSError, sqlite3.Error) as exc:
                state, error = "failed", f"无法核对执行记录，请勿重试。{exc}"
            finally:
                with self._lock:
                    self._state, self._last_error, self._current = state, error, None
                    self._current_account = None
                    self._active_session = None
                    self.monitor.finish(config, state)
                release()

    def resolve(
        self,
        config: AppConfig,
        data_dir: Path,
        guard: AutopilotSafetyGuard,
        token: str,
        applied: bool,
    ) -> None:
        with self._lock, exclusive_run(config.active_accounts(), data_dir):
            if self._state == "running":
                raise RuntimeError("请先等待执行结束。")
            outcome = "manual_applied" if applied else "manual_not_applied"
            Ledger(data_dir).close(token, outcome, {"confirmed_by_user": True})
            message = "经人工核对，游戏中" + ("已生效。" if applied else "未生效。")
            for i, result in enumerate(self._results):
                if result.get("pending_id") == token:
                    self._results[i] = {
                        **result,
                        "outcome": outcome,
                        "pending_id": None,
                        "message": message,
                    }
            self.invalidate()
            self._state = "idle"
            self._last_error = None
            self._log("info", message + "再次执行前需要重新演练。")
            guard.record_audit(
                "autopilot_resolve", mode="manual", outcome=outcome, detail={"id": token}
            )

    def status(
        self, guard: AutopilotSafetyGuard, config: AppConfig, data_dir: Path
    ) -> dict[str, Any]:
        with self._lock:
            if self._last_plan and (config != self._inputs or time.monotonic() >= self._expires):
                self.invalidate()
            try:
                pending = Ledger(data_dir).pending()
                error = self._last_error
                state = "pending" if pending and self._state != "running" else self._state
            except (OSError, ValueError, sqlite3.Error):
                pending, error, state = [], "无法读取托管记录，已禁止执行。", "failed"
            return {
                "state": state,
                "emergency_stop": guard.emergency_stop.is_triggered,
                "read_only_mode": guard.safety.read_only_mode,
                "last_run_at": self._last_run_at,
                "last_error": error,
                "last_plan": self._last_plan,
                "logs": self._logs.copy(),
                "current_step": self._current,
                "current_account": self._current_account,
                "checkpoint": None if state == "running" else checkpoints.status(Ledger(data_dir), config),
                "monitor": self.monitor.status(
                    data_dir, self._active_session.verified_count if self._active_session else 0,
                    bool(self._active_session and self._active_session.pending),
                ),
                "batch": self._batch,
                "growth_wait": self._growth_wait,
                "results": self._results.copy(),
                "pending": pending,
            }

    def shutdown(self, guard: AutopilotSafetyGuard) -> None:
        if self._worker and self._worker.is_alive():
            guard.emergency_stop.trigger()
            self._worker.join(timeout=30)
