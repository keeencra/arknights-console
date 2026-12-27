"""Read and change Amiya's profession. A locked tile is never an action button."""

import re

from core.automation.ledger import game_label
from core.automation.operator_daily import BODY, FULL, SUBMIT, UnitPage, _home, _tap, details
from core.automation.session import ActionBlocked
from core.automation.shop_screen import require
from core.planners.training import catalog

LABELS = {"CASTER": "术师", "WARRIOR": "近卫", "MEDIC": "医疗"}
_BRANCH = {"CASTER": "中坚术师", "WARRIOR": "术战者", "MEDIC": "咒愈师"}
_ENTRY = {"升变", "职业升变", "切换职业", "职业切换"}
_CONFIRM = {"确认升变", "确认切换职业", "确认切换", "确定升变", "确定切换"}
_PICKER = {"选择职业", "选择升变职业", "选择目标职业", "职业选择"}
_FREE = {"免费", "本次免费", "免费升变", "无消耗", "无需消耗", "不消耗任何材料"}
_AVAILABLE = {"已解锁", "可升变", "可切换"}
_LOCKED = {"未解锁", "尚未解锁", "已锁定", "锁定"}
_GATES = {"WARRIOR": "JT8-2", "MEDIC": "14-22"}
_DENY = (
    "训练中",
    "训练剩余",
    "专精中",
    "专精剩余",
    "训练室",
    "正在训练",
    "正在专精",
    "无法升变",
    "不可升变",
    "未解锁",
    "锁定",
    "不可解锁",
    "无法解锁",
    "待解锁",
    "尚未开放",
    "未开放",
    "解锁条件",
    "解锁职业",
    "无法切换",
    "不可切换",
    "付费",
    "收费",
    "价格",
    "售价",
    "龙门币",
    "消耗",
    "花费",
    "费用",
    "扣除",
    "道具",
    "充值",
    "理智",
    "批量",
    "一键",
    "多次",
    "连续",
    "失败",
)


class LockedForm(ActionBlocked):
    """Only issued after confirming a role-specific lock and returning to the same UID."""

    def __init__(self, before, desired):
        self.before = before
        self.desired = desired
        super().__init__(f"阿米娅的{LABELS[desired]}职业尚未解锁。")


def _safe(page, *, confirming=False, detail=False, markers=()):
    page.safe(_CONFIRM if confirming else ())
    # Ignore an explicit zero-charge label only when it occupies the whole OCR line.
    body = "".join(t for t, _, _ in page.words if t not in _FREE and t not in markers)
    require(
        not any(w in body for w in _DENY)
        and (detail or not re.search(r"[×*X][0-9]|[0-9]+次|[0-9]+/[0-9]+", body))
        and not (confirming and any(t.isdigit() for t, _, _ in page.words))
        and all("确定" not in t or (confirming and t in _CONFIRM) for t, _, _ in page.words),
        "升变涉及费用、训练、未解锁职业或其他操作，已暂停。",
    )


def _names(role):
    label, branch = LABELS[role], _BRANCH[role]
    return {label, branch, f"{label}-{branch}", f"{label}·{branch}"}


def _current(page, *, detail=False):
    found = set()
    for text, _, _ in page.words:
        match = re.fullmatch(r"(?:当前职业|当前形态|职业):?(.+)|(.+)\(当前\)", text)
        if not detail and not match:
            continue
        name = (match[1] or match[2]) if match else text
        roles = {role for role in LABELS if name in _names(role)}
        if text.startswith(("当前职业", "当前形态", "职业:")):
            require(roles, "阿米娅当前职业无法识别。")
        found.update(roles)
    require(len(found) == 1, "阿米娅当前职业不明确。")
    return found.pop()


def _panel(page, before, *, confirming=False, markers=()):
    _safe(page, confirming=confirming, markers=markers)
    page.label({"阿米娅"}, FULL)
    others = {
        game_label(spec["name"])
        for spec in catalog()["operators"].values()
        if spec["name"] != "阿米娅"
    }
    require(
        not any(t in others for t, _, _ in page.words) and _current(page) == before,
        "升变页面的干员或当前职业发生改变。",
    )


def _tile_names(role, badges):
    return {
        text
        for name in _names(role)
        for mark in badges
        for text in (f"{name}({mark})", f"{name}{mark}", f"{name}:{mark}")
    }


def _target(page, before, desired):
    """Resolve a single tile, allowing a different profession to remain locked."""
    page.label(_PICKER, FULL)
    tiles, markers = {}, set()
    for role in LABELS:
        opened = _tile_names(role, _AVAILABLE)
        locked = _tile_names(role, _LOCKED)
        names = _names(role) | opened | locked
        hits = [(t, x, y) for t, x, y in page.words if t in names]
        require(len(hits) <= 1, "职业标签重复，无法核对升变条件。")
        if not hits:
            continue
        text, x, y = hits[0]
        status = False if text in locked else True if text in opened else None
        if status is False:
            markers.add(text)
        tiles[role] = (text, x, y, status)
    # Separate badges must belong to exactly one tile. Neither a header hit nor
    # a lock on the remaining third profession may trigger a mission.
    for badge, a, b in page.words:
        if badge not in _AVAILABLE | _LOCKED:
            continue
        near = [
            role for role, (_, x, y, _) in tiles.items() if -70 <= a - x < 150 and -15 <= b - y < 75
        ]
        require(len(near) == 1, "职业解锁标记归属不明。")
        text, x, y, status = tiles[near[0]]
        require(status is None, "职业解锁标记重复。")
        tiles[near[0]] = (text, x, y, badge in _AVAILABLE)
        markers.add(badge)
    require(before not in tiles or tiles[before][3] is not False, "当前职业与锁定标记冲突。")
    require(desired in tiles and tiles[desired][3] is not None, "未核实目标职业的解锁状态。")
    text, _, _, opened = tiles[desired]
    if not opened and desired in _GATES:
        markers.update(_conditions(page, desired))
    _panel(page, before, markers=markers)
    return page.label({text}, BODY), opened


