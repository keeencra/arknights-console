"""Authenticated portable releases. No executable path or URL from release metadata."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import tempfile
import time
import zipfile
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from core.services.local_files import checked_path
from core.services.updates import RELEASES, VERSION, _package_name

PUBLIC_KEY = "97c03f5cc4a317e79f8bbbbcaea465605849b6ef756887c5a36e03e0c3909f0f"
MAX_ZIP = 384 * 1024**2
MAX_EXPANDED = 1024**3
EXE = "arknights-console.exe"
REQUIRED = {
    EXE,
    "_internal/server/static/index.html",
    "_internal/bridge/node.exe",
    "_internal/bridge/skland.mjs",
    "start.bat",
}
ALLOWED = {
    "start.bat",
    "start-demo.bat",
    EXE,
    "config.example.json",
    "config.schema.json",
    "DISCLAIMER.md",
    "README.md",
    "LICENSE",
    "NODE_LICENSE.txt",
}


def signed_bytes(name, digest):
    return f"arknights-console/windows-x64/v1\n{name}\n{digest}\n".encode("ascii")


def storage(config: Path):
    key = hashlib.sha256(config.name.casefold().encode()).hexdigest()[:12]
    return checked_path(config.parent, ".ark-updates/" + key)


def valid_version(version):
    if not isinstance(version, str) or not re.fullmatch(VERSION, version):
        raise ValueError("版本无效")
    return tuple(map(int, version.split(".")))


class AssetRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urlsplit(newurl)
        if u.scheme != "https" or u.netloc not in {
            "github.com",
            "release-assets.githubusercontent.com",
            "objects.githubusercontent.com",
            "github-releases.githubusercontent.com",
        }:
            raise ValueError("拒绝未知下载来源")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(url, dest, limit, cancel):
    req = Request(url, headers={"User-Agent": "ArknightsConsole", "Accept-Encoding": "identity"})
    deadline = time.monotonic() + 900
    with build_opener(AssetRedirect()).open(req, timeout=30) as stream, dest.open("xb") as file:
        length = int(stream.headers.get("Content-Length", "0"))
        if stream.status != 200 or not 0 <= length <= limit:
            raise ValueError("下载响应无效")
        total = 0
        while block := stream.read(min(1024 * 256, limit + 1)):
            total += len(block)
            if total > limit or time.monotonic() > deadline or cancel():
                raise ValueError("下载取消或大小超限")
            file.write(block)
        if not total or (length and total != length):
            raise ValueError("文件不完整")
        file.flush()
        os.fsync(file.fileno())


def authenticate(folder: Path, version: str):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    valid_version(version)
    name = _package_name(version)
    check = checked_path(folder, name + ".sha256")
    sig = checked_path(folder, name + ".sig")
    if sig.stat().st_size != 64 or check.stat().st_size > 512:
        raise ValueError("签名或校验文件格式无效")
    line = check.read_text("ascii").strip()
    if not re.fullmatch("[0-9a-f]{64}  " + re.escape(name), line):
        raise ValueError("校验文件与版本不符")
    digest = line[:64]
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLIC_KEY)).verify(
            sig.read_bytes(), signed_bytes(name, digest)
        )
    except InvalidSignature as exc:
        raise ValueError("发行签名无效") from exc
    return digest


def entries(pack):
    seen = set()
    total = 0
    if len(pack.infolist()) > 6000:
        raise ValueError("文件数超过限制")
    for item in pack.infolist():
        name = item.filename.replace("\\", "/").removesuffix("/")
        parts = name.split("/")
        total += item.file_size
        if (
            total > MAX_EXPANDED
            or item.flag_bits & 1
            or stat.S_ISLNK(item.external_attr >> 16)
            or item.external_attr & 0x400
            or ":" in name
            or name.casefold() in seen
            or any(
                not p
                or p in (".", "..")
                or p.endswith((" ", "."))
                or PureWindowsPath(p).is_reserved()
                or p.casefold()
                in {
                    "data",
                    "private",
                    "config.json",
                    "skland.win.json",
                    "gui.new.json",
                    "maa.exe",
                    "maacore.dll",
                    "adb.exe",
                    ".ark-updates",
                }
                for p in parts
            )
            or (parts[0] != "_internal" and (len(parts) > 1 or name not in ALLOWED))
        ):
            raise ValueError("拒绝异常的更新文件")
        seen.add(name.casefold())
        if not item.is_dir():
            yield item, name
    if not REQUIRED <= seen:
        raise ValueError("缺少必要的程序文件")


def inspect_package(folder: Path, version: str, *, extract=False):
    digest = authenticate(folder, version)
    archive = checked_path(folder, _package_name(version))
    client = checked_path(folder, "client")
    if extract:
        client.mkdir()
    if archive.stat().st_size > MAX_ZIP:
        raise ValueError("更新包过大")
    files = set()
    with archive.open("rb") as src:
        if hashlib.file_digest(src, "sha256").hexdigest() != digest:
            raise ValueError("更新包校验失败")
        src.seek(0)
        with zipfile.ZipFile(src) as pack:
            for item, name in entries(pack):
                dst = checked_path(client, name)
                files.add(name)
                with pack.open(item) as content:
                    if extract:
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        with dst.open("xb") as out:
                            shutil.copyfileobj(content, out)
                    else:
                        if not dst.is_file() or dst.stat().st_size != item.file_size:
                            raise ValueError("程序文件缺失")
                        with dst.open("rb") as disk:
                            if (
                                hashlib.file_digest(disk, "sha256").digest()
                                != hashlib.file_digest(content, "sha256").digest()
                            ):
                                raise ValueError("程序文件已改变")
    if not REQUIRED <= files or not any(
        n.startswith("_internal/server/static/assets/") and n.endswith(".js") for n in files
    ):
        raise ValueError("缺少客户端资源")
    if not extract:
        for d, dirs, names in os.walk(client, onerror=_unreadable):
            for n in dirs + names:
                p = Path(d) / n
                if (
                    p.is_junction()
                    or p.is_symlink()
                    or (n in names and p.relative_to(client).as_posix() not in files)
                ):
                    raise ValueError("更新目录存在其他文件")
    return client / EXE


def _unreadable(error):
    raise error


def release_dir(root, version):
    valid_version(version)
    return checked_path(root, "releases/" + version)


def prepare(root: Path, version: str, cancel):
    dst = release_dir(root, version)
    if dst.exists():
        try:
            return inspect_package(dst, version)
        except (OSError, ValueError, zipfile.BadZipFile):
            # Never discard an existing release or replace an executing program.
            dst.rename(dst.with_name(version + "-invalid-" + str(time.time_ns())))
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dst.parent, prefix="download-") as temp:
        folder = Path(temp)
        name = _package_name(version)
        url = f"{RELEASES}/download/v{version}/{name}"
        for suffix, limit in [(".sha256", 512), (".sig", 64)]:
            _download(url + suffix, folder / (name + suffix), limit, cancel)
        authenticate(folder, version)
        _download(url, folder / name, MAX_ZIP, cancel)
        if cancel():
            raise ValueError("已取消")
        inspect_package(folder, version, extract=True)
        if cancel():
            raise ValueError("已取消")
        folder.rename(dst)
    return dst / "client" / EXE
