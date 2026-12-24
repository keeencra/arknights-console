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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.adapters.emulator import Resolution
from core.automation.continuity import Batch, BatchOptions, event_scope, extra_actions, freeze_extra
from core.automation.copilot import validate_job
from core.automation.ledger import Ledger, exclusive_run, identity
from core.automation.safety import AutopilotSafetyGuard, SafetyViolationError
from core.automation.session import ActionBlocked, Budget, LiveSession
from core.config import AccountConfig, AppConfig, EmulatorType, ServerRegion
from core.planners.monthly_card import game_date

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
            targets.extend(policy.green_cert_items)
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
) -> tuple[dict[str, Any], dict[str, dict[str, bytes]]]:
    ledger = Ledger(data_dir)
    pending = ledger.pending()
    accounts = [a for a in config.active_accounts() if a.autopilot.enabled]
    planned: list[dict[str, Any]] = []
    jobs: dict[str, dict[str, bytes]] = {}
    for account in accounts:
        policy = account.autopilot
        serial = account.emulator.adb_endpoint or ""
        extras = extra_actions(account, batch) if batch else []
        regular = [] if batch and batch.strategy == "inspect" else _build_account_actions(account)
        for row in extras + regular:
            planned.append(row)
            row.update(
                supported=False, expected_uid=policy.expected_uid, endpoint=serial, targets=[]
            )
            code = "blocked"
            try:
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
                if any(
                    a.id != account.id
                    and (
                        identity(a) == identity(account)
                        or (a.emulator.adb_endpoint or "").casefold() == serial.casefold()
                    )
                    for a in accounts
                ):
                    raise ValueError("多个启用托管的账号共用 UID 或设备，请核对绑定。")
                w, h = account.emulator.expected_resolution
                if w < 1280 or h < 720 or not Resolution(w, h).is_standard_16_9():
                    raise ValueError("请设置设备实际使用的 16:9 横屏分辨率，最低 1280×720。")
                if pending:
                    raise ValueError("有尚未核实的提交。请先核对游戏内结果。")
                if row["step"] == "event_clear" and any(
                    not re.fullmatch(r"[A-Z][A-Z0-9]{0,7}-(?:(?:S|EX)-)?[0-9]{1,3}", stage)
                    for stage in policy.event_stages
                ):
                    raise ValueError("关卡编号无效，请使用普通、EX 或 S 区的完整关卡号。")
                if batch and (row["step"].startswith("event_") or row["step"] == "activity_shop_redeem"):
                    row["event_scope"] = event_scope(account, datetime.now(UTC))
                if row["step"] in ("event_scan", "event_farm"):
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
    now = datetime.now(UTC)
    return {
        "mode": "dry-run",
        "batch": batch.model_dump() if batch else None,
        "generated_at": now.isoformat(),
        "game_date": game_date(now),
        "plan_id": secrets.token_urlsafe(24),
        "expires_at": (now + timedelta(seconds=PREVIEW_TTL)).isoformat(),
        "read_only_mode": config.safety.read_only_mode,
        "allow_spend_currency": config.safety.allow_spend_currency,
        "max_actions_per_run": config.safety.max_actions_per_run,
        "total_actions": len(planned),
        "executable_actions": sum(not a.get("blocked_reason") for a in planned),
        "actions": planned,
    }, jobs


def build_autopilot_plan(config: AppConfig, data_dir: Path, batch: BatchOptions | None = None) -> dict[str, Any]:
    plan, _ = _prepare(config, data_dir, batch)
    report_path = data_dir / "reports" / "autopilot_last_plan.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    # A saved report must never be usable to confirm a running instance's preview.
    report = {k: v for k, v in plan.items() if k != "plan_id"}
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return plan


