"""Bounded recovery for confirmed daily rotations only. Never repeat a submitted action."""

from __future__ import annotations

import time

from PIL import ImageChops, ImageStat

from core.adapters.emulator import ARKNIGHTS_PACKAGES, EmulatorError
from core.automation import base_policy, cert_policy, daily_policy, event_rotation
from core.automation.ledger import REWARD_TARGETS, game_label
from core.automation.session import ActionBlocked, Frame, Interruption, LiveSession
from core.automation.startup import Startup
from core.planners.monthly_card import game_date

NETWORK = (
    "网络连接中断",
    "网络连接失败",
    "连接已断开",
    "网络异常",
    "网络连接异常",
    "连接服务器失败",
    "与服务器的连接已断开",
    "网络已断开",
    "网络连接已断开",
    "断开连接",
    "连接中断",
    "连接失败",
)
BUTTONS = {"重新连接", "重连", "重试"}
LOADING = ("正在加载", "正在连接", "正在登录", "神经连接", "正在校验", "LOADING")


def reconnect_button(frame: Frame):
    """Reject mixed dialogs, general OK buttons, and ambiguous retry targets."""
    w, h = frame.image.size
    hits = []
    titles = 0
    for line in frame.lines:
        text = game_label(line["text"]).strip("。.!！")
        x, y = line["x"] + line["w"] // 2, line["y"] + line["h"] // 2
        if text in NETWORK:
            titles += 1
        elif text in BUTTONS and 0.2 * w < x < 0.92 * w and 0.45 * h < y < 0.94 * h:
            hits.append((x, y))
        elif text not in ("", "取消", "提示", "网络提示"):
            raise ActionBlocked("断线弹窗内容不明确，未点击。")
    if not titles or len(hits) != 1:
        raise ActionBlocked("无法唯一确认网络重连按钮。")
    return hits[0]


class Watch:
    """Require both stable text and a stationary screen across several actual reads."""

    def __init__(self, seconds: int):
        self.seconds = seconds
        self.reset()

    def reset(self):
        self.image = None
        self.text = ""
        self.samples = 0
        self.loading_since = None

    def check(self, frame: Frame, *, loading=False):
        now = time.monotonic()
        tiny = frame.image.convert("L").resize((64, 36))
        if (
            self.image is None
            or frame.text != self.text
            or ImageStat.Stat(ImageChops.difference(tiny, self.image)).mean[0] > 1.5
        ):
            self.image = tiny
            self.text = frame.text
            self.since = now
            self.samples = 0
        self.samples += 1
        if loading:
            if self.loading_since is None:
                self.loading_since = now
        else:
            self.loading_since = None
        if (
            self.samples >= 3
            and now - self.since >= self.seconds
            or self.loading_since is not None
            and now - self.loading_since >= 2 * self.seconds
        ):
            raise Interruption("stalled", "画面持续无进展，疑似卡死。")


