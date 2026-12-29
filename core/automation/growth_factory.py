"""Submit one dualchip and collect only the output of that same guarded operation."""

import math
import re
import time
from datetime import timedelta

from core.automation import base_special
from core.automation.daily_screen import DailyScreen
from core.automation.riic_screen import require
from core.automation.session import ActionBlocked, LiveSession
from core.services.items import ITEMS

FULL = (0, 0, 1280, 720)
BODY = (0, 75, 1280, 710)
ACTION = (690, 450, 1280, 720)
START = {"开始生产", "确认生产", "开始制造", "确认制造"}
COLLECT = {"收取", "收取产物", "收取成品", "领取产物"}
PACKS = {
    name: ITEMS[key[:-1] + "2"][0]
    for key, (name, group, _) in ITEMS.items()
    if group == "chip" and name.endswith("双芯片")
}
STATION = re.compile(r"制造站([1-9])")
STAFF = re.compile(r"(?:进驻干员|进驻人数|已进驻|进驻):?([0-3])(?:/([1-3])|人)?")
AUTO_OFF = re.compile(r"(?:收取时)?自动补货:?(?:已关闭|关闭|关|OFF)")
IDLE = {"空闲", "生产空闲", "暂无生产计划", "未安排生产"}
RUNNING = {"生产中", "制造中"}
READY = {"生产完成", "制造完成", "生产完毕"}
NUMBER = r"(0|[1-9][0-9]{0,5})"
COUNTDOWN = re.compile(
    r"(?:(?:生产|制造)?(?:剩余时间|剩余|倒计时):?)?([0-9]{2}):([0-5][0-9]):([0-5][0-9])"
)
POLL_LIMIT = 60


