"""Synthetic recipe tabs, one-batch bills and dual progress counters. No device I/O."""

from copy import deepcopy
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_operator_daily as op
import test_rewards as rewards
import test_training_daily as tr

from core.automation import workshop
from core.automation.session import ActionBlocked
from core.services import workshop_data

TEMPLATES = {"Return": rewards.IMAGES["Return"].convert("L")}
CHIP = "近卫芯片组"
BOOK = "技巧概要·卷3"


def batch(name=CHIP, before=39):
    rule = workshop_data.extra_recipe(name) or workshop_data.recipe(name)
    if "category" in rule:
        job = {k: rule[k] for k in ("category", "parts", "output", "cost")}
    else:
        from core.automation.training_supply import recipe

        job = recipe(name)
    job.update(name=name, stock={k: n + 1 for k, n in job["parts"].items()}, product_before=2, floor=500)
    gain = rule["mood"]
    meter = {"name": "业报" if gain == 8 else "因果", "limit": 80 if gain == 8 else 40,
             "before": before, "gain": gain}
    worker = {"name": "九色鹿", "pool": sorted(rule["drops"]), "mood": 24, "use": gain, "meter": meter,
              "rate": 100 if before is not None and before + gain >= meter["limit"] else 10,
              "skill": meter["name"]}
    return job, worker


def listing(job):
    tab = {"chip": "芯片", "book": "技巧概要", None: "精英材料"}[job.get("category")]
    return tr.page("加工站", (tab, 210, 200), (job["name"], 580, 300))


def bill(job, worker, value, *, after=False, drop="", split=False):
    meter = worker["meter"]
    n = job.get("output", 1)
    title = job["name"] + (f"×{n}" if n > 1 else "")
    amount = job["product_before"] + (n + int(drop == job["name"]) if after else 0)
    money = 500 + (0 if after else job["cost"])
    mood = 24 - (worker["use"] if after else 0)
    parts = [(f"{k}:{1 + int(drop == k) if after else job['stock'][k]}/{n}", 445 + i * 159, 435)
             for i, (k, n) in enumerate(job["parts"].items())]
    progress = f"{value}/{meter['limit']}"
    lines = ([(meter["name"], 290, 363), (progress, 387, 363)] if split else
             [(meter["name"] + ":" + progress, 290, 363)])
    return tr.page(
        "加工站", (title, 940, 197), ("加工数量1", 954, 410), (f"龙门币:{money}", 1010, 60),
        (f"消耗:{job['cost']}", 942, 554), (f"持有:{amount}", 931, 228), *parts,
        ("加工干员:" + worker["name"], 260, 175), (f"心情:{mood}/24", 270, 230),
        (f"心情消耗:{worker['use']}", 281, 280), *lines, ("开始加工", 1000, 650),
    )


def session(job, *frames):
    s = battle.Session(tr.base(), listing(job), *frames, listing(job), tr.base())
    s.home.return_value = op.home()
    s.daily_digest = "fixture"
    s.finish_requested = Mock(return_value=False)
    return s


def submit(s, job, worker):
    return workshop._one(s, TEMPLATES, job, "1" * 32, "2026-11-01", worker=worker)


@pytest.mark.parametrize("target,observed,split", [
    (CHIP, 39, True), (BOOK, 0, False), ("固源岩组", 38, False), ("聚合剂", 72, True),
])
def test_meter_probe_enters_but_never_submits_a_bill(target, observed, split):
    job, worker = batch(target, before=None)
    page = bill(job, worker, observed, split=split)
    other = "因果:24/40" if worker["use"] == 8 else "业报:32/80"
    page.lines.extend(battle.frame((other, 285, 398)).lines)
    s = session(job, page)
    assert workshop.read_meter(s, TEMPLATES, job, worker) == observed
    assert worker["meter"]["before"] is None and not s.claims and not s.outcomes
    assert ("tap", 1000, 650) not in s.actions and s.home.call_count == 2


@pytest.mark.parametrize("bad", [
    "因果:40/40", "业报:32/80", "因果:33/80", "因果:03/40", "因果:39", "38/40", "", "duplicate",
])
def test_missing_duplicate_or_wrong_meter_never_promotes_a_guess(bad):
    job, worker = batch(before=None)
    page = bill(job, worker, 38)
    if bad == "duplicate":
        page.lines.extend(battle.frame(("因果:37/40", 290, 408)).lines)
    else:
        next(t for t in page.lines if "因果" in t["text"])["text"] = bad
    s = session(job, page)
    with pytest.raises(ActionBlocked):
        workshop.read_meter(s, TEMPLATES, job, worker)
    assert not s.claims and not s.outcomes and ("tap", 1000, 650) not in s.actions


