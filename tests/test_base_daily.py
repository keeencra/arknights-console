"""Synthetic 1080p facilities, adapters, local binding, OCR, journal and HTTP requests."""

from datetime import datetime
from pathlib import Path

import pytest
import test_battles as battle
import test_continuity as batch
import test_live_autopilot as live
import test_rewards as rewards
import test_riic_adjust as adjust
from PIL import Image

from core.automation import base_daily, base_policy, base_special, riic_live
from core.automation.ledger import Ledger
from core.automation.riic_screen import require
from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy
from core.planners.monthly_card import BEIJING_TZ, game_date

DRONE = {"base_drone": True, "drone_limit": 30, "drone_reserve": 12}
ALL = {**DRONE, "base_collect": True, "base_shift": True, "base_clue": True}
PICS = {
    name: rewards.pattern(i + 96, (76, 36), name == "DroneConfirm")
    for i, name in enumerate(base_special.REGIONS)
}


class Reader:
    def __init__(self, folder):
        self.folder = folder

    def home(self, im, uid):
        return im.info.get("uid") == uid

    def base(self, im):
        require("drones" in im.info, "无法确认基建画面")
        return [im.info["drones"], 200]

    def line(self, im, rect, *args):
        return im.info.get("lines", {}).get(rect, "")

    def cards(self, im):
        return {"制造站1": (122, "作战记录")}

    def room_picker(self, im, label, product, roster, limit):
        previous, new = list(roster)[:2]
        active = previous if im.info["page"] == "picker" else new
        return 885, {previous: (310, 150), new: (440, 150)}, {active}, {new}

    def verify_choice(self, im, name):
        return {"name": name, "mood": 23, "skill": "测试"}

    def detail(self, im, label, roster):
        return [{"name": list(roster)[int(im.info.get("correct", True))], "mood": 23}]

    def efficiency(self, *args):
        return "+10%"


@pytest.fixture
def device(tmp_path, monkeypatch):
    monkeypatch.setattr(base_daily, "find_spec", lambda _: True)
    fake = batch.device.__wrapped__(tmp_path, monkeypatch)
    monkeypatch.setattr(riic_live, "BaseReader", Reader)
    monkeypatch.setattr(riic_live, "_maa_is_running", lambda _: False)
    monkeypatch.setattr(riic_live.BaseSession, "wait", lambda self, _: self.check())
    monkeypatch.setattr(
        riic_live, "create_emulator_adapter", lambda *_: pytest.fail("second device")
    )
    box, snap, _ = adjust.sample.__wrapped__()
    monkeypatch.setattr(base_daily, "local_roster", lambda *_: (snap, box))
    monkeypatch.setattr(base_daily.skland.Skland, "action", lambda *_: pytest.fail("no sync"))
    return fake


def config(tmp_path, **policy):
    cfg = live.fixture_config(tmp_path, allow_event_clear=False, daily=policy)
    a = cfg.accounts[0]
    a.emulator.expected_resolution = (1920, 1080)
    root = tmp_path / "generated"
    a.maa_dir = str(root)
    folder = root / "resource/PaddleOCR/rec"
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("keys.txt", "inference.onnx"):
        (folder / name).write_bytes(b"fixture")
    paths = [
        *base_special.CLUE_PATHS,
        *["Drone/" + k for k in PICS if k.startswith("Drone")],
        *["Product/" + name for name in base_special.PRODUCTS.values()],
    ]
    for path in ["ReturnButton/Return", *["InfrastPic/" + p for p in paths]]:
        dest = root / "resource/template" / (path + ".png")
        dest.parent.mkdir(exist_ok=True, parents=True)
        PICS[dest.stem].save(dest)
    return cfg


def screen(*labels, pics=None, **info):
    page = battle.frame(*labels)
    for name, (x, y) in (pics or {}).items():
        page.image.paste(PICS[name], (x, y))
    page.image = page.image.resize((1920, 1080), Image.Resampling.NEAREST)
    for row in page.lines:
        for key in ("x", "y", "w", "h"):
            row[key] = round(row[key] * 1.5)
    page.image.info.update(info)
    return page


