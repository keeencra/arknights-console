"""Single-run training and preset stages. Never change a squad or save a proxy."""

import hashlib
import re

from core.automation import battles, copilot, module_navigation
from core.automation.ledger import game_label
from core.automation.sanity_screen import verify_detail
from core.automation.session import ActionBlocked
from core.automation.shop_screen import require

_FIXED = {
    "固定编队",
    "预设编队",
    "固定阵容",
    "系统编队",
    "本关卡使用固定编队",
    "本关卡使用预设编队",
}
_TUTORIAL = {"教学", "教学关", "教学关卡", "教学作战", "战斗教学", "教学引导", "作战教学"}
_CONTINUE = {"点击继续", "点击屏幕继续", "点击任意位置继续", "点击任意处继续", "点击此处"}
_SKIP = {"跳过教学", "跳过本次教学"}
_RESULT = {"行动结束", "作战完成", "MISSIONRESULTS", "关卡通关", "作战成功", "教学完成", "教学通过"}
_DANGER = (
    "购买",
    "源石",
    "花费",
    "兑换",
    "支付",
    "充值",
    "消耗理智",
    "补充理智",
    "理智不足",
    "重试",
    "失败",
    "演习模式",
    "突袭条件",
    "磨难险地",
    "剧情体验环境",
    "放弃行动",
    "保存代理",
    "覆盖",
    "更新记录",
    "替换记录",
    "助战干员",
    "快捷编队",
)
_FULL = (0, 0, 1280, 720)


def _safe(page):
    text = page.text.replace("源石技艺", "").replace("源石虫", "")
    require(
        not page.popup() and not any(t in text for t in _DANGER),
        "教学或固定编队关卡存在费用、代理、其他难度或编队操作。",
    )


def _words(page):
    return {t for t, _, _ in page.words}


def _codes(page):
    return {code for t, _, _ in page.words for code in battles._BATTLE_CODE.findall(t)}


def _entry(route, page, stage, node):
    _safe(page)
    if "开始行动" not in page.text:
        require(module_navigation.stage_status(page, stage) is None, "前置关卡未开放或已完成。")
        page = route.tap(page, page.label({stage}, module_navigation.MAP_REGION))
        _safe(page)
    verify_detail(page, stage)
    battles._copilot_detail(page.frame, stage)
    labels = _words(page)
    require(
        labels & {"未通关", "首通奖励未领取"}
        and not any(w in page.text for w in ("已领取", "已完成", "已通过", "已通关", "已有代理"))
        and (labels & _FIXED or node["type"] == "tutorial" and labels & _TUTORIAL),
        "未核实首次教学或固定编队关卡。",
    )
    before, capacity = page.sanity()
    cost = page.cost(allow_zero=node["cost"] == 0)
    p = route.s.account.autopilot.daily
    require(
        cost == node["cost"] and cost <= p.sanity_cost_limit and before - cost >= p.sanity_reserve,
        "关卡费用、理智额度或保留量不符。",
    )
    return page, before, capacity, cost


def _preset(page, f, capacity):
    _safe(page)
    require(
        _codes(page) == {f["stage"]}
        and _words(page) & _FIXED
        and not any(w in page.text for w in ("代理指挥", "突袭", "更换干员", "编辑编队", "助战")),
        "未核实指定关卡的系统固定编队。",
    )
    page.label({"开始行动", "开始"}, (820, 355, 1280, 720))
    battles._single_run(page.frame)
    page.check_bill(f["before"], capacity, f["sanity"])
    if f["method"] == "preset":
        for name, _ in f["copilot"]["team"]:
            page.label({game_label(name)}, (0, 65, 1050, 710))


