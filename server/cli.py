"""CLI entrypoint to launch Arknights Console locally (supports windowless --silent mode)."""

from __future__ import annotations

import argparse
import errno
import ipaddress
import multiprocessing
import os
import socket
import sys
import threading
import webbrowser
from contextlib import nullcontext
from pathlib import Path
from typing import BinaryIO

import uvicorn

from core.adapters.scheduler_win import COLLECTION_SKIPPED, validate_managed_prefix
from core.config import AppConfig, load_config, resolve_config_path
from core.services.collector import run_auto_collect
from core.services.update_worker import UpdateWorker
from server import upgrade
from server.app import create_app

DEMO_PORT = 8766
_SIGNATURE = b"Arknights Console launcher v1\n"
_REQUEST = len(_SIGNATURE) + 1


def _instance_file(config_path: Path) -> BinaryIO:
    """A private, per-config lock with a one-byte browser request, never a URL."""
    path = config_path.with_name(f".{config_path.name}.arknights-console.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        stream = path.open("x+b", buffering=0)
    except FileExistsError:
        if path.is_symlink() or path.stat().st_nlink != 1:
            raise RuntimeError(f"Unexpected launcher lock: {path}") from None
        stream = path.open("r+b", buffering=0)
        if stream.read(len(_SIGNATURE)) != _SIGNATURE:
            stream.close()
            raise RuntimeError(f"Unrecognized launcher lock: {path}") from None
    else:
        stream.write(_SIGNATURE + b"\0\0")
    return stream


def _claim_instance(stream: BinaryIO, open_browser: bool) -> bool:
    """Keep the lock until the owning process closes the file, including on a crash."""
    stream.seek(len(_SIGNATURE))
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EAGAIN):
            raise
        if open_browser:
            stream.seek(_REQUEST)
            stream.write(b"\1")
        return False
    stream.seek(_REQUEST)
    stream.write(b"\0")
    return True


def _take_browser_request(stream: BinaryIO) -> bool:
    stream.seek(_REQUEST)
    if stream.read(1) != b"\1":
        return False
    stream.seek(_REQUEST)
    stream.write(b"\0")
    return True


def _bind(listener: socket.socket, host: str, port: int) -> tuple[str, int]:
    """Reserve the actual listener before any background work. Never probe other services."""
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        listener.bind((host, port))
    except OSError as exc:
        # On Windows SO_EXCLUSIVEADDRUSE can report WSAEACCES for an occupied port.
        if exc.errno not in (errno.EADDRINUSE, errno.EACCES, 10048, 10013) or not port:
            raise
        listener.bind(("::1" if listener.family == socket.AF_INET6 else "127.0.0.1", 0))
    listener.listen()
    return listener.getsockname()[:2]


def _setup_silent_streams(log_file: Path | None) -> None:
    """Redirect stdout/stderr to a log file so pythonw.exe / --noconsole never crashes uvicorn."""
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
    stream = (log_file or Path(os.devnull)).open("a", encoding="utf-8", buffering=1)
    sys.stdout = stream
    sys.stderr = stream


def main() -> None:
    multiprocessing.freeze_support()
    # A failed handoff returns here after closing its sockets and releasing the gate.
    retry_port = None
    for attempt in range(3):
        retry_port = _run(retry_port, redirect=attempt < 2)
        if retry_port is None:
            return


