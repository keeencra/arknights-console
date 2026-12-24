"""Test release trust, opt-in boundaries and reversible handoff with disposable fixtures."""

import hashlib
import zipfile
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from core.config import AppConfig, save_config
from core.services import update_package as package
from core.services import update_worker, updates
from server import cli, upgrade
from server.app import create_app


@pytest.fixture
def release(tmp_path, monkeypatch):
    version = "0.5.0"
    name = updates._package_name(version)
    origin = tmp_path / "assets"
    origin.mkdir()
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(package, "PUBLIC_KEY", key.public_key().public_bytes_raw().hex())
    with zipfile.ZipFile(origin / name, "w") as z:
        for f in sorted(package.REQUIRED | {"_internal/server/static/assets/bundle.js"}):
            z.writestr(f, b"test only")
    sha = hashlib.sha256((origin / name).read_bytes()).hexdigest()
    (origin / (name + ".sha256")).write_text(f"{sha}  {name}\n", encoding="ascii")
    (origin / (name + ".sig")).write_bytes(key.sign(package.signed_bytes(name, sha)))
    meta = {
        "tag_name": "v" + version,
        "draft": False,
        "prerelease": False,
        "assets": [
            {"name": p.name, "size": p.stat().st_size, "state": "uploaded"}
            for p in origin.iterdir()
        ],
    }
    monkeypatch.setattr(updates, "_fetch", lambda: meta)

    def fetch(url, path, limit, cancel):
        assert url.startswith(updates.RELEASES + "/download/v" + version + "/")
        assert not cancel()
        path.write_bytes((origin / url.split("/")[-1]).read_bytes())

    mock = Mock(side_effect=fetch)
    monkeypatch.setattr(package, "_download", mock)
    return version, name, origin, meta, mock


