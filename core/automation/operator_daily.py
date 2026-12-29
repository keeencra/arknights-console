"""Execute only the next authorized training step and verify it before leaving the operator."""

import re
from datetime import timedelta

from core.automation import growth_rest, rotation
from core.automation import operator_policy as policy
from core.automation.daily_screen import NUMBER, DailyScreen
from core.automation.ledger import game_label
from core.automation.navigator import _is_home_screen
from core.automation.session import LiveSession
from core.automation.shop_screen import require
from core.planners.monthly_card import game_date
from core.planners.training import catalog, item_name

FULL = (0, 0, 1280, 720)
BODY = (0, 74, 1280, 718)
HEADER = (0, 0, 1280, 200)
SUBMIT = (650, 475, 1280, 718)
BUTTONS = {
    "level": {"确认升级", "确定升级"},
    "elite": {"确认精英化", "开始精英化"},
    "skill": {"确认升级", "升级技能", "确认技能升级"},
    "mastery": {"开始训练", "开始专精"},
    "finish": {"完成训练", "领取训练结果"},
}
RESULTS = {
    "level": {"升级成功", "等级提升"},
    "elite": {"精英化成功", "精英化完成"},
    "skill": {"技能升级成功", "技能等级提升"},
    "mastery": {"训练中", "专精训练中"},
    "finish": {"专精成功", "专精等级提升"},
}
IDLE = {"训练位空闲", "选择受训干员", "添加受训干员"}
TRAINING = RESULTS["mastery"] | {"受训中"}
FINISHED = {"训练完成", "专精训练完成"}


def _running(page):
    return (
        sum(t in TRAINING for t, _, _ in page.words) == 1
        and not any(t in page.text for t in IDLE | FINISHED | BUTTONS["finish"])
    )


def _clocks(page):
    return [row for row in page.words if re.search(r"[0-9]:[0-9]", row[0])]


def _countdown(page):
    """Only one complete running timer may determine a return time."""
    clocks = _clocks(page)
    if len(clocks) != 1 or clocks[0] not in page.inside(BODY):
        return None
    text, x, y = clocks[0]
    if text[0].isdigit():
        labels = [t for t, a, b in page.words if 0 < x - a <= 210 and abs(y - b) <= 16]
        if labels and labels not in (["剩余时间"], ["剩余时间:"]):
            return None
    match = re.fullmatch(r"(?:剩余时间:?)?([0-9]{1,2}):([0-5][0-9]):([0-5][0-9])", text)
    if not match:
        return None
    hours, minutes, seconds = map(int, match.groups())
    return hours * 3600 + minutes * 60 + seconds or None


def _observe_room(s, status, seconds=None, job=None, observed=None):
    if s.account.autopilot.daily.growth_sanity and s.growth_binding:
        observe = getattr(s.ledger, "observe_growth_room", None)
        if callable(observe):
            require(not s.pending, "有待核实操作，暂停登记训练室状态。")
            trainee = [job["operator"], job["slot"], job["to"]] if job else None
            observe(s.account, "training", 0, status, seconds=seconds, trainee=trainee, observed=observed)


def _recheck(s, observed, seconds, reason):
    # Navigation and receipt verification may have taken part of the countdown.
    due = observed + timedelta(seconds=seconds)
    due = max(due, rotation.utc_now() + timedelta(seconds=1))
    return growth_rest._schedule(s, due, reason + "，倒计时结束后复查训练室")