def _highlight(page, bounds):
    """Require exactly one closed yellow/white guide outline in the requested region."""
    import cv2
    import numpy as np

    x1, y1, _, _ = bounds
    area = page.frame.image.convert("RGB").resize((1280, 720)).crop(bounds)
    hsv = cv2.cvtColor(np.asarray(area), cv2.COLOR_RGB2HSV)
    mask = cv2.inRange(hsv, (0, 0, 226), (179, 30, 255)) | cv2.inRange(
        hsv, (17, 125, 220), (36, 255, 255)
    )
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    centers = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (44 <= w <= 194 and 38 <= h <= 182 and 0.48 <= w / h <= 2.2):
            continue
        perimeter = cv2.arcLength(contour, True)
        shape = cv2.approxPolyDP(contour, 0.035 * perimeter, True)
        if (
            len(shape) != 4
            or not cv2.isContourConvex(shape)
            or cv2.contourArea(shape) < w * h * 0.43
        ):
            continue
        # A filled button or a solid scene element is not a guide frame.
        if np.mean(mask[y : y + h, x : x + w] > 0) > 0.4:
            continue
        centers.append((x1 + x, y1 + y, x1 + x + w, y1 + y + h))
    require(len(centers) == 1, "教学高亮框缺失或不唯一。")
    left, top, right, bottom = centers[0]
    page.point(centers[0])
    return (left + right) // 2, (top + bottom) // 2


def _gesture(page):
    """Use only a visible tutorial instruction plus the corresponding marked target."""
    labels = _words(page)
    field = (72, 88, 1210, 560)
    instructions = [t for t in labels if re.search("高亮|发光|指示位置|指定位置|指定格", t)]
    if instructions:
        require(len(instructions) == 1, "教学指令不唯一。")
        instruction = instructions[0]
        x, y = _highlight(page, field)
        if re.search("拖动|拖拽|拖至|拖到", instruction):
            source = _highlight(page, (60, 560, 1270, 720))
            return (*page.xy(*source), *page.xy(x, y))
        if "滑动" in instruction:
            directions = {"左": (-90, 0), "右": (90, 0), "上": (0, -90), "下": (0, 90)}
            turns = re.findall(r"向([左右上下])", instruction)
            require(len(turns) == 1, "教学部署方向不明确。")
            dx, dy = directions[turns[0]]
            require(32 <= x + dx <= 1248 and 70 <= y + dy <= 680, "教学滑动越界。")
            return (*page.xy(x, y), *page.xy(x + dx, y + dy))
        require("点击" in instruction, "教学指令无法识别。")
        return page.xy(x, y)
    if not labels & _TUTORIAL:
        return None
    if labels & _SKIP:
        return page.label(_SKIP, (880, 0, 1280, 170))
    if labels & _CONTINUE:
        return page.label(_CONTINUE, (55, 85, 1230, 710))
    return None


def _dialogue(page):
    """Only advance a marked 14-22 dialogue. No generic SKIP, options or payment."""
    labels = _words(page)
    if not labels & _CONTINUE:
        return None
    require(
        labels & {"阿米娅", "维什戴尔", "特蕾西娅", "14-22"}
        and not any(
            word in page.text for word in ("选择", "消耗", "升变", "确定", "解锁", "跳过教学")
        ),
        "未能确认 14-22 演出对白。",
    )
    return page.label(_CONTINUE, (55, 85, 1230, 710))


def _watch(route, f, capacity, tutorial):
    # Waiting for combat and executing tutorial instructions are independently bounded.
    stage = f["stage"]
    scripted = f["method"] == "scripted"
    remaining = 100 if scripted else route.s.account.autopilot.daily.module_tutorial_steps
    last = None
    entered = False
    skipped = False
    for _ in range(120 + remaining):
        page = route.read()
        _safe(page)
        labels = _words(page)
        codes = _codes(page)
        if skipped and module_navigation.stage_status(page, stage) == "cleared":
            return page, 0
        if labels & _RESULT:
            require(
                codes == {stage}
                and "开始行动" not in page.text
                and not any(t in page.text for t in ("未通关", "未通过", "未完成")),
                "教学或固定编队结算与目标不符。",
            )
            if battles._three_stars(page.frame.image):
                return page, 3
            # No rating is assumed on a tutorial/preset victory page. A matching
            # cleared map marker is additionally required in this case.
            require(
                labels & {"关卡通关", "作战成功", "教学完成", "教学通过"},
                "没有三星或明确的过关凭据。",
            )
            return page, 0
        require(not codes or codes == {stage}, "教学中途出现其他关卡。")
        if "开始行动" in labels:
            require(
                (scripted or f["method"] == "guided") and not entered,
                "关卡重新出现开始按钮，停止重复提交。",
            )
            _preset(page, f, capacity)
            route.s.tap(page.frame, *page.label({"开始行动"}, (820, 355, 1280, 720)), wait=2)
            entered = True
            continue
        points = _dialogue(page) if scripted else _gesture(page) if tutorial else None
        if points:
            key = (page.text, points)
            require(remaining > 0 and key != last, "教学引导未推进或超过步数上限。")
            last, remaining, entered = key, remaining - 1, True
            skipped = bool(labels & _SKIP)
            if len(points) == 4:
                route.s.swipe(page.frame, *points, wait=1)
            else:
                route.s.tap(page.frame, *points, wait=1)
        else:
            route.s.wait(4)
    raise ActionBlocked(f"{stage} 未能确认教学或固定编队关卡结算。")