class FactoryPage(DailyScreen):
    def safe(self, *, receipt=False):
        require(
            (receipt or not self.popup())
            and not any(
                word in self.text for word in (
                    "取消", "替换", "更换配方", "中止", "撤销", "无人机", "加速", "立即完成",
                    "购买", "支付", "充值", "兑换", "至纯源石", "合成玉", "一键收取", "全部收取",
                    "未解锁", "等级不足", "材料不足", "无法生产", "消耗龙门币", "额外费用",
                )
            )
            and all("确认" not in t or t in START for t, _, _ in self.words)
            and all(
                "补货" not in t or AUTO_OFF.fullmatch(t) or t == "自动补货"
                for t, _, _ in self.words
            ),
            "制造站存在其他操作、自动补货或未核实弹窗。",
        )
        if not receipt:
            self.back()

    def overview(self):
        self.safe()
        require(
            any(t in {"基建", "进驻总览", "控制中枢"} for t, _, _ in self.words),
            "未核实基建总览。",
        )

    def station(self, number):
        self.safe()
        labels = [t for t, _, _ in self.words if STATION.fullmatch(t)]
        require(labels == [f"制造站{number}"], "制造站编号与指定站点不符。")

    def state(self, number):
        self.station(number)
        staff = self.single(FULL, STAFF, "进驻干员人数")
        require(
            0 < int(staff[1]) <= int(staff[2] or 3)
            and not any(t in self.text for t in ("无人进驻", "未进驻", "无法工作")),
            "制造站没有可核实的进驻干员。",
        )
        replenishment = [(t, x, y) for t, x, y in self.words if "补货" in t]
        require(len(replenishment) == 1, "自动补货状态缺失或冲突。")
        text, x, y = replenishment[0]
        if text == "自动补货":
            switches = [
                t for t, a, b in self.words
                if 0 < a - x <= 175 and abs(y - b) <= 16
            ]
            require(len(switches) == 1, "无法核实自动补货开关。")
            text += switches[0]
        require(AUTO_OFF.fullmatch(text), "自动补货未明确关闭。")
        queue = self.field(FULL, r"(?:生产队列|当前队列|队列数量)", "生产队列")
        ready = self.field(FULL, r"(?:待收取|待领取)(?:数量)?", "待收取数量")
        states = [t for t, _, _ in self.words if t in IDLE | RUNNING | READY]
        require(len(states) == 1, "制造站状态不唯一。")
        return states[0], queue, ready

    def idle(self, number):
        state, queue, ready = self.state(number)
        require(
            state in IDLE and queue == ready == 0
            and not any(t in COLLECT for t, _, _ in self.words),
            "指定制造站并非空闲或已有待收取产物，不改动原订单。",
        )

    def countdown(self):
        """Read only a single unambiguous duration on a verified running order."""
        times = [(t, x, y) for t, x, y in self.words if t.count(":") >= 2 or re.search(r"[0-9]:[0-9]", t)]
        if len(times) != 1 or times[0] not in self.inside(BODY):
            return None
        text, x, y = times[0]
        match = COUNTDOWN.fullmatch(text)
        if not match:
            return None
        if text[0].isdigit():
            # Refuse a detached clock attributed to a different field, e.g. staff.
            labels = [t for t, a, b in self.words if 0 < x - a <= 210 and abs(y - b) <= 16]
            if labels and (len(labels) != 1 or not COUNTDOWN.fullmatch(labels[0] + text)):
                return None
        hours, minutes, seconds = map(int, match.groups())
        return hours * 3600 + minutes * 60 + seconds or None

    def product(self, name):
        products = [
            t for t, _, _ in self.words
            if "双芯片" in t or "作战记录" in t or t in {"赤金", "源石碎片"}
        ]
        require(products == [name], "双芯片成品不唯一或与本次缺口不符。")

    def confirm(self, job):
        self.idle(job["station"])
        self.product(job["name"])
        require(
            self.field(BODY, r"(?:生产|制造|订单)数量", "单次生产数量") == 1
            and self.field(BODY, r"(?:当前)?持有(?:数量)?", "成品库存") == job["product_before"],
            "仅允许生产一件且成品库存必须与回仓读数一致。",
        )
        stock = {}
        parts = job["parts"]
        labels = "|".join(map(re.escape, parts))
        for text, x, y in self.words:
            if "/" not in text or STAFF.fullmatch(text):
                continue
            if re.fullmatch(NUMBER + "/" + NUMBER, text):
                nearby = [
                    t for t, a, b in self.words
                    if t in parts and abs(x - a) <= 60 and 12 <= y - b <= 72
                ]
                require(len(nearby) == 1, "无法将制造用量对应到唯一的原料。")
                text = nearby[0] + ":" + text
            m = re.fullmatch(f"({labels})[:×X]?" + NUMBER + "/" + NUMBER, text)
            require(
                m and m[1] not in stock and int(m[3]) == parts[m[1]],
                "制造配方、原料或用量与本次目标不符。",
            )
            stock[m[1]] = int(m[2])
        require(stock == job["stock"], "制造站原料与当次仓库读数不符。")
        require(sum(t in START for t, _, _ in self.words) == 1, "制造提交入口不唯一。")
        return self.label(START, ACTION)

    def collect_button(self, job):
        state, queue, ready = self.state(job["station"])
        self.product(job["name"])
        if state in RUNNING and (queue, ready) == (1, 0):
            require(not any(t in COLLECT for t, _, _ in self.words), "生产中出现其他收取入口。")
            return None
        require(state in READY and (queue, ready) == (0, 1), "未核实本次单件制造完成。")
        require(sum(t in COLLECT for t, _, _ in self.words) == 1, "制造收取入口不唯一。")
        return self.label(COLLECT, ACTION)

    def receipt(self, name):
        self.safe(receipt=True)
        self.label({"获得物资", "获得物品", "获得道具"}, (0, 0, 1280, 350))
        outputs = [t for t, _, _ in self.words if "双芯片" in t or re.search(r"[×X][0-9]", t)]
        require(
            len(outputs) == 1 and re.fullmatch(re.escape(name) + r"[×X]1", outputs[0]),
            "未读取到本次双芯片的单件收取回执。",
        )
        require(
            all("点击空白" in t for t, _, _ in self.inside((570, 590, 710, 670))),
            "回执关闭区域存在未核实操作。",
        )