def home(uid=live.UID):
    return screen("UID:" + uid, "理智", "任务", "仓库", "基建", "采购中心", uid=uid)


def hub(stock=80, *, bell=False, trade=False):
    page = screen(
        ("进驻总览", 90, 120),
        ("会客室", 940, 170),
        drones=stock,
        pics={"Reception": (905, 150)},
        lines={(921, 56, 957, 84): "1"} if bell else {},
    )
    page.image.paste("#31cefa" if trade else "#ffcf00", (195, 420, 213, 557))
    if bell:
        page.image.paste("#19bcf9", (1824, 162, 1902, 170))
    return page


def work(product="赤金", *, mismatch=False):
    trade = product == "龙门商法"
    pics = {"Return": (32, 15), base_special.assist(product): (350, 467) if trade else (1187, 523)}
    if not mismatch:
        pics[base_special.PRODUCTS[product]] = (980, 567) if trade else (1065, 225)
    return screen("贸易站" if trade else "制造站", product, pics=pics)


def dialog(n=25, extra="", *, plus=False):
    labels = [("无人机加速", 636, 192), (str(n), 598, 325)]
    if extra:
        labels.append((extra, 500, 210))
    if plus:
        labels.append(("+", 775, 323))
    return screen(
        *labels,
        pics={"DroneMax": (920, 320), "DroneCancel": (201, 551), "DroneConfirm": (890, 551)},
    )


def drone_frames(product="赤金", after=55):
    return [hub(trade=product == "龙门商法"), work(product), dialog(), work(product), hub(after)]


def board(*, new=None, ready=False, active=False, slots=False, available=1):
    labels = ["会客室"]
    pics = {"Return": (32, 15), "ReceptionFlag": (400, 15)}
    if new:
        pics["ClueNew"] = (1175, 121 if new == "self" else 235)
    if ready:
        pics["UnlockClues"] = (490, 640)
        labels.append(("7/7 解锁线索", 525, 663))
    if active:
        labels.append(("线索交流中", 585, 656))
    if slots:
        pics["InfrastClueQuickInsert"] = (1100, 620)
        for i in range(1, 8):
            name = ("ClueVacancyNo" if i == 7 else "ClueVacancy") + str(i)
            x, y, _, _ = base_special.REGIONS[name]
            pics[name] = (x + 85, y + 65)
    return screen(*labels, pics=pics, lines={(937, 461, 959, 483): str(available)})


def clue_frames():
    return [
        hub(),
        board(new="friends"),
        screen(("全部收取", 977, 653), pics={"GetClue2": (940, 630)}),
        board(new="self"),
        screen(("领取", 767, 577), pics={"GetClue1": (730, 555)}),
        board(slots=True),
        board(ready=True),
        board(active=True),
        hub(),
    ]


def supplies(kind="harvest", *, receipt=False, wrong=False):
    orders = kind == "orders"
    lines = {
        (36, 509, 110, 533): "待办事项",
        (864, 16, 955, 39): "400" if receipt and orders else "100",
        (921, 56, 957, 84): "1",
    }
    if not receipt:
        lines[(152, 509, 228, 536)] = "订单交付" if orders else "可收获"
        lines[(145, 488, 232, 509)] = "1点击全部交付" if orders else "1点击全部收获"
    elif not wrong:
        if orders:
            lines[(776, 69, 889, 98)] = "龙门币已收款"
        else:
            lines[(776, 71, 956, 98)] = "赤金完成制造"
    page = screen("待办事项", lines=lines)
    page.image.paste("#19bcf9", (1794, 130, 1810, 150))
    return page


def supply_frames(kind="harvest"):
    return [hub(bell=True), supplies(kind), supplies(kind, receipt=True), hub()]


def shift_frames(correct=True):
    return [
        hub(),
        screen("选人", page="picker"),
        screen("选人", page="picked"),
        screen("进驻干员"),
        screen("在岗", correct=correct, drones=80),
    ]


