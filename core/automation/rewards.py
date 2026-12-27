"""One confirmed reward page at a time, using local MAA templates without starting MAA."""

from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path

from PIL import Image, ImageStat

from core.automation.ledger import REWARD_TARGETS, game_label
from core.automation.session import ActionBlocked, Frame, LiveSession, event_labels
from core.config import AutopilotAccountPolicy
from core.planners.monthly_card import game_date

# Search rectangles on MAA's 1280 x 720 reference grid. Never tap a fallback
# coordinate when a control cannot be identified.
_REGIONS = {
    "Return": (0, 0, 180, 80),
    "DailyTask": (400, 0, 1280, 100),
    "WeeklyTask": (400, 0, 1280, 100),
    "ReceiveAward": (950, 50, 1280, 200),
    "Mail": (120, 0, 270, 135),
    "MailWithoutAward": (120, 0, 270, 135),
    "ReceiveMail": (980, 580, 1280, 720),
}
_POPUPS = {"获得物资", "获得物品", "获得道具", "物资获得", "获得奖励"}
_TABS = {"claim_daily": "DailyTask", "claim_weekly": "WeeklyTask"}
_SIGN_ENTRIES = {"每日签到", "签到", "签到日历", "月度签到"}
_SIGN_BUTTONS = {"签到", "今日签到", "立即签到", "领取今日奖励", "点击签到"}
_MISSION_TITLES = {"活动任务", "任务列表"}
_CLAIM_ALL = {"一键领取", "全部领取", "领取全部"}
_MISSION = re.compile(
    r"(?:以?3星(?:评价)?|三星|挑战模式下?)?通关(?:关卡)?"
    r"(?P<stage>[A-Z][A-Z0-9]{0,7}-(?:(?:EX|S)-)?[0-9]{1,3})(?:突袭模式)?"
    r"|累计通关(?:活动关卡|活动普通关卡|关卡)?[1-9]\d{0,3}次"
)


def load_templates(maa_dir: str | None, step: str) -> tuple[str, dict[str, Image.Image]]:
    if step in ("claim_signin", "claim_event"):
        return template_files(maa_dir, [], _REGIONS)
    paths = (
        ["Award/Mail/Mail", "Award/Mail/MailWithoutAward", "Award/Mail/ReceiveMail"]
        if step == "claim_mail"
        else ["Award/DailyTask", "Award/WeeklyTask", "Award/ReceiveAward"]
    )
    return template_files(maa_dir, paths, _REGIONS)


def template_files(maa_dir: str | None, paths: list[str], regions: dict) -> tuple[str, dict[str, Image.Image]]:
    if not maa_dir:
        raise ValueError("需要本号独立 MAA 目录中的识别模板。")
    try:
        import cv2  # noqa: F401
    except (ImportError, OSError) as exc:
        raise ValueError("缺少本地识别组件，请安装项目的 rewards 依赖。") from exc
    templates = {}
    digest = hashlib.sha256()
    for path in ["ReturnButton/Return", *paths]:
        name = path.split("/")[-1]
        x, y, right, bottom = regions[name]
        try:
            with (Path(maa_dir) / "resource/template" / f"{path}.png").open("rb") as file:
                raw = file.read(512 * 1024 + 1)
            with Image.open(io.BytesIO(raw), formats=["PNG"]) as source:
                if (
                    len(raw) > 512 * 1024
                    or not 16 <= source.width <= right - x
                    or not 12 <= source.height <= bottom - y
                ):
                    raise ValueError
                template = source.convert("L")
                if ImageStat.Stat(template).stddev[0] < 10:
                    raise ValueError
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            raise ValueError(f"本号 MAA 模板缺失或不兼容，请检查 {name}.png。") from exc
        digest.update(hashlib.sha256(raw).digest())
        templates[name] = template
    return digest.hexdigest(), templates