class Recovery(Startup):
    def __init__(self, settings, valid, on_retry, on_event):
        super().__init__(settings, valid, on_retry)
        self.watch = Watch(settings.stall_seconds)
        self.on_event = on_event
        self.restarted = False
        self.confirming = False

    def event(self, s, kind, text):
        self.on_event(kind)
        s.log(f"[{s.account.name}] {text}")

    def observe(self, s: LiveSession, frame: Frame, login=False):
        text = game_label(frame.text)
        if any(t in text for t in (*NETWORK, "重新连接", "重连", "重试")):
            if (
                not self.settings.reconnect
                or s.pending
                or not (s._identified or s.account.autopilot.auto_login or self.confirming)
            ):
                raise ActionBlocked("检测到连接异常，未授权重连或操作待核实。")
            reconnect_button(frame)
            if not self.confirming:
                raise Interruption("network", "检测到网络断线弹窗。")
            return False
        loading = text.rstrip(".…0123456789%") in LOADING
        if not text and s.step not in base_policy.BASE:
            # A black/white loading frame has no labels. Unknown populated pages still fail closed.
            low, high = frame.image.convert("L").resize((64, 36)).getextrema()
            loading = high < 10 or low > 245
        self.watch.check(frame, loading=loading)
        return loading and not login

    def prepare(self, s):
        s.recovery = self
        try:
            super().prepare(s)
        except Interruption as exc:
            self.restore(s, exc)
        self.watch.reset()

    def guard_recovery(self, s):
        self.check(s)
        if (
            s.pending
            or s.step in ("base_collect", "base_shift")
            and s.base_period != base_policy.period()
        ):
            raise ActionBlocked("提交待核实或基建班次已变化，禁止恢复。")

    def desktop(self, s):
        a = s.adapter
        if a.bound_serial() != s.serial:
            raise ActionBlocked("恢复时设备绑定发生变化。")
        current = a.foreground_package()
        if not current or not a.on_launcher(current) or not a.game_absent(s.account.server):
            raise ActionBlocked("无法确认游戏已退出且设备在桌面，不抢占前台。")
        return current

    def restart(self, s):
        if (
            self.restarted
            or not self.settings.restart_crashed
            or not s.account.autopilot.auto_login
        ):
            raise ActionBlocked("未授权闪退重启或已达到本号重启上限。")
        launcher = self.desktop(s)
        self.event(s, "crash", "游戏已退出，等待复核桌面与游戏进程。")
        self.retry(s)
        self.guard_recovery(s)
        if self.desktop(s) != launcher:
            raise ActionBlocked("恢复前桌面已变化。")
        self.restarted = True
        self.opened = False
        self.clicked.clear()
        self.launch_from_desktop(s, launcher)

    def reconnect(self, s):
        self.confirming = True
        try:
            first = s.capture(login=True)
            point = reconnect_button(first)
            x, y = point
            box = (x - 55, y - 22, x + 55, y + 22)
            s.wait(0.6)
            fresh = s.capture(login=True)
            if (
                reconnect_button(fresh) != point
                or first.lines != fresh.lines
                or ImageStat.Stat(
                    ImageChops.difference(
                        first.image.crop(box).convert("L"), fresh.image.crop(box).convert("L")
                    )
                ).mean[0]
                > 10
                or ImageStat.Stat(
                    ImageChops.difference(first.image.convert("L"), fresh.image.convert("L"))
                ).mean[0]
                > 2
            ):
                raise ActionBlocked("断线弹窗已变化，未重连。")
            self.guard_recovery(s)
            s.check()
            try:
                s.adapter.tap_px(*point)
            except EmulatorError as exc:
                raise ActionBlocked("重连操作结果未知，不重复点击。") from exc
            s.wait(3)
        finally:
            self.confirming = False

    def restore(self, s, exc):
        if exc.kind == "stalled":
            self.event(s, "stalled", "检测到长时间无进展，暂停操作，不强制结束游戏。")
        self.guard_recovery(s)
        if exc.kind == "stalled" and not self.settings.reconnect:
            raise ActionBlocked(str(exc)) from exc
        s._identified = False
        s._last_frame = None
        self.watch.reset()
        try:
            if exc.kind == "foreground":
                self.restart(s)
            else:
                if not self.settings.reconnect:
                    raise ActionBlocked(str(exc))
                if exc.kind != "stalled":
                    self.event(s, exc.kind, "连接中断，准备重新核对绑定设备与账号。")
                self.retry(s)
                self.guard_recovery(s)
                if exc.kind == "transport":
                    while not s.adapter.connect_bound():
                        self.retry(s)
                        self.guard_recovery(s)
                if s.adapter.bound_serial() != s.serial:
                    raise ActionBlocked("重连后设备序列号不匹配。")
                if s.adapter.foreground_package() != ARKNIGHTS_PACKAGES[s.account.server]:
                    self.restart(s)
                elif exc.kind == "network":
                    self.reconnect(s)
            self.guard_recovery(s)
            self.enter(s)
            s.home()
            self.guard_recovery(s)
        except (Interruption, EmulatorError) as again:
            raise ActionBlocked("恢复后未能稳定核实游戏首页，已停止本轮操作。") from again
        self.watch.reset()
        self.event(s, "restored", "已重新核实设备、区服与首页 UID，按回执继续。")

    def execute(self, s, executor):
        self.watch.reset()
        while True:
            try:
                message = executor(s)
                if (s.step in event_rotation.STEPS or s.step == cert_policy.STEP) and not s.pending:
                    # A later timed launch must be able to re-identify this account.
                    s.home()
                return message
            except Interruption as exc:
                self.restore(s, exc)
                # Discard the executor's stale navigation stack. Daily executors read the
                # original claim journal before selecting further targets.
                day = game_date()
                if s.step in REWARD_TARGETS:
                    done = s.step in s.ledger.reward_receipts(s.account, day)
                elif s.step in event_rotation.STEPS or s.step == cert_policy.STEP:
                    # Event and certificate executors intersect frozen targets with fresh receipts.
                    done = False
                else:
                    usage = s.ledger.daily_usage(s.account, day)
                    done = not daily_policy.targets(s.account.autopilot.daily, s.step, usage)
                if done or not s.remaining:
                    return "恢复后核对回执，本项已完成或达到额度，未重复提交。"
