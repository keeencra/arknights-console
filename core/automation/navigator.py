"""Navigate from a UID-verified lobby, stopping on ambiguous OCR or changed context."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageOps, ImageStat

from core.adapters.emulator import (
    ARKNIGHTS_PACKAGES,
    EmulatorAdapter,
    EmulatorError,
    Resolution,
    create_emulator_adapter,
)
from core.adapters.maa_runner import detect_active_external_lock
from core.automation.ledger import game_label
from core.automation.routine_screen import Screen, reader_for
from core.automation.safety import EmergencyStopSignal, SafetyViolationError
from core.automation.vision import (
    _depot_count_map,
    merge_activity_shop_pages,
    parse_activity_shop_from_ocr,
    parse_cert_store_screen,
    parse_terminal_screen,
    run_windows_ocr,
)
from core.config import AccountConfig, AppConfig
from core.planners.operations import (
    AccountOperationsState,
    _load_raw_store,
    save_account_operations,
)
from core.services.overview import resolve_account_dir

# Calibrated 16:9 normalized coordinates (verified on 1920x1080)
NAV_HOUSE_BTN = (0.210, 0.055)
HOME_TERMINAL_BTN = (0.755, 0.220)
_HOME_MARKERS = ("理智", "任务", "仓库", "好友", "编队", "干员")
_ID_PREFIX = re.compile(r"^(?:UID|ID|用户编号)")
type OcrReader = Callable[[Image.Image], list[dict[str, Any]]]


@dataclass
class NavigationCollectResult:
    ok: bool
    message: str
    certs: dict[str, Any] = field(default_factory=dict)
    terminal: dict[str, Any] = field(default_factory=dict)
    activity_shop: dict[str, Any] = field(default_factory=dict)
    steps: list[dict[str, str]] = field(default_factory=list)
    stopped: bool = False
    lmd: int | None = None


@dataclass
class _Navigation:
    """Check cancellation at every device boundary, including inside a drawer sequence."""

    adapter: EmulatorAdapter
    stop: EmergencyStopSignal
    account: AccountConfig
    config: AppConfig
    identified: bool = False
    reader: Any = None

    def check(self) -> None:
        self.stop.check()
        if detect_active_external_lock(self.config.safety.external_lock_paths):
            raise EmulatorError("发现外部任务，已停止导航")
        if self.adapter.bound_serial() != self.account.emulator.adb_endpoint:
            raise EmulatorError("ADB 设备与账号绑定不一致")
        if self.adapter.foreground_package() != ARKNIGHTS_PACKAGES[self.account.server]:
            raise EmulatorError("前台应用与账号区服不符")
        self.stop.check()

    def stable_tap(self, image: Image.Image, x: int, y: int, delay: float = 2.6) -> None:
        """Never act on an old screenshot after OCR, including a newly opened dialog."""
        if not self.identified:
            raise EmulatorError("尚未核实绑定账号")
        current = self.capture()
        first = image.convert("RGB").resize((768, 432))
        second = current.convert("RGB").resize((768, 432))
        diff = ImageChops.difference(first, second)
        local = diff.crop((x - 15, y - 10, x + 15, y + 10))
        if max(ImageStat.Stat(diff).mean) > 19 or max(ImageStat.Stat(local).mean) > 20:
            raise EmulatorError("画面或入口有变化，请重新核实当前页面")
        self.tap((x / 768, y / 432), delay)

    def observe(self) -> tuple[Image.Image, list[dict[str, Any]], str]:
        image = self.capture()
        lines = read_game_screen(image, run_windows_ocr, expect_home=not self.identified)
        self.stop.check()
        text = "".join(game_label(row["text"]) for row in lines)
        if any(word in text for word in ("购买数量", "确认购买", "支付", "重新登录", "切换账号", "补充理智", "断开连接")):
            raise EmulatorError("遇到确认、支付或账号异常页面，已停止导航")
        if self.reader and Screen(self.reader, image).home(self.account.autopilot.expected_uid):
            ids = _labelled_ids(lines, image.width)
            if ids and ids != [self.account.autopilot.expected_uid]:
                raise EmulatorError("首页 UID 读数冲突")
            self.check()
            self.identified = True
        elif _is_home_screen(text):
            if not matches_home_uid(image, lines, self.account.autopilot.expected_uid, run_windows_ocr):
                raise EmulatorError("首页 UID 与绑定账号不符或无法识别")
            self.check()
            self.identified = True
        if not self.identified:
            raise EmulatorError("请在绑定账号的游戏首页开始同步")
        return image, lines, text

    def capture(self) -> Image.Image:
        self.check()
        image = self.adapter.capture_screen()
        if image.size != tuple(self.account.emulator.expected_resolution) or not Resolution(*image.size).is_standard_16_9():
            raise EmulatorError("游戏画面分辨率与绑定设置不一致")
        self.stop.check()
        return image

    def wait(self, seconds: float) -> None:
        if self.stop.wait(seconds):
            raise SafetyViolationError("游戏内导航已急停")

    def tap(self, pos: tuple[float, float], wait_after: float) -> None:
        self.check()
        self.adapter.tap_normalized(*pos)
        self.wait(wait_after)

    def next_shop_page(self) -> None:
        self.check()
        self.adapter.swipe_normalized(0.82, 0.65, 0.18, 0.65, duration_ms=520)
        self.wait(1.5)


def _labelled_ids(lines: list[dict[str, Any]], width: int) -> list[str | None]:
    # Read a labelled numeric ID, never the display name, level or a substring.
    labels = [game_label(line["text"]) for line in lines]
    ids = []
    for index, line in enumerate(labels):
        if not _ID_PREFIX.match(line):
            continue
        if re.fullmatch(r"(?:UID|ID|用户编号)[:#]*", line) and index + 1 < len(labels):
            a, b = lines[index : index + 2]
            if not {"x", "y", "w", "h"} <= a.keys() or not {"x", "y"} <= b.keys():
                return [None]
            gap = b["x"] - a["x"] - a["w"]
            if -4 <= gap <= width * 0.035 and abs(a["y"] - b["y"]) <= a["h"] * 0.55:
                line += labels[index + 1]
        match = re.fullmatch(r"(?:UID|ID|用户编号)[:#]*([0-9]{6,16})", line)
        ids.append(match[1] if match else None)
    return ids


def matches_uid(lines: list[dict[str, Any]], width: int, uid: str) -> bool:
    return bool(uid) and _labelled_ids(lines, width) == [uid]


def matches_home_uid(
    image: Image.Image, lines: list[dict[str, Any]], uid: str, ocr: OcrReader
) -> bool:
    """Only recover a missing label. Never override a conflicting or ambiguous reading."""
    if not uid or not _is_home_screen("".join(game_label(row["text"]) for row in lines)):
        return False
    ids = _labelled_ids(lines, image.width)
    if ids:
        return ids == [uid]
    if not Resolution(*image.size).is_standard_16_9():
        return False
    # The labelled ID sits below the doctor's name. Keep the label in both readings.
    reference = image
    if image.size != (1920, 1080):
        reference = image.resize((1920, 1080), Image.Resampling.LANCZOS)
    band = reference.crop((84, 632, 248, 661)).convert("L")
    for threshold in (145, 160):
        ink = band.point([255] * threshold + [0] * (256 - threshold))
        sample = ImageOps.expand(ink.resize((band.width * 4, band.height * 4)), 60, 255)
        if not matches_uid(ocr(sample.convert("RGB")), sample.width, uid):
            return False
    return True


def _button(image: Image.Image, lines: list[dict[str, Any]], *labels: str) -> tuple[float, float]:
    hits = [line for line in lines if game_label(line["text"]) in labels]
    if len(hits) != 1:
        raise EmulatorError(f"无法唯一核实「{labels[0]}」入口")
    row = hits[0]
    x = (row.get("x", 0) + row.get("w", 0) / 2) / image.width
    y = (row.get("y", 0) + row.get("h", 0) / 2) / image.height
    if not (0 < x < 1 and 0 < y < 1):
        raise EmulatorError("入口位置无效")
    return x, y


def _is_home_screen(joined_ocr: str) -> bool:
    """Return True if OCR text indicates we are on the Arknights Home screen (not a sub-page)."""
    hits = sum(1 for m in _HOME_MARKERS if m in joined_ocr)
    # In sub-pages with global nav drawer open, '首页' appears in the drawer, not '理智'/'任务'/'好友'
    return hits >= 3 and "首页" not in joined_ocr


def read_game_screen(
    image: Image.Image, ocr: OcrReader, *, expect_home: bool = False
) -> list[dict[str, Any]]:
    """Retry a partial lobby at 1080p, keeping native coordinates and safety warnings."""
    lines = ocr(image)
    if image.width >= 1920 or not Resolution(*image.size).is_standard_16_9():
        return lines
    labels = [game_label(line["text"]) for line in lines]
    text = "".join(labels)
    # At initial verification, a low-resolution frame can lose even the large labels.
    # On subsequent pages avoid running a second OCR pass unless the lobby is likely.
    hits = sum(word in text for word in _HOME_MARKERS)
    if "首页" in text or hits >= 3 or (hits < 2 and not expect_home):
        return lines
    enlarged = image.resize((1920, 1080), Image.Resampling.LANCZOS)
    extra = ocr(enlarged)
    if not _is_home_screen("".join(game_label(line["text"]) for line in extra)):
        return lines
    # Never join a label in one pass with digits in the other. Preserve mismatches.
    native_ids = _labelled_ids(lines, image.width)
    extra_ids = _labelled_ids(extra, enlarged.width)
    result = list(lines)
    sx, sy = image.width / enlarged.width, image.height / enlarged.height
    for row in extra:
        label = game_label(row["text"])
        if (label in labels and label not in extra_ids) or (native_ids and _ID_PREFIX.match(label)):
            continue
        mapped = dict(row)
        for key, scale in (("x", sx), ("w", sx), ("y", sy), ("h", sy)):
            if key in row:
                mapped[key] = round(row[key] * scale)
        result.append(mapped)
    merged_ids = _labelled_ids(result, image.width)
    for ids in (native_ids, extra_ids):
        if ids and (len(ids) != 1 or ids[0] is None or ids != merged_ids):
            raise EmulatorError("首页 UID 识别结果不一致，停止导航")
    return result


def prepare_maa_navigation(account, config, stop):
    """Authorize warehouse exit only inside the same verified first-sync operation."""
    stop.check()
    if config.demo_mode or config.safety.read_only_mode or not account.autopilot.expected_uid:
        raise EmulatorError("请先绑定本号并允许实机识别。")
    reader = reader_for(account.maa_dir)
    if reader is None:
        return None
    device = create_emulator_adapter(account.emulator)
    if not device:
        raise EmulatorError("未绑定模拟器。")
    device.stop_signal = stop
    nav = _Navigation(device, stop, account, config, reader=reader)
    image, _, _ = nav.observe()
    if not Screen(reader, image).home(account.autopilot.expected_uid):
        raise EmulatorError("请先在绑定账号首页核对 UID，再启动 MAA。")
    _verified_home(nav)
    return nav


def _verified_home(nav):
    image = nav.capture()
    if not Screen(nav.reader, image).home(nav.account.autopilot.expected_uid):
        raise EmulatorError("未通过首页账号和 UID 复核")
    nav.check()
    return image


def _leave_depot(nav):
    image, _, _ = nav.observe()
    page = Screen(nav.reader, image)
    if page.home(nav.account.autopilot.expected_uid):
        return
    if not page.depot() or not Screen(nav.reader, nav.capture()).depot():
        raise EmulatorError("MAA 完成后未能核实首页或仓库，已停止导航")
    nav.stable_tap(image, 27, 23)
    _verified_home(nav)


def _open_nav_and_goto(nav: _Navigation, target: str) -> None:
    image, lines, text = nav.observe()
    if nav.reader:
        page = Screen(nav.reader, image)
        uid = nav.account.autopilot.expected_uid
        if page.certs() or page.terminal():
            nav.stable_tap(image, 27, 23)
            image = _verified_home(nav)
            page = Screen(nav.reader, image)
        if page.home(uid):
            if target == "首页":
                return
            if target == "采购中心" and page.text((440, 252, 554, 323)) == target:
                nav.stable_tap(image, 490, 298)
                return
            if target == "终端" and page.text((540, 70, 618, 120)) == target:
                nav.stable_tap(image, 572, 98)
                return
            raise EmulatorError(f"未能核对首页「{target}」按钮")
        if target != "首页" or not any(t in text for t in ("剩余", "限购", "可兑换", "售罄")):
            raise EmulatorError("页面与预期不符，停止自动导航")
    if _is_home_screen(text):
        if target == "首页":
            return
    else:
        if not any(t in text for t in (
            "采购中心", "资质凭证", "信物兑换凭证", "凭证交易所", "常规行动", "活动已开放",
            "保全任务", "剿灭", "可兑换", "售罄", "限购", "库存更新", "/1800", "剩余",
        )):
            raise EmulatorError("未核实当前页面，停止打开导航")
        nav.tap(NAV_HOUSE_BTN, 1.2)
        image, lines, text = nav.observe()
        if "首页" not in text or "终端" not in text:
            raise EmulatorError("未核实快捷导航菜单")
    nav.tap(_button(image, lines, target), 2.6)


def run_handsfree_game_collection(
    account: AccountConfig,
    app_cfg: AppConfig,
    stop_signal: EmergencyStopSignal | None = None,
    *,
    collect_certs: bool = True,
    collect_terminal: bool = True,
    collect_activity_shop: bool = True,
    return_home: bool = True,
    shop_pages: int = 3,
    prepared: _Navigation | None = None,
) -> NavigationCollectResult:
    """Autonomously navigate Store/Certs -> Terminal -> Event Shop and OCR-collect all data."""
    steps: list[dict[str, str]] = []
    stop = stop_signal or EmergencyStopSignal()

    certs_data: dict[str, Any] = {}
    terminal_data: dict[str, Any] = {}
    shop_result: dict[str, Any] = {"ok": False, "source": "skipped", "message": "未扫描", "items": []}
    ops_patch: dict[str, Any] = {}
    lmd = None

    try:
        stop.check()
        if app_cfg.safety.read_only_mode or app_cfg.demo_mode:
            return NavigationCollectResult(ok=False, message="只读或演示模式下禁止游戏内导航")
        if not account.emulator.adb_endpoint or not account.autopilot.expected_uid:
            raise EmulatorError("尚未绑定设备和 UID")
        if prepared and (prepared.account is not account or prepared.stop is not stop or not prepared.identified):
            raise EmulatorError("首次同步的设备核验已失效")
        adapter = prepared.adapter if prepared else create_emulator_adapter(account.emulator)
        if adapter is None:
            return NavigationCollectResult(ok=False, message="未配置模拟器，跳过游戏内导航采集")
        adapter.stop_signal = stop
        stop.check()
        connected = adapter.is_connected()
        stop.check()
        if not connected:
            return NavigationCollectResult(
                ok=False,
                message=f"模拟器 ADB 未连接（{account.emulator.adb_endpoint}）",
            )
        nav = prepared or _Navigation(adapter, stop, account, app_cfg, reader=reader_for(account.maa_dir))
        if prepared:
            _leave_depot(nav)
            steps.append({"step": "maa_return", "status": "ok", "detail": "MAA 已退出，首页 UID 复核通过"})

        # 1. Store -> Cert Store (绿票/黄票 & 绿票一二层状态)
        if collect_certs:
            _open_nav_and_goto(nav, "采购中心")
            store_img, store_lines, _ = nav.observe()
            if nav.reader:
                if not Screen(nav.reader, store_img).store():
                    raise EmulatorError("未能核对商店标签")
                nav.stable_tap(store_img, 495, 64)
            else:
                nav.tap(_button(store_img, store_lines, "凭证交易所", "凭证交易"), 2.6)
            cert_at = datetime.now(UTC)
            cert_img, _, cert_text = nav.observe()
            if nav.reader:
                certs_data = Screen(nav.reader, cert_img).certs()
                if not certs_data:
                    raise EmulatorError("未能核实凭证交易所与顶部余额")
                for tier, done in (("第二", False), ("第三", True)):
                    if f"解锁{tier}阶段" in cert_text:
                        certs_data.update(green_shop_tier1_cleared=done, green_shop_tier2_cleared=False)
            else:
                if not any(t in cert_text for t in ("资质凭证", "信物兑换凭证", "库存更新")):
                    raise EmulatorError("未核实凭证交易所页面")
                certs_data = parse_cert_store_screen(cert_img)
            stop.check()
            for k in ("green_certs", "yellow_certs", "red_certs", "green_shop_tier1_cleared", "green_shop_tier2_cleared"):
                if k in certs_data:
                    ops_patch[k] = certs_data[k]
            steps.append(
                {
                    "step": "nav_cert_store",
                    "status": "ok" if {"green_certs", "yellow_certs", "red_certs"} <= certs_data.keys() else "warn",
                    "detail": (
                        f"绿票={certs_data.get('green_certs', '?')} · 黄票={certs_data.get('yellow_certs', '?')}"
                        + f" · 红票={certs_data.get('red_certs', '?')}"
                        + (
                            f" · 一层已搬空={certs_data['green_shop_tier1_cleared']}"
                            if "green_shop_tier1_cleared" in certs_data
                            else ""
                        )
                    )
                    if certs_data
                    else "已进入凭证交易所，但未识别到数字",
                }
            )

        # 2. Terminal (本周剿灭合成玉 & 保全状态 & 当前主活动)
        if collect_terminal or collect_activity_shop:
            _open_nav_and_goto(nav, "终端")
            terminal_at = datetime.now(UTC)
            term_img, term_lines, term_text = nav.observe()
            if nav.reader:
                terminal = Screen(nav.reader, term_img)
                if not terminal.terminal():
                    raise EmulatorError("未核实终端页面")
                terminal_data = terminal.weekly()
                banner = terminal.text((60, 310, 217, 351))
                if match := re.fullmatch(r"[<《]([^<>《》]{2,16})[>》]活动已开放", banner):
                    terminal_data["event_name"] = match[1]
                if not account.autopilot.activity_shop_name:
                    collect_activity_shop = False
                    steps.append({"step": "nav_activity_shop", "status": "skip", "detail": "未指定活动商店名称，仅记录活动入口"})
            else:
                if not any(t in term_text for t in ("常规行动", "剿灭", "活动已开放", "保全任务", "合成玉", "/1800")):
                    raise EmulatorError("未核实终端页面")
                terminal_data = parse_terminal_screen(term_img)
            stop.check()
            if "annihilation_orundum" in terminal_data:
                ops_patch["annihilation_orundum"] = terminal_data["annihilation_orundum"]
            if "sss_completed" in terminal_data:
                ops_patch["sss_completed"] = terminal_data["sss_completed"]
            if "event_name" in terminal_data:
                ops_patch["event_name"] = terminal_data["event_name"]
            steps.append(
                {
                    "step": "nav_terminal",
                    "status": "ok" if "annihilation_orundum" in terminal_data else "warn",
                    "detail": (
                        f"剿灭={terminal_data.get('annihilation_orundum', '?')}/{terminal_data.get('annihilation_limit', '?')}"
                        + (f" · 活动={terminal_data['event_name']}" if terminal_data.get("event_name") else "")
                    )
                    if terminal_data
                    else "已进入终端，但未识别到周常进度",
                }
            )

        # 3. Active Event -> Event Shop (多页滑动 OCR + 仓库库存对比)
        if collect_activity_shop and not terminal_data.get("event_name"):
            steps.append({"step": "nav_activity_shop", "status": "warn", "detail": "没有核实活动入口，已跳过商店"})
        elif collect_activity_shop:
            event = game_label(terminal_data["event_name"])
            if account.autopilot.event_name and event != game_label(account.autopilot.event_name):
                raise EmulatorError("终端活动与本号指定活动不符，停止进入商店")
            nav.tap(_button(term_img, term_lines, f"《{event}》活动已开放", f"<{event}>活动已开放"), 4.5)
            event_img, event_lines, event_text = nav.observe()
            if event not in event_text:
                raise EmulatorError("活动页名称待核实")
            shop = game_label(account.autopilot.activity_shop_name) or "活动商店"
            nav.tap(_button(event_img, event_lines, shop), 2.6)

            account_dir = resolve_account_dir(account, Path(app_cfg.data_dir))
            depot_counts = _depot_count_map(account.id, account_dir)
            pages_items: list[list[dict[str, Any]]] = []
            page_count = max(1, min(shop_pages, 5))
            for page_idx in range(page_count):
                _, lines, shop_text = nav.observe()
                if shop not in shop_text or not any(t in shop_text for t in ("剩余", "限购", "可兑换", "售罄")):
                    raise EmulatorError("未核实活动商店货架，已停止采集")
                page_parsed = parse_activity_shop_from_ocr(lines, depot_counts)
                if page_parsed:
                    pages_items.append(page_parsed)
                if page_idx + 1 < page_count:
                    nav.next_shop_page()

            merged = merge_activity_shop_pages(pages_items)
            if merged:
                shop_result = {
                    "ok": True,
                    "source": "game_ocr_nav",
                    "scanned_at": datetime.now(UTC).isoformat(),
                    "message": f"已全自动进入活动商店并翻页扫描 {len(merged)} 项商品（已关联当前仓库库存）",
                    "items": merged,
                }
                steps.append(
                    {
                        "step": "nav_activity_shop",
                        "status": "ok",
                        "detail": f"已自动翻页识别 {len(merged)} 项活动商店商品并关联仓库库存",
                    }
                )
            else:
                shop_result = {
                    "ok": False,
                    "source": "game_ocr_empty",
                    "message": "已尝试进入活动商店，但未识别到商品卡片（当前可能处于无活动期或商店入口位置不同）",
                    "items": [],
                }
                steps.append(
                    {
                        "step": "nav_activity_shop",
                        "status": "warn",
                        "detail": "未识别到活动商店商品卡片",
                    }
                )

        # 4. Return to Home screen cleanly
        if return_home:
            _open_nav_and_goto(nav, "首页")
            final, _, labels = nav.observe()
            if nav.reader:
                verified = _verified_home(nav)
                lmd = Screen(nav.reader, final).lmd()
                if lmd != Screen(nav.reader, verified).lmd():
                    lmd = None
            elif not _is_home_screen(labels):
                raise EmulatorError("未能核实已返回首页")
            steps.append({"step": "return_home", "status": "ok", "detail": "已返回游戏主界面"})
        stop.check()

    except SafetyViolationError:
        return NavigationCollectResult(
            ok=False, stopped=True, message="已急停，中止游戏内自动导航", steps=steps
        )
    except EmulatorError as exc:
        return NavigationCollectResult(
            ok=False,
            message=f"游戏内自动导航异常：{exc}",
            certs=certs_data,
            terminal=terminal_data,
            activity_shop=shop_result,
            steps=steps,
        )

    if ops_patch:
        data_dir = Path(app_cfg.data_dir)
        raw_store = _load_raw_store(data_dir)
        state = AccountOperationsState.model_validate(raw_store.get(account.id) or {})
        if "green_certs" in ops_patch:
            state.certs.observe("green_certs", int(ops_patch["green_certs"]))
        if "yellow_certs" in ops_patch:
            state.certs.observe("yellow_certs", int(ops_patch["yellow_certs"]))
        if "red_certs" in ops_patch:
            state.certs.observe("red_certs", int(ops_patch["red_certs"]))
        if "green_shop_tier1_cleared" in ops_patch or "green_shop_tier2_cleared" in ops_patch:
            state.certs.current_month(cert_at)
        if "green_shop_tier1_cleared" in ops_patch:
            state.certs.green_tier1_done = bool(ops_patch["green_shop_tier1_cleared"])
        if "green_shop_tier2_cleared" in ops_patch:
            state.certs.green_tier2_done = bool(ops_patch["green_shop_tier2_cleared"])
        if "annihilation_orundum" in ops_patch:
            state.weekly.observe(int(ops_patch["annihilation_orundum"]), terminal_at, "OCR", terminal_data.get("annihilation_limit", 1800))
        if "sss_completed" in ops_patch:
            state.weekly.sss_completed = bool(ops_patch["sss_completed"])
        if ops_patch.get("event_name") and not state.event.active_event:
            state.event.active_event = str(ops_patch["event_name"])
        save_account_operations(account.id, state, data_dir)

    return NavigationCollectResult(
        ok=True,
        message="游戏内全自动无人值守 OCR 采集完成",
        lmd=lmd,
        certs=certs_data,
        terminal=terminal_data,
        activity_shop=shop_result,
        steps=steps,
    )
