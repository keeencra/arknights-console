"""Navigate reviewed maps and confirm individual permanent chapter openings."""

import re

from core.automation import battles
from core.automation.ledger import game_label
from core.automation.rewards import TemplateScreen
from core.automation.sanity_screen import verify_detail
from core.automation.session import ActionBlocked
from core.automation.shop_screen import require
from core.services.module_conditions import index

_TABS = {"intermezzi": "插曲", "side": "别传", "special": "主题曲", "main": "主题曲"}
_BOTTOM = (0, 580, 1280, 720)
_RECENT = (990, 480, 1280, 610)
_LIST = (0, 65, 1280, 710)
MAP_REGION = (0, 72, 1280, 690)
_OPEN = (950, 420, 1280, 712)
_CATALOG = {"曲谱", "乐章", "乐章收录", "开启时间", "完成进度", "奖励进度", "默认进度", "主题曲"}
_CODE = re.compile(r"([A-Z0-9]{1,8})-(?:(?:EX|HX|S|ST|TR|MO)-?)?[0-9]{1,3}")
_LOCKED = {"未解锁", "尚未解锁", "关卡未解锁", "关卡尚未解锁", "关卡锁定", "关卡已锁定"}
_CLEARED = {"已通关", "已通过", "已完成", "已阅读", "三星通关"}
_ARCHIVE = {"解锁活动", "解锁章节", "解锁", "开启活动", "开启章节"}
_CONFIRM = {"确认解锁", "确定解锁", "确认开启", "确认", "确定"}
_CRYSTALS = re.compile(
    r"(?:当前持有|持有)?事相结晶(?:持有|剩余|持有数量)?:?(0|[1-9][0-9]?)(?:/[1-9][0-9]?)?"
)
_FORBIDDEN = (
    "源石",
    "充值",
    "支付",
    "购买",
    "事相碎片",
    "理智",
    "兑换",
    "合成玉",
    "龙门币",
    "凭证",
    "活动商店",
    "限时",
    "复刻",
    "不足",
    "未开放",
    "已结束",
    "补充",
    "网络",
    "登录",
    "¥",
)


class LockedStage(ActionBlocked):
    """A positive lock on this specific stage, never a generic navigation failure."""

    def __init__(self, stage, page, gate=None):
        self.gate = gate
        self.stage = stage
        self.page = page
        super().__init__(f"{stage} 尚未解锁。")


def stage_status(page, stage):
    """Only bind a status to an unambiguous code, not to other nodes on a map."""
    labels = _LOCKED | _CLEARED
    entries = [(x, y) for t, x, y in page.words if t == stage]
    values = [
        label
        for label in labels
        for t, _, _ in page.words
        if t in (stage + label, stage + ":" + label, stage + "(" + label + ")")
    ]
    require(len(entries) + len(values) <= 1, "目标关卡或状态不唯一。")
    if entries:
        x, y = entries[0]
        for text, a, b in page.words:
            if text not in labels or abs(a - x) > 180 or abs(b - y) > 65:
                continue
            require(
                not any(
                    _CODE.fullmatch(t) and t != stage and abs(c - a) <= 180 and abs(d - b) <= 65
                    for t, c, d in page.words
                ),
                "关卡状态与相邻节点混淆。",
            )
            values.append(text)
    require(len(values) <= 1, "目标关卡状态不唯一。")
    if not values:
        return None
    return "locked" if values[0] in _LOCKED else "cleared"


def _crystals(page):
    readings = []
    for text, x, y in page.words:
        if "事相结晶" not in text:
            continue
        if text in {"事相结晶", "事相结晶:"}:
            counts = [
                t
                for t, a, b in page.words
                if 0 < a - x <= 175
                and abs(y - b) <= 16
                and re.fullmatch(r"[0-9]{1,2}(?:/[0-9]{1,2})?", t)
            ]
            require(len(counts) == 1, "事相结晶持有量不明确。")
            text += counts[0]
        match = _CRYSTALS.fullmatch(text)
        require(match, "事相结晶持有量无法核实。")
        readings.append(int(match[1]))
    require(len(readings) == 1, "无法唯一核实事相结晶持有量。")
    return readings[0]


