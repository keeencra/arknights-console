"""No real network, MAA, credential store or device is needed for these scenarios."""

import copy
import json
import time
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from core.config import AccountConfig
from core.planners import prts
from core.services import prts_match as match
from core.services import skland
from core.services.accounts import roster_from_export
from server.app import create_app

OWN = {"name": "山", "id": "char_264_f12yin", "level": 80, "elite": 2, "potential": 2, "rarity": 6}
SKY = {**OWN, "skill": 7, "masteries": [0, 2, 1], "modules": {}, "trust": 100}
OP = {
    "name": "山",
    "skill": 2,
    "requirements": {"elite": 2, "level": 60, "skill_level": 9, "module": -1},
}
SUMMARY = {
    "stage_name": "main_02-01",
    "groups": [{"name": "先锋组", "opers": [{"name": "缺少"}, OP]}],
    "difficulty": 3,
    "doc": {"title": "测试"},
}
ACTION = {"type": "Deploy", "name": "先锋组", "location": [2, 1], "direction": "Right"}
ROW = {"id": 456, "available": True, "content": SUMMARY, "rating_level": 9.0}
LEVELS = [
    {"cat_three": "2-1", "stage_id": "#f#main_02-01"},
    {"cat_three": "2-1", "stage_id": "main_02-01"},
]


def own(ops=(OWN,), when=None):
    return json.dumps(
        {
            "done": True,
            "syncTime": (when or datetime.now(UTC)).isoformat(),
            "own_opers": ops,
        }
    )


class Public:
    def __init__(self):
        self.calls = []
        self.detail = copy.deepcopy({**ROW, "content": {**SUMMARY, "actions": [ACTION]}})

    def __call__(self, url):
        self.calls.append(url)
        assert url.startswith("https://prts.maa.plus/")
        if url.endswith("/level"):
            return {"data": LEVELS}
        if "/query?" in url:
            assert parse_qs(urlsplit(url).query) == {
                "page": ["1"],
                "limit": ["30"],
                "levelKeyword": ["main_02-01"],
                "desc": ["true"],
                "orderBy": ["hot"],
            }
            return {"data": {"data": [ROW]}}
        assert url.endswith("/get/456")
        return {"data": self.detail}


@pytest.fixture
def scene(tmp_path, monkeypatch):
    # A synthetic tile index stands in for the map adapter. No executable or device.
    tile = tmp_path / "fixture" / "resource" / "Arknights-Tile-Pos"
    tile.mkdir(parents=True)
    (tile / "overview.json").write_text(
        json.dumps({"map": {"code": "2-1", "stageId": "main_02-01"}}), encoding="utf8"
    )
    account = AccountConfig(
        id="pilot-a",
        name="测试",
        server="official",
        emulator={"type": "none"},
        autopilot={"expected_uid": "88888888"},
    )
    account = account.model_copy(update={"maa_dir": str(tmp_path / "fixture")})
    data = tmp_path / "isolated"
    source = match.resolve_account_dir(account, data) / "latest_OperBoxData.json"
    source.parent.mkdir(parents=True)
    source.write_text(own(), encoding="utf8")
    sky = {"ts": int(time.time()), "chars": [copy.deepcopy(SKY)]}
    links = {skland.scope(account): {"snapshot": sky}}
    monkeypatch.setattr(
        skland, "read", lambda directory: {"links": links} if directory == data else {}
    )
    return account, data, source, sky, Public()


def prepare(scene):
    a, d, _, _, fetch = scene
    result = match.recommend(a, d, "2-1", fetcher=fetch)
    assert result["feasible_count"] == 1
    item = result["items"][0]
    assert item["team"] == ["山"]
    return match.ExportRequest(stage="2-1", job_id=int(item["id"]), revision=item["revision"])


def test_exact_match_is_local_and_compiles_group_actions(scene):
    a, data, source, _, fetch = scene
    before = source.read_bytes()
    request = prepare(scene)
    assert len(fetch.calls) == 2
    job = match.export(a, data, request, fetcher=fetch)
    assert job == {"stage_name": "main_02-01", "opers": [OP], "actions": [{**ACTION, "name": "山"}]}
    assert len(fetch.calls) == 3 and all(
        x not in str(fetch.calls) for x in ("pilot-a", "88888888", "山")
    )
    assert source.read_bytes() == before
    assert list(data.rglob("*.json")) == [source]


