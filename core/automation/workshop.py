"""Submit one batch and reconcile its exact fee, inputs, primary output and bonus."""

import re

from core.automation import depot, workshop_meter
from core.automation.daily_screen import DailyScreen
from core.automation.ledger import game_label
from core.automation.session import LiveSession
from core.automation.shop_screen import require
from core.planners.monthly_card import game_date
from core.services import workshop_data

BODY = (0, 75, 1280, 710)
HEADER = (0, 0, 1280, 175)
NUMBER = r"(0|[1-9][0-9]{0,9})"
TABS = {
    None: {"养成材料", "精英材料"},
    "chip": {"芯片", "芯片转换"},
    "book": {"技巧概要", "技巧概要合成"},
    "building": {"基建材料"},
}
QUANTITY = r"(?:加工|合成|转换)数量"
YIELD = r"(?:产出|产物|成品)(?:数量)?"


def _matches(job, rule):
    if not rule:
        return False
    if "category" not in rule:
        return "category" not in job and "output" not in job
    return (job.get("category") == rule["category"] and type(job.get("output")) is int
            and job["output"] == rule["output"] and job.get("parts") == rule["parts"]
            and type(job.get("cost")) is int and job["cost"] == rule["cost"])


def _rule(name, job):
    if job.get("category") == "building":
        if "padding" in job and isinstance(job.get("parts"), dict):
            return workshop_data.padding_recipe(name, job["parts"])
        return None
    return workshop_data.recipe(name) or workshop_data.extra_recipe(name)