def _read(s, templates):
    return FactoryPage(s.capture(), templates, bill=True)


def _tap(s, page, point):
    s.tap(page.frame, *point, wait=1.5)
    return _read(s, page.templates)


def _enter(s, templates, number):
    home = DailyScreen(s.home(), templates)
    require(not home.popup(), "首页有未处理的奖励。")
    base = _tap(s, home, home.label({"基建"}, BODY))
    base.overview()
    if any(STATION.fullmatch(t) for t, _, _ in base.words):
        point = base.label({f"制造站{number}"}, BODY)
    else:
        # The base map can show only coloured rails. The room itself must still
        # display the configured number before any production controls are used.
        rails = base_special.stations(base, False)
        require(number <= len(rails) <= 9, "未找到指定编号的制造站。")
        point = base.point(rails[number - 1])
    room = _tap(s, base, point)
    if any(t in {"进驻信息", "干员进驻", "进驻干员"} for t, _, _ in room.words):
        room.station(number)
        room = _tap(s, room, room.label({"设施信息", "生产信息"}, BODY))
    return room


def _home(s, room):
    base = _tap(s, room, room.back())
    base.overview()
    s.tap(base.frame, *base.back(), wait=2)
    s.home()


def observe_room(s, number, state, seconds=None):
    if getattr(s, "growth_binding", None):
        observe = getattr(getattr(s, "ledger", None), "observe_growth_room", None)
        if callable(observe):
            require(not getattr(s, "pending", False), "有待核实操作，暂停登记制造站状态。")
            observe(s.account, "factory", number, state, seconds=seconds)


def _existing_order(s, room, number, *, current_recipe=False):
    """An existing order never belongs to this session, even for the same product."""
    from core.automation import growth_rest, rotation

    state, queue, ready = room.state(number)
    if state in IDLE:
        require(not any((t in START and not current_recipe) or t.count(":") >= 2 for t, _, _ in room.words),
                "空闲站点出现生产倒计时或提交按钮，停止制造。")
        return None
    if state in READY and ready > 0 and not queue:
        observe_room(s, number, "busy")
    if state not in RUNNING or not queue or ready or any(t in START | COLLECT for t, _, _ in room.words):
        return None
    seconds = room.countdown()
    observe_room(s, number, "busy", seconds)
    require(seconds, "指定制造站已有订单，剩余时间不明，不改动原订单。")
    due = rotation.utc_now() + timedelta(seconds=seconds)
    _home(s, room)
    due = max(due, rotation.utc_now() + timedelta(seconds=1))
    return growth_rest._schedule(s, due, f"制造站 {number} 已有订单，保留原订单，倒计时结束后复查")


def available_for_shift(s, templates, number):
    """Do not move production staff away from another order or a waiting product."""
    room = _enter(s, templates, number)
    if _existing_order(s, room, number):
        return False
    room.idle(number)
    _home(s, room)
    observe_room(s, number, "idle")
    return True


def _select(s, page, job):
    page.station(job["station"])
    choices = {"芯片", "双芯片", "芯片类"}
    if not any(t in PACKS for t, _, _ in page.words):
        page = _tap(s, page, page.label(choices, BODY))
    for attempt in range(4):
        page.station(job["station"])
        page.label({"选择配方", "生产配方", "选择生产配方"}, (0, 0, 1280, 190))
        if any(t == job["name"] for t, _, _ in page.inside(BODY)):
            return _tap(s, page, page.label({job["name"]}, BODY))
        require(
            attempt < 3 and "已到底" not in page.text and any(t in PACKS for t, _, _ in page.words),
            "找不到指定双芯片配方，不选择其他产品。",
        )
        s.swipe(page.frame, *page.xy(550, 580), *page.xy(550, 170), wait=1.3)
        page = _read(s, page.templates)


