"""Exercise startup with synthetic settings, mock sockets and no running services."""

import errno
import socket
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest

from core.config import AppConfig
from server import cli


@pytest.fixture
def launch(tmp_path, monkeypatch):
    config = tmp_path / "profile.json"
    config.write_text(
        AppConfig(data_dir=str(tmp_path / "data")).model_dump_json(), encoding="utf-8"
    )
    monkeypatch.setenv("ARK_CONSOLE_CONFIG", str(config))
    listener = MagicMock(family=socket.AF_INET)
    listener.__enter__.return_value = listener
    listener.getsockname.return_value = ("127.0.0.1", 34567)
    monkeypatch.setattr(socket, "socket", Mock(return_value=listener))
    deny = Mock(side_effect=AssertionError("never contact another instance or run a collector"))
    monkeypatch.setattr(socket, "create_connection", deny)
    monkeypatch.setattr("urllib.request.urlopen", deny)
    monkeypatch.setattr(cli, "run_auto_collect", deny)
    monkeypatch.setattr(cli, "_setup_silent_streams", Mock())
    monkeypatch.setattr(cli, "create_app", Mock())
    monkeypatch.setattr(cli.uvicorn, "Config", Mock())
    monkeypatch.setattr(cli.uvicorn, "Server", Mock())
    browser = Mock()
    monkeypatch.setattr(cli.webbrowser, "open", browser)

    def fake_thread(*, target, args, daemon):
        return SimpleNamespace(start=lambda: target(*args))

    monkeypatch.setattr(cli, "threading", SimpleNamespace(Thread=fake_thread))

    def start(*args):
        monkeypatch.setattr("sys.argv", ["console", *args])
        cli.main()

    def tick():
        # Run the synchronous Uvicorn notification without creating an event loop/socket pair.
        notify = cli.uvicorn.Config.call_args.kwargs["callback_notify"]
        with pytest.raises(StopIteration):
            notify().send(None)

    def serve(*, sockets):
        assert sockets == [listener]
        listener.listen.assert_called_once()
        browser.assert_not_called()
        tick()
        tick()

    run = cli.uvicorn.Server.return_value.run
    run.side_effect = serve
    yield SimpleNamespace(
        config=config, start=start, listener=listener, browser=browser, run=run, tick=tick
    )
    deny.assert_not_called()


@pytest.mark.parametrize("busy", [errno.EADDRINUSE, errno.EACCES])
def test_forced_demo_ignores_config_and_opens_only_owned_port(launch, monkeypatch, busy):
    def unexpected(*args, **kwargs):
        pytest.fail("explicit demo must not even resolve the user's config or lock")

    for name in ("resolve_config_path", "load_config", "_instance_file"):
        monkeypatch.setattr(cli, name, unexpected)
    launch.listener.bind.side_effect = [OSError(busy, "reserved"), None]
    launch.start("--demo", "--config", str(launch.config), "--silent")
    assert launch.listener.bind.call_args_list == [
        call(("127.0.0.1", 8766)),
        call(("127.0.0.1", 0)),
    ]
    cli._setup_silent_streams.assert_called_once_with(None)
    cli.create_app.assert_called_once_with(
        config_path=None, force_demo=True, start_background_collector=False
    )
    launch.browser.assert_called_once_with("http://127.0.0.1:34567")
    assert list(launch.config.parent.iterdir()) == [launch.config]


@pytest.mark.parametrize("args", [["--collect"], ["--host", "0.0.0.0"]])
def test_forced_demo_blocks_collection_and_external_binding(launch, args):
    with pytest.raises(SystemExit) as stopped:
        launch.start("--demo", "--config", str(launch.config), *args)
    assert stopped.value.code != 0
    cli.create_app.assert_not_called()
    launch.listener.bind.assert_not_called()
    launch.browser.assert_not_called()


def test_missing_config_is_first_run_not_forced_demo(launch):
    new = launch.config.parent / "first run" / "new.json"
    launch.start("--config", str(new), "--no-browser")
    launch.listener.bind.assert_called_once_with(("127.0.0.1", 8765))
    cli.create_app.assert_called_once_with(
        config_path=new, force_demo=False, start_background_collector=True
    )
    launch.browser.assert_not_called()
    assert not new.exists()


def test_duplicate_launcher_signals_only_the_owning_process(launch):
    def serve(*, sockets):
        launch.tick()
        launch.start("--config", str(launch.config))
        launch.browser.assert_not_called()
        launch.tick()
        launch.tick()

    launch.run.side_effect = serve
    launch.start("--no-browser")
    launch.listener.listen.assert_called_once()
    launch.browser.assert_called_once_with("http://127.0.0.1:34567")
    cli.create_app.assert_called_once_with(
        config_path=launch.config, force_demo=False, start_background_collector=True
    )


def test_failed_bind_never_starts_collector_and_releases_lock(launch):
    launch.listener.bind.side_effect = OSError(errno.EADDRINUSE, "busy")
    with pytest.raises(OSError):
        launch.start()
    cli.create_app.assert_not_called()
    launch.browser.assert_not_called()
    launch.listener.bind.side_effect = None
    launch.start()
    launch.browser.assert_called_once_with("http://127.0.0.1:34567")


def test_unknown_lock_content_is_never_trusted_or_changed(launch):
    unknown = launch.config.with_name(f".{launch.config.name}.arknights-console.lock")
    unknown.write_bytes(b"http://127.0.0.1:8765")
    with pytest.raises(RuntimeError, match="Unrecognized"):
        launch.start()
    assert unknown.read_bytes() == b"http://127.0.0.1:8765"
    launch.browser.assert_not_called()
    cli.create_app.assert_not_called()
