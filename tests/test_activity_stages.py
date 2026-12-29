"""Synthetic CN game data tables. No external requests or local account files."""

import gzip
from datetime import datetime
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.services import activity_stages as api

CID, AID, ZID, SID, TOKEN = "0034", "act99sre", "act99sre_zone1", "act99side_08", "token_rep"
NOTICE = {
    "id": CID, "name": "星光", "rerun": True, "currency": "星币", "shop": "星空店",
    "start": "2026-12-16T04:00:00+08:00", "end": "2026-12-26T04:00:00+08:00",
    "shop_end": "2026-12-30T04:00:00+08:00", "wiki": "星光2026",
}


def ts(value):
    return int(datetime.fromisoformat(value).timestamp())


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(api, "build_opener", lambda *_: pytest.fail("unexpected network request"))


@pytest.fixture
def tables(monkeypatch):
    start, end = ts(NOTICE["start"]), ts(NOTICE["end"]) - 1
    event = {
        "id": AID, "name": "星光·复刻", "type": "TYPE_ACT9D0", "hasStage": True,
        "isReplicate": True, "startTime": start, "endTime": end,
        "rewardEndTime": ts(NOTICE["shop_end"]) - 1, "templateShopId": "shop_" + AID,
    }
    rewards = [
        {"type": "ACTIVITY_ITEM", "id": TOKEN, "dropType": "NORMAL", "occPercent": "ALWAYS"},
        {"type": "MATERIAL", "id": "31033", "dropType": "NORMAL", "occPercent": "USUAL"},
        {"type": "MATERIAL", "id": "30053", "dropType": "COMPLETE"},
        {"type": "MATERIAL", "id": "30043", "dropType": "SPECIAL"},
        {"type": "MATERIAL", "id": "unknown", "dropType": "NORMAL"},
        {"type": "DIAMOND", "id": "4002", "dropType": "COMPLETE"},
        {"type": "ACTIVITY_ITEM", "id": TOKEN, "dropType": "COMPLETE", "occPercent": "ALWAYS"},
    ]
    stage = {
        "stageId": SID, "zoneId": ZID, "code": "XC-8", "stageType": "ACTIVITY", "apCost": 21,
        "difficulty": "NORMAL", "performanceStageFlag": "NORMAL_STAGE", "diffGroup": "NONE",
        "canBattleReplay": True, "isStoryOnly": False, "isPredefined": False,
        "isHardPredefined": False, "stageDropInfo": {"displayDetailRewards": rewards},
    }
    raw = {
        "activity": {
            "basicInfo": {AID: event}, "zoneToActivity": {ZID: AID}, "activityItems": {AID: [TOKEN]},
            "activity": {"TYPE_ACT9D0": {AID: {"tokenItemId": TOKEN}}},
        },
        "zone": {
            "zones": {ZID: {"zoneID": ZID, "type": "ACTIVITY", "zoneNameSecond": "星河之下"}},
            "zoneValidInfo": {ZID: {"startTs": start, "endTs": end}},
        },
        "item": {"items": {TOKEN: {"itemId": TOKEN, "name": "星币", "itemType": "ACTIVITY_ITEM"}}},
        "stage": {
            "stages": {SID: stage}, "stageValidInfo": {SID: {"startTs": start, "endTs": end}},
        },
    }
    monkeypatch.setattr(api, "_get", lambda table, deadline: raw[table])
    return raw


def test_rerun_only_counts_explicit_routine_drops(tables):
    assert api.fetch([NOTICE]) == {CID: [{
        "stage": "XC-8", "stage_id": SID + "_rep", "cost": 21, "gain": 21, "drops": ["晶体元件"],
        "start": NOTICE["start"], "end": NOTICE["end"], "zone": "星河之下",
    }]}
    tables["stage"]["stages"][SID]["stageDropInfo"]["displayDetailRewards"][:2] = []
    assert api.fetch([NOTICE]) == {}


def test_first_run_uses_announced_release_after_maintenance(tables):
    aid, zid = "act99side", "act99side_zone1"
    event = tables["activity"]["basicInfo"].pop(AID)
    start = ts("2026-12-16T07:00:00+08:00")
    tables["activity"]["basicInfo"][aid] = dict(
        event, id=aid, name="星光", isReplicate=False, startTime=start, templateShopId="shop_" + aid,
    )
    tables["activity"]["zoneToActivity"] = {zid: aid}
    tables["activity"]["activityItems"] = {aid: [TOKEN]}
    tables["zone"]["zones"] = {zid: {"zoneID": zid, "type": "ACTIVITY"}}
    tables["zone"]["zoneValidInfo"] = {zid: {"startTs": start, "endTs": event["endTime"]}}
    tables["stage"]["stages"][SID]["zoneId"] = zid
    tables["stage"]["stageValidInfo"][SID]["startTs"] = start
    notice = dict(NOTICE, rerun=False, start="2026-12-16T12:00:00+08:00")
    assert api.fetch([notice])[CID][0]["start"] == notice["start"]
    assert api.fetch([notice])[CID][0]["stage_id"] == SID
    assert api.fetch([dict(notice, start="2026-12-17T12:00:00+08:00")]) == {}


def test_windows_must_be_nested_and_end_is_exclusive(tables):
    zone = tables["zone"]["zoneValidInfo"][ZID]
    stage = tables["stage"]["stageValidInfo"][SID]
    zone["startTs"] += 3600
    assert api.fetch([NOTICE]) == {}
    stage.update(startTs=zone["startTs"], endTs=zone["endTs"] - 3600)
    row, = api.fetch([NOTICE])[CID]
    assert row["start"] == "2026-12-16T05:00:00+08:00"
    assert row["end"] == "2026-12-26T03:00:00+08:00"
    zone["endTs"] += 1
    assert api.fetch([NOTICE]) == {}