def _run(retry_port: int | None = None, *, redirect: bool = True) -> int | None:
    release = bool(getattr(sys, "frozen", False))
    parser = argparse.ArgumentParser(description="Start Arknights Console local server.")
    parser.add_argument(
        "--config",
        default=None,
        help="Path to config.json (overrides ARK_CONSOLE_CONFIG).",
    )
    parser.add_argument(
        "--demo", action="store_true", help="Use only built-in data, ignoring configs."
    )
    parser.add_argument("--host", default=None, help="Bind host (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, help="Preferred port (8765, or 8766 in demo mode).")
    parser.add_argument(
        "--no-browser", action="store_true", help="Do not auto-open browser on startup."
    )
    parser.add_argument(
        "--silent",
        action="store_true",
        help="Run silently (demo discards logs, otherwise uses data/logs/server.log).",
    )
    parser.add_argument(
        "--collect",
        action="store_true",
        help="Run one automated data collection pass (used by Windows Task Scheduler) and exit.",
    )
    parser.add_argument("--scheduled-prefix", help="Owner prefix of a registered collection task.")
    args = parser.parse_args()

    if (args.demo or release) and (args.collect or args.scheduled_prefix is not None):
        raise SystemExit(COLLECTION_SKIPPED)
    # Old --collect --silent tasks had no owner. Never fall back to a different config.
    if args.collect and args.silent and args.scheduled_prefix is None and not args.config:
        raise SystemExit(COLLECTION_SKIPPED)

    if release and args.config is None:
        # A portable double-click must not inherit a developer's profile.
        args.config = str(Path(sys.executable).resolve().parent / "config.json")
    config_path = None if args.demo else resolve_config_path(args.config)
    cfg, path = (AppConfig(demo_mode=True), None) if args.demo else load_config(config_path)
    data_dir = cfg.resolved_data_dir(config_path.parent) if config_path else None
    # A previously registered task may outlive the settings that created it.
    if args.scheduled_prefix is not None:
        if (
            not args.collect
            or not args.config
            or path is None
            or cfg.demo_mode
            or not cfg.active_accounts()
            or cfg.safety.read_only_mode
            or not cfg.scheduler.enabled
            or cfg.scheduler.sandbox_mode
            or cfg.scheduler.windows_task_prefix.strip() != args.scheduled_prefix
        ):
            raise SystemExit(COLLECTION_SKIPPED)
        validate_managed_prefix(args.scheduled_prefix, cfg.scheduler.protected_prefixes)
    silent = args.silent or sys.stdout is None or sys.stderr is None
    if args.collect:
        assert data_dir is not None
        if silent:
            _setup_silent_streams(data_dir / "logs" / "server.log")
        run_auto_collect(cfg, data_dir, trigger="scheduled_task", use_device=False)
        return

    host = args.host or cfg.server.host
    if release:
        if args.host and args.host.lower() not in ("127.0.0.1", "localhost", "::1"):
            parser.error("The portable client requires a loopback host")
        host = args.host or "127.0.0.1"
    if host.lower() == "localhost":
        host = "127.0.0.1"
    if args.demo:
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            parser.error("--demo requires a loopback host")
    port = args.port if args.port is not None else (DEMO_PORT if args.demo else cfg.server.port)
    if retry_port is not None:
        port = retry_port
    open_browser = not args.no_browser and cfg.server.open_browser
    owner = _instance_file(config_path) if config_path else nullcontext()
    portable = release and config_path is not None and not args.demo
    token = os.environ.pop(upgrade.TRIAL, "") if portable else ""
    gate = config_path.with_name(config_path.name + ".upgrade") if portable else None
    with owner as stream:
        if gate and not token:
            with _instance_file(gate) as start_gate:
                if not _claim_instance(start_gate, False) or not _claim_instance(stream, open_browser):
                    return
                preferred = upgrade.preferred(config_path) if redirect else None
                if preferred:
                    stream.close()
                    if upgrade.switch(config_path, preferred, host, port, open_browser, install=False):
                        return
                    return port
        elif stream is not None and not _claim_instance(stream, open_browser and not token):
            return
        if silent:
            _setup_silent_streams(data_dir / "logs" / "server.log" if data_dir else None)
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as listener:
            host, port = _bind(listener, host, port)
            address = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
            url = f"http://[{address}]:{port}" if ":" in address else f"http://{address}:{port}"
            app = create_app(
                config_path=config_path,
                force_demo=args.demo,
                start_background_collector=not args.demo,
            )

            probe = None
            target = None
            if portable:
                try:
                    app.state.updater = UpdateWorker(config_path)
                except (ValueError, OSError):
                    app.state.updater = None
                if token:
                    app.state.probation = True
                    probe = upgrade.Probation(token, config_path, host, port)

            # Uvicorn first calls this after startup and while the socket is still ours.
            async def notify() -> None:
                nonlocal open_browser, probe, target
                if probe:
                    if not probe.approved():
                        return
                    app.state.activate()
                    probe = None
                if portable and app.state.updater and not app.state.config.demo_mode:
                    target = app.state.updater.take(app.state.data_dir, app.state.quiesce)
                    if target:
                        server.should_exit = True
                        return
                requested = stream is not None and _take_browser_request(stream)
                if open_browser or requested:
                    open_browser = False
                    threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()

            print(f"Arknights Console {'demo' if args.demo else 'server'}: {url}", flush=True)
            config = uvicorn.Config(
                app,
                proxy_headers=False,
                host=host,
                port=port,
                log_config=None if silent else uvicorn.config.LOGGING_CONFIG,
                access_log=not silent,
                callback_notify=notify,
                timeout_notify=1,
            )
            server = uvicorn.Server(config)
            server.run(sockets=[listener])
        if target and gate:
            with _instance_file(gate) as handoff:
                if not _claim_instance(handoff, False):
                    return port
                stream.close()
                if not upgrade.switch(config_path, target, host, port, False, install=True):
                    return port


if __name__ == "__main__":
    main()