@pytest.mark.parametrize(
    "change",
    ["ts", "future", "duplicate", "level", "id", "name", "bool", "missing", "other_account"],
)
def test_missing_conflicting_or_stale_skland_proof_cannot_export(scene, change):
    a, data, _, sky, fetch = scene
    if change == "ts":
        sky["ts"] -= 901
    elif change == "future":
        sky["ts"] += 30
    elif change == "duplicate":
        sky["chars"].append({**SKY, "name": "另一个名字"})
    elif change == "other_account":
        a = a.model_copy(
            update={"autopilot": a.autopilot.model_copy(update={"expected_uid": "77777777"})}
        )
    else:
        sky["chars"][0].update(
            {
                "level": {"level": 79},
                "id": {"id": "bad"},
                "name": {"name": "别名"},
                "bool": {"masteries": [0, True, 0]},
                "missing": {"masteries": []},
            }[change]
        )
    result = match.recommend(a, data, "2-1", fetcher=fetch)
    assert not result["feasible_count"] and "revision" not in result["items"][0]
    assert result["items"][0]["unverified_count"] == 1


@pytest.mark.parametrize(
    "change",
    [
        "id",
        "unavailable",
        "formation",
        "level",
        "difficulty",
        "another_account",
        "invalid_action",
        "renamed",
        "loop",
        "consumable",
        "skill",
        "operator_changed",
        "uid",
        "withdrawn",
        "command",
        "origin",
    ],
)
def test_changed_or_unsafe_detail_rejected(scene, change):
    a, data, source, _, fetch = scene
    request = prepare(scene)
    detail = fetch.detail
    job = detail["content"]
    if change == "id":
        detail["id"] = 457
    elif change == "unavailable":
        detail["available"] = False
    elif change == "formation":
        job["groups"][0]["opers"].reverse()
    elif change == "level":
        job["stage_name"] = "main_02-02"
    elif change == "difficulty":
        job["difficulty"] = 2
    elif change == "another_account":
        a = a.model_copy(update={"id": "pilot-b"})
    elif change == "invalid_action":
        job["actions"][0]["type"] = "Click"
    elif change == "renamed":
        job["actions"][0]["name"] = "另一组"
    elif change == "loop":
        job["loop_times"] = 2
    elif change == "consumable":
        job["use_sanity_potion"] = True
    elif change == "skill":
        job["groups"][0]["opers"][1]["skill"] = 1
    elif change == "operator_changed":
        source.write_text(own([{**OWN, "potential": 3}]), encoding="utf8")
    elif change == "uid":
        a = a.model_copy(
            update={"autopilot": a.autopilot.model_copy(update={"expected_uid": "11111111"})}
        )
    elif change == "withdrawn":
        detail["content"] = None
    elif change == "command":
        job["actions"][0]["extra"] = "command"
    else:
        job["actions"][0]["location"] = [-5, 66]
    with pytest.raises(ValueError):
        match.export(a, data, request, fetcher=fetch)


def test_preview_requires_one_operator_per_position_and_can_backtrack():
    squad = {"甲": OWN, "乙": OWN}
    item = {"name": "甲"}
    other = {"name": "乙"}
    groups = [{"name": "一组", "opers": [item, other]}, {"name": "二组", "opers": [item]}]

    def match_group(box):
        return prts.evaluate_job({"id": 12, "content": {"groups": groups}}, box)

    assert match_group(squad)["team"] == ["乙", "甲"]
    assert match_group({"甲": OWN})["missing_count"] == 1
    assert (
        prts.evaluate_job(
            {"id": 13, "content": {"opers": [item], "groups": groups[:1]}}, {"甲": OWN}
        )["missing_count"]
        == 1
    )


@pytest.mark.parametrize(
    "skill,rank,mastery,expected",
    [
        (2, 7, 2, "ok"),
        (2, 6, 2, "missing"),
        (2, 7, 1, "missing"),
        (2, 7, None, "unverified"),
        (0, 7, 3, "unverified"),
        (3, 7, 3, "missing"),
        (1, 7, 2, "missing"),
    ],
)
def test_skill_level_nine_depends_on_selected_skill(skill, rank, mastery, expected):
    owned = {"山": {**OWN, "skills": [0, mastery, 0], "skill_level": rank}}
    assert prts.check_operator({**OP, "skill": skill}, owned)[0] == expected


@pytest.mark.parametrize(
    "req",
    [
        {"skill_level": True},
        {"unknown": 0},
        {"module": 1},
        {"module": "other"},
        {"level": "60"},
        {"potentiality": 3, "potential": 2},
        {"skill_level": 11},
    ],
)
def test_ambiguous_requirements_are_not_proof(req):
    own = {**OWN, "module": {"id": "wrong", "level": 3}}
    assert prts.check_operator({**OP, "requirements": req}, {"山": own})[0] == "unverified"


