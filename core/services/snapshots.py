"""Versioned, local-only archives. No device, settings, log, or transaction restore path."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

from core.adapters.maa_watcher import archive_directory
from core.config import AppConfig
from core.services.local_files import checked_path as _checked
from core.services.modules import plan_file

MAX_SIZE = 32 * 1024 * 1024
SNAPSHOT = re.compile(r"\d{8}T\d{12}Z-[a-f0-9]{64}")
ALLOWED = re.compile(
    r"state/(?:operations|collection-[a-z_]+-[a-zA-Z0-9_-]+)\.json"
    r"|state/(?:modules|training)-[a-f0-9]{64}\.json"
    r"|riic/riic-[a-zA-Z0-9_-]+-(?:243|252|153|imported)\.json"
    r"|accounts/[a-zA-Z0-9_-]+/lobby-balance\.json"
    r"|accounts/[a-zA-Z0-9_-]+/(?:import-[a-f0-9]{16}/)?latest_(?:OperBox|Depot)Data\.json"
)


def _io_root(root: Path) -> Path:
    """Use long Windows paths for snapshot I/O without shortening entry names."""
    if os.name != "nt":
        return root
    path = str(root.resolve())
    if path.startswith(("\\\\?\\", "\\\\.\\")):
        return Path(path)
    if path.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + path[2:])
    return Path("\\\\?\\" + path)


def _extraction_folder(root: Path, names) -> Path:
    # mkdtemp uses a three-character prefix and an eight-character suffix.
    # Count UTF-16 code units as non-BMP characters occupy two on Windows.
    if os.name == "nt":
        parent = root.absolute() / "recovered" / ("x" * 11)
        for name in names:
            path = parent / name
            if (len(str(path).encode("utf-16-le")) >= 520
                    or len(str(path.parent).encode("utf-16-le")) >= 496):
                root = _io_root(root)
                break
    return _checked(root, "recovered")


def _current(config: AppConfig, root: Path) -> dict[str, bytes]:
    root = _io_root(root)
    names = ["state/operations.json"]
    for account in config.accounts:
        names.append(plan_file(account))
        names.append(plan_file(account, training=True))
        names.append(f"state/collection-{account.server.value}-{account.id}.json")
        names.extend(
            f"riic/riic-{account.id}-{layout}.json" for layout in ("243", "252", "153", "imported")
        )
        _checked(root, f"accounts/{account.id}")
        folder = archive_directory(account, root).relative_to(root.resolve()).as_posix()
        if not account.maa_export_dir:
            names.append(f"{folder}/lobby-balance.json")
        names.extend(f"{folder}/latest_{key}Data.json" for key in ("Depot", "OperBox"))
    output = {}
    size = 0
    for name in names:
        if not ALLOWED.fullmatch(name):
            raise ValueError("未知文件类型")
        path = _checked(root, name)
        if path.is_file():
            size += path.stat().st_size
            if size > MAX_SIZE:
                raise ValueError("文件总量超过限制")
            output[name] = path.read_bytes()
    return output


def list_snapshots(root: Path) -> list[dict]:
    folder = _checked(_io_root(root), "snapshots")
    if not folder.exists():
        return []
    result = []
    for path in sorted(folder.glob("*.json"), reverse=True):
        if SNAPSHOT.fullmatch(path.stem):
            try:
                at = datetime.strptime(path.stem.split("-")[0], "%Y%m%dT%H%M%S%fZ").replace(
                    tzinfo=UTC
                )
            except ValueError:
                continue
            result.append({"id": path.stem, "at": at.isoformat()})
    return result


def create_snapshot(config: AppConfig, root: Path) -> str:
    files = _current(config, root)
    if not files:
        raise ValueError("还没有可备份的本地档案")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    encoded = {key: base64.b64encode(data).decode("ascii") for key, data in files.items()}
    raw = json.dumps({"version": 1, "time": stamp, "files": encoded}, sort_keys=True).encode()
    key = stamp + "-" + hashlib.sha256(raw).hexdigest()
    folder = _checked(_io_root(root), "snapshots")
    folder.mkdir(exist_ok=True, parents=True)
    fd, name = tempfile.mkstemp(dir=folder)
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(raw)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(name, folder / (key + ".json"))
    finally:
        Path(name).unlink(missing_ok=True)
    return key


def _verified(root: Path, key: str) -> dict[str, bytes]:
    if not SNAPSHOT.fullmatch(key):
        raise ValueError("无效快照标识")
    path = _checked(_io_root(root), "snapshots/" + key + ".json")
    if not path.is_file() or path.stat().st_size > MAX_SIZE * 2:
        raise ValueError("文件缺失或过大")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != key.split("-")[1]:
        raise ValueError("快照内容已变化")
    doc = json.loads(raw)
    if (
        not isinstance(doc, dict)
        or doc.get("version") != 1
        or doc.get("time") != key.split("-")[0]
        or not isinstance(doc.get("files"), dict)
        or not doc["files"]
    ):
        raise ValueError("无效快照格式")
    files: dict[str, bytes] = {}
    seen = set()
    size = 0
    for name, value in doc["files"].items():
        if not ALLOWED.fullmatch(name) or name.casefold() in seen or not isinstance(value, str):
            raise ValueError("快照包含未知文件或冲突路径")
        seen.add(name.casefold())
        files[name] = base64.b64decode(value, validate=True)
        size += len(files[name])
        if size > MAX_SIZE:
            raise ValueError("文件总量超过限制")
    return files


def compare_snapshot(config: AppConfig, root: Path, key: str) -> list[dict]:
    saved, current = _verified(root, key), _current(config, root)
    rows = []
    for name in sorted(saved.keys() | current.keys()):
        if name not in saved:
            status = "仅当前"
        elif name not in current:
            status = "仅快照"
        elif saved[name] != current[name]:
            status = "有变化"
        else:
            status = "相同"
        rows.append(
            {"name": name, "status": status, "bytes": len(saved[name]) if name in saved else None}
        )
    return rows


def extract_snapshot(root: Path, key: str) -> str:
    files = _verified(root, key)
    folder = _extraction_folder(root, files)
    folder.mkdir(exist_ok=True, parents=True)
    # Keep the final component as short as the staging directory. Renaming
    # a tree can otherwise silently push its children past Windows MAX_PATH.
    destination = folder / uuid.uuid4().hex[:11]
    with tempfile.TemporaryDirectory(dir=folder) as staging:
        for name, data in files.items():
            target = Path(staging) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(data)
        Path(staging).rename(destination)
    return str(destination)