class UnitPage(DailyScreen):
    def safe(self, buttons=()):
        require(
            not self.popup()
            and not any(
                t in self.text
                for t in (
                    "源石",
                    "合成玉",
                    "购买",
                    "支付",
                    "兑换",
                    "补充",
                    "替换",
                    "加速",
                    "快速训练",
                    "清空选择",
                    "一键培养",
                    "打断训练",
                    "终止训练",
                    "切换干员",
                    "成长礼包",
                    "材料不足",
                    "龙门币不足",
                    "作战记录不足",
                    "额外消耗",
                )
            ),
            "养成界面有额外消费、替换或未核实弹窗。",
        )
        require(
            all("确认" not in t or t in buttons for t, _, _ in self.words), "出现非目标确认按钮。"
        )

    def return_point(self):
        if "Return" in self.templates:
            return self.back()
        return self.label({"返回"}, (0, 0, 200, 100))

    def unit(self, job, *, result=False):
        name = game_label(job["name"])
        self.label({name}, FULL)
        names = {game_label(spec["name"]) for spec in catalog()["operators"].values()}
        require(
            not any(t != name and t in names for t, _, _ in self.words),
            "当前界面出现多名干员，已暂停培养。",
        )
        expected = policy.after(job) if result else job
        values = {
            "elite": self.field(FULL, r"(?:精英阶段|精英化(?=[:0-9]))", "精英阶段"),
            "level": self.field(FULL, r"(?:当前等级|等级|LV\.?)", "干员等级"),
            "skill": None,
            "slot": 0,
            "rank": 0,
        }
        if job["skill"] is not None:
            values["skill"] = self.field(FULL, r"(?:当前)?技能等级", "技能等级")
        if job["slot"]:
            values["slot"] = self.field(FULL, r"(?:技能序号|技能)", "专精技能序号")
            values["rank"] = self.field(FULL, r"(?:当前)?专精等级", "当前专精")
        require(
            all(values[k] == expected[k] for k in values), "干员练度、技能或专精阶段与计划不符。"
        )
        return values

    def materials(self, job, *, result=False, progress_labels=()):
        ids = ["4001", *catalog()["records"]] if job["kind"] == "level" else list(job["costs"])
        labels = {game_label(item_name(k)): k for k in ids}
        stock, paid = {}, {}
        if not labels:
            require(
                not any(t in self.text for t in ("消耗", "费用", "花费")), "结训不应额外消耗材料。"
            )
            return stock, paid
        pattern = "|".join(re.escape(t) for t in sorted(labels, key=len, reverse=True))
        values = NUMBER if result else NUMBER + "/" + NUMBER
        for text, x, y in self.words:
            if (x, y, text) in progress_labels:
                continue
            if re.fullmatch(values, text):
                near = [
                    t
                    for t, a, b in self.words
                    if t in labels
                    and (
                        (abs(a - x) <= 60 and 12 <= y - b <= 75)
                        or (0 < x - a <= 165 and abs(b - y) < 12)
                    )
                ]
                if near:
                    require(len(near) == 1, "材料数量存在多个对应名称。")
                    text = near[0] + ":" + text
            match = re.fullmatch(f"({pattern})[:×X]?" + values, text)
            if not match:
                require(result or "/" not in text, "存在未核实的扣费或材料条目。")
                continue
            key = labels[match[1]]
            require(key not in stock, "材料库存重复。")
            stock[key] = int(match[2])
            if not result:
                paid[key] = int(match[3])
        require(stock.keys() == set(ids), "材料、作战记录或龙门币读数不全。")
        return stock, paid


def _tap(s, page, point, *, bill=False):
    s.tap(page.frame, *point, wait=1.6)
    return UnitPage(s.capture(), page.templates, bill=bill)


def _select(s, page, job, *, trainee=False):
    name = game_label(job["name"])
    headers = {"选择受训干员", "选择训练干员"} if trainee else {"干员列表", "干员管理", "角色管理"}
    for i in range(12):
        page.safe()
        page.label(headers, HEADER)
        if any(t == name for t, _, _ in page.inside(BODY)):
            return _tap(s, page, page.label({name}, BODY))
        require(i < 11 and "已到底" not in page.text, "找不到目标干员，不选择近似名称。")
        s.swipe(page.frame, *page.xy(1120, 420), *page.xy(260, 420), wait=1.1)
        page = UnitPage(s.capture(), page.templates)


