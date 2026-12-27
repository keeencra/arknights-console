"""One verified workshop unit per claim. No staffing changes, replenishment or by-product credit."""

import re

from core.automation import depot
from core.automation.daily_screen import DailyScreen
from core.automation.ledger import game_label
from core.automation.session import LiveSession
from core.automation.shop_screen import require
from core.planners.monthly_card import game_date

BODY = (0, 75, 1280, 710)
HEADER = (0, 0, 1280, 175)
NUMBER = r"(0|[1-9][0-9]{0,9})"


class WorkshopPage(DailyScreen):
    def safe(self):
        self.back()
        require(
            not self.popup()
            and "取消" not in self.text
            and all("确认" not in t or t == "确认加工" for t, _, _ in self.words)
            and not any(
                w in self.text
                for w in (
                    "购买",
                    "补充",
                    "至纯源石",
                    "合成玉",
                    "兑换",
                    "加速",
                    "无人机",
                    "支付",
                    "充值",
                )
            ),
            "加工站有弹窗或额外支付选项。",
        )
        self.label({"加工站", "材料加工"}, HEADER)

    def listing(self):
        self.safe()
        self.label({"养成材料", "精英材料"}, BODY)
        require(
            "加工数量" not in self.text and "合成数量" not in self.text, "未核实加工站配方列表。"
        )

    def detail(self, job):
        self.safe()
        self.label({game_label(job["name"])}, BODY)
        require(self.field(BODY, r"(?:加工|合成)数量", "加工数量") == 1, "只允许加工一件。")
        money = self.field((520, 0, 1280, 165), "龙门币", "龙门币余额")
        cost = self.field(BODY, r"(?:消耗|费用)(?:龙门币)?", "单次加工费用")
        require(cost == job["cost"], "加工费用与本地配方不符。")
        owned = self.field(BODY, r"(?:当前)?持有(?:数量)?", "成品库存")
        parts = {}
        ingredients = "|".join(re.escape(k) for k in sorted(job["parts"], key=len, reverse=True))
        for text, x, y in self.inside(BODY):
            if "/" not in text:
                continue
            if re.fullmatch(NUMBER + "/" + NUMBER, text):
                labels = [
                    t
                    for t, a, b in self.inside(BODY)
                    if t in job["parts"] and abs(x - a) <= 60 and 12 <= y - b <= 72
                ]
                require(len(labels) == 1, "加工用量无法唯一匹配原料。")
                text = labels[0] + ":" + text
            m = re.fullmatch(f"({ingredients})[:×X]?" + NUMBER + "/" + NUMBER, text)
            require(
                m is not None
                and m[1] in job["parts"]
                and m[1] not in parts
                and int(m[3]) == job["parts"][m[1]],
                "原料名称或加工用量异常。",
            )
            parts[m[1]] = int(m[2])
        require(parts.keys() == job["parts"].keys(), "未读全本次加工原料。")
        return money, owned, parts


def _tap(s, page, point, *, detail=False):
    s.tap(page.frame, *point, wait=1.6)
    return WorkshopPage(s.capture(), page.templates, bill=detail)


def _base(page):
    page.back()
    require(
        not page.popup() and any(w in page.text for w in ("基建", "进驻总览", "控制中枢")),
        "未核实基建总览。",
    )
    return page.label({"加工站"}, BODY)


def _exit(s, page):
    listing = _tap(s, page, page.back())
    listing.listing()
    base = _tap(s, listing, listing.back())
    _base(base)
    s.tap(base.frame, *base.back(), wait=2)
    s.home()


def _one(s, templates, job, token, day):
    home = DailyScreen(s.home(), templates)
    require(not home.popup(), "首页存在弹窗。")
    base = _tap(s, home, home.label({"基建"}, BODY))
    listing = _tap(s, base, _base(base))
    product = game_label(job["name"])
    for attempt in range(6):
        listing.listing()
        if any(t == product for t, _, _ in listing.inside(BODY)):
            break
        require(attempt < 5 and "已到底" not in listing.text, "找不到目标加工配方。")
        s.swipe(listing.frame, *listing.xy(460, 590), *listing.xy(460, 185), wait=1.3)
        listing = WorkshopPage(s.capture(), templates)
    page = _tap(s, listing, listing.label({product}, BODY), detail=True)
    money, owned, stock = page.detail(job)
    require(stock == job["stock"] and owned == job["product_before"], "加工站与仓库库存不一致。")
    if money - job["cost"] < job["floor"] or s.finish_requested():
        _exit(s, page)
        return False
    go = page.label({"开始加工", "确认加工"}, (720, 510, 1280, 720))
    s.begin(
        job["name"],
        {
            **job,
            "templates": s.daily_digest,
            "game_day": day,
            "scan": token,
            "before": money,
            "quantity": 1,
        },
    )
    receipt = _tap(s, page, go)
    receipt.label({"加工完成", "获得物资", "获得物品"}, (0, 0, 1280, 345))
    receipt.single(BODY, re.escape(product) + "[×X]1", "单件加工完成回执")
    post = _tap(s, receipt, receipt.xy(645, 630), detail=True)
    after, output, parts = post.detail(job)
    require(
        after == money - job["cost"]
        and output == owned + 1
        and parts == {k: stock[k] - n for k, n in job["parts"].items()},
        "加工前后账目不符。",
    )
    _exit(s, post)
    s.verified(
        {
            "after": after,
            "product_after": output,
            "stock": parts,
            "quantity": 1,
            "item": job["name"],
            "receipt": True,
            "home": True,
        }
    )
    return True


def execute(s: LiveSession) -> str:
    prepared = depot.prepare(s)
    p = s.account.autopilot.daily
    require(prepared[-1] and prepared[-1]["expand"], "本号未开启培养配方展开。")
    day = game_date()
    while True:
        token, report, message = depot.scan(s, *prepared)
        job = report["next_craft"]
        usage = s.ledger.daily_usage(s.account, day)
        summary = f"本次已合成 {s.verified_count} 件，今日加工支出 {usage['craft_lmd']} 龙门币。"
        if not job:
            return summary + message
        if (
            not s.remaining
            or s.finish_requested()
            or usage["crafted"] >= p.craft_limit
            or usage["craft_lmd"] + job["cost"] > p.craft_lmd_limit
        ):
            return summary + "达到加工额度或已请求结束。"
        if not _one(s, prepared[0], job, token, day):
            return summary + "龙门币不足以保留培养预算，或已请求结束。"
        if s.finish_requested():
            return f"已合成 {s.verified_count} 件，已按请求结束。"