def scans(monkeypatch):
    def scan(self, im, snapshot, roster, *, visit=None):
        self.trade_ready = 1
        self.field_at = int(base_daily.time.time())
        row = {
            "label": "制造站1",
            "slot": "slot_1",
            "level": 1,
            "product": "Battle Record",
            "limit": 1,
            "staff": [{"name": next(iter(roster)), "mood": 1}],
        }
        if visit:
            im, row["staff"] = visit(im, row["label"], row, row["staff"], roster)
        elif im.info.get("correct"):
            row["staff"] = self.reader.detail(im, row["label"], roster)
        return im, {"at": self.field_at, "rooms": [row], "drones": [80, 200]}

    monkeypatch.setattr(base_daily.DailyBase, "scan", scan)
    monkeypatch.setattr(
        base_daily.riic_field, "merge", lambda snap, obs, *_: {"field_at": obs["at"]}
    )


def submit(client, *, spend=True, continuous=False):
    if continuous:
        plan = batch.options(client, rounds=6)
    else:
        plan = client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"]
    response = live.run(client, plan, confirm_batch=continuous, confirm_spend=spend)
    assert response.status_code == 202, (plan["actions"], response.text)
    client.app.state.autopilot_mgr._worker.join(12)
    return live.completed(client)


@pytest.mark.parametrize("continuous", [False, True])
def test_full_base_sequence(tmp_path, device, monkeypatch, continuous):
    scans(monkeypatch)
    cfg = config(tmp_path, **ALL)
    device.frames = [
        home(),
        *supply_frames(),
        home(),
        *shift_frames(),
        home(),
        *drone_frames(),
        home(),
        *clue_frames(),
        home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client, continuous=continuous)
        assert result["state"] == "completed", result["results"]
        assert [r["step"] for r in result["results"]] == list(base_policy.BASE)
        assert [r["verified_count"] for r in result["results"]] == [1, 1, 1, 4]
        assert len(device.taps) == len(device.frames) - 1
        if continuous:
            assert result["batch"]["remaining"] == cfg.safety.max_actions_per_run - 7
        brief = client.get("/api/accounts/fixture/briefing").json()
        u = brief["daily"]["usage"]["base"]
        assert u["drones"] == 25 and u["supply"] == ["harvest"]
        assert u["rooms"] == ["制造站1"] and u["clues"] == ["friends", "self", "insert", "exchange"]
        assert len(brief["review"]["receipts"]) == 7
        assert not result["pending"]
    with live.client_for(tmp_path, cfg) as client:
        actions = live.preview(client)["actions"]
        assert [r["step"] for r in actions if not r.get("blocked_reason")] == ["base_shift"]


@pytest.mark.parametrize(
    "p", [DRONE, {"base_collect": True, "deliver_orders": True}, {"base_clue": True}]
)
def test_resource_confirmation_and_inspect_scope(tmp_path, device, p):
    cfg = config(tmp_path, **p)
    with live.client_for(tmp_path, cfg) as client:
        assert not batch.options(client, strategy="inspect")["actions"]
        assert client.post(live.BASE + "dry-run?reward_account_id=fixture").status_code == 409
        plan = live.preview(client)
        assert plan["executable_actions"] == 1 and plan["actions"][0]["uses_resources"]
        assert live.run(client, plan).status_code == 403
        assert not device.taps


def test_defaults_readonly_inputs_and_preview_invalidation(tmp_path, device):
    assert all(not getattr(DailyPolicy(), step) for step in base_policy.BASE)
    cfg = config(tmp_path, **ALL)
    cfg.safety.read_only_mode = True
    with live.client_for(tmp_path, cfg) as client:
        plan = live.preview(client)
        assert not plan["executable_actions"] and len(plan["actions"]) == 4
        assert live.run(client, plan, confirm_spend=True).status_code == 403
    cfg.safety.read_only_mode = False
    with live.client_for(tmp_path, cfg) as client:
        plan = live.preview(client)
        (Path(cfg.accounts[0].maa_dir) / "resource/PaddleOCR/rec/keys.txt").write_bytes(b"other")
        assert live.run(client, plan, confirm_spend=True).status_code == 409
    cfg.accounts[0].emulator.expected_resolution = (1280, 720)
    with live.client_for(tmp_path, cfg) as client:
        assert all("1920" in r["blocked_reason"] for r in live.preview(client)["actions"])
        assert not device.taps