def _confirm(route, title):
    """Read only an exact, single-currency confirmation for the selected story."""
    frame = battles._capture(route.s)
    page = TemplateScreen(frame, route.templates)
    text = game_label(frame.text)
    require(not any(word in text for word in _FORBIDDEN), "出现非授权消耗或异常提示。")
    button = page.label(_CONFIRM, (640, 365, 1180, 695))
    cost = r"(?:(?:消耗|使用)(?:1个?事相结晶|事相结晶[:×X*]?1个?)|事相结晶[×X*]1)"
    name = re.escape(title)
    offer = re.compile(
        rf"(?:是否)?{cost}(?:[,，]?以?(?:解锁|开启)(?:活动|章节|插曲|别传)?"
        rf"(?:{name}|《{name}》|「{name}」)?)?[?？]?"
    )
    costs, names, confirmations = 0, 0, 0
    for row in frame.lines:
        t = game_label(row["text"])
        x = (row["x"] + row["w"] / 2) / page.scale
        y = (row["y"] + row["h"] / 2) / page.scale
        require(0 < x < 1280 and 0 < y < 720, "解锁确认页文字位置不符。")
        confirmations += int(t in _CONFIRM)
        if 160 <= x <= 1120 and 75 <= y <= 605:
            if offer.fullmatch(t):
                costs += 1
                names += int(title in t)
                continue
            if t in (title, f"《{title}》", f"「{title}」"):
                names += 1
                continue
            require(
                t in _ARCHIVE | _CONFIRM | {"取消", "提示", "解锁确认"}, "解锁确认框含有未知选项。"
            )
        require(
            not any(word in t for word in ("消耗", "花费", "使用", "结晶", "是否"))
            and (
                t in _CONFIRM or t == "解锁确认" or not any(word in t for word in ("确认", "确定"))
            )
            and not re.search(r"[×X*][0-9]+", t),
            "存在不明费用或确认信息。",
        )
    require(
        names == costs == confirmations == 1 and ("解锁" in text or "开启" in text),
        "解锁确认框的章节或单枚事相结晶费用不符。",
    )
    return frame, button


def _unlock(route, page, title, panel, buttons, policy, unlock):
    require(
        not page.popup()
        and not _has(page, buttons, _OPEN)
        and not any(t in page.text for t in (*_FORBIDDEN, "消耗", "使用", "花费", "已解锁")),
        "常驻章节状态或解锁入口不明确。",
    )
    page.label({title}, panel)
    before = _crystals(page)
    require(before - 1 >= policy.module_crystal_reserve, "解锁后事相结晶将低于保留量。")
    route.s.tap(page.frame, *page.label(_ARCHIVE, _OPEN), wait=1.5)
    frame, button = _confirm(route, title)
    unlock.begin(before, 1)
    route.s.tap(frame, *button, wait=2)
    result = _safe(route.read())
    result.label({title}, panel)
    result.label(buttons, _OPEN)
    after = _crystals(result)
    require(
        after == before - 1
        and not _has(result, _ARCHIVE, _OPEN)
        and not any(t in result.text for t in _FORBIDDEN),
        "章节解锁结果或扣减异常。",
    )
    unlock.verified(after, result)
    raise ActionBlocked("章节已解锁，请从首页重新核实任务。")


def _has(page, labels, box):
    return any(t in labels for t, _, _ in page.inside(box))


def _safe(page, *, archive=False, locked=None):
    # A missing auto-deploy record is handled by the battle step, not a chapter unlock.
    status = stage_status(page, locked) if locked else None
    text = "".join(t for t, _, _ in page.words if not (archive and t in _ARCHIVE | _LOCKED))
    if status == "locked":
        for label in _LOCKED:
            text = text.replace(label, "")
    for label in ("代理指挥未解锁", "尚未解锁代理指挥", "未解锁代理指挥", "已解锁"):
        text = text.replace(label, "")
    require(
        not page.popup()
        and not any(
            word in text
            for word in (
                "解锁",
                "未开放",
                "未开启",
                "尚未开放",
                "活动已结束",
                "活动商店",
                "活动任务",
                "作战结束时间",
                "限时活动",
                "复刻",
                "消耗事相",
                "使用事相",
                "购买",
                "支付",
                "补充理智",
                "演习模式",
            )
        ),
        "常驻入口、关卡开放状态或支付提示待核实，停止导航。",
    )
    if status == "locked":
        require(
            not any(t in page.text for t in ("突袭", "普通模式", "购买", "支付", "开始行动")),
            "关卡锁定与难度或操作入口冲突。",
        )
        raise LockedStage(locked, page)
    return page


