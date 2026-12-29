"""Run at most one verified preparation step, then re-read the live module task."""

from core.automation import (
    battles,
    module_access,
    module_battle,
    module_forms,
    module_guided,
    module_jobs,
)
from core.automation import module_navigation as navigation
from core.automation.navigator import NAV_HOUSE_BTN
from core.automation.operator_daily import FULL
from core.automation.sanity_screen import CombatScreen, verify_detail
from core.automation.session import ActionBlocked
from core.automation.shop_screen import require
from core.services import module_conditions


class Advanced(Exception):
    """A confirmed step invalidated every previously captured screen."""

    again = True


def home(route, page):
    w, h = page.frame.image.size
    menu = route.tap(page, (round(w * NAV_HOUSE_BTN[0]), round(h * NAV_HOUSE_BTN[1])))
    require("终端" in menu.text or "干员" in menu.text, "未核实返回首页的导航菜单。")
    route.s.tap(menu.frame, *menu.label({"首页", "主页"}, FULL), wait=2)
    route.s.home()


def change_form(s, state, facts, desired, submit, *, original=None):
    restoring = original is not None
    kind = "restore" if restoring else "form"
    p = s.account.autopilot.daily

    def begin(before, after):
        f = {
            **facts,
            "kind": kind,
            "from_role": before,
            "to_role": after,
            "cost": 0,
            "return": p.module_restore_form,
        }
        submit(module_access.title(f), f)

    changed = module_forms.perform(
        s,
        state,
        facts["job"],
        desired,
        begin,
        expected=original["to_role"] if restoring else None,
        allow_locked=not restoring and desired in p.module_unlock_roles and p.module_push,
    )
    if not changed and not restoring:
        return False
    if not changed:
        # A verified external restoration needs no tap. Close the outstanding
        # obligation on this UID without initiating another profession change.
        begin(original["to_role"], desired)
    s.verified(
        {
            "kind": kind,
            "home": True,
            "operator": "char_002_amiya",
            "role": desired,
            "changed": changed,
        }
    )
    return True


class Chapter:
    def __init__(self, route, nav, base, submit):
        self.route, self.nav, self.base, self.submit = route, nav, base, submit

    def begin(self, before, cost):
        f = {
            **self.base,
            "kind": "chapter",
            "stage_id": self.nav["id"],
            "category": self.nav["kind"],
            "chapter": self.nav["title"],
            "before": before,
            "cost": cost,
            "currency": "retro",
        }
        self.submit(module_access.title(f), f)

    def verified(self, after, page):
        home(self.route, page)
        self.route.s.verified(
            {
                "kind": "chapter",
                "home": True,
                "opened": True,
                "chapter": self.nav["title"],
                "after": after,
                "stage_id": self.nav["id"],
            }
        )
        raise Advanced(f"已解锁「{self.nav['title']}」，消耗 1 事相结晶")


def _story(route, page, f, submit):
    stage = f["stage"]
    require(navigation.stage_status(page, stage) is None, "剧情节点未开放或已完成。")
    point = page.label({stage}, navigation.MAP_REGION)
    f.update(kind="story", cost=0)
    submit(module_access.title(f), f)
    screen = route.tap(page, point)
    # No generic confirmation: only a story-specific skip and return to this exact map.
    if navigation.stage_status(screen, stage) != "cleared":
        require(
            not any(
                x in screen.text
                for x in ("开始行动", "购买", "源石", "理智", "解锁", "支付", "消耗")
            ),
            "剧情入口或费用待核实。",
        )
        skip = screen.label({"SKIP", "跳过", "跳过剧情"}, (915, 0, 1280, 160))
        route.s.tap(screen.frame, *skip, wait=1.5)
        frame = battles._capture(route.s)
        if any(t in frame.text for t in ("确认跳过", "确定跳过", "是否跳过")):
            require(
                ("剧情" in frame.text or "故事" in frame.text)
                and not any(
                    t in frame.text for t in ("支付", "购买", "消耗", "源石", "理智", "解锁")
                ),
                "未能核实跳过剧情确认页。",
            )
            route.s.tap(
                frame, *battles._button(frame, "确认跳过", "确认", "确定", lower=0.5), wait=2
            )
            screen = route.read()
        else:
            screen = CombatScreen(frame, route.templates)
    require(navigation.stage_status(screen, stage) == "cleared", "未能确认剧情节点已完成。")
    home(route, screen)
    route.s.verified(
        {"kind": "story", "stage": stage, "stage_id": f["stage_id"], "read": True, "home": True}
    )
    raise Advanced(f"已核实前置剧情 {stage}")


