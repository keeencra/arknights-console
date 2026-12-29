"""Automatic MAA export archiver (eliminates manual archive-*.bat PostRunScript setup)."""

from __future__ import annotations

import hashlib
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from core.config import AccountConfig, AppConfig
from core.planners.monthly_card import game_date

EXPORT_PATTERNS: tuple[tuple[str, str], ...] = (
    ("OperBoxData", "latest_OperBoxData.json"),
    ("DepotData", "latest_DepotData.json"),
)


def archive_directory(account: AccountConfig, data_dir: Path) -> Path:
    """Keep independent watch folders apart, even when an account is reconfigured."""
    directory = (data_dir / "accounts" / account.id).resolve()
    if account.maa_export_dir:
        source = str(Path(account.maa_export_dir).expanduser().resolve()).casefold()
        return directory / ("import-" + hashlib.sha256(source.encode()).hexdigest()[:16])
    return directory


def _find_latest_export(search_dirs: list[Path], keyword: str) -> Path | None:
    candidates: list[Path] = []
    for folder in search_dirs:
        if not folder.is_dir():
            continue
        for path in folder.glob(f"*{keyword}*.json"):
            if path.is_file() and path.stat().st_size > 0 and not path.name.startswith("latest_"):
                candidates.append(path)
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


def export_directories(account: AccountConfig) -> list[Path]:
    """Keep the source ownership check in sync with automatic export discovery."""
    if account.maa_export_dir:
        return [Path(account.maa_export_dir).expanduser()]
    if account.maa_dir:
        maa = Path(account.maa_dir)
        return [maa / "debug", maa / "data", maa]
    return []


def sync_account_exports(
    account: AccountConfig,
    data_dir: Path,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Copy newest MAA exported OperBox/Depot JSONs into data/accounts/<id>/."""
    search_dirs = export_directories(account)
    if account.maa_export_dir:
        source = search_dirs[0]
        if any((source / name).is_file() for _, name in EXPORT_PATTERNS):
            # An archive with latest_* files is read directly, never written to.
            return {"account_id": account.id, "dest_dir": str(source), "updated": []}

    dest_dir = archive_directory(account, data_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    today = game_date(now)

    updated: list[str] = []
    for keyword, latest_name in EXPORT_PATTERNS:
        src = _find_latest_export(search_dirs, keyword)
        if src is None:
            continue
        latest_dst = dest_dir / latest_name
        dated_dst = dest_dir / f"{today}_{keyword}.json"
        # Skip copy if destination already matches source mtime & size
        if (
            latest_dst.is_file()
            and latest_dst.stat().st_size == src.stat().st_size
            and int(latest_dst.stat().st_mtime) >= int(src.stat().st_mtime)
        ):
            continue
        shutil.copy2(src, latest_dst)
        shutil.copy2(src, dated_dst)
        updated.append(keyword)

    return {"account_id": account.id, "dest_dir": str(dest_dir), "updated": updated}


def sync_all_exports(config: AppConfig, data_dir: Path) -> list[dict[str, Any]]:
    return [sync_account_exports(acc, data_dir) for acc in config.active_accounts()]