def _confirmation(page, before, desired):
    _panel(page, before, confirming=True)
    targets = [
        re.sub(r"^(?:目标职业|目标形态|升变为|切换至):?", "", t)
        for t, _, _ in page.words
        if t.startswith(("目标职业", "目标形态", "升变为", "切换至"))
    ]
    require(
        len(targets) == 1 and targets[0] in _names(desired),
        "待确认的升变目标不符。",
    )
    # A named control confirms a single unlocked profession. Never accept a generic OK.
    page.label(_CONFIRM, FULL)
    return page.label(_CONFIRM, SUBMIT)


def _inspect(s, state, job, desired):
    require(
        job.get("operator") == "char_002_amiya"
        and job.get("name") == "阿米娅"
        and job.get("elite") == 2
        and isinstance(desired, str)
        and desired in LABELS,
        "升变仅限当前已核实的精二阿米娅。",
    )
    unit = {**job, "skill": None, "slot": 0, "rank": 0}
    home = UnitPage(s.home(), state["templates"])
    home.safe()
    detail = details(s, home, unit)
    return unit, detail, _current(detail, detail=True)


def _conditions(page, desired):
    code = _GATES[desired]
    if desired == "MEDIC":
        code = r"(?:14-21(?:和|、|与|及|及通关))?" + code
    label = LABELS[desired]
    pattern = re.compile(
        rf"(?:(?:{label}(?:职业|形态)?)?解锁条件:?(?:通关|完成)(?:主线|主题曲)?{code}"
        rf"|(?:通关|完成)(?:主线|主题曲)?{code}后?(?:解锁|开启)(?:{label}(?:职业|形态)?|升变))"
    )
    return [text for text, _, _ in page.words if pattern.fullmatch(text)]


def _gate(detail, desired):
    """The entry may be absent before the first unlock. Its absence alone proves nothing."""
    lines = _conditions(detail, desired)
    require(len(lines) == 1, "未核实阿米娅目标职业的解锁关卡。")
    locked = _tile_names(desired, _LOCKED)
    opened = _tile_names(desired, _AVAILABLE)
    require(
        not any(text in opened or "已解锁" in text for text, _, _ in detail.words),
        "阿米娅职业解锁条件和当前状态冲突。",
    )
    _safe(detail, detail=True, markers=locked | set(lines))


def _picker(s, detail, before, desired):
    _safe(detail, detail=True)
    detail.label(_ENTRY, FULL)
    picker = _tap(s, detail, detail.label(_ENTRY, BODY))
    point, opened = _target(picker, before, desired)
    return picker, point, opened


def verify_unlock(s, state, job, before, desired):
    """Read back a battle's unlock while its receipt may still be pending."""
    require(
        isinstance(before, str)
        and before in LABELS
        and isinstance(desired, str)
        and desired in _GATES
        and desired != before,
        "阿米娅升变前后职业不符。",
    )
    _, detail, current = _inspect(s, state, job, desired)
    require(current in (before, desired), "阿米娅职业已另行变更，无法核实解锁结果。")
    if current == desired:
        # Some clears may select the newly unlocked profession immediately.
        _safe(detail, detail=True)
        _home(s, detail)
    else:
        picker, _, opened = _picker(s, detail, current, desired)
        require(opened, "未能确认阿米娅目标职业已解锁。")
        _home(s, _tap(s, picker, picker.return_point()))
    return current


def perform(s, state, job, desired, submit, *, expected=None, allow_locked=False):
    """Submit once. A True result includes both readback and a second UID check.

    An exception after submit leaves the caller's ledger claim pending. No opposite
    switch is attempted here. Restoration must use the verified previous profession.
    """
    require(
        not s.pending and (expected is None or (isinstance(expected, str) and expected in LABELS)),
        "升变前请先核实上一项操作和原职业。",
    )
    unit, detail, before = _inspect(s, state, job, desired)
    if before == desired:
        _home(s, detail)
        return False
    require(expected is None or expected == before, "阿米娅职业已另行变更，停止恢复。")
    probe = allow_locked is True and expected is None and desired in _GATES
    if probe and not any(t in _ENTRY for t, _, _ in detail.words):
        _gate(detail, desired)
        _home(s, detail)
        raise LockedForm(before, desired)
    picker, point, opened = _picker(s, detail, before, desired)
    if not opened:
        require(probe, "阿米娅目标职业尚未解锁。")
        _home(s, _tap(s, picker, picker.return_point()))
        raise LockedForm(before, desired)
    bill = _tap(s, picker, point, bill=True)
    button = _confirmation(bill, before, desired)
    submit(before, desired)
    require(s.pending, "未登记升变操作，拒绝提交。")
    result = _tap(s, bill, button)
    _safe(result, detail=True)
    result.unit(unit)
    require(
        "信赖" in result.text
        and "潜能" in result.text
        and _current(result, detail=True) == desired,
        "未能在阿米娅干员详情核实升变结果。",
    )
    _home(s, result)
    return True