def _episode(stage, info):
    if info["kind"] not in ("main", "special"):
        return None
    match = re.match(r"(?:main|sub)_([0-9]{1,2})-", info["id"])
    chapter = match[1] if match else str(info.get("episode", stage.split("-")[0].lstrip("SR")))
    require(re.fullmatch("[0-9]{1,2}", chapter), "章节编号不明确。")
    return chapter.zfill(2)


class _Search:
    """Share one finite swipe allowance between chapter and map searches."""

    def __init__(self, route, budget, locked):
        self.route = route
        self.left = budget
        self.locked = locked

    def swipe(self, page, start, end, *, archive=False):
        require(self.left > 0, "已达模组导航滑动上限，未找到目标。")
        self.left -= 1
        self.route.s.swipe(page.frame, *page.xy(*start), *page.xy(*end), wait=1.5)
        return _safe(self.route.read(), archive=archive, locked=None if archive else self.locked)

    def tap(self, page, labels, box, *, archive=False, check_stage=False):
        return _safe(
            self.route.tap(page, page.label(labels, box)),
            archive=archive,
            locked=self.locked if check_stage else None,
        )

    def chapter(self, page, stage, info, policy, unlock):
        kind, title = info["kind"], game_label(info["title"])
        episode = _episode(stage, info)
        archive = not episode and unlock is not None and kind in policy.module_unlock_kinds
        key = f"{episode}@EnterEpisodeNew"
        # On older clients the two permanent archives are separate terminal tabs.
        tab = _TABS[kind]
        legacy = not episode and _has(page, {tab}, _BOTTOM)
        if legacy:
            page = self.tap(page, {tab}, _BOTTOM, archive=archive)
        else:
            if _has(page, {"曲谱", "主题曲"}, _BOTTOM):
                page = self.tap(page, {"曲谱", "主题曲"}, _BOTTOM, archive=archive)
            else:
                require("StageTheme" in page.templates, "未找到曲谱入口。")
                page = _safe(self.route.tap(page, page.control("StageTheme")), archive=archive)
            corner = (950, 0, 1280, 180)
            if _has(page, {"乐章收录"}, corner):
                page = self.tap(page, {"乐章收录"}, corner, archive=archive)

        # The catalog can reopen mid-list. Reverse once when the end is reached.
        seen = set()
        reverse = False
        buttons = {"前往章节"} if episode else {"进入活动", "前往章节", "进入", "进入关卡"}
        while True:
            require("开始行动" not in page.text, "章节列表意外进入作战详情。")
            if _has(page, {title}, _LIST):
                # The old list keeps the selected title in the left column as well.
                if (
                    legacy
                    and _has(page, {title}, (380, 65, 1280, 710))
                    and _has(page, buttons | (_ARCHIVE if archive else set()), _OPEN)
                ):
                    break
                panel = self.route.tap(
                    page, page.label({title}, (0, 65, 380, 710) if legacy else _LIST)
                )
                if self.locked and policy.module_cross_chapter:
                    _chapter_lock(stage, panel, title)
                page = _safe(panel, archive=archive)
                break
            if episode and key in page.templates:
                score, box = page.match(key, region=(0, 0, 1280, 720))
                if score >= 0.88:
                    panel = self.route.tap(page, page.point(box))
                    if self.locked and policy.module_cross_chapter:
                        _chapter_lock(stage, panel, title)
                    page = _safe(panel)
                    break
            anchors = {tab} if legacy else _CATALOG
            require(any(t in anchors for t, _, _ in page.words), "无法核实常驻章节列表。")
            visible = tuple(t for t, _, _ in page.inside(_LIST))
            if visible in seen:
                require(not reverse, f"未找到常驻章节「{title}」。")
                reverse, seen = True, set()
            seen.add(visible)
            x = 215 if legacy else 1230
            a, b = (130, 580) if reverse else (580, 130)
            page = self.swipe(page, (x, a), (x, b), archive=archive)

        # A list item alone cannot prove which chapter the entry button will open.
        panel = (380, 0, 1280, 720) if legacy else (0, 0, 1280, 720)
        if episode:
            require(
                _has(
                    page,
                    {title, game_label(info["zone"]), f"EPISODE{episode}"} - {"", "主题曲"},
                    panel,
                )
                or key in page.templates
                and page.match(key, region=panel)[0] >= 0.88,
                f"前往章节前未能核对章节 {episode}。",
            )
        else:
            page.label({title}, panel)
            if archive and _has(page, _ARCHIVE, _OPEN):
                _unlock(self.route, page, title, panel, buttons, policy, unlock)
            _safe(page)
        return self.tap(page, buttons, _OPEN, check_stage=True)

    def stage(self, page, stage, info, prerequisite):
        match = re.fullmatch(r"(.+?)([0-9]{1,3})", stage)
        require(match, "关卡代号无效。")
        prefix, number = match.groups()
        roots = {stage.split("-")[0]}
        episode = _episode(stage, info)
        if episode:
            roots.update({str(int(episode)), f"S{int(episode)}", "TR"})
            if episode == "08":
                roots.update({"R8", "M8", "JT8", "H8"})
        title, zone = game_label(info["title"]), game_label(info["zone"])
        entered_zone = False
        seen = set()
        passive = info.get("type") in ("story", "tutorial")
        ordered = []
        if prerequisite:
            catalog = index()
            # Story nodes share the map with ordinary numbered stages. Numeric
            # suffixes alone do not tell which side of OF-4 to look for OF-ST3.
            for code in [
                *catalog.get("cross_paths", {}).get(prerequisite, []),
                *catalog["paths"][prerequisite],
                prerequisite,
            ]:
                entry = catalog["prerequisite_stages"].get(code)
                if entry and entry["zone"] == info["zone"] and entry["title"] == info["title"]:
                    ordered.append(code)
        while "开始行动" not in page.text:
            codes = [t for t, _, _ in page.inside(MAP_REGION) if _CODE.fullmatch(t)]
            require(all(t.split("-")[0] in roots for t in codes), "当前地图包含其他章节关卡。")
            if stage in codes:
                page.label({stage}, MAP_REGION)
                if passive:
                    # Caller must claim the story transition before touching the node.
                    return page
                page = self.tap(page, {stage}, MAP_REGION, check_stage=True)
                break
            nearby = [
                int(t[len(prefix) :])
                for t in codes
                if t.startswith(prefix) and t[len(prefix) :].isdigit()
            ]
            destination = int(number)
            if not nearby and stage in ordered:
                position = ordered.index(stage)
                visible = [ordered.index(t) for t in codes if t in ordered]
                if visible and (position > max(visible) or position < min(visible)):
                    nearby = visible
                    destination = position
            if not nearby:
                # EX/HX often live on a separate map. The section must belong to
                # the selected story; never use the generic activity entry.
                require(
                    not entered_zone and zone and (codes or _has(page, {title}, (0, 0, 1280, 720))),
                    f"未能定位 {stage} 所在分区。",
                )
                page = self.tap(page, {zone}, (0, 65, 1280, 720), check_stage=True)
                entered_zone = True
                continue
            require(tuple(codes) not in seen, f"未在目标分区找到 {stage}。")
            seen.add(tuple(codes))
            a, b = (995, 300) if destination > max(nearby) else (300, 995)
            page = self.swipe(page, (a, 370), (b, 370))
        require(not passive, "未能在地图上核实前置剧情入口。")
        verify_detail(page, stage)
        return page


