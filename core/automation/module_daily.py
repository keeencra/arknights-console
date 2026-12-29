"""Run module missions and adjacent levels, checking each result on the same role."""

import re

from core.automation import module_access, module_advance, module_battle, module_jobs
from core.automation import module_policy as policy
from core.automation.ledger import game_label
from core.automation.module_forms import LockedForm
from core.automation.navigator import NAV_HOUSE_BTN
from core.automation.operator_daily import BODY, FULL, SUBMIT, UnitPage, _home, _tap, details
from core.automation.sanity_daily import StageRoute
from core.automation.sanity_screen import verify_detail
from core.automation.shop_screen import require
from core.planners.monthly_card import game_date
from core.services import module_conditions

BUTTONS = {"unlock": {"确认解锁", "确认解锁模组"}, "upgrade": {"确认升级", "确认升级模组"}}
PROGRESS = re.compile(r"(?:模组)?任务([12])[:：]?(已完成|完成|未完成|[0-9]{1,7}/[1-9][0-9]{0,6})")


def _operator(job):
    return {**job, "skill": None, "slot": 0, "rank": 0}


def _condition_line(text, job):
    # Some OCR engines place the entire requirement and progress on one line.
    # It can veto an offline rule but must never expand the reviewed permission.
    match = re.fullmatch(
        r"(?:模组)?任务([12]):?(.+?)[(\[]([0-9]{1,7}/[1-9][0-9]{0,6}|已完成|未完成)[)\]]", text
    )
    if not match:
        return text
    entries = module_conditions.conditions(job["module"])
    require(int(match[1]) <= len(entries), "任务条件未收录。")
    rule = entries[int(match[1]) - 1]
    detail = match[2]
    require(not re.search(r"任务[0-9]|[0-9]+/[0-9]+", detail), "任务条件和进度混排。")
    stages = set(re.findall(r"(?<![A-Z0-9-])[A-Z0-9]+-(?:EX-|HX-)?[0-9]+(?![0-9-])", detail))
    require(not stages or stages == {rule.get("stage")}, "游戏任务关卡与离线条件不一致。")
    skills = {int(i) for i in re.findall(r"(?:携带|使用|释放)([123])技能", detail)}
    require(not skills or skills.issubset(rule.get("skills", [])), "游戏技能要求与离线条件不一致。")
    return f"任务{match[1]}:{match[3]}"


def _read(page, job, *, kind=None, result=False):
    page.safe(BUTTONS[kind] if kind and not result else ())
    require(
        "模组" in page.text
        and not any(
            t in page.text
            for t in ("切换模组", "卸下模组", "快速解锁", "立即购买", "源石补充", "解锁条件不足")
        ),
        "无法核实模组页面。",
    )
    page.unit(_operator(job))
    code = game_label(job["code"])
    page.label({code}, FULL)
    require(
        not any(re.fullmatch("[A-Z0-9]{2,5}-[A-ZΔΑΒΓ]", t) and t != code for t, _, _ in page.words),
        "存在多个模组型号。",
    )
    current = page.field(FULL, r"(?:当前)?模组等级", "模组等级")
    require(current == (job["to"] if result else job["current"]), "目标模组当前等级与计划不符。")
    trust = int(page.single(FULL, r"信赖(?:值)?[:]?([0-9]{1,3})%?", "干员信赖")[1])
    require(trust <= 200, "信赖超出范围。")
    tasks, labels, claimed = {}, [], set()
    for t, x, y in page.words:
        m = PROGRESS.fullmatch(_condition_line(t, job))
        if not m and re.fullmatch(r"(?:模组)?任务[12]:?", t):
            hits = [
                (a, b, value)
                for value, a, b in page.words
                if 0 < a - x < 720 and abs(b - y) < 16 and PROGRESS.fullmatch(t + value)
            ]
            require(len(hits) == 1 and hits[0] not in claimed, "任务进度未能唯一对应任务编号。")
            claimed.add(hits[0])
            labels.append(hits[0])
            m = PROGRESS.fullmatch(t + hits[0][2])
        if not m:
            require(not re.match(r"(?:模组)?任务[0-9]", t), "任务编号或进度无法确认。")
            continue
        i = int(m[1])
        require(i not in tasks and i <= job["missions"], "模组任务编号重复或超出范围。")
        labels.append((x, y, t))
        tasks[i] = list(map(int, m[2].split("/"))) if "/" in m[2] else [int(m[2] != "未完成"), 1]
    progress = [tasks[i] for i in sorted(tasks)]
    require(policy.valid_progress(progress, job), "模组任务数量或进度异常。")
    if current or kind:
        require(all(a == b for a, b in progress), "解锁任务尚未全部完成。")
    return {
        "name": job["name"],
        "code": job["code"],
        "current": current,
        "trust": trust,
        "progress": progress,
    }, labels


