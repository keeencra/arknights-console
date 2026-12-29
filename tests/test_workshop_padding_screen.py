"""Only synthetic workshop and warehouse frames. No game session or real inventory."""

from unittest.mock import Mock

import pytest
import test_battles as battle
import test_material_daily as materials
import test_operator_daily as op
import test_training_daily as tr
import test_workshop_screen as screen

from core.automation import depot, workshop
from core.automation.session import ActionBlocked
from core.services import workshop_data


def batch(name="家具零件", source="基础加固建材", before=32):
    rule = workshop_data.padding_recipes()[name, source]
    job = {k: rule[k] for k in ("category", "parts", "output", "cost")}
    job.update(name=name, stock={source: job["parts"][source] + 1}, product_before=2, floor=500,
               padding={"target": "提纯源岩", "reserve": {source: 1}})
    worker = {
        "name": "九色鹿", "pool": sorted(rule["drops"]), "mood": 24, "use": rule["mood"],
        "meter": {"name": "因果", "limit": 40, "before": before, "gain": rule["mood"]},
        "rate": rule["rate"], "skill": "因果",
    }
    return job, worker


def session(menu, *frames):
    s = battle.Session(tr.base(), menu, *frames, menu, tr.base())
    s.home.return_value = op.home()
    s.daily_digest = "fixture"
    s.finish_requested = Mock(return_value=False)
    return s


@pytest.mark.parametrize("name,source", list(workshop_data.padding_recipes()))
@pytest.mark.parametrize("hit", [False, True])
def test_building_input_output_mood_and_real_hit(name, source, hit):
    job, worker = batch(name, source)
    drop = worker["pool"][0] if hit else ""
    n = job["output"]
    menu = tr.page("加工站", ("基建材料", 200, 185), (f"{name}×{n}", 550, 278), (source, 550, 325))
    receipt = battle.frame("加工完成", (f"{name}×{n}", 620, 331))
    if hit:
        receipt.lines.extend(battle.frame((f"副产物:{drop}×1", 830, 333)).lines)
    progress = 32 if hit else 32 + worker["use"]
    s = session(menu, screen.bill(job, worker, 32), receipt,
                screen.bill(job, worker, progress, after=True, drop=drop))
    assert screen.submit(s, job, worker)
    facts, result = s.claims[0][2], s.outcomes[0][1]
    assert result["product_after"] == 2 + n + int(drop == name)
    assert result["stock"] == {source: 1 + int(drop == source)}
    assert result["meter_after"] == progress
    assert result["drops"] == ({drop: 1} if hit else {})
    assert workshop.settled(name, facts, result)
    assert not workshop.settled(name, {**facts, "padding": None}, result)
    assert not workshop.settled(name, {**facts, "output": n + 1}, result)
    assert not workshop.settled(name, {**facts, "cost": job["cost"] + 1}, result)
    assert not workshop.settled(name, facts, {**result, "meter_after": 0})
    assert not workshop.settled(name, facts, {**result, "stock": {source: 0}})


@pytest.mark.parametrize("name", ["固源岩", "固源岩组"])
def test_low_elite_padding_obeys_real_ordinary_recipe_and_reserve(name):
    job, worker = screen.batch(name, 34)
    source = next(iter(job["parts"]))
    job["padding"] = {"target": "提纯源岩", "reserve": {source: 1}}
    s = screen.session(job, screen.bill(job, worker, 34), battle.frame("加工完成", (f"{name}×1", 620, 332)),
                       screen.bill(job, worker, 34 + worker["use"], after=True))
    assert screen.submit(s, job, worker)
    facts, result = s.claims[0][2], s.outcomes[0][1]
    assert workshop.settled(name, facts, result)
    assert not workshop.settled(name, {**facts, "parts": {source: 1}}, result)
    assert not workshop.settled(name, {**facts, "stock": {source: 1}}, result)


@pytest.mark.parametrize("bad", [
    "no_pad", "target", "source", "reserve", "bool", "stock", "mood", "worker", "meter",
    "no_meter", "target_ready", "crossing", "rate", "recipe", "output",
])
def test_unqualified_padding_does_not_even_open_the_workshop(bad):
    job, worker = batch()
    if bad == "no_pad":
        del job["padding"]
    if bad == "target":
        job["padding"]["target"] = "聚合剂"  # 8 mood goes into the other meter.
    if bad in ("source", "reserve", "bool"):
        job["padding"]["reserve"] = {"source": {"碳素": 0}, "reserve": {"基础加固建材": 2},
                                     "bool": {"基础加固建材": False}}[bad]
    if bad == "stock":
        job["stock"] = {"基础加固建材": True}
    if bad == "mood":
        worker["mood"] = 4
    if bad == "worker":
        worker["name"] = "年"
    if bad == "no_meter":
        del worker["meter"]
    if bad in ("meter", "target_ready", "crossing"):
        worker["meter"]["before"] = {"meter": None, "target_ready": 36, "crossing": 39}[bad]
        if bad == "crossing":
            worker["rate"] = 100
    if bad == "rate":
        worker["rate"] = 10
    if bad == "recipe":
        job["parts"] = {"基础加固建材": True}
    if bad == "output":
        job["output"] = 1
    s = battle.Session()
    with pytest.raises(ActionBlocked):
        screen.submit(s, job, worker)
    assert not s.actions and not s.home.called