def _chapter_lock(stage, page, title):
    data = index()
    node = data["prerequisite_stages"].get(stage, {})
    if (
        not _has(page, {title}, _LIST)
        or page.popup()
        or any(
            t in page.text
            for t in ("消耗", "购买", "支付", "前往章节", "开始行动", "限时", "活动商店")
        )
    ):
        return
    gates = [t for t, _, _ in page.words if "解锁" in t and ("通关" in t or "完成" in t)]
    if len(gates) != 1:
        return
    # The game also displays this literal on mainline chapter panels. Resolve
    # the gate from zone metadata (not the previous number, e.g. episode 9).
    if gates[0] == "完成上一章以解锁" and node.get("gate"):
        titles = {
            game_label(n["title"]) for n in data["prerequisite_stages"].values() if "episode" in n
        }
        if [t for t, _, _ in page.words if t in titles] == [title]:
            raise LockedStage(stage, page, node["gate"])
        return
    match = re.fullmatch(r"(?:需|请先)?(?:通关|完成)([0-9A-Z]+-[0-9]+)(?:后|以|即可)解锁", gates[0])
    if match and (
        match[1] == node.get("gate")
        or match[1] in node.get("cross_parents", ())
        or match[1] in node.get("archive_gates", ())
    ):
        raise LockedStage(stage, page, match[1])