def test_missing_roster_does_not_block_plain_harvest(tmp_path, device, monkeypatch):
    monkeypatch.setattr(base_daily, "local_roster", lambda *_: (None, {}))
    cfg = config(tmp_path, base_collect=True, base_shift=True, base_drone=True)
    with live.client_for(tmp_path, cfg) as client:
        plan = live.preview(client)
        assert plan["executable_actions"] == 1 and plan["actions"][0]["step"] == "base_collect"
        assert "上限" in plan["actions"][2]["blocked_reason"]
    cfg.accounts[0].autopilot.daily.deliver_orders = True
    with live.client_for(tmp_path, cfg) as client:
        assert not live.preview(client)["executable_actions"]


@pytest.mark.parametrize("product", ["龙门商法", "作战记录", "赤金"])
def test_drone_only_accelerates_reviewed_product(tmp_path, device, product):
    cfg = config(tmp_path, **DRONE, drone_product=product)
    device.frames = [home(), *drone_frames(product), home()]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 1
        assert not live.preview(client)["executable_actions"]
        assert len(device.taps) == 6


@pytest.mark.parametrize(
    "failure", ["product", "reserve", "excess", "payment", "missing", "change"]
)
def test_drone_limits_never_confirm_unverified_amount(tmp_path, device, failure):
    cfg = config(tmp_path, **DRONE)
    frames = [home(), hub(), work()]
    if failure == "product":
        frames = [home(), hub(), work(mismatch=True), hub(), home()]
    elif failure == "reserve":
        frames = [home(), hub(12), home()]
    elif failure == "excess":
        frames.extend([dialog(32), work(), hub(), home()])
    elif failure == "payment":
        frames.append(dialog(5, "至纯源石"))
    elif failure == "missing":
        frames.append(screen("无人机加速"))
    else:
        frames.extend([dialog(25, plus=True), dialog(28, plus=True)])
    device.frames = frames
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["results"][0]["outcome"] in ("observed", "blocked")
        assert not result["pending"] and len(device.taps) == len(frames) - 1
        assert live.preview(client)["executable_actions"] == 1


