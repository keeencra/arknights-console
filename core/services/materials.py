"""Read only the local MAA activity feed. Never infer a zero from a missing item."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.config import AccountConfig, ServerRegion
from core.planners.monthly_card import BEIJING_TZ, game_date
from core.services.items import item_of


def resource(path: Path, limit: int = 16_000_000) -> Any:
    try:
        if path.is_file() and path.stat().st_size <= limit:
            return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        pass
    return None


def records(value: Any):
    if isinstance(value, list):
        yield from (item for item in value if isinstance(item, dict))


def _timestamp(raw: Any, *, utc: bool = False) -> datetime | None:
    try:
        if type(raw) in (int, float):
            return datetime.fromtimestamp(raw, tz=UTC)
        if isinstance(raw, str) and len(raw.strip()) >= 16:
            dt = datetime.fromisoformat(raw.strip().replace("/", "-"))
            if not dt.tzinfo and utc:
                dt = dt.replace(tzinfo=UTC)
            return dt.astimezone(BEIJING_TZ)
    except (OSError, ValueError, OverflowError):
        pass
    return None


def active_presets(account: AccountConfig, now: datetime) -> list[dict]:
    if not account.maa_dir or account.server not in (ServerRegion.OFFICIAL, ServerRegion.BILIBILI):
        return []
    feed = resource(Path(account.maa_dir) / "cache/gui/StageActivityV2.json")
    if not isinstance(feed, dict):
        return []
    region = feed.get("Bilibili") if account.server == ServerRegion.BILIBILI else None
    if not region:
        region = feed.get("Official")
    entries = region.get("sideStoryStage") if isinstance(region, dict) else None
    active = []
    for key, entry in entries.items() if isinstance(entries, dict) else ():
        info = entry.get("Activity") if isinstance(entry, dict) else None
        if not isinstance(info, dict):
            continue
        name = info.get("StageName")
        start = _timestamp(info.get("UtcStartTime"), utc=True)
        end = _timestamp(info.get("UtcExpireTime"), utc=True)
        if isinstance(name, str) and name.strip() and start and end and start <= now < end:
            active.append(
                {
                    "key": key,
                    "name": name.strip(),
                    "start": start,
                    "end": end,
                    "stages": entry.get("Stages"),
                }
            )
    return sorted(active, key=lambda item: item["end"])


def material_plan(
    account: AccountConfig, active: list[dict], event: str, snapshot: dict, now: datetime
) -> dict:
    matches = [a for a in active if a["name"] == event.strip()]
    if len(matches) != 1 or not account.maa_dir:
        return {"issue": "未找到唯一同名的进行中活动预设。请核对活动名称和 MAA 缓存。", "rows": []}
    chosen = matches[0]
    stage_map = {}
    for entry in records(chosen["stages"]):
        value, drop = str(entry.get("Value")), str(entry.get("Drop"))
        if not re.fullmatch(r"[A-Za-z]+-\d+", value) or not re.fullmatch(r"[0-9]{1,16}", drop):
            continue
        if value in stage_map:
            return {"issue": "活动预设中有重复关卡，已暂停推荐。", "rows": []}
        stage_map[value] = drop
    if not stage_map:
        return {"issue": "活动预设缺少材料关卡。", "rows": []}
    root = Path(account.maa_dir) / "resource"
    prices: dict[str, set[int]] = {code: set() for code in stage_map}
    for stage in records(resource(root / "stages.json", 32_000_000)):
        code, cost = stage.get("code"), stage.get("apCost")
        if not isinstance(code, str) or code not in prices or type(cost) is not int or cost <= 0:
            continue
        if any(
            d.get("dropType") == "NORMAL_DROP" and str(d.get("itemId")) == stage_map[code]
            for d in records(stage.get("dropInfos"))
        ):
            prices[code].add(cost)
    names = resource(root / "item_index.json")
    synced = _timestamp(snapshot["depot"].get("synced_at"))
    issue = ""
    if (
        not synced
        or synced > now
        or synced < chosen["start"]
        or game_date(synced) != game_date(now)
    ):
        issue = "需要本游戏日、活动开始后的仓库同步记录。"
    rows = []
    for stage, drop in stage_map.items():
        meta = names.get(drop) if isinstance(names, dict) else None
        label = meta.get("name") if isinstance(meta, dict) else None
        number = snapshot["depot_counts"].get(drop)
        stock = number if type(number) is int else None
        rows.append(
            {
                "stage": stage,
                "id": drop,
                "name": label if isinstance(label, str) and label else item_of(drop).name,
                "stock": stock,
                "cost": next(iter(prices[stage])) if len(prices[stage]) == 1 else None,
            }
        )
    if not issue and any(r["stock"] is None for r in rows):
        issue = "有材料缺少库存读数，无法比较缺口。"
    return {
        "name": chosen["name"],
        "start": chosen["start"].isoformat(),
        "end": chosen["end"].isoformat(),
        "issue": issue,
        "rows": rows,
        "synced_at": synced.isoformat() if synced else None,
    }
