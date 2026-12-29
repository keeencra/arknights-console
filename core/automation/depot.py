"""Observe only explicitly targeted materials inside the existing UID-verified session."""

from __future__ import annotations

import hashlib
import io
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image, ImageStat

from core.automation import material_policy as policy
from core.automation import training_supply
from core.automation.daily_screen import DailyScreen
from core.automation.ledger import Ledger, game_label, identity
from core.automation.rewards import template_files
from core.automation.sanity_screen import REGIONS, stage_paths
from core.automation.session import ActionBlocked, LiveSession
from core.automation.shop_screen import require
from core.planners.monthly_card import BEIJING_TZ, game_date
from core.services.local_files import checked_path
from core.services.materials import resource
from core.services.overview import resolve_account_dir

# Only the current order's manifest can request these extra warehouse items.
BASIC_ITEMS = {"4001", "2001", "2002", "2003", "2004",
               "3112", "3113", "3114", "3131", "3132", "3133", "3401"}
QUANTITY = r"(0|[1-9][0-9]{0,8})"


def _stamp(value):
    if not isinstance(value, str) or len(value) < 16:
        return None
    try:
        stamp = datetime.fromisoformat(value)
        if not stamp.tzinfo:
            stamp = stamp.replace(tzinfo=BEIJING_TZ)
        return stamp.astimezone(UTC)
    except (ValueError, OverflowError, OSError):
        return None


def view(account, ledger: Ledger, now: datetime, supply=None) -> dict:
    """Historical counts are hints for review, never a ticket to start a battle."""
    p = account.autopilot.daily
    try:
        supply = supply or training_supply.load(account, ledger.data_dir, now)
    except training_supply.TrainingInProgress as exc:
        from core.automation.growth_schedule import paid_report

        return paid_report(account, ledger, now, exc.order)
    choices = policy.catalog(p, account.maa_dir, supply)
    latest = ledger.material_scan(account)
    counts, source, stamp = {}, "暂无读数", None
    if latest:
        stamp = _stamp(latest["at"])
        if not latest["used"] and isinstance(latest["counts"], dict):
            counts = latest["counts"]
        source = "本号仓库识别" + (" · 战前" if latest["used"] else "")
    if account.autopilot.expected_uid and (not stamp or game_date(stamp) != game_date(now)):
        path = checked_path(resolve_account_dir(account, ledger.data_dir), "latest_DepotData.json")
        raw = resource(path, 8 * 1024 * 1024)
        if isinstance(raw, dict) and raw.get("done") is True and isinstance(raw.get("data"), dict):
            exported = _stamp(raw.get("syncTime"))
            if exported and (not stamp or stamp < exported):
                stamp = exported
                source = "本地仓库导出"
                counts = {
                    name: raw["data"].get(key) for name, key in policy.item_ids(p, supply).items()
                }
    valid = bool(stamp and stamp <= now and game_date(stamp) == game_date(now))
    at = stamp.isoformat() if stamp else None
    observed = ledger.closed_resources(account, game_date(now)) if p.growth_resources else ()
    spent = ledger.daily_usage(account, game_date(now))["special"]["event"] if p.growth_activity else 0
    report = policy.analyze(p, choices, counts if valid else {}, supply, now=now, closed=observed, ledger=ledger,
                            spent=spent, owner=identity(account) if account.autopilot.expected_uid else None)
    return {**report, "source": source, "at": at, "current_day": valid, "choices": choices}


def _icon(root, item_id):
    for folder in ("item", "template/item"):
        path = root / folder / f"{item_id}.png"
        if not path.is_file():
            continue
        try:
            with path.open("rb") as f:
                raw = f.read(512 * 1024 + 1)
            with Image.open(io.BytesIO(raw), formats=["PNG"]) as img:
                if len(raw) > 512 * 1024 or not (24 <= img.width == img.height <= 512):
                    raise ValueError
                icon = img.convert("L")
                if ImageStat.Stat(icon).stddev[0] < 10:
                    raise ValueError
                return icon
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            raise ValueError(f"材料图标 {item_id} 无效，请检查本号资源。") from exc
    return None


def bound(supply):
    # A time-varying estimate is not part of the inventory authorization.
    if not supply:
        return supply
    dynamic = {"income", "originals", "workshop", "workshop_seat", "workshop_meters"}
    if "workshop" in supply:
        dynamic.add("staff")  # Verified again for each single workshop claim.
    return {k: v for k, v in supply.items() if k not in dynamic}


