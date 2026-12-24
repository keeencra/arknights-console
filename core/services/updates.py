"""Check public releases without sending local version, account or device details."""

import json
import re
import threading
import time
from http.client import HTTPException
from pathlib import Path
from typing import Literal
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pydantic import BaseModel, Field

from core import __version__
from core.services.local_files import checked_path, save_model

REPO = "keeencra/arknights-console"
RELEASES = f"https://github.com/{REPO}/releases"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
VERSION = r"(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})"
DAY = 86400
_lock = threading.Lock()


class ReleaseState(BaseModel):
    automatic: bool = True
    mode: Literal["automatic", "confirm", "check"] = "automatic"
    signed: bool = False
    attempted: int = 0
    checked: int = 0
    latest: str | None = Field(default=None, pattern=f"^{VERSION}$")
    package: bool = False
    failed: bool = False


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _package_name(version: str) -> str:
    return f"arknights-console-v{version}-local-windows-x64.zip"


def _fetch():
    request = Request(
        API, headers={"Accept": "application/vnd.github+json", "User-Agent": "ArknightsConsole"}
    )
    with build_opener(_NoRedirect()).open(request, timeout=8) as response:
        raw = response.read(512 * 1024 + 1)
        if response.status != 200 or len(raw) > 512 * 1024:
            raise ValueError("Invalid release response")
    return json.loads(raw)


def _parse(doc):
    if (
        not isinstance(doc, dict)
        or doc.get("draft") is not False
        or doc.get("prerelease") is not False
    ):
        raise ValueError("Not a public stable release")
    match = re.fullmatch(f"v?({VERSION})", str(doc.get("tag_name")))
    if not match:
        raise ValueError("Invalid version")
    version = match[1]
    name = _package_name(version)
    assets = doc.get("assets")
    if not isinstance(assets, list):
        raise TypeError("No asset list")
    names = {
        a.get("name")
        for a in assets
        if isinstance(a, dict)
        and a.get("state") == "uploaded"
        and type(a.get("size")) is int
        and a["size"] > 0
        and isinstance(a.get("name"), str)
    }
    complete = doc["tag_name"].startswith("v") and {name, name + ".sha256"} <= names
    return version, complete, complete and name + ".sig" in names


def _status(state):
    current = __version__.split("-")[0]
    latest = state.latest
    newer = bool(
        latest and tuple(map(int, latest.split("."))) > tuple(map(int, current.split(".")))
    )
    # Never execute an asset or use links supplied by remote metadata or a cache.
    download = (
        f"{RELEASES}/download/v{latest}/{_package_name(latest)}"
        if newer and state.package
        else None
    )
    return {
        "current": current,
        "mode": state.mode,
        "signed": state.signed,
        "latest": latest,
        "available": newer,
        "automatic": state.automatic,
        "checked": state.checked,
        "failed": state.failed,
        "download": download,
        "release": f"{RELEASES}/tag/v{latest}" if latest and state.package else RELEASES,
        "checksum": download + ".sha256" if download else None,
    }


def check_updates(root: Path, action: str):
    """A failed or interrupted attempt also observes the daily automatic interval."""
    with _lock:
        path = checked_path(root, "state/client-updates.json")
        state = ReleaseState()
        if path.exists():
            if path.stat().st_size > 4096:
                raise ValueError("Invalid update preferences")
            state = ReleaseState.model_validate_json(path.read_bytes(), strict=True)
        now = int(time.time())
        if action in ("enable", "disable", "automatic", "confirm", "check"):
            if action in ("enable", "disable"):
                state.automatic = action == "enable"
            else:
                state.mode = action
            save_model(path, state)
        if action == "manual" or (
            action == "auto" and state.automatic and not 0 <= now - state.attempted < DAY
        ):
            state.attempted = now
            state.failed = True
            save_model(path, state)
            try:
                state.latest, state.package, state.signed = _parse(_fetch())
            except (OSError, ValueError, TypeError, HTTPException, RecursionError):
                return _status(state)
            state.checked = now
            state.failed = False
            save_model(path, state)
        return _status(state)