def _return(route, result, f, capacity, stars):
    stage = f["stage"]
    page = (
        result
        if module_navigation.stage_status(result, stage) == "cleared"
        and not _words(result) & _RESULT
        else route.tap(result, result.xy(640, 360))
    )
    _safe(page)
    if stage == "14-22" and "升变" in page.text and "开始行动" not in page.text:
        require(
            {"阿米娅", "医疗"} <= _words(page)
            and _words(page) & {"升变解锁", "升变已解锁", "解锁升变"}
            and not any(t in page.text for t in ("消耗", "切换", "选择", "开始行动")),
            "未能确认阿米娅升变通知。",
        )
        page = route.tap(page, page.label({"点击继续", "点击屏幕继续", "关闭"}, _FULL))
        _safe(page)
    cleared = module_navigation.stage_status(page, stage) == "cleared"
    if "开始行动" in page.text:
        verify_detail(page, stage)
        require(
            page.cost(allow_zero=f["sanity"] == 0) == f["sanity"]
            and not _words(page) & {"未通关", "首通奖励未领取"},
            "关卡结算后费用或通关状态不符。",
        )
    else:
        require(cleared, "未核实结算后的关卡入口。")
    require(stars == 3 or cleared, "无评级结算后未在地图核实通关状态。")
    after, cap = page.sanity()
    require(after == f["before"] - f["sanity"] and cap == capacity, "关卡结算后理智差额不符。")
    return page, after


def run(route, page, facts, node, choice, submit):
    """Submit once and return evidence for the caller's final UID verification."""
    stage = facts["stage"]
    p = route.s.account.autopilot.daily
    tutorial = node["type"] == "tutorial"
    scripted = (
        choice is None
        and stage == "14-22"
        and node["type"] == "fixed"
        and node["cost"] == 0
        and facts.get("unlock_role") == "MEDIC"
        and "MEDIC" in p.module_unlock_roles
        and p.module_switch_form
    )
    require(
        p.module_push
        and (tutorial and p.module_tutorial or node["type"] == "fixed" and p.module_fixed)
        and facts["stage_id"] == node["id"]
        and (tutorial or choice or scripted),
        "未授权教学或固定编队作战，或未找到匹配的预设作业。",
    )
    page, before, cap, cost = _entry(route, page, stage, node)
    facts.update(
        method="preset" if choice else "scripted" if scripted else "guided",
        cost=0,
        before=before,
        sanity=cost,
        difficulty="normal",
        first=True,
    )
    go = page.label({"开始行动"}, (850, 575, 1280, 720))
    if choice:
        meta, data = choice
        require(
            meta.get("team") and hashlib.sha256(data).hexdigest() == meta.get("sha256"),
            "预设编队作业与演练不一致。",
        )
        facts["copilot"] = meta
        team = route.tap(page, go)
        _preset(team, facts, cap)
        copilot.run_copilot(
            route.s,
            stage,
            lambda: _preset(route.read(), facts, cap),
            job_data=data,
            formation=False,
            submit=submit,
        )
    else:
        # Inline tutorials and 14-22 can bypass squad selection and start immediately.
        submit()
        route.s.tap(page.frame, *go, wait=2)
    result, stars = _watch(route, facts, cap, tutorial)
    page, after = _return(route, result, facts, cap, stars)
    evidence = {"after": after, "stars": stars, "cleared": True}
    if choice:
        evidence["job_sha256"] = meta["sha256"]
    return page, evidence