@pytest.mark.parametrize(
    "bad",
    [
        {"opers": []},
        {"groups": [{"opers": []}]},
        {"opers": [True]},
        {"opers": [OP] * 13},
        {"groups": "bad"},
        {"opers": [{}]},
        {"opers": None},
    ],
)
def test_empty_or_invalid_teams_do_not_count_as_wins(bad):
    assert prts.evaluate_job({"id": 1, "content": bad}, {}) is None


def test_duplicate_source_name_or_id_is_ambiguous():
    assert not roster_from_export([OWN, {**OWN, "name": "别名"}], unique=True)
    assert not roster_from_export([OWN, {**OWN, "id": "different"}], unique=True)


def test_stale_maa_needs_exact_recent_skland_evidence(scene):
    a, d, source, sky, fetch = scene
    source.write_text(
        own([{**OWN, "skills": [0, 2, 1], "skill_level": 7}], datetime(2020, 1, 1, tzinfo=UTC)),
        encoding="utf8",
    )
    assert prepare(scene)
    sky["ts"] -= 901
    result = match.recommend(a, d, "2-1", fetcher=fetch)
    assert not result["feasible_count"] and "revision" not in result["items"][0]


def test_query_failure_is_not_an_empty_match_and_does_not_send_free_text(scene):
    a, d, _, _, fetch = scene
    assert match.recommend(a, d, "随意填写的备注", fetcher=fetch)["error"]
    assert len(fetch.calls) == 1 and "备注" not in fetch.calls[0]
    for empty in (None, "bad", [{"id": 456, "content": "not json"}], []):

        def query(url, rows=empty):
            return {"data": LEVELS} if url.endswith("/level") else {"data": {"data": rows}}

        result = match.recommend(a, d, "2-1", fetcher=query)
        assert bool(result["error"]) is (empty != [])


def test_ambiguous_normal_map_is_rejected():
    def levels(_):
        return {"data": LEVELS + [{"cat_three": "2-1", "stage_id": "another_map"}]}

    assert not prts.resolve_stage("2-1", fetcher=levels)


def test_invalid_request_or_external_contents_rejected():
    valid = {"stage": "2-1", "job_id": 456, "revision": "1" * 64}
    for override in (
        {"stage": "https://foo"},
        {"job_id": True},
        {"job_id": 0},
        {"content": ROW},
        {"revision": "old"},
    ):
        with pytest.raises(ValidationError):
            match.ExportRequest(**(valid | override))


def test_release_contract_only_serializes_the_job(tmp_path, monkeypatch, scene):
    account, data, source, _, fetch = scene
    other = {"id": "pilot-b", "name": "测试乙", "emulator": {"type": "none"}}
    safe = account.model_copy(update={"maa_dir": ""}).model_dump(mode="json")
    cfg = tmp_path / "test.json"
    cfg.write_text(
        json.dumps(
            {
                "data_dir": str(data),
                "safety": {"read_only_mode": True, "allow_spend_currency": False},
                "scheduler": {"enabled": False, "sandbox_mode": True},
                "accounts": [safe, other],
            }
        ),
        encoding="utf8",
    )
    monkeypatch.setattr(match.module_jobs, "_fetch", fetch)
    original_recommend = match.recommend
    original_export = match.export

    def mock_resources(a):
        assert not a.maa_dir and a.emulator.type == "none" and not a.autopilot.enabled
        return a.model_copy(update={"maa_dir": account.maa_dir})

    monkeypatch.setattr(
        match, "recommend", lambda a, d, s: original_recommend(mock_resources(a), d, s)
    )
    monkeypatch.setattr(match, "export", lambda a, d, r: original_export(mock_resources(a), d, r))
    path = "/api/accounts/pilot-a/prts/export"
    with TestClient(create_app(config_path=cfg, release=True), base_url="http://127.0.0.1") as c:
        assert c.get("/api/prts/recommend?stage=2-1").status_code == 400
        result = c.get("/api/prts/recommend?stage=2-1&account_id=pilot-a").json()
        payload = {"stage": "2-1", "job_id": 456, "revision": result["items"][0]["revision"]}
        headers = {"Origin": "http://127.0.0.1"}
        assert (
            c.post(path.replace("pilot-a", "pilot-b"), json=payload, headers=headers).status_code
            == 409
        )
        got = c.post(path, json=payload, headers=headers)
        assert got.status_code == 200, got.text
        assert set(got.json()) == {"account_id", "stage", "job_id", "job"}
        assert set(got.json()["job"]) == {"stage_name", "opers", "actions"}
        assert "88888888" not in got.text and str(source) not in got.text
    before = len(fetch.calls)
    with TestClient(create_app(force_demo=True, release=True), base_url="http://127.0.0.1") as c:
        assert c.post(path, json=payload, headers=headers).status_code == 403
        assert c.get("/api/prts/recommend?stage=2-1").status_code == 200
    assert len(fetch.calls) == before
