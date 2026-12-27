"""Start a single approved formation, then prove the saved replay without starting it."""

import hashlib
import re

from core.automation import battles, copilot
from core.automation.ledger import game_label
from core.automation.sanity_screen import CombatScreen, verify_detail
from core.automation.shop_screen import require
from core.services import module_conditions

_EMPTY = (
    "代理指挥未解锁",
    "尚未解锁代理指挥",
    "暂无代理指挥记录",
    "无代理指挥记录",
    "未解锁代理指挥",
)
_SAVE = ("保存代理指挥记录", "保存代理记录", "保存本次代理指挥")
_REPLACE = ("覆盖代理指挥记录", "更新代理指挥记录", "覆盖原有代理记录", "替换代理指挥记录")
_UPDATED = ("已更新代理指挥记录", "代理指挥记录已更新", "代理指挥记录已覆盖", "已保存代理指挥记录")


def locked(team, templates, names):
    squad = CombatScreen(team, templates)
    for name in names:
        squad.label({game_label(name)}, (0, 65, 1050, 710))
    require("助战" not in squad.text, "编队包含助战，拒绝代理。")
    return squad


def _formation(page, facts, capacity):
    page.label({"快捷编队"}, (0, 0, 1280, 720))
    page.label({"开始行动"}, (820, 350, 1280, 720))
    require(
        not any(
            t in page.text for t in ("本次行动配置不可更改", "已选择助战", "演习开始", "突袭模式")
        ),
        "未确认普通作战的可编辑编队。",
    )
    codes = {code for t, _, _ in page.words for code in battles._BATTLE_CODE.findall(t)}
    require(not codes or codes == {facts["stage"]}, "自动编队关卡不符。")
    battles._single_run(page.frame)
    page.check_bill(facts["before"], capacity, facts["sanity"])


def _enter(route, page, facts, capacity):
    stage = facts["stage"]
    empty = any(t in _EMPTY for t, _, _ in page.words)
    require(
        not empty or not any(t in page.text for t in ("已有代理", "已保存代理", "更新记录")),
        "代理记录状态不一致。",
    )
    require(
        empty or facts["copilot"]["route"]["mode"] == "replace",
        "未确认代理记录为空。未授权覆盖，请核对该关卡的代理设置。",
    )
    facts["previous"] = "empty" if empty else "existing"
    proxy = battles._locate(page.frame, ("代理指挥",), lower=0.70, right=0.60)
    if proxy and battles._proxy_checked(page.frame):
        require(not empty, "代理勾选状态与未解锁提示矛盾。")
        page = route.tap(page, proxy)
        verify_detail(page, stage)
        require(
            page.sanity() == (facts["before"], capacity)
            and page.cost(allow_zero=facts["sanity"] == 0) == facts["sanity"],
            "取消代理后理智或费用变化。",
        )
    battles._copilot_detail(page.frame, stage)
    team = route.tap(page, page.label({"开始行动"}, (850, 575, 1280, 720)))
    _formation(team, facts, capacity)


def _unsuccessful(detail, facts, capacity, reason):
    stage, cost = facts["stage"], facts["sanity"]
    verify_detail(detail, stage)
    expected = facts["before"]
    if reason == "defeat":
        key = "prerequisite_stages" if facts["kind"] == "prerequisite" else "stages"
        info = module_conditions.index()[key].get(stage)
        require(
            info and cost == info["cost"] and 0 <= info["refund"] <= cost, "战败理智返还规则不明。"
        )
        expected -= cost - info["refund"]
    require(
        detail.sanity() == (expected, capacity) and detail.cost(allow_zero=cost == 0) == cost,
        "失败后关卡或理智变化待核实，禁止切换作业。",
    )
    return (
        detail,
        expected,
        {"failure": reason, "recorded": False, "job_sha256": facts["copilot"]["sha256"]},
    )


def _defeat(route, result, facts, capacity):
    labels = {game_label(r["text"]) for r in result.lines}
    stages = {code for t in labels for code in battles._BATTLE_CODE.findall(t)}
    require(
        stages == {facts["stage"]}
        and "作战失败" in labels
        and not battles._three_stars(result.image)
        and not any(
            w in result.text
            for w in (
                "确认",
                "是否",
                "源石",
                "重试",
                "重新开始",
                "代理指挥",
                "作战完成",
                "开始行动",
                "突袭",
                "支付",
                "演习",
                "行动结束",
                "购买",
                "保存",
            )
        ),
        "战败结算或关卡无法确认，禁止切换作业。",
    )
    back = battles._button(result, "返回关卡", "点击任意处继续", "点击屏幕继续", lower=0.6)
    route.s.tap(result, *back, wait=2)
    detail, after, record = _unsuccessful(route.read(), facts, capacity, "defeat")
    counts = {
        (int(m[1]), int(m[2]))
        for label in labels
        if (
            m := re.fullmatch(
                r"(?:已歼灭(?:敌人)?|歼灭数|击杀数):?([0-9]{1,3})/([0-9]{1,3})", label
            )
        )
    }
    if len(counts) == 1:
        killed, total = counts.pop()
        if killed < total == facts["copilot"].get("enemy_total"):
            record["defeated_enemies"] = killed
    return detail, after, record