def _room(s, home, job):
    base = _tap(s, home, home.label({"基建"}, BODY))
    base.safe()
    require(any(x in base.text for x in ("进驻总览", "控制中枢", "基建")), "未确认基建总览。")
    room = _tap(s, base, base.label({"训练室"}, BODY))
    room.safe()
    room.label({"训练室"}, HEADER)
    if job["kind"] == "finish":
        if _running(room) and not any(t == game_label(job["name"]) for t, _, _ in room.words):
            # Occupancy alone cannot identify the trainee or complete a paid mastery.
            return room, "occupied"
        room.unit(job)
        require(room.field(FULL, "目标专精", "训练目标") == job["to"], "训练中的专精目标不符。")
        if _running(room):
            return room, "paid"
        require(not any(t in room.text for t in TRAINING | IDLE) and not _clocks(room),
                "专精训练状态冲突，暂停结训。")
        room.label(FINISHED, FULL)
        return room, False
    helper = getattr(s, "growth_assistant", None)
    if helper and helper["trainee"] != job["name"]:
        helper = None
    if (any(x in room.text for x in TRAINING | FINISHED | BUTTONS["finish"])
            or "已进驻" in room.text and not helper
            or _clocks(room)):
        return room, "occupied"
    point = room.label(IDLE, BODY)
    if helper:
        from core.automation.staff_live import check_assistant

        check_assistant(room, helper)
    _observe_room(s, "idle")
    picker = _tap(s, room, point)
    selection = _select(s, picker, job, trainee=True)
    selection.safe()
    selection.label({game_label(job["name"])}, FULL)
    selection.label({"选择专精技能", "技能专精"}, HEADER)
    return _tap(s, selection, selection.label({f"技能{job['slot']}"}, BODY), bill=True), False


def details(s, home, job):
    roster = _tap(s, home, home.label({"干员", "干员管理"}, BODY))
    detail = _select(s, roster, job)
    detail.safe()
    require("信赖" in detail.text and "潜能" in detail.text, "未确认干员详情。")
    detail.unit(job)
    return detail


def _open(s, templates, job):
    home = UnitPage(s.home(), templates)
    home.safe()
    kind = job["kind"]
    if kind in ("mastery", "finish"):
        return _room(s, home, job)
    detail = details(s, home, job)
    names = {"level": {"升级", "等级提升"}, "elite": {"精英化"}, "skill": {"技能升级", "提升技能"}}
    icon = "OperFilesEnterLevelUpButton"
    if kind == "level" and icon in templates:
        point = detail.control(icon, (1147, 109, 1250, 179), threshold=0.95)
    else:
        point = detail.label(names[kind], BODY)
    page = _tap(s, detail, point, bill=True)
    if kind == "level":
        previous = None
        for _ in range(90):
            page.safe(BUTTONS[kind])
            page.unit(job)
            current = page.field(FULL, r"(?:目标等级|提升至)", "目标等级")
            require(previous is None or current == previous + 1, "等级未按单级增加。")
            if current == job["to"]:
                break
            require(job["level"] <= current < job["to"], "升级预览越过目标。")
            previous = current
            page = _tap(s, page, page.label({"+", "增加"}, BODY), bill=True)
    return page, False


def _home(s, page):
    for _ in range(4):
        if _is_home_screen(page.text):
            s.home()
            return
        page.safe()
        require(
            any(
                t in page.text
                for t in (
                    "信赖",
                    "干员列表",
                    "角色管理",
                    "干员管理",
                    "训练室",
                    "模组",
                    "控制中枢",
                    "基建",
                    "升级成功",
                    "等级提升",
                    "精英化",
                    "技能升级",
                    "训练中",
                    "专精成功",
                )
            ),
            "未确认养成返回路径。",
        )
        page = _tap(s, page, page.return_point())
    s.home()


