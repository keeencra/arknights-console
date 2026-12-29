"""Optional Beijing wall-clock minutes shared by both cultivation plans."""

import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict, field_validator, model_serializer


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    deadline: str | None = None

    @field_validator("deadline")
    @classmethod
    def valid_minute(cls, value):
        if value is not None:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}", value):
                raise ValueError("培养截止时间请用北京时间 YYYY-MM-DDTHH:mm。")
            try:
                datetime.fromisoformat(value)
            except ValueError as exc:
                raise ValueError("培养截止日期或时间无效。") from exc
        return value

    @model_serializer(mode="wrap")
    def serialize_target(self, handler):
        # Existing plan digests include the exact JSON, including other nullable fields.
        data = handler(self)
        if self.deadline is None:
            data.pop("deadline", None)
        return data


def key(row) -> tuple[int, str]:
    """Strict fixed-width local dates sort chronologically. Stable ties keep plan order."""
    if isinstance(row, dict):
        return row["priority"], row.get("deadline") or "~"
    return row.priority, row.deadline or "~"


def fields(deadline: str | None) -> dict[str, str]:
    return {"deadline": deadline} if deadline is not None else {}


def label(job: dict) -> str:
    priority = f"P{job['priority']}"
    if stamp := job.get("deadline"):
        return f"{priority} · 北京时间 {stamp.replace('T', ' ')} 截止"
    return priority