def test_same_output_disassembly_requires_matching_source_before_and_after_opening():
    job, worker = batch()
    menu = tr.page("加工站", ("基建材料", 200, 185), ("家具零件×8", 460, 280), ("碳素", 460, 330),
                   ("家具零件×8", 780, 280), ("原料:基础加固建材×1", 780, 330))
    other, _ = batch(source="碳素")
    wrong = screen.bill(other, worker, 32)
    s = session(menu, wrong)
    with pytest.raises(ActionBlocked):
        screen.submit(s, job, worker)
    assert s.actions[-1] == ("tap", 780, 280) and not s.claims


@pytest.mark.parametrize("bad", ["missing", "ambiguous", "wrong_output", "duplicate"])
def test_uncertain_disassembly_tile_never_opens_a_bill(bad):
    job, worker = batch()
    labels = [("家具零件×16" if bad == "wrong_output" else "家具零件×8", 550, 278)]
    if bad != "missing":
        labels.append(("基础加固建材", 550, 325))
    if bad == "ambiguous":
        labels.append(("碳素", 600, 325))
    if bad == "duplicate":
        labels.extend([("家具零件×8", 800, 278), ("基础加固建材", 800, 325)])
    s = session(tr.page("加工站", ("基建材料", 200, 185), *labels, "已到底"))
    with pytest.raises(ActionBlocked):
        screen.submit(s, job, worker)
    assert len(s.actions) == 2 and not s.claims


def test_live_meter_change_cancels_padding_before_payment():
    job, worker = batch()
    menu = tr.page("加工站", ("基建材料", 200, 185), ("家具零件", 600, 300), ("基础加固建材", 600, 350))
    s = session(menu, screen.bill(job, worker, 39))
    with pytest.raises(ActionBlocked, match="读数已变化"):
        screen.submit(s, job, worker)
    assert not s.claims and ("tap", 1000, 650) not in s.actions


@pytest.mark.parametrize("bad", ["wrong_quantity", "wrong_refund", "wrong_meter", "wrong_stock"])
def test_readback_uncertainty_never_settles_or_repeats_disassembly(bad):
    job, worker = batch(source="高级加固建材")
    menu = tr.page("加工站", ("基建材料", 200, 185), ("高级加固建材×1→家具零件×24", 550, 270))
    receipt = battle.frame("加工完成", ("家具零件×12" if bad == "wrong_quantity" else "家具零件×24", 560, 342))
    if bad == "wrong_refund":
        receipt.lines.extend(battle.frame(("副产品:高级加固建材×1", 830, 343)).lines)
    after = screen.bill(job, worker, 32 if bad == "wrong_meter" else 36, after=True,
                        drop="高级加固建材" if bad == "wrong_stock" else "")
    s = session(menu, screen.bill(job, worker, 32), receipt, after)
    with pytest.raises(ActionBlocked):
        screen.submit(s, job, worker)
    assert len(s.claims) == 1 and not s.outcomes and s.actions.count(("tap", 1000, 650)) == 1


@pytest.mark.parametrize("building", [True, False])
def test_building_stock_uses_basic_tab_only_when_requested(monkeypatch, building):
    ids = {"固源岩": "30012"}
    desired = {"固源岩": 7}
    ordinary = materials.warehouse(("固源岩×7", 410, 235), "已到底")
    frames = [materials.warehouse(), ordinary, ordinary]
    if building:
        ids.update({"碳": "3112", "高级加固建材": "3133", "家具零件": "3401"})
        desired.update({"碳": 12, "高级加固建材": 3, "家具零件": 400})
        basic = materials.warehouse(("碳×12", 345, 441), ("高级加固建材×3", 571, 441),
                                    ("家具零件×400", 800, 441), "已到底")
        frames.extend([basic, basic])
    monkeypatch.setattr(depot.policy, "item_ids", lambda p, supply: ids)
    s = battle.Session(*frames)
    s.home.return_value = op.home()
    s.authorize = Mock()
    assert depot.observe(s, screen.TEMPLATES, {}) == desired
    assert (("tap", 870, 39) in s.actions) is building
    assert not s.claims and not s.outcomes