def _bill(page, job, state, day):
    kind = job["kind"]
    page.safe(BUTTONS[kind])
    page.unit(job)
    field = {
        "level": "(?:目标等级|提升至)",
        "elite": "目标精英阶段",
        "skill": "目标技能等级",
        "mastery": "目标专精",
        "finish": "目标专精",
    }[kind]
    require(page.field(FULL, field, "养成目标") == job["to"], "确认页超过或偏离目标。")
    stock, paid = page.materials(job)
    facts = {
        "game_day": day,
        "templates": state["digest"],
        "job": job,
        "quantity": 1,
        "title": policy.title(job),
        "stock": stock,
        "paid": paid,
        "cost": paid.get("4001", 0),
    }
    if kind == "level":
        facts["xp"] = page.field(FULL, r"(?:当前经验|EXP)", "本级经验")
        facts["target_xp"] = page.field(FULL, r"(?:目标经验|升级后经验)", "目标经验")
    return facts


def execute(s: LiveSession, *, single=False):
    p, day = s.account.autopilot.daily, game_date()
    messages = []
    while s.remaining and not s.finish_requested():
        usage = s.ledger.daily_usage(s.account, day)
        if usage["training_steps"] >= p.training_limit:
            messages.append("已达养成步数上限")
            break
        state = policy.prepare(s.account, s.ledger.data_dir)
        require(
            state["digest"] == s.daily_digest and game_date() == day,
            "培养计划、练度或游戏日已变化。",
        )
        if not state["jobs"]:
            messages.append("没有后续已授权步骤")
            break
        job = state["jobs"][0]
        target, kind = policy.title(job), job["kind"]
        page, busy = _open(s, state["templates"], job)
        if busy:
            observed = rotation.utc_now()
            running = _running(page)
            seconds = _countdown(page) if running else None
            _home(s, page)
            reason = "目标专精仍在训练" if busy == "paid" else "训练室正在使用，未替换受训干员"
            if running:
                _observe_room(s, "busy", seconds, job if busy == "paid" else None, observed)
            if p.growth_sanity and s.growth_binding:
                if seconds:
                    reason = _recheck(s, observed, seconds, reason)
                elif busy == "paid":
                    reason = growth_rest.reset(s, reason + "，倒计时待核实")
            messages.append(reason)
            break
        facts = _bill(page, job, state, day)
        require(
            policy.allowed(p, usage, target, facts) and policy.check_bill(state, target, facts),
            "费用、作战记录、材料或保留资源不满足本步要求，未提交。",
        )
        go = page.label(BUTTONS[kind], SUBMIT)
        require(not s.finish_requested(), "已申请停止，未提交。")
        s.begin(target, facts)
        result = _tap(s, page, go)
        result.safe()
        result.label(RESULTS[kind], FULL)
        evidence = result.unit(job, result=True)
        evidence["stock"], _ = result.materials(job, result=True)
        evidence["name"] = job["name"]
        if kind == "level":
            evidence["xp"] = result.field(FULL, r"(?:当前经验|EXP)", "升级后经验")
        if kind == "mastery":
            require(result.field(FULL, "目标专精", "训练目标") == job["to"], "专精目标不符。")
            observed = rotation.utc_now()
            seconds = _countdown(result)
            require(_running(result) and seconds, "未能唯一核实训练倒计时。")
            evidence["training_seconds"] = seconds
            evidence["in_training"] = True
        if kind == "finish":
            evidence["complete"] = True
        _home(s, result)
        evidence["home"] = True
        s.verified(evidence)
        if kind == "mastery" and p.growth_sanity and s.growth_binding:
            _observe_room(s, "busy", seconds, job, observed)
            messages.append(_recheck(s, observed, seconds, target))
            break
        if kind == "finish":
            _observe_room(s, "idle")
        messages.append(target)
        if single or kind in ("mastery", "finish"):
            break
    return "，".join(messages) or "本轮养成额度已用尽。"
