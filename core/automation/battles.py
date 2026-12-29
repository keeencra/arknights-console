"""Guarded event-stage and security-service delegation workflows for the Chinese UI."""

from __future__ import annotations

import re

from PIL import Image, ImageStat

from core.automation.copilot import run_copilot
from core.automation.ledger import game_label as _norm
from core.automation.session import ActionBlocked, Frame, LiveSession, event_labels, terminal_button
from core.services.game_progress import recognize

_STAGE = re.compile(r"(?<![A-Z0-9-])[A-Z][A-Z0-9]{0,7}-(?:EX-|S-)?[0-9]{1,3}(?![A-Z0-9#-])")
_BATTLE_CODE = re.compile(r"(?<![A-Z0-9-])(?:[A-Z0-9]{1,8}-(?:EX-|HX-|S-|TR-)?[0-9]{1,3}|PR-[A-D]-[12])(?![A-Z0-9#-])")
_STOP_WORDS = (
    "理智不足",
    "恢复理智",
    "理智恢复",
    "使用药剂",
    "是否花费",
    "消耗源石",
    "使用至纯源石",
    "消耗至纯源石",
    "源石恢复",
    "碎石",
    "购买理智",
    "重新登录",
    "返回标题界面",
    "连接中断",
    "作战失败",
    "代理指挥失误",
)
_SECTIONS = {
    "normal": ("普通关卡", "普通作战", "活动关卡", "主线关卡"),
    "ex": ("EX关卡", "EX作战", "绝境作战"),
    "s": ("S关卡", "S作战"),
}


def _capture(session: LiveSession, *, allow_defeat=False) -> Frame:
    frame = session.capture()
    for reason in _STOP_WORDS:
        if allow_defeat and reason == "作战失败":
            continue
        if reason in frame.text:
            raise ActionBlocked(f"发现「{reason}」，停止操作，不确认任何恢复或重试提示。")
    return frame


def _locate(
    frame: Frame, labels: tuple[str, ...], *, lower: float = 0.0, right: float = 0.0
) -> tuple[int, int] | None:
    hits = []
    for line in frame.lines:
        if _norm(line["text"]) not in labels:
            continue
        x, y = int(line["x"] + line["w"] / 2), int(line["y"] + line["h"] / 2)
        if x >= right * frame.image.width and y >= lower * frame.image.height:
            hits.append((x, y))
    if len(hits) > 1:
        raise ActionBlocked(f"画面中有多个「{labels[0]}」，无法确定点击目标。")
    return hits[0] if hits else None


def _button(frame: Frame, *labels: str, lower: float = 0, right: float = 0) -> tuple[int, int]:
    point = _locate(frame, labels, lower=lower, right=right)
    if point is None:
        raise ActionBlocked(f"未定位「{labels[0]}」，停止操作。")
    return point


def _terminal(session: LiveSession) -> Frame:
    home = session.home()
    session.tap(home, *terminal_button(home), wait=2.5)
    frame = _capture(session)
    markers = ("常态事务", "主题曲", "资源收集", "活动已开放")
    if getattr(session, "step", None) == "module_training":
        markers += ("曲谱", "插曲", "别传")
    if not any(word in frame.text for word in markers):
        raise ActionBlocked("未确认游戏终端页。")
    if hasattr(session, "observe_progress") and "剿灭" in frame.text:
        counter = recognize(frame.lines).get("annihilation")
        if counter is not None:
            session.observe_progress({"annihilation": counter}, "游戏终端")
    return frame


