"""Synthetic manufacturing screens. Only the caller can settle the claim after a depot scan."""

import pytest
import test_battles as battle
import test_operator_daily as op
import test_rewards as rewards
import test_training_daily as tr

from core.automation import growth_factory
from core.automation.session import ActionBlocked
from core.config import DailyPolicy
from core.planners.monthly_card import game_date

TEMPLATES = {"Return": rewards.IMAGES["Return"].convert("L")}
PRODUCT = "近卫双芯片"
START = ("tap", 1020, 628)
COLLECT = ("tap", 1060, 590)


def base(station):
    return tr.page("进驻总览", (f"制造站{station}", 550, 394))


def status(station, state="空闲", *, queued=0, ready=0):
    return [
        (f"制造站{station}", 237, 42),
        ("设施等级1", 201, 131),
        ("进驻干员1/1", 201, 184),
        ("自动补货已关闭", 201, 244),
        (f"生产队列{queued}", 201, 300),
        (f"待收取{ready}", 201, 366),
        (state, 201, 410),
    ]


def room(station):
    return tr.page(*status(station), ("选择配方", 965, 484))


def route(*, station=1, product=0, packs=3, catalysts=1, running=0):
    """Frames after tapping 基建, including the final return to the UID-bound home."""
    return [
        base(station),
        room(station),
        tr.page(f"制造站{station}", "选择配方", (PRODUCT, 630, 339), "已到底"),
        tr.page(
            *status(station),
            (PRODUCT, 933, 215),
            (f"持有{product}", 937, 269),
            ("生产数量1", 938, 315),
            (f"近卫芯片组{packs}/2", 574, 437),
            (f"芯片助剂{catalysts}/1", 833, 437),
            ("开始生产", 1020, 628),
        ),
        *[
            tr.page(*status(station, "生产中", queued=1), (PRODUCT, 945, 176))
            for _ in range(running)
        ],
        tr.page(*status(station, "生产完成", ready=1), (PRODUCT, 945, 176), ("收取", 1060, 590)),
        battle.frame("获得物资", (PRODUCT + "×1", 618, 381)),
        room(station),
        base(station),
        op.home(),
    ]


def session(frames, station=1):
    s = battle.Session(*frames[:-1])
    s.account.autopilot.daily = DailyPolicy(
        material_mode="growth",
        growth_resources=True,
        growth_special=True,
        growth_factory=True,
        growth_station=station,
    )
    s.home.side_effect = [op.home(), frames[-1]]
    s.finish_requested = lambda: False
    return s


def submit(s, **overrides):
    job = {
        "kind": "factory",
        "name": PRODUCT,
        "station": 1,
        "parts": {"近卫芯片组": 2, "芯片助剂": 1},
        "stock": {"近卫芯片组": 3, "芯片助剂": 1},
        "product_before": 0,
        "gap": 2,
    } | overrides
    facts = {
        "job": job,
        "quantity": 1,
        "cost": 0,
        "templates": "fixture",
        "scan": "a" * 32,
        "game_day": game_date(),
    }
    growth_factory.produce(s, TEMPLATES, job, facts)


def replace(page, old, new):
    matches = [line for line in page.lines if line["text"] == old]
    assert len(matches) == 1
    matches[0]["text"] = new


@pytest.mark.parametrize("running", [0, 2])
def test_single_order_covers_wait_and_collection_then_returns_for_external_scan(running):
    s = session(route(station=2, running=running), station=2)
    submit(s, station=2)
    assert s.home.call_count == 2 and s.wait.call_count == running
    assert len(s.claims) == 1 and s.claims[0][1] == PRODUCT
    assert s.actions.index(s.claims[0]) + 1 == s.actions.index(START)
    assert s.actions.count(START) == s.actions.count(COLLECT) == 1
    assert s.actions.index(START) < s.actions.index(COLLECT)
    assert not s.outcomes