class TemplateScreen:
    regions = _REGIONS

    def __init__(self, frame: Frame, templates: dict[str, Image.Image]):
        self.frame = frame
        self.templates = templates
        self.rgb = frame.image.convert("RGB").resize((1280, 720))
        self.gray = self.rgb.convert("L")
        self.scale = frame.image.width / 1280

    def label(self, names: set[str], region: tuple[int, int, int, int]) -> tuple[int, int]:
        left, top, right, bottom = region
        hits = []
        for line in self.frame.lines:
            if game_label(line["text"]) not in names:
                continue
            x, y = line["x"] + line["w"] // 2, line["y"] + line["h"] // 2
            if left <= x / self.scale <= right and top <= y / self.scale <= bottom:
                hits.append((x, y))
        if len(hits) != 1:
            title = "奖励弹窗" if names == _POPUPS else min(names)
            raise ActionBlocked(f"无法唯一确认「{title}」的位置。")
        return hits[0]

    def match(
        self, name: str, *, inverted: bool = False, region: tuple[int, int, int, int] | None = None
    ) -> tuple[float, tuple[int, int, int, int]]:
        import cv2
        import numpy as np

        region = region or self.regions[name]
        template = self.templates[name]
        if template.width > region[2] - region[0] or template.height > region[3] - region[1]:
            raise ActionBlocked("模板与待识别区域不兼容。")
        scores = cv2.matchTemplate(
            np.asarray(self.gray.crop(region)), np.asarray(template), cv2.TM_CCOEFF_NORMED
        )
        if inverted:
            scores = -scores
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        w, h = template.size
        # Peaks a few pixels apart belong to the same label.
        scores[max(0, y - h // 2) : y + h // 2 + 1, max(0, x - w // 2) : x + w // 2 + 1] = -1
        if scores.max() >= 0.84:
            raise ActionBlocked(f"画面出现多个 {name} 匹配位置。")
        x, y = x + region[0], y + region[1]
        box = (x, y, x + w, y + h)
        return score, box

    def point(self, box: tuple[int, int, int, int]) -> tuple[int, int]:
        left, top, right, bottom = (round(v * self.scale) for v in box)
        # Include non-text markers in LiveSession's final pixel check before input.
        self.frame.numeric_regions.append((left, top, right, bottom))
        return (left + right) // 2, (top + bottom) // 2

    def back(self) -> tuple[int, int]:
        score, box = self.match("Return")
        if score < 0.83:
            raise ActionBlocked("未能确认返回按钮。")
        return self.point(box)


class Screen(TemplateScreen):
    def __init__(self, frame: Frame, templates: dict[str, Image.Image]):
        if any(
            word in frame.text
            for word in (
                "确认", "取消", "支付", "是否", "网络异常", "连接中断", "返回标题", "重新连接",
                "购买数量", "兑换数量", "使用道具", "选择物品", "物品已满",
                "自选奖励", "补签", "补领", "付费领取", "消耗源石", "领取失败", "活动已结束",
                "确认领取", "奖励已过期", "结算中", "需要购买",
            )
        ):
            raise ActionBlocked("发现确认框、网络异常或其他交互提示，停止领奖。")
        super().__init__(frame, templates)

    @property
    def labels(self) -> list[str]:
        return [game_label(line["text"]) for line in self.frame.lines]

    def free_page(self) -> None:
        if any(word in self.frame.text for word in (
            "支付", "消耗", "购买", "充值", "花费", "付费", "兑换", "抽取", "售价", "￥", "¥",
        )) or _POPUPS.intersection(self.labels):
            raise ActionBlocked("奖励页含消费操作或未处理弹窗，未继续。")

    def mail_status(self, *, after: bool) -> None:
        labels = [
            game_label(line["text"]) for line in self.frame.lines
            if (line["y"] + line["h"] / 2) / self.scale <= 188
            or (line["y"] + line["h"] / 2) / self.scale >= 580
        ]
        banner = " ".join(labels)
        empty = any(t in banner for t in ("暂无邮件", "所有邮件已收取", "无可收取邮件", "已收取所有邮件"))
        if not empty and not any(t in banner for t in ("邮件夹", "未读邮件", "删除已读邮件")):
            raise ActionBlocked("未核实邮件页标题或状态。")
        counts = {
            int(n) for n in re.findall(r"(?:待收取|待领取|可收取)(?:邮件|附件)?\s*[:(]?\s*(\d+)", banner)
        }
        empty = empty or bool(re.search(r"邮件夹\s*[:(]?\s*0/\d+", banner))
        if len(counts) > 1 or (after and any(counts)) or (not after and (empty or 0 in counts)):
            raise ActionBlocked("邮件待收取数量与领取状态不一致。")

    def signin(self) -> tuple[int, int] | None:
        self.free_page()
        self.label(_SIGN_ENTRIES | {"签到奖励"}, (180, 0, 1100, 156))
        signed = {"今日已签到", "今日签到已完成", "今日奖励已领取", "今日已领取"}
        done = bool(signed.intersection(self.labels))
        buttons = [
            line for line in self.frame.lines
            if game_label(line["text"]) in _SIGN_BUTTONS
            and (line["y"] + line["h"] / 2) / self.scale > 156
        ]
        if done and not buttons:
            return None
        if done or len(buttons) != 1 or not {
            "今日", "今日可签到", "今日未签到", "今日奖励", "今日签到", "领取今日奖励"
        }.intersection(self.labels):
            raise ActionBlocked("无法唯一确认今天可签到的免费奖励。")
        return self.label(_SIGN_BUTTONS, (110, 157, 1210, 704))

    def calendar_exit(self) -> tuple[int, int]:
        close = {"关闭", "×", "X", "✕"}
        if close.intersection(self.labels):
            return self.label(close, (940, 0, 1280, 185))
        return self.back()

    def missions(self, policy: AutopilotAccountPolicy) -> tuple[tuple[int, int] | None, list[str], list[str]]:
        """Bind a bulk claim to full progress on identifiable rows and read their stamps back."""
        self.free_page()
        self.label(_MISSION_TITLES, (260, 0, 990, 112))
        labels = self.labels
        claims = [s for s in labels if s in _CLAIM_ALL or s in ("领取", "可领取", "领取奖励")]
        if claims and (len(claims) != 1 or claims[0] not in _CLAIM_ALL):
            raise ActionBlocked("活动任务的领取按钮不唯一或不是一键领取。")
        button = self.label(_CLAIM_ALL, (840, 64, 1270, 252)) if claims else None
        tasks, marks, stages = [], [], set()
        for line, label in zip(self.frame.lines, labels, strict=True):
            x = (line["x"] + line["w"] / 2) / self.scale
            y = (line["y"] + line["h"] / 2) / self.scale
            if not 115 <= y <= 704:
                continue
            if 175 <= x <= 806 and (match := _MISSION.fullmatch(label)):
                tasks.append((label, y))
                if match["stage"]:
                    stages.add(match["stage"])
            elif 765 <= x <= 1260 and (label == "已领取" or re.fullmatch(r"\d{1,4}/\d{1,4}", label)):
                marks.append((label, y))
        ready, taken = [], []
        if not tasks or len(tasks) != len({title for title, _ in tasks}):
            raise ActionBlocked("缺少可核验的活动任务或任务标题重复。")
        name = game_label(policy.reward_event.name)
        names = set(event_labels(name))
        if names.intersection(labels):
            self.label(names, (0, 0, 1280, 164))
        elif not (
            stages and game_label(policy.event_name) == name
            and stages.issubset({game_label(s) for s in policy.event_stages})
        ):
            raise ActionBlocked("任务页没有本期活动标题，且关卡与本号同名活动清单不符。")
        for title, y in tasks:
            matches = [m for m in marks if abs(m[1] - y) <= 28]
            if len(matches) != 1:
                raise ActionBlocked("未能逐行核实活动进度或领取标记。")
            mark = matches[0]
            marks.remove(mark)
            if mark[0] == "已领取":
                taken.append(title)
                continue
            progress, total = map(int, mark[0].split("/"))
            count = re.search(r"(\d+)次$", title)
            if total != (int(count[1]) if count else 1) or progress > total:
                raise ActionBlocked("活动任务的目标与进度不一致。")
            if progress == total:
                ready.append(title)
        if marks or bool(button) != bool(ready):
            raise ActionBlocked("活动任务进度和一键领取按钮不一致。")
        return button, sorted(ready), sorted(taken)

    def envelope(self) -> tuple[int, int] | None:
        ready, box = self.match("Mail")
        empty, _ = self.match("MailWithoutAward")
        if max(ready, empty) < 0.91 or abs(ready - empty) < 0.10:
            raise ActionBlocked("无法区分首页信封的待领和空闲标记。")
        return self.point(box) if ready > empty else None

    def tab(self, step: str) -> tuple[bool, tuple[int, int]]:
        """Both task tabs must be present. The active label is light on dark."""
        tabs = {}
        for key, name in _TABS.items():
            plain, light = self.match(name)
            inverse, dark = self.match(name, inverted=True)
            if max(plain, inverse) < 0.80 or min(plain, inverse) > 0.65:
                raise ActionBlocked("无法区分日常和周常任务标签。")
            active = inverse > plain
            tabs[key] = (active, self.point(dark if active else light))
        (daily, (dx, dy)), (weekly, (wx, wy)) = tabs.values()
        aligned = 110 <= (wx - dx) / self.scale <= 260 and abs(wy - dy) <= 12 * self.scale
        if (daily and weekly) or not aligned:
            raise ActionBlocked("任务标签顺序或选中状态异常。")
        return tabs[step]

    def button(self, step: str, *, previous: tuple[int, int] | None = None):
        mail = step == "claim_mail"
        name = "ReceiveMail" if mail else "ReceiveAward"
        label = "收取所有邮件" if mail else "收集全部"
        score, box = self.match(name)
        r, g, b = ImageStat.Stat(self.rgb.crop(box)).mean
        blue = b > r + 55 and g > r + 25
        if previous is not None:
            # A missing detection could just be a transition or an obscured page.
            # Require the same control in its disabled state after closing the popup.
            if score < 0.82 or max(r, g, b) - min(r, g, b) > 28:
                raise ActionBlocked("未核实原任务页的灰色收集按钮，结果待核实。")
            self.label({label}, box)
            x, y = self.point(box)
            if max(abs(x - previous[0]), abs(y - previous[1])) > 5 * self.scale:
                raise ActionBlocked("收集按钮位置已变化，结果待核实。")
            return None
        if score < 0.82 or not blue:
            if score < 0.82 or max(r, g, b) - min(r, g, b) > 28:
                raise ActionBlocked("领奖按钮颜色或图案不明确。")
            self.label({label}, box)
            return None
        self.label({label}, box)
        return self.point(box)


def _open_missions(session: LiveSession, templates: dict[str, Image.Image]) -> Screen:
    from core.automation.battles import _terminal

    name = game_label(session.account.autopilot.reward_event.name)
    labels = set(event_labels(name))
    terminal = Screen(_terminal(session), templates)
    if _POPUPS.intersection(terminal.labels):
        raise ActionBlocked("游戏终端存在未处理的奖励弹窗。")
    session.tap(terminal.frame, *terminal.label(labels, (0, 0, 1280, 720)), wait=2)
    hub = Screen(session.capture(), templates)
    if _POPUPS.intersection(hub.labels):
        raise ActionBlocked("活动主页存在未处理的奖励弹窗。")
    hub.label(labels, (0, 0, 1280, 720))
    hub.back()
    session.tap(hub.frame, *hub.label(_MISSION_TITLES, (135, 95, 1270, 710)), wait=1.6)
    return Screen(session.capture(), templates)


def _stable_missions(session: LiveSession, page: Screen):
    page.back()
    first = page.missions(session.account.autopilot)
    session.wait(0.4)
    fresh = Screen(session.capture(), page.templates)
    fresh.back()
    if first != fresh.missions(session.account.autopilot):
        raise ActionBlocked("两次读取的活动任务、领取标记或进度不一致。")
    return fresh, *first


def _return_from_missions(session: LiveSession, page: Screen) -> None:
    name = game_label(session.account.autopilot.reward_event.name)
    session.tap(page.frame, *page.back(), wait=1.6)
    hub = Screen(session.capture(), page.templates)
    hub.label(set(event_labels(name)), (0, 0, 1280, 720))
    hub.label(_MISSION_TITLES, (135, 95, 1270, 710))
    session.tap(hub.frame, *hub.back(), wait=1.6)
    terminal = Screen(session.capture(), page.templates)
    if not any(t in terminal.frame.text for t in ("常态事务", "主题曲", "资源收集", "活动已开放")):
        raise ActionBlocked("未确认返回游戏终端。")
    session.tap(terminal.frame, *terminal.back(), wait=1.6)
    session.home()


def claim_reward(session: LiveSession) -> str:
    step = session.step
    target = REWARD_TARGETS[step]
    mail = step == "claim_mail"
    signin = step == "claim_signin"
    event = step == "claim_event"
    digest, templates = load_templates(session.account.maa_dir, step)
    if digest != session.reward_digest:
        raise ActionBlocked("本号 MAA 领奖模板已变化，请重新演练。")

    def capture() -> Screen:
        return Screen(session.capture(), templates)

    def tap(screen: Screen, point: tuple[int, int]) -> Screen:
        session.tap(screen.frame, *point, wait=1.6)
        return capture()

    details, proof = {}, {}
    if event:
        page, button, tasks, _ = _stable_missions(session, _open_missions(session, templates))
        if button is None:
            _return_from_missions(session, page)
            return "活动任务没有可领取的已完成项目，未提交。"
        policy = session.account.autopilot.reward_event
        details = {"event": game_label(policy.name), "window": policy.model_dump(), "tasks": tasks}
    else:
        home = Screen(session.home(), templates)
        if _POPUPS.intersection(home.labels):
            raise ActionBlocked("首页存在未处理的奖励弹窗。")
        if mail:
            entry = home.envelope()
            if entry is None:
                return "首页信封未显示待领标记，未打开邮件或提交。"
        elif signin:
            if not _SIGN_ENTRIES.intersection(home.labels):
                return "首页未识别到签到入口，未提交，今日签到状态待核实。"
            entry = home.label(_SIGN_ENTRIES, (0, 0, 1280, 720))
        else:
            entry = home.label({"任务"}, (360, 180, 1280, 710))
        page = tap(home, entry)
        if step in _TABS:
            active, tab = page.tab(step)
            if not active:
                page = tap(page, tab)
                if not page.tab(step)[0]:
                    raise ActionBlocked(f"未能确认选中的{target}页。")
        if _POPUPS.intersection(page.labels):
            raise ActionBlocked("提交前已出现奖励提示，无法区分本次结果。")
        back = page.calendar_exit() if signin else page.back()
        if mail:
            page.mail_status(after=False)
        button = page.signin() if signin else page.button(step)
        if button is None:
            if mail:
                raise ActionBlocked("信封有标记，但未核实收取所有邮件按钮。")
            session.tap(page.frame, *back, wait=1.6)
            session.home()
            return "今天已签到，未提交。" if signin else f"{target}收集按钮不可用，未提交。"
        if signin:
            details = {"today": True, "free": True}

    session.begin(
        target,
        {
            "game_day": game_date(),
            "templates": digest,
            "page": target,
            "claimable": True,
            **details,
        },
    )
    popup = tap(page, button)
    popup.label(_POPUPS, (220, 50, 1060, 570))
    if ({"收集全部", "收取所有邮件", "领取奖励", "可领取", "购买", "兑换"}
            | _SIGN_BUTTONS | _CLAIM_ALL).intersection(popup.labels):
        raise ActionBlocked("奖励提示与领取按钮同时可见，结果待核实。")
    after = tap(popup, (round(640 * popup.scale), round(660 * popup.scale)))
    if any(word in after.frame.text for word in _POPUPS):
        raise ActionBlocked("领奖弹窗仍在，结果待核实。")
    if event:
        after, next_button, _, claimed = _stable_missions(session, after)
        if next_button or not set(tasks).issubset(claimed):
            raise ActionBlocked("未逐项核实原活动任务的已领取标记，结果待核实。")
        proof = {"event": details["event"], "claimed_tasks": [t for t in claimed if t in tasks]}
        _return_from_missions(session, after)
    else:
        if mail:
            after.mail_status(after=True)
        elif signin:
            if after.signin() is not None:
                raise ActionBlocked("未确认今日已签到，结果待核实。")
            proof = {"signed_today": True}
        else:
            if not after.tab(step)[0]:
                raise ActionBlocked("未返回原任务页，结果待核实。")
            after.button(step, previous=button)
        exit_button = after.calendar_exit() if signin else after.back()
        session.tap(after.frame, *exit_button, wait=1.6)
        returned = Screen(session.home(), templates)
        if mail and returned.envelope() is not None:
            raise ActionBlocked("返回首页后信封仍有待领标记，结果待核实。")
    session.verified(
        {
            "game_day": game_date(),
            "page": target,
            "home_uid": session.uid,
            "reward_popup": True,
            "cleared": True,
            **proof,
        }
    )
    if event:
        return f"{policy.name}已领取，核实 {len(tasks)} 项任务标记和首页 UID。"
    return f"{target}已领取，已核对奖励弹窗、领取状态和首页 UID。"
