"""Windows native OCR & game screen inspection helpers (16:9 normalized).

Zero heavy ML dependencies: uses built-in Windows.Media.Ocr via PowerShell when
running on Windows, and degrades gracefully on non-Windows or when ADB is offline.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from core.adapters.emulator import EmulatorError, create_emulator_adapter
from core.config import AccountConfig
from core.services import periods
from core.services.accounts import read_account_snapshot
from core.services.items import ITEMS, item_of

# Build reverse lookup: item Chinese name -> item_id (longest first to avoid substring collisions)
NAME_TO_ITEM_ID: dict[str, str] = {
    meta[0]: item_id
    for item_id, meta in sorted(ITEMS.items(), key=lambda kv: len(kv[1][0]), reverse=True)
}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _compact(text: str) -> str:
    """Remove whitespace from WinRT OCR text (WinRT inserts spaces between CJK chars)."""
    return re.sub(r"\s+", "", text or "")


def ocr_number_roi(
    image: Image.Image,
    norm_box: tuple[float, float, float, float],
) -> int | None:
    """Crop a normalized 16:9 ROI containing light digits on dark bg, invert+upscale, and OCR."""
    w, h = image.size
    x1, y1, x2, y2 = norm_box
    crop = image.crop((int(x1 * w), int(y1 * h), int(x2 * w), int(y2 * h))).convert("L")
    inv = ImageOps.invert(crop).resize((max(1, crop.width * 3), max(1, crop.height * 3)))
    bg = Image.new("L", (inv.width + 120, inv.height + 80), 255)
    bg.paste(inv, (60, 40))
    lines = run_windows_ocr(bg.convert("RGB"))
    joined = "".join(_compact(str(ln.get("text", ""))) for ln in lines)
    return int(joined) if re.fullmatch(r"0|[1-9][0-9]{0,8}", joined) else None


def parse_cert_store_screen(image: Image.Image) -> dict[str, Any]:
    """Parse green/yellow cert balances and green shop tier1/tier2 progress from Cert Store screen."""
    found: dict[str, Any] = {}
    lines = run_windows_ocr(image)
    joined = "".join(_compact(str(ln.get("text", ""))) for ln in lines)
    if "资质凭证" not in joined or not any(t in joined for t in ("凭证交易所", "信物兑换凭证", "库存更新")):
        return {}
    for key, start, end in (("green", 394, 447), ("yellow", 484, 527), ("red", 645, 694)):
        value = ocr_number_roi(image, (start / 768, 13 / 432, end / 768, 35 / 432))
        if value is not None:
            found[key + "_certs"] = value
    if "距解锁第三阶段" in joined or "解锁第三阶段" in joined:
        found["green_shop_tier1_cleared"] = True
        found["green_shop_tier2_cleared"] = False
    elif "距解锁第二阶段" in joined or "解锁第二阶段" in joined:
        found["green_shop_tier1_cleared"] = False
        found["green_shop_tier2_cleared"] = False
    return found


def parse_terminal_screen(image: Image.Image) -> dict[str, Any]:
    """Parse weekly annihilation progress and active event banner from Terminal screen."""
    lines = run_windows_ocr(image)
    joined = "\n".join(_compact(str(ln.get("text", ""))) for ln in lines)
    found: dict[str, Any] = {}
    if pair := periods.weekly_ratio(joined):
        found["annihilation_orundum"], found["annihilation_limit"] = pair
    if m := re.search(r"[<《]([^<>《》]{2,16})[>》]活动已开放", joined):
        found["event_name"] = m.group(1)
    return found


def windows_ocr_script(path: Path, *, repeat: bool = False) -> str:
    """A battle may reuse a single engine. Commands are fixed and never read from stdin."""
    safe_path = str(path).replace("'", "''")
    setup = """
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]

function Await($op, $resultType) {
  $asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
  })[0].MakeGenericMethod($resultType)
  $task = $asTask.Invoke($null, @($op))
  $task.Wait()
  return $task.Result
}

$lang = [Windows.Globalization.Language]::new('zh-Hans-CN')
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
if (-not $engine) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
"""
    # Decode a private copy. WinRT decoders may keep their source open after
    # recognition, which otherwise prevents the next frame replacing the file.
    source = (
        f"""$bytes = [System.IO.File]::ReadAllBytes('{safe_path}')
$memory = [System.IO.MemoryStream]::new($bytes)
$stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($memory)
"""
        if repeat
        else f"""$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync('{safe_path}')) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
