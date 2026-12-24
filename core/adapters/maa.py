"""Read MAA configuration (gui.new.json) and run logs (debug/gui.log)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MAX_CONFIG_BYTES = 8 * 1024 * 1024
TAIL_BYTES = 256 * 1024
MAX_TAIL_LINES = 8
LINE_CAP = 180

RESULT_MARKERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("success", re.compile(r"任务已全部完成")),
    ("error", re.compile(r"任务已结束，以下任务出现错误")),
    ("stopped", re.compile(r"任务已停止|任务已中止|已手动停止|用户停止")),
)
START_PATTERN = re.compile(r"开始任务:\s*(.+?)\s*$")
TIME_PREFIX = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:\.\d+)?\]")
DURATION_PATTERN = re.compile(r"\(用时\s*([^)]*)\)")
COMPLETED_CHAIN_PATTERN = re.compile(r"Completed Task Chain:\s*([^,]+)")
NOISE_PATTERN = re.compile(r"\[(ConfigFactory|HttpResponseLoggingExtension|Bootstrapper)\]")

TASK_ALIAS: dict[str, str] = {
    "开始唤醒": "登录游戏",
    "自动公招": "公开招募",
    "剿灭": "剿灭作战",
    "更新数据": "同步仓库/干员数据",
    "库存保持": "刷材料（库存保持）",
    "剩余理智": "清剩余理智",
    "干员培养": "干员培养",
    "基建换班": "基建换班",
    "信用收支": "信用商店",
    "领取奖励": "领取每日/每周奖励",
    "自动肉鸽": "集成战略",
    "保全派驻": "保全派驻作业",
    "结束后脚本": "归档账号数据",
}


def _mastery_of(value: Any) -> list[int]:
    items = value if isinstance(value, list) else []
    return [int(items[i]) if i < len(items) and items[i] else 0 for i in range(3)]


def _first_fight_stage(queue: list[Any]) -> str | None:
    stages: list[str] = []
    for task in queue:
        if not isinstance(task, dict):
            continue
        if task.get("TaskType") != "Fight" or task.get("IsEnable") is False:
            continue
        plan = task.get("StagePlan")
        if isinstance(plan, list):
            for stage in plan:
                if isinstance(stage, str) and stage:
                    stages.append(stage)
    for stage in stages:
        if stage != "Annihilation":
            return stage
    return stages[0] if stages else None


def read_maa_config(
    maa_dir: str | Path | None,
    *,
    preferred_profile: str | None = None,
    ignored_profiles: set[str] | None = None,
) -> dict[str, Any]:
    """Read one MAA installation's gui.new.json for OperProgress plans and default fight stage."""
    view: dict[str, Any] = {
        "present": False,
        "path": None,
        "current": None,
        "default_stage": None,
        "profiles": [],
        "error": None,
    }
    if not maa_dir:
        view["error"] = "未配置 MAA 目录"
        return view

    cfg_path = Path(maa_dir) / "config" / "gui.new.json"
    view["path"] = str(cfg_path)
    if not cfg_path.exists():
        view["error"] = "配置文件不存在"
        return view

    try:
        if cfg_path.stat().st_size > MAX_CONFIG_BYTES:
            raise ValueError("配置文件过大")
        doc = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        view["error"] = str(exc)
        return view

    view["present"] = True
    current = doc.get("Current") if isinstance(doc, dict) else None
    view["current"] = current if isinstance(current, str) else None
    configurations = doc.get("Configurations") if isinstance(doc, dict) else None
    if not isinstance(configurations, dict):
        view["error"] = "缺少 Configurations"
        return view

    ignored = ignored_profiles or set()
    stages_by_profile: dict[str, str | None] = {}
    profiles: list[dict[str, Any]] = []

    for name, cfg in configurations.items():
        if name in ignored or not isinstance(cfg, dict):
            continue
        queue = cfg.get("TaskQueue")
        if not isinstance(queue, list):
            queue = []
        plans: list[dict[str, Any]] = []
        for task in queue:
            if not isinstance(task, dict):
                continue
            if task.get("TaskType") != "OperProgress" or task.get("IsEnable") is False:
                continue
            entries = task.get("Plans")
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                op_name = entry.get("Name")
                if not isinstance(op_name, str) or not op_name:
                    continue
                plans.append(
                    {
                        "name": op_name,
                        "role": entry.get("Role") if isinstance(entry.get("Role"), str) else "",
                        "elite": int(entry.get("Elite") or 0),
                        "skill_level": int(entry.get("SkillLevel") or 0),
                        "mastery": _mastery_of(entry.get("SkillMastery")),
                    }
                )
        stages_by_profile[name] = _first_fight_stage(queue)
        profiles.append(
            {
                "name": name,
                "current": name == view["current"],
                "plans": plans,
            }
        )

    view["profiles"] = profiles
    target_profile = preferred_profile or view["current"]
    view["default_stage"] = stages_by_profile.get(target_profile) if target_profile else None
    return view