def _executor(step: str) -> Callable[[LiveSession], str]:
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
        self._lock = threading.RLock()
        self._logs: list[dict[str, str]] = []
        self._last_plan: dict[str, Any] | None = None
        self._inputs: AppConfig | None = None
        self._expires = 0.0
        self._last_error: str | None = None
        self._state = "idle"
        self._current: str | None = None
        self._results: list[dict[str, Any]] = []
        self._last_run_at: str | None = None
        self._worker: threading.Thread | None = None
        self._batch: dict | None = None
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
    ) -> dict[str, Any]:
        with self._lock:
            if self._state == "running":
                raise RuntimeError("执行尚未结束。")
            self.invalidate()
            snapshot = config.model_copy(deep=True)
            plan = build_autopilot_plan(snapshot, data_dir, batch)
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
        if (
            any(
                (a["spends_currency"] or a["step"] in ("sss_delegate", "event_farm"))
                and not a.get("blocked_reason")
                for a in plan["actions"]
            )
            and not confirm_spend
        ):
            raise SafetyViolationError("本次涉及补货理智、代币、凭证或代理卡，请单独确认消耗。")
        self.invalidate()
        fresh, jobs = _prepare(config, data_dir, batch)
        if fresh["actions"] != plan["actions"] or plan["game_date"] != fresh["game_date"]:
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
        valid: Callable[[], bool] | None = None,
        release: Callable[[], None],
    ) -> None:
        with self._lock:
            if self._state == "running":
                raise RuntimeError("正在执行，不能重复提交。")
            try:
                plan, jobs = self._confirm(config, data_dir, guard, plan_id, confirm, confirm_spend, confirm_batch)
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
            self._results = []
            self._batch = None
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
            try:
                self._worker.start()
            except Exception:
                self._state = "failed"
                raise

    def _record(
        self,
        row: dict[str, Any],
        guard: AutopilotSafetyGuard,
        outcome: str,
        message: str,
        count: int,
        pending_id: str | None = None,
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
        state, error = "failed", None
        batch = None
        try:
            if plan.get("batch"):
                if not valid:
                    raise ActionBlocked("缺少持续授权核对，未执行。")
                batch = Batch(BatchOptions.model_validate(plan["batch"]), plan, config, data_dir,
                              guard, valid, self._publish, lambda msg: self._log("info", msg), self._finish)
                batch.report(budget)
            eligible = {a["account_id"] for a in plan["actions"] if not a.get("blocked_reason")}
            with exclusive_run([accounts[k] for k in eligible], data_dir):
                if ledger.pending():
                    raise ActionBlocked("上次提交尚未核实，请先核对。")
                schedule = batch.schedule(accounts, sessions, budget) if batch else plan["actions"]
                for row in schedule:
                    if row.get("blocked_reason"):
                        self._record(row, guard, "blocked", row["blocked_reason"], 0)
                        continue
                    if not budget.remaining:
                        self._record(row, guard, "skipped", "已达到本轮执行上限。", 0)
                        continue
                    key, step = row["account_id"], row["step"]
                    with self._lock:
                        self._current = step
                    session = None
                    try:
                        guard.assert_can_apply(spends_currency=row["spends_currency"])
                        if game_date() != plan["game_date"]:
                            raise ActionBlocked("已进入新的游戏日，请重新演练。")
                        if key not in sessions:
                            sessions[key] = LiveSession(
                                accounts[key],
                                guard,
                                ledger,
                                budget,
                                lambda msg: self._log("info", msg),
                            )
                        session = sessions[key]
                        if batch:
                            session.authorize = lambda acc=accounts[key], item=row: batch.check_row(acc, item)
                            session.first_only = step == "event_clear" and batch.options.strategy == "progress"
                            session.farm_check = lambda target, acc=accounts[key], item=row: batch.guard_farm(acc, item, target)
                            session.authorize()
                            guard.record_audit("autopilot_decision", mode="apply", outcome="selected",
                                               detail=batch.decisions[-1])
                        session.step = step
                        session.verified_count = 0
                        session.stages = row["targets"] if step in ("event_clear", "event_farm") else []
                        session.jobs = jobs.get(key, {})
                        message = _executor(step)(session)
                        if session.pending:
                            raise ActionBlocked("动作已提交，未取得可核实结果。")
                        if session.shop_cleared and step == "activity_shop_redeem":
                            message += " 已核实搬空，" + (
                                "建议切回常驻。"
                                if session.account.autopilot.post_shop_clear_action
                                == "restore_normal"
                                else "建议继续刷活动材料。"
                            )
                        count = session.verified_count
                        outcome = "verified" if count else ("observed" if step in ("event_scan", "sss_scan") else "skipped")
                        if step == "event_clear" and 0 < count < len(session.stages):
                            outcome = "partial"
                            message += " 已到本轮执行上限，剩余关卡未执行。"
                        self._record(row, guard, outcome, message, count)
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
                if self._results and all(r["outcome"] in ("verified", "observed") for r in self._results)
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
                    self._record(row, guard, "skipped", "前序任务中断，未继续执行。", 0)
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
                "batch": self._batch,
                "results": self._results.copy(),
                "pending": pending,
            }

    def shutdown(self, guard: AutopilotSafetyGuard) -> None:
        if self._worker and self._worker.is_alive():
            guard.emergency_stop.trigger()
            self._worker.join(timeout=30)