def _open(s, state, job):
    home = UnitPage(s.home(), state["templates"])
    home.safe()
    detail = details(s, home, _operator(job))
    listing = _tap(s, detail, detail.label({"模组", "模组系统"}, BODY))
    listing.safe()
    listing.label({game_label(job["name"])}, FULL)
    require(
        any(t in listing.text for t in ("模组列表", "模组系统", "选择模组")), "未能核实模组列表。"
    )
    page = _tap(s, listing, listing.label({game_label(job["code"])}, BODY))
    info, _ = _read(page, job)
    require(
        policy.valid_progress(info["progress"], job, state["progress"].get(job["module"])),
        "模组任务进度与已核实回执冲突。",
    )
    return page, info


def _submit(s, state, p, usage, target, facts):
    require(
        game_date() == facts["game_day"] and not s.finish_requested(), "游戏日变化或已申请停止。"
    )
    require(
        policy.allowed(p, usage, target, facts) and policy.check(state, p, target, facts),
        "模组操作顺序、任务、库存、费用或保留量不符，未提交。",
    )
    s.begin(target, facts)


def _mission(s, state, page, info, job, usage, p, facts):
    options = policy.routes(p, job, state)
    chosen = None
    for i, (done, total) in enumerate(info["progress"], 1):
        if done == total or i not in options:
            continue
        target = policy.title(job, "mission", i, options[i])
        if target not in usage["module_stalled"] and policy.available(state, p, usage, job, i):
            chosen = (i, options[i], target)
            break
    _home(s, page)
    if chosen and usage["module_runs"] >= p.module_mission_runs and p.growth_sanity and s.growth_binding:
        from core.automation.growth_rest import reset

        return reset(s, "已达到今日模组任务场次上限"), False
    if not chosen or usage["module_runs"] >= p.module_mission_runs:
        return "任务未完成，暂无可执行关卡或今日次数已用尽", False
    i, stage, target = chosen
    route = StageRoute(s, state["templates"])
    rule = policy.route_for(p, job, i, state)
    nav = state["navigation"].get(module_jobs.key(rule))
    try:
        detail = module_advance.enter(
            route,
            state,
            rule,
            p,
            usage,
            facts,
            info,
            lambda title, f: _submit(s, state, p, usage, title, f),
        )
    except module_advance.Advanced as complete:
        return str(complete), complete.again
    verify_detail(detail, stage)
    before, capacity = detail.sanity()
    cost = detail.cost(allow_zero=bool(nav and nav["cost"] == 0))
    require(
        state["limits"].get(module_jobs.key(rule), cost) == cost, "关卡理智消耗与条件演练不符。"
    )
    if not policy.affordable(p, stage, before, cost):
        if p.growth_sanity and p.expiring_medicine and module_jobs.key(rule) not in state["copilots"]:
            from core.automation.battles import proxy_button

            proxy_button(detail.frame, stage)
        s.home()
        if (p.growth_sanity and s.growth_binding and 0 < cost <= p.sanity_cost_limit
                and before < p.sanity_reserve + cost):
            from core.automation.growth_rest import recovery

            recovery(s, before, capacity, cost, source="module_mission", stage=stage, origin={
                **facts, **info, **(s.growth_grant or {}), "mission": i,
            })
        return "理智保留量或单场费用限制，未执行模组任务", False
    facts.update(
        kind="mission",
        mission=i,
        stage=stage,
        before=before,
        sanity=cost,
        cost=0,
        squad=job["name"],
        method="auto_deploy",
        difficulty="normal",
        **info,
    )
    facts.update(module_jobs.instructions(state, rule, p))
    selection = state["copilots"].get(module_jobs.key(rule))
    record = {}
    if selection:
        detail, after, record = module_battle.run(
            route,
            detail,
            facts,
            capacity,
            selection,
            lambda: _submit(s, state, p, usage, target, facts),
        )
    else:
        team, go = route.proxy(detail, stage, before, capacity, cost)
        receipt = module_jobs.receipt(state, rule, p)
        names = [name for name, _ in receipt["team"]] if receipt else [job["name"]]
        module_battle.locked(team, state["templates"], names)
        _submit(s, state, p, usage, target, facts)
        detail, after = route.result(team, go, stage, capacity, cost)
    if not record.get("failure"):
        require(after == before - cost, "模组任务的理智结算不符。")
    # Only leave this verified stage. Generic recovery stays disabled while the claim is open.
    w, h = detail.frame.image.size
    menu = route.tap(detail, (round(w * NAV_HOUSE_BTN[0]), round(h * NAV_HOUSE_BTN[1])))
    require("终端" in menu.text or "干员" in menu.text, "模组作战后未识别到导航菜单。")
    s.tap(menu.frame, *menu.label({"首页", "主页"}, FULL), wait=2)
    result, evidence = _open(s, state, job)
    _home(s, result)
    evidence.update(
        stage=stage,
        after=after,
        difficulty="normal",
        stars=0 if record.get("failure") else 3,
        home=True,
        **record,
    )
    if nav:
        evidence["stage_id"] = nav["id"]
    s.verified(evidence)
    if record.get("recorded"):
        target += f" · {module_jobs.source(selection[0])} 已核实代理记录"
    elif record.get("support_used"):
        target += f" · {module_jobs.source(selection[0])} 助战通关，未保存代理"
    reason = policy.problem(facts, evidence)
    if module_jobs.optimize(facts, evidence):
        options = state["alternatives"][module_jobs.key(rule)]
        mode = module_jobs.preferred(facts, evidence)
        next_job = next((m for m in options if m["deployment"] == mode), options[0])
        return f"{target} · 已核实战败，额度允许时启用{module_jobs.source(next_job)}", True
    if reason in facts.get("switch_on", []):
        why = (
            "作业被拒绝"
            if record.get("failure") == "rejected"
            else "作战失败"
            if reason == "failure"
            else "进度未变"
        )
        next_job = state["alternatives"][module_jobs.key(rule)][0]
        return f"{target} · {why}，额度允许时切换至 #{next_job['id']}", True
    if reason == "failure":
        return f"{target} 作业失败，未获授权继续切换，今天暂停该任务", False
    progress = evidence["progress"][i - 1]
    if progress == info["progress"][i - 1]:
        return f"{target} 三星结算但进度未变，今日暂停该任务", False
    return f"{target} 进度 {progress[0]}/{progress[1]}", True


