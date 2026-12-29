"""Recent observed drops for known material shortfalls in a single account."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

from core.config import AccountConfig
from core.services.field_log import field_log


def _history(log: dict, totals: list[dict], source: str) -> dict:
    wanted = {
        row["name"]: row["id"]
        for row in totals
        if type(row.get("gap")) is int and row["gap"] > 0
    }
    unmatched = log["unmatched"]
    battles = log["battles"]
    if type(unmatched) is not int or unmatched < 0 or not isinstance(battles, list):
        raise ValueError("Invalid battle summary")

    # Stage usage includes every paired settlement, even when the item did not drop.
    runs, sanity = Counter(), Counter()
    counts = defaultdict(Counter)
    latest = {}
    for battle in battles:
        try:
            stage, at, drops = battle["stage"], battle["at"], battle["drops"]
            stamp = datetime.fromisoformat(at).astimezone(UTC)
            if (
                not re.fullmatch(r"[^\s:/\\]{1,40}", stage)
                or not all(type(battle[k]) is int and battle[k] > 0 for k in ("runs", "sanity"))
                or not isinstance(drops, dict)
                or not all(type(n) is int and n >= 0 for n in drops.values())
            ):
                raise ValueError("Invalid battle")
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            unmatched += 1
            continue
        runs[stage] += battle["runs"]
        sanity[stage] += battle["sanity"]
        for name, count in drops.items():
            if count > 0 and name in wanted:
                item = wanted[name]
                counts[item][stage] += count
                key = item, stage
                if key not in latest or stamp > latest[key][0]:
                    latest[key] = (stamp, at)

    items = {}
    for item, stages in counts.items():
        recent = sorted(stages, key=lambda s: latest[item, s][0], reverse=True)
        items[item] = [
            {
                "stage": stage,
                "count": stages[stage],
                "runs": runs[stage],
                "sanity": sanity[stage],
                "last_at": latest[item, stage][1],
            }
            for stage in recent[:3]
        ]
    return {
        "source": source,
        "updated_at": log["updated_at"],
        "unmatched": unmatched,
        "items": items,
    }


def summary(
    account: AccountConfig | None, totals: list[dict], accounts: tuple[AccountConfig, ...] = ()
) -> dict:
    """Optional evidence only. A missing or damaged log must not block the budget."""
    empty = {"source": "missing", "updated_at": None, "unmatched": 0, "items": {}}
    if not any(row.get("gap") for row in totals):
        return empty
    try:
        if account is None:
            root = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parents[2])
            path = root / "demo-data" / "briefing.demo.json"
            log = json.loads(path.read_text(encoding="utf-8"))["log"]
        else:
            # Older hand-edited profiles may share a log, even across archived roles.
            if account.maa_dir:
                folder = str(Path(account.maa_dir).expanduser().resolve()).casefold()
                for other in accounts:
                    if (
                        other.id != account.id
                        and other.maa_dir
                        and str(Path(other.maa_dir).expanduser().resolve()).casefold() == folder
                    ):
                        return {**empty, "source": "shared"}
            log = field_log(account.maa_dir, datetime.now(UTC))
            if log["updated_at"] is None:
                return empty
        datetime.fromisoformat(log["updated_at"])
        return _history(log, totals, "demo" if account is None else "maa_log")
    except FileNotFoundError:
        return empty
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RuntimeError):
        return {**empty, "source": "error"}