def inputs(account, step, choices, supply=None):
    p = account.autopilot.daily
    paths, regions = [], REGIONS.copy()
    if step == policy.FARM:
        if not choices and not p.growth_activity:
            raise ValueError("没有可确认普通掉落和理智费用的候选关，请检查关卡清单及本号 stages.json。")
        paths = stage_paths((r["stage"] for r in choices), regions)
    elif step == "growth_special" and (p.growth_red_stages or p.growth_event_stages or p.growth_event_runs):
        paths = stage_paths([*p.growth_red_stages, *(r.stage for r in p.growth_event_stages)], regions)
    digest, templates = template_files(account.maa_dir, paths, regions)
    binding = hashlib.sha256(digest.encode())
    binding.update(json.dumps([step, p.model_dump(), choices, bound(supply)], sort_keys=True).encode())
    icons = {}
    for name, key in policy.item_ids(p, supply).items():
        icon = _icon(Path(account.maa_dir) / "resource", key)
        if icon is not None:
            binding.update(name.encode() + hashlib.sha256(icon.tobytes()).digest())
            icons[name] = icon
    return binding.hexdigest(), templates, icons


class Warehouse(DailyScreen):
    def tab(self, *, basic=False):
        require(not self.popup() and "物品详情" not in self.text, "仓库存在未处理弹窗。")
        self.back()
        items = self.label({"基础物品"}, (700, 0, 985, 96))
        self.label({"特别纪念"}, (1070, 0, 1280, 96))
        materials = self.label({"养成材料"}, (945, 0, 1150, 96))
        return items if basic else materials

    def icon_count(self, icon, numbers):
        """Match locally around OCR quantities. Do not borrow a number from the next tile."""
        import cv2
        import numpy as np

        # Ignore frame/background edges and the quantity overlay in the lower band.
        image = np.asarray(self.gray)
        hits = []
        for x, y, n in numbers:
            if not 65 <= x <= 1250 or y < 146:
                continue
            tile = image[max(82, y - 131):y - 10, max(0, x - 97):min(1280, x + 53)]
            for size in (72, 80, 88, 96, 104, 112, 120, 128):
                sample = cv2.resize(np.asarray(icon), (size, size), interpolation=cv2.INTER_AREA)
                sample = sample[size//6:3*size//4, size//6:-size//6]
                h, w = sample.shape
                if tile.shape[0] < h or tile.shape[1] < w or sample.std() < 12:
                    continue
                if cv2.matchTemplate(tile, sample, cv2.TM_CCOEFF_NORMED).max() >= 0.91:
                    hits.append((x, y, n))
                    break
        return hits

    def read_counts(self, goals, icons):
        self.tab()
        body = self.inside((12, 90, 1270, 644))
        numbers = [
            (round(x), round(y), int(m[1])) for text, x, y in body
            if (m := re.fullmatch(r"[×X]?" + QUANTITY, text))
        ]
        counts, used = {}, set()
        for name in goals:
            matches = []
            # The LMD balance can be in the header. Require an explicit currency
            # label there; unlabelled counters may belong to a different currency.
            money = name == "龙门币"
            separator = r"[×X:]?" if money else r"[×X:]"
            label = re.escape(game_label(name))
            for text, x, y in self.words if money else body:
                m = re.fullmatch(label + "(?:" + separator + QUANTITY + ")?", text)
                if not m:
                    require(not money or not text.startswith(name), "龙门币余额不是精确数字。")
                    continue
                if m[1]:
                    matches.append((round(x), round(y), int(m[1])))
                else:
                    adjacent = [r for r in numbers if abs(r[0]-x) <= 48 and 12 <= r[1]-y <= 66]
                    if money:
                        adjacent.extend(
                            (round(a), round(b), int(n[1]))
                            for t, a, b in self.words
                            if 0 < a - x <= 175 and abs(y - b) <= 11
                            and (n := re.fullmatch(QUANTITY, t))
                        )
                    require(len(adjacent) == 1, f"{name}没有唯一对应的数量。")
                    matches.extend(adjacent)
            if not matches and name in icons:
                matches = self.icon_count(icons[name], numbers)
            if matches:
                require(len(matches) == 1 and matches[0][:2] not in used, f"{name}的仓库读数有歧义。")
                require(policy.valid_count(matches[0][2], name), f"{name}的数量超出识别范围。")
                used.add(matches[0][:2])
                counts[name] = matches[0][2]
        return counts


def observe(s: LiveSession, templates, icons, supply=None):
    """Read inventory and return home. A post-submit observation grants no new action."""
    p = s.account.autopilot.daily
    # A failed/aborted observation may never attach a later warehouse visit.
    receipt = getattr(s, "growth_receipt", None)
    if receipt:
        s.growth_receipt = None
    goals = policy.item_ids(p, supply)
    basic = {name for name, key in goals.items() if key in BASIC_ITEMS}
    day = game_date()
    home = DailyScreen(s.home(), templates)
    require(not home.popup(), "首页有未关闭的奖励。")
    s.tap(home.frame, *home.label({"仓库"}, (0, 80, 1280, 716)), wait=1.6)
    page = Warehouse(s.capture(), templates)
    counts = {}
    for is_basic, targets in ((False, goals.keys() - basic), (True, basic)):
        if targets <= counts.keys():
            continue
        s.tap(page.frame, *page.tab(basic=is_basic), wait=1.5)
        for i in range(8):
            page = Warehouse(s.capture(), templates)
            first = page.read_counts(goals, icons)
            s.wait(0.4)
            page = Warehouse(s.capture(), templates)
            second = page.read_counts(goals, icons)
            require(first == second, "两次仓库读数不一致，不安排作战。")
            require(all(counts.get(k, n) == n for k, n in second.items()), "仓库读数冲突。")
            counts.update(second)
            if targets <= counts.keys() or i == 7 or "已到底" in page.text:
                break
            s.swipe(page.frame, *page.xy(1120, 450), *page.xy(300, 450), wait=1.4)
    s.tap(page.frame, *page.back(), wait=1.6)
    s.home()
    require(s.authorize is not None and game_date() == day, "仓库授权或游戏日已变化。")
    if p.material_mode == "growth":
        try:
            current = training_supply.load(s.account, s.ledger.data_dir)
        except (OSError, ValueError) as exc:
            raise ActionBlocked("回仓后无法复核培养总预算，请重新演练。") from exc
        # A pending claim deliberately hides staffing observations. It must
        # still settle against the exact original material and training inputs.
        expected = supply
        if supply and "staff" in supply and s.pending and "staff" not in current:
            expected = {k: v for k, v in supply.items() if k != "staff"}
        require(bound(current) == bound(expected), "培养计划或练度已变化，请重新演练。")
    if receipt and p.growth_penguin and not s.ledger.attach_growth_drops(s.account, receipt, counts):
        raise ActionBlocked("战后仓库与本场凭证未能配对，已保留作战实耗，暂停补缺并等待核实。")
    return counts


def scan(s: LiveSession, templates, icons, choices, supply=None):
    day = game_date()
    counts = observe(s, templates, icons, supply)
    return register(s, day, counts, choices, supply)


def register(s, day, counts, choices, supply, *, red_wait=None):
    require(not s.pending and s.authorize is not None and game_date() == day, "仓库授权或游戏日已变化。")
    p = s.account.autopilot.daily
    observed = s.ledger.closed_resources(s.account, day) if p.growth_resources else ()
    spent = s.ledger.daily_usage(s.account, day)["special"]["event"] if p.growth_activity else 0
    report = policy.analyze(p, choices, counts, supply, closed=observed, ledger=s.ledger, spent=spent,
                            owner=identity(s.account))
    token = s.ledger.save_material_scan(s.account, day, s.daily_digest, counts, choices, red_wait=red_wait)
    detail = "、".join(
        f"{r['name']} {r['stock']}/{r['target']}" if r["gap"] is not None else f"{r['name']} 未核实"
        for r in report["rows"]
    )
    message = f"仓库 · {detail}。{report['reason']}"
    s.log(f"[{s.account.name}] {message}")
    return token, report, message


def prepare(s: LiveSession):
    supply = training_supply.load(s.account, s.ledger.data_dir)
    choices = policy.catalog(s.account.autopilot.daily, s.account.maa_dir, supply)
    digest, templates, icons = inputs(s.account, s.step, choices, supply)
    if digest != s.daily_digest:
        raise ActionBlocked("培养计划、仓库模板或候选关卡已变化，请重新演练。")
    return templates, icons, choices, supply


def inspect(s: LiveSession) -> str:
    return scan(s, *prepare(s))[2]