def _promote(s, state, page, info, job, usage, p, facts):
    kind = "unlock" if job["current"] == 0 else "upgrade"
    if kind not in p.module_actions:
        _home(s, page)
        return "模组任务已完成，未授权后续养成", False
    if (
        info["trust"] < job["trust"]
        or usage["module_steps"] >= p.module_limit
        or (job["costs"]["4001"] + usage["module_lmd"] > p.module_lmd_limit)
    ):
        _home(s, page)
        return "信赖不足或超过今日模组养成额度", False
    target = policy.title(job, kind)
    button = {"解锁模组", "模组解锁"} if kind == "unlock" else {"模组升级", "升级模组"}
    bill = _tap(s, page, page.label(button, SUBMIT), bill=True)
    observed, labels = _read(bill, job, kind=kind)
    require(
        observed == info and bill.field(FULL, "目标模组等级", "目标模组等级") == job["to"],
        "确认页模组条件变化或跳级。",
    )
    stock, paid = bill.materials({**job, "kind": kind}, progress_labels=labels)
    facts.update(kind=kind, paid=paid, stock=stock, cost=paid.get("4001", 0), **observed)
    go = bill.label(BUTTONS[kind], SUBMIT)
    _submit(s, state, p, usage, target, facts)
    result = _tap(s, bill, go)
    result.label(
        {"模组解锁成功", "解锁成功"} if kind == "unlock" else {"模组升级成功", "升级成功"}, FULL
    )
    evidence, _ = _read(result, job, kind=kind, result=True)
    evidence["stock"], _ = result.materials({**job, "kind": kind}, result=True)
    _home(s, result)
    evidence["home"] = True
    s.verified(evidence)
    return target, True