def _ready(s, page, job, submitted):
    linked = bool(getattr(s, "growth_binding", None))
    retries = 6 if linked else 5
    previous = None
    for attempt in range(retries + 1):
        if linked:
            require(not any(t in START for t, _, _ in page.words), "生产中出现提交入口，保留待核实记录。")
        button = page.collect_button(job)
        if button:
            elapsed = time.monotonic() - submitted
            # A clock anomaly or long suspension must not become a timing sample.
            duration = max(1, math.ceil(elapsed)) if 0 <= elapsed <= 600 else None
            return page, button, duration
        if attempt == retries:
            break
        delay = 1
        if linked:
            seconds = page.countdown()
            left = POLL_LIMIT - (time.monotonic() - submitted)
            if (not seconds or seconds > POLL_LIMIT or left <= 0
                    or previous is not None and seconds >= previous):
                break
            previous = seconds
            delay = min(10, seconds, left)
        s.wait(delay)
        page = _read(s, page.templates)
    raise ActionBlocked("双芯片仍在生产，保留待核实记录，不重复下单。")


def produce(s: LiveSession, templates, job, facts):
    """Return time to verified readiness, or a wake message before any submission."""
    require(
        isinstance(job, dict) and isinstance(facts, dict) and "Return" in templates,
        "制造任务或返回模板缺失。",
    )
    name, station = job.get("name"), job.get("station")
    policy = s.account.autopilot.daily
    multi = policy.growth_multi
    if multi:
        s.factory_product = None
    require(
        policy.growth_special and policy.growth_factory
        and type(station) is int
        and (
            (not multi and station == policy.growth_station)
            or (multi and policy.growth_income and policy.growth_sanity and policy.base_collect
                and station in policy.growth_factories and policy.growth_station in policy.growth_factories
                and (getattr(s, "growth_binding", None) or {}).get("income"))
        )
        and job.get("kind") == "factory" and isinstance(name, str) and name in PACKS
        and type(job.get("gap")) is int and job["gap"] > 0
        and type(job.get("product_before")) is int and 0 <= job["product_before"] < 999999
        and job.get("parts") == {PACKS[name]: 2, "芯片助剂": 1}
        and all(type(n) is int for n in job["parts"].values())
        and isinstance(job.get("stock"), dict)
        and job["stock"].keys() == job["parts"].keys()
        and all(type(n) is int and job["parts"][k] <= n <= 999999 for k, n in job["stock"].items())
        and facts.get("job") == job
        and type(facts.get("quantity")) is int and facts["quantity"] == 1
        and type(facts.get("cost")) is int and facts["cost"] == 0,
        "制造授权、缺口或双芯片用量不符。",
    )
    require(not getattr(s, "pending", False), "存在待核实记录，不能进入制造站。")
    require(not s.finish_requested() and s.remaining, "本轮已请求结束或达到提交上限。")
    room = _enter(s, templates, station)
    if multi:
        # An approved switch, when necessary, was its own settled action.
        # Never change recipes implicitly as part of the production bill.
        room.product(name)
    if getattr(s, "growth_binding", None):
        message = _existing_order(s, room, station, current_recipe=multi)
        if message:
            return message
    room.idle(station)
    observe_room(s, station, "idle")
    if multi and any(t in START for t, _, _ in room.words):
        bill = room
    else:
        recipes = _tap(s, room, room.label({"选择配方", "选择生产配方", "安排生产"}, BODY))
        bill = _select(s, recipes, job)
    go = bill.confirm(job)
    require(not s.finish_requested() and s.remaining, "本轮已请求结束或达到提交上限。")
    s.begin(name, facts)
    submitted = time.monotonic()
    page = _tap(s, bill, go)
    page, button, seconds = _ready(s, page, job, submitted)
    reward = _tap(s, page, button)
    reward.receipt(name)
    idle = _tap(s, reward, reward.xy(640, 630))
    idle.idle(station)
    if multi:
        idle.product(name)
    _home(s, idle)
    if multi:
        s.factory_product = name
    return seconds
