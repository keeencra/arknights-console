"""Query prts.maa.plus for MAA copilot jobs and match them against an account's box."""

from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from http.client import HTTPException
from typing import Any

PRTS_API = "https://prts.maa.plus"
LEVEL_TTL_SEC = 10 * 60
JOB_LIMIT = 30
RESULT_LIMIT = 8
MAX_MISSING = 6

_level_cache: dict[str, Any] = {"at": 0.0, "list": []}


def _default_fetch_json(url: str, timeout: float = 15.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "arknights-console/0.1",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status >= 400:
            raise OSError(f"HTTP {resp.status}")
        data = resp.read(4_194_305)
        if len(data) > 4_194_304:
            raise ValueError("PRTS 返回过大")
        return json.loads(data, object_pairs_hook=_unique_fields)


def load_levels(fetcher: Callable[[str], Any] = _default_fetch_json) -> list[dict[str, Any]]:
    now = time.monotonic()
    if (
        _level_cache.get("fetcher") is fetcher
        and now - _level_cache["at"] < LEVEL_TTL_SEC
        and _level_cache["list"]
    ):
        return _level_cache["list"]
    doc = fetcher(f"{PRTS_API}/arknights/level")
    levels = doc.get("data") if isinstance(doc, dict) else None
    if not isinstance(levels, list) or not levels:
        raise ValueError("无法读取 PRTS 关卡目录")
    _level_cache.update(at=now, list=levels, fetcher=fetcher)
    return levels


def resolve_stage(
    stage_input: str,
    fetcher: Callable[[str], Any] = _default_fetch_json,
) -> dict[str, str] | None:
    key = stage_input.strip()
    if not key:
        return None
    lower = key.lower()
    levels = load_levels(fetcher=fetcher)
    hits = {
        row["stage_id"]: row
        for row in levels
        if isinstance(row, dict)
        and isinstance(row.get("stage_id"), str)
        and re.fullmatch(r"[a-zA-Z0-9_-]{1,96}", row["stage_id"])
        and lower in (str(row.get("cat_three", "")).lower(), row["stage_id"].lower())
    }
    if len(hits) != 1:
        return None
    hit = next(iter(hits.values()))
    return {
        "code": str(hit.get("cat_three") or key),
        "name": str(hit.get("name") or ""),
        "stage_id": str(hit.get("stage_id") or key),
    }


def _integer(value: Any, lo: int, hi: int) -> int | None:
    return value if type(value) is int and lo <= value <= hi else None


def _read_skill_evidence(own: dict[str, Any], index: int) -> tuple[int | None, int | None]:
    rank = _integer(own.get("skill_level"), 1, 7)
    skills = own.get("skills")
    entry: Any = None
    if isinstance(skills, list) and 1 <= index <= len(skills):
        entry = skills[index - 1]
    elif isinstance(skills, dict):
        entry = skills.get(str(index), skills.get(index))
    if isinstance(entry, dict):
        if "level" in entry:
            rank = _integer(entry["level"], 1, 7)
        entry = entry.get("mastery", entry.get("specializeLevel"))
    return rank, _integer(entry, 0, 3)


def _module_level(own: dict[str, Any], required: str | None) -> int | None:
    levels = []
    mods = own.get("modules")
    rows = list(mods.items()) if isinstance(mods, dict) else []
    if isinstance(mods, list):
        rows.extend((None, m) for m in mods)
    if isinstance(own.get("module"), dict):
        rows.append((None, own["module"]))
    for key, item in rows:
        if isinstance(item, dict):
            if item.get("locked") or (
                required and required not in (item.get("id", key), item.get("name"))
            ):
                continue
            item = item.get("level", item.get("stage"))
        elif required and required != key:
            continue
        if _integer(item, 1, 3) is not None:
            levels.append(item)
    return max(levels, default=None)


def check_operator(
    required: dict[str, Any], box: dict[str, dict[str, Any]]
) -> tuple[str, str | None]:
    """Separate known shortfalls from missing or ambiguous evidence."""
    name = required.get("name")
    own = box.get(name) if isinstance(name, str) else None
    if not isinstance(own, dict):
        return "missing", "未拥有"
    req = required.get("requirements", {})
    if not isinstance(req, dict):
        return "unverified", "作业要求格式异常"
    aliases = {
        "potential": "potentiality",
        "skillLevel": "skill_level",
        "skillMastery": "skill_mastery",
        "skill_usage_mastery": "skill_mastery",
        "moduleLevel": "module_level",
    }
    limits = {
        "elite": 2,
        "level": 90,
        "potentiality": 6,
        "skill_level": 10,
        "skill_mastery": 3,
        "module_level": 3,
    }
    needs: dict[str, int] = {}
    for key, value in req.items():
        if key == "module":
            continue
        k = aliases.get(key, key)
        if k in needs or k not in limits or _integer(value, -1, limits[k]) is None:
            return "unverified", "作业要求不明确"
        needs[k] = max(0, value)
    for key, target, low, tag in (
        ("elite", "elite", 0, "精英"),
        ("level", "level", 1, "等级"),
        ("potentiality", "potential", 1, "潜能"),
    ):
        goal = max(low, needs.get(key, low))
        actual = _integer(own.get(target), low, limits[key])
        if actual is None:
            if key == "potentiality" and goal == 1:
                continue
            return "unverified", tag + "记录不完整"
        if actual < goal:
            return "missing", f"{tag} {actual} < {goal}"

    index = _integer(required.get("skill", 0), 0, 3)
    if index is None:
        return "unverified", "技能编号不明确"
    if index and (index > own["elite"] + 1 or index > own.get("_slots", 3)):
        return "missing", f"尚未解锁技能 {index}"
    level = needs.get("skill_level", 0)
    specialization = max(level - 7, needs.get("skill_mastery", 0))
    if specialization and not index:
        return "unverified", "作业未标明专精技能"
    if specialization and own["elite"] != 2:
        return "missing", "专精要求精英 2"
    if level or specialization:
        rank, mastery = _read_skill_evidence(own, index)
        if rank is None:
            return "unverified", "档案缺少技能等级"
        target_level = 7 if specialization else level
        if rank < target_level:
            return "missing", f"技能 {rank} < {target_level}"
        if specialization and mastery is None:
            return "unverified", f"缺少 {index} 技能专精记录"
        if specialization and mastery < specialization:
            return "missing", f"{index} 技能专 {mastery} < 专 {specialization}"

    module = req.get("module", -1)
    mod_level = needs.get("module_level", 0)
    if not isinstance(module, str) and _integer(module, -1, 0) is None:
        return "unverified", "需确认指定模组编号"
    mod_id = module if isinstance(module, str) else None
    if mod_id or mod_level:
        have = _module_level(own, mod_id)
        if have is None:
            return "unverified", "缺少对应模组记录"
        if have < mod_level:
            return "missing", f"模组等级 {have} < {mod_level}"
    return "ok", None


def _match_slots(choices: list[dict[str, tuple[str, str | None]]]) -> dict[int, str]:
    """Match one distinct operator per slot, using only proven choices first."""
    taken: dict[str, int] = {}

    def place(slot: int, seen: set[str], allow_unknown: bool) -> bool:
        order = sorted(choices[slot], key=lambda name: choices[slot][name][0] != "ok")
        for name in order:
            state = choices[slot][name][0]
            if name in seen or state == "missing" or (state != "ok" and not allow_unknown):
                continue
            seen.add(name)
            if name not in taken or place(taken[name], seen, allow_unknown):
                taken[name] = slot
                return True
        return False

    for allow_unknown in (False, True):
        for slot in sorted(range(len(choices)), key=lambda i: len(choices[i])):
            if slot not in taken.values():
                place(slot, set(), allow_unknown)
    return {slot: name for name, slot in taken.items()}


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("作业包含重复字段")
    return row


def _score(value: Any) -> float:
    return float(value) if type(value) in (int, float) and 0 <= value <= 1e12 else 0.0


def evaluate_job(job: dict[str, Any], box: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    raw = job.get("content")
    try:
        content = json.loads(raw, object_pairs_hook=_unique_fields) if isinstance(raw, str) else raw
    except (ValueError, RecursionError):
        return None
    if not isinstance(content, dict) or job.get("available") is False or content.get("is_raid"):
        return None
    if _integer(job.get("id"), 1, 2147483647) is None:
        return None
    opers, groups = content.get("opers", []), content.get("groups", [])
    if (
        not isinstance(opers, list)
        or not isinstance(groups, list)
        or not 1 <= len(opers) + len(groups) <= 12
    ):
        return None
    labels: list[str] = []
    choices: list[dict[str, tuple[str, str | None]]] = []
    for i, item in enumerate(opers + groups):
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("name"), str)
            or not item["name"].strip()
        ):
            return None
        members = [item] if i < len(opers) else item.get("opers")
        if not isinstance(members, list) or not 1 <= len(members) <= 128:
            return None
        slot: dict[str, tuple[str, str | None]] = {}
        for unit in members:
            if (
                not isinstance(unit, dict)
                or not isinstance(unit.get("name"), str)
                or not unit["name"].strip()
            ):
                return None
            if unit["name"] in slot:
                return None
            slot[unit["name"]] = check_operator(unit, box)
        labels.append(item["name"])
        choices.append(slot)
    selected = _match_slots(choices)
    used, missing, unverified = [], [], []
    for i, choices_for_slot in enumerate(choices):
        chosen = selected.get(i)
        label = labels[i] if i < len(opers) else "组[" + labels[i] + "]"
        if chosen:
            state, reason = choices_for_slot[chosen]
            if state == "ok":
                used.append(chosen)
            else:
                unverified.append(f"{label}（{chosen + ' · ' if i >= len(opers) else ''}{reason}）")
        elif any(s != "missing" for s, _ in choices_for_slot.values()):
            missing.append(f"{label}（可用干员已被其他位置占用）")
        elif i < len(opers):
            missing.append(f"{label}（{choices_for_slot[label][1]}）")
        else:
            missing.append(f"{label}（{' / '.join(list(choices_for_slot)[:4])} 均不可用）")
    doc = content.get("doc") if isinstance(content.get("doc"), dict) else {}
    title = doc.get("title") if isinstance(doc.get("title"), str) else ""
    job_id = str(job["id"])
    return {
        "id": job_id,
        "code": f"prts://{job_id}",
        "title": title[:160] or f"作业 {job_id}",
        "uploader": str(job.get("uploader") or "")[:80],
        "rating": _score(job.get("rating_level")),
        "like": int(_score(job.get("like"))),
        "views": int(_score(job.get("views"))),
        "missing": missing[:MAX_MISSING],
        "missing_count": len(missing),
        "unverified": unverified[:MAX_MISSING],
        "unverified_count": len(unverified),
        "used_count": len(used),
        "operator_count": len(choices),
        "team": used,
    }