@pytest.mark.parametrize("bad", [
    {"name": "星光2"}, {"rerun": False}, {"id": "34/45"}, {"start": "2026-12-16T04:00"},
    {"start": "2026-12-16T04:01+08:00"}, {"end": NOTICE["shop_end"]}, {"shop_end": NOTICE["end"]},
])
def test_event_identity_and_both_deadlines_are_mandatory(tables, bad):
    assert api.fetch([dict(NOTICE, **bad)]) == {}


def test_ambiguous_announcement_never_reassigns_stages_to_a_different_shop(tables):
    assert api.fetch([NOTICE, NOTICE]) == {}
    with pytest.raises(ValueError, match="多篇公告"):
        api.fetch([NOTICE, dict(NOTICE, id="34", shop="同名旧店")])


@pytest.mark.parametrize("bad", [
    {"stageId": "act98side_08"}, {"zoneId": "act99side_zone1"}, {"stageType": "MAIN"},
    {"code": "XC-EX-8"}, {"code": "CE-6"}, {"difficulty": "FOUR_STAR"}, {"diffGroup": "TOUGH"},
    {"isStoryOnly": True}, {"canBattleReplay": False}, {"isPredefined": True},
    {"etItemId": "ticket"}, {"apCost": True}, {"apCost": 0}, {"apCost": 100},
])
def test_ignore_non_replay_or_unrelated_stages(tables, bad):
    tables["stage"]["stages"][SID].update(bad)
    assert api.fetch([NOTICE]) == {}


def test_ignore_wrong_owner_and_missing_stage_window(tables):
    tables["activity"]["zoneToActivity"][ZID] = "act99side"
    assert api.fetch([NOTICE]) == {}
    tables["activity"]["zoneToActivity"][ZID] = AID
    tables["stage"]["stageValidInfo"].clear()
    assert api.fetch([NOTICE]) == {}


@pytest.mark.parametrize("fault", ["currency", "token", "binding", "type", "chance", "shop"])
def test_keep_materials_but_never_credit_an_uncertain_token(tables, fault):
    rewards = tables["stage"]["stages"][SID]["stageDropInfo"]["displayDetailRewards"]
    if fault == "currency":
        tables["item"]["items"][TOKEN]["name"] = "往期币"
    elif fault == "token":
        rewards[0]["id"] = "other"
    elif fault == "binding":
        tables["activity"]["activity"]["TYPE_ACT9D0"][AID]["tokenItemId"] = "other"
    elif fault == "type":
        tables["item"]["items"][TOKEN]["itemType"] = "MATERIAL"
    elif fault == "chance":
        rewards[0]["occPercent"] = "USUAL"
    else:
        tables["activity"]["basicInfo"][AID]["templateShopId"] = "shop_act99side"
    row, = api.fetch([NOTICE])[CID]
    assert (row["gain"], row["drops"]) == (0, ["晶体元件"])


def test_empty_input_and_unknown_table_do_not_connect():
    assert api.fetch([]) == {}
    with pytest.raises(ValueError):
        api._get("../stage", 5)


def test_item_table_unavailable_disables_coin_estimate_only(tables):
    tables.pop("item")
    row, = api.fetch([NOTICE])[CID]
    assert row["drops"] == ["晶体元件"] and row["gain"] == 0


@pytest.mark.parametrize(("status", "attempts"), [(503, 2), (404, 1), (302, 1)])
def test_one_bounded_retry_for_transient_failures_only(monkeypatch, status, attempts):
    handler = Mock(side_effect=api.HTTPError(api.BASE, status, "", {}, BytesIO()))
    monkeypatch.setattr(api, "_download", handler)
    monkeypatch.setattr(api, "time", SimpleNamespace(monotonic=lambda: 1, sleep=lambda _: None))
    with pytest.raises(api.HTTPError):
        api._get("stage", 5)
    assert handler.call_count == attempts
    if attempts == 2:
        handler.assert_called_with("stage", 5, retry=True)


def response(monkeypatch, payload, encoding="gzip", final=None):
    stream = BytesIO(payload)
    stream.headers = {"Content-Encoding": encoding}
    stream.status = 200
    stream.geturl = lambda: final or api.BASE + "zone_table.json"
    opener = Mock()
    opener.return_value.open.return_value = stream
    monkeypatch.setattr(api, "build_opener", opener)
    monkeypatch.setattr(api, "time", SimpleNamespace(monotonic=lambda: 10))
    return opener


def test_download_is_bounded_and_rejects_redirects(monkeypatch):
    opener = response(monkeypatch, gzip.compress(b"{}"))
    assert api._get("zone", 11) == {}
    assert opener.return_value.open.call_args.kwargs["timeout"] == 1
    handler, = opener.call_args.args
    assert handler.redirect_request() is None
    with pytest.raises(TimeoutError):
        api._get("zone", 10)
    response(monkeypatch, b"{}", "identity", final="https://example.invalid/")
    with pytest.raises(ValueError):
        api._get("zone", 11)


def test_oversized_wire_response_rejected_before_gzip_is_opened(monkeypatch):
    monkeypatch.setattr(api, "MAX_GZIP", 8)
    response(monkeypatch, b"uncompressed")
    with pytest.raises(ValueError, match="过大"):
        api._get("zone", 11)


@pytest.mark.parametrize("encoding", ["identity", "gzip"])
def test_download_size_checked_after_unpacking(monkeypatch, encoding):
    monkeypatch.setitem(api.LIMITS, "zone", 2)
    body = b"{} "
    response(monkeypatch, gzip.compress(body) if encoding == "gzip" else body, encoding)
    with pytest.raises(ValueError, match="过大"):
        api._get("zone", 11)
