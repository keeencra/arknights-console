"""Synthetic OCR and template pixels only. Exercise the real HTTP/session/ledger flow."""

import json
from pathlib import Path

import pytest
import test_battles as battle
import test_continuity as batch
import test_live_autopilot as live
import test_rewards as rewards
from PIL import ImageDraw, ImageOps

from core.automation import daily_policy, daily_screen
from core.automation.ledger import Ledger
from core.automation.recruit import choose_tags
from core.automation.safety import SafetyViolationError
from core.config import ServerRegion
from core.planners.monthly_card import game_date

STEPS = ["recruit", "visit_friends", "collect_credit", "credit_shop"]
TAGS = ["狙击干员", "治疗", "近战位", "生存", "快速复活"]
BUY = {"credit_shop": True, "credit_items": ["测试物资"], "credit_limit": 60, "credit_reserve": 20}
ALL = {**BUY, "recruit": True, "visit_friends": True, "visit_limit": 2, "collect_credit": True}
POOL = [["支援机械"], ["新手"], TAGS[:4], ["快速复活"], ["控场", "治疗"], ["高级资深干员"]]


def color(seed, w=140, h=42, ink="#fe9b06"):
    return ImageOps.colorize(rewards.pattern(seed, (w, h)).convert("L"), "white", ink)


IMAGES = {
    "Return": rewards.IMAGES["Return"],
    "FriendsList": rewards.pattern(31, (145, 46)),
    "StartToVisit": color(32),
    "VisitNext": color(33),
    "VisitNextBlack": color(34, ink="#444444"),
    "CollectCredit": color(35),
    "CreditPoint": rewards.pattern(36, (36, 30)),
    "SoldOut": color(37, 26, 90, ink="#e11e3a"),
    "BuyIt": color(38, 180, 65),
    "RecruitFinish": rewards.pattern(40, (575, 48), True),
    "RecruitSkip": rewards.pattern(41, (96, 68)),
    "RecruitConfirm": rewards.pattern(42, (182, 51), True),
    "RecruitTimerDecrement": rewards.pattern(43, (144, 48)),
}


@pytest.fixture
def device(tmp_path, monkeypatch):
    return batch.device.__wrapped__(tmp_path, monkeypatch)


def config(tmp_path, daily, *, spend=True):
    cfg = rewards.config(tmp_path)
    cfg.accounts[0].autopilot.daily = daily_policy.DailyPolicy(**daily)
    cfg.safety.allow_spend_currency = spend
    root = Path(cfg.accounts[0].maa_dir) / "resource"
    for files in daily_screen.PATHS.values():
        for name in files:
            dest = root / "template" / (name + ".png")
            dest.parent.mkdir(parents=True, exist_ok=True)
            IMAGES[dest.stem].save(dest)
    pool = {"operators": [{"rarity": n, "tags": tags} for n, tags in enumerate(POOL, 1)]}
    (root / "recruitment.json").write_text(json.dumps(pool), encoding="utf8")
    return cfg


def screen(*labels, **patches):
    page = battle.frame(*labels)
    for key, pos in patches.items():
        page.image.paste(IMAGES[key], pos)
    return page


def home():
    return screen(
        "UID:" + live.UID,
        "理智",
        "任务",
        "仓库",
        ("公开招募", 930, 350),
        ("好友", 340, 630),
        ("采购中心", 880, 290),
    )


def roster(status="开始招募", timer="08:59:58"):
    patches, extra = {}, []
    if status == "聘用候选人":
        patches["RecruitFinish"] = (40, 365)
    if status == "立即招募":
        extra.append((timer, 310, 315))
    return screen(("公开招募", 140, 145), (status, 320, 393), *extra, Return=(35, 15), **patches)