"""
    )
    scan = (
        source
        + """$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$stream.Dispose()
$res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$bitmap.Dispose()
$lines = @()
foreach ($ln in $res.Lines) {
  $words = @($ln.Words)
  if ($words.Count -eq 0) { continue }
  $boxes = @($words | ForEach-Object { $_.BoundingRect })
  $x = [int](($boxes | Measure-Object -Property X -Minimum).Minimum)
  $y = [int](($boxes | Measure-Object -Property Y -Minimum).Minimum)
  $r = [int](($boxes | ForEach-Object { $_.X + $_.Width } | Measure-Object -Maximum).Maximum)
  $b = [int](($boxes | ForEach-Object { $_.Y + $_.Height } | Measure-Object -Maximum).Maximum)
  $lines += [pscustomobject]@{ text = $ln.Text; x = $x; y = $y; w = $r-$x; h = $b-$y }
}
ConvertTo-Json -InputObject $lines -Depth 4 -Compress
"""
    )
    if not repeat:
        return setup + scan
    return setup + "while ([Console]::ReadLine() -eq 'frame') {\n" + scan + "}\n"


def run_windows_ocr(image: Image.Image) -> list[dict[str, Any]]:
    """Run Windows built-in WinRT OCR (zh-Hans) on a PIL Image, returning lines with text & bbox."""
    if sys.platform != "win32":
        return []

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        image.save(tmp_path, format="PNG")
        ps_script = windows_ocr_script(tmp_path)
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            timeout=25,
            check=False,
            creationflags=NO_WINDOW,
        )
        if proc.returncode != 0:
            return []
        raw = proc.stdout.decode("utf-8", errors="replace").strip()
        if not raw:
            return []
        parsed = json.loads(raw)
        rows = parsed if isinstance(parsed, list) else [parsed]
        return [r for r in rows if isinstance(r, dict) and r.get("text")]
    except (OSError, ValueError):
        return []
    finally:
        tmp_path.unlink(missing_ok=True)


def parse_certs_and_weekly_from_ocr(lines: list[dict[str, Any]]) -> dict[str, Any]:
    """Extract green/yellow/red certs and annihilation progress from OCR text lines."""
    full_text = "\n".join(_compact(str(ln.get("text", ""))) for ln in lines)
    found: dict[str, Any] = {}

    if any(t in full_text for t in ("剿灭", "合成玉")) and (pair := periods.weekly_ratio(full_text)):
        found["annihilation_orundum"], found["annihilation_limit"] = pair

    # Match labeled cert numbers if visible in store header
    for key, pat in (
        ("yellow_certs", r"高级凭证[^\d]{0,6}(\d+)"),
        ("green_certs", r"资质凭证[^\d]{0,6}(\d+)"),
        ("red_certs", r"采购凭证[^\d]{0,6}(\d+)"),
    ):
        values = {int(m[1]) for line in full_text.splitlines() if (m := re.fullmatch(pat, line))}
        if len(values) == 1:
            found[key] = values.pop()

    return found


def detect_weekly_from_maa_logs(maa_dir: str | Path | None) -> dict[str, Any]:
    return periods.detect_weekly_from_maa_logs(maa_dir)


def riic_screen_counts(lines: list[dict], width: int, height: int) -> tuple[int, int, int] | None:
    # Windows OCR inserts spaces between Chinese characters. Keep line boundaries
    # so fragments from different rooms cannot form an extra facility.
    labels = ["".join(str(row.get("text", "")).split()) for row in lines]
    joined = "\n".join(labels)
    counts = (joined.count("贸易站"), joined.count("制造站"), joined.count("发电站"))
    if counts in ((2, 4, 3), (2, 5, 2), (1, 5, 3)):
        return counts
    if counts != (1, 3, 2) or "进驻总览" not in joined or "控制中枢" not in joined:
        return None
    # A cropped mature base can also expose six stations. Only offer a preview
    # when all six labels are in frame and form two complete rows of three.
    rooms = [
        row for row, label in zip(lines, labels, strict=True)
        if any(k in label for k in ("贸易站", "制造站", "发电站"))
    ]
    if len(rooms) != 6 or not all(
        width * 0.04 < row.get("x", 0) < width * 0.9 for row in rooms
    ):
        return None
    y = sorted(row.get("y", 0) + row.get("h", 0) / 2 for row in rooms)
    if y[2] - y[0] < height * 0.05 and y[5] - y[3] < height * 0.05 and y[3] - y[2] > height * 0.08:
        return counts
    return None


def detect_riic_layout(account: AccountConfig, *, use_device: bool = True) -> dict[str, Any]:
    """Detect a base layout from the overview or MAA's configured schedule."""
    # 1. Try live emulator OCR if connected
    adapter = create_emulator_adapter(account.emulator) if use_device else None
    if adapter is not None and adapter.is_connected():
        try:
            img = adapter.capture_screen()
            lines = run_windows_ocr(img)
            counts = riic_screen_counts(lines, img.width, img.height)
            if counts:
                trading, manuf, power = counts
                candidate = f"{trading}{manuf}{power}"
                return {
                    "ok": True,
                    "layout": candidate,
                    "source": "game_ocr",
                    "message": f"游戏画面识别到 {candidate}（{trading}贸 {manuf}制 {power}电）"
                    + ("，仅供预览，请核对站级及是否有未显示的房间。" if candidate == "132" else ""),
                }
        except (EmulatorError, OSError):
            pass

    # 2. Fallback: inspect MAA gui.new.json custom infrast schedule if configured
    if account.maa_dir:
        cfg_path = Path(account.maa_dir) / "config" / "gui.new.json"
        if cfg_path.is_file():
            try:
                doc = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
                cur = account.maa_profile or doc.get("Current")
                prof = (doc.get("Configurations") or {}).get(cur, {})
                for task in prof.get("TaskQueue") or []:
                    if not isinstance(task, dict) or task.get("TaskType") != "Infrast":
                        continue
                    fname = task.get("Filename")
                    if isinstance(fname, str) and Path(fname).is_file():
                        sched = json.loads(Path(fname).read_text(encoding="utf-8-sig"))
                        plans = sched.get("plans") or []
                        if plans and isinstance(plans[0], dict):
                            rooms = plans[0].get("rooms") or {}
                            t_n = len(rooms.get("trading") or [])
                            m_n = len(rooms.get("manufacture") or [])
                            p_n = len(rooms.get("power") or [])
                            cand = f"{t_n}{m_n}{p_n}"
                            if cand in ("243", "252", "153", "132"):
                                return {
                                    "ok": True,
                                    "layout": cand,
                                    "source": "maa_infrast_json",
                                    "message": f"已从 MAA 当前基建排班文件自动识别布局：{cand}",
                                }
            except (OSError, ValueError):
                pass

    return {
        "ok": False,
        "layout": None,
        "source": "none",
        "message": "未能自动识别布局：请先打开游戏并停留在基建总览界面（或在 MAA 中配置基建排班文件）后重试",
    }