def scan_event_progress(session: LiveSession) -> str:
    """Explicit, navigation-only inspection of visible mission and medal pages."""
    policy = session.account.autopilot
    name = _norm(policy.event_name)
    if not name or not policy.allow_event_clear or policy.event_clear_mode == "off":
        raise ActionBlocked("未授权进入指定活动。")
    summary = []
    for kind, labels in (
        ("missions", ("活动任务", "任务列表")),
        ("medals", ("蚀刻章套组", "蚀刻章", "蚀亥刂章套组", "蚀亥刂章")),
    ):
        terminal = _terminal(session)
        session.tap(terminal, *_button(terminal, *event_labels(name)), wait=2)
        hub = _capture(session)
        if not any(_norm(r["text"]) in event_labels(name) for r in hub.lines):
            raise ActionBlocked("未核实活动主页名称，停止识别。")
        if any(t in hub.text for t in ("确认", "购买数量", "结算中", "活动已结束")):
            raise ActionBlocked("活动页存在弹窗或已结束，未进入任务页。")
        location = _locate(hub, labels)
        if not location:
            summary.append(labels[0] + "入口未识别")
            continue
        session.tap(hub, *location, wait=2)
        page = _capture(session)
        if (page.text == hub.text or not any(_norm(r["text"]) in labels for r in page.lines)
                or any(t in page.text for t in ("确认", "购买数量", "结算中", "活动已结束"))):
            raise ActionBlocked("任务或蚀刻章页面未核实。")
        values = recognize(page.lines).get(kind)
        if values:
            session.observe_progress({kind: values}, labels[0])
            summary.append(f"任务 {len(values)} 条" if kind == "missions" else
                           f"蚀刻章 {values['obtained']} / {values['total']}")
        else:
            summary.append(labels[0] + "进度待核实")
    session.home()
    return " · ".join(summary)


def _tier(stage: str) -> str:
    return "ex" if "-EX-" in stage else "s" if "-S-" in stage else "normal"


def _check_detail(frame: Frame, stage: str) -> None:
    w, h = frame.image.size
    codes = {
        code
        for row in frame.lines
        if row["x"] >= w * 0.58 and row["y"] <= h * 0.30
        for code in _BATTLE_CODE.findall(_norm(row["text"]))
    }
    if codes != {stage} or "开始行动" not in frame.text:
        raise ActionBlocked(f"未能唯一核对 {stage} 的详情标题及开始按钮。")
    # The bottom button names the mode the game would switch TO.
    if _locate(frame, ("普通模式",), lower=0.74) or "突袭条件" in frame.text:
        raise ActionBlocked("当前可能是突袭难度，本次仅允许普通难度。")
    if (_tier(stage) != "normal" or "-HX-" in stage) and not _locate(frame, ("突袭模式",), lower=0.74):
        raise ActionBlocked(f"未确认 {stage} 的普通难度。")