def _read_tail(file_path: Path) -> str:
    size = file_path.stat().st_size
    start = max(0, size - TAIL_BYTES)
    with file_path.open("rb") as fh:
        fh.seek(start)
        raw = fh.read(min(size, TAIL_BYTES))
    text = raw.decode("utf-8", errors="replace")
    if start == 0:
        return text
    idx = text.find("\n")
    return text if idx < 0 else text[idx + 1 :]


def _split_line(line: str) -> tuple[str | None, str]:
    m = TIME_PREFIX.match(line)
    if m:
        return m.group(1), line[m.end() :].strip()
    return None, line.strip()


def _base_task_name(raw: str) -> str:
    cleaned = re.sub(r"^\(|\)$", "", raw)
    cleaned = re.sub(r"\s*[(（].*$", "", cleaned)
    cleaned = re.sub(r"\s*#\d+$", "", cleaned)
    return cleaned.strip()


def _build_run_summary(lines: list[str], anchor: int, running: bool) -> dict[str, Any]:
    items: list[dict[str, str]] = []
    notes: list[str] = []
    if anchor < 0:
        return {"items": items, "notes": notes}

    begin = 0
    for i in range(anchor - 1, -1, -1):
        if any(pat.search(lines[i]) for _, pat in RESULT_MARKERS):
            begin = i + 1
            break

    end = len(lines) if running else min(len(lines), anchor + 60)
    order: list[str] = []
    state: dict[str, str] = {}
    rank = {"skipped": 0, "running": 1, "done": 2, "error": 3}

    def touch(raw_name: str, value: str) -> None:
        name = _base_task_name(raw_name)
        if name == "结束后脚本" and not order:
            return
        if name not in state:
            order.append(name)
            state[name] = value
            return
        prev = state[name]
        if prev == "error":
            return
        if value == "running" and prev != "skipped":
            return
        if rank[value] >= rank[prev] or prev == "running":
            state[name] = value

    sanity_note: str | None = None
    closed_note: str | None = None
    for i in range(begin, end):
        _, body = _split_line(lines[i])
        if m := re.search(r"开始任务:\s*(.+?)\s*$", body):
            touch(m.group(1), "running")
        elif m := re.search(r"完成任务:\s*(.+?)\s*$", body):
            touch(m.group(1), "done")
        elif m := re.search(r"任务出错:\s*(.+?)\s*$", body):
            touch(m.group(1), "error")
        elif m := re.search(r"(?:理智作战:\s*)?(\S+?)\s*任务跳过", body):
            touch(m.group(1), "skipped")
        elif m := re.search(r"理智将在\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2})", body):
            sanity_note = f"理智预计 {m.group(1)[5:]} 回满"
        elif re.search(r"Post actions:.*退出\s*模拟器", body):
            closed_note = "跑完后已自动关闭模拟器和 MAA"

    if closed_note:
        notes.append(closed_note)
    if sanity_note:
        notes.append(sanity_note)

    for name in order:
        label = TASK_ALIAS.get(name, name)
        st = state[name]
        if st == "done":
            items.append({"tone": "ok", "text": f"✔ {label}"})
        elif st == "error":
            items.append({"tone": "err", "text": f"✘ {label}：出错，未完成"})
        elif st == "skipped":
            items.append({"tone": "skip", "text": f"– {label}（按设置跳过）"})
        else:
            items.append({"tone": "run", "text": f"… {label}：进行中"})

    return {"items": items, "notes": notes}


