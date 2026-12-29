"""Positive page and amount checks for the Chinese combat UI at 1280×720 scale."""

from __future__ import annotations

import re

from core.automation import battles, sanity_policy, stage_calendar
from core.automation.daily_screen import DailyScreen
from core.automation.rewards import template_files
from core.automation.session import ActionBlocked
from core.automation.shop_screen import require
from core.services.periods import weekly_ratio

RESOURCE = {
    "CE": "货物运送",
    "LS": "战术演习",
    "AP": "粉碎防御",
    "SK": "资源保障",
    "CA": "空中威胁",
    "PR-A": "固若金汤",
    "PR-B": "摧枯拉朽",
    "PR-C": "势不可挡",
    "PR-D": "身先士卒",
}
REGIONS = {
    "Return": (0, 0, 180, 80),
    "StageTheme": (235, 590, 400, 720),
    "StageResource": (395, 590, 608, 720),
    "StageSanityCost": (1090, 648, 1280, 720),
    "StageAnnihilation": (900, 70, 1280, 470),
    "UsePrts-Annihilation": (870, 520, 1070, 660),
    "UsePrts-AnnihilationSuccess": (930, 520, 1100, 665),
    "AnnihilationConfirm": (985, 575, 1280, 720),
    "EndOfActionAnnihilation": (42, 40, 230, 240),
    "UseMedicine": (580, 50, 980, 150),
    "MedicineConfirm": (1000, 500, 1200, 650),
    "MedicineReduceIcon": (750, 195, 1250, 255),
    "UseStone": (600, 130, 1020, 550),
}
SANITY = (1100, 5, 1280, 81)
COST = "Battle/Sanity/StageSanityCost"
MEDICINE = [
    "Battle/Sanity/Medicine/" + k for k in ("UseMedicine", "MedicineConfirm", "MedicineReduceIcon")
] + ["Battle/Sanity/Stone/UseStone"]
DELEGATE = [
    COST,
    "StageNavigation/Annihilation/StageAnnihilation",
    "Battle/UsePrts/UsePrts-Annihilation",
    "Battle/UsePrts/UsePrts-AnnihilationSuccess",
    "StageNavigation/Annihilation/AnnihilationConfirm",
    "Battle/BattleFlag/EndOfActionAnnihilation",
]


def stage_paths(stages, regions):
    """Select templates for both recent-stage replay and navigation from the terminal."""
    paths = [COST]
    prefixes = {stage.rsplit("-", 1)[0] for stage in stages}
    if prefixes.intersection(RESOURCE):
        paths.append("StageNavigation/Resource/StageResource")
    episodes = {
        prefix.removeprefix("S").zfill(2)
        for prefix in prefixes
        if re.fullmatch(r"S?[0-9]{1,2}", prefix)
    }
    if episodes:
        paths.append("StageNavigation/Episode/StageTheme")
        for episode in sorted(episodes):
            name = episode + "@EnterEpisodeNew"
            regions[name] = (0, 0, 1280, 720)
            paths.append("StageNavigation/Episode/" + name)
    return paths


def inputs(account, step):
    regions = REGIONS.copy()
    if step == "expiring_medicine":
        paths = MEDICINE
    elif step in ("event_clear", "event_farm"):
        paths = [COST]
    elif step == "annihilation":
        paths = DELEGATE
    else:
        stage = getattr(account.autopilot.daily, sanity_policy.STAGES[step])
        paths = stage_paths([stage], regions)
    digest, templates = template_files(account.maa_dir, paths, regions)
    if step == "annihilation":
        # Only the left emblem is stable. The rest of the tile contains the weekly counter.
        tile = templates["StageAnnihilation"]
        templates["StageAnnihilation"] = tile.crop(
            (0, 0, min(tile.width, 64), min(tile.height, 78))
        )
    return digest, templates


def expiry_minutes(label: str) -> int | None:
    """Use the upper edge of a truncated display. '2天' is not proof of ≤48h."""
    match = re.fullmatch(r"(?:剩余)?([1-9][0-9]{0,3})(天|小时|分钟)(?:后过期)?", label)
    if not match:
        return None
    return (int(match[1]) + 1) * {"天": 1440, "小时": 60, "分钟": 1}[match[2]]


