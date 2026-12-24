"""One bound foreground game session. No emulator launch, login, or device fallback."""

from __future__ import annotations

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
from core.automation.ledger import Ledger, game_label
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
    ):
        self.account = account
        self.guard = guard
        self.log = log
        self.ledger = ledger
        self.budget = budget
        self.serial = account.emulator.adb_endpoint or ""
        self.uid = account.autopilot.expected_uid
        self._identified = False
        self.authorize: Callable[[], None] | None = None
        self.observations: dict[str, Any] = {}
        self.first_only = False
        self.farm_check: Callable[[str], None] | None = None
        self._next_idle_check = 0.0
        self._last_frame: Frame | None = None
        self._claim: str | None = None
        self._facts: dict[str, Any] = {}
        self._target = ""
        self._day = game_date()
        self.step = ""
        self.stages: list[str] = []
        self.jobs: dict[str, bytes] = {}
        self.shop_cleared = False
        self.verified_count = 0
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
            raise ActionBlocked("该目录的 MAA 正在运行，不接管已有实例。")
        self._next_idle_check = time.monotonic() + 4

    def check(self) -> None:
        self.guard.assert_can_apply()
        if self.authorize:
            self.authorize()
            if self.adapter.bound_serial() != self.serial:
                raise ActionBlocked("托管期间设备绑定发生变化。")
        if self.account.maa_dir and time.monotonic() >= self._next_idle_check:
            self._check_idle()
        if detect_active_external_lock(self.guard.safety.external_lock_paths):
            raise ActionBlocked("检测到外部任务锁，已暂停操作。")
        if self.adapter.foreground_package() != ARKNIGHTS_PACKAGES[self.account.server]:
            raise ActionBlocked("前台应用与绑定的游戏区服不一致。")
        self.guard.emergency_stop.check()

    def wait(self, seconds: float) -> None:
        if self.guard.emergency_stop.wait(seconds):
            self.guard.emergency_stop.check()

    def capture(self) -> Frame:
        self.check()
        image = self.adapter.capture_screen()
        if not Resolution(*image.size).is_standard_16_9() or image.size != tuple(
            self.account.emulator.expected_resolution
        ):
            raise ActionBlocked("设备分辨率与设置不一致或非横屏 16:9。")
        try:
            lines = read_game_screen(image, run_windows_ocr, expect_home=not self._identified)
            frame = Frame(image, lines)
        except EmulatorError as exc:
            raise ActionBlocked(str(exc)) from exc
        self.check()
        if any(
            x in frame.text
            for x in (
                "恢复理智",
                "补充理智",
                "使用至纯源石",
                "购买源石",
                "支付密码",
                "充值中心",
                "重新登录",
                "切换账号",
                "账号已在",
                "登录失效",
                "断开连接",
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
        fresh = self.adapter.capture_screen()
        if fresh.size != frame.image.size:
            raise ActionBlocked("操作前画面尺寸发生变化。")
        area = (max(0, x - w // 18), max(0, y - h // 22), min(w, x + w // 18), min(h, y + h // 22))
        delta = ImageChops.difference(
            fresh.crop(area).convert("L"), frame.image.crop(area).convert("L")
        )
        if ImageStat.Stat(delta).mean[0] > 16:
            raise ActionBlocked("操作目标在识别后已变化，已取消点击。")
        if self.pending:
            # An unchanged confirm button alone does not prove that the bill is the same.
            boxes = frame.numeric_regions.copy()
            for line in frame.lines:
                left, top = line["x"], line["y"]
                boxes.append((left, top, left + line["w"], top + line["h"]))
            for box in boxes:
                diff = ImageChops.difference(
                    fresh.crop(box).convert("L"), frame.image.crop(box).convert("L")
                )
                if sum(diff.histogram()[40:]) > diff.width * diff.height * 0.01:
                    raise ActionBlocked("提交前识别内容已变化，已取消点击，请核对。")
        self.check()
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
        if self.adapter.bound_serial() != self.serial:
            raise ActionBlocked("提交前设备绑定发生变化。")
        if game_date() != self._day:
            raise ActionBlocked("游戏日已切换，请重新演练。")
        policy = self.account.autopilot
        if self.step == "event_farm":
            if (not self.farm_check or not policy.allow_event_clear or policy.event_clear_mode == "off"
                    or target not in self.stages or target not in self.ledger.farmable(self.account)
                    or facts.get("method") != "auto_deploy" or facts.get("difficulty") != "normal"):
                raise ActionBlocked("补货目标未核实或超出本次授权。")
            self.farm_check(target)
        elif self.step == "event_clear":
            if (
                not policy.allow_event_clear
                or policy.event_clear_mode == "off"
                or target not in self.stages
                or target not in self.ledger.stages(self.account, choose_one=self.authorize is not None)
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
            if (
                self.step == "activity_shop_redeem"
                and (not policy.allow_activity_shop or policy.activity_shop_mode == "off")
            ) or (self.step == "cert_redeem" and not policy.allow_cert_redeem):
                raise ActionBlocked("该账号未授权本次兑换。")
            currency, cost = facts.get("currency"), facts.get("cost")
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
        else:
            raise ActionBlocked("未知动作，拒绝提交。")
        self.guard.emergency_stop.check()
        self._target, self._facts = target, facts.copy()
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
        if self.step == "event_clear" and facts.get("method") == "copilot":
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
        if self.step in ("event_clear", "event_farm"):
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
        self.ledger.close(self._claim, "verified", evidence)
        token, self._claim = self._claim, None
        self.verified_count += 1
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