def _pretty_duration(text: str | None) -> str | None:
    if not text:
        return None
    m = re.search(r"(\d+)h\s*(\d+)m\s*(\d+)s", text)
    if not m:
        return text
    hh, mm = int(m.group(1)), int(m.group(2))
    return f"{hh} 小时 {mm} 分钟" if hh > 0 else f"{max(1, mm)} 分钟"


def read_maa_log(maa_dir: str | Path | None) -> dict[str, Any]:
    """Read the most recent run result from <maa_dir>/debug/gui.log."""
    view: dict[str, Any] = {
        "ok": False,
        "path": None,
        "updated_at": None,
        "result": None,
        "summary": {"items": [], "notes": []},
        "tail": [],
        "error": None,
    }
    if not maa_dir:
        view["error"] = "未配置 MAA 目录"
        return view

    log_path = Path(maa_dir) / "debug" / "gui.log"
    view["path"] = str(log_path)
    if not log_path.exists():
        view["error"] = "日志文件不存在"
        return view

    try:
        info = log_path.stat()
        lines = [ln for ln in _read_tail(log_path).splitlines() if ln.strip()]
    except OSError as exc:
        view["error"] = str(exc)
        return view

    view["ok"] = True
    view["updated_at"] = datetime.fromtimestamp(info.st_mtime, tz=UTC).isoformat()
    view["tail"] = [
        _split_line(ln)[1][:LINE_CAP]
        for ln in lines
        if not NOISE_PATTERN.search(_split_line(ln)[1])
    ][-MAX_TAIL_LINES:]
    if not lines:
        return view

    result_idx = -1
    kind: str | None = None
    for idx in range(len(lines) - 1, -1, -1):
        for marker_kind, pat in RESULT_MARKERS:
            if pat.search(lines[idx]):
                result_idx = idx
                kind = marker_kind
                break
        if result_idx >= 0:
            break

    start_idx = -1
    for idx in range(len(lines) - 1, -1, -1):
        _, body = _split_line(lines[idx])
        m = START_PATTERN.search(body)
        if m and "结束后脚本" not in m.group(1):
            start_idx = idx
            break

    running = start_idx > result_idx
    anchor_idx = start_idx if running else result_idx
    anchor_time, anchor_body = _split_line(lines[anchor_idx]) if anchor_idx >= 0 else (None, "")
    last_task_match = START_PATTERN.search(anchor_body)

    duration: str | None = None
    error_tasks: list[str] = []
    if kind == "error" and result_idx >= 0:
        for idx in range(result_idx + 1, min(len(lines), result_idx + 8)):
            t, b = _split_line(lines[idx])
            if m := DURATION_PATTERN.search(b):
                duration = m.group(1).strip()
                break
            if t is None and b:
                error_tasks.append(b[:60])
    elif not running and result_idx >= 0:
        for idx in range(result_idx + 1, min(len(lines), result_idx + 6)):
            _, b = _split_line(lines[idx])
            if m := DURATION_PATTERN.search(b):
                duration = m.group(1).strip()
                break

    last_chain: str | None = None
    for idx in range(len(lines) - 1, -1, -1):
        _, b = _split_line(lines[idx])
        if m := COMPLETED_CHAIN_PATTERN.search(b):
            last_chain = m.group(1).strip()
            break

    view["summary"] = _build_run_summary(lines, anchor_idx, running)
    view["result"] = {
        "kind": "running" if running else (kind or "unknown"),
        "time": anchor_time,
        "duration": None if running else _pretty_duration(duration),
        "last_task": last_task_match.group(1) if last_task_match else None,
        "error_tasks": error_tasks,
        "last_chain": last_chain,
        "line": anchor_body[:LINE_CAP],
    }
    return view
