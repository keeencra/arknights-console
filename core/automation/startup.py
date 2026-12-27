"""Narrow pre-UID admission for explicitly authorised daily rotations."""

from __future__ import annotations

from collections.abc import Callable

from PIL import ImageChops, ImageStat

from core.adapters.emulator import ARKNIGHTS_PACKAGES, EmulatorError
from core.automation.ledger import game_label
from core.automation.navigator import _is_home_screen, _labelled_ids
from core.automation.session import ActionBlocked, Frame, Interruption, LiveSession
from core.config import RotationConfig


class Unavailable(ActionBlocked):
    """The account could not be reached before starting any daily action."""


def login_step(frame: Frame, uid: str, *, dismiss_signin: bool = False):
    text = game_label(frame.text)
    if any(
        t in text
        for t in (
            "验证码",
            "安全验证",
            "身份验证",
            "手机号",
            "密码",
            "扫码",
            "实名认证",
            "用户协议",
            "隐私政策",
            "切换账号",
            "切换账户",
            "更换账号",
            "重新登录",
            "异地登录",
            "登录失效",
            "已在其他",
            "确认更新",
            "立即更新",
            "下载资源",
            "是否",
            "付费",
            "补签",
            "补领",
            "支付",
            "购买",
            "充值",
            "兑换",
            "恢复理智",
            "理智不足",
            "领取奖励",
            "连接中断",
            "断开连接",
            "重新连接",
            "重试",
        )
    ):
        raise ActionBlocked("遇到验证、换号、支付或异常提示，请手动检查登录状态。")
    w, h = frame.image.size
    ids = _labelled_ids(frame.lines, w)
    if ids and ids != [uid]:
        raise ActionBlocked("登录画面 UID 不符或不唯一。")
    notice = any(k in text for k in ("游戏公告", "系统公告", "活动公告", "签到公告"))
    # A calendar covering the lobby may only be dismissed. Re-open it after
    # verifying the home UID, in a separately journaled claim_signin action.
    calendar = (
        dismiss_signin and not notice
        and any(game_label(line["text"]) in ("每日签到", "签到日历", "月度签到", "签到奖励")
                and line["y"] < h * 0.22 for line in frame.lines)
        and any(t in text for t in ("今日奖励", "今日可签到", "今日已签到", "今日未签到"))
    )
    if not notice and not calendar and _is_home_screen(text):
        return "home", None
    choices = []
    for line in frame.lines:
        t = game_label(line["text"])
        x, y = line["x"] + line["w"] // 2, line["y"] + line["h"] // 2
        if (
            (notice or calendar)
            and t in ("关闭公告", "关闭", "×", "X", "✕")
            and 0.72 * w <= x < w
            and 0 < y < 0.3 * h
        ):
            choices.append(("calendar" if calendar else "notice", (x, y)))
        elif (
            not notice and not calendar
            and 0.15 * w < x < 0.85 * w
            and 0.35 * h < y < 0.96 * h
            and (
                t == "开始唤醒"
                or t in ("START", "开始游戏")
                and "明日方舟" in text
                or t in ("登录", "确认登录", "立即登录")
                and ("自动登录" in text or "上次登录" in text)
            )
        ):
            choices.append(("login" if "登录" in t else "title", (x, y)))
    if len(choices) > 1:
        raise ActionBlocked("登录入口不唯一，未点击。")
    if choices:
        return choices[0]
    if not text or any(
        t in text
        for t in (
            "正在加载",
            "正在校验",
            "神经连接",
            "正在登录",
            "正在获取更新",
            "正在连接",
            "LOADING",
        )
    ):
        return "wait", None
    raise ActionBlocked("未确认登录入口或游戏首页，不自动处理未知弹窗。")