def _depot_count_map(account_id: str, account_dir: Path) -> dict[str, int]:
    snapshot, _ = read_account_snapshot(account_id, account_dir)
    return {
        item_of(item_id).name: int(count) for item_id, count in snapshot["depot_counts"].items()
    }


def _inventory_advice(quantity: int | None, owned: int | None) -> str:
    if quantity is None:
        return "可兑换数量待核实"
    if quantity == 0:
        return "已售罄"
    if owned is None:
        return "库存未知，请核实"
    return "库存偏低，建议兑换" if owned < 15 else "库存充足，按需兑换"


def refresh_shop_inventory(
    shop: dict[str, Any], account_id: str, account_dir: Path
) -> dict[str, Any]:
    """Keep observed shop quantities, but compare them against the latest local export."""
    counts = _depot_count_map(account_id, account_dir)
    items = []
    for item in shop["items"]:
        if "depot_qty" in item and item.get("category") != "furniture":
            owned = counts.get(item.get("name"))
            item = {
                **item,
                "depot_qty": owned,
                "recommendation": _inventory_advice(item.get("exchangeable_qty"), owned),
            }
        items.append(item)
    return {**shop, "items": items}


FURNITURE_HINTS = (
    "家具",
    "主题",
    "转椅",
    "停机坪",
    "遮阳帘",
    "餐桌",
    "壁挂",
    "摆件",
    "地毯",
    "吊灯",
    "壁纸",
    "地板",
    "书架",
    "沙发",
    "衣柜",
    "窗帘",
)