def form(hour="01", selected=False, count=8, tags=TAGS):
    labels = [(t, 450 + i % 3 * 150, 392 + 54 * (i // 3)) for i, t in enumerate(tags)]
    page = screen(
        ("招募时限", 290, 224),
        (hour, 452, 222),
        ("00", 620, 222),
        (str(count), 383, 652),
        *labels,
        Return=(35, 15),
        RecruitConfirm=(880, 559),
        RecruitTimerDecrement=(387, 276),
    )
    if selected:
        page.image.paste((12, 160, 240), (546, 420, 659, 470))
    return page


def hire():
    return [roster("聘用候选人"), screen("获得干员", RecruitSkip=(1145, 37)), roster()]


def start():
    return [form(), form("09"), form("09", True), roster("立即招募")]


def friends():
    return [
        screen("好友", FriendsList=(30, 190)),
        screen("好友列表", StartToVisit=(1000, 235), Return=(35, 15), FriendsList=(30, 190)),
    ]


def base(level, *, end=False, limit=False):
    labels = [("今日信用已达上限", 1070, 140)] if limit else []
    key = "VisitNextBlack" if end else "VisitNext"
    page = screen(("访问下位", 1170, 630), *labels, Return=(35, 15), **{key: (1100, 610)})
    page.image.paste((level,) * 3, (80, 150, 990, 555))
    return page


def store():
    return screen("家具商店", ("信用交易所", 1120, 100))


def paint_sold(page, x, y):
    ImageDraw.Draw(page.image).polygon(
        [(x, y + 135), (x + 233, y + 88), (x + 233, y + 120), (x, y + 167)], fill="#dd243b"
    )
    page.image.paste(IMAGES["SoldOut"], (x + 105, y + 85))


def shelf(balance=100, *, take=False, sold=False, badge="-50%", other=False):
    labels = [
        ("信用交易所", 1130, 105),
        (str(balance), 1178, 34),
        ("测试物资", 112, 161),
        ("60", 198, 357),
    ]
    patches = {}
    if badge:
        labels.append((badge, 53, 202))
    if take:
        labels.append(("收取信用", 1000, 42))
        patches["CollectCredit"] = (932, 20)
    if other:
        labels.extend([("测试材料", 1131, 415), ("30", 1210, 611), ("-25%", 1080, 462)])
    page = screen(*labels, Return=(35, 15), CreditPoint=(1090, 18), **patches)
    if badge:
        page.image.paste("#9fce1a", (18, 184, 80, 219))
    if sold:
        paint_sold(page, 16, 148)
    page.image.paste(IMAGES["CreditPoint"], (126, 337))
    if other:
        page.image.paste("#9fce1a", (1031, 438, 1093, 473))
        page.image.paste(IMAGES["CreditPoint"], (1140, 591))
    return page


def bill(name="测试物资", price=60, balance=100):
    page = screen(
        (name, 350, 180),
        (str(balance), 1178, 34),
        ("总计支付", 689, 500),
        (str(price), 789, 540),
        CreditPoint=(1090, 18),
        BuyIt=(825, 525),
    )
    page.image.paste(IMAGES["CreditPoint"], (709, 526))
    return page


def submit(client, *, spend=True):
    plan = live.preview(client)
    response = live.run(client, plan, confirm_spend=spend)
    assert response.status_code == 202, (response.text, plan)
    return live.completed(client)


@pytest.mark.parametrize("continuous", [False, True])
def test_four_daily_steps_and_shared_game_day(tmp_path, device, continuous):
    cfg = config(tmp_path, ALL)
    device.frames = [
        home(),
        *hire(),
        *start(),
        home(),
        *friends(),
        base(65),
        base(160, end=True, limit=True),
        home(),
        store(),
        shelf(40, take=True),
        rewards.reward(),
        shelf(),
        home(),
        store(),
        shelf(),
        bill(),
        rewards.reward(),
        shelf(40, sold=True),
        home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        if continuous:
            plan = batch.options(client, rounds=7)
            result = batch.execute(client, plan, spend=True)
            assert [d["step"] for d in result["batch"]["decisions"]] == STEPS, result["results"]
            assert result["batch"]["remaining"] == cfg.safety.max_actions_per_run - 6
        else:
            plan = live.preview(client)
            assert live.run(client, plan).status_code == 403
            assert not device.taps
            result = submit(client)
        assert result["state"] == "completed", result["results"]
        assert [r["step"] for r in result["results"]] == STEPS
        assert [r["verified_count"] for r in result["results"]] == [2, 2, 1, 1]
        assert len(device.taps) == len(device.frames) - 1
        info = client.get("/api/accounts/fixture/briefing").json()
        u = info["daily"]["usage"]
        assert u["hired"] == u["started"] == [1] and u["visits"] == 2 and u["limited"]
        assert u["earned"] == u["spent"] == 60 and u["slots"] == [1]
        assert info["review"]["receipts"][0]["facts"]["discount"] == 50
        assert live.UID not in str(info["daily"])
    with live.client_for(tmp_path, cfg) as client:
        plan = live.preview(client)
        assert all(r["blocked_code"] == "already_claimed" for r in plan["actions"][1:])
        assert "还可开 2" in str(plan["actions"][0]["targets"])


@pytest.mark.parametrize(
    "case", ["only_template", "wrong_name", "different_discount", "other_slot"]
)
def test_sold_needs_the_same_card_and_stripe(tmp_path, device, case):
    cfg = config(tmp_path, BUY)
    after = shelf(
        40,
        sold=case in {"wrong_name", "different_discount"},
        badge="-30%" if case == "different_discount" else "-50%",
    )
    if case == "only_template":
        after.image.paste(IMAGES["SoldOut"], (120, 220))
    elif case == "wrong_name":
        next(line for line in after.lines if line["text"] == "测试物资")["text"] = "其他商品"
    elif case == "other_slot":
        paint_sold(after, 270, 148)
    device.frames = [home(), store(), shelf(), bill(), rewards.reward(), after]
    with live.client_for(tmp_path, cfg) as client:
        assert submit(client)["state"] == "pending"


def test_discount_text_without_matching_color_never_qualifies(tmp_path, device):
    cfg = config(tmp_path, BUY)
    page = shelf()
    page.image.paste("#111111", (18, 184, 80, 219))
    device.frames = [home(), store(), page, home()]
    with live.client_for(tmp_path, cfg) as client:
        assert submit(client)["results"][0]["outcome"] == "observed"
        assert len(device.taps) == 3


def test_full_price_needs_explicit_zero_and_exclusion_ignores_case(tmp_path, device):
    cfg = config(
        tmp_path,
        BUY
        | {"min_discount": 0, "credit_items": ["Xx-1", "测试物资"], "credit_excluded": ["xx-1"]},
    )
    assert daily_policy.allowed_items(cfg.accounts[0].autopilot.daily) == ["测试物资"]
    device.frames = [
        home(),
        store(),
        shelf(badge=None),
        bill(),
        rewards.reward(),
        shelf(40, badge=None, sold=True),
        home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        assert submit(client)["results"][0]["verified_count"] == 1


def test_modal_amount_can_change_while_the_buy_button_stays_put(tmp_path, device):
    cfg = config(tmp_path, BUY)
    device.frames = [home(), store(), shelf(), bill()]
    db = Ledger(Path(cfg.data_dir))
    replaced = bill()
    replaced.image.paste("white", (760, 530, 815, 550))
    raw = device.capture_screen
    device.capture_screen = lambda: replaced.image if db.pending() else raw()
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "pending" and len(device.taps) == 3


def test_stop_before_confirmation_leaves_reservation_and_prevents_click(
    tmp_path, device, monkeypatch
):
    cfg = config(tmp_path, BUY)
    device.frames = [home(), store(), shelf(), bill()]
    with live.client_for(tmp_path, cfg) as client:
        claim = Ledger.claim

        def stop(*args, **kwargs):
            token = claim(*args, **kwargs)
            client.post(live.BASE + "stop").raise_for_status()
            return token

        monkeypatch.setattr(Ledger, "claim", stop)
        result = submit(client)
        assert result["pending"][0]["target"] == "测试物资" and len(device.taps) == 3


def test_game_date_switch_after_confirmation_keeps_credit_pending(tmp_path, device, monkeypatch):
    from core.automation import session

    cfg = config(tmp_path, BUY)
    device.frames = [
        home(),
        store(),
        shelf(),
        bill(),
        rewards.reward(),
        shelf(40, sold=True),
        home(),
    ]
    monkeypatch.setattr(
        session, "game_date", lambda: "2000-01-01" if len(device.taps) >= 4 else game_date()
    )
    with live.client_for(tmp_path, cfg) as client:
        assert submit(client)["state"] == "pending"


def test_slot_can_be_hired_and_started_but_not_started_twice(tmp_path, device):
    cfg = config(tmp_path, {"recruit": True})
    db = Ledger(Path(cfg.data_dir))
    a = cfg.accounts[0]
    facts = {
        "game_day": game_date(),
        "kind": "start",
        "slot": 1,
        "permits": 1,
        "before": 5,
        "minutes": 540,
        "rarity": 3,
        "tags": [],
    }
    for bad in [{"slot": 2}, {"minutes": 60}, {"tags": ["资深干员"], "rarity": 4}, {"before": 0}]:
        with pytest.raises(SafetyViolationError):
            db.claim(a, "recruit", "公招位 1", facts | bad)
    db.close(
        db.claim(a, "recruit", "公招位 1", facts), "manual_applied", {"confirmed_by_user": True}
    )
    with pytest.raises(SafetyViolationError):
        db.claim(a, "recruit", "公招位 1", facts)
    device.frames = [home(), *hire(), home()]
    with live.client_for(tmp_path, cfg) as client:
        assert submit(client)["results"][0]["verified_count"] == 1
        assert len(device.taps) == 4


@pytest.mark.parametrize("next_page", [base(60), screen("网络异常"), roster()])
def test_visit_needs_new_destination_not_just_a_click(tmp_path, device, next_page):
    cfg = config(tmp_path, {"visit_friends": True, "collect_credit": True})
    device.frames = [home(), *friends(), base(60), next_page]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client, spend=False)
        assert result["state"] == "pending"
        assert result["results"][0]["verified_count"] == 1
        assert result["pending"][0]["facts"]["visit"] == 2
        assert len(device.taps) == 4


@pytest.mark.parametrize("mode", ["disabled", "limit", "budget"])
def test_visit_stops_at_disabled_limit_or_budget(tmp_path, device, mode):
    cfg = config(tmp_path, {"visit_friends": True})
    if mode == "budget":
        cfg.safety.max_actions_per_run = 1
    device.frames = [
        home(),
        *friends(),
        base(60, end=mode == "disabled", limit=mode == "limit"),
        home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client, spend=False)
        assert result["state"] == "completed" and len(device.taps) == 4
        assert (live.preview(client)["executable_actions"] == 0) == (mode == "limit")
        assert (
            client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]["earned"] is None
        )


@pytest.mark.parametrize("after", [shelf(), shelf(160, take=True), shelf(80), screen("获得物资")])
def test_collection_requires_disappearance_and_balance_increase(tmp_path, device, after):
    cfg = config(tmp_path, {"collect_credit": True})
    device.frames = [home(), store(), shelf(take=True), after]
    with live.client_for(tmp_path, cfg) as client:
        assert submit(client, spend=False)["state"] == "pending"


def test_nothing_to_collect_not_confirmed(tmp_path, device):
    cfg = config(tmp_path, {"collect_credit": True})
    device.frames = [home(), store(), shelf(), home()]
    with live.client_for(tmp_path, cfg) as client:
        assert submit(client, spend=False)["results"][0]["outcome"] == "observed"
        assert live.preview(client)["executable_actions"] == 1


@pytest.mark.parametrize(
    ("limits", "badge"),
    [
        ({"max_price": 59}, "-50%"),
        ({"credit_limit": 59}, "-50%"),
        ({"credit_reserve": 41}, "-50%"),
        ({"min_discount": 51}, "-50%"),
        ({}, "50%"),
        ({}, None),
        ({"credit_items": ["测试"]}, "-50%"),
        ({"credit_items": ["测试物资", "材料"], "credit_excluded": ["测试物资"]}, "-50%"),
    ],
)
def test_never_open_unapproved_card(tmp_path, device, limits, badge):
    cfg = config(tmp_path, BUY | limits)
    device.frames = [home(), store(), shelf(badge=badge), home()]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["results"][0]["outcome"] == "observed"
        assert len(device.taps) == 3 and device.taps[-1][0] < 160


@pytest.mark.parametrize(
    "modal",
    [
        bill(price=61),
        bill(name="测试物资包"),
        bill(balance=90),
        bill(name="至纯源石"),
        screen("网络异常"),
    ],
)
def test_wrong_bill_never_paid(tmp_path, device, modal):
    cfg = config(tmp_path, BUY)
    device.frames = [home(), store(), shelf(), modal]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["results"][0]["outcome"] == "blocked" and not result["pending"]
        assert len(device.taps) == 3


def test_purchase_priority_and_decreasing_balance(tmp_path, device):
    cfg = config(
        tmp_path,
        BUY | {"credit_items": ["测试材料", "测试物资"], "credit_limit": 90, "credit_reserve": 10},
    )
    one = shelf(70, other=True)
    two = shelf(10, sold=True, other=True)
    for page in [one, two]:
        paint_sold(page, 1029, 402)
    device.frames = [
        home(),
        store(),
        shelf(other=True),
        bill("测试材料", 30),
        rewards.reward(),
        one,
        bill(balance=70),
        rewards.reward(),
        two,
        home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 2
        assert device.taps[2] == (1131, 415)
        u = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
        assert u["slots"] == [10, 1] and u["spent"] == 90


@pytest.mark.parametrize(
    "tail",
    [
        [rewards.reward(), shelf(40)],
        [rewards.reward(), shelf(41, sold=True)],
        [shelf(40, sold=True)],
        [screen("网络异常")],
    ],
)
def test_missing_purchase_evidence_holds_across_restart_and_manual_counts(tmp_path, device, tail):
    cfg = config(tmp_path, BUY)
    device.frames = [home(), store(), shelf(), bill(), *tail]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "pending" and len(device.taps) == len(device.frames) - 1
    with live.client_for(tmp_path, cfg) as client:
        assert not live.preview(client)["executable_actions"]
        body = {"id": result["pending"][0]["id"], "applied": True, "confirm": True}
        assert client.post(live.BASE + "resolve", json=body).status_code == 200
        assert not live.preview(client)["executable_actions"]
        u = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
        assert u["spent"] == 60 and u["manual"] == 1 and not u["earned"]


def test_durable_quota_in_transaction_across_profiles_and_game_dates(tmp_path, device):
    cfg = config(tmp_path, ALL)
    a = cfg.accounts[0]
    other = a.model_copy(deep=True)
    other.id = "renamed"
    db = Ledger(Path(cfg.data_dir))
    day = game_date()
    facts = {
        "game_day": day,
        "cost": 30,
        "discount": 50,
        "currency": "credit",
        "quantity": 1,
        "slot": 1,
        "before": 100,
    }

    def buy(**patch):
        return db.claim(other, "credit_shop", "测试物资", facts | patch)

    first = db.claim(a, "credit_shop", "测试物资", facts)
    db.close(first, "manual_applied", {"confirmed_by_user": True})
    assert db.daily_usage(other, day)["spent"] == 30
    assert db.daily_usage(other, "2000-01-01")["spent"] == 0
    for invalid in [
        {},
        {"slot": 2, "cost": 31},
        {"slot": 2, "game_day": "2000-01-01"},
        {"slot": 2, "cost": False},
        {"slot": 2, "currency": "green"},
        {"slot": 2, "discount": 0},
        {"slot": 2, "quantity": 2},
    ]:
        with pytest.raises(SafetyViolationError):
            buy(**invalid)
    db.close(buy(slot=2), "manual_not_applied", {"confirmed_by_user": True})
    db.close(buy(slot=2), "manual_applied", {"confirmed_by_user": True})
    with pytest.raises(SafetyViolationError):
        buy(slot=3)
    other.server = ServerRegion.BILIBILI
    assert db.daily_usage(other, day)["spent"] == 0


def test_preview_scope_preserves_reward_only_and_inspect(tmp_path, device):
    cfg = config(tmp_path, ALL)
    a = cfg.accounts[0]
    a.autopilot.reward_claims = ["daily"]
    a.autopilot.allow_event_clear = True
    b = a.model_copy(deep=True)
    b.id = "other"
    b.autopilot.expected_uid = "98765432"
    b.emulator.adb_endpoint = "fixture-002"
    cfg.accounts.append(b)
    with live.client_for(tmp_path, cfg) as client:
        url = live.BASE + "dry-run?"
        one = client.post(url + "daily_account_id=fixture").json()["plan"]
        assert [a["step"] for a in one["actions"]] == [*STEPS, "claim_daily"]
        assert all(a["account_id"] == "fixture" for a in one["actions"])
        old = client.post(url + "reward_account_id=fixture").json()["plan"]
        assert [a["step"] for a in old["actions"]] == ["claim_daily"]
        assert len(live.preview(client)["actions"]) == 12
        for query in [
            "daily_account_id=fixture&reward_account_id=fixture",
            "daily_account_id=missing",
        ]:
            assert client.post(url + query).status_code == 409
        assert client.post(url + "daily_account_id=fixture", json={"rounds": 3}).status_code == 409
        assert [a["step"] for a in batch.options(client, strategy="inspect")["actions"]] == [
            "event_scan"
        ] * 2
        assert not device.taps


def test_missing_opt_ins_and_conflicting_device(tmp_path, device):
    cfg = config(tmp_path, {})
    with live.client_for(tmp_path, cfg) as client:
        assert not live.preview(client)["actions"]
    cfg = config(tmp_path, ALL, spend=False)
    with live.client_for(tmp_path, cfg) as client:
        plan = live.preview(client)
        assert "货币" in plan["actions"][-1]["blocked_reason"]
        assert (
            live.run(client, plan).status_code == 403
        )  # permit confirmation independent of currency
    b = cfg.accounts[0].model_copy(deep=True)
    b.id = "second"
    cfg.accounts.append(b)
    with live.client_for(tmp_path, cfg) as client:
        p = client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"]
        assert not p["executable_actions"]
        assert not device.taps


@pytest.mark.parametrize(
    "change", [{"credit_excluded": ["测试物资"]}, {"credit_items": []}, {"credit_limit": 0}]
)
def test_empty_purchase_policy_is_blocked(tmp_path, device, change):
    cfg = config(tmp_path, BUY | change)
    with live.client_for(tmp_path, cfg) as client:
        assert "清单" in live.preview(client)["actions"][0]["blocked_reason"]
        assert not device.taps


@pytest.mark.parametrize("file", ["recruitment.json", "template/Credit/Store/CreditPoint.png"])
def test_changed_inputs_invalidate_preview(tmp_path, device, file):
    cfg = config(tmp_path, ALL)
    with live.client_for(tmp_path, cfg) as client:
        plan = live.preview(client)
        (Path(cfg.accounts[0].maa_dir) / "resource" / file).write_bytes(b"invalid")
        assert live.run(client, plan, confirm_spend=True).status_code == 409
        assert not device.taps


@pytest.mark.parametrize("tag", ["高级资深干员", "资深干员", "支援机械", "控场", None])
def test_protected_slot_or_permit_reserve_returns_without_confirm(tmp_path, device, tag):
    cfg = config(tmp_path, {"recruit": True, "permit_reserve": 2})
    device.frames = [
        home(),
        roster(),
        form(tags=[tag, *TAGS[1:]]) if tag else form(count=2),
        roster(),
        home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["results"][0]["outcome"] == "observed", result
        assert not result["pending"] and len(device.taps) == 4
        assert all(x < 160 for x, _ in device.taps[-2:])


def test_choose_highest_floor_then_shortest_with_multi_tag_protection():
    pool = [(3, {"A", "B"}), (3, {"C"}), (4, {"A", "D"}), (5, {"B", "C"})]
    assert choose_tags(pool, ["A", "B", "C", "D"]) is None
    assert choose_tags(pool, ["A", "D"]) == (4, ["D"])
    assert choose_tags(pool, ["A", "B"]) == (3, [])


@pytest.mark.parametrize(
    "frames",
    [
        [form(tags=TAGS[:4])],
        [form(tags=TAGS[:4] + ["未知"])],
        [form(selected=True)],
        [form(), form("08")],
        [form(), form("09"), form("09")],
        [form(), form("09", count=10)],
    ],
)
def test_invalid_recruit_form_never_submits(tmp_path, device, frames):
    cfg = config(tmp_path, {"recruit": True})
    device.frames = [home(), roster(), *frames]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert not result["pending"] and result["results"][0]["outcome"] == "blocked"
        assert len(device.taps) == len(device.frames) - 1


@pytest.mark.parametrize(
    "frames",
    [
        [*hire()[:-1], roster("聘用候选人")],
        [roster(), *start()[:-1], roster("立即招募", "01:00:00")],
        [roster(), *start()[:-1], roster()],
    ],
)
def test_wrong_slot_outcome_holds_all_later_actions(tmp_path, device, frames):
    cfg = config(tmp_path, ALL)
    device.frames = [home(), *frames]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "pending"
        assert [r["outcome"] for r in result["results"]] == [
            "pending",
            "skipped",
            "skipped",
            "skipped",
        ]
        assert not live.preview(client)["executable_actions"]
        assert len(device.taps) == len(device.frames) - 1
