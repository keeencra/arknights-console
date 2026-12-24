"""Read local UI observations separately from irreversible action receipts."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.automation.ledger import game_label, identity
from core.config import AccountConfig
from core.planners.monthly_card import game_date
from core.services.periods import weekly_ratio

STAGE = re.compile(r"(?<![A-Z0-9-])([A-Z0-9]{1,10}-(?:EX-|S-)?[0-9]{1,3})(?![A-Z0-9#-])")
MISSION = re.compile(r"(?:通关|(?:以)?(?:三星|3星)(?:评价)?完成|完成关卡)")
DONE = re.compile(r"(?<!\d)1/1(?!\d)|已完成|已领取|COMPLETED")
TODO = re.compile(r"(?<!\d)0/1(?!\d)|未完成")


def _ratio(lines: list[str], cap: int) -> int | None:
    values = {
        int(n) for line in lines for n in re.findall(rf"(?<!\d)(\d{{1,4}})/{cap}(?!\d)", line)
    }
    if len(values) == 1 and max(values) <= cap:
        return values.pop()
    return None


def _missions(lines: list[str]) -> dict[str, str]:
    status = {}
    for i, line in enumerate(lines):
        codes = STAGE.findall(line)
        if (
            not MISSION.search(line)
            or len(codes) != 1
            or re.search(r"累计|教程|教学|\d+次|不含", line)
        ):
            continue
        key = codes[0] + ("#f#" if "突袭" in line else "")
        body = line
        for part in lines[i + 1 : i + 3]:
            if MISSION.search(part) or STAGE.search(part) or "累计" in part:
                break
            if part == "突袭模式":
                key = codes[0] + "#f#"
            elif DONE.fullmatch(part) or TODO.fullmatch(part):
                body += " " + part
            else:
                break
        done, todo = bool(DONE.search(body)), bool(TODO.search(body))
        value = "unknown" if done == todo else ("done" if done else "open")
        status[key] = value if status.get(key, value) == value else "unknown"
    return status


def recognize(raw: list[dict], *, detail: str | None = None) -> dict[str, Any]:
    """Extract only explicit counters and labels, never infer a reward from missing OCR."""
    lines = []
    for row in raw:
        if not isinstance(row.get("text"), str) or not row["text"].strip():
            continue
        label = unicodedata.normalize("NFKC", row["text"])
        # Protect an inline 0/1 or 1/1 from being appended to the stage number.
        label = re.sub(r"(?<=\d)\s+(?=[01]\s*/\s*1(?!\d))", "·", label)
        # Windows Chinese OCR occasionally separates 刻 into its two components.
        lines.append(game_label(label).replace("蚀亥刂章", "蚀刻章"))
    text = "\n".join(lines)
    result: dict[str, Any] = {}
    if any(label in text for label in ("活动任务", "任务列表", "任务进度", "活动使命")) and (
        entries := _missions(lines)
    ):
        result["missions"] = entries
    if "蚀刻章" in text or "奖章套组" in text:
        totals = {int(n) for n in re.findall(r"共计(\d{1,3})枚", text)}
        obtained = {int(n) for n in re.findall(r"已获得(\d{1,3})枚", text)}
        for count, total in re.findall(
            r"(?:蚀刻章(?:套组)?|套组进度|已获得)[:：]?(\d{1,3})/(\d{1,3})(?!\d)", text
        ):
            totals.add(int(total))
            obtained.add(int(count))
        if len(totals) == len(obtained) == 1 and 0 <= min(obtained) <= min(totals) and min(totals):
            result["medals"] = {"obtained": min(obtained), "total": min(totals)}
    if "剿灭" in text and (pair := weekly_ratio(text)) is not None:
        amount, cap = pair
        result["annihilation"] = amount if cap == 1800 else {"amount": amount, "limit": cap}
    if "保全派驻" in text or "全权委托" in text:
        strip, device = _ratio(lines, 60), _ratio(lines, 24)
        if strip is not None and device is not None:
            result["sss"] = {"strip": strip, "device": device}
    if "开始行动" in text and "突袭条件" not in text:
        codes = set(STAGE.findall(text))
        code = detail or (next(iter(codes)) if len(codes) == 1 else None)
        if code and codes == {code}:
            claimed = any(t in text for t in ("首次掉落已领取", "首通奖励已领取"))
            unclaimed = any(
                s in ("首次掉落", "三星首次掉落", "3星首次掉落", "首通奖励未领取") for s in lines
            )
            if claimed and unclaimed:
                value = "unknown"
            elif claimed:
                value = "claimed"
            elif unclaimed:
                value = "unclaimed"
            else:
                value = "cleared" if "已通关" in lines else "unknown"
            result["first"] = {code: value}
    return result


def _path(account: AccountConfig, folder: Path) -> Path:
    key = json.dumps([account.id, identity(account), game_label(account.autopilot.event_name)])
    return folder / "state" / "progress" / (hashlib.sha256(key.encode()).hexdigest() + ".json")


def read_progress(account: AccountConfig, folder: Path, now: datetime | None = None) -> dict:
    if not account.autopilot.expected_uid:
        return {}
    path = _path(account, folder)
    if not path.is_file():
        return {}
    now = now or datetime.now(UTC)
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        visible = {}
        for name, row in rows.items():
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("source"), str)
                or not isinstance(row.get("value"), (int, str, dict))
            ):
                raise TypeError("无效进度记录")
            at = datetime.fromisoformat(row["at"])
            if at.tzinfo and at <= now and game_date(at) == game_date(now):
                visible[name] = row
        return visible
    except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
        raise ValueError("进度文件损坏，请核实本地记录。") from exc


def record_progress(account: AccountConfig, folder: Path, observations: dict, source: str) -> None:
    """Only called inside exclusive_run, after verifying the home UID and destination page."""
    if not observations or not account.autopilot.expected_uid:
        return
    now = datetime.now(UTC)
    rows = read_progress(account, folder, now)
    for kind, values in observations.items():
        if kind in ("missions", "first"):
            if kind == "missions":
                rows = {key: v for key, v in rows.items() if not key.startswith("missions/")}
            pairs = [(kind + "/" + stage, value) for stage, value in values.items()]
        else:
            pairs = [(kind, values)]
        for name, value in pairs:
            rows[name] = {"at": now.isoformat(), "value": value, "source": source}
    path = _path(account, folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(rows, stream, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
