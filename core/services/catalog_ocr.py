"""Find exact catalog names in a user-selected image without retaining a screenshot."""

from __future__ import annotations

import io
import subprocess
import threading
from collections import defaultdict

from PIL import Image

from core.automation.ledger import game_label
from core.automation.vision import run_windows_ocr
from core.services.game_progress import recognize

MAX_BYTES = 8 * 1024 * 1024
_ocr_lock = threading.Lock()


def match_names(items: list[dict], lines: list[dict]) -> dict:
    names = defaultdict(list)
    for item in items:
        name = game_label(item["name"])
        if len(name) >= 2 and not item.get("historical"):
            names[name].append(item["key"])
    hits = {game_label(line["text"]) for line in lines if isinstance(line.get("text"), str)}
    return {
        "matches": sorted(names[n][0] for n in hits if len(names.get(n, [])) == 1),
        "ambiguous": sum(len(names.get(n, [])) > 1 for n in hits),
    }


def inspect_image(items: list[dict], raw: bytes, *, progress: bool = False) -> dict:
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("请选择 8 MiB 以内的 PNG 或 JPEG 图片。")
    if not _ocr_lock.acquire(blocking=False):
        raise ValueError("正在识别其他图片，请稍后重试。")
    try:
        try:
            with Image.open(io.BytesIO(raw), formats=("PNG", "JPEG")) as image:
                if (
                    max(image.size) > 4096
                    or image.width * image.height > 10_000_000
                    or image.is_animated
                ):
                    raise ValueError("请选择长边不超过 4096 像素、总计不超过千万像素的单张图片。")
                with image.convert("RGB") as frame:
                    lines = run_windows_ocr(frame)
        except (
            OSError,
            Image.DecompressionBombError,
            subprocess.TimeoutExpired,
            SyntaxError,
        ) as exc:
            raise ValueError("本机无法识别此图片，请检查图片格式和 Windows 中文 OCR。") from exc
        if not lines:
            raise ValueError("未读到文字。请检查图片清晰度及 Windows 中文 OCR。")
        return recognize(lines) if progress else match_names(items, lines)
    finally:
        _ocr_lock.release()
