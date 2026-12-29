"""Parse exported Arknights operator box, depot, and summary files per account."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from core.services.items import item_of
from core.services.local_files import checked_path, save_model

MAX_JSON_BYTES = 8 * 1024 * 1024
RARITIES = (6, 5, 4, 3, 2, 1)


def _read_source(path: Path) -> tuple[str, str]:
    """Keep the modification time tied to the file we read, even during replacement."""
    with path.open(encoding="utf-8-sig") as stream:
        info = os.fstat(stream.fileno())
        if info.st_size > MAX_JSON_BYTES:
            raise ValueError("文件过大")
        return stream.read(), datetime.fromtimestamp(info.st_mtime, tz=UTC).isoformat()


def _sync_time(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return value.strip()


def parse_summary(text: str) -> dict[str, Any]:
    synced = re.search(r"同步时间\s*[:：]\s*(.+)", text)
    count_line = re.search(r"干员数\s*[:：]\s*(\d+)\s*(?:[（(]([^）)]*)[）)])?", text)
    six_star = re.search(r"六星\s*[:：]\s*(.+)", text)
    return {
        "synced_at": _sync_time(synced.group(1)) if synced else None,
        "operator_count": int(count_line.group(1)) if count_line else None,
        "rarity_text": count_line.group(2).strip() if count_line and count_line.group(2) else None,
        "six_star_text": six_star.group(1).strip() if six_star else None,
    }


def _parse_six_stars_from_summary(text: str | None) -> list[dict[str, Any]]:
    if not text:
        return []
    roster: list[dict[str, Any]] = []
    for part in text.split("、"):
        trimmed = part.strip()
        if not trimmed:
            continue
        m = re.match(r"^(.+?)\s*\(E(\d+)L(\d+)\)$", trimmed)
        if m:
            roster.append(
                {
                    "name": m.group(1),
                    "elite": int(m.group(2)),
                    "level": int(m.group(3)),
                    "potential": 0,
                }
            )
        else:
            roster.append({"name": trimmed, "elite": 0, "level": 0, "potential": 0})
    roster.sort(key=lambda item: (-item["elite"], -item["level"], item["name"]))
    return roster


def _parse_rarities_from_summary(text: str | None) -> list[dict[str, int]]:
    if not text:
        return []
    rows = [
        {"rarity": int(m.group(1)), "count": int(m.group(2))}
        for m in re.finditer(r"(\d)星\s*[:：]\s*(\d+)", text)
        if int(m.group(2)) > 0
    ]
    rows.sort(key=lambda row: -row["rarity"])
    return rows


def summarize_box(own_opers: list[dict[str, Any]]) -> dict[str, Any]:
    rarity_counts = dict.fromkeys(RARITIES, 0)
    six_stars: list[dict[str, Any]] = []
    names: list[str] = []

    for oper in own_opers:
        if not isinstance(oper, dict):
            continue
        name = oper.get("name")
        if not isinstance(name, str) or not name or oper.get("own") is False:
            continue
        rarity = int(oper.get("rarity") or 0)
        elite = int(oper.get("elite") or 0)
        level = int(oper.get("level") or 0)
        potential = int(oper.get("potential") or 0)
        if rarity in rarity_counts:
            rarity_counts[rarity] += 1
        names.append(name)
        if rarity == 6:
            six_stars.append({"name": name, "elite": elite, "level": level, "potential": potential})

    six_stars.sort(key=lambda item: (-item["elite"], -item["level"], item["name"]))
    return {
        "total": len(names),
        "rarities": [
            {"rarity": r, "count": rarity_counts[r]} for r in RARITIES if rarity_counts[r] > 0
        ],
        "six_stars": six_stars,
        "names": names,
    }


def _depot_counts(data: dict[str, Any]) -> dict[str, int | float]:
    """Keep the full inventory for planners, including explicitly reported zeros."""
    counts: dict[str, int | float] = {}
    for item_id, raw_val in data.items():
        if isinstance(raw_val, bool):
            continue
        try:
            count = float(raw_val)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(count) and count >= 0:
            counts[str(item_id)] = int(count) if count.is_integer() else count
    return counts


class LobbyBalance(BaseModel):
    account: str
    export_digest: str
    observed_at: datetime
    value: int


def _matches_depot(value, prior):
    # Warehouse abbreviates large values in units of 0.1 万.
    return type(value) is int and type(prior) is int and 0 <= value <= 999_999_999 and (
        value == prior or (prior >= 10_000 and prior % 1000 == 0 and abs(value - prior) < 1000)
    )


def save_lobby_balance(folder, account_id, value, started):
    """Attach a verified balance to exactly one fresh export. Leave MAA files untouched."""
    try:
        path = checked_path(folder, "latest_DepotData.json")
        text, updated = _read_source(path)
        payload = json.loads(text)
        if not isinstance(payload, dict) or payload.get("done") is not True:
            return False
        if not isinstance(payload.get("data"), dict) or not _sync_time(payload.get("syncTime")):
            return False
        now = datetime.now(UTC)
        if not started <= datetime.fromisoformat(updated) <= now:
            return False
        if not _matches_depot(value, payload["data"].get("4001")):
            return False
        save_model(checked_path(folder, "lobby-balance.json"), LobbyBalance(
            account=account_id, export_digest=hashlib.sha256(text.encode()).hexdigest(),
            observed_at=now, value=value,
        ))
        return True
    except (OSError, TypeError, ValueError):
        return False


def _balance(folder, account_id, text, prior):
    try:
        path = checked_path(folder, "lobby-balance.json")
        if path.is_file() and path.stat().st_size < 4096:
            rec = LobbyBalance.model_validate_json(path.read_bytes(), strict=True)
            if (rec.account == account_id and rec.export_digest == hashlib.sha256(text.encode()).hexdigest()
                    and _matches_depot(rec.value, prior)):
                return rec
    except (OSError, ValueError):
        pass
    return None


def read_depot_file(path: Path) -> tuple[dict[str, int | float], str, str | None]:
    text, updated_at = _read_source(path)
    return _depot_record(text, updated_at)


def _depot_record(text, updated_at):
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
        raise TypeError("缺少有效的仓库数据")
    if data.get("done") is False:
        raise ValueError("仓库导出尚未完成")
    counts = _depot_counts(data["data"])
    if data["data"] and not counts:
        raise ValueError("没有可解析的库存记录")
    return counts, updated_at, _sync_time(data.get("syncTime"))


def summarize_depot(data: dict[str, Any] | None) -> dict[str, Any]:
    return _summarize_counts(_depot_counts(data or {}))


def _summarize_counts(counts: dict[str, int | float]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for item_id, count in counts.items():
        if count == 0:
            continue
        meta = item_of(str(item_id))
        rows.append(
            {
                "id": str(item_id),
                "name": meta.name,
                "count": count,
                "group": meta.group,
                "order": meta.order,
            }
        )

    def _strip(row: dict[str, Any]) -> dict[str, Any]:
        return {"id": row["id"], "name": row["name"], "count": row["count"]}

    currency = sorted(
        (r for r in rows if r["group"] == "currency"),
        key=lambda r: (r["order"], -r["count"]),
    )
    materials = sorted(
        (r for r in rows if r["group"] == "material"),
        key=lambda r: (r["order"], -r["count"]),
    )[:20]
    supplies = sorted(
        (r for r in rows if r["group"] not in ("currency", "material")),
        key=lambda r: r["order"],
    )[:14]

    return {
        "kinds": len(rows),
        "currency": [_strip(r) for r in currency],
        "materials": [_strip(r) for r in materials],
        "supplies": [_strip(r) for r in supplies],
    }


def roster_from_export(own_opers: list, *, unique: bool = False) -> dict[str, dict[str, Any]]:
    """Keep aliases for catalogue lookups, require unambiguous IDs for PRTS."""
    box_map = {}
    own = [o for o in own_opers if isinstance(o, dict) and o.get("own") is not False]
    names = Counter(str(o.get("name")) for o in own) if unique else None
    ids = Counter(str(o.get("id") or o.get("charId")) for o in own) if unique else None
    for oper in own:
        name = oper.get("name")
        if not isinstance(name, str) or not name:
            continue
        cid = oper.get("id") or oper.get("charId")
        if unique and (names[name] != 1 or (cid and ids[str(cid)] != 1)):
            continue
        if any(isinstance(oper.get(key), (bool, float)) for key in ("elite", "level", "potential")):
            continue
        box_map[name] = {
            "char_id": cid,
            "elite": int(oper.get("elite") or 0),
            "level": int(oper.get("level") or 0),
            "potential": int(oper.get("potential") or 0),
            "rarity": int(oper.get("rarity") or 0),
            "skill_level": oper.get("skill_level") or oper.get("skillLevel"),
            "skills": oper.get("skills"),
            "modules": oper.get("modules") or oper.get("equip"),
            "module": oper.get("module"),
        }
    return box_map


def read_account_snapshot(
    account_id: str,
    account_dir: Path,
    *,
    unique: bool = False,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Read one account directory and return (account_view, matchable_box_map)."""
    errors: list[str] = []
    view: dict[str, Any] = {
        "id": account_id,
        "dir": str(account_dir),
        "files": {"oper_box": False, "depot": False, "summary": False},
        "summary": {
            "synced_at": None,
            "updated_at": None,
            "operator_count": None,
            "rarity_text": None,
        },
        "box": {
            "present": False,
            "source": "missing",
            "updated_at": None,
            "synced_at": None,
            "total": 0,
            "rarities": [],
            "six_stars": [],
            "from_summary": False,
        },
        "depot": {
            "present": False,
            "source": "missing",
            "updated_at": None,
            "synced_at": None,
            "kinds": 0,
            "currency": [],
            "materials": [],
            "supplies": [],
        },
        "depot_counts": {},
        "errors": errors,
    }
    box_map: dict[str, dict[str, Any]] = {}
    summary: dict[str, Any] = {
        "synced_at": None,
        "operator_count": None,
        "rarity_text": None,
        "six_star_text": None,
    }

    box_file = account_dir / "latest_OperBoxData.json"
    if box_file.exists():
        try:
            text, updated_at = _read_source(box_file)
            data = json.loads(text)
            if not isinstance(data, dict) or not isinstance(data.get("own_opers"), list):
                raise TypeError("缺少有效的干员列表")
            if data.get("done") is False:
                raise ValueError("干员导出尚未完成")
            own_opers = data["own_opers"]
            if own_opers and not any(
                isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"]
                for row in own_opers
            ):
                raise ValueError("没有可解析的干员记录")
            agg = summarize_box(own_opers)
            box_map = roster_from_export(own_opers, unique=unique)
            view["files"]["oper_box"] = True
            view["box"] = {
                "present": True,
                "source": "maa_export",
                "updated_at": updated_at,
                "synced_at": _sync_time(data.get("syncTime")),
                "total": agg["total"],
                "rarities": agg["rarities"],
                "six_stars": agg["six_stars"],
                "from_summary": False,
            }
        except (OSError, ValueError, TypeError, OverflowError) as exc:
            view["box"]["source"] = "error"
            box_map.clear()
            errors.append(f"latest_OperBoxData.json: {exc}")

    depot_file = account_dir / "latest_DepotData.json"
    if depot_file.exists():
        try:
            text, updated_at = _read_source(depot_file)
            counts, updated_at, synced_at = _depot_record(text, updated_at)
            balance = _balance(account_dir, account_id, text, counts.get("4001"))
            if balance:
                counts["4001"] = balance.value
            view["files"]["depot"] = True
            view["depot_counts"] = counts
            view["depot"] = {
                "present": True,
                "source": "maa_export",
                "updated_at": updated_at,
                "synced_at": synced_at,
                "lmd_verified_at": balance.observed_at.isoformat() if balance else None,
                **_summarize_counts(counts),
            }
        except (OSError, ValueError, TypeError, OverflowError) as exc:
            view["depot"]["source"] = "error"
            errors.append(f"latest_DepotData.json: {exc}")

    summary_file = account_dir / "summary.md"
    if summary_file.exists():
        try:
            text, updated_at = _read_source(summary_file)
            summary = parse_summary(text)
            view["files"]["summary"] = True
            view["summary"] = {
                "synced_at": summary["synced_at"],
                "updated_at": updated_at,
                "operator_count": summary["operator_count"],
                "rarity_text": summary["rarity_text"],
            }
        except (OSError, ValueError, OverflowError) as exc:
            if not view["box"]["present"]:
                view["box"]["source"] = "error"
            errors.append(f"summary.md: {exc}")

    if not view["box"]["present"] and summary["operator_count"] is not None:
        view["box"] = {
            "present": True,
            "from_summary": True,
            "source": "summary",
            "updated_at": view["summary"]["updated_at"],
            "synced_at": summary["synced_at"],
            "total": summary["operator_count"],
            "rarities": _parse_rarities_from_summary(summary["rarity_text"]),
            "six_stars": _parse_six_stars_from_summary(summary["six_star_text"]),
        }

    return view, box_map