class WorkshopPage(DailyScreen):
    def safe(self):
        self.back()
        require(
            not self.popup()
            and "取消" not in self.text
            and all("确认" not in t or t in ("确认加工", "确认转换") for t, _, _ in self.words)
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

    def listing(self, category=None):
        self.safe()
        self.label(TABS[category], BODY)
        require(
            not re.search(QUANTITY + "|开始加工|开始转换|确认加工|确认转换", self.text),
            "未核实加工站配方列表。",
        )

    def choice(self, job):
        product = game_label(job["name"])
        words = self.inside(BODY)
        if product != "家具零件":
            labels = {product}
            if job.get("category") == "building":
                labels.update({product + "×1", product + "X1"})
            return self.label(labels, BODY) if any(t in labels for t, _, _ in words) else None

        # Six different inputs produce furniture parts. Two even show ×8.
        # Never pick by list position, product name or stack size alone.
        source = game_label(next(iter(job["parts"])))
        titles, materials, choices = [], [], []
        for text, x, y in words:
            if m := re.fullmatch(r"家具零件(?:[×X]([1-9][0-9]?))?", text):
                titles.append((x, y, int(m[1]) if m[1] else None))
            elif re.fullmatch(rf"(?:原料:?)?{re.escape(source)}(?:[×X]1)?→家具零件[×X]{job['output']}", text):
                choices.append(self.xy(x, y))
            elif ((m := re.fullmatch(r"(?:原料:?)?(.+?)(?:[×X]1)?", text))
                  and workshop_data.padding_recipe(product, {m[1]: 1})):
                materials.append((x, y, m[1]))

        def same_tile(a, b):
            return abs(a[0] - b[0]) <= 75 and 12 <= abs(a[1] - b[1]) <= 76

        for title in titles:
            near = [m for m in materials if same_tile(title, m)]
            if not any(m[2] == source for m in near):
                continue
            require(len(near) == 1 and sum(same_tile(t, near[0]) for t in titles) == 1
                    and title[2] in (None, job["output"]), "建材分解原料与单批产量无法唯一匹配。")
            choices.append(self.xy(*title[:2]))
        require(len(choices) <= 1, "建材分解配方重复。")
        return choices[0] if choices else None

    def detail(self, job):
        self.safe()
        require(not any(t in self.text for t in ("未解锁", "尚未解锁", "解锁条件", "配方锁定")),
                "本号尚未核实加工配方已解锁。")
        product = re.escape(game_label(job["name"]))
        title = self.single(BODY, product + r"(?:[×X]" + NUMBER + ")?", "加工成品")
        require(self.field(BODY, QUANTITY, "加工批数") == 1, "只允许加工一批。")
        yields = [int(title[1])] if title[1] is not None else []
        if any(re.fullmatch(YIELD + r"[:×X]?[0-9]*", t) for t, _, _ in self.inside(BODY)):
            yields.append(self.field(BODY, YIELD, "单批产出"))
        expected = job.get("output", 1)
        require((yields or expected == 1) and all(n == expected for n in yields),
                "单批加工产出与配方不符。")
        money = self.field((520, 0, 1280, 165), "龙门币", "龙门币余额")
        cost = self.field(BODY, r"(?:消耗|费用)(?:龙门币)?", "单次加工费用")
        require(cost == job["cost"], "加工费用与本地配方不符。")
        owned = self.field(BODY, r"(?:当前)?持有(?:数量)?", "成品库存")
        parts = {}
        labels = {game_label(k): k for k in job["parts"]}
        ingredients = "|".join(re.escape(k) for k in sorted(labels, key=len, reverse=True))
        meters, words = workshop_meter.split(self.inside(BODY))
        for text, x, y in words:
            if "/" not in text:
                continue
            if re.fullmatch(r"(?:加工)?心情:?[0-9]{1,2}/24", text):
                continue
            if re.fullmatch(NUMBER + "/" + NUMBER, text):
                nearby = [
                    t
                    for t, a, b in words
                    if t in labels and abs(x - a) <= 60 and 12 <= y - b <= 72
                ]
                require(len(nearby) == 1, "加工用量无法唯一匹配原料。")
                text = nearby[0] + ":" + text
            m = re.fullmatch(f"({ingredients})[:×X]?" + NUMBER + "/" + NUMBER, text)
            require(
                m is not None
                and labels[m[1]] not in parts
                and int(m[3]) == job["parts"][labels[m[1]]],
                "原料名称或加工用量异常。",
            )
            parts[labels[m[1]]] = int(m[2])
        require(parts.keys() == job["parts"].keys(), "未读全本次加工原料。")
        return money, owned, parts, meters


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


def _exit(s, page, category):
    listing = _tap(s, page, page.back())
    listing.listing(category)
    base = _tap(s, listing, listing.back())
    _base(base)
    s.tap(base.frame, *base.back(), wait=2)
    s.home()


def _operator(page, worker):
    from core.automation.workshop_staff import _mood

    names = [t for t, _, _ in page.inside(BODY) if t.startswith("加工干员:")]
    require(names == ["加工干员:" + game_label(worker["name"])], "加工干员与核实的排班不一致。")
    use = page.field(BODY, r"(?:心情消耗|消耗心情)", "单件心情消耗")
    require(use == worker["use"], "配方实际消耗的心情与计划不符。")
    return _mood(page)


def _drops(page, name, rule):
    """A self-drop may be a separate labeled bonus or included in the main stack."""
    pool = {game_label(k): k for k in rule["drops"]}
    product, output = game_label(name), rule.get("output", 1)
    primary, result, markers = [], {}, 0
    for text, _, _ in page.inside(BODY):
        item = re.sub(r"^副产(?:品|物):?", "", text)
        marked = item != text
        markers += int(marked)
        if not item:
            continue
        if not marked and not re.search(r"[×X][0-9]", item):
            require(item != product and item not in pool, "加工回执缺少物品数量。")
            continue
        match = re.fullmatch(r"(.+)[×X]([1-9][0-9]?)", item)
        require(match, "加工完成回执数量不明。")
        label, n = match[1], int(match[2])
        if label == product and not marked and n >= output:
            primary.append(n)
            continue
        require(n == 1 and label in pool and not result, "副产品品种或数量异常，暂停后续加工。")
        result[pool[label]] = 1
    stacked = primary == [output + 1] or (output == 1 and primary == [1, 1] and markers == 1)
    if stacked and product in pool and not result:
        result[name] = 1
    else:
        require(primary == [output], "未能唯一核实单批加工完成回执。")
    require(markers <= len(result), "未读全副产品回执，等待核实。")
    return result


def valid_worker(worker, rule):
    return (
        isinstance(worker, dict) and worker.keys() - {"meter"} == {"name", "mood", "use", "skill", "rate", "pool"}
        and isinstance(worker["name"], str) and bool(worker["name"])
        and type(worker["mood"]) is int and type(worker["use"]) is int
        and 0 <= worker["use"] <= worker["mood"] <= 24 and worker["mood"] > 0
        and isinstance(worker["skill"], str)
        and type(worker["rate"]) in (int, float) and 0 <= worker["rate"] <= 100
        and isinstance(worker["pool"], list) and bool(worker["pool"])
        and all(isinstance(k, str) and k in rule["drops"] for k in worker["pool"])
        and workshop_meter.matches(worker, rule)
    )


def valid_pad(facts, rule):
    """Check one surplus-only recipe both before payment and when settling the claim."""
    from core.automation import training_supply

    pad, worker = facts.get("padding"), facts.get("worker")
    name, stock, parts = facts.get("name"), facts.get("stock"), facts.get("parts")
    if (not isinstance(pad, dict) or pad.keys() != {"target", "reserve"}
            or not isinstance(pad["target"], str) or not isinstance(name, str) or name == pad["target"]
            or not isinstance(stock, dict) or not isinstance(parts, dict) or not parts
            or not isinstance(pad["reserve"], dict)
            or not _matches(facts, rule) or not valid_worker(worker, rule)):
        return False
    reserve = pad["reserve"]
    if (stock.keys() != parts.keys() or reserve.keys() != parts.keys()
            or any(type(n) is not int or n < 0 for n in [*parts.values(), *stock.values(), *reserve.values()])
            or any(stock[k] - n < reserve[k] for k, n in parts.items())
            or type(facts.get("cost")) is not int or facts["cost"] != rule["cost"]):
        return False
    if "category" not in rule:
        ordinary = training_supply.recipe(name)
        if not ordinary or rule["mood"] not in (1, 2) or parts != ordinary["parts"]:
            return False
    elif rule["category"] != "building":
        return False
    target = workshop_data.recipe(pad["target"]) or workshop_data.extra_recipe(pad["target"])
    meter = worker.get("meter")
    return bool(
        target and target["mood"] in (1, 2, 4)
        and meter and meter["name"] == "因果"
        and meter["before"] + max(meter["gain"], target["mood"]) < meter["limit"]
        and worker["mood"] >= worker["use"] + target["mood"]
        and worker["pool"] == sorted(rule["drops"])
    )


def settled(target, facts, evidence):
    rule = _rule(target, facts)
    worker, drops, parts = facts["worker"], evidence.get("drops"), evidence.get("stock")
    if "padding" in facts and (facts.get("name") != target or not valid_pad(facts, rule)):
        return False
    if (not _matches(facts, rule) or not valid_worker(worker, rule) or not isinstance(drops, dict)
            or len(drops) > 1 or not drops.keys() <= rule["drops"].keys()
            or not drops.keys() <= set(worker["pool"])
            or not all(type(n) is int and n == 1 for n in drops.values())
            or not isinstance(parts, dict) or not all(type(n) is int for n in parts.values())):
        return False
    return (
        evidence.get("item") == target and evidence.get("worker") == worker["name"]
        and evidence.get("receipt") is True and evidence.get("home") is True
        and all(type(evidence.get(k)) is int for k in ("after", "quantity", "product_after", "mood_after"))
        and evidence["quantity"] == 1
        and evidence["after"] == facts["before"] - facts["cost"]
        and evidence["product_after"] == facts["product_before"] + rule.get("output", 1) + drops.get(target, 0)
        and evidence["mood_after"] == worker["mood"] - worker["use"] >= 0
        and workshop_meter.reconciled(worker, bool(drops), evidence)
        and parts == {k: facts["stock"][k] - n + drops.get(k, 0) for k, n in facts["parts"].items()}
    )


def _open(s, templates, job, worker, *, preview=False):
    rule = _rule(job["name"], job)
    require(_matches(job, rule) and ("category" not in rule or worker), "加工站配方与计划不符。")
    if "padding" in job:
        require(not preview and valid_pad({**job, "worker": worker}, rule),
                "垫刀原料、保留量、心情或因果条件不符。")
    if preview:
        require(worker and workshop_meter.matches(worker, rule, preview=True), "不符合因果或业报复核条件。")
    elif worker:
        require(valid_worker(worker, rule), "加工干员或因果、业报状态不明。")
    home = DailyScreen(s.home(), templates)
    require(not home.popup(), "首页存在弹窗。")
    base = _tap(s, home, home.label({"基建"}, BODY))
    listing = _tap(s, base, _base(base))
    category = job.get("category")
    labels = {t for t, _, _ in listing.inside(BODY)}
    if not listing.choice(job) and any(names & labels for key, names in TABS.items() if key != category):
        listing.listing(category)
        listing = _tap(s, listing, listing.label(TABS[category], BODY))
    for attempt in range(6):
        listing.listing(category)
        point = listing.choice(job)
        if point:
            break
        require(attempt < 5 and "已到底" not in listing.text, "找不到目标加工配方。")
        s.swipe(listing.frame, *listing.xy(460, 590), *listing.xy(460, 185), wait=1.3)
        listing = WorkshopPage(s.capture(), templates)
    page = _tap(s, listing, point, detail=True)
    money, owned, stock, meters = page.detail(job)
    if worker:
        require(_operator(page, worker) == worker["mood"] >= worker["use"], "加工前干员心情已变化。")
    require(stock == job["stock"] and owned == job["product_before"], "加工站与仓库库存不一致。")
    require(all(stock[k] >= n for k, n in job["parts"].items()), "本批原料不足。")
    return page, money, meters, rule


def read_meters(s, templates, job, worker):
    """Leave the bill without submitting. Some screens show both counters."""
    page, _, meters, _ = _open(s, templates, job, worker, preview=True)
    name = worker["meter"]["name"]
    require(name in meters, f"未能核实九色鹿的{name}进度。")
    _exit(s, page, job.get("category"))
    return meters


def read_meter(s, templates, job, worker):
    return read_meters(s, templates, job, worker)[worker["meter"]["name"]]


def _one(s, templates, job, token, day, *, worker=None, readings=None):
    page, money, meters, rule = _open(s, templates, job, worker)
    category = job.get("category")
    meter = worker.get("meter") if worker else None
    if meter:
        require(meters.get(meter["name"]) == meter["before"], "因果或业报读数已变化，请重新排产。")
        require(all(k not in meters or meters[k] == n for k, n in (readings or {}).items()),
                "双保底决策所用的计数已变化，请重新排产。")
    if money - job["cost"] < job["floor"] or s.finish_requested():
        _exit(s, page, category)
        return False
    buttons = {"开始加工", "确认加工"}
    if category == "chip":
        buttons.update(("开始转换", "确认转换"))
    go = page.label(buttons, (720, 510, 1280, 720))
    s.begin(
        job["name"],
        {
            **job,
            **({"worker": worker} if worker else {}),
            "templates": s.daily_digest,
            "game_day": day,
            "scan": token,
            "before": money,
            "quantity": 1,
        },
    )
    receipt = _tap(s, page, go)
    labels = {"加工完成", "获得物资", "获得物品"}
    if category == "chip":
        labels.add("转换完成")
    receipt.label(labels, (0, 0, 1280, 345))
    drops = {}
    if worker:
        drops = _drops(receipt, job["name"], rule)
        require(drops.keys() <= set(worker["pool"]), "实际副产品与干员技能不符，暂停核实。")
    else:
        receipt.single(BODY, re.escape(game_label(job["name"])) + "[×X]1", "单件加工完成回执")
    post = _tap(s, receipt, receipt.xy(645, 630), detail=True)
    after, output, parts, readings = post.detail(job)
    evidence = {}
    if worker:
        mood = _operator(post, worker)
        require(mood == worker["mood"] - worker["use"], "加工前后心情不符，暂停后续操作。")
        evidence.update(worker=worker["name"], mood_after=mood, drops=drops)
        if meter:
            evidence["meter_after"] = readings.get(meter["name"])
            require(all(readings.get(k) == v for k, v in meters.items() if k != meter["name"]),
                    "未参与本次加工的九色鹿计数已变化或无法复核。")
            require(workshop_meter.reconciled(worker, bool(drops), evidence),
                    "实际副产品与因果或业报进度不符，等待核实。")
    require(
        after == money - job["cost"]
        and output == job["product_before"] + rule.get("output", 1) + drops.get(job["name"], 0)
        and parts == {k: job["stock"][k] - n + drops.get(k, 0) for k, n in job["parts"].items()},
        "加工前后账目不符。",
    )
    _exit(s, post, category)
    s.verified(
        {
            "after": after,
            "product_after": output,
            "stock": parts,
            "quantity": 1,
            "item": job["name"],
            **evidence,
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
