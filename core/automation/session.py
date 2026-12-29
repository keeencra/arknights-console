"""One bound foreground session. Only a confirmed daily rotation may prepare the lobby."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageStat

from core.adapters.emulator import (
    ARKNIGHTS_PACKAGES,
    EmulatorError,
    Resolution,
    create_emulator_adapter,
)
from core.adapters.maa_runner import _maa_is_running, detect_active_external_lock
from core.automation import (
    base_policy,
    cert_policy,
    daily_policy,
    event_rotation,
    reward_policy,
    rotation,
)
from core.automation.ledger import REWARD_TARGETS, Ledger, game_label
from core.automation.navigator import (
    HOME_TERMINAL_BTN,
    NAV_HOUSE_BTN,
    _is_home_screen,
    matches_home_uid,
    read_game_screen,
)
from core.automation.safety import AutopilotSafetyGuard, SafetyViolationError
from core.automation.vision import run_windows_ocr
from core.config import AccountConfig
from core.planners.monthly_card import game_date


class ActionBlocked(RuntimeError):
    """The target or the result could not be positively identified."""


class Interruption(RuntimeError):
    """Only raised by passive reads. Never raised to retry an input command."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def event_labels(event: str) -> tuple[str, ...]:
    names = (event, f"《{event}》", f"<{event}>")
    return names + tuple(f"{name}活动已开放" for name in names)


@dataclass
class Frame:
    image: Image.Image
    lines: list[dict[str, Any]]
    numeric_regions: list[tuple[int, int, int, int]] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "".join("".join(str(line["text"]).split()) for line in self.lines)


def terminal_button(home: Frame) -> tuple[int, int]:
    """For a UID-verified lobby only. WinRT may omit the large stylized terminal label."""
    labels = [row for row in home.lines if game_label(row["text"]) == "终端"]
    if len(labels) == 1:
        row = labels[0]
        return row["x"] + row["w"] // 2, row["y"] + row["h"] // 2
    if (
        not labels
        and _is_home_screen(home.text)
        and "理智" in home.text
        and "采购中心" in home.text
        and any(name in home.text for name in ("基建", "公开招募", "寻访"))
        and not any(name in home.text for name in ("确认", "取消", "购买", "关闭"))
    ):
        return round(home.image.width * HOME_TERMINAL_BTN[0]), round(
            home.image.height * HOME_TERMINAL_BTN[1]
        )
    raise ActionBlocked("未能从游戏首页确认唯一的终端入口。")


@dataclass
class Budget:
    remaining: int