def test_drone_exact_adjustment_and_reserve(tmp_path, device):
    cfg = config(tmp_path, base_drone=True, drone_limit=80, drone_reserve=53)
    device.frames = [
        home(),
        hub(),
        work(),
        dialog(25, plus=True),
        dialog(26, plus=True),
        dialog(27, plus=True),
        work(),
        hub(53),
        home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        assert submit(client)["results"][0]["verified_count"] == 1
        assert (
            Ledger(Path(cfg.data_dir)).daily_usage(cfg.accounts[0], game_date())["base"]["drones"]
            == 27
        )


@pytest.mark.parametrize("failure", ["balance", "wrong_return_uid", "network", "changed_amount"])
def test_drone_pending_blocks_restart_and_manual_counts(tmp_path, device, failure):
    cfg = config(tmp_path, **DRONE, base_clue=True)
    device.frames = [
        home(),
        *drone_frames(after=54 if failure == "balance" else 55),
        home("87654321" if failure == "wrong_return_uid" else live.UID),
    ]
    if failure == "network":
        device.frames[4] = screen("网络异常")
    if failure == "changed_amount":
        db = Ledger(Path(cfg.data_dir))
        other = dialog().image
        other.paste("white", (864, 480, 941, 502))
        raw = device.capture_screen
        device.capture_screen = lambda: other if db.pending() else raw()
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "pending", result["results"]
        assert result["results"][-1]["outcome"] == "skipped"
        if failure == "changed_amount":
            assert len(device.taps) == 3
    with live.client_for(tmp_path, cfg) as client:
        assert not live.preview(client)["executable_actions"]
        body = {"id": result["pending"][0]["id"], "applied": True, "confirm": True}
        assert client.post(live.BASE + "resolve", json=body).status_code == 200
        assert live.preview(client)["actions"][0]["blocked_code"] == "already_claimed"
        report = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
        assert report["base"]["drones"] == 25 and report["manual"] == 1


@pytest.mark.parametrize("state", ["active", "incomplete", "unknown"])
def test_clue_neither_gives_away_nor_removes_existing_cards(tmp_path, device, state):
    cfg = config(tmp_path, base_clue=True)
    device.frames = [
        home(),
        hub(),
        board(active=state == "active", slots=state == "incomplete", available=0),
        hub(),
        home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["results"][0]["outcome"] == "observed"
        assert not result["pending"] and len(device.taps) == 4


@pytest.mark.parametrize("state", ["insert", "exchange", "self", "friend"])
def test_clue_controls_require_matching_outcome(tmp_path, device, state):
    cfg = config(tmp_path, base_clue=True)
    if state == "insert":
        flow = [board(slots=True), board(slots=True)]
    elif state == "exchange":
        flow = [board(ready=True), board(ready=True)]
    elif state == "self":
        flow = [board(new="self"), clue_frames()[4], board(new="self")]
    else:
        flow = [board(new="friends"), clue_frames()[2], screen("获取失败")]
    device.frames = [home(), hub(), *flow]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "pending"
        assert len(device.taps) == len(device.frames) - 1


def test_clue_budget_stops_before_exchange(tmp_path, device):
    cfg = config(tmp_path, base_clue=True)
    cfg.safety.max_actions_per_run = 1
    device.frames = [home(), hub(), board(slots=True), board(ready=True), hub(), home()]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "completed" and result["results"][0]["verified_count"] == 1
        assert live.preview(client)["actions"][0]["targets"] == [
            "收取自产线索",
            "收取好友线索",
            "开启线索交流",
        ]


def test_shift_requires_same_room_readback(tmp_path, device, monkeypatch):
    scans(monkeypatch)
    cfg = config(tmp_path, base_shift=True)
    device.frames = [home(), *shift_frames(False)]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client, spend=False)
        assert result["state"] == "pending" and result["pending"][0]["target"] == "制造站1"


@pytest.mark.parametrize("orders", [False, True])
def test_collect_and_optional_orders_independent_receipts(tmp_path, device, monkeypatch, orders):
    scans(monkeypatch)
    cfg = config(tmp_path, base_collect=True, deliver_orders=orders)
    frames = [home(), *supply_frames()]
    if orders:
        frames[-1:] = supply_frames("orders")
    device.frames = [*frames, home()]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client, spend=orders)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 1 + int(orders)
        assert not live.preview(client)["executable_actions"]
        info = client.get("/api/accounts/fixture/briefing").json()
        if orders:
            assert info["review"]["receipts"][0]["evidence"]["income"] == 300
        assert len(device.taps) == len(device.frames) - 1


def test_missing_harvest_receipt_pauses_shift(tmp_path, device):
    cfg = config(tmp_path, base_collect=True, base_shift=True)
    device.frames = [home(), hub(bell=True), supplies(), supplies(receipt=True, wrong=True)]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client, spend=False)
        assert result["state"] == "pending" and result["results"][1]["outcome"] == "skipped"


@pytest.mark.parametrize(
    ("hour", "expected"), [(3, "20:00"), (4, "04:00"), (11, "04:00"), (12, "12:00"), (20, "20:00")]
)
def test_shift_period_relative_to_game_day(hour, expected):
    assert base_policy.period(datetime(2026, 1, 2, hour, tzinfo=BEIJING_TZ)) == expected


