"""Run the confirmed daily combat rows without invoking MAA or a generic recovery dialog."""

from __future__ import annotations

import re

from core.automation import (
    activity_policy,
    battles,
    depot,
    growth_calendar,
    material_policy,
    sanity_policy,
)
from core.automation.sanity_screen import (
    RESOURCE,
    SANITY,
    CombatScreen,
    StageClosed,
    check_resource_closure,
    inputs,
    verify_detail,
)
from core.automation.session import ActionBlocked, LiveSession
from core.automation.shop_screen import require
from core.planners.monthly_card import game_date
from core.services.game_progress import recognize

TERMINAL = ("常态事务", "主题曲", "资源收集", "活动已开放")


def _activity_replay(page, stage):
    first = recognize(page.frame.lines, detail=stage).get("first", {}).get(stage)
    require(
        first in ("claimed", "cleared")
        and "首次掉落" not in page.text.replace("首次掉落已领取", "")
        and not any(t in page.text for t in (
            "未通关", "未开放", "未解锁", "已关闭", "开放时间已过", "活动已结束", "首通奖励未领取",
        )),
        "未核实活动普通关已通关且仍开放，停止刷取。"
    )
    battles.proxy_button(page.frame, stage)


class StageRoute:
    """Single normal-stage replay, with callers responsible for claims and receipts."""

    def __init__(self, session, templates):
        self.s = session
        self.templates = templates

    def read(self, *, bill=False):
        return CombatScreen(battles._capture(self.s), self.templates, bill=bill)

    def tap(self, page, point, *, bill=False):
        self.s.tap(page.frame, *point, wait=2)
        return self.read(bill=bill)

    def terminal(self):
        return CombatScreen(battles._terminal(self.s), self.templates)

    def enter(self, stage):
        page = self.terminal()
        prefix, number = stage.rsplit("-", 1)
        recent = (990, 480, 1280, 610)
        if any(t == stage for t, _, _ in page.inside(recent)):
            page = self.tap(page, page.label({stage}, recent))
        elif prefix in RESOURCE:
            page = self.tap(page, page.control("StageResource"))
            title = RESOURCE[prefix]
            if not any(t.startswith(title) for t, _, _ in page.words) and prefix.startswith("PR-"):
                page = self.tap(page, page.label({"芯片搜索"}, (0, 0, 1280, 720)))
            check_resource_closure(page, stage)
            page = self.tap(page, page.label({title}, (0, 55, 1280, 680)))
        elif "StageTheme" in self.templates:
            page = self.tap(page, page.control("StageTheme"))
            name = prefix.removeprefix("S").zfill(2) + "@EnterEpisodeNew"
            for _ in range(12):
                score, box = page.match(name, region=(0, 0, 1280, 720))
                if score >= 0.88:
                    page = self.tap(page, page.point(box))
                    break
                require(
                    any(t in page.text for t in ("主题曲", "乐章收录", "前往章节")),
                    "无法核实主题曲章节列表。",
                )
                self.s.swipe(page.frame, *page.xy(1240, 580), *page.xy(1240, 120), wait=1.3)
                page = self.read()
            else:
                raise ActionBlocked("未找到目标章节。")
            page = self.tap(page, page.label({"前往章节"}, (970, 540, 1280, 700)))
        else:
            raise ActionBlocked(f"请先将 {stage} 设为终端上一次作战。")

        for attempt in range(8):
            if "开始行动" in page.text:
                verify_detail(page, stage)
                return page
            check_resource_closure(page, stage)
            require(
                not any(w in page.text for w in ("未开放", "未解锁", "活动已结束")),
                "关卡未开放或未解锁。",
            )
            if any(t == stage for t, _, _ in page.words):
                page = self.tap(page, page.label({stage}, (0, 72, 1280, 690)))
                verify_detail(page, stage)
                return page
            nearby = [
                int(t.rsplit("-", 1)[1])
                for t, _, _ in page.words
                if re.fullmatch(re.escape(prefix) + r"-[0-9]{1,3}", t)
            ]
            if not nearby or attempt == 7:
                break
            a, b = (1000, 300) if int(number) > max(nearby) else (300, 1000)
            self.s.swipe(page.frame, *page.xy(a, 370), *page.xy(b, 370), wait=1.4)
            page = self.read()
        raise ActionBlocked(f"未在同一分区找到 {stage}，不改刷其他关卡。")

    def proxy(self, page, stage, before, capacity, cost, *, activity=False):
        ready = CombatScreen(battles.proxy_ready(self.s, page.frame, stage), self.templates)
        verify_detail(ready, stage)
        if activity and ready.frame is not page.frame:
            _activity_replay(ready, stage)
        ready.single((925, 555, 1065, 640), r"[×X*]?1次?", "单次代理倍率")
        require(ready.sanity() == (before, capacity) and ready.cost(allow_zero=cost == 0) == cost,
                "勾选代理后理智或费用变化。")
        team, go = battles.locked_squad(self.s, ready.frame, stage)
        CombatScreen(team, self.templates).check_bill(before, capacity, cost)
        return team, go

    def result(self, team, go, stage, capacity, cost):
        self.s.tap(team, *go, wait=4)
        result = CombatScreen(battles.three_star_result(self.s, stage), self.templates)
        page = self.tap(result, result.xy(640, 360))
        verify_detail(page, stage)
        after, cap = page.sanity()
        require(cap == capacity and page.cost(allow_zero=cost == 0) == cost, "战后理智上限或单场费用变化。")
        return page, after


