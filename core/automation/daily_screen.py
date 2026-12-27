"""Shared 1280x720 screen coordinates and a session-bound daily route."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from core.automation.ledger import game_label
from core.automation.navigator import _is_home_screen
from core.automation.rewards import TemplateScreen, template_files
from core.automation.session import ActionBlocked, Frame, LiveSession
from core.automation.shop_screen import require
from core.planners.monthly_card import game_date

NUMBER = r"(0|[1-9][0-9]{0,9})"

REGIONS = {
    "Return": (0, 0, 180, 80),
    "FriendsList": (0, 150, 250, 300),
    "StartToVisit": (950, 100, 1220, 710),
    "VisitNext": (1080, 570, 1280, 700),
    "VisitNextBlack": (1080, 570, 1280, 700),
    "CollectCredit": (900, 0, 1150, 100),
    "CreditPoint": (0, 0, 1280, 720),
    "SoldOut": (0, 0, 256, 250),
    "BuyIt": (800, 500, 1050, 650),
    "RecruitFinish": (0, 300, 640, 460),
    "RecruitSkip": (1100, 0, 1280, 150),
    "RecruitTimerDecrement": (350, 250, 545, 350),
    "RecruitConfirm": (860, 540, 1090, 620),
}
PATHS = {
    "recruit": ["Recruit/" + k for k in REGIONS if k.startswith("Recruit")],
    "visit_friends": [
        "Credit/Friend/" + k for k in ("FriendsList", "StartToVisit", "VisitNext", "VisitNextBlack")
    ],
    "collect_credit": ["Credit/Store/CollectCredit", "Credit/Store/CreditPoint"],
    "credit_shop": ["Credit/Store/" + k for k in ("CreditPoint", "SoldOut", "BuyIt")],
}
POPUPS = {"获得物资", "获得物品", "物资获得", "获得奖励", "获得道具"}


def resources(maa_dir: str | None, step: str):
    digest, templates = template_files(maa_dir, PATHS[step], REGIONS)
    pool = []
    if step == "recruit":
        try:
            with (Path(maa_dir) / "resource/recruitment.json").open("rb") as stream:
                raw = stream.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError
            operators = json.loads(raw)["operators"]
            if not isinstance(operators, list):
                raise TypeError
            for op in operators:
                tags, rarity = op["tags"], op["rarity"]
                if (
                    type(rarity) is not int
                    or not 1 <= rarity <= 6
                    or not isinstance(tags, list)
                    or not tags
                    or not all(isinstance(t, str) and t for t in tags)
                ):
                    raise ValueError
                pool.append((rarity, frozenset(tags)))
            if {r for r, _ in pool} != set(range(1, 7)):
                raise ValueError
        except (ValueError, KeyError, OSError, TypeError, RecursionError) as exc:
            raise ValueError("本号 MAA 公招目录无效，请核对 resource/recruitment.json。") from exc
        digest = hashlib.sha256(digest.encode() + raw).hexdigest()
    return digest, templates, pool


class DailyScreen(TemplateScreen):
    regions = REGIONS

    def __init__(self, frame: Frame, templates: dict, *, bill: bool = False):
        super().__init__(frame, templates)
        self.words = []
        for row in frame.lines:
            x, y, w, h = (row[k] for k in ("x", "y", "w", "h"))
            require(
                0 <= x < x + w <= frame.image.width + 1
                and 0 <= y < y + h <= frame.image.height + 1,
                "日常文字坐标异常。",
            )
            self.words.append(
                (game_label(row["text"]), (x + w / 2) / self.scale, (y + h / 2) / self.scale)
            )
        self.text = "".join(t for t, _, _ in self.words)
        forbidden = (
            "网络异常",
            "网络错误",
            "连接中断",
            "返回标题",
            "重新连接",
            "支付失败",
            "充值确认",
            "是否",
            "确认兑换",
            "放弃招募",
            "信用不足",
            "无法购买",
            "使用加急",
            "花费源石",
            "购买数量",
            "兑换数量",
            "使用道具",
            "登录失效",
            "选择物品",
            "物品已满",
        )
        if not bill:
            forbidden += ("确认", "取消", "总计支付", "购买物品")
        else:
            forbidden += (
                "至纯源石",
                "合成玉",
                "龙门币支付",
                "支付密码",
                "确认购买",
                "凭证支付",
                "充值",
                "¥",
            )
        require(
            not any(word in self.text for word in forbidden),
            "出现异常、确认框或其他支付页面，停止日常操作。",
        )

    def inside(self, box):
        l, t, r, b = box
        return [(name, x, y) for name, x, y in self.words if l <= x < r and t <= y < b]

    def field(self, region, label, description):
        """Accept a joined OCR line or one unambiguous number to the right of its label."""
        words = self.inside(region)
        readings = []
        for text, x, y in words:
            match = re.fullmatch(label + r"[:×X]?" + NUMBER, text)
            if match:
                readings.append(int(match[1]))
            elif re.fullmatch(label + ":?", text):
                adjacent = [
                    int(t)
                    for t, a, b in words
                    if 0 < a - x <= 175 and abs(y - b) <= 16 and re.fullmatch(NUMBER, t)
                ]
                require(len(adjacent) == 1, f"{description}无法对应唯一读数。")
                readings.extend(adjacent)
        require(len(readings) == 1, f"未能唯一核实{description}。")
        return readings[0]

    def single(self, box, pattern: str, title: str):
        found = [(m, x, y) for name, x, y in self.inside(box) if (m := re.fullmatch(pattern, name))]
        require(len(found) == 1, f"未能唯一核实{title}。")
        return found[0][0]

    def control(self, name: str, region=None, threshold=0.83):
        score, box = self.match(name, region=region)
        require(score >= threshold, f"未能核实 {name} 控件。")
        return self.point(box)

    def xy(self, x: float, y: float) -> tuple[int, int]:
        return round(x * self.scale), round(y * self.scale)

    def popup(self):
        return any(t in POPUPS for t, _, _ in self.words)


class Route:
    def __init__(self, session: LiveSession):
        self.session = session
        self.step = session.step
        self.policy = session.account.autopilot.daily
        self.day = game_date()
        digest, self.templates, self.pool = resources(session.account.maa_dir, self.step)
        require(digest == session.daily_digest, "本号日常识别模板或公招目录已变化，请重新演练。")
        self.usage = session.ledger.daily_usage(session.account, self.day)

    def open(self, name: str) -> DailyScreen:
        home = DailyScreen(self.session.home(), self.templates)
        point = home.label({name}, (0, 80, 1280, 710))
        return self.tap(home, point)

    def tap(
        self, page: DailyScreen, point: tuple[int, int], *, delay=1.6, bill=False
    ) -> DailyScreen:
        self.session.tap(page.frame, *point, wait=delay)
        return DailyScreen(self.session.capture(), self.templates, bill=bill)

    def return_home(self, page: DailyScreen, *, via_friends=False):
        require(not page.popup(), "出现未核实的物资弹窗。")
        back = self.tap(page, page.back())
        if via_friends and not _is_home_screen(back.text):
            back.control("FriendsList")
            back = self.tap(back, back.back())
        require(_is_home_screen(back.text), "未返回游戏首页，请核实当前界面。")
        self.session.home()

    def begin(self, target: str, **facts):
        self.session.begin(
            target, {**facts, "game_day": self.day, "templates": self.session.daily_digest}
        )

    def verified(self, **evidence):
        self.session.verified(evidence)
        self.usage = self.session.ledger.daily_usage(self.session.account, self.day)


def execute_daily(session: LiveSession) -> str:
    from core.automation.daily_credit import collect, shop, visit
    from core.automation.recruit import recruit

    executor = {
        "recruit": recruit,
        "visit_friends": visit,
        "collect_credit": collect,
        "credit_shop": shop,
    }
    try:
        return executor[session.step](Route(session))
    except ValueError as exc:
        raise ActionBlocked(str(exc)) from exc