def execute(s, *, single=False):
    p = s.account.autopilot.daily
    day = game_date()
    initial_count = s.verified_count if single else 0
    messages = []
    active = None
    stopping = False
    while s.remaining and not s.finish_requested():
        usage = s.ledger.daily_usage(s.account, day)
        state = policy.prepare(s.account, s.ledger.data_dir, recovery=active is None)
        require(
            day == game_date() and state["digest"] == s.daily_digest,
            "模组档案、识别资源或游戏日变化。",
        )
        original = state["restore"]
        ready = policy.actionable({**state, "restore": None}, p, usage)
        job = state["jobs"][0] if state["jobs"] else None

        def submit(title, f, state=state, usage=usage):
            _submit(s, state, p, usage, title, f)

        if original and (
            active is None or stopping or not ready or s.remaining <= 1 or active != job["module"]
        ):
            facts = {
                "job": original["job"],
                "recovery": active is None,
                "templates": state["digest"],
                "quantity": 1,
                "game_day": day,
            }
            module_advance.change_form(
                s, state, facts, original["from_role"], submit, original=original
            )
            messages.append("已核实阿米娅原职业 · " + module_access.ROLES[original["from_role"]])
            active = None
            if stopping or not ready:
                break
            continue
        if not ready or stopping:
            break
        facts = {"job": job, "templates": state["digest"], "quantity": 1, "game_day": day}
        role = module_access.desired(job)
        if role and p.module_switch_form and active != job["module"]:
            require(
                s.remaining >= (3 if p.module_restore_form else 2),
                "本轮剩余操作次数不足以切换职业、作战并按需恢复。",
            )
            try:
                changed = module_advance.change_form(s, state, facts, role, submit)
            except LockedForm as lock:
                try:
                    module_advance.unlock_form(
                        StageRoute(s, state["templates"]), state, p, usage, facts, lock, submit
                    )
                except module_advance.Advanced as step:
                    messages.append(str(step))
                    if not step.again:
                        break
                    if policy.snapshot(s.account, s.ledger.data_dir)["restore"]:
                        active = job["module"]
                    continue
            active = job["module"]
            if changed:
                messages.append("阿米娅已切换至" + module_access.ROLES[role])
                continue
        page, info = _open(s, state, job)
        action = _mission if any(a != b for a, b in info["progress"]) else _promote
        message, again = action(s, state, page, info, job, usage, p, facts)
        messages.append(message)
        if single and not again and s.verified_count > initial_count:
            # A form switch has its own receipt. Preserve the stop decision through
            # restoration so the combined queue cannot mistake it for job progress.
            s.module_failure = True
        if not again or single:
            if not original:
                break
            stopping = True
    return "，".join(messages) or "没有剩余的模组步骤或额度。"