def _enter_stage(session: LiveSession, stage: str, *, event_name: str | None = None, zone: str = "") -> Frame:
    if zone and (
        not event_name or not re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9·“”、，！？_\-]{1,48}", zone)
        or any(word in zone for word in ("确认", "取消", "领取", "兑换", "商店", "购买", "支付", "招募", "寻访"))
    ):
        raise ActionBlocked("活动分区名称不明确，未进入关卡。")
    terminal = _terminal(session)
    policy = session.account.autopilot
    event = _norm(policy.event_name if event_name is None else event_name)
    event_button = _button(terminal, *event_labels(event))
    session.tap(terminal, *event_button, wait=2.5)
    frame = _capture(session)
    # A quoted shop replay or direct drop must originate in the named activity.
    if event_name is not None and not _locate(frame, event_labels(event)):
        raise ActionBlocked("未在活动主页核实目标活动名称。")
    prefix, num = stage.rsplit("-", 1)
    tier = _tier(stage)
    custom = zone or (policy.event_sections.get(tier) if event == _norm(policy.event_name) else None)
    sections = (_norm(custom),) if custom else _SECTIONS[tier]
    for attempt in range(7):
        if event_name is not None and any(
            t in frame.text for t in ("确认", "取消", "关卡未开放", "作战已结束", "活动已结束", "未解锁")
        ):
            raise ActionBlocked("活动关卡未开放或出现未核实的弹窗。")
        if "开始行动" in frame.text:
            _check_detail(frame, stage)
            return frame
        if any(word in frame.text for word in ("关卡未开放", "作战已结束", "活动已结束")):
            raise ActionBlocked("目标活动或关卡未开放。")
        point = _locate(frame, (stage,))
        if point:
            session.tap(frame, *point, wait=2)
            detail = _capture(session)
            _check_detail(detail, stage)
            return detail
        nearby = [
            int(code.rsplit("-", 1)[1])
            for row in frame.lines
            if _STAGE.fullmatch(code := _norm(row["text"])) and code.rsplit("-", 1)[0] == prefix
        ]
        if attempt == 0 and not nearby:
            if event not in _norm(frame.text) and not any(
                marker in frame.text for marker in ("查看蚀刻章套组", "干员信赖", "作战结束时间")
            ):
                raise ActionBlocked("未核对目标活动首页。")
            session.tap(frame, *_button(frame, *sections), wait=2)
        elif nearby and attempt < 6:
            x1, x2 = (0.78, 0.24) if int(num) > max(nearby) else (0.24, 0.78)
            w, h = frame.image.size
            session.swipe(frame, int(w * x1), h // 2, int(w * x2), h // 2, wait=1.5)
        else:
            break
        frame = _capture(session)
    raise ActionBlocked(f"未找到 {stage}，请检查活动名称和分区。")


def _proxy_checked(frame: Frame) -> bool:
    # Only test this region after verifying the detail page and proxy control.
    patch = frame.image.convert("L").resize((800, 450)).crop((652, 358, 776, 385))
    return ImageStat.Stat(patch).mean[0] >= 115


def _single_run(frame: Frame) -> None:
    modes = r"(?:连续代理|连续作战|代理次数|代理指挥|行动次数|连续行动)"
    # OCR order can put the top-right sanity counter immediately after the proxy label.
    prompt = "".join(
        _norm(row["text"]) for row in frame.lines
        if not (row["x"] >= 0.80 * frame.image.width and row["y"] < 0.12 * frame.image.height
                and re.fullmatch(r"(?:理智)?[0-9]{1,3}/[0-9]{1,3}", _norm(row["text"])))
    )
    if re.search(rf"{modes}[:×X*]?(?:[2-9]|\d{{2,}})|(?:[2-9]|\d{{2,}})次{modes}", prompt):
        raise ActionBlocked("检测到多次代理，请先切回单次代理。")


def _copilot_detail(frame: Frame, stage: str) -> None:
    _check_detail(frame, stage)
    _single_run(frame)
    # Keep auto-deploy OFF when executing a fresh formation with MAA.
    if _locate(frame, ("代理指挥",), lower=0.70, right=0.60) and _proxy_checked(frame):
        raise ActionBlocked("当前已勾选代理，请取消后再使用首通作业。")


def proxy_button(frame: Frame, stage: str):
    """Check that auto-deploy is available without changing the selection."""
    _check_detail(frame, stage)
    if any(key in frame.text for key in ("未解锁", "无法代理", "无法使用代理", "代理指挥不可用")):
        raise ActionBlocked(f"{stage} 尚未开放代理，请配置首通作业。")
    return _button(frame, "代理指挥", lower=0.70, right=0.60)


def proxy_ready(session: LiveSession, frame: Frame, stage: str) -> Frame:
    for attempt in range(2):
        proxy = proxy_button(frame, stage)
        if _proxy_checked(frame):
            break
        if attempt:
            raise ActionBlocked(f"无法核对 {stage} 已勾选代理指挥。")
        session.tap(frame, *proxy)
        frame = _capture(session)
    _single_run(frame)
    return frame


def locked_squad(session: LiveSession, frame: Frame, stage: str) -> tuple[Frame, tuple[int, int]]:
    session.tap(frame, *_button(frame, "开始行动", lower=0.80, right=0.67), wait=2)
    team = _capture(session)
    if "本次行动配置不可更改" not in team.text or "快捷编队" in team.text:
        raise ActionBlocked("未进入锁定的代理编队，拒绝开始战斗。")
    _single_run(team)
    codes = {code for row in team.lines for code in _BATTLE_CODE.findall(_norm(row["text"]))}
    if codes and codes != {stage}:
        raise ActionBlocked("代理编队的关卡编号不符。")
    return team, _button(team, "开始行动", "开始", lower=0.50, right=0.65)


def _proxy(session: LiveSession, frame: Frame, stage: str) -> None:
    team, go = locked_squad(session, proxy_ready(session, frame, stage), stage)
    session.begin(stage, {"method": "auto_deploy", "difficulty": "normal"})
    session.tap(team, *go, wait=4)


def _three_stars(image: Image.Image) -> bool:
    # Verify each blue medal and reject monochrome/solid backgrounds between the medals.
    sample = image.convert("RGB").resize((800, 450))

    def blue(x: int, half_width: int) -> float:
        patch = sample.crop((x - half_width, 186, x + half_width, 216))
        pixels = patch.getcolors(patch.width * patch.height) or []
        return sum(n for n, (r, g, b) in pixels if b > 160 and g > 145 and r < 100) / (
            patch.width * patch.height
        )

    return all(blue(x, 14) >= 0.50 for x in (62, 108, 154)) and all(
        blue(x, 3) < 0.30 for x in (85, 131)
    )


def three_star_result(session: LiveSession, stage: str, *, allow_defeat=False) -> Frame:
    for _ in range(60):
        frame = _capture(session,allow_defeat=True) if allow_defeat else _capture(session)
        if allow_defeat and "作战失败" in frame.text:
            return frame
        if any(
            word in _norm(frame.text)
            for word in ("行动结束", "作战完成", "MISSIONRESULTS", "可以使用代理指挥")
        ):
            w, h = frame.image.size
            codes = {
                code
                for row in frame.lines
                if row["x"] < w * 0.50 and row["y"] < h * 0.35
                for code in _BATTLE_CODE.findall(_norm(row["text"]))
            }
            if (
                codes != {stage}
                or any(word in frame.text for word in ("开始行动", "敌方情报", "突袭模式"))
                or not _three_stars(frame.image)
            ):
                raise ActionBlocked(f"{stage} 结算标题或三星标记不符，请人工核实。")
            return frame
        if "开始行动" in frame.text and "代理指挥" in frame.text:
            raise ActionBlocked("战斗已返回关卡页但未确认结算。")
        session.wait(8)
    raise ActionBlocked(f"{stage} 等待结算超时。")


def _settle(session: LiveSession, stage: str) -> None:
    frame = three_star_result(session, stage)
    session.verified({"stage": stage, "stars": 3, "difficulty": "normal"})
    session.tap(frame, frame.image.width // 2, frame.image.height // 2, wait=2)


def _rotation_battle(session: LiveSession, detail: Frame, stage: str) -> bool:
    """Require the same single-run and reserve checks as the daily sanity planner."""
    from core.automation.sanity_policy import affordable
    from core.automation.sanity_screen import CombatScreen, inputs, verify_detail

    digest, templates = inputs(session.account, session.step)
    if digest != session.daily_digest:
        raise ActionBlocked("活动理智识别模板已变化，请重新演练。")
    policy = session.account.autopilot
    page = CombatScreen(detail, templates)
    verify_detail(page, stage)
    before, capacity = page.sanity()
    cost = page.cost()
    if cost > policy.daily.sanity_cost_limit:
        raise ActionBlocked("活动关卡理智费用超过单次上限。")
    if not affordable(policy.daily, session.step, before, cost):
        return False

    def recheck(frame):
        fresh = CombatScreen(frame, templates)
        verify_detail(fresh, stage)
        if fresh.sanity() != (before, capacity) or fresh.cost() != cost:
            raise ActionBlocked("活动关卡的理智或费用发生变化。")
        return fresh

    if policy.copilot_dir and session.step == "event_clear":
        if stage not in session.jobs:
            raise ActionBlocked("缺少已演练的活动作业。")
        _copilot_detail(detail, stage)
        run_copilot(session, stage, lambda: _copilot_detail(recheck(_capture(session)).frame, stage))
    else:
        ready = recheck(proxy_ready(session, detail, stage))
        ready.single((925, 555, 1065, 640), r"[×X*]?1次?", "单次代理倍率")
        team, go = locked_squad(session, ready.frame, stage)
        CombatScreen(team, templates).check_bill(before, capacity, cost)
        session.begin(stage, {"method": "auto_deploy", "difficulty": "normal",
                              "before": before, "cost": cost, "quantity": 1})
        session.tap(team, *go, wait=4)
    result = three_star_result(session, stage)
    session.tap(result, result.image.width // 2, result.image.height // 2, wait=2)
    after = CombatScreen(_capture(session), templates)
    verify_detail(after, stage)
    if after.cost() != cost or after.sanity() != (before - cost, capacity):
        raise ActionBlocked("活动作战后理智差额或单场费用不符，待人工核实。")
    session.verified({"stage": stage, "stars": 3, "difficulty": "normal",
                      "before": before, "after": before - cost, "cost": cost, "quantity": 1})
    return True


def event_clear(session: LiveSession) -> str:
    """Run only the previewed stages. Never resubmit a failed or ambiguous battle."""
    policy = session.account.autopilot
    if not policy.enabled or not policy.allow_event_clear or policy.event_clear_mode == "off":
        raise ActionBlocked("未授权活动推图。")
    if not session.stages or not policy.event_name.strip():
        raise ActionBlocked("未指定活动及待推关卡。")
    allowed = {s.strip().upper() for s in policy.event_stages}
    done: list[str] = []
    stages = session.stages
    rotation = getattr(session, "rotation_event", None)
    farm = rotation and session.step == "event_farm"
    if rotation:
        from core.automation.event_rotation import beijing
        start = beijing(policy.event_rotation.starts_at)
        if farm:
            usage = session.ledger.event_usage(session.account)
            left = min(policy.event_rotation.farm_runs - usage["runs"],
                       rotation["farm_runs"] - session.verified_count)
            stages = stages * max(0, left)
        else:
            remaining = session.ledger.stages(session.account, start=start)
            stages = [stage for stage in stages if stage in remaining]
    for stage in stages:
        if not session.remaining:
            break
        if farm and stage not in session.ledger.farmable(session.account, start):
            return f"{stage} 已核实 {session.verified_count} 场，本期暂无三星凭据或今日活动作战已达上限。"
        if (
            (stage in done and not farm)
            or not _STAGE.fullmatch(stage)
            or stage not in allowed
            or _tier(stage) not in policy.event_clear_tiers
        ):
            raise ActionBlocked("关卡编号、分区或待推列表不符。")
        session.log(f"正在核对 {stage} 普通难度。")
        detail = _enter_stage(session, stage)
        if hasattr(session, "observe_progress"):
            first = recognize(detail.lines, detail=stage).get("first", {stage: "unknown"})
            session.observe_progress({"first": first}, "关卡详情")
            if session.step == "event_farm" and first[stage] == "unclaimed":
                raise ActionBlocked("关卡仍显示首次掉落，与补货通关凭据冲突。")
            if session.first_only and first[stage] in ("claimed", "cleared"):
                return f"{stage} 详情显示已通关或首通奖励已领取，跳过本关。"
        if rotation:
            if not _rotation_battle(session, detail, stage):
                return f"已核实 {session.verified_count} 场，保留理智后不足以执行 {stage}，停止活动作战。"
        elif policy.copilot_dir and getattr(session, "step", "") != "event_farm":
            if not session.jobs.get(stage):
                raise ActionBlocked(f"缺少已演练的 {stage} 作业。")
            _copilot_detail(detail, stage)
            run_copilot(session, stage, lambda s=stage: _copilot_detail(_capture(session), s))
        else:
            _proxy(session, detail, stage)
        if not rotation:
            _settle(session, stage)
        done.append(stage)
    if farm:
        return f"{session.stages[0]} 活动刷材料已核实三星 {session.verified_count} 场。"
    if rotation and not stages:
        return "已按本期回执排除完成关卡。"
    return f"已核实三星通关 {'、'.join(done)}。" if done else "本轮动作额度已用尽。"


def _ratio(frame: Frame, cap: int) -> int:
    hits = [
        int(num)
        for row in frame.lines
        for num in re.findall(rf"(?<!\d)(\d{{1,2}})/{cap}(?!\d)", _norm(row["text"]))
    ]
    if len(hits) != 1 or hits[0] > cap:
        raise ActionBlocked("保全周期进度读数不完整或冲突。")
    return hits[0]


def _progress(frame: Frame, name: str) -> tuple[int, int]:
    if (
        not _locate(frame, (name,))
        or not all(word in frame.text for word in ("周期清理记录", "全权委托"))
        or any(
            word in frame.text
            for word in ("演练", "训练场", "教学", "助战", "确认使用", "解锁全权委托")
        )
    ):
        raise ActionBlocked("保全地图、委托资格或周期信息不符。")
    _button(frame, "保全作战", "开始保全", lower=0.75, right=0.65)

    if _ratio(frame, 6) < 1:
        raise ActionBlocked("本周期未核实已通关楼层，不能使用全权委托。")
    return _ratio(frame, 60), _ratio(frame, 24)


def _delegation_checked(frame: Frame) -> bool:
    patch = frame.image.convert("L").resize((1920, 1080)).crop((1540, 871, 1552, 883))
    return sum(patch.histogram()[171:]) >= 32


def _confirm_card(frame: Frame) -> tuple[int, int]:
    required = ("确认使用2张常态事务代理卡", "保全派驻全权委托", "取消", "预计可获得")
    if (
        frame.text.count("确认使用") != 1
        or not all(word in frame.text for word in required)
        or any(
            word in frame.text
            for word in ("不足", "购买", "兑换", "源石", "理智", "充值", "补充", "获取途径")
        )
    ):
        raise ActionBlocked("未确认仅消耗两张常态事务代理卡，已停止。")
    patch = frame.image.convert("RGB").resize((720, 405)).crop((588, 355, 690, 385))
    colors = patch.getcolors(patch.width * patch.height) or []
    blue = sum(n for n, (r, g, b) in colors if b - r > 90 and g > 95)
    if blue < 0.6 * patch.width * patch.height:
        raise ActionBlocked("委托确认按钮未处于可用状态。")
    return round(frame.image.width * 0.888), round(frame.image.height * 0.913)


def _enter_sss(session: LiveSession) -> tuple[str, Frame, tuple[int, int]]:
    policy = session.account.autopilot
    name = _norm(policy.sss_map)
    if not policy.enabled or not policy.allow_sss or not name or session.remaining < 1:
        raise ActionBlocked("未授权指定保全地图或本轮额度不足。")
    terminal = _terminal(session)
    session.tap(terminal, *_button(terminal, "常态事务"), wait=2)
    affair = _capture(session)
    x, _ = _button(affair, "保全派驻")
    if "常态事务" not in affair.text:
        raise ActionBlocked("未进入常态事务。")
    session.tap(affair, x, int(affair.image.height * 0.80), wait=3)
    detail = _capture(session)
    if "周期任务" in detail.text and "全权委托" not in detail.text:
        session.tap(detail, *_button(detail, name), wait=2)
        detail = _capture(session)
    before = _progress(detail, name)
    if (
        re.search(r"/(?:60|24)(?!\d)", _norm(affair.text))
        and (_ratio(affair, 60), _ratio(affair, 24)) != before
    ):
        raise ActionBlocked("常态事务与保全地图的报酬进度不一致。")
    if hasattr(session, "observe_progress"):
        last = session.observations.get("sss")
        if last and (last["strip"], last["device"]) != before:
            raise ActionBlocked("当前保全进度与上次委托结算不符，停止连续委托。")
        session.observe_progress({"sss": {"strip": before[0], "device": before[1]}}, "保全详情")
    return name, detail, before


def scan_sss_progress(session: LiveSession) -> str:
    name, _, before = _enter_sss(session)
    session.home()
    return f"{name} 保全报酬 {before[0]}/60、{before[1]}/24，未委托。"


def sss_delegate(session: LiveSession) -> str:
    name, detail, before = _enter_sss(session)
    if before == (60, 24):
        return "两项保全报酬都已领满，无需委托。"
    if not _delegation_checked(detail):
        session.tap(detail, *_button(detail, "全权委托", lower=0.65, right=0.60))
    ready = _capture(session)
    if _progress(ready, name) != before or not _delegation_checked(ready):
        raise ActionBlocked("保全进度已变更或未勾选全权委托。")
    session.tap(ready, *_button(ready, "保全作战", "开始保全", lower=0.75, right=0.65), wait=2)
    prompt = _capture(session)
    confirm = _confirm_card(prompt)
    session.begin(name, {"cards": 2, "strip": before[0], "device": before[1]})
    session.tap(prompt, *confirm, wait=4)
    advanced = False
    for _ in range(18):
        result = _capture(session)
        if "确认使用" in result.text:
            raise ActionBlocked("仍在委托确认页，不重复提交。")
        if "全权委托" in result.text:
            after = _progress(result, name)
            if after == before or after[0] < before[0] or after[1] < before[1]:
                raise ActionBlocked("委托后两项报酬未核实增长，请人工核对。")
            session.verified({"map": name, "cards": 2, "strip": after[0], "device": after[1]})
            if hasattr(session, "observe_progress"):
                session.observe_progress({"sss": {"strip": after[0], "device": after[1]}}, "保全结算")
            return f"{name} 已委托一次，报酬从 {before[0]}/60、{before[1]}/24 增至 {after[0]}/60、{after[1]}/24。"
        if not advanced and (
            "保全作战完成" in result.text
            or ("清理进度" in result.text and "完成时间" in result.text)
        ):
            session.tap(result, result.image.width // 2, int(result.image.height * 0.92), wait=2)
            advanced = True
        else:
            session.wait(2)
    raise ActionBlocked("保全委托结算超时，请人工核对。")