def enter(
    route, stage, info, policy, *, unlock=None, locked=None, prerequisite=None, profession=False
):
    """Identify the reviewed detail, or locate a story node without tapping it."""
    catalog = index()
    step = prerequisite is not None
    if step:
        require(
            policy.module_push
            and (
                stage in catalog["paths"].get(prerequisite, ())
                or policy.module_cross_chapter
                and stage in catalog.get("cross_paths", {}).get(prerequisite, ())
            )
            and stage != prerequisite,
            "未经授权的前置关卡。",
        )
        expected = catalog["prerequisite_stages"].get(stage)
    elif (
        locked is True
        and info
        and (info.get("kind") == "main" or profession)
        and stage in catalog.get("paths", {})
    ):
        expected = catalog["prerequisite_stages"].get(stage)
    else:
        expected = catalog["stages"].get(stage)
    require(
        info and expected == info and info.get("kind") in _TABS,
        "模组常驻关卡资料无法核实。",
    )
    kind = info["kind"]
    passive = info.get("type") in ("story", "tutorial")
    require(
        (
            kind == "main"
            or kind in policy.module_stage_kinds
            or profession
            and kind == "special"
            and "WARRIOR" in policy.module_unlock_roles
        )
        and (not info.get("advanced") or policy.module_allow_ex)
        and (
            info["cost"] > 0
            or policy.module_allow_zero_cost
            or passive
            or info.get("type") == "fixed"
            and policy.module_fixed
        )
        and (info.get("type") != "story" or step and policy.module_push_story)
        and (
            info.get("type") != "tutorial"
            or step
            and (policy.module_tutorial or policy.module_push_story)
        )
        and (info.get("type") != "fixed" or policy.module_fixed)
        and info["cost"] <= policy.sanity_cost_limit
        and 1 <= policy.module_nav_swipes <= 16,
        "未授权该模组关卡类型、难度、费用或导航范围。",
    )
    search = _Search(route, policy.module_nav_swipes, stage if locked is True else None)
    terminal = route.terminal()
    require(
        not terminal.popup()
        and not any(
            w in terminal.text for w in ("购买", "支付", "使用事相", "消耗事相", "解锁章节")
        ),
        "终端存在支付或解锁提示。",
    )
    if (
        not passive
        and (policy.module_nav_recent or kind == "main")
        and _has(terminal, {stage}, _RECENT)
    ):
        require(
            [t for t, _, _ in terminal.inside(_RECENT) if _CODE.fullmatch(t)] == [stage]
            and not any(w in terminal.text for w in ("复刻", "限时活动", "活动商店", "活动任务")),
            "最近作战与限时活动或其他关卡混淆。",
        )
        page = search.tap(terminal, {stage}, _RECENT, check_stage=True)
    else:
        page = search.chapter(terminal, stage, info, policy, unlock)
    return search.stage(page, stage, info, prerequisite)