@pytest.mark.parametrize("target,before,after,drop,style", [
    (CHIP, 38, 0, CHIP, "stack"), (CHIP, 39, 1, "特种芯片组", "bonus"),
    (CHIP, 39, 39, "先锋芯片组", "bonus"), ("近卫芯片", 15, 16, "", "plain"),
    (BOOK, 38, 0, BOOK, "bonus"), (BOOK, 39, 1, BOOK, "stack"),
    ("技巧概要·卷2", 9, 9, "技巧概要·卷2", "bonus"), ("固源岩组", 38, 0, "固源岩", "bonus"),
    ("聚合剂", 72, 0, "异铁块", "bonus"),
])
def test_one_batch_receipt_distinguishes_primary_from_actual_bonus(target, before, after, drop, style):
    job, worker = batch(target, before)
    n = job.get("output", 1)
    receipt = battle.frame("加工完成", (f"{target}×{n + int(style == 'stack')}", 630, 306))
    if style == "bonus":
        receipt.lines.extend(battle.frame((f"副产品:{drop}×1", 900, 343)).lines)
    s = session(job, bill(job, worker, before), receipt, bill(job, worker, after, after=True, drop=drop))
    assert submit(s, job, worker)
    facts, result = s.claims[0][2], s.outcomes[0][1]
    assert facts["quantity"] == result["quantity"] == 1 and result["meter_after"] == after
    assert result["product_after"] == 2 + n + int(target == drop)
    assert result["drops"] == ({drop: 1} if drop else {})
    assert workshop.settled(target, facts, result)
    assert not workshop.settled(target, facts, {**result, "meter_after": None})
    assert not workshop.settled(target, facts, {**result, "product_after": 2 + n - 1})
    assert not workshop.settled(target, {**facts, "output": 3}, result)


def test_confirm_chip_tab_before_opening_target_and_match_explicit_output():
    job, worker = batch()
    page = bill(job, worker, 39)
    next(t for t in page.lines if t["text"] == CHIP + "×2")["text"] = CHIP
    page.lines.extend(battle.frame(("产出数量2", 906, 270)).lines)
    tabs = tr.page("加工站", ("精英材料", 83, 260), ("芯片", 210, 200))
    s = session(job, page)
    s.capture.side_effect = [tr.base(), tabs, listing(job), page, listing(job), tr.base()]
    assert workshop.read_meter(s, TEMPLATES, job, worker) == 39
    assert s.actions[2] == ("tap", 210, 200) and not s.claims


def test_disabled_counters_keep_an_ordinary_deer_job_free_of_unverified_progress():
    job, worker = batch("固源岩组", before=12)
    page = bill(job, worker, 12)
    post = bill(job, worker, 14, after=True)
    for image in (page, post):
        image.lines = [row for row in image.lines if not row["text"].startswith("因果")]
    worker.pop("meter")
    s = session(job, page, battle.frame("加工完成", ("固源岩组×1", 557, 260)), post)
    assert submit(s, job, worker)
    facts, result = s.claims[0][2], s.outcomes[0][1]
    assert "meter_after" not in result and workshop.settled(job["name"], facts, result)
    assert not workshop.settled(job["name"], facts, {**result, "meter_after": 14})


def test_unrelated_counter_must_not_change_during_a_chip_conversion():
    job, worker = batch(before=36)
    page, post = bill(job, worker, 36), bill(job, worker, 38, after=True)
    page.lines.extend(battle.frame(("业报:32/80", 270, 400)).lines)
    post.lines.extend(battle.frame(("业报:40/80", 270, 400)).lines)
    s = session(job, page, battle.frame("转换完成", (CHIP + "×2", 625, 358)), post)
    with pytest.raises(ActionBlocked, match="未参与"):
        submit(s, job, worker)
    assert len(s.claims) == 1 and not s.outcomes


@pytest.mark.parametrize("bad", [
    "amount", "blank", "meter", "locked", "worker", "quantity", "cost", "output", "category", "funds",
])
def test_conflicts_block_conversion_before_confirming(bad):
    job, worker = batch()
    page = bill(job, worker, 39)
    edits = {"amount": (CHIP + "×2", CHIP + "×1"), "blank": (CHIP + "×2", CHIP),
             "meter": ("因果:39/40", "因果:38/40"), "worker": ("加工干员:九色鹿", "加工干员:年"),
             "quantity": ("加工数量1", "加工数量2"), "cost": ("消耗:0", "消耗:200")}
    if bad in edits:
        old, new = edits[bad]
        next(t for t in page.lines if t["text"] == old)["text"] = new
    elif bad in ("output", "category"):
        job[bad] = 1 if bad == "output" else "book"
    else:
        page.lines.extend(battle.frame(("未解锁" if bad == "locked" else "购买", 701, 365)).lines)
    s = session(job, page)
    with pytest.raises(ActionBlocked):
        submit(s, job, worker)
    assert not s.claims and not s.outcomes and ("tap", 1000, 650) not in s.actions


@pytest.mark.parametrize("bad", [
    "missing", "wrong_counter", "unreadable", "wrong_tier", "wrong_primary", "duplicate", "stock",
])
def test_unverified_result_never_closes_or_repeats_the_claim(bad):
    job, worker = batch()
    bonus = {"missing": "", "wrong_tier": "先锋芯片"}.get(bad, CHIP)
    primary = 1 if bad == "wrong_primary" else 2
    receipt = battle.frame("加工完成", (f"{CHIP}×{primary}", 512, 338))
    if bonus:
        receipt.lines.extend(battle.frame((f"副产品:{bonus}×1", 722, 355)).lines)
    if bad == "duplicate":
        receipt.lines.append(deepcopy(receipt.lines[-1]))
    after = {"wrong_counter": 0, "unreadable": "?"}.get(bad, 1)
    post = bill(job, worker, after, after=True, drop="" if bad == "stock" else bonus)
    s = session(job, bill(job, worker, 39), receipt, post)
    with pytest.raises(ActionBlocked):
        submit(s, job, worker)
    assert len(s.claims) == 1 and not s.outcomes and s.actions.count(("tap", 1000, 650)) == 1
