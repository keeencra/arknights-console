"""Local calendar boundaries and timestamped MAA observations, independent of game actions."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.adapters.maa import _read_tail
from core.planners.monthly_card import BEIJING_TZ

HEADER = re.compile(
    r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:\.\d+)?\](?:\[[^]]+\])*\s*(?:<\d+>\s*)?"
)
WEEKLY = re.compile(r"(?<![\d/])([0-9]{1,4})/(1[2-7][05]0|1800)(?![\d/])")
RATIO = re.compile(r"剿灭(?:模式)?\s*[:：]?\s*(\d{1,4})\s*/\s*(1[2-7][05]0|1800)")
LIMIT = re.compile(r"(?:合成玉已达上限|已达合成玉上限|剿灭(?:合成玉)?(?:已满|达到上限))[。！!]?")
CAP = re.compile(
    r"asst::StageDropsTaskPlugin::recognize_drops Annihilation weekly limit"
    r"(?:\s*:\s*1800\s*/\s*1800| reached(?:, stop task)?)"
)


def weekly_ratio(text: str, *, entire=False) -> tuple[int, int] | None:
    """A single unambiguous counter, including accounts with a lower weekly cap."""
    if entire and not WEEKLY.fullmatch(text):
        return None
    values = {(int(n), int(cap)) for n, cap in WEEKLY.findall(text)}
    if len(values) == 1:
        n, cap = values.pop()
        if n <= cap:
            return n, cap
    return None


def windows(now: datetime) -> dict[str, tuple[datetime, datetime]]:
    local = now.astimezone(BEIJING_TZ)
    day = (local - timedelta(hours=4)).replace(hour=4, minute=0, second=0, microsecond=0)
    monday = day - timedelta(days=day.weekday())
    start = day.replace(day=16)
    if day < start:
        start = (start - timedelta(days=24)).replace(day=16)
    return {
        "annihilation": (monday, monday + timedelta(days=7)),
        "sss": (start, (start + timedelta(days=24)).replace(day=16)),
    }


def log_header(line: str) -> tuple[datetime | None, str]:
    match = HEADER.match(line)
    if match:
        try:
            return datetime.fromisoformat(match[1]).astimezone(), line[match.end() :].strip()
        except (ValueError, OSError, OverflowError):
            pass
    return None, ""


def callback(text: str, kind: str) -> dict[str, Any]:
    prefix = f"Assistant::append_callback | {kind} "
    if text.startswith(prefix):
        try:
            data = json.loads(text[len(prefix) :])
            if isinstance(data, dict) and isinstance(data.get("details"), dict):
                return data
        except (ValueError, RecursionError):
            pass
    return {}


def _observations(text: str, start: datetime, now: datetime, core: bool):
    block = None
    for line in text.splitlines():
        if len(line) > 8192:
            block = None
            continue
        if line.startswith("["):
            block = None
            at, msg = log_header(line)
            if not at or not start <= at <= now:
                continue
            if core:
                if CAP.fullmatch(msg):
                    yield at, 1800, 1800
                event = callback(msg, "SubTaskExtraInfo")
                if event.get("class") == "asst::StageDropsTaskPlugin":
                    pair = event["details"].get("annihilation_weekly_process")
                    if (
                        isinstance(pair, list)
                        and len(pair) == 2
                        and type(pair[1]) is int
                        and pair[1] in range(1200, 1801, 50)
                        and type(pair[0]) is int
                        and 0 <= pair[0] <= pair[1]
                    ):
                        yield at, pair[0], pair[1]
                continue
            if re.fullmatch(r"[^{}\[\]]{0,64}掉落统计\s*[:：]", msg):
                block = at
            elif LIMIT.fullmatch(msg):
                yield at, 1800, 1800
        elif block:
            at, msg = block, line.strip()
            if re.fullmatch(r"[^:：\[\]]{1,48}\s*[:：]\s*\d+(?:\s*\(\+\d+\))?", msg):
                continue
            block = None
        else:
            continue
        if (match := RATIO.fullmatch(msg)) and int(match[1]) <= int(match[2]):
            yield at, int(match[1]), int(match[2])


def detect_weekly_from_maa_logs(
    maa_dir: str | Path | None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """A task-chain completion alone proves neither cap nor SSS reward totals."""
    if not maa_dir:
        return {}
    now = now or datetime.now(UTC)
    start = windows(now)["annihilation"][0]
    hits = []
    for name in ("gui.log", "asst.log"):
        try:
            text = _read_tail(Path(maa_dir) / "debug" / name)
        except OSError:
            continue
        for at, amount, cap in _observations(text, start, now, name == "asst.log"):
            hits.append((at, amount, name, cap))
    if not hits:
        return {}
    at, amount, name, cap = max(hits)
    return {"annihilation_orundum": amount, "annihilation_limit": cap, "observed_at": at, "source": name}
