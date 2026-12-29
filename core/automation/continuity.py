"""Opt-in multi-round execution. Decisions can only narrow a confirmed plan."""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from core.automation.daily_policy import DAILY
from core.automation.ledger import REWARD_TARGETS, Ledger
from core.automation.safety import AutopilotSafetyGuard
from core.automation.session import ActionBlocked, Budget, LiveSession
from core.config import AccountConfig, AppConfig
from core.planners.monthly_card import BEIJING_TZ, game_date
from core.planners.operations import AccountOperationsState, _load_raw_store
from core.services.accounts import read_depot_file
from core.services.materials import active_presets, material_plan
from core.services.overview import resolve_account_dir
from core.services.periods import windows


class BatchOptions(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    rounds: int = Field(ge=2, le=24)
    interval_seconds: int = Field(default=60, ge=5, le=3600)
    duration_minutes: int = Field(default=60, ge=1, le=360)
    strategy: Literal["progress", "materials", "ordered", "inspect"] = "progress"
    scan_event: bool = False
    delegations: int = Field(default=1, ge=1, le=12)
    farm_limit: int = Field(default=0, ge=0, le=24)


def extra_actions(account: AccountConfig, options: BatchOptions) -> list[dict]:
    policy = account.autopilot
    rows = []
    base = {"account_id": account.id, "account_name": account.name, "spends_currency": False}
    event = policy.allow_event_clear and policy.event_clear_mode != "off"
    if event and (options.scan_event or options.strategy == "inspect"):
        rows.append(
            {
                **base,
                "step": "event_scan",
                "risk": "low",
                "summary": "进入活动任务和蚀刻章页，识别可见进度，不领取奖励",
            }
        )
    if options.strategy == "inspect":
        if policy.allow_sss:
            rows.append(
                {
                    **base,
                    "step": "sss_scan",
                    "risk": "low",
                    "summary": "进入指定保全地图，仅核对报酬进度，不使用代理卡",
                }
            )
        return rows
    if event and options.farm_limit:
        rows.append(
            {
                **base,
                "step": "event_farm",
                "risk": "medium",
                "summary": f"按库存缺口代理补货，最多 {options.farm_limit} 次",
            }
        )
    return rows


def event_scope(account: AccountConfig, now: datetime) -> dict | None:
    name = account.autopilot.event_name.strip()
    presets = active_presets(account, now)
    matches = [item for item in presets if item["name"] == name]
    if len(matches) > 1 or (presets and not matches):
        raise ValueError("活动期次不唯一或名称与进行中的预设冲突。")
    if not matches:
        return None
    ev = matches[0]
    return {"key": ev["key"], "start": ev["start"].isoformat(), "end": ev["end"].isoformat()}


def stock(account: AccountConfig, data: Path, now: datetime) -> dict:
    state = AccountOperationsState.model_validate(_load_raw_store(data).get(account.id) or {})
    event = state.event
    if (
        event.active_event.strip() != account.autopilot.event_name.strip()
        or not event.material_target
    ):
        return {}
    folder = resolve_account_dir(account, data)
    try:
        counts, _, synced = read_depot_file(folder / "latest_DepotData.json")
    except (OSError, TypeError, ValueError, OverflowError):
        return {}
    snapshot = {"depot": {"synced_at": synced}, "depot_counts": counts}
    result = material_plan(account, active_presets(account, now), event.active_event, snapshot, now)
    if result["issue"]:
        return {}
    end = datetime.fromisoformat(result["end"]).astimezone(BEIJING_TZ)
    if event.end_date and event.end_date != end.date().isoformat():
        return {}
    return {
        "goal": event.material_target,
        "at": result["synced_at"],
        "items": {
            r["stage"]: r for r in result["rows"] if r["stage"] in account.autopilot.event_stages
        },
    }


def freeze_extra(account: AccountConfig, row: dict, ledger: Ledger, data: Path) -> list[str]:
    policy = account.autopilot
    if not policy.event_name.strip():
        raise ValueError("未指定活动名称。")
    if row["step"] == "event_scan":
        return [policy.event_name, "活动任务", "蚀刻章"]
    inventory = stock(account, data, datetime.now(UTC))
    if not inventory or not row.get("event_scope") or "normal" not in policy.event_clear_tiers:
        raise ValueError("补货需普通关授权、同名本期预设、库存目标和本游戏日完整库存。")
    verified = eligible_farms(ledger, account, row, inventory)
    selected = {
        s: r
        for s, r in inventory["items"].items()
        if s in verified and r["stock"] < inventory["goal"] and r["cost"] is not None
    }
    if not selected:
        raise ValueError("没有同时符合库存缺口、已核验通关、理智成本和当日额度的关卡。")
    row["inventory"] = {**inventory, "items": selected}
    row["method"] = "proxy"
    return list(selected)


def eligible_farms(ledger: Ledger, account: AccountConfig, row: dict, inventory: dict) -> set[str]:
    if not inventory or not row.get("event_scope"):
        return set()
    return ledger.farmable(
        account,
        datetime.fromisoformat(row["event_scope"]["start"]),
        datetime.fromisoformat(inventory["at"]),
    )


def deficits(view: dict, allowed: list[str]) -> dict[str, int]:
    return {
        code: view["goal"] - info["stock"]
        for code, info in view.get("items", {}).items()
        if code in allowed and info["stock"] < view["goal"]
    }


def choose_stage(stages: list[str], strategy: str, missions: dict, gaps: dict) -> tuple[str, str]:
    """Preserve the user's order for equal ranks and unknown progress."""
    if strategy == "progress":
        for stage in stages:
            if missions.get(stage) == "open":
                return stage, "本次任务页显示尚未完成"
    if strategy == "materials":
        choices = [s for s in stages if gaps.get(s, 0) > 0]
        if choices:
            stage = max(choices, key=gaps.get)
            return stage, f"当前库存缺口最大，差 {gaps[stage]} 件"
    return stages[0], "按已确认的关卡顺序"


def _full(rewards: dict | None) -> bool:
    return bool(rewards and rewards.get("strip") == 60 and rewards.get("device") == 24)


def simulate_strategy(options: BatchOptions) -> dict:
    """Inspect the local stage selection rule with fixed inputs, without a grant or device."""
    from core.services.game_progress import recognize

    stages = ["AB-1", "AB-2", "AB-3"]
    profile = {
        "goal": 100,
        "items": {code: {"stock": n} for code, n in zip(stages, (80, 51, 20), strict=True)},
    }
    page = recognize(
        [{"text": t} for t in ("活动任务", "通关AB-2", "0/1", "蚀刻章套组", "已获得7枚 共计10枚")]
    )
    decisions = []
    for number in range(1, options.rounds + 1):
        if (number - 1) * options.interval_seconds >= options.duration_minutes * 60 or not stages:
            break
        if number == 1 and (options.scan_event or options.strategy == "inspect"):
            step, target, reason = "event_scan", "示例活动", "AB-2 任务未完成，蚀刻章 7 / 10"
        elif options.strategy == "inspect":
            step, target, reason = "sss_scan", "示例地图", "保全报酬 20 / 60、8 / 24，仅查看"
            stages.clear()
        else:
            missions = page["missions"] if options.scan_event else {}
            target, reason = choose_stage(
                stages, options.strategy, missions, deficits(profile, stages)
            )
            stages.remove(target)
            step = "event_clear"
        decisions.append(
            {
                "account_id": "模拟号",
                "round": number,
                "step": step,
                "target": target,
                "reason": reason,
            }
        )
    return {"ok": True, "simulation": True, "decisions": decisions}


class Batch:
    """One process-local grant. Never restart this loop from saved reports or user notes."""

    def __init__(
        self,
        options: BatchOptions,
        plan: dict,
        config: AppConfig,
        folder: Path,
        guard: AutopilotSafetyGuard,
        valid: Callable[[], bool],
        publish: Callable[[dict], None],
        log: Callable[[str], None],
        finish: Event,
    ):
        self.options = options
        self.plan = plan
        self.config = config
        self.data = folder
        self.guard = guard
        self.valid = valid
        self.publish = publish
        self.log = log
        self.finish = finish
        self.waiting_for_stock: set[str] = set()
        self.ledger = Ledger(folder)
        self.deadline = time.monotonic() + options.duration_minutes * 60
        self.ends = datetime.now(UTC) + timedelta(minutes=options.duration_minutes)
        self.round = 0
        self.decisions: list[dict] = []
        self.seen: dict[str, set[str]] = defaultdict(set)
        self.delegated: dict[str, int] = defaultdict(int)
        self.farmed: dict[str, int] = defaultdict(int)
        self.complete: set[tuple[str, str]] = set()
        self.reason = ""

    def report(self, budget: Budget, *, waiting: datetime | None = None) -> None:
        self.publish(
            {
                **self.options.model_dump(),
                "round": self.round,
                "remaining": budget.remaining,
                "ends_at": self.ends.isoformat(),
                "waiting_until": waiting.isoformat() if waiting else None,
                "decisions": self.decisions[-100:],
                "reason": self.reason,
                "finishing": self.finish.is_set(),
            }
        )

    def check(self) -> None:
        self.guard.assert_can_apply()
        if game_date() != self.plan["game_date"]:
            raise ActionBlocked("游戏日已切换，连续授权结束。")
        if time.monotonic() >= self.deadline or datetime.now(UTC) >= self.ends:
            raise ActionBlocked("已到连续托管时限。")
        if not self.valid():
            raise ActionBlocked("客户端配置或授权已变化，连续托管终止。")

    def check_row(self, account: AccountConfig, row: dict) -> None:
        self.check()
        if row["step"].startswith("event_") or row["step"] == "activity_shop_redeem":
            scope = row.get("event_scope")
            if scope and datetime.now(UTC) >= datetime.fromisoformat(scope["end"]):
                raise ActionBlocked("活动期次已结束。")

    def _inventory(self, account: AccountConfig, row: dict) -> dict:
        current = stock(account, self.data, datetime.now(UTC))
        baseline = row["inventory"]
        if not current or current["goal"] != baseline["goal"]:
            return {}
        synced = datetime.fromisoformat(current["at"])
        if synced < datetime.fromisoformat(baseline["at"]):
            return {}
        for stage, original in baseline["items"].items():
            updated = current["items"].get(stage)
            if not updated or (original["id"], original["cost"]) != (
                updated["id"],
                updated["cost"],
            ):
                return {}
        return current

    def guard_farm(self, account: AccountConfig, row: dict, target: str) -> None:
        self.check_row(account, row)
        current = self._inventory(account, row)
        if (
            self.farmed[account.id] >= self.options.farm_limit
            or event_scope(account, datetime.now(UTC)) != row.get("event_scope")
            or target not in eligible_farms(self.ledger, account, row, current)
            or target not in deficits(current, row["targets"])
        ):
            raise ActionBlocked("库存、预设或补货额度已变化，不提交本次代理。")

    def _next(
        self, account: AccountConfig, rows: list[dict], session: LiveSession | None
    ) -> dict | None:
        key = account.id
        self.waiting_for_stock.discard(key)
        observed = session.observations if session else {}
        now = datetime.now(UTC)
        candidates = []
        for row in rows:
            step = row["step"]
            if (key, step) in self.complete:
                continue
            if step == "event_scan":
                return {**row, "reason": "先核对任务和蚀刻章，画面本身不构成结算"}
            if step == "sss_scan":
                return {**row, "reason": "仅核对两项保全报酬，不委托"}
            if step == "sss_delegate":
                if self.delegated[key] >= self.options.delegations:
                    continue
                start, end = windows(now)["sss"]
                if _full(observed.get("sss")) or _full(
                    self.ledger.sss_rewards(account, start, now)
                ):
                    self.complete.add((key, step))
                    self.log(f"[{key}] 保全两项报酬已满，跳过委托。")
                    continue
                urgent = end - now <= timedelta(days=1) and self.options.strategy != "ordered"
                candidates.append(
                    (
                        0 if urgent else 3,
                        {**row, "reason": "保全即将重置" if urgent else "本期报酬未核满，入场复核"},
                    )
                )
            elif step == "growth_sanity":
                candidates.append((-2, {**row, "reason": "先核对本号培养缺口和共用理智额度"}))
            elif step == "annihilation":
                candidates.append((-1, {**row, "reason": "先核对本周合成玉余量，按剩余委托额度执行"}))
            elif step == "event_clear":
                available = set(self.ledger.stages(account, choose_one=True)) - self.seen[key]
                stages = [s for s in row["targets"] if s in available]
                if self.options.strategy == "progress":
                    for code in stages:
                        if observed.get("missions", {}).get(code) == "done":
                            self.log(f"[{key}] {code} 的普通任务已完成，跳过推图，不补记三星。")
                            self.seen[key].add(code)
                    stages = [code for code in stages if code not in self.seen[key]]
                if not stages:
                    continue
                view = (
                    stock(account, self.data, now) if self.options.strategy == "materials" else {}
                )
                stage, why = choose_stage(
                    stages,
                    self.options.strategy,
                    observed.get("missions", {}),
                    deficits(view, stages),
                )
                candidates.append((1, {**row, "targets": [stage], "reason": why}))
            elif step == "event_farm":
                if self.farmed[key] >= self.options.farm_limit:
                    continue
                if (
                    session
                    and session.shop_cleared
                    and account.autopilot.post_shop_clear_action == "restore_normal"
                ):
                    self.complete.add((key, step))
                    self.log(f"[{key}] 已核实搬空，按配置停止活动补货。")
                    continue
                current = self._inventory(account, row)
                allowed = eligible_farms(self.ledger, account, row, current)
                stages = [s for s in row["targets"] if s in allowed]
                gaps = deficits(current, stages)
                if gaps:
                    stage, why = choose_stage(stages, "materials", {}, gaps)
                    candidates.append((4, {**row, "targets": [stage], "reason": why}))
                elif (
                    current
                    and self.ledger.farmable(account)
                    and deficits(current, row["targets"])
                    and (self.seen[key] or self.farmed[key])
                ):
                    self.waiting_for_stock.add(key)
                    self.log(f"[{key}] 等待战斗后更新的库存，旧读数不能重复补货。")
                else:
                    self.log(f"[{key}] 补货结束，缺少有效库存、缺口或剩余额度。")
            elif step in ("activity_shop_redeem", "cert_redeem"):
                candidates.append((2, {**row, "reason": "仅执行一次已确认的兑换清单"}))
            elif step in DAILY:
                title = row.get("summary", DAILY[step])
                candidates.append((5, {**row, "reason": f"按本号当日剩余额度{title}，本批只检查一次"}))
            elif step in REWARD_TARGETS:
                candidates.append((6, {**row, "reason": "收尾核对本号可领取奖励，每类只检查一次"}))
        return min(candidates, key=lambda c: c[0])[1] if candidates else None

    def _wait(self) -> None:
        until = time.monotonic() + self.options.interval_seconds
        while not self.finish.is_set() and (remaining := until - time.monotonic()) > 0:
            self.guard.emergency_stop.wait(min(remaining, 1.0))
            self.check()

    def schedule(
        self, accounts: dict[str, AccountConfig], sessions: dict[str, LiveSession], budget: Budget
    ):
        by_account: dict[str, list] = defaultdict(list)
        for row in self.plan["actions"]:
            if row.get("blocked_reason"):
                yield row
            else:
                by_account[row["account_id"]].append(row)
        for number in range(1, self.options.rounds + 1):
            self.check()
            if self.finish.is_set():
                break
            if self.ledger.pending():
                raise ActionBlocked("有未核实的操作，禁止继续。")
            if not budget.remaining:
                self.reason = "已用尽本批次共享提交额度"
                break
            if (
                not any(
                    self._next(accounts[k], rows, sessions.get(k)) for k, rows in by_account.items()
                )
                and not self.waiting_for_stock
            ):
                self.reason = "没有符合当前证据和授权的剩余任务"
                break
            if number > 1:
                wake = datetime.now(UTC) + timedelta(seconds=self.options.interval_seconds)
                if wake >= self.ends or game_date(wake) != self.plan["game_date"]:
                    self.reason = "下一轮将超出时限或跨游戏日"
                    break
                self.report(budget, waiting=wake)
                self._wait()
                self.check()
                if self.finish.is_set():
                    break
            self.round = number
            self.report(budget)
            for key, rows in by_account.items():
                if not budget.remaining or self.finish.is_set():
                    break
                self.check()
                if self.ledger.pending():
                    raise ActionBlocked("出现未核实的提交，禁止重放。")
                account = accounts[key]
                decision = self._next(account, rows, sessions.get(key))
                if not decision:
                    continue
                step = decision["step"]
                if (step.startswith("event_") or step == "activity_shop_redeem") and (
                    event_scope(account, datetime.now(UTC)) != decision.get("event_scope")
                ):
                    raise ActionBlocked("活动预设期次变化，请重新演练。")
                self.check_row(account, decision)
                target = decision["targets"][0]
                self.decisions.append(
                    {
                        "round": number,
                        "account_id": key,
                        "step": step,
                        "target": target,
                        "reason": decision["reason"],
                    }
                )
                self.report(budget)
                self.log(f"第 {number} 轮 · {key} · {target} · {decision['reason']}")
                yield decision
                session = sessions[key]
                if step == "event_clear":
                    self.seen[key].add(target)
                elif step == "sss_delegate" and session.verified_count:
                    self.delegated[key] += 1
                elif step == "event_farm" and session.verified_count:
                    self.farmed[key] += 1
                else:
                    self.complete.add((key, step))
                self.report(budget)
        if self.finish.is_set():
            self.reason = "已按要求结束，不再开始下一项"
        elif not self.reason:
            self.reason = "达到连续轮数上限" if budget.remaining else "已用尽本批次共享提交额度"
        self.report(budget)
        self.log(self.reason)
