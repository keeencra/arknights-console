"""Bind a Nine-Colored Deer meter to one labeled recipe bill."""

import re

from core.automation.shop_screen import require
from core.services import workshop_data

_METER = re.compile(r"(因果|业报):?((?:0|[1-9][0-9]?)/(?:40|80))?")
_PROGRESS = re.compile(r"(0|[1-9][0-9]?)/(40|80)")


def split(words):
    """Separate named gauges from ingredient ratios, without swallowing an unlabeled ratio."""
    readings, consumed = {}, set()
    for index, (text, x, y) in enumerate(words):
        label = _METER.fullmatch(text)
        if not label:
            continue
        name, value = label.groups()
        if not value:
            found = [(i, t) for i, (t, a, b) in enumerate(words)
                     if 0 < a - x <= 175 and abs(b - y) <= 16 and _PROGRESS.fullmatch(t)]
            require(len(found) == 1 and found[0][0] not in consumed, "加工站因果或业报读数不唯一。")
            pos, value = found[0]
            consumed.add(pos)
        number, limit = map(int, value.split("/"))
        require(name not in readings and limit == (40 if name == "因果" else 80) and number < limit,
                "加工站因果或业报读数重复或超出范围。")
        readings[name] = number
        consumed.add(index)
    return readings, [row for index, row in enumerate(words) if index not in consumed]


def matches(worker, rule, *, preview=False):
    meter = worker.get("meter")
    if "meter" not in worker:
        return not preview
    if not isinstance(meter, dict) or worker["name"] != "九色鹿":
        return False
    if preview and "before" in meter:
        meter = {**meter, "before": 0}
    if not workshop_data.valid_meter(meter) or meter["gain"] != rule["mood"] or meter["gain"] != worker["use"]:
        return False
    guaranteed = meter["before"] + meter["gain"] >= meter["limit"]
    return preview or worker["rate"] == (100 if guaranteed else rule["rate"])


def reconciled(worker, dropped, evidence):
    if "meter" not in worker:
        return "meter_after" not in evidence
    return workshop_data.valid_transition(worker["meter"], dropped, evidence.get("meter_after"))
