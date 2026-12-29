"""Offline module costs, local plans and scope boundaries using fictional accounts."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from core.config import AccountConfig, AppConfig, EmulatorConfig, save_config
from core.services import modules, snapshots
from core.services.items import item_of
from server.app import create_app

X = "uniequip_002_mgllan"
Y = "uniequip_003_mgllan"
A = "/api/accounts/alpha/modules"
B = "/api/accounts/beta/modules"


def write_export(folder, **extra):
    folder.mkdir(parents=True, exist_ok=True)
    op = {"id": "char_248_mgllan", "name": "测试辅助", "own": True, "level": 60, "elite": 2}
    (folder / "latest_OperBoxData.json").write_text(
        json.dumps({"done": True, "own_opers": [{**op, **extra}]}), encoding="utf-8"
    )
    (folder / "latest_DepotData.json").write_text(
        json.dumps({"done": True, "data": {"4001": 220000, "mod_unlock_token": 4, "30115": 0}}),
        encoding="utf-8",
    )


@pytest.fixture
def client(tmp_path, monkeypatch):
    reject = Mock(side_effect=AssertionError("no devices, launcher or external services"))
    for target in (
        "server.app.create_emulator_adapter", "subprocess.Popen", "urllib.request.urlopen",
        "core.services.onboarding.run_maa_wakeup_and_update",
    ):
        monkeypatch.setattr(target, reject)
    cfg = AppConfig(
        data_dir=str(tmp_path / "isolated"),
        accounts=[
            AccountConfig(id=name, name=name, emulator=EmulatorConfig(type="none"), enabled=i < 2)
            for i, name in enumerate(("alpha", "beta", "disabled"))
        ],
    )
    for name in ("alpha", "beta"):
        write_export(Path(cfg.data_dir) / "accounts" / name)
    path = save_config(cfg, tmp_path / "config.json")
    before = path.read_bytes()
    with TestClient(create_app(config_path=path)) as c:
        yield c
    assert path.read_bytes() == before
    assert not (Path(cfg.data_dir) / "state/autopilot.sqlite3").exists()
    reject.assert_not_called()


def step(module=X, priority=1, level=1):
    return {"module": module, "priority": priority, "level": level}


def edit(client, *targets, url=A, reserve=0):
    saved = client.get(url).json()
    return {
        "account_id": saved["account_id"], "revision": saved["revision"],
        "targets": list(targets), "reserve": reserve,
    }


def items(rows):
    return {row["id"]: row for row in rows}


def test_catalog_complete():
    catalog = modules.catalog()
    assert len(catalog) >= 515
    for mid, spec in catalog.items():
        assert mid.startswith("uniequip_") and spec["operator"].startswith("char_")
        assert len(spec["costs"]) == len(spec["trust"]) == 3
        assert spec["trust"] == sorted(spec["trust"])
        for costs in spec["costs"]:
            assert all(type(n) is int and n > 0 for n in costs.values())
            assert all(item_of(item).name != item for item in costs)


def test_unlisted_costs_are_not_completed_upgrades(client):
    write_export(client.app.state.data_dir / "accounts/alpha", id="char_4230_mcnist")
    draft = edit(client, step("uniequip_002_mcnist"))
    result = client.post(A + "/preview", json=draft).json()
    assert result["steps"][0]["unlisted"] and result["totals"] == []


def test_preview_counts_only_incremental_costs_and_never_writes(client):
    data = client.app.state.data_dir
    payload = edit(client, step(priority=3, level=3), step(), reserve=50000)
    report = client.post(A + "/preview", json=payload).json()
    first, second = report["steps"]
    assert [first["start"], second["start"]] == [0, 1]
    assert [first["trust"], second["trust"]] == [0, 100]
    assert report["options"][X]["current"] is None
    assert items(first["materials"])["30115"]["gap"] == 2
    assert items(second["materials"])["30125"]["gap"] is None
    assert items(second["materials"])["4001"]["available"] == 90000
    totals = items(report["totals"])
    assert totals["4001"]["required"] == 300000
    assert totals["4001"]["gap"] == 130000
    assert totals["mod_unlock_token"]["gap"] == 8
    assert not (data / "state").exists()
    assert client.get(A).json()["plan"]["targets"] == []


def test_order_scope_revision_and_snapshot(client):
    payload = edit(client, step(Y), step())
    assert client.put(B, json=payload).status_code == 409
    assert client.put(B, json={**payload, "account_id": "beta"}).status_code == 409
    saved = client.put(A, json=payload).json()
    assert saved == client.get(A).json()
    assert saved["saved_at"] and saved["revision"] != payload["revision"]
    assert saved["plan"]["targets"] == [step(Y), step()]
    assert items(saved["steps"][1]["materials"])["mod_unlock_token"]["gap"] == 4
    assert client.put(A, json=payload).status_code == 409
    assert not client.get(B).json()["plan"]["targets"]
    assert client.get("/api/accounts/disabled/modules").status_code == 404
    cfg, root = client.app.state.config, client.app.state.data_dir
    key = snapshots.create_snapshot(cfg, root)
    assert client.put(A, json=edit(client)).status_code == 200
    assert [r["name"] for r in snapshots.compare_snapshot(cfg, root, key)
            if r["status"] == "有变化"] == [modules.plan_file(cfg.accounts[0])]
    dest = Path(snapshots.extract_snapshot(root, key)) / modules.plan_file(cfg.accounts[0])
    assert len(json.loads(dest.read_text())["plan"]["targets"]) == 2


@pytest.mark.parametrize("targets,status", [
    ([step(priority=0)], 422), ([step(priority=True)], 422), ([step(level=4)], 422),
    ([step(level="2")], 422), ([step()] * 121, 422), ([{**step(), "execute": True}], 422),
    ([step(), step(level=2)], 409), ([step(level=2), step(priority=2)], 409),
    ([step("nonexistent")], 409), ([step("uniequip_002_kalts")], 409),
])
def test_refuse_invalid_steps(client, targets, status):
    payload = edit(client, *targets)
    assert client.put(A, json=payload).status_code == status
    assert not (client.app.state.data_dir / "state").exists()


@pytest.mark.parametrize("evidence,level", [
    ([{"id": X, "level": 2}], 2),
    ({X: {"level": 2}}, 2),
    ({X: 2}, 2),
    ([{"id": Y, "level": 3}], None),
    ([{"id": X, "level": 2}, {"id": X, "level": 3}], None),
    ([{"id": X, "level": True}], None),
])
def test_only_count_verified_levels_for_exact_module(client, evidence, level):
    write_export(client.app.state.data_dir / "accounts/alpha", modules=evidence)
    result = client.post(A + "/preview", json=edit(client, step(level=3))).json()
    assert result["options"][X]["current"] == level
    assert items(result["totals"])["4001"]["required"] == (120000 if level else 300000)


def test_missing_owner_retained_but_no_new_steps_or_stale_saves(client):
    saved = client.put(A, json=edit(client, step())).json()
    previous = edit(client, step(level=2))
    archive = client.app.state.data_dir / "accounts/alpha"
    (archive / "latest_OperBoxData.json").unlink()
    (archive / "summary.md").write_text("干员总数 100", encoding="utf-8")
    assert client.put(A, json=previous).status_code == 409
    current = client.get(A).json()
    assert current["revision"] != saved["revision"]
    assert not current["options"][X]["owned"]
    assert client.put(A, json=edit(client, step(level=3))).status_code == 409
    assert client.put(A, json=edit(client, step(), reserve=2)).status_code == 200
    assert client.put(A, json=edit(client)).json()["options"] == {}


def test_rebinding_and_broken_plan_never_overwrite_old_file(client):
    payload = edit(client, step())
    assert client.put(A, json=payload).status_code == 200
    account = client.app.state.config.accounts[0]
    saved = client.app.state.data_dir / modules.plan_file(account)
    old = saved.read_bytes()
    account.autopilot.expected_uid = "100000123"
    assert not client.get(A).json()["plan"]["targets"]
    assert client.put(A, json=payload).status_code == 409
    assert old == saved.read_bytes()
    account.autopilot.expected_uid = ""
    saved.write_bytes(b"broken")
    assert client.get(A).status_code == 409
    assert client.put(A, json=payload).status_code == 409
    assert saved.read_bytes() == b"broken"


def test_demo_preview_is_disconnected_and_cannot_save(tmp_path, monkeypatch):
    reject = Mock(side_effect=AssertionError("demo cannot read real files"))
    monkeypatch.setattr("core.services.plan_data.read_account_snapshot", reject)
    url = "/api/accounts/demo-doctor/modules"
    with TestClient(create_app(force_demo=True)) as c:
        payload = edit(c, step(), url=url)
        assert c.post(url + "/preview", json=payload).status_code == 200
        assert c.put(url, json=payload).status_code == 403
        assert len(c.get(url).json()["steps"]) == 2
        assert c.get(A).status_code == 404
    reject.assert_not_called()
