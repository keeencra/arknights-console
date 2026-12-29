"""Synthetic CN API responses. Never contact Penguin Statistics in the test suite."""

import gzip
from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.services import penguin_stats as stats

NOW = datetime(2026, 5, 1, 8, tzinfo=UTC)
MS = int(NOW.timestamp() * 1000)
NORMAL = {"itemId": "30012", "dropType": "NORMAL_DROP", "bounds": {"lower": 1, "upper": 2}}
STAGE = {
    "stageId": "main_01-07", "stageType": "MAIN", "code": "1-7", "apCost": 6,
    "existence": {"CN": {"exist": True}}, "dropInfos": [NORMAL, {"dropType": "NORMAL_DROP"}],
}
SAMPLE = {
    "stageId": STAGE["stageId"], "itemId": NORMAL["itemId"], "start": MS - 1000, "end": None,
    "times": 2_300_000_001, "quantity": 2_900_000_002, "stdDev": 0.7,
}
ROW = {
    "stage_id": "main_01-07", "stage": "1-7", "item_id": "30012", "name": "固源岩", "cost": 6,
    "times": SAMPLE["times"], "quantity": SAMPLE["quantity"], "start": SAMPLE["start"], "end": None,
}
EVENT = STAGE | {
    "stageId": "act47side_08_rep", "zoneId": "act47sre_zone1", "code": "AB-8",
    "stageType": "ACTIVITY", "apCost": 21,
    "existence": {"CN": {"exist": True, "openTime": MS - 5000, "closeTime": MS + 5000}},
}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(stats, "build_opener", lambda *_: pytest.fail("unexpected network access"))


def fetch(monkeypatch, stages, samples):
    get = Mock(side_effect={stats.STAGES: stages, stats.MATRIX: {"matrix": samples}}.get)
    monkeypatch.setattr(stats, "_get", get)
    rows = stats.fetch(NOW)
    assert [c.args[0] for c in get.call_args_list] == [
        "https://penguin-stats.io/PenguinStats/api/v2/stages",
        "https://penguin-stats.io/PenguinStats/api/v2/result/matrix?server=CN",
    ]
    assert len({c.args[1] for c in get.call_args_list}) == 1
    return rows


def test_exact_stage_item_and_64_bit_quantity_without_rounding(monkeypatch):
    assert fetch(monkeypatch, [STAGE], [SAMPLE]) == [ROW]
    assert stats.validate_rows([ROW]) == [ROW]


@pytest.mark.parametrize("sid,code,kind,item,name", [
    ("sub_02-01", "S2-1", "MAIN", "30012", "固源岩"),
    ("sub_03-2-2", "S3-4", "SUB", "30061", "破损装置"),
    ("main_13-13", "13-15", "MAIN", "31083", "环烃聚质"),
    ("wk_kc_6", "LS-6", "DAILY", "2004", "高级作战记录"),
    ("wk_fly_5", "CA-5", "DAILY", "3303", "技巧概要·卷3"),
    ("pro_a_1", "PR-A-1", "DAILY", "3231", "重装芯片"),
])
def test_nontrivial_ids_and_allowed_daily_item_families(monkeypatch, sid, code, kind, item, name):
    stage = dict(STAGE, stageId=sid, code=code, stageType=kind, dropInfos=[dict(NORMAL, itemId=item)])
    sample = dict(SAMPLE, stageId=sid, itemId=item, quantity=100, times=100)
    row, = fetch(monkeypatch, [stage], [sample])
    assert (row["stage_id"], row["stage"], row["item_id"], row["name"]) == (sid, code, item, name)


def test_rerun_never_borrows_first_run_or_permanent_statistics(monkeypatch):
    original = dict(EVENT, stageId="act47side_08", zoneId="act47side_zone1",
                    existence={"CN": {"exist": True, "openTime": MS - 9000, "closeTime": MS}})
    permanent = dict(EVENT, stageId="act47side_08_perm")
    sample = dict(SAMPLE, stageId=EVENT["stageId"], start=MS, end=MS + 5000)
    stages = [original, permanent, EVENT]
    other = [dict(sample, stageId=r["stageId"]) for r in (original, permanent)]
    assert not fetch(monkeypatch, stages, other)
    row, = fetch(monkeypatch, stages, [*other, sample])
    assert row["stage_id"] == "act47side_08_rep" and row["end"] == MS + 5000
    assert not fetch(monkeypatch, [dict(EVENT, zoneId="act47side_zone1")], [sample])