def parse_activity_shop_from_ocr(
    lines: list[dict[str, Any]],
    depot_counts: dict[str, int],
) -> list[dict[str, Any]]:
    """Parse OCR lines from the event shop screen into structured items cross-checked with depot."""
    items: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    furniture_remaining: int | None = 0
    furniture_count = 0
    furniture_owned = True

    cleaned: list[dict[str, Any]] = []
    for ln in lines:
        raw = str(ln.get("text", "")).strip()
        comp = _compact(raw)
        if not comp:
            continue
        cleaned.append({"text": comp, "x": int(ln.get("x") or 0), "y": int(ln.get("y") or 0)})

    def _find_nearby_qty(idx: int) -> int | None:
        """Read an explicit quantity on this card. A title alone proves no quantity."""
        line = cleaned[idx]
        text, cx, cy = line["text"], line["x"], line["y"]
        if "售罄" in text or "已换完" in text:
            return 0
        if inline := re.search(r"(?:剩余|限购|可兑换)[:：]?(\d+)", text):
            return int(inline.group(1))
        # Plain-text OCR may return the quantity on a separate line without coordinates.
        if not cx and not cy and idx + 1 < len(cleaned):
            next_text = cleaned[idx + 1]["text"]
            if next_text in ("售罄", "已售罄", "已换完"):
                return 0
            if below := re.fullmatch(r"(?:剩余|限购|可兑换)[:：]?(\d+)", next_text):
                return int(below.group(1))
        best_dist = 999999
        best_qty: int | None = None
        sold = False
        for cand in cleaned:
            dx = cand["x"] - cx
            dy = cand["y"] - cy
            if -120 <= dx <= 260 and 20 <= dy <= 170:
                txt = cand["text"]
                if "售罄" in txt or "已换完" in txt:
                    sold = True
                m_q = re.search(r"(?:剩余|限购|可兑换)[:：]?(\d+)", txt)
                if m_q:
                    dist = abs(dx) + abs(dy)
                    if dist < best_dist:
                        best_dist = dist
                        best_qty = int(m_q.group(1))
        return 0 if sold else best_qty

    for idx, entry in enumerate(cleaned):
        text = entry["text"]

        # Skip header/timer lines
        if any(k in text for k in ("关闭时间", "剩余天", "情报凭证")):
            continue

        # Detect operator token cards like "天空盒的信物"
        if text.endswith("的信物") and len(text) >= 4 and text not in seen_names:
            seen_names.add(text)
            qty = _find_nearby_qty(idx)
            items.append(
                {
                    "id": f"token_{text}",
                    "name": text,
                    "category": "operator",
                    "exchangeable_qty": qty,
                    "depot_qty": None,
                    "owned": None,
                    "selected": bool(qty),
                    "recommendation": _inventory_advice(qty, None),
                }
            )
            continue

        # Match known Arknights item names from catalog (longest-first)
        matched_name = next((name for name in NAME_TO_ITEM_ID if name in text), None)
        if matched_name:
            if matched_name in seen_names:
                continue
            seen_names.add(matched_name)
            qty = _find_nearby_qty(idx)

            item_id = NAME_TO_ITEM_ID[matched_name]
            meta = ITEMS[item_id]
            owned_count = depot_counts.get(matched_name)
            tier = (
                "T5"
                if item_id.endswith("5") and meta[1] == "material"
                else ("T4" if item_id.endswith("4") and meta[1] == "material" else meta[1])
            )
            items.append(
                {
                    "id": item_id,
                    "name": matched_name,
                    "category": tier,
                    "exchangeable_qty": qty,
                    "depot_qty": owned_count,
                    "owned": None,
                    "selected": bool(qty)
                    and (tier in ("T5", "T4", "mod") or item_id in ("7003", "7004")),
                    "recommendation": _inventory_advice(qty, owned_count),
                }
            )
            continue

        # Detect furniture cards (explicit keywords or quoted furniture names like “各退一步”)
        if any(h in text for h in FURNITURE_HINTS) or (
            ("“" in text or "”" in text) and len(text) >= 4
        ):
            furniture_count += 1
            furniture_owned = furniture_owned and "已拥有" in text
            qty = _find_nearby_qty(idx)
            if qty is None or furniture_remaining is None:
                furniture_remaining = None
            else:
                furniture_remaining += qty
            continue

    if furniture_count:
        items.insert(
            0,
            {
                "id": "event_furniture",
                "name": f"活动限定家具（汇总 {max(furniture_count, 1)} 种）",
                "category": "furniture",
                "exchangeable_qty": furniture_remaining,
                "depot_qty": None,
                "owned": True if furniture_owned else None,
                "selected": False,
                "recommendation": ("识别到已拥有" if furniture_owned else "家具拥有状态待核实"),
            },
        )

    return items


