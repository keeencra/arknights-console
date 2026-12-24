"""Side-by-side Windows upgrades. Keep the old program and original profile intact."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
import zipfile
from http.client import HTTPConnection
from pathlib import Path

from pydantic import BaseModel

from core import __version__
from core.config import load_config
from core.services import skland
from core.services.local_files import checked_path, save_model
from core.services.update_package import inspect_package, release_dir, storage, valid_version
from core.services.update_worker import record

TRIAL = "ARK_CONSOLE_UPDATE_PROBE"
TIMEOUT = 60


class Active(BaseModel):
    version: str
    previous: str | None = None
    seal: str = ""


def active(root):
    pointer = checked_path(root, "current.json")
    if not pointer.exists():
        return None
    if pointer.stat().st_size > 1024:
        raise ValueError("无效的版本记录")
    selected = Active.model_validate_json(pointer.read_bytes(), strict=True)
    valid_version(selected.version)
    if selected.previous and valid_version(selected.previous) >= valid_version(selected.version):
        raise ValueError("无效的回退版本")
    return selected


def preferred(config):
    # The original EXE is the durable entry point even after multiple updates.
    try:
        item = active(storage(config))
        if item and valid_version(item.version) > valid_version(__version__):
            return item.version
    except (ValueError, OSError):
        pass
    return None


def profile(config):
    cfg, path = load_config(config)
    if path != config or cfg.demo_mode:
        raise ValueError("找不到原正式档案")
    data = cfg.resolved_data_dir(config.parent)
    if not data.is_dir() or data.is_symlink() or data.is_junction():
        raise ValueError("请检查数据目录")
    if skland.vault(data).exists():
        skland.read(data)
    return data


def backup(config, root):
    """Keep one complete pre-update snapshot. Avoid restoring over any newer user data."""
    data = profile(config)
    if data == config.parent or root.is_relative_to(data) or data.is_relative_to(root):
        raise ValueError("更新目录与档案重叠")
    target = checked_path(root, "before-update.zip")
    with tempfile.TemporaryDirectory(dir=root, prefix="snapshot-") as tmp:
        dest = Path(tmp) / "backup.zip"
        with zipfile.ZipFile(dest, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as pack:
            pack.write(config, "config.json")

            def add(folder):
                for p in folder.iterdir():
                    if p.parent == data and p.name == "logs":
                        continue
                    if p.is_symlink() or p.is_junction():
                        raise ValueError("档案中有链接")
                    if p.is_dir():
                        add(p)
                    elif p.is_file() and p.stat().st_nlink == 1:
                        pack.write(p, "data/" + p.relative_to(data).as_posix())
                    else:
                        raise ValueError("档案无法安全备份")

            add(data)
        with zipfile.ZipFile(dest) as pack:
            if pack.testzip() or pack.read("config.json") != config.read_bytes():
                raise ValueError("备份校验失败")
        with dest.open("r+b") as file:
            os.fsync(file.fileno())
        os.replace(dest, target)


def proof_path(root, token):
    if not re.fullmatch("[0-9a-f]{32}", token):
        raise ValueError("无效的启动探测")
    return checked_path(root, "probe-" + token + ".json")


class Proof(BaseModel):
    pid: int
    version: str
    port: int
    profile_hash: str


def config_hash(config):
    return hashlib.sha256(config.read_bytes()).hexdigest()


class Probation:
    """Candidate can read its own health endpoint but cannot mutate user state."""

    def __init__(self, token, config, host, port):
        self.config = config
        self.root = storage(config)
        self.token = token
        self.path = proof_path(self.root, token)
        self.host = host
        self.port = port
        self.deadline = time.monotonic() + TIMEOUT + 15
        self.sent = False
        self.failed = False

    def _check(self):
        try:
            profile(self.config)
            for route in ("/api/health", "/"):
                conn = HTTPConnection(self.host, self.port, timeout=10)
                try:
                    conn.request("GET", route)
                    response = conn.getresponse()
                    body = response.read(1024 * 1024)
                    if response.status != 200:
                        raise ValueError("启动检查失败")
                    if route == "/":
                        if b"/assets/" not in body:
                            raise ValueError("页面资源不可用")
                    else:
                        status = json.loads(body)
                        if (
                            status["version"] != __version__ + "-local"
                            or status["demo_mode"]
                            or status["edition"] != "local"
                        ):
                            raise ValueError("版本不匹配")
                finally:
                    conn.close()
            save_model(
                self.path,
                Proof(
                    pid=os.getpid(),
                    version=__version__,
                    port=self.port,
                    profile_hash=config_hash(self.config),
                ),
            )
        except Exception:  # noqa: BLE001 - fail closed on any failed self-test
            self.failed = True

    def approved(self):
        if self.failed or time.monotonic() > self.deadline:
            raise ValueError("未通过启动检查")
        if not self.sent:
            self.sent = True
            threading.Thread(target=self._check, daemon=True).start()
            return False
        item = active(self.root)
        return bool(item and item.seal == self.token and item.version == __version__)


def _trial(exe, config, host, port, browser, version, root, previous):
    token = secrets.token_hex(16)
    path = proof_path(root, token)
    args = [str(exe), "--config", str(config), "--host", host, "--port", str(port)]
    if not browser:
        args.append("--no-browser")
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1", ARK_CONSOLE_CONFIG=str(config))
    env[TRIAL] = token
    child = subprocess.Popen(
        args, cwd=exe.parent, env=env, creationflags=subprocess.CREATE_NO_WINDOW
    )
    committed = False
    try:
        deadline = time.monotonic() + TIMEOUT
        while not path.is_file():
            if child.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("新版未能启动")
            time.sleep(0.15)
        proof = Proof.model_validate_json(path.read_bytes(), strict=True)
        if (
            proof.pid != child.pid
            or proof.version != version
            or proof.profile_hash != config_hash(config)
            or (port and port != proof.port)
        ):
            raise ValueError("启动结果不符")
        time.sleep(1)
        if child.poll() is not None:
            raise RuntimeError("新版启动后意外退出")
        # Single commit point. Before this replace the candidate cannot write any user data.
        save_model(
            checked_path(root, "current.json"),
            Active(version=version, previous=previous, seal=token),
        )
        committed = True
    finally:
        if not committed and child.poll() is None:
            child.terminate()
            child.wait(timeout=10)
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


def switch(config, version, host, port, browser, *, install):
    """Called with the profile's handoff gate held and its serving instance stopped."""
    try:
        root = storage(config)
    except (OSError, ValueError):
        return False
    old = None
    try:
        old = active(root)
        if valid_version(version) <= valid_version(__version__):
            raise ValueError("拒绝降级")
        if install:
            record(root, version, False)
            backup(config, root)
        previous = __version__ if install else (old.previous if old else None)
        exe = inspect_package(release_dir(root, version), version)
        _trial(exe, config, host, port, browser, version, root, previous)
    except Exception:  # noqa: BLE001 - handoff failures must resume the previous program
        # During an upgrade the pointer still selects the original release. If an
        # already installed version was damaged later, roll back its pointer as well.
        if not install:
            fallback = old.previous if old and old.previous else __version__
            try:
                save_model(checked_path(root, "current.json"), Active(version=fallback))
            except (ValueError, OSError):
                pass
        with contextlib.suppress(ValueError, OSError):
            record(root, version, False)
        return False
    if install:
        with contextlib.suppress(ValueError, OSError):
            record(root, version, True)
    return True
