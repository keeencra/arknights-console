"""Install a verified build beside older releases and atomically switch the launcher."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def publish(archive: Path, expected: str) -> Path:
    match = re.fullmatch(r"arknights-console-v(\d+\.\d+\.\d+)(?:-local)?-windows-x64\.zip", archive.name)
    if not match or not re.fullmatch("[0-9a-f]{64}", expected) or digest(archive) != expected:
        raise ValueError("Unexpected release name or SHA-256")
    latest = archive.parent / "latest"
    if latest.is_symlink() or latest.is_junction():
        raise ValueError("Unexpected launcher directory link")
    latest.mkdir(exist_ok=True)
    key = match[1] + "-" + expected[:12]
    target = latest / key
    with tempfile.TemporaryDirectory(dir=latest) as tmp:
        stage = Path(tmp) / "bundle"
        stage.mkdir()
        package = stage / archive.name
        shutil.copyfile(archive, package)
        if digest(package) != expected:
            raise ValueError("Archive changed during copy")
        package.with_suffix(".zip.sha256").write_text(f"{expected}  {package.name}\n", "ascii")
        signature = archive.with_suffix(".zip.sig")
        if signature.is_file():
            shutil.copyfile(signature, package.with_suffix(".zip.sig"))
        client = stage / "client"
        with zipfile.ZipFile(package) as z:
            for name in z.namelist():
                pieces = name.replace("\\", "/").split("/")
                if ":" in name or name.startswith(("/", "\\")) or ".." in pieces:
                    raise ValueError("Unsafe archive path")
                if any(p.lower() in {"config.json", "data", ".client-test", "private"} for p in pieces):
                    raise ValueError("Private files are not allowed")
            z.extractall(client)
        for item in ("arknights-console.exe", "_internal/bridge/node.exe",
                     "_internal/bridge/skland.mjs", "start.bat"):
            if not (client / item).is_file():
                raise ValueError(f"Incomplete release: {item}")
        if target.exists():
            if target.is_junction() or target.is_symlink():
                raise ValueError("Unexpected release directory link")
            for file in stage.rglob("*"):
                if file.is_file() and digest(file) != digest(target / file.relative_to(stage)):
                    raise ValueError("Existing release was changed, refusing to overwrite")
        else:
            stage.rename(target)
        starter = Path(tmp) / "start.bat"
        starter.write_text(
            '@echo off\nsetlocal\ncd /d "%~dp0"\n'
            f'"%~dp0{key}\\client\\arknights-console.exe" --config "%~dp0profile\\config.json" %*\n',
            "ascii",
        )
        info = Path(tmp) / "release.json"
        info.write_text(json.dumps({"version": match[1], "sha256": expected,
                                   "archive": f"{key}/{archive.name}"}, indent=2), "ascii")
        os.replace(info, latest / info.name)
        os.replace(starter, latest / starter.name)
    return latest / "start.bat"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    archive = args.archive.resolve(strict=True)
    expected = args.sha256.lower()
    subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("verify_portable.py")),
                    str(archive), "--sha256", expected], check=True)
    print("Verified launcher:", publish(archive, expected))