class CombatScreen(DailyScreen):
    regions = REGIONS

    def __init__(self, frame, templates, *, bill=False):
        super().__init__(frame, templates, bill=bill)
        require(
            not any(
                word in self.text
                for word in (
                    "碎石",
                    "购买理智",
                    "源石恢复",
                    "源石补充",
                    "消耗源石",
                    "作战失败",
                    "代理指挥失误",
                    "重新开始",
                    "挑战模式",
                    "突袭条件",
                    "连续代理失败",
                    "行动失败",
                    "作战已结束",
                )
            ),
            "出现付费、失败、重试或非普通作战提示。",
        )

    def sanity(self):
        value = self.single(SANITY, r"(?:理智)?([0-9]{1,3})/([1-9][0-9]{0,2})", "当前理智及上限")
        return int(value[1]), int(value[2])

    def cost(self, *, allow_zero=False):
        score, box = self.match("StageSanityCost")
        require(score >= 0.82, "未识别开始按钮的理智图标。")
        self.point(box)
        _x, y, r, b = box
        return int(
            self.single(
                (r - 6, y - 9, min(1280, r + 72), b + 10),
                r"[-−]?(0|[1-9][0-9]?)" if allow_zero else r"[-−]?([1-9][0-9]?)",
                "单次理智消耗",
            )[1]
        )

    def weekly(self, *, result=False):
        region = (480, 435, 710, 540) if result else (960, 72, 1250, 205)
        values = [v for t, _, _ in self.inside(region) if (v := weekly_ratio(t))]
        require(len(values) == 1 and "合成玉" in self.text, "无法唯一核实本周剿灭合成玉进度。")
        return values[0]

    def check_bill(self, before, capacity, cost):
        # Some locked formations repeat the balance or cost. A contrary reading vetoes the run.
        if any("/" in text for text, _, _ in self.inside(SANITY)):
            require(self.sanity() == (before, capacity), "确认页理智与关卡页不一致。")
        if self.match("StageSanityCost")[0] >= 0.82:
            require(self.cost(allow_zero=cost == 0) == cost, "确认页费用与关卡页不一致。")

    def weekly_entry(self):
        region = self.regions["StageAnnihilation"]
        if any(t in ("剿灭作战", "剿灭") for t, _, _ in self.inside(region)):
            return self.label({"剿灭作战", "剿灭"}, region)
        return self.control("StageAnnihilation", threshold=0.90)

    def delegate(self):
        active, enabled = self.match("UsePrts-AnnihilationSuccess")
        idle, button = self.match("UsePrts-Annihilation")
        require(
            max(active, idle) >= 0.87 and abs(active - idle) > 0.10,
            "未能区分剿灭全权委托与普通代理。",
        )
        return active > idle, self.point(enabled if active > idle else button)

    def delegate_bill(self):
        button = self.control("AnnihilationConfirm", threshold=0.91)
        self.label({"确认使用"}, (985, 575, 1280, 720))
        require(
            "全权委托" in self.text
            and "代理指挥" not in self.text
            and not re.search(r"(?:[2-9]|[0-9]{2,})(?:张|次)|[×X*](?:[2-9]|[0-9]{2,})", self.text),
            "剿灭委托确认页或数量不符。",
        )
        self.single(
            (170, 90, 1260, 580),
            r"(?:消耗|使用)?(?:剿灭(?:作战)?)?全权委托卡(?:[×X*:]?1张?)|(?:消耗|使用)?1张(?:剿灭(?:作战)?)?全权委托卡",
            "单张全权委托卡",
        )
        return button

    def medicine(self, before, capacity, hours):
        require(
            not any(w in self.text for w in ("源石", "购买", "支付", "过期失效", "不足以恢复"))
            and self.match("UseStone")[0] < 0.70,
            "出现源石或其他支付选项，禁止用药。",
        )
        self.control("UseMedicine", threshold=0.86)
        button = self.control("MedicineConfirm", threshold=0.90)
        # Catch a newly selected second batch even if the original OCR lines stayed unchanged.
        self.point(self.regions["MedicineReduceIcon"])
        # One selected batch only. The minus button anchors its quantity, stock and expiry.
        score, box = self.match("MedicineReduceIcon")
        require(score >= 0.89, "未核实唯一预选的理智药批次。")
        self.point(box)
        x, y, _, _ = box
        use = self.single((x - 95, y + 28, x + 10, y + 88), r"[×X*]?([0-9]+)", "预选瓶数")
        stock = self.single((x - 55, y + 87, x + 11, y + 120), r"[×X*]?([0-9]+)", "同批库存")
        times = self.inside((x - 55, y + 132, x + 10, y + 157))
        minutes = expiry_minutes(times[0][0]) if len(times) == 1 else None
        cap = self.single((435, 325, 595, 390), r"/?([1-9][0-9]{0,2})", "用药页理智上限")
        target = self.single((255, 390, 570, 530), r"([1-9][0-9]{0,2})", "恢复后理智")
        require(int(cap[1]) == capacity, "用药页理智上限与终端不符。")
        if (
            not minutes
            or minutes > hours * 60
            or int(use[1]) != 1
            or not 1 <= int(stock[1]) <= 9999
            or not before < int(target[1]) <= capacity
        ):
            return None
        return button, {
            "method": "medicine",
            "stock": int(stock[1]),
            "minutes_left": minutes,
            "capacity": capacity,
            "gain": int(target[1]) - before,
        }


