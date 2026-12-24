"""Synthetic game frames, with no ADB, MAA, live files or external processes."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, Mock

import pytest
from PIL import Image, ImageDraw

from core.automation import battles, copilot
from core.automation.session import ActionBlocked, Frame
from core.config import AccountConfig, AutopilotAccountPolicy, EmulatorConfig, EmulatorType


def frame(*labels) -> Frame:
    image = Image.new("RGB", (1280, 720))
    lines = []
    for index, row in enumerate(labels):
        label, x, y = (row, 200, 40 + index * 50) if isinstance(row, str) else row
        lines.append({"text": label, "x": x - 30, "y": y - 10, "w": 60, "h": 20})
    return Frame(image, lines)


class Session:
    def __init__(self, *frames):
        self.account = AccountConfig(
            id="fixture",
            name="测试账号",
            emulator=EmulatorConfig(type=EmulatorType.NONE),
            autopilot=AutopilotAccountPolicy(
                enabled=True,
                allow_event_clear=True,
                event_name="测试活动",
                event_stages=["AB-1"],
                allow_sss=True,
                sss_map="测试地图",
            ),
        )
        self.remaining = 1
        self.stages = ["AB-1"]
        self.jobs = {}
        self.actions = []
        self.capture = Mock(side_effect=frames)
        self.home = Mock(return_value=frame("终端"))
        self.log = Mock()
        self.wait = Mock()
        self.check = Mock()

    def tap(self, picture, x, y, wait=1):
        assert 0 < x < picture.image.width and 0 < y < picture.image.height
        self.actions.append(("tap", x, y))

    def begin(self, stage, facts):
        assert self.remaining > 0
        self.remaining -= 1
        self.actions.append(("begin", stage, facts))

    def verified(self, evidence):
        self.actions.append(("verified", evidence))

    @property
    def claims(self):
        return [item for item in self.actions if item[0] == "begin"]

    @property
    def outcomes(self):
        return [item for item in self.actions if item[0] == "verified"]


def detail(*extra, stage="AB-1", checked=True):
    page = frame((stage, 1000, 75), ("开始行动", 1150, 650), ("代理指挥", 1120, 595), *extra)
    if checked:
        ImageDraw.Draw(page.image).rectangle((1045, 571, 1240, 616), "white")
    return page


def squad(*extra):
    return frame("本次行动配置不可更改", ("开始行动", 1100, 515), *extra)


def settled(stage="AB-1", stars=3):
    page = frame((stage, 192, 80), "行动结束")
    draw = ImageDraw.Draw(page.image)
    for center in (99, 173, 246)[:stars]:
        draw.ellipse((center - 21, 298, center + 21, 345), fill=(20, 199, 225))
    return page


def event(*frames) -> Session:
    return Session(frame("常态事务", "测试活动"), frame("AB-1"), *frames)


def test_proxy_goes_through_locked_squad_and_checks_three_stars():
    s = event(detail(checked=False), detail(), squad(), frame("正在作战"), settled())
    battles.event_clear(s)
    assert s.claims == [("begin", "AB-1", {"method": "auto_deploy", "difficulty": "normal"})]
    idx = s.actions.index(s.claims[0])
    assert s.actions[idx + 1] == ("tap", 1100, 515)
    assert s.outcomes[0][1]["stage"] == "AB-1"
    assert s.outcomes[0][1]["stars"] == 3
    assert s.actions[-1] == ("tap", 640, 360)


@pytest.mark.parametrize(
    "pages",
    [
        [detail(stage="AB-11")],
        [detail(("AB-2", 1120, 95))],
        [detail(("普通模式", 930, 620))],
        [detail("代理指挥未解锁")],
        [detail(checked=False), detail(checked=False)],
        [detail("连续作战6次")],
        [detail("连续代理x4")],
        [detail(), squad("3次连续行动")],
        [detail(), squad("使用至纯源石")],
        [detail(), frame("快捷编队", "开始行动")],
    ],
)
def test_mismatched_or_unsafe_battle_is_never_started(pages):
    s = event(*pages)
    with pytest.raises(ActionBlocked):
        battles.event_clear(s)
    assert not s.claims and not s.outcomes


@pytest.mark.parametrize(
    "page",
    [
        settled(stars=2),
        settled("AB-10"),
        frame("作战失败"),
        frame("代理指挥失误"),
        frame("是否花费源石恢复理智"),
    ],
)
def test_wrong_or_uncertain_settlement_does_not_close_claim(page):
    s = event(detail(), squad(), page)
    with pytest.raises(ActionBlocked):
        battles.event_clear(s)
    assert len(s.claims) == 1 and not s.outcomes
    assert s.actions[-1] == ("tap", 1100, 515)


def test_event_and_tier_must_match():
    s = Session(frame("常态事务", "测试活动复刻"))
    with pytest.raises(ActionBlocked):
        battles.event_clear(s)
    assert len(s.actions) == 1
    s.stages = ["AB-S-1"]
    s.account.autopilot.event_stages = s.stages
    with pytest.raises(ActionBlocked):
        battles.event_clear(s)
    s.home.assert_called_once()


@pytest.mark.parametrize("changed", [detail(stage="AB-10", checked=False), detail()])
def test_copilot_preflight_checks_new_detail_before_claim(monkeypatch, changed):
    s = event(detail(checked=False), changed)
    s.account.autopilot.copilot_dir = "fixture"
    s.jobs = {"AB-1": b"fixture"}
    fake = Mock(side_effect=lambda _, stage, recheck: recheck())
    monkeypatch.setattr(battles, "run_copilot", fake)
    with pytest.raises(ActionBlocked):
        battles.event_clear(s)
    fake.assert_called_once()
    assert not s.claims


def test_copilot_runs_only_selected_section_and_rechecks_result(monkeypatch):
    stage = "AB-EX-1"
    before = detail(("突袭模式", 1030, 600), stage=stage, checked=False)
    s = Session(
        frame("常态事务", "测试活动"),
        frame("测试活动", "测试分区"),
        frame(stage),
        before,
        before,
        settled(stage),
    )
    s.stages = [stage]
    policy = s.account.autopilot
    policy.event_clear_tiers = ["ex"]
    policy.event_sections = {"ex": "测试分区"}
    policy.event_stages = s.stages
    policy.copilot_dir = "fixture"
    s.jobs = {stage: b"fixture"}

    def start(session, target, recheck):
        recheck()
        session.begin(target, {"method": "copilot", "difficulty": "normal"})

    monkeypatch.setattr(battles, "run_copilot", start)
    battles.event_clear(s)
    assert s.claims == [("begin", stage, {"method": "copilot", "difficulty": "normal"})]
    assert s.outcomes[0][1]["stage"] == stage


def sss_page(strip=10, device=4, name="测试地图", checked=True, floors=4):
    page = frame(
        name,
        f"周期清理记录 {floors}/6",
        f"报酬 {strip}/60",
        f"报酬 {device}/24",
        ("全权委托", 1080, 585),
        ("保全作战", 1120, 665),
    )
    if checked:
        ImageDraw.Draw(page.image).rectangle((1022, 578, 1038, 593), "white")
    return page


def prompt(cards=2, enabled=True):
    page = frame(f"确认使用{cards}张常态事务代理卡", "保全派驻全权委托", "预计可获得", "取消")
    if enabled:
        ImageDraw.Draw(page.image).rectangle((1040, 630, 1230, 690), fill=(10, 160, 250))
    return page


def sss(*frames) -> Session:
    return Session(frame("常态事务"), frame("常态事务", "保全派驻"), *frames)


def test_delegate_verifies_each_reward_and_exact_card_cost():
    s = sss(
        sss_page(checked=False), sss_page(), prompt(), frame("保全作战完成"), sss_page(strip=20)
    )
    battles.sss_delegate(s)
    assert s.claims == [("begin", "测试地图", {"cards": 2, "strip": 10, "device": 4})]
    assert s.outcomes == [("verified", {"map": "测试地图", "cards": 2, "strip": 20, "device": 4})]


def test_delegate_skips_capped_rewards():
    s = sss(sss_page(60, 24))
    assert "无需委托" in battles.sss_delegate(s)
    assert not s.claims


def test_delegate_rejects_inconsistent_reward_data():
    s = Session(frame("常态事务"), frame("常态事务", "保全派驻", "30/60", "4/24"), sss_page())
    with pytest.raises(ActionBlocked, match="进度不一致"):
        battles.sss_delegate(s)
    assert not s.claims


def test_delegate_rejects_ambiguous_confirmation():
    ambiguous = prompt()
    ambiguous.lines.extend(frame("确认使用3张常态事务代理卡").lines)
    s = sss(sss_page(), sss_page(), ambiguous)
    with pytest.raises(ActionBlocked):
        battles.sss_delegate(s)
    assert not s.claims


@pytest.mark.parametrize(
    "pages",
    [
        [sss_page(floors=0)],
        [sss_page(name="其他地图")],
        [sss_page(), sss_page(checked=False)],
        [sss_page(), sss_page(strip=11)],
        [sss_page(), sss_page(), prompt(3)],
        [sss_page(), sss_page(), prompt(enabled=False)],
    ],
)
def test_delegate_rejects_unavailable_or_changed_actions(pages):
    s = sss(*pages)
    with pytest.raises(ActionBlocked):
        battles.sss_delegate(s)
    assert not s.claims


@pytest.mark.parametrize(
    "page", [sss_page(), sss_page(30, 3), sss_page(30, 5, name="错误地图"), prompt()]
)
def test_uncertain_delegate_result_is_not_replayed(page):
    s = sss(sss_page(), sss_page(), prompt(), page)
    with pytest.raises(ActionBlocked):
        battles.sss_delegate(s)
    assert len(s.claims) == 1 and not s.outcomes


def test_maa_internal_stage_mapping_and_safe_commands(tmp_path):
    job = {
        "stage_name": "act_fixture_1",
        "opers": [{"name": "A", "skill": 2}],
        "actions": [{"type": "Deploy", "name": "A", "location": [3, 5], "direction": "Up"}],
    }
    summary = tmp_path / "resource/Arknights-Tile-Pos/summary.json"
    summary.parent.mkdir(parents=True)
    summary.write_text('{"row":{"stageId":"act_fixture_1","code":"AB-1"}}', encoding="utf-8")
    encoded = json.dumps(job).encode()
    copilot.validate_job("AB-1", encoded, str(tmp_path))
    with pytest.raises(ValueError):
        copilot.validate_job("AB-2", encoded, str(tmp_path))
    summary.write_text(
        '{"a":{"stageId":"act_fixture_1","code":"AB-1"},'
        '"b":{"stageId":"act_fixture_1","code":"AB-2"}}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        copilot.validate_job("AB-1", encoded, str(tmp_path))


@pytest.mark.parametrize(
    "data",
    [
        b"{}",
        b'{"stage_name":"AB-1", "actions":[]}',
        b'{"stage_name":"AB-1", "actions":[{"type":"Click"}]}',
        b'{"stage_name":"AB-1", "actions":[{"type":"Retreat"}]}',
        b'{"stage_name":"AB-1", "actions":[{"type":"Deploy","name":"X","location":[2,4]}]}',
        b'{"stage_name":"AB-1", "actions":[{"type":"SpeedUp","end":[1,2]}]}',
        b'{"stage_name":"AB-1", "actions":[{"type":"SkillUsage","name":"X"}]}',
        b'{"stage_name":"AB-1", "actions":[{"type":"SkillDaemon"}],"use_sanity_potion":true}',
        b'{"stage_name":"AB-1", "actions":[{"type":"SkillDaemon"}],"opers":[{"name":"X","skill":4}]}',
        b'{"stage_name":"AB-1", "actions":[{"type":"SkillDaemon"}],"groups":[{"name":"X","opers":[]}]}',
        b'{"stage_name":"AB-1", "actions":[{"type":"Deploy","name":"X","location":[1,42]}]}',
        b'{"stage_name":"AB-1", "actions":[{"type":"SpeedUp","type":"Swipe"}]}',
        b'{"stage_name":"AB-1", "is_raid":true,"actions":[{"type":"SkillDaemon"}]}',
    ],
)
def test_unsafe_or_invalid_job_rejected(data):
    with pytest.raises(ValueError):
        copilot.validate_job("AB-1", data)


@pytest.mark.parametrize("authorized", [True, False])
def test_native_task_needs_handshake_and_never_uses_potions_or_kills_adb(tmp_path, authorized):
    core, pipe = Mock(), Mock()
    core.AsstAppendTask.return_value = 1
    core.AsstRunning.return_value = False
    pipe.recv_bytes.return_value = b"start" if authorized else b"stop"
    copilot._drive_core(core, pipe, tmp_path / "fake", tmp_path, "fixture_adb", "fake_serial")
    core.AsstSetInstanceOption.assert_called_once_with(core.AsstCreate.return_value, 5, b"0")
    _, task, encoded = core.AsstAppendTask.call_args.args
    assert task == b"Copilot"
    params = json.loads(encoded)
    assert params["loop_times"] == 1 and not params["use_sanity_potion"]
    assert not params["ignore_requirements"]
    assert core.AsstStart.called == authorized
    core.AsstDestroy.assert_called_once()


@pytest.mark.parametrize("changed", [True, False])
def test_copilot_transfers_frozen_bytes_and_cancels_on_page_change(tmp_path, monkeypatch, changed):
    root = tmp_path / "fixture"
    (root / "resource").mkdir(parents=True)
    (root / "MaaCore.dll").touch()
    s = Session()
    s.account.maa_dir = str(root)
    s.adb_path, s.serial = "fixture-adb", "fixture-serial"
    data = b'{"stage_name":"AB-1","actions":[{"type":"SkillDaemon"}]}'
    s.jobs = {"AB-1": data}
    ctx, parent, child = Mock(), MagicMock(), MagicMock()
    ctx.Pipe.return_value = (parent, child)
    ctx.Process.return_value.is_alive.return_value = False
    parent.recv_bytes.side_effect = [b"ready", b"finished"]
    monkeypatch.setattr(copilot, "os", Mock(name="os"))
    monkeypatch.setattr(copilot.os, "name", "nt")
    monkeypatch.setattr(copilot, "_maa_is_running", lambda _: False)
    monkeypatch.setattr(copilot.multiprocessing, "get_context", lambda _: ctx)

    def check():
        _, maa, work, adb, serial = ctx.Process.call_args.kwargs["args"]
        assert (maa, adb, serial) == (root, s.adb_path, s.serial)
        assert (work / "job.json").read_bytes() == data
        assert not parent.send_bytes.called and not s.claims
        if changed:
            raise ActionBlocked("画面变化")

    if changed:
        with pytest.raises(ActionBlocked):
            copilot.run_copilot(s, "AB-1", check)
        assert not s.claims and not parent.send_bytes.called
    else:
        copilot.run_copilot(s, "AB-1", check)
        assert s.claims == [("begin", "AB-1", {"method": "copilot", "difficulty": "normal"})]
        parent.send_bytes.assert_called_once_with(b"start")
    assert not s.outcomes
    assert not ctx.Process.call_args.kwargs["args"][2].exists()
    ctx.Process.return_value.join.assert_called_once()
