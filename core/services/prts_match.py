"""Match the local roster to ordinary public jobs. Export data only, never dispatch MAA."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime
from http.client import HTTPException
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from core.automation import module_jobs
from core.automation.copilot import _matches_stage, validate_job
from core.planners import prts
from core.services import skland
from core.services.accounts import read_account_snapshot
from core.services.overview import resolve_account_dir

_CODE = r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}"
_BAD_JOB = (
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    IndexError,
    OverflowError,
    RecursionError,
)


class ExportRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    stage: str = Field(pattern="^" + _CODE + "$")
    job_id: int = Field(ge=1, le=2147483647)
    revision: str = Field(pattern="^[0-9a-f]{64}$")


class Unavailable(Exception):
    """The query could not be completed. Never treat this as an empty result."""


@dataclass(frozen=True)
class Route:
    stage: str
    skill: int = 0


@dataclass
class Evidence:
    box: dict
    confirmed: set[str]
    synced_at: str | None
    skland_at: int | None
    count: int

    def recent(self, name: str) -> bool:
        now = time.time()
        if self.skland_at and 0 <= now - self.skland_at <= skland.FRESH and name in self.confirmed:
            return True
        if not self.synced_at:
            return False
        try:
            at = datetime.fromisoformat(self.synced_at)
            return bool(at.tzinfo and 0 <= now - at.timestamp() <= 86400)
        except (ValueError, OSError, OverflowError):
            return False


def evidence(account, data: Path) -> Evidence:
    view, roster = read_account_snapshot(account.id, resolve_account_dir(account, data), unique=True)
    snap = view["box"]
    if snap["source"] != "maa_export":
        return Evidence({}, set(), None, None, 0)
    confirmed: set[str] = set()
    info = skland.attach(account, data, roster, confirmed=confirmed) or {}
    checked = module_jobs.roster(
        [dict(op, name=name, id=op["char_id"]) for name, op in roster.items()]
    )
    return Evidence(checked, confirmed, snap.get("synced_at"), info.get("at"), info.get("count", 0))


def _choose(content, roster: Evidence):
    """Pick a single, reproducible set of qualified group members."""
    fixed, groups = content.get("opers", []), content.get("groups", [])
    slots = [[op] for op in fixed] + [group["opers"] for group in groups]
    names = [op["name"] for op in fixed] + [g["name"] for g in groups]
    if len(set(names)) != len(names) or not 1 <= len(slots) <= 12:
        raise ValueError("作业编队位置重复或超出上限。")
    options = []
    for slot in slots:
        options.append(
            {
                unit["name"]: ("ok", None)
                for unit in slot
                if module_jobs._usable(unit, roster.box, None, 0) and roster.recent(unit["name"])
            }
        )
    chosen = prts._match_slots(options)
    if len(chosen) != len(slots):
        raise ValueError("请刷新 MAA 档案或森空岛，核实技能、职业和编队。")
    team = [chosen[i] for i in range(len(slots))]
    restricted = [
        {**group, "opers": [u for u in group["opers"] if u["name"] == chosen[i]]}
        for i, group in enumerate(groups, len(fixed))
    ]
    return team, {**content, "groups": restricted}


def _review(account, stage, job_id, content, roster: Evidence):
    code = stage["code"]
    if not re.fullmatch(_CODE, code) or content.get("stage_name") not in (code, stage["stage_id"]):
        raise ValueError("关卡编号不一致。")
    if not account.maa_dir or not _matches_stage(stage["stage_id"], code, account.maa_dir):
        raise ValueError("请先配置 MAA，并核对本地地图资源。")
    difficulty = content.get("difficulty", 0)
    if content.get("is_raid") or not (
        difficulty == "normal" or type(difficulty) is int and difficulty in (0, 1, 3)
    ):
        raise ValueError("只支持普通作战。")
    team, restricted = _choose(content, roster)
    formation = {key: content.get(key) for key in ("stage_name", "opers", "groups", "difficulty")}
    facts = {
        name: {
            k: roster.box[name].get(k)
            for k in (
                "id",
                "elite",
                "level",
                "potential",
                "skill_level",
                "skills",
                "modules",
                "module",
            )
        }
        for name in team
    }
    revision = module_jobs.digest(
        [skland.scope(account), code, stage["stage_id"], job_id, formation, team, facts]
    )
    return team, restricted, revision


def recommend(account, data, stage_input, *, fetcher=None):
    roster = evidence(account, data)

    def inspect(item, stage, content):
        if item["missing_count"] or item["unverified_count"]:
            return
        try:
            team, _, revision = _review(account, stage, int(item["id"]), content, roster)
        except _BAD_JOB:
            item["unverified"] = ["需核对本号练度时效、职业、技能与 MAA 普通关卡资源"]
            item["unverified_count"] = 1
            return
        item["team"] = team
        item["revision"] = revision

    result = prts.recommend_jobs(
        stage_input,
        roster.box,
        account.id,
        fetcher=fetcher or module_jobs._fetch,
        inspect=inspect,
    )
    return {
        **result,
        "synced_at": roster.synced_at,
        "skland_at": roster.skland_at,
        "supplemented": roster.count,
    }


def export(account, data, request: ExportRequest, *, fetcher=None):
    fetch = fetcher or module_jobs._fetch
    try:
        stage = prts.resolve_stage(request.stage, fetcher=fetch)
        if not stage or stage["code"] != request.stage:
            raise ValueError("关卡目录已变动，请重新匹配。")
        detail = fetch(f"{prts.PRTS_API}/copilot/get/{request.job_id}")["data"]
    except (OSError, HTTPException, RecursionError, KeyError, TypeError, ValueError) as exc:
        raise Unavailable("暂时无法取得 PRTS 详情，请重新匹配。") from exc
    if (
        not isinstance(detail, dict)
        or type(detail.get("id")) is not int
        or detail["id"] != request.job_id
        or detail.get("available") is not True
    ):
        raise ValueError("作业已下架或编号不一致，请重新匹配。")
    row = module_jobs._public_row(detail, stage["stage_id"])
    if not row:
        raise ValueError("作业详情无效，请重新匹配。")
    roster = evidence(account, data)
    content = row["content"]
    try:
        validate_job(request.stage, module_jobs.encode(content), account.maa_dir)
        team, restricted, revision = _review(account, stage, request.job_id, content, roster)
        if request.revision != revision:
            raise ValueError("编队证据已变化。")
        job = module_jobs.compile_job(
            restricted, Route(request.stage), None, roster.box, 12, account.maa_dir
        )
        if team != [unit["name"] for unit in job["opers"]]:
            raise ValueError("实际编队与预览不同。")
    except _BAD_JOB as exc:
        raise ValueError(
            "账号练度或作业已变化，或战斗指令不受支持。请重新匹配并选用其他作业。"
        ) from exc
    return job
