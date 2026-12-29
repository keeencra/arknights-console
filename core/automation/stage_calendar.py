"""Opening estimates for CN supply and chip stages, using only the supplied clock."""

from datetime import datetime, timedelta

# Name, last legal stage number, ISO weekdays of the game day that starts at 04:00.
_WEEK = {
    "LS": ("战术演习", 6, (1, 2, 3, 4, 5, 6, 7)),
    "CE": ("货物运送", 6, (2, 4, 6, 7)),
    "CA": ("空中威胁", 5, (2, 3, 5, 7)),
    "AP": ("粉碎防御", 5, (1, 4, 6, 7)),
    "SK": ("资源保障", 5, (1, 3, 5, 6)),
    "PR-A": ("固若金汤", 2, (1, 4, 5, 7)),
    "PR-B": ("摧枯拉朽", 2, (1, 2, 5, 6)),
    "PR-C": ("势不可挡", 2, (3, 4, 6, 7)),
    "PR-D": ("身先士卒", 2, (2, 3, 6, 7)),
}
_STAGES = {
    f"{key}-{number}": key
    for key, (_, last, _) in _WEEK.items()
    for number in range(1, last + 1)
}


def family(stage) -> str | None:
    return _STAGES.get(stage) if isinstance(stage, str) else None


def status(p, stage, now: datetime, closed=(), windows=()) -> dict | None:
    """Observed closures last one game day. Naive times are Beijing wall times."""
    key = family(stage)
    if key is None:
        return None
    # The shared timezone module imports config, which can itself need family().
    from core.planners.monthly_card import BEIJING_TZ

    name, _, weekdays = _WEEK[key]
    local = now.astimezone(BEIJING_TZ) if now.tzinfo else now.replace(tzinfo=BEIJING_TZ)
    day = (local - timedelta(hours=4)).replace(hour=4, minute=0, second=0, microsecond=0)
    observed = key in closed
    override = False
    official = False
    window = None
    ranges = []
    if p.growth_open_from and p.growth_open_until:
        ranges.append((p.growth_open_from, p.growth_open_until, False))
    elif getattr(p, "growth_auto_open", False):
        scope = "chips" if key.startswith("PR-") else "supplies"
        ranges = [(r["start"], r["end"], True) for r in windows if r["scope"] in (scope, "both")]
    for first, last, automatic in ranges:
        start = datetime.fromisoformat(first).replace(tzinfo=BEIJING_TZ)
        end = datetime.fromisoformat(last).replace(tzinfo=BEIJING_TZ)
        if start <= local < end:
            override, official = not automatic, automatic
        # A closure also rules out a later opening announcement on this game day.
        candidate = max(start, day + timedelta(days=1)) if observed else start
        if local < candidate < end and (window is None or candidate < window):
            window = candidate

    opened = not observed and (override or official or day.isoweekday() in weekdays)
    next_at = None
    if not opened:
        natural = next(
            when for i in range(1, 8)
            if (when := day + timedelta(days=i)).isoweekday() in weekdays
        )
        next_at = min(natural, window) if window else natural
    return {
        "family": key, "name": name, "weekdays": list(weekdays), "open": opened,
        "next_at": next_at.isoformat() if next_at else None,
        "override": override, "observed_closed": observed,
        **({"official": True} if official and opened else {}),
    }


def summary(p, stages, now: datetime, closed=(), windows=()) -> list[dict]:
    """Group recognized candidates in their original order within each family."""
    groups = {}
    for stage in stages:
        key = family(stage)
        if key is None:
            continue
        if key not in groups:
            groups[key] = {**status(p, stage, now, closed, windows), "stages": []}
        if stage not in groups[key]["stages"]:
            groups[key]["stages"].append(stage)
    return list(groups.values())