def merge_activity_shop_pages(
    pages_items: list[list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Merge scanned activity shop items across multiple swiped pages without duplicates."""
    merged: dict[str, dict[str, Any]] = {}
    furniture_qty: int | None = 0
    furniture_seen = False
    furniture_owned = True
    for page in pages_items:
        for row in page:
            rid = str(row.get("id") or "")
            if rid == "event_furniture":
                furniture_seen = True
                furniture_owned = furniture_owned and row.get("owned") is True
                if row.get("exchangeable_qty") is None or furniture_qty is None:
                    furniture_qty = None
                else:
                    furniture_qty += int(row["exchangeable_qty"])
                continue
            if rid and rid not in merged:
                merged[rid] = row
    result = list(merged.values())
    if furniture_seen:
        result.insert(
            0,
            {
                "id": "event_furniture",
                "name": "活动限定家具（汇总）",
                "category": "furniture",
                "exchangeable_qty": furniture_qty,
                "depot_qty": None,
                "owned": True if furniture_owned else None,
                "selected": False,
                "recommendation": "识别到已拥有" if furniture_owned else "家具拥有状态待核实",
            },
        )
    return result


def scan_activity_shop(
    account: AccountConfig,
    account_dir: Path,
    *,
    demo_mode: bool = False,
    use_device: bool = True,
) -> dict[str, Any]:
    """Scan live event shop via ADB+OCR and enrich each item with current depot inventory."""
    depot_counts = {} if demo_mode else _depot_count_map(account.id, account_dir)

    if not demo_mode and use_device:
        adapter = create_emulator_adapter(account.emulator)
        if adapter is not None and adapter.is_connected():
            try:
                img = adapter.capture_screen()
                scanned_at = datetime.now(UTC).isoformat()
                lines = run_windows_ocr(img)
                parsed = parse_activity_shop_from_ocr(lines, depot_counts)
                if parsed:
                    return {
                        "ok": True,
                        "source": "game_ocr",
                        "scanned_at": scanned_at,
                        "message": f"游戏画面识别到 {len(parsed)} 项商品，请核对数量。库存取自本地仓库导出。",
                        "items": parsed,
                    }
                return {
                    "ok": False,
                    "source": "game_ocr_empty",
                    "scanned_at": None,
                    "message": "模拟器已连接，但当前画面未识别到活动商店商品卡片。请先在游戏内打开活动商店界面后再点击扫描。",
                    "items": [],
                }
            except (EmulatorError, OSError) as exc:
                return {
                    "ok": False,
                    "source": "error",
                    "scanned_at": None,
                    "message": f"截屏识别失败，{exc}",
                    "items": [],
                }

    # Only demo mode may show sample shop quantities. Inventory alone says nothing
    # about current shop availability, purchase limits or furniture ownership.
    sample_catalog = [
        ("event_furniture", "活动限定家具（汇总）", "furniture", 1, False),
        ("7003", "寻访凭证", "ticket", 3, None),
        ("mod_unlock_token", "模组数据块", "mod", 2, None),
        ("30135", "D32钢", "T5", 2, None),
        ("30125", "双极纳米片", "T5", 2, None),
        ("30074", "白马醇", "T4", 5, None),
        ("30084", "三水锰矿", "T4", 5, None),
        ("30014", "提纯源岩", "T4", 5, None),
        ("2004", "高级作战记录", "record", 30, None),
        ("4001", "龙门币", "currency", 20, None),
    ]
    rows: list[dict[str, Any]] = []
    for item_id, name, cat, qty, owned in sample_catalog:
        depot_qty = None if cat == "furniture" else depot_counts.get(name)
        rows.append(
            {
                "id": item_id,
                "name": name,
                "category": cat,
                "exchangeable_qty": qty if demo_mode else None,
                "depot_qty": depot_qty,
                "owned": owned if demo_mode else None,
                "selected": False,
                "recommendation": "演示商品" if demo_mode else "请核对游戏内商店",
            }
        )
    return {
        "ok": True,
        "source": "demo" if demo_mode else "depot_preview",
        "scanned_at": None,
        "message": (
            "演示商品和数量仅供预览，未读取账号库存。"
            if demo_mode
            else "商品为示例模板，未识别游戏商店。仅显示本地仓库导出中有记录的库存。"
        ),
        "items": rows,
    }