def test_facility_rails_only_navigate_and_split_ingredient_counts_remain_bound():
    frames = route()
    frames[0] = tr.page("进驻总览")
    frames[0].image.paste("#ffcf00", (131, 280, 143, 372))
    replace(frames[3], "近卫芯片组3/2", "3/2")
    frames[3].lines += battle.frame(("近卫芯片组", 574, 390)).lines
    replace(frames[3], "自动补货已关闭", "自动补货")
    frames[3].lines += battle.frame(("已关闭", 326, 244)).lines
    s = session(frames)
    submit(s)
    assert len(s.claims) == 1 and s.actions.count(COLLECT) == 1


@pytest.mark.parametrize(
    "index, old, new",
    [
        (0, "制造站1", "制造站2"),
        (1, "制造站1", "制造站2"),
        (1, "进驻干员1/1", "进驻干员0/1"),
        (1, "自动补货已关闭", "自动补货已开启"),
        (1, "生产队列0", "生产队列1"),
        (1, "待收取0", "待收取1"),
        (1, "空闲", "生产中"),
        (1, "选择配方", "更换配方"),
        (2, PRODUCT, "医疗双芯片"),
        (3, PRODUCT, "术师双芯片"),
        (3, "制造站1", "制造站3"),
        (3, "持有0", "持有1"),
        (3, "生产数量1", "生产数量2"),
        (3, "近卫芯片组3/2", "近卫芯片组4/2"),
        (3, "近卫芯片组3/2", "近卫芯片组3/1"),
        (3, "芯片助剂1/1", "芯片助剂1万/1"),
        (3, "自动补货已关闭", "自动补货"),
    ],
)
def test_unverified_or_occupied_station_never_submits(index, old, new):
    frames = route()
    replace(frames[index], old, new)
    s = session(frames)
    with pytest.raises(ActionBlocked):
        submit(s)
    assert not s.claims and START not in s.actions and COLLECT not in s.actions


@pytest.mark.parametrize(
    "extra",
    ["无人机加速", "自动补货开启", "替换原订单", "额外材料2/1", "生产数量1", "确认生产", "未解锁"],
)
def test_conflicting_controls_and_extra_costs_block_before_submission(extra):
    frames = route()
    frames[3].lines += battle.frame((extra, 441, 523)).lines
    s = session(frames)
    with pytest.raises(ActionBlocked):
        submit(s)
    assert not s.claims and START not in s.actions


@pytest.mark.parametrize(
    "index, old, new, collected",
    [
        (4, PRODUCT, "特种双芯片", False),
        (4, "制造站1", "制造站2", False),
        (4, "待收取1", "待收取2", False),
        (4, "收取", "全部收取", False),
        (5, PRODUCT + "×1", PRODUCT + "×2", True),
        (5, PRODUCT + "×1", "先锋双芯片×1", True),
        (6, "待收取0", "待收取1", True),
        (6, "生产队列0", "生产队列1", True),
    ],
)
def test_ambiguous_output_leaves_original_claim_open(index, old, new, collected):
    frames = route()
    replace(frames[index], old, new)
    s = session(frames)
    with pytest.raises(ActionBlocked):
        submit(s)
    assert len(s.claims) == s.actions.count(START) == 1 and not s.outcomes
    assert s.actions.count(COLLECT) == int(collected)


def test_running_queue_times_out_without_repeating_or_settling():
    s = session(route(running=6))
    with pytest.raises(ActionBlocked, match="待核实"):
        submit(s)
    assert len(s.claims) == s.actions.count(START) == 1
    assert s.wait.call_count == 5 and not s.outcomes and COLLECT not in s.actions


def test_failure_to_identify_home_after_collection_cannot_settle():
    s = session(route())
    s.home.side_effect = [op.home(), ActionBlocked("首页账号不符")]
    with pytest.raises(ActionBlocked, match="账号"):
        submit(s)
    assert len(s.claims) == s.actions.count(COLLECT) == 1 and not s.outcomes


def test_no_gap_or_stop_request_forbids_manufacturing():
    s = session(route())
    with pytest.raises(ActionBlocked):
        submit(s, station=2)
    with pytest.raises(ActionBlocked):
        submit(s, gap=0)
    assert not s.actions
    s.finish_requested = lambda: True
    with pytest.raises(ActionBlocked):
        submit(s)
    assert not s.claims and START not in s.actions