@pytest.mark.parametrize("patch", [
    {"start": MS + 1}, {"end": MS}, {"end": MS + 5001}, {"start": MS - 5001},
    {"start": MS // 1000}, {"end": None}, {"end": False},
])
def test_activity_needs_current_consistent_cn_and_matrix_windows(monkeypatch, patch):
    sample = dict(SAMPLE, stageId=EVENT["stageId"], end=MS + 5000)
    assert not fetch(monkeypatch, [EVENT], [sample | patch])


@pytest.mark.parametrize("bad", [
    {"dropInfos": []}, {"stageType": "ACTIVITY"}, {"difficulty": "FOUR_STAR"},
    {"code": "1-EX-7"}, {"code": "2-7"}, {"apCost": True}, {"apCost": 0},
    {"existence": {"CN": {"exist": False}, "US": {"exist": True}}},
    {"existence": {"CN": {"exist": True, "openTime": MS + 1}}},
    {"existence": {"CN": {"exist": True, "closeTime": MS}}},
])
def test_ignore_foreign_closed_and_non_normal_stages(monkeypatch, bad):
    assert not fetch(monkeypatch, [STAGE | bad], [SAMPLE])


@pytest.mark.parametrize("sid", ["tough_01-07", "main_01-07#f#1", "sub_01-07", "wk_melee_6"])
def test_same_code_with_wrong_identity_never_matches(monkeypatch, sid):
    assert not fetch(monkeypatch, [dict(STAGE, stageId=sid)], [dict(SAMPLE, stageId=sid)])


@pytest.mark.parametrize("bad", [
    {"itemId": "4002"}, {"itemId": "30013"}, {"stageId": "main_01-08"},
    {"times": 99, "quantity": 100}, {"times": 0}, {"times": "1000"}, {"quantity": True},
    {"times": 1000, "quantity": 2001}, {"times": 1000, "quantity": 999},
])
def test_insufficient_sample_or_impossible_quantity_is_not_ranked(monkeypatch, bad):
    assert not fetch(monkeypatch, [STAGE], [SAMPLE | bad])


def test_extra_copies_count_only_with_a_confirmed_normal_drop(monkeypatch):
    extra = dict(NORMAL, dropType="EXTRA_DROP", bounds={"lower": 0, "upper": 1})
    merged = dict(SAMPLE, times=1000, quantity=2001)
    assert not fetch(monkeypatch, [dict(STAGE, dropInfos=[extra])], [merged])
    row, = fetch(monkeypatch, [dict(STAGE, dropInfos=[NORMAL, extra])], [merged])
    assert row["quantity"] == 2001
    for kind in ("FIRST_CLEAR", "SPECIAL_DROP", "NORMAL_DROP", "FURNITURE"):
        conflict = dict(STAGE, dropInfos=[NORMAL, dict(NORMAL, dropType=kind)])
        assert not fetch(monkeypatch, [conflict], [SAMPLE])


def test_conflicting_active_samples_or_stage_metadata_are_rejected(monkeypatch):
    with pytest.raises(ValueError):
        fetch(monkeypatch, [STAGE], [SAMPLE, dict(SAMPLE, quantity=SAMPLE["times"])])
    with pytest.raises(ValueError):
        fetch(monkeypatch, [STAGE, dict(STAGE, apCost=9)], [SAMPLE])
    assert fetch(monkeypatch, [STAGE], [SAMPLE, dict(SAMPLE, end=MS)]) == [ROW]


@pytest.mark.parametrize("patch", [
    {"item_id": "30011"}, {"name": "源岩"}, {"quantity": 0}, {"quantity": 3.1},
    {"times": 99}, {"cost": False}, {"stage": "PR-A-1"}, {"stage_id": "main_02-07"},
    {"stage_id": "tough_01-07"}, {"end": MS - 1000}, {"start": "1"}, {"extra": "unsafe"},
])
def test_invalid_cache_fields_raise_instead_of_repairing(patch):
    with pytest.raises(ValueError):
        stats.validate_rows([ROW | patch])


def test_duplicate_or_inconsistent_cached_stage_cannot_be_mixed():
    with pytest.raises(ValueError):
        stats.validate_rows([ROW, ROW])
    with pytest.raises(ValueError):
        stats.validate_rows([ROW, dict(ROW, cost=9, item_id="30011", name="源岩")])


def response(monkeypatch, body, *, url=stats.STAGES, encoding="identity", status=200):
    stream = BytesIO(body)
    stream.headers = {"Content-Encoding": encoding}
    stream.status = status
    stream.geturl = lambda: url
    factory = Mock()
    factory.return_value.open.return_value = stream
    monkeypatch.setattr(stats, "build_opener", factory)
    monkeypatch.setattr(stats, "time", SimpleNamespace(monotonic=lambda: 10))
    return factory


def test_whitelist_and_socket_deadline_and_no_redirect(monkeypatch):
    with pytest.raises(ValueError):
        stats._get(stats.BASE + "result/matrix?server=US", 11)
    factory = response(monkeypatch, gzip.compress(b"[]"), encoding="gzip")
    with pytest.raises(TimeoutError):
        stats._get(stats.STAGES, 10)
    assert stats._get(stats.STAGES, 11) == []
    assert factory.return_value.open.call_args.kwargs["timeout"] == 1
    handler, = factory.call_args.args
    assert handler.redirect_request() is None
    response(monkeypatch, b"[]", url="https://example.invalid")
    with pytest.raises(ValueError):
        stats._get(stats.STAGES, 11)


def test_chunked_reads_obey_shared_deadline(monkeypatch):
    response(monkeypatch, b"[]")
    monkeypatch.setattr(stats, "time", SimpleNamespace(monotonic=Mock(side_effect=[10, 11])))
    with pytest.raises(TimeoutError):
        stats._get(stats.STAGES, 11)


@pytest.mark.parametrize("encoding", ["identity", "gzip"])
def test_independent_wire_and_unpacked_limits(monkeypatch, encoding):
    monkeypatch.setattr(stats, "MAX_BYTES", 2)
    payload = gzip.compress(b"[] ") if encoding == "gzip" else b"[] "
    response(monkeypatch, payload, encoding=encoding)
    with pytest.raises(ValueError, match="过大"):
        stats._get(stats.STAGES, 11)
    monkeypatch.setattr(stats, "MAX_GZIP", 1)
    response(monkeypatch, b"xx", encoding="gzip")
    with pytest.raises(ValueError, match="过大"):
        stats._get(stats.STAGES, 11)