@pytest.fixture
def profile(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    config = save_config(AppConfig(data_dir="./data", accounts=[]), tmp_path / "config.json")
    return config, data, update_worker.UpdateWorker(config)


@pytest.mark.parametrize("mode", ["automatic", "confirm", "check"])
def test_modes_restart_confirmation_and_busy(release, profile, mode):
    version, _name, _origin, _meta, download = release
    config, data, worker = profile
    assert worker.handle(data, "status")["mode"] == "automatic"
    worker.handle(data, mode)
    worker = update_worker.UpdateWorker(config)
    worker.prepare_once(data, "auto")
    state = worker.handle(data, "status")
    assert state["mode"] == mode
    if mode == "check":
        assert state["available"] and not download.called and not worker.root.exists()
        return
    assert download.call_count == 3
    if mode == "confirm":
        assert state["phase"] == "ready"
        assert worker.take(data, lambda: True) is None
        with pytest.raises(ValueError):
            worker.handle(data, "install", "0.4.0")
        worker.handle(data, "install", version)
    else:
        assert state["phase"] == "waiting" and worker.take(data, lambda: True) is None
        worker.ready_at = 0
    assert worker.take(data, lambda: False) is None
    assert worker.take(data, lambda: True) == version
    assert worker.take(data, lambda: True) is None


def test_cancel_pending_and_prior_opt_out(release, profile):
    _config, data, worker = profile
    (data / "state").mkdir()
    (data / "state/client-updates.json").write_text('{"automatic":false}', encoding="utf8")
    worker.handle(data, "manual")
    worker.prepare_once(data, "auto")
    assert not release[-1].called
    worker.handle(data, "enable")
    worker.prepare_once(data, "auto")
    assert worker.phase == "waiting"
    worker.handle(data, "check")
    worker.ready_at = 0
    assert not worker.take(data, lambda: True)
    assert worker.phase == "idle"


@pytest.mark.parametrize("case", ["unsigned", "forged", "hash", "rename", "corrupt", "interrupted"])
def test_refuse_bad_releases(release, profile, case):
    version, name, origin, meta, download = release
    _config, data, worker = profile
    if case == "unsigned":
        meta["assets"] = [a for a in meta["assets"] if not a["name"].endswith(".sig")]
    elif case == "forged":
        (origin / (name + ".sig")).write_bytes(b"x" * 64)
    elif case == "hash":
        (origin / (name + ".sha256")).write_text("0" * 64 + "  " + name)
    elif case == "rename":
        (origin / (name + ".sha256")).write_text("0" * 64 + "  different.zip")
    elif case == "corrupt":
        (origin / name).write_bytes(b"broken")
    else:
        download.side_effect = TimeoutError()
    worker.prepare_once(data, "auto")
    assert worker.phase == ("idle" if case == "unsigned" else "failed")
    if case in ("unsigned", "forged", "hash", "rename"):
        assert download.call_count < 3
    assert not package.release_dir(worker.root, version).exists()
    assert not worker.take(data, lambda: True)


@pytest.mark.parametrize(
    "name",
    [
        "../write",
        "_internal/../config.json",
        "_internal/CON",
        "data/user",
        "_internal/file:stream",
        "_internal/MAA.exe",
        "_internal/private/auth",
        "start.bat",
    ],
)
def test_extraction_boundary(tmp_path, name):
    path = tmp_path / "input.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for entry in sorted(package.REQUIRED):
            archive.writestr(entry, b"fixture")
        archive.writestr("START.BAT" if name == "start.bat" else name, b"unexpected")
    with zipfile.ZipFile(path) as pack, pytest.raises(ValueError):
        list(package.entries(pack))


def test_recheck_changed_payload_and_refuse_redirection(release, profile):
    version = release[0]
    _config, data, worker = profile
    worker.prepare_once(data, "auto")
    folder = package.release_dir(worker.root, version)
    binary = package.inspect_package(folder, version)
    binary.write_bytes(b"changed")
    with pytest.raises(ValueError):
        package.inspect_package(folder, version)
    for unsafe in [
        "http://github.com/file",
        "https://example.invalid/",
        "https://github.com@invalid.example/",
    ]:
        with pytest.raises(ValueError):
            package.AssetRedirect().redirect_request(None, None, 302, "", {}, unsafe)


def test_backup_previous_pointer_and_failed_candidate(release, profile, monkeypatch):
    config, data, worker = profile
    sentinel = data / "accounts/alpha/archive.json"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_bytes(b"fixture")
    before = config.read_bytes()
    worker.prepare_once(data, "auto")
    upgrade.save_model(worker.root / "current.json", upgrade.Active(version=upgrade.__version__))
    monkeypatch.setattr(upgrade, "_trial", Mock(side_effect=TimeoutError()))
    assert not upgrade.switch(config, release[0], "127.0.0.1", 0, False, install=True)
    assert config.read_bytes() == before and sentinel.read_bytes() == b"fixture"
    with zipfile.ZipFile(worker.root / "before-update.zip") as z:
        assert (
            z.read("config.json") == before
            and z.read("data/accounts/alpha/archive.json") == b"fixture"
        )
    assert upgrade.active(worker.root).version == upgrade.__version__
    retry = update_worker.UpdateWorker(config)
    retry.prepare_once(data, "auto")
    assert retry.phase == "rollback"
    retry.handle(data, "manual")
    retry.prepare_once(data, "status")
    assert retry.phase == "waiting"


def test_quiesce_and_probation(profile, monkeypatch):
    config, _data, _worker = profile
    app = create_app(config_path=config, release=True)
    app.state.probation = True
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/config").status_code == 503
        assert client.post("/api/server/shutdown").status_code == 503
        app.state.activate()
        assert client.post("/api/updates?action=automatic").status_code == 403
        h = {"X-Ark-Update": "1", "Sec-Fetch-Site": "same-origin"}
        assert client.post("/api/updates?action=confirm", headers=h).json()["mode"] == "confirm"
        app.state.inflight = 1
        assert not app.state.quiesce()
        app.state.inflight = 0
        app.state.collector._running = True
        assert not app.state.quiesce()
        app.state.collector._running = False
        monkeypatch.setattr("server.app.Ledger.pending", lambda self: [{"id": "test"}])
        assert not app.state.quiesce()
        monkeypatch.setattr("server.app.Ledger.pending", lambda self: [])
        assert app.state.quiesce()
        assert client.get("/api/config").status_code == 503


def test_rollback_reuses_bound_port(monkeypatch):
    serve = Mock(side_effect=[43210, None])
    monkeypatch.setattr(cli, "_run", serve)
    cli.main()
    assert serve.call_args_list[-1].args == (43210,)
