"""Query prts.maa.plus for MAA copilot jobs and match them against an account's box."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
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
        return json.loads(resp.read().decode("utf-8"))


def load_levels(fetcher: Callable[[str], Any] = _default_fetch_json) -> list[dict[str, Any]]:
    now = time.monotonic()
    if now - _level_cache["at"] < LEVEL_TTL_SEC and _level_cache["list"]:
        return _level_cache["list"]
    doc = fetcher(f"{PRTS_API}/arknights/level")
    data = doc.get("data") if isinstance(doc, dict) else []
    levels = data if isinstance(data, list) else []
    _level_cache["at"] = now
    _level_cache["list"] = levels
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
    hit = next(
        (s for s in levels if isinstance(s, dict) and str(s.get("cat_three", "")).lower() == lower),
        None,
    ) or next(
        (s for s in levels if isinstance(s, dict) and str(s.get("stage_id", "")).lower() == lower),
        None,
    )
    if not hit:
        return None
    return {
        "code": str(hit.get("cat_three") or key),
        "name": str(hit.get("name") or ""),
        "stage_id": str(hit.get("stage_id") or key),
    }


def _read_skill_evidence(own: dict[str, Any], skill_index: int) -> tuple[int | None, int | None]:
    raw_lv = own.get("skill_level")
    skill_level: int | None = int(raw_lv) if isinstance(raw_lv, (int, float)) else None
    mastery: int | None = None
    skills = own.get("skills")
    entry: Any = None
    if isinstance(skills, list) and 1 <= skill_index <= len(skills):
        entry = skills[skill_index - 1]
    elif isinstance(skills, dict):
        entry = skills.get(str(skill_index))
        if entry is None:
            entry = skills.get(skill_index)

    if isinstance(entry, (int, float)):
        mastery = int(entry)
    elif isinstance(entry, dict):
        if isinstance(entry.get("level"), (int, float)):
            skill_level = int(entry["level"])
        for key in ("mastery", "specializeLevel"):
            if isinstance(entry.get(key), (int, float)):
                mastery = int(entry[key])
                break
    return skill_level, mastery


def _read_module_evidence(own: dict[str, Any], mod_id: str | None) -> dict[str, Any] | None:
    mods = own.get("modules")
    if isinstance(mods, list):
        hit = (
            next((m for m in mods if isinstance(m, dict) and (m.get("id") == mod_id or m.get("name") == mod_id)), None)
            if mod_id
            else (mods[0] if mods else None)
        )
        if isinstance(hit, dict):
            return {
                "id": hit.get("id") or hit.get("name"),
                "level": int(hit.get("level") or hit.get("stage") or 0),
            }
    elif isinstance(mods, dict) and mods:
        hit = mods.get(mod_id) if mod_id else next(iter(mods.values()))
        if isinstance(hit, (int, float)):
            return {"id": mod_id, "level": int(hit)}
        if isinstance(hit, dict):
            return {
                "id": hit.get("id") or mod_id,
                "level": int(hit.get("level") or hit.get("stage") or 0),
            }
    single = own.get("module")
    if isinstance(single, dict):
        return {"id": single.get("id"), "level": int(single.get("level") or 0)}
    return None


def check_operator(required: dict[str, Any], box: dict[str, dict[str, Any]]) -> tuple[str, str | None]:
    """Return ('ok' | 'missing' | 'unverified', reason)."""
    name = required.get("name")
    own = box.get(str(name)) if isinstance(name, str) else None
    if own is None:
        return "missing", "未拥有"

    req = required.get("requirements") if isinstance(required.get("requirements"), dict) else {}
    elite = int(req.get("elite") or 0)
    level = int(req.get("level") or 1)
    potential = int(req.get("potentiality") or 1)
    if int(own.get("elite") or 0) < elite:
        return "missing", f"E{own.get('elite', 0)} < E{elite}"
    if int(own.get("level") or 0) < level:
        return "missing", f"L{own.get('level', 0)} < L{level}"
    if int(own.get("potential") or 0) < potential:
        return "missing", f"P{own.get('potential', 0)} < P{potential}"

    skill_idx = int(required.get("skill") or 1)
    req_skill_lv = int(req.get("skill_level") or req.get("skillLevel") or 0)
    req_mastery = int(
        req.get("skill_mastery") or req.get("skillMastery") or req.get("skill_usage_mastery") or 0
    )
    if req_skill_lv > 0 or req_mastery > 0:
        skill_lv, mastery = _read_skill_evidence(own, skill_idx)
        if req_skill_lv > 0:
            if skill_lv is None:
                return "unverified", f"需技能{req_skill_lv}级（盒子无技能数据）"
            if skill_lv < req_skill_lv:
                return "missing", f"技能{skill_lv} < {req_skill_lv}"
        if req_mastery > 0:
            if mastery is None:
                return "unverified", f"需{skill_idx}技能专{req_mastery}（盒子无专精数据）"
            if mastery < req_mastery:
                return "missing", f"{skill_idx}技能专{mastery} < 专{req_mastery}"

    req_mod = req.get("module")
    req_mod_lv = int(req.get("module_level") or req.get("moduleLevel") or 0)
    if req_mod or req_mod_lv > 0:
        mod_ev = _read_module_evidence(own, req_mod if isinstance(req_mod, str) else None)
        if not mod_ev:
            lv_txt = f"Lv{req_mod_lv}" if req_mod_lv else ""
            return "unverified", f"需模组{req_mod or ''}{lv_txt}（盒子无模组数据）"
        if req_mod_lv > 0 and mod_ev["level"] < req_mod_lv:
            return "missing", f"模组Lv{mod_ev['level']} < Lv{req_mod_lv}"

    return "ok", None


def evaluate_job(job: dict[str, Any], box: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    raw_content = job.get("content")
    try:
        content = json.loads(raw_content) if isinstance(raw_content, str) else raw_content
    except ValueError:
        return None
    if not isinstance(content, dict):
        return None

    missing: list[str] = []
    unverified: list[str] = []
    used: list[str] = []

    opers = content.get("opers")
    if isinstance(opers, list):
        for oper in opers:
            if not isinstance(oper, dict) or not isinstance(oper.get("name"), str):
                continue
            state, reason = check_operator(oper, box)
            if state == "ok":
                used.append(oper["name"])
            elif state == "unverified":
                unverified.append(f"{oper['name']}（{reason}）")
            else:
                missing.append(f"{oper['name']}（{reason}）")

    groups = content.get("groups")
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, dict):
                continue
            members = [
                op for op in (group.get("opers") or [])
                if isinstance(op, dict) and isinstance(op.get("name"), str)
            ]
            if not members:
                continue
            checks = [(op, check_operator(op, box)) for op in members]
            usable = next((op for op, (st, _) in checks if st == "ok"), None)
            if usable:
                used.append(usable["name"])
            else:
                maybe = next(((op, reason) for op, (st, reason) in checks if st == "unverified"), None)
                gname = str(group.get("name") or "?")
                if maybe:
                    unverified.append(f"组[{gname}]（{maybe[0]['name']}：{maybe[1]}）")
                else:
                    names = " / ".join(op["name"] for op in members[:4])
                    suffix = " 等" if len(members) > 4 else ""
                    missing.append(f"组[{gname}]（{names}{suffix} 均不可用）")

    doc = content.get("doc") if isinstance(content.get("doc"), dict) else {}
    title = doc.get("title") if isinstance(doc.get("title"), str) and doc.get("title") else None
    job_id = str(job.get("id") or "")
    return {
        "id": job_id,
        "code": f"prts://{job_id}" if job_id else "",
        "title": title or f"作业 {job_id}",
        "uploader": str(job.get("uploader") or ""),
        "rating": float(job.get("rating_level") or 0),
        "like": int(job.get("like") or 0),
        "views": int(job.get("views") or 0),
        "missing": missing[:MAX_MISSING],
        "missing_count": len(missing),
        "unverified": unverified[:MAX_MISSING],
        "unverified_count": len(unverified),
        "used_count": len(used),
        "operator_count": len(used) + len(missing) + len(unverified),
    }


def recommend_jobs(
    stage_input: str,
    box: dict[str, dict[str, Any]] | None,
    account_id: str,
    *,
    fetcher: Callable[[str], Any] = _default_fetch_json,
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
        return {**empty, "error": "请输入关卡代号（如 1-7、EX-8）后再查询"}
    if box is None:
        return {**empty, "error": "该账号没有干员盒子数据，无法比对作业"}

    try:
        stage = resolve_stage(cleaned, fetcher=fetcher)
    except (OSError, urllib.error.URLError, ValueError) as exc:
        return {**empty, "error": f"无法读取关卡列表：{exc}"}
    if stage is None:
        return {**empty, "error": f"未找到关卡：{cleaned}"}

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
        data = doc.get("data", {}) if isinstance(doc, dict) else {}
        jobs = data.get("data", []) if isinstance(data, dict) else []
    except (OSError, urllib.error.URLError, ValueError) as exc:
        return {**empty, "stage": stage, "error": f"无法读取作业列表：{exc}"}

    evaluated = [
        ev for job in jobs if isinstance(job, dict) and (ev := evaluate_job(job, box)) is not None
    ]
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
    code = stage_input.strip() or "1-7"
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