class Startup:
    def __init__(self, settings: RotationConfig, valid: Callable[[], None],
                 on_retry: Callable[[int], None] | None = None):
        self.settings = settings
        self.valid = valid
        self.launched = False
        self.opened = False
        self.seen_game = False
        self.clicked = set()
        self.retries = 0
        self.on_retry = on_retry

    def check(self, s: LiveSession):
        self.valid()
        s._check_idle()
        if s.ledger.pending():
            raise ActionBlocked("存在待核实提交，不启动游戏。")

    def retry(self, s: LiveSession):
        self.check(s)
        if self.retries >= self.settings.retry_limit:
            raise Unavailable("设备连接或读取超时，本号重试额度已用尽。")
        self.retries += 1
        delay = self.settings.retry_delay_seconds * self.retries
        if self.on_retry:
            self.on_retry(delay)
        s.log(
            f"[{s.account.name}] 设备暂不可用，{delay} 秒后重试 {self.retries}/{self.settings.retry_limit}。"
        )
        s.wait(delay)
        self.check(s)

    def prepare(self, s: LiveSession):
        s.authorize = self.valid
        while True:
            try:
                self.check(s)
                self.connect(s)
                self.enter(s)
                s.home()
                s.log(f"[{s.account.name}] 已核对设备、区服与首页 UID。")
                return
            except EmulatorError:
                self.retry(s)

    def connect(self, s: LiveSession):
        a = s.adapter
        p = s.account.autopilot
        if (p.auto_login or self.settings.reconnect) and not a.connect_bound():
            if p.auto_login and p.launch_instance and not self.launched and not self.seen_game:
                self.check(s)
                self.launched = True
                ok, _ = a.launch_instance()
                if not ok:
                    raise ActionBlocked("启动指定模拟器失败，请核对安装目录和实例编号。")
                s.log(f"[{s.account.name}] 等待指定模拟器启动。")
                for _ in range(15):
                    s.wait(4)
                    self.check(s)
                    if a.connect_bound():
                        break
                else:
                    raise EmulatorError("模拟器启动超时。")
            else:
                raise EmulatorError("设备尚未连接。")
        if a.bound_serial() != s.serial:
            raise ActionBlocked("设备序列号与本次轮换不符。")
        pkg = ARKNIGHTS_PACKAGES[s.account.server]
        foreground = a.foreground_package()
        if foreground == pkg:
            self.seen_game = True
            return
        if not p.auto_login:
            raise ActionBlocked("本号未授权登录，请停留在对应游戏首页。")
        if not foreground:
            raise EmulatorError("前台未就绪。")
        if not a.on_launcher(foreground):
            raise ActionBlocked("前台是其他应用，不抢占设备。")
        if self.seen_game:
            raise Interruption("foreground", "登录期间游戏退出前台。")
        self.launch_from_desktop(s, foreground)

    def launch_from_desktop(self, s: LiveSession, foreground: str):
        a = s.adapter
        pkg = ARKNIGHTS_PACKAGES[s.account.server]
        if not self.opened:
            self.check(s)
            if a.bound_serial() != s.serial or a.foreground_package() != foreground:
                raise ActionBlocked("启动前设备或前台已变化。")
            self.opened = True
            a.launch_bound_game(s.account.server)
            s.log(f"[{s.account.name}] 已请求启动绑定区服，等待游戏前台。")
        for _ in range(12):
            s.wait(2)
            self.check(s)
            if a.bound_serial() != s.serial:
                raise ActionBlocked("启动中设备绑定已变化。")
            current = a.foreground_package()
            if current == pkg:
                self.seen_game = True
                return
            if current and current != foreground:
                raise ActionBlocked("启动期间前台切换至其他应用。")
        raise EmulatorError("启动超时。")

    def enter(self, s: LiveSession):
        if not s.account.autopilot.auto_login:
            return
        dismiss = "signin" in s.account.autopilot.reward_claims
        for _ in range(30):
            frame = s.capture(login=True)
            kind, point = login_step(frame, s.uid, dismiss_signin=dismiss)
            if kind == "home":
                return
            if not point or kind in self.clicked:
                s.wait(3)
                continue
            self.check(s)
            fresh = s.capture(login=True)
            if login_step(fresh, s.uid, dismiss_signin=dismiss) != (kind, point) or fresh.lines != frame.lines:
                raise ActionBlocked("登录画面发生变化，未点击。")
            x, y = point
            box = (x - 55, y - 22, x + 55, y + 22)
            delta = ImageChops.difference(
                frame.image.crop(box).convert("L"), fresh.image.crop(box).convert("L")
            )
            if ImageStat.Stat(delta).mean[0] > 12:
                raise ActionBlocked("登录按钮已变化。")
            self.check(s)
            s.check()
            self.clicked.add(kind)
            try:
                s.adapter.tap_px(x, y)
            except EmulatorError as exc:
                raise ActionBlocked("登录操作结果未知，不重复点击。") from exc
            s.wait(3)
        raise EmulatorError("等待首页超时。")