def _first(route, page, f, node, choice, p, submit):
    stage = f["stage"]
    verify_detail(page, stage)
    labels = {t for t, _, _ in page.words}
    require(
        labels.intersection({"首通奖励未领取", "未通关"})
        and not any(
            w in page.text
            for w in ("已通关", "已通过", "已领取", "已完成", "已保存代理", "已有代理")
        ),
        "未能核实为未首通的前置关卡。",
    )
    before, cap = page.sanity()
    cost = page.cost(allow_zero=node["cost"] == 0)
    if (p.growth_sanity and route.s.growth_binding and cost == node["cost"]
            and 0 < cost <= p.sanity_cost_limit and before - cost < p.sanity_reserve):
        from core.automation.growth_rest import recovery

        home(route, page)
        recovery(route.s, before, cap, cost, source="module_prerequisite", stage=stage, origin={
            **f, **(route.s.growth_grant or {}), "copilot": choice[0],
        })
        pause = Advanced("前置关卡理智不足，未开战。")
        pause.again = False
        raise pause
    require(
        cost == node["cost"] and before - cost >= p.sanity_reserve, "前置关卡费用或理智保留量不符。"
    )
    f.update(
        kind="prerequisite", cost=0, sanity=cost, before=before, difficulty="normal", first=True
    )
    if choice[0].get("complex"):
        f["verify_failure"] = True
    detail, after, record = module_battle.run(
        route, page, f, cap, choice, lambda: submit(module_access.title(f), f)
    )
    _complete(
        route, detail, f, {"after": after, "stars": 0 if record.get("failure") else 3, **record}
    )


def _complete(route, page, f, evidence):
    home(route, page)
    if f.get("unlock_role") and f["goal"] == f["stage"]:
        actual = module_forms.verify_unlock(
            route.s, {"templates": route.templates}, f["job"], f["from_role"], f["to_role"]
        )
        evidence.update(unlocked=True, unlock_role=f["to_role"], role=actual)
    route.s.verified(
        {
            "kind": "prerequisite",
            "home": True,
            "stage": f["stage"],
            "stage_id": f["stage_id"],
            "difficulty": "normal",
            **evidence,
        }
    )
    if evidence.get("failure"):
        again = module_jobs.optimize(f, evidence)
        status = "核实战败，额度允许时优化作业" if again else "作业失败，暂停本关"
        step = Advanced(
            module_access.title(f) + f" · {status} · 实耗 {f['before'] - evidence['after']} 理智"
        )
        step.again = again
        raise step
    raise Advanced(module_access.title(f) + f" · 已核实，消耗 {f['sanity']} 理智")


def _play(route, state, rule, p, usage, base, submit, chain, code, page):
    data = module_conditions.index()
    node = data["prerequisite_stages"][code]
    cross = code in data["cross_paths"].get(rule.stage, [])
    require(
        not cross or (p.module_cross_chapter and usage["module_cross"] < p.module_cross_limit),
        "跨章推进未授权或今日已达上限。",
    )
    f = {
        **base,
        "stage": code,
        "stage_id": node["id"],
        "locked_chain": chain,
        "node_type": node["type"],
        "cross": cross,
    }
    if node["type"] == "story":
        _story(route, page, f, submit)
    choice = state["push_jobs"].get((module_jobs.key(rule), code))
    if node["type"] in ("tutorial", "fixed"):
        f.update(kind="prerequisite")
        detail, evidence = module_guided.run(
            route, page, f, node, choice, lambda: submit(module_access.title(f), f)
        )
        _complete(route, detail, f, evidence)
    require(choice is not None, f"缺少演练确认的 {code} 首通作业，请核实前置关卡。")
    require(module_jobs.within(p, usage, choice[0]), "前置作业的助战或生成额度已用尽，暂停推图。")
    if code in ("JT8-2", "14-21"):
        require(
            choice[0].get("source_role") == f.get("from_role"),
            "升变前置作业与当前职业不一致。",
        )
    _first(route, page, f, node, choice, p, submit)