def recommend_jobs(
    stage_input: str,
    box: dict[str, dict[str, Any]] | None,
    account_id: str,
    *,
    fetcher: Callable[[str], Any] = _default_fetch_json,
    inspect: Callable[[dict, dict, dict], None] | None = None,
) -> dict[str, Any]:
    cleaned = stage_input.strip()
    empty: dict[str, Any] = {
        "stage": None,
        "stage_input": cleaned,
        "account_id": account_id,
        "items": [],
        "total": 0,
        "feasible_count": 0,
        "error": None,
    }
    if not cleaned:
        return {**empty, "error": "请输入关卡代号（如 2-1）后再查询"}
    if not box:
        return {**empty, "error": "请先在「账号接入」导入本号的 MAA 干员档案"}

    try:
        stage = resolve_stage(cleaned, fetcher=fetcher)
    except (OSError, HTTPException, ValueError, RecursionError):
        return {**empty, "error": "暂时无法读取 PRTS 关卡目录，请稍后重试。"}
    if stage is None:
        return {**empty, "error": f"未能唯一核对普通关卡：{cleaned}"}

    try:
        query = urllib.parse.urlencode(
            {
                "page": "1",
                "limit": str(JOB_LIMIT),
                "levelKeyword": stage["stage_id"],
                "desc": "true",
                "orderBy": "hot",
            }
        )
        doc = fetcher(f"{PRTS_API}/copilot/query?{query}")
        data = doc.get("data") if isinstance(doc, dict) else None
        jobs = data.get("data") if isinstance(data, dict) else None
        if not isinstance(jobs, list) or len(jobs) > JOB_LIMIT:
            raise ValueError("PRTS 分页数据异常")
    except (OSError, HTTPException, RecursionError, ValueError):
        return {**empty, "stage": stage, "error": "无法取得 PRTS 作业列表，请检查网络后重试。"}

    evaluated = []
    seen = set()
    for row in jobs:
        if (
            not isinstance(row, dict)
            or _integer(row.get("id"), 1, 2147483647) is None
            or row["id"] in seen
        ):
            continue
        raw = row.get("content")
        try:
            content = (
                json.loads(raw, object_pairs_hook=_unique_fields) if isinstance(raw, str) else raw
            )
        except (ValueError, RecursionError):
            continue
        if not isinstance(content, dict) or content.get("stage_name", stage["code"]) not in (
            stage["stage_id"],
            stage["code"],
        ):
            continue
        item = evaluate_job({**row, "content": content}, box)
        if item is None:
            continue
        if inspect:
            inspect(item, stage, content)
        seen.add(row["id"])
        evaluated.append(item)
    if jobs and not evaluated:
        return {**empty, "stage": stage, "error": "作业列表缺少可核对的普通关卡编队，请稍后重试。"}
    feasible = sorted(
        (j for j in evaluated if j["missing_count"] == 0 and j["unverified_count"] == 0),
        key=lambda j: (-j["rating"], -j["like"], -j["views"]),
    )
    unverified_only = sorted(
        (j for j in evaluated if j["missing_count"] == 0 and j["unverified_count"] > 0),
        key=lambda j: (j["unverified_count"], -j["rating"], -j["like"]),
    )
    partial = sorted(
        (j for j in evaluated if j["missing_count"] > 0),
        key=lambda j: (j["missing_count"], -j["like"], -j["rating"]),
    )
    items = (feasible + unverified_only + partial)[:RESULT_LIMIT]
    return {
        "stage": stage,
        "stage_input": cleaned,
        "account_id": account_id,
        "items": items,
        "total": len(evaluated),
        "feasible_count": len(feasible),
        "error": None,
    }