class StageClosed(ActionBlocked):
    """A named supply or chip stage is explicitly closed on this screen."""

    def __init__(self, stage: str):
        self.stage = stage
        super().__init__(f"已核实 {stage} 当前未开放。")


_CLOSED = re.compile(r"(?:(?:本|该)?关卡)?(?:今日|当前|暂|尚)?(?:未开放|已关闭|开放时间已过)[。!]?")
_CLOSURE_WORDS = ("未开放", "已关闭", "开放时间已过")


def check_resource_closure(page: CombatScreen, stage: str, *, detail=False):
    """Only a verified detail or a status attached to the target card can reschedule it."""
    if stage.rsplit("-", 1)[0] not in RESOURCE:
        return
    require("未解锁" not in page.text, "资源关尚未解锁。")
    if not any(word in page.text for word in _CLOSURE_WORDS):
        return
    key = stage_calendar.family(stage)
    reason = "资源关开放状态未能与目标唯一对应。"
    require(key and not any(t in page.text for t in (
        "已锁定", "未通关", "无法代理", "代理指挥不可用", "活动已结束", "已开放", "开放中",
    )), reason)
    markers = [(t, x, y) for t, x, y in page.words if any(w in t for w in _CLOSURE_WORDS)]
    targets = {stage, RESOURCE[key]}
    require(markers, reason)
    if detail:
        # _check_detail already established the title and normal start button.
        codes = [code for text, _, _ in page.words for code in battles._BATTLE_CODE.findall(text)]
        require(set(codes) == {stage} and len(markers) == 1, reason)
        require(not any(name in page.text for k, name in RESOURCE.items() if k != key), reason)
        label, x, y = markers[0]
        require(not any(
            name in ("代理指挥", "自动代理", "突袭模式", "商店", "活动")
            and abs(x - a) <= 165 and abs(y - b) <= 24
            for name, a, b in page.words
        ), reason)
        if _CLOSED.fullmatch(label) or any(
            label.startswith(t) and _CLOSED.fullmatch(label[len(t):].removeprefix(":")) for t in targets
        ):
            raise StageClosed(stage)
        raise ActionBlocked(reason)

    # On a resource list a neighbouring card can be closed while our target is open.
    titles = [(t, x, y) for t, x, y in page.words
              if t in RESOURCE.values() or battles._BATTLE_CODE.fullmatch(t)]
    owners = []
    for text, x, y in markers:
        if _CLOSED.fullmatch(text):
            nearby = [t for t, a, b in titles if (
                (abs(x - a) <= 44 and 0 < y - b <= 80)
                or (0 < x - a <= 165 and abs(y - b) <= 22)
            )]
            require(len(nearby) == 1, reason)
            owners.append(nearby[0])
        else:
            named = [t for t in (*RESOURCE.values(), stage)
                     if text.startswith(t) and _CLOSED.fullmatch(text[len(t):].removeprefix(":"))]
            require(len(named) == 1, reason)
            owners.append(named[0])
    if targets.intersection(owners):
        require(sum(t in targets for t in owners) == 1, reason)
        raise StageClosed(stage)


def verify_detail(page: CombatScreen, stage: str):
    if "开始行动" not in page.text:
        check_resource_closure(page, stage)
    battles._check_detail(page.frame, stage)
    battles._single_run(page.frame)
    if any(
        re.fullmatch(r"[×X*]?(?:[2-9]|[0-9]{2,})次?", t)
        for t, _, _ in page.inside((930, 550, 1280, 640))
    ):
        raise ActionBlocked("未确认单次代理，请关闭连续代理。")
    check_resource_closure(page, stage, detail=True)
