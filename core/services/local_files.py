"""Path checks and atomic writes for client-owned records."""

import os
import tempfile
from pathlib import Path

from pydantic import BaseModel


def checked_path(root: Path, relative: str) -> Path:
    target = root
    for part in relative.split("/"):
        target = target / part
        if target.is_symlink() or target.is_junction():
            raise ValueError("拒绝链接或重定向目录")
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("路径越界")
    if target.is_file() and target.stat().st_nlink != 1:
        raise ValueError("拒绝硬链接")
    return target


def save_model(path: Path, book: BaseModel) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(book.model_dump_json().encode("utf-8"))
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