class LiveSession:
    def __init__(
        self,
        account: AccountConfig,
        guard: AutopilotSafetyGuard,
        ledger: Ledger,
        budget: Budget,
        log: Callable[[str], None],
        prepare: Callable[[LiveSession], None] | None = None,
    ):
        self.account = account
        self.guard = guard
        self.log = log
        self.ledger = ledger
        self.budget = budget
        self.serial = account.emulator.adb_endpoint or ""
        self.uid = account.autopilot.expected_uid
        self._identified = False
        self.read_retry: Callable[[LiveSession], None] | None = None
        self.recovery = None
        self.authorize: Callable[[], None] | None = None
        self.observations: dict[str, Any] = {}
        self.first_only = False
        self.rotation_event: dict | None = None
        self.cert_month: dict | None = None
        self.farm_check: Callable[[str], None] | None = None
        self._next_idle_check = 0.0
        self._last_frame: Frame | None = None
        self._claim: str | None = None
        self.growth_receipt: str | None = None
        self._facts: dict[str, Any] = {}
        self._target = ""
        self._day = game_date()
        self.step = ""
        self.stages: list[str] = []
        self.jobs: dict[str, bytes] = {}
        self.reward_digest = ""
        self.daily_digest = ""
        self.growth_grant = None
        self.growth_wait = None
        self.growth_dose = None
        self.growth_block = ""
        self.growth_binding = None
        self.finish_requested = lambda: False
        self.base_period = ""
        self.shop_cleared = False
        self.verified_count = 0
        self.module_failure = False
        self.spent = {"green": 0, "yellow": 0, "event": 0}
        guard.assert_can_apply()
        if not self.serial or not self.uid or not account.autopilot.enabled:
            raise ActionBlocked("请先启用托管并绑定游戏 UID 和设备。")
        self._check_idle()
        adapter = create_emulator_adapter(account.emulator)
        if adapter is None:
            raise ActionBlocked("未配置可执行的模拟器。")
        self.adapter = adapter
        self.adapter.stop_signal = guard.emergency_stop
        self.adb_path = adapter.adb_path
        if prepare:
            prepare(self)
        if adapter.bound_serial() != self.serial:
            raise ActionBlocked("ADB 设备序列号与本轮绑定不符。")
        self.check()

    @property
    def remaining(self) -> int:
        return self.budget.remaining

    @property
    def pending(self) -> bool:
        return self._claim is not None

    @property
    def pending_id(self) -> str | None:
        return self._claim

    def _check_idle(self) -> None:
        self.guard.assert_can_apply()
        if detect_active_external_lock(self.guard.safety.external_lock_paths):
            raise ActionBlocked("有外部任务正在运行，已让出设备。")
        if self.account.maa_dir and _maa_is_running(
            Path(self.account.maa_dir).resolve() / "MAA.exe"
        ):
            raise ActionBlocked("该目录的 MAA 已在运行或无法确认空闲，本次已停止。")
        self._next_idle_check = time.monotonic() + 4

    def read_error(self, exc: EmulatorError) -> None:
        if self.recovery and self.recovery.settings.reconnect and self._identified and not self.pending:
            raise Interruption("transport", "设备读取中断。") from exc
        raise exc

    def check(self) -> None:
        try:
            self._check_device()
        except EmulatorError as exc:
            self.read_error(exc)

    def _check_device(self) -> None:
        self.guard.assert_can_apply()
        if self.authorize:
            self.authorize()
            if self.step == "claim_event" and not reward_policy.active(
                self.account.autopilot.reward_event, rotation.utc_now()
            ):
                raise ActionBlocked("活动领奖时段已变化，停止操作。")
            if self.step in ("base_shift","base_collect") and base_policy.period()!=self.base_period:
                raise ActionBlocked("基建班次已变化，请重新演练。")
            if self.adapter.bound_serial() != self.serial:
                raise ActionBlocked("托管期间设备绑定发生变化。")
        if self.account.maa_dir and time.monotonic() >= self._next_idle_check:
            self._check_idle()
        if detect_active_external_lock(self.guard.safety.external_lock_paths):
            raise ActionBlocked("检测到外部任务锁，已暂停操作。")
        if self.adapter.foreground_package() != ARKNIGHTS_PACKAGES[self.account.server]:
            if (self.recovery and self.recovery.settings.restart_crashed
                    and self.account.autopilot.auto_login and not self.pending):
                raise Interruption("foreground", "游戏已退出前台。")
            raise ActionBlocked("前台应用与绑定的游戏区服不一致。")
        self.guard.emergency_stop.check()

    def wait(self, seconds: float) -> None:
        if self.guard.emergency_stop.wait(seconds):
            self.guard.emergency_stop.check()

    def capture(self, *, medicine_dialog: bool = False, login: bool = False, battle_reader=None) -> Frame:
        waits = 0
        while True:
            frame = self._capture(medicine_dialog=medicine_dialog, login=login, battle_reader=battle_reader)
            if not self.recovery or not self.recovery.observe(self, frame, login):
                return frame
            waits += 1
            if waits > self.recovery.settings.stall_seconds:
                raise Interruption("stalled", "加载画面持续无进展。")
            self.wait(2)

    def _capture(self, *, medicine_dialog: bool, login: bool, battle_reader=None) -> Frame:
        while True:
            try:
                self.check()
                image = self.adapter.capture_screen()
                break
            except EmulatorError as exc:
                if self.recovery and self.recovery.settings.reconnect:
                    self.read_error(exc)
                if not self.read_retry or self.pending:
                    raise
                self.read_retry(self)
        if not Resolution(*image.size).is_standard_16_9() or image.size != tuple(
            self.account.emulator.expected_resolution
        ):
            raise ActionBlocked("设备分辨率与设置不一致或非横屏 16:9。")
        try:
            if battle_reader and (not self.pending or self.step != "module_training" or not self._identified):
                raise ActionBlocked("实战识别需要已核对身份并已提交的模组作战。")
            lines = (run_windows_ocr(image) if login else
                     read_game_screen(image, battle_reader or run_windows_ocr, expect_home=not self._identified))
            frame = Frame(image, lines)
        except EmulatorError as exc:
            raise ActionBlocked(str(exc)) from exc
        self.check()
        allow_medicine = (
            medicine_dialog and self.step == "expiring_medicine"
            and self.account.autopilot.daily.expiring_medicine
            and self._identified and self.authorize is not None and not self.pending
        )
        if any(
            x in frame.text
            for x in (
                *(() if allow_medicine else ("恢复理智", "补充理智")),
                "使用至纯源石",
                "购买源石",
                "支付密码",
                "充值中心",
                "重新登录",
                "切换账号",
                "账号已在",
                "登录失效",
                *(("断开连接",) if not self.recovery else ()),
            )
        ):
            raise ActionBlocked("出现理智补充、支付或账号异常提示，已停止。")
        self._last_frame = frame
        return frame

    def _validate_input(self, frame: Frame, x: int, y: int) -> None:
        if not self._identified or frame is not self._last_frame:
            raise ActionBlocked("未完成身份核验或画面已经失效。")
        w, h = frame.image.size
        if not (0 < x < w and 0 < y < h):
            raise ActionBlocked("目标坐标超出游戏画面。")
        if not self.pending:
            self._check_idle()
        self.check()
        # OCR can be slow. Recheck the target area against a fresh capture before input.
        try:
            fresh = self.adapter.capture_screen()
        except EmulatorError as exc:
            self.read_error(exc)
        if fresh.size != frame.image.size:
            raise ActionBlocked("操作前画面尺寸发生变化。")
        area = (max(0, x - w // 18), max(0, y - h // 22), min(w, x + w // 18), min(h, y + h // 22))
        delta = ImageChops.difference(
            fresh.crop(area).convert("L"), frame.image.crop(area).convert("L")
        )
        if ImageStat.Stat(delta).mean[0] > 16:
            raise ActionBlocked("操作目标在识别后已变化，已取消点击。")
        if self.pending or self.step in REWARD_TARGETS or self.step in daily_policy.DAILY:
            # A stable button alone does not identify the bill, reward tab or account.
            boxes = frame.numeric_regions.copy()
            for line in frame.lines:
                # A running recruitment countdown can tick during OCR. It is never a
                # submission target. Other fields, including 09 / 00, must be stable.
                if (self.step == "recruit" and "公开招募" in frame.text
                        and re.fullmatch(r"\d{1,2}:\d{2}:\d{2}", game_label(line["text"]))):
                    continue
                left, top = line["x"], line["y"]
                boxes.append((left, top, left + line["w"], top + line["h"]))
            for box in boxes:
                diff = ImageChops.difference(
                    fresh.crop(box).convert("L"), frame.image.crop(box).convert("L")
                )
                if sum(diff.histogram()[40:]) > diff.width * diff.height * 0.01:
                    raise ActionBlocked("提交前识别内容已变化，已取消点击，请核对。")
        self.check()
        # Device and foreground checks can block until after a timed grant ends.
        if self.growth_binding and self.authorize:
            self.authorize()
        self._last_frame = None

    def tap(self, frame: Frame, x: int, y: int, wait: float = 1.0) -> None:
        x, y = int(x), int(y)
        self._validate_input(frame, x, y)
        self.adapter.tap_px(x, y)
        self.wait(wait)

    def swipe(self, frame: Frame, x1: int, y1: int, x2: int, y2: int, wait: float = 1.0) -> None:
        if not (0 < x2 < frame.image.width and 0 < y2 < frame.image.height):
            raise ActionBlocked("滑动目标超出画面。")
        self._validate_input(frame, int(x1), int(y1))
        self.adapter.swipe_px(int(x1), int(y1), int(x2), int(y2))
        self.wait(wait)

    def home(self) -> Frame:
        """Require an unambiguous UID on first entry and after switching activities."""
        frame = self.capture()
        if not _is_home_screen(frame.text) and self._identified:
            if self.pending or any(x in frame.text for x in ("确认", "取消", "购买数量", "结算中")):
                raise ActionBlocked("存在未处理的确认或结算界面，不能自动返回。")
            on_stage_map = self._target in self.account.autopilot.event_stages and any(
                game_label(line["text"]) == self._target for line in frame.lines
            )
            if not on_stage_map and not any(
                x in frame.text
                for x in (
                    "采购中心",
                    "凭证交易所",
                    "作战开始",
                    "开始行动",
                    "代理指挥",
                    "保全作战",
                    "全权委托",
                    "活动说明",
                    "活动任务",
                    *(("任务列表", "蚀刻章", "蚀亥刂章") if self.step == "event_scan" else ()),
                    "关卡",
                    "终端",
                    *(("主题曲", "资源收集") if self.step in daily_policy.DAILY else ()),
                    "常规行动",
                    self.account.autopilot.event_name,
                    self.account.autopilot.activity_shop_name,
                )
                if x
            ):
                raise ActionBlocked("无法确定当前页面，请返回游戏首页后重新演练。")
            w, h = frame.image.size
            self.tap(frame, w * NAV_HOUSE_BTN[0], h * NAV_HOUSE_BTN[1], wait=1.3)
            menu = self.capture()
            homes = [ln for ln in menu.lines if "".join(ln["text"].split()) in ("首页", "主页")]
            if len(homes) != 1 or not any(
                word in menu.text for word in ("终端", "干员", "采购中心")
            ):
                raise ActionBlocked("未核实首页导航入口。")
            ln = homes[0]
            self.tap(menu, ln["x"] + ln["w"] // 2, ln["y"] + ln["h"] // 2, wait=2)
            frame = self.capture()
        if not matches_home_uid(frame.image, frame.lines, self.uid, run_windows_ocr):
            raise ActionBlocked("未在游戏首页核实绑定 UID，请检查账号并停留在首页。")
        self.check()
        self._identified = True
        return frame

    def observe_progress(self, values: dict, source: str) -> None:
        from core.services.game_progress import record_progress

        if not self._identified or self.pending:
            raise ActionBlocked("进度未绑定到已核对的首页账号。")
        self.check()
        record_progress(self.account, self.ledger.path.parent.parent, values, source)
        self.observations.update(values)

    def begin(self, target: str, facts: dict[str, Any]) -> None:
        """Durably reserve one irreversible action before the executor can submit it."""
        if not self._identified or not self.step or self.pending or self.remaining <= 0:
            raise ActionBlocked("本次提交未获授权、前次待核实或执行次数已用尽。")
        self._check_idle()
        self.check()
        try:
            serial = self.adapter.bound_serial()
        except EmulatorError as exc:
            self.read_error(exc)
        if serial != self.serial:
            raise ActionBlocked("提交前设备绑定发生变化。")
        if game_date() != self._day:
            raise ActionBlocked("游戏日已切换，请重新演练。")
        policy = self.account.autopilot
        start = None
        if self.rotation_event:
            schedule = policy.event_rotation
            start = event_rotation.beijing(schedule.starts_at)
            usage = self.ledger.event_usage(self.account)
            if self.step == "event_farm" and (
                target != schedule.farm_stage or usage["runs"] >= schedule.farm_runs
                or self.verified_count >= self.rotation_event["farm_runs"]
            ):
                raise ActionBlocked("活动刷材料超出关卡或每日授权。")
            if self.step == event_rotation.SHOP and (
                usage["sold_out"] or game_label(target) in usage["paid"]
                or facts.get("expires") != self.rotation_event["event_window"]["shop_end"]
                or type(facts.get("cost")) is not int
                or usage["spent"] + facts["cost"] > policy.max_event_spend
            ):
                raise ActionBlocked("活动商店期限、已购记录或今日额度不符。")
        if self.step in daily_policy.DAILY:
            self.guard.assert_can_apply(spends_currency=self.step in ("credit_shop", "material_craft")
                                        or (self.step in ("operator_training", "module_training", "growth_special")
                                            and bool(facts.get("cost"))))
            if not self.authorize or not self.daily_digest or facts.get("templates") != self.daily_digest:
                raise ActionBlocked("日常模板或执行授权不匹配。")
        elif self.step in REWARD_TARGETS:
            if (
                self.step.removeprefix("claim_") not in policy.reward_claims
                or not self.authorize
                or not reward_policy.authorized(policy, self.step, facts)
                or self.verified_count
                or target != REWARD_TARGETS[self.step]
                or not self.reward_digest
                or facts.get("templates") != self.reward_digest
                or facts.get("game_day") != self._day
                or facts.get("page") != target
                or facts.get("claimable") is not True
            ):
                raise ActionBlocked("本次领奖未获授权或页面核对不符。")
        elif self.step == "event_farm":
            if (not (self.farm_check or self.rotation_event) or not policy.allow_event_clear or policy.event_clear_mode == "off"
                    or target not in self.stages or target not in self.ledger.farmable(self.account, start)
                    or facts.get("method") != "auto_deploy" or facts.get("difficulty") != "normal"):
                raise ActionBlocked("补货目标未核实或超出本次授权。")
            if self.farm_check:
                self.farm_check(target)
        elif self.step == "event_clear":
            if (
                not policy.allow_event_clear
                or policy.event_clear_mode == "off"
                or target not in self.stages
                or target not in self.ledger.stages(self.account, choose_one=self.authorize is not None, start=start)
                or facts.get("difficulty") != "normal"
            ):
                raise ActionBlocked("关卡超出预览或已达到当日上限。")
        elif self.step == "sss_delegate":
            name = game_label(policy.sss_map)
            if (
                not policy.allow_sss
                or self.verified_count
                or target != name
                or facts.get("cards") != 2
            ):
                raise ActionBlocked("未允许再次使用代理卡。")
        elif self.step in ("activity_shop_redeem", "cert_redeem"):
            self.guard.assert_can_apply(spends_currency=True)
            if self.step == cert_policy.STEP and policy.cert_rotation:
                if not self.authorize or not self.cert_month or self.cert_month["period"] != self._day[:7]:
                    raise ActionBlocked("凭证兑换缺少本月演练授权。")
                facts = {**facts, "cert_period": self.cert_month["period"]}
            if (
                self.step == "activity_shop_redeem"
                and (not policy.allow_activity_shop or policy.activity_shop_mode == "off")
            ) or (self.step == "cert_redeem" and not policy.allow_cert_redeem):
                raise ActionBlocked("该账号未授权本次兑换。")
            currency, cost = facts.get("currency"), facts.get("cost")
            if self.step == cert_policy.STEP and currency == "green" and (
                not cert_policy.allowed_green(policy, target, facts.get("tier", 0))
                or policy.green_cert_quantity == "single" and facts.get("quantity") != 1
                or policy.green_cert_count_limit and self.spent.get("green_count", 0) >= policy.green_cert_count_limit
            ):
                raise SafetyViolationError("绿票层级、商品或兑换份数超出授权。")
            limits = {
                "event": policy.max_event_spend if self.step == "activity_shop_redeem" else 0,
                "green": policy.max_green_spend
                if self.step == "cert_redeem" and policy.green_cert_mode != "off"
                else 0,
                "yellow": 258
                if self.step == "cert_redeem" and policy.yellow_cert_mode == "pulls_258"
                else 0,
            }
            if (
                type(cost) is not int
                or cost <= 0
                or self.spent.get(currency, 0) + cost > limits.get(currency, 0)
            ):
                raise SafetyViolationError("货币类型或扣款额度超出本轮授权。")
            before = facts.get("before")
            reserve = {
                "green": policy.green_cert_reserve,
                "yellow": policy.yellow_cert_reserve,
            }.get(currency, 0)
            if type(before) is not int or before - cost < reserve:
                raise SafetyViolationError("无法核实余额或本次支出会突破保底。")
            self.spent[currency] += cost
            if currency == "green":
                self.spent["green_count"] = self.spent.get("green_count", 0) + 1
        else:
            raise ActionBlocked("未知动作，拒绝提交。")
        self.guard.emergency_stop.check()
        self._target, self._facts = target, facts.copy()
        if self.growth_grant is not None:
            facts = {**facts, "growth": self.growth_grant}
            self._facts = facts.copy()
        self.growth_receipt = None
        self._claim = self.ledger.claim(self.account, self.step, target, facts)
        self.budget.remaining -= 1
        self.guard.record_audit(
            self.step,
            mode="apply",
            outcome="pending",
            detail={
                "id": self._claim,
                "account_id": self.account.id,
                "target": target,
                "facts": facts,
            },
        )
        self.guard.emergency_stop.check()
        if self.step in ("event_clear", "module_training") and facts.get("method") in ("copilot", "preset"):
            if self._last_frame is None:
                raise ActionBlocked("缺少作业启动前的关卡画面。")
            self._validate_input(
                self._last_frame,
                self._last_frame.image.width // 2,
                self._last_frame.image.height // 2,
            )

    def verified(self, evidence: dict[str, Any]) -> None:
        if not self._claim or not evidence:
            raise ActionBlocked("缺少本次提交记录或结果凭据。")
        facts = self._facts
        if self.step in daily_policy.DAILY:
            ok = (game_date() == self._day == facts["game_day"]
                  and daily_policy.settled(self.step, self._target, facts, evidence))
        elif self.step in REWARD_TARGETS:
            ok = (
                evidence.get("page") == self._target == REWARD_TARGETS[self.step]
                and evidence.get("reward_popup") is True
                and evidence.get("cleared") is True
                and evidence.get("home_uid") == self.uid
                and evidence.get("game_day") == facts["game_day"] == game_date()
                and reward_policy.settled(self.step, facts, evidence)
            )
        elif self.step in ("event_clear", "event_farm"):
            ok = (
                evidence.get("stage") == self._target
                and evidence.get("stars") == 3
                and evidence.get("difficulty") == "normal"
            )
        elif self.step == "sss_delegate":
            ok = (
                evidence.get("map") == self._target
                and evidence.get("cards") == 2
                and all(
                    type(evidence.get(k)) is int and facts[k] <= evidence[k] <= cap
                    for k, cap in (("strip", 60), ("device", 24))
                )
                and any(evidence[k] > facts[k] for k in ("strip", "device"))
            )
        else:
            ok = (
                evidence.get("item") == self._target
                and all(
                    evidence.get(k) == facts[k]
                    for k in ("currency", "before", "cost", "quantity", "tier")
                )
                and evidence.get("after") == facts["before"] - facts["cost"]
            )
        if not ok:
            raise ActionBlocked("回读凭据与本次提交不符，请人工核对。")
        self.check()
        if self.cert_month and game_date() != self._day:
            raise ActionBlocked("凭证结算跨游戏日，须核实本次扣款。")
        self.ledger.close(self._claim, "verified", evidence)
        token, self._claim = self._claim, None
        if self.account.autopilot.daily.growth_penguin and (
            self.step == "material_farm" or self.step == "growth_special" and facts.get("action") == "farm"
        ):
            self.growth_receipt = token
        self.verified_count += 1
        if self.step == "module_training" and facts.get("kind") == "mission":
            self.module_failure = bool(evidence.get("failure"))
        self.guard.record_audit(
            self.step,
            mode="apply",
            outcome="verified",
            detail={
                "id": token,
                "account_id": self.account.id,
                "evidence": evidence,
            },
        )
