"""Parse complete, local statements in the CN operator's plain-text event notices."""

import re
import unicodedata
from datetime import date, datetime, timedelta

_TRIM = str.maketrans("", "", "\"'“”‘’「」『』【】〖〗[]\ufeff\u200b")
_NUMBER = r"(?:[一二三四五六七八九十百]{1,4}|[0-9]{1,2})"
_SECTION = re.compile(rf"^(?:{_NUMBER}(?:、|\.(?![0-9]))|\({_NUMBER}\))")
_LABEL = r"(?:活动(?:开放)?时间|关卡开放时间|开放时间|时间)"
_NOTE = r"(?:活动说明|活动内容|开放说明|说明)"
_FIELDS = re.compile(rf"((?:(?:原计划|调整后)?{_LABEL}|{_NOTE}):)")
_STAMP = r"(?:([0-9]{4})年)?([0-9]{1,2})月([0-9]{1,2})日([0-9]{1,2}):([0-9]{2})"
_RANGE = re.compile(
    rf"(?:(原计划|调整后)?{_LABEL}:)?(?:北京时间)?{_STAMP}"
    rf"(?:[-~—–−至到]|——){_STAMP}(?:\(北京时间\))?[。.]?"
)
_CLOCK = re.compile(r"[0-9]{1,2}:[0-9]{2}")
_TOPIC = re.compile(r"资源收集|物资筹备|芯片搜索")
_JOIN = r"(?:以及|和|与|及|、|,)?"
_SUBJECT = rf"(?:物资筹备{_JOIN}芯片搜索|芯片搜索{_JOIN}物资筹备|物资筹备|芯片搜索|资源收集)"
_OPEN = re.compile(
    rf"(?:资源收集(?:内|中)的?)?(?P<subject>{_SUBJECT})(?:内|中)?的?"
    r"(?P<all>所有关卡|全部关卡|全关卡|关卡)?(?:将|均|都|将会|将进行|将于活动期间)?"
    r"(?:限时)?(?P<mode>全天开放|全部开放|全开放|全开|开放)(?:\(Part\.[0-9]+\))?[。.,!]?",
    re.IGNORECASE,
)
_RESTRICTED = re.compile(
    r"取消|暂停|终止|延期|另行|例外|除外|不含|不包[含括]|不参与|不开放|部分|轮换|轮流|仅限|暂不|不再"
)


def _sections(text):
    # A numbered heading is a hard boundary, even when the following event uses
    # the same start date. Do not search a neighbouring section for missing fields.
    rows = []
    normalized = unicodedata.normalize("NFKC", text).translate(_TRIM)
    for line in normalized.splitlines():
        line = "".join(line.split()).lstrip("◆●")
        if not line:
            continue
        if heading := _SECTION.match(line):
            if rows:
                yield rows
            rows = []
            line = line[heading.end():]
        for row in _FIELDS.sub(r"\n\1", line).splitlines():
            if not row:
                continue
            if rows and rows[-1].endswith(":"):
                rows[-1] += row
            else:
                rows.append(row)
    if rows:
        yield rows


def _opening(row):
    """Return scope and whether all stages are explicitly included."""
    row = re.sub(rf"^{_NOTE}:", "", row)
    row = re.sub(r"^(?:在)?活动(?:开启)?(?:期间|时间)内?,?", "", row)
    # Event titles often start with the anniversary name, followed by a comma.
    prefix, comma, tail = row.partition(",")
    if comma and not _TOPIC.search(prefix) and prefix.endswith(("庆典", "纪念", "迎新")):
        row = tail
    match = _OPEN.fullmatch(row.removeprefix("仅"))
    if not match:
        return None
    scope = {"物资筹备": "supplies", "芯片搜索": "chips"}.get(match["subject"], "both")
    full = match["all"] in ("所有关卡", "全部关卡", "全关卡") or match["mode"] in (
        "全部开放", "全开放", "全开",
    )
    if row.startswith("仅") and scope == "both":
        return None
    return scope, full


def _times(match, published):
    first, last = match.groups()[1:6], match.groups()[6:]
    sy, ey = first[0], last[0]
    begin = tuple(map(int, first[1:]))
    finish = tuple(map(int, last[1:]))
    # Missing years stay tied to publication, never the machine's current year.
    for year in ([int(sy)] if sy else range(published.year - 1, published.year + 2)):
        try:
            start = datetime(year, *begin)
            if not -31 <= (start.date() - published).days <= 62:
                continue
            end = datetime(int(ey) if ey else year + (finish[:2] < begin[:2]), *finish)
            if end <= start:
                continue
            if end.minute == 59:
                end += timedelta(minutes=1)
            if end - start <= timedelta(days=31):
                return start.isoformat(timespec="minutes"), end.isoformat(timespec="minutes")
        except (ValueError, OverflowError):
            continue
    return None


def _section(rows, published):
    body = "\n".join(rows)
    if not _TOPIC.search(body) or _RESTRICTED.search(body):
        return None
    ranges = [(i, _RANGE.fullmatch(row)) for i, row in enumerate(rows) if _CLOCK.search(row)]
    if not ranges or not all(m for _, m in ranges):
        return None
    first, last = ranges[0][0], ranges[-1][0]
    kinds = [m[1] for _, m in ranges]
    # Explicit correction notices replace the superseded range. Two ordinary
    # ranges in one section have no unambiguous pairing.
    if kinds not in ([None], ["调整后"], ["原计划", "调整后"]) or last - first != len(ranges) - 1:
        return None
    title = _opening(rows[first - 1]) if first else None
    detail = _opening(rows[last + 1]) if last + 1 < len(rows) else None
    if first and not title:
        return None
    if any(_TOPIC.search(row) for i, row in enumerate(rows) if i not in (first - 1, last + 1)):
        return None
    if last + 1 < len(rows) and not detail and (
        _TOPIC.search(rows[last + 1]) or re.match(rf"{_NOTE}:", rows[last + 1])
    ):
        return None
    if title and detail and title[0] != detail[0] and title != ("both", False):
        return None
    claim = detail or title
    if not claim or not claim[1]:
        return None
    times = _times(ranges[-1][1], published)
    if times:
        return {"start": times[0], "end": times[1], "scope": claim[0]}
    return None


def parse_windows(text: str, published: date) -> list[dict]:
    """Extract unambiguous all-stage openings as half-open Beijing wall-time ranges."""
    if not isinstance(text, str) or type(published) is not date:
        return []
    windows = []
    for rows in _sections(text):
        window = _section(rows, published)
        if window and window not in windows:
            windows.append(window)
    return windows
