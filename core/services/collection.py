"""Local reference catalog and independent, manually recorded player milestones."""

from __future__ import annotations

import hashlib
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from core.config import AccountConfig
from core.services.local_files import save_model
from core.services.materials import records, resource

_lock = threading.Lock()
Kind = Literal["主线", "活动与支线", "悖论模拟", "其他关卡", "蚀刻章", "集成战略", "生息演算"]


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    key: str = Field(default="", pattern=r"^(?:[0-9a-f]{24})?$")
    kind: Kind | None = None
    name: str = Field(default="", max_length=80)
    status: Literal["完成", "追踪", "清除"]


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Kind
    name: str = Field(min_length=1, max_length=160)
    group: str = Field(max_length=100)
    detail: str = Field(max_length=240)
    source: str
    status: Literal["完成", "追踪", ""] = ""
    at: datetime | None = None


class Book(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account: str
    server: str
    items: dict[str, Item] = Field(default_factory=dict)


def _text(value: object, limit: int = 80) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _key(kind: str, code: str) -> str:
    return hashlib.sha256(f"{kind}\n{code}".encode()).hexdigest()[:24]


def _stages(entries: dict, data: Path, root: Path | None):
    levels = resource(data / "catalog/levels.json")
    if root and not _mapping(levels).get("data"):
        levels = resource(root / "levels.json")
    for source, rows in (
        ("levels.json", _mapping(levels).get("data")),
        ("stages.json", resource(root / "stages.json", 32_000_000) if root else None),
    ):
        for row in records(rows):
            sid = _text(row.get("stage_id") or row.get("stageId"), 128)
            code = _text(row.get("cat_three") or row.get("code"), 40)
            if not sid or not code or sid.startswith(("rogue_", "sandbox_")):
                continue
            if sid.startswith(("main_", "sub_", "hard_", "tough_", "story_", "easy_")):
                kind = "主线"
            elif sid.startswith(("act", "retro_", "side_")):
                kind = "活动与支线"
            elif sid.startswith(("mem_", "paradox_")):
                kind = "悖论模拟"
            else:
                kind = "其他关卡"
            key = _key("stage", sid)
            if key in entries:
                continue
            chapter = _text(row.get("cat_two") or row.get("zoneId")) or sid.split("_")[0]
            suffix = " · 突袭" if sid.endswith("#f#") else ""
            name = _text(row.get("name"))
            entries[key] = Item(
                kind=kind,
                name=code + suffix,
                group=chapter,
                source=source,
                detail=f"{name}  {sid}".strip(),
            )


def _medals(entries: dict, data: Path, root: Path | None):
    doc = resource(data / "catalog/medal_table.json")
    if root and not doc:
        doc = resource(root / "medal_table.json")
    for medal in records(_mapping(doc).get("medalList")):
        code, name = _text(medal.get("medalId")), _text(medal.get("medalName"))
        if code and name:
            entries[_key("medal", code)] = Item(
                kind="蚀刻章",
                group=_text(medal.get("medalType")) or "蚀刻章",
                name=name,
                detail=_text(medal.get("getMethod"), 240),
                source="medal_table.json",
            )


def _themes(entries: dict, root: Path):
    folder = root / "roguelike"
    if folder.is_dir():
        for path in sorted(folder.iterdir()):
            code = path.name
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", code) or not path.is_dir():
                continue
            task = _mapping(resource(root / f"tasks/Roguelike/{code}.json"))
            titles = _mapping(task.get(code + "@Roguelike@SelectTheme")).get("text")
            group = (_text(titles[0]) if isinstance(titles, list) and titles else "") or code
            shop = _mapping(resource(path / "shopping.json"))
            if shop.get("theme", code) == code:
                for item in records(shop.get("priority")):
                    if name := _text(item.get("name")):
                        entries[_key(f"relic/{code}", name)] = Item(
                            kind="集成战略",
                            group=group,
                            name=name,
                            source="shopping.json",
                            detail=_text(item.get("effect"), 240) or "采购模板",
                        )
            for filename in sorted((path / "autopilot").glob("*.json")):
                if name := _text(filename.stem):
                    entries[_key(f"map/{code}", name)] = Item(
                        kind="集成战略",
                        group=group,
                        name=name,
                        detail="地图作业模板",
                        source="autopilot",
                    )
    for filename in sorted((root / "tasks/RA").glob("Reclamation*.json")):
        for node, task in _mapping(resource(filename)).items():
            doc = _text(_mapping(task).get("doc"), 160)
            if match := re.match(r"(RA-\d+)\s+入口", doc):
                entries[_key(filename.stem, match[1])] = Item(
                    kind="生息演算",
                    name=match[1],
                    group=_text(filename.stem),
                    detail=doc,
                    source="tasks/RA",
                )
            elif doc and filename.stem == "Reclamation2" and node == "Reclamation2":
                entries[_key("ra", filename.stem)] = Item(
                    kind="生息演算",
                    name=doc,
                    group=filename.stem,
                    detail="主题任务模板",
                    source="tasks/RA",
                )


def _queue(account: AccountConfig) -> list[dict]:
    if not account.maa_dir:
        return []
    cfg = _mapping(resource(Path(account.maa_dir) / "config/gui.new.json"))
    profile = account.maa_profile or _text(cfg.get("Current"))
    queue = _mapping(_mapping(cfg.get("Configurations")).get(profile)).get("TaskQueue")
    result = []
    for task in records(queue):
        kind = task.get("TaskType")
        if kind not in ("Roguelike", "Reclamation", "ReclamationAlgorithm", "RA"):
            continue
        result.append(
            {
                "kind": "集成战略" if kind == "Roguelike" else "生息演算",
                "enabled": task.get("IsEnable") if type(task.get("IsEnable")) is bool else None,
                "theme": _text(task.get("Theme")),
                "squad": _text(task.get("Squad")),
                "starts": [
                    n for op in records(task.get("StartingOpers")) if (n := _text(op.get("Name")))
                ][:8],
            }
        )
    return result


def collection(account: AccountConfig, data: Path, change: Change | None = None) -> dict:
    root = Path(account.maa_dir) / "resource" if account.maa_dir else None
    entries: dict[str, Item] = {}
    _stages(entries, data, root)
    _medals(entries, data, root)
    if root:
        _themes(entries, root)
    available = set(entries)
    path = data / "state" / f"collection-{account.server.value}-{account.id}.json"
    with _lock:
        book = Book(account=account.id, server=account.server.value)
        if path.exists():
            book = Book.model_validate_json(path.read_bytes())
            if book.account != account.id or book.server != account.server.value:
                raise ValueError("Account mismatch")
        for key, item in book.items.items():
            if key in entries:
                entries[key].at = item.at
                entries[key].status = item.status
            else:
                entries[key] = item
        if change:
            if change.revision != hashlib.sha256(book.model_dump_json().encode()).hexdigest():
                raise ValueError("Stale revision")
            key = change.key
            if not key and change.name.strip() and change.kind and change.status != "清除":
                key = _key("custom/" + change.kind, change.name.strip())
                if key in entries:
                    raise ValueError("Duplicate")
                entries[key] = Item(
                    kind=change.kind,
                    name=change.name.strip(),
                    group="自建",
                    detail="玩家添加",
                    source="手动",
                )
            if key not in entries:
                raise ValueError("Unknown entry")
            if change.status == "清除":
                book.items.pop(key, None)
                if key not in available:
                    del entries[key]
                else:
                    entries[key].status = ""
                    entries[key].at = None
            else:
                entries[key].status = change.status
                entries[key].at = datetime.now(UTC)
                book.items[key] = entries[key]
            save_model(path, book)
        return {
            "account_id": account.id,
            "revision": hashlib.sha256(book.model_dump_json().encode()).hexdigest(),
            "items": [
                {
                    "key": key,
                    **v.model_dump(mode="json"),
                    "historical": key not in available and v.source != "手动",
                }
                for key, v in entries.items()
            ],
            "queue": _queue(account),
            "generated_at": datetime.now(UTC).isoformat(),
        }