def _borrowed(result, route, support):
    page = CombatScreen(result, route.templates)
    labels = {t for t, _, _ in page.words}
    named = {t.split(":", 1)[1] for t in labels if t.startswith("助战干员:")}
    positive = {"已使用助战干员", "本次使用助战干员", "使用了助战干员", "本次使用了助战干员"}
    confirmed = any(t.split(",", 1)[0].rstrip("。") in positive for t in labels)
    require(
        (confirmed or named)
        and (not named or named == {game_label(support)})
        and not battles._locate(result, _SAVE + _REPLACE + _UPDATED)
        and not any(
            word in page.text
            for word in (
                "已保存",
                "可以使用代理",
                "未使用助战",
                "未借用",
                "保存失败",
                "是否",
                "覆盖",
                "保留原",
                "更新记录",
                "源石",
                "支付",
                "购买",
                "兑换",
                "消耗理智",
            )
        ),
        "未能核实助战结算或代理状态，停止并保留待核实记录。",
    )
    return route.tap(page, page.xy(640, 360))


def _finish(route, facts, capacity):
    stage, cost = facts["stage"], facts["sanity"]
    allow_failure = facts.get("verify_failure") is True
    result = battles.three_star_result(route.s, stage, allow_defeat=allow_failure)
    if allow_failure and "作战失败" in result.text:
        return _defeat(route, result, facts, capacity)
    replace = facts["previous"] == "existing"
    support = facts["copilot"].get("support")
    button = battles._locate(result, _SAVE + _REPLACE)
    require(
        support
        or not any(
            t in result.text
            for t in ("助战干员", "记录失败", "无法保存", "无法使用代理", "保存失败")
        ),
        "未能生成代理指挥记录。",
    )
    if support:
        page = _borrowed(result, route, support)
    elif button:
        require(
            replace
            or not any(t in result.text for t in ("覆盖", "更新", "替换", "原有记录", "保留原")),
            "未授权覆盖旧代理记录。",
        )
        require(
            not any(t in result.text for t in ("源石", "支付", "购买", "兑换", "消耗理智")),
            "代理记录确认页含有其他消耗。",
        )
        # Only an exact record control on the matching three-star result may be used.
        page = route.tap(CombatScreen(result, route.templates, bill=True), button)
    else:
        screen = CombatScreen(result, route.templates)
        require(
            not replace or any(t in _UPDATED for t, _, _ in screen.words),
            "未核实旧代理记录已更新。",
        )
        require(
            not any(t in screen.text for t in ("保留原", "是否覆盖", "是否保存", "放弃保存")),
            "代理记录选择不明确。",
        )
        page = route.tap(screen, screen.xy(640, 360))
    if (
        stage == "JT8-2"
        and facts.get("unlock_role") == "WARRIOR"
        and "升变" in page.text
        and "开始行动" not in page.text
    ):
        labels = {t for t, _, _ in page.words}
        require(
            {"阿米娅", "近卫"} <= labels
            and labels.intersection({"升变解锁", "升变已解锁", "解锁升变"})
            and not page.popup()
            and not any(t in page.text for t in ("消耗", "切换", "选择", "源石", "支付", "购买")),
            "未能核实近卫升变通知。",
        )
        page = route.tap(page, page.label({"点击继续", "点击屏幕继续", "关闭"}, (0, 0, 1280, 720)))
    verify_detail(page, stage)
    after = facts["before"] - cost
    require(
        page.sanity() == (after, capacity) and page.cost(allow_zero=cost == 0) == cost,
        "作业结算后理智、上限或关卡费用不符。",
    )
    if support:
        require(
            not replace or not any(t in _EMPTY for t, _, _ in page.words), "原代理记录状态不符。"
        )
        return (
            page,
            after,
            {
                "recorded": False,
                "replaced": False,
                "support_request": support,
                "support_used": True,
                "job_sha256": facts["copilot"]["sha256"],
            },
        )
    # Open, inspect and leave the locked squad without touching the battle start button.
    team, _ = route.proxy(page, stage, after, capacity, cost)
    squad = locked(team, route.templates, [name for name, _ in facts["copilot"]["team"]])
    detail = route.tap(squad, squad.back())
    verify_detail(detail, stage)
    require(
        detail.sanity() == (after, capacity) and detail.cost(allow_zero=cost == 0) == cost,
        "查看代理编队后关卡费用或理智发生变化。",
    )
    return (
        detail,
        after,
        {
            "recorded": True,
            "replaced": replace,
            "locked": facts["copilot"]["team"][0][0]
            if facts["kind"] == "prerequisite"
            else facts["name"],
            "job_sha256": facts["copilot"]["sha256"],
        },
    )


def run(route, page, facts, capacity, selection, submit):
    meta, data = selection
    require(hashlib.sha256(data).hexdigest() == meta["sha256"], "作业与演练内容不符。")
    live = None
    if meta.get("plan", {}).get("live"):
        from core.automation.module_live import Director

        live = Director(facts["stage"], meta, data, route.s.account.autopilot.daily)
    facts.update(method="copilot", copilot=meta)
    _enter(route, page, facts, capacity)
    try:
        copilot.run_copilot(
            route.s,
            facts["stage"],
            lambda: _formation(route.read(), facts, capacity),
            job_data=data,
            formation_index=meta["slot"],
            submit=submit,
            **({"live": live} if live else {}),
            **({"support": meta["support"]} if meta.get("support") else {}),
        )
    except copilot.JobRejected:
        if route.s.pending or facts.get("verify_failure") is not True:
            raise
        # Only AsstAppendTask can emit this before the worker's ready/start handshake.
        page = route.read()
        _formation(page, facts, capacity)
        page.back()
        submit()
        page = route.read()
        _formation(page, facts, capacity)
        return _unsuccessful(route.tap(page, page.back()), facts, capacity, "rejected")
    detail, after, evidence = _finish(route, facts, capacity)
    if live:
        evidence["live"] = live.summary()
    return detail, after, evidence