class Combat(StageRoute):
    def __init__(self, s: LiveSession):
        self.p = s.account.autopilot.daily
        self.step = s.step
        self.day = game_date()
        self.demand = s.step == material_policy.FARM and self.p.by_demand()
        if self.demand:
            templates, self.icons, self.choices, self.supply = depot.prepare(s)
            self.digest = s.daily_digest
        else:
            self.digest, templates = inputs(s.account, s.step)
        super().__init__(s, templates)
        require(self.digest == s.daily_digest, "作战识别模板已变化，请重新演练。")
        u = s.ledger.daily_usage(s.account, self.day)["combat"]
        # A recovered task retains its verified counter. Its quota already excludes those runs.
        self.limit = s.verified_count + sanity_policy.remaining(self.p, s.step, u)

    def ready(self):
        return (
            self.s.remaining
            and self.s.verified_count < self.limit
            and not self.s.finish_requested()
        )

    def begin(self, target, before, **facts):
        require(self.ready(), "已到本次执行上限或收到结束请求。")
        self.s.begin(
            target,
            dict(templates=self.digest, game_day=self.day, before=before, quantity=1, **facts),
        )

    def farm(self, stage, *, choice=None, token=None):
        activity = isinstance(choice, dict) and "activity_id" in choice
        link = {}
        if activity:
            require(
                self.demand and choice.get("stage") == stage and token
                and activity_policy.stage_id(self.p, stage, choice["activity_id"]),
                "未核实本号的限时活动补缺授权或仓库记录。",
            )
            zone = activity_policy.check_stage(self.s, choice)
            frame = battles._enter_stage(self.s, stage, event_name=choice["event"], zone=zone)
            page = CombatScreen(frame, self.templates)
            link = {"activity_id": choice["activity_id"]}
        else:
            if self.demand:
                require(
                    choice in self.choices and choice["stage"] == stage
                    and material_policy.allowed_stage(self.p, stage),
                    "关卡不在本号已核实的补缺清单内。",
                )
                require(growth_calendar.stage_open(self.s, stage), "关卡开放时间发生变化，暂停开战。")
            page = self.enter(stage)
        reason = "达到次数或本批额度"
        while self.ready():
            verify_detail(page, stage)
            if activity:
                _activity_replay(page, stage)
            before, capacity = page.sanity()
            cost = page.cost()
            if choice:
                require(cost == choice["cost"], "实际理智费用与材料关预设不一致，未开战。")
                if getattr(self.s, "growth_timed", False):
                    from core.automation import growth_schedule

                    self.s.ledger.observe_growth_energy(self.s.account, before, capacity)
                    if growth_schedule.check_detail(self.s, self.supply, self.choices, token, stage):
                        return self.s.growth_wait["reason"] + "。"
            require(cost <= self.p.sanity_cost_limit, "关卡理智消耗超过单次上限。")
            if not sanity_policy.affordable(self.p, self.step, before, cost):
                if self.p.growth_sanity and self.demand:
                    from core.automation.growth_rest import recovery

                    if activity:
                        require(activity_policy.check_stage(self.s, choice) == zone, "活动分区已变化，暂停用药。")
                    elif self.p.expiring_medicine:
                        battles.proxy_button(page.frame, stage)
                    recovery(self.s, before, capacity, cost, source=self.step, stage=stage,
                             origin={"scan": token, "templates": self.digest, **link})
                reason = f"当前 {before} 理智，保留 {self.p.sanity_reserve} 后不足 {cost}"
                break
            team, go = self.proxy(page, stage, before, capacity, cost, activity=activity)
            if activity:
                require(activity_policy.check_stage(self.s, choice) == zone, "活动分区已变化，暂停开战。")
            self.begin(stage, before, cost=cost, method="auto_deploy", difficulty="normal",
                       **({"scan": token, **link} if choice else {}))
            page, after = self.result(team, go, stage, capacity, cost)
            self.s.verified(
                {"stage": stage, "stars": 3, "difficulty": "normal", "after": after, "quantity": 1}
            )
            if choice:
                return f"{stage} 核实三星，消耗 {cost} 理智。"
        return f"{stage} 核实三星 {self.s.verified_count} 场。{reason}。"

    def replenish(self):
        # No projected drops. Each receipt commits the battle independently of the next scan.
        while True:
            token, report, message = depot.scan(self.s, self.templates, self.icons, self.choices, self.supply)
            choice = report["choice"]
            if not choice or not self.ready():
                if choice:
                    message += "本轮已停止或达到场次上限。"
                return f"按需刷取核实 {self.s.verified_count} 场。{message}"
            verified = self.s.verified_count
            try:
                result = self.farm(choice["stage"], choice=choice, token=token)
            except StageClosed as exc:
                growth_calendar.observe(self.s, self.day, exc)
                continue
            if self.s.verified_count == verified:
                self.s.home()
                return f"{message}{result}"
            if self.s.finish_requested():
                self.s.home()
                return f"{result}已按请求结束，库存待下次核对。"
            self.s.log(f"[{self.s.account.name}] {result}回仓库复核。")

    def medicine(self):
        terminal = self.terminal()
        before, capacity = terminal.sanity()
        if before >= capacity:
            return "理智已满，跳过临期药。"
        point = terminal.label({f"{before}/{capacity}", f"理智{before}/{capacity}"}, SANITY)
        self.s.tap(terminal.frame, *point, wait=1.5)
        page = CombatScreen(self.s.capture(medicine_dialog=True), self.templates, bill=True)
        selected = page.medicine(before, capacity, self.p.expiry_hours)
        if selected:
            point, facts = selected
            self.begin(sanity_policy.COMBAT[self.step], before, **facts)
        else:
            # The empty left margin dismisses the positively identified medicine panel.
            point = page.xy(110, 360)
        back = self.tap(page, point)
        require(
            any(t in back.text for t in TERMINAL) and back.match("UseMedicine")[0] < 0.70,
            "用药窗口未关闭或未回到终端。",
        )
        after, cap = back.sanity()
        require(cap == capacity, "理智上限已变化。")
        if not selected:
            require(before == after, "取消预选后理智变化，请检查。")
            return "预选数量、临期时间或恢复量不符合设置，未用药。"
        self.s.verified({"quantity": 1, "closed": True, "after": after})
        return f"核实消耗 1 瓶临期药，理智 {before} → {after}。"

    def annihilation(self):
        terminal = self.terminal()
        weekly, cap = terminal.weekly()
        if weekly == cap:
            return f"本周合成玉已满 {weekly}/{cap}，未用委托卡。"
        page = self.tap(terminal, terminal.weekly_entry())
        while self.ready() and weekly < cap:
            if "委托卡不足" in page.text or "暂无全权委托卡" in page.text:
                break
            active, button = page.delegate()
            if not active:
                page = self.tap(page, button)
                require(page.delegate()[0], "未开启剿灭全权委托。")
            battles._single_run(page.frame)
            before, capacity = page.sanity()
            cost = page.cost()
            require(cost <= 25, "剿灭单次费用异常。")
            if not sanity_policy.affordable(self.p, self.step, before, cost):
                break
            bill = self.tap(
                page, page.label({"开始行动", "开始作战"}, (980, 605, 1280, 710)), bill=True
            )
            bill.check_bill(before, capacity, cost)
            point = bill.delegate_bill()
            self.begin(
                sanity_policy.COMBAT[self.step],
                before,
                method="delegate",
                cards=1,
                cost=cost,
                weekly=weekly,
                cap=cap,
            )
            self.s.tap(bill.frame, *point, wait=4)
            for _ in range(12):
                result = self.read()
                if result.match("EndOfActionAnnihilation")[0] >= 0.87:
                    break
                self.s.wait(2)
            else:
                raise ActionBlocked("未确认剿灭结算，请核实委托卡和进度。")
            earned, limit = result.weekly(result=True)
            page = self.tap(result, result.xy(640, 360))
            after, new_cap = page.sanity()
            require(
                new_cap == capacity
                and any(k in page.text for k in ("开始行动", "开始作战"))
                and page.cost() == cost,
                "未核实委托后的关卡和理智。",
            )
            self.s.verified(
                {"quantity": 1, "delegated": True, "weekly": earned, "cap": limit, "after": after}
            )
            weekly = earned
            value = weekly if cap == 1800 else {"amount": weekly, "limit": cap}
            self.s.observe_progress({"annihilation": value}, "剿灭委托结算")
        return f"核实剿灭委托 {self.s.verified_count} 次，本周合成玉 {weekly}/{cap}。"


def execute_combat(session: LiveSession) -> str:
    run = Combat(session)
    if not run.ready():
        return "本次已无剩余额度或收到结束请求。"
    if run.step == "annihilation":
        summary = run.annihilation()
    elif run.step == "expiring_medicine":
        summary = run.medicine()
    elif run.demand:
        return run.replenish()
    else:
        summary = run.farm(getattr(run.p, sanity_policy.STAGES[run.step]))
    session.home()
    return summary