def test_transaction_guards_per_room_period_product_and_permissions(tmp_path, device, monkeypatch):
    cfg = config(tmp_path, **ALL)
    db = Ledger(Path(cfg.data_dir))
    a = cfg.accounts[0]
    current = ["04:00"]
    monkeypatch.setattr(base_policy, "period", lambda now=None: current[0])

    def commit(step, target, **facts):
        token = db.claim(a, step, target, {"game_day": game_date(), "period": current[0], **facts})
        db.close(token, "manual_applied", {"confirmed_by_user": True})

    shift = {"kind": "shift", "room": "制造站1", "before": ["甲"], "plan": ["乙"], "full": False}
    commit("base_shift", "制造站1", **shift)
    with pytest.raises(SafetyViolationError):
        commit("base_shift", "制造站1", **shift)
    current[0] = "12:00"
    commit("base_shift", "制造站1", **shift)
    for key, patch in [
        ("base_shift", shift | {"period": "04:00"}),
        ("base_collect", {"kind": "orders", "trade_checked": True, "count": 1, "money": 10}),
    ]:
        with pytest.raises(SafetyViolationError):
            commit(key, "制造站1" if key == "base_shift" else "龙门商法", **patch)
    for target, cost in [("赤金", True), ("赤金", 31), ("作战记录", 1), ("赤金", 20)]:
        with pytest.raises(SafetyViolationError):
            commit("base_drone", target, kind="accelerate", before=30, cost=cost)
    with pytest.raises(SafetyViolationError):
        commit("base_clue", "赠送线索", kind="gift", new=True)
    commit("base_drone", "赤金", kind="accelerate", before=30, cost=15)
    current[0] = "20:00"
    with pytest.raises(SafetyViolationError):
        commit("base_drone", "赤金", kind="accelerate", before=30, cost=15)


@pytest.mark.parametrize("step", ["base_shift", "base_collect"])
def test_recheck_fresh_submission_before_tap(tmp_path, device, monkeypatch, step):
    scans(monkeypatch)
    cfg = config(tmp_path, **{step: True})
    if step == "base_shift":
        device.frames = [home(), *shift_frames(), home()]
        other = screen("选人", page="picker").image
    else:
        device.frames = [home(), *supply_frames(), home()]
        other = supplies().image
        other.info["lines"][(864, 16, 955, 39)] = "200"
    db = Ledger(Path(cfg.data_dir))
    raw = device.capture_screen
    device.capture_screen = lambda: other if db.pending() else raw()
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client, spend=False)
        assert result["state"] == "pending"
        assert len(device.taps) == (3 if step == "base_shift" else 2)
        assert not live.preview(client)["executable_actions"]


def test_disabled_order_delivery_never_taps_orders(tmp_path, device):
    cfg = config(tmp_path, base_collect=True)
    page = supplies("orders")
    page.image.paste("#19bcf9", (1794, 130, 1810, 150))
    device.frames = [home(), hub(bell=True), page, hub(), home()]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client, spend=False)
        assert result["results"][0]["outcome"] == "observed"
        assert len(device.taps) == 4 and device.taps[2][0] > 1700
        assert live.preview(client)["executable_actions"] == 1


def test_shift_plan_expires_at_period_boundary(tmp_path, device, monkeypatch):
    cfg = config(tmp_path, base_collect=True)
    now = ["04:00"]
    monkeypatch.setattr(base_policy, "period", lambda stamp=None: now[0])
    with live.client_for(tmp_path, cfg) as client:
        plan = live.preview(client)
        now[0] = "12:00"
        assert live.run(client, plan).status_code == 409
        assert not device.taps


def test_wrong_uid_and_missing_onnx_stop_before_input(tmp_path, device, monkeypatch):
    cfg = config(tmp_path, base_collect=True)
    device.frames = [home(uid="87654321")]
    with live.client_for(tmp_path, cfg) as client:
        assert submit(client, spend=False)["state"] == "not_executed"
        monkeypatch.setattr(base_daily, "find_spec", lambda _: None)
        assert "riic" in live.preview(client)["actions"][0]["blocked_reason"]
        assert not device.taps


def test_clue_exchange_only_after_correct_seven_of_seven(tmp_path, device):
    cfg = config(tmp_path, base_clue=True)
    not_ready = board(ready=True)
    not_ready.lines[-1]["text"] = "6/7 解锁线索"
    device.frames = [home(), hub(), not_ready]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["results"][0]["outcome"] == "blocked"
        assert not result["pending"] and len(device.taps) == 2