def _advance(route, state, rule, p, usage, base, submit, chain, gate=None, visited=None):
    catalog = module_conditions.index()["prerequisite_stages"]
    require(usage["module_pushes"] < p.module_push_limit, "今日前置推图额度已用尽。")
    if visited is None:
        visited = set()
    options = (
        [gate]
        if gate
        else [
            *reversed(catalog[chain[-1]]["parents"]),
            *[
                x
                for x in module_conditions.parents(chain[-1], p)
                if x not in catalog[chain[-1]]["parents"]
            ],
        ]
    )
    for code in options:
        if code in state["cleared"] or code in visited:
            continue
        visited.add(code)
        node = catalog[code]
        require(node["type"] != "tutorial" or p.module_tutorial, f"尚未授权前置教学关 {code}。")
        if code in module_conditions.index()["cross_paths"].get(rule.stage, []):
            require(
                p.module_cross_chapter and usage["module_cross"] < p.module_cross_limit,
                "跨章推进未授权或今日已达上限。",
            )
        try:
            page = navigation.enter(
                route,
                code,
                node,
                p,
                locked=True,
                prerequisite=rule.stage,
                profession=bool(base.get("unlock_role")),
            )
        except navigation.LockedStage as locked:
            require(locked.stage == code and code not in chain, "前置关卡锁定信息不一致。")
            home(route, locked.page)
            _advance(
                route, state, rule, p, usage, base, submit, [*chain, code], locked.gate, visited
            )
            continue
        if navigation.stage_status(page, code) == "cleared" or any(
            t in page.text for t in ("首次掉落已领取", "首通奖励已领取")
        ):
            home(route, page)
            continue
        _play(route, state, rule, p, usage, base, submit, chain, code, page)
    if len(chain) == 1:
        raise ActionBlocked(f"{rule.stage} 仍锁定，请核实跨章节、教学或其他解锁条件。")


def unlock_form(route, state, p, usage, facts, lock, submit):
    rule = module_jobs.role_route(facts["job"], p)
    require(
        rule and lock.desired not in state["unlocked_roles"] and rule.stage not in state["cleared"],
        "未授权升变或职业与已核实回执冲突。",
    )
    require(
        usage["module_pushes"] < p.module_push_limit
        and usage["module_runs"] < p.module_mission_runs,
        "今日解锁职业的作战场次已用尽。",
    )
    base = {
        **facts,
        "mission": 0,
        "goal": rule.stage,
        "needs_prts": True,
        "from_role": lock.before,
        "to_role": lock.desired,
        "unlock_role": lock.desired,
        "return": p.module_restore_form,
    }
    node = module_conditions.index()["prerequisite_stages"][rule.stage]
    try:
        page = navigation.enter(route, rule.stage, node, p, locked=True, profession=True)
    except navigation.LockedStage as locked:
        home(route, locked.page)
        _advance(route, state, rule, p, usage, base, submit, [rule.stage], locked.gate)
        raise ActionBlocked("未能核实升变前置条件。") from locked
    _play(route, state, rule, p, usage, base, submit, [], rule.stage, page)


def enter(route, state, rule, p, usage, facts, info, submit):
    key = module_jobs.key(rule)
    nav = state["navigation"].get(key)
    stage = rule.stage
    push = (
        p.module_push and key in state["copilots"] and stage in module_conditions.index()["paths"]
    )
    if not nav and not push:
        return route.enter(stage)
    if nav:
        require(nav == module_conditions.navigation(rule, p), "模组关卡授权已变更。")
        facts["navigation"] = nav
    base = {
        **facts,
        "mission": rule.mission,
        "goal": stage,
        "progress": info["progress"],
        "needs_prts": key in state["copilots"],
    }
    unlock = None
    if (
        nav
        and nav["kind"] in p.module_unlock_kinds
        and nav["title"] not in state["opened"]
        and usage["module_chapters"] < p.module_chapter_limit
    ):
        unlock = Chapter(route, nav, base, submit)
    entry = nav or module_conditions.index()["prerequisite_stages"][stage]
    try:
        return navigation.enter(route, stage, entry, p, unlock=unlock, locked=push)
    except navigation.LockedStage as locked:
        require(push and locked.stage == stage, "未获授权推进前置关卡。")
        home(route, locked.page)
        _advance(route, state, rule, p, usage, base, submit, [stage], locked.gate)
        raise ActionBlocked("未找到可推进的前置关卡。")