def demo_recommend_jobs(stage_input: str, account_id: str) -> dict[str, Any]:
    """Offline fallback recommendations for Demo Mode."""
    code = stage_input.strip() or "2-1"
    return {
        "stage": {"code": code, "name": "示例关卡", "stage_id": f"demo_{code}"},
        "stage_input": code,
        "account_id": account_id,
        "items": [
            {
                "id": "99001",
                "code": "prts://99001",
                "title": f"{code} 挂机稳定少人队（Demo 示例）",
                "uploader": "DemoDoctor",
                "rating": 9.8,
                "like": 420,
                "views": 18200,
                "missing": [],
                "missing_count": 0,
                "unverified": [],
                "unverified_count": 0,
                "used_count": 4,
                "operator_count": 4,
            },
            {
                "id": "99002",
                "code": "prts://99002",
                "title": f"{code} 低配速刷作业（缺 1 干员可借助战）",
                "uploader": "Community",
                "rating": 9.2,
                "like": 195,
                "views": 8400,
                "missing": ["棘刺（未拥有）"],
                "missing_count": 1,
                "unverified": [],
                "unverified_count": 0,
                "used_count": 5,
                "operator_count": 6,
            },
        ],
        "total": 2,
        "feasible_count": 1,
        "error": None,
    }
