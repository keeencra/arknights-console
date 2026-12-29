"""Durable, single-use claims for game actions. A crash never releases a claim."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import unicodedata
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.automation import (
    cert_policy,
    daily_policy,
    growth_calendar,
    growth_special,
    material_policy,
    module_policy,
    opening_cache,
    operator_policy,
)
from core.automation.safety import SafetyViolationError
from core.config import AccountConfig
from core.planners.monthly_card import BEIJING_TZ, game_date

REWARD_TARGETS = {
    "claim_signin": "每日签到",
    "claim_mail": "邮件附件",
    "claim_daily": "日常任务",
    "claim_weekly": "周常任务",
    "claim_event": "活动任务",
}


def identity(account: AccountConfig) -> str:
    return f"{account.server.value}:{account.autopilot.expected_uid}"


def game_label(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).upper().split())


@contextmanager
def exclusive_run(accounts: list[AccountConfig], data_dir: Path) -> Iterator[None]:
    """Serialize clients targeting the same device, UID, MAA install or journal."""
    keys = {"data:" + str(data_dir.resolve()).casefold()}
    for account in accounts:
        keys.add("uid:" + identity(account))
        keys.add("serial:" + str(account.emulator.adb_endpoint).casefold())
        if account.maa_dir:
            keys.add("maa:" + str(Path(account.maa_dir).resolve()).casefold())
    directory = Path(tempfile.gettempdir()) / "arknights-console-device-locks"
    directory.mkdir(exist_ok=True)
    with ExitStack() as stack:
        for key in sorted(keys):
            lock = directory / (hashlib.sha256(key.encode()).hexdigest() + ".lock")
            stream = stack.enter_context(lock.open("a+b"))
            stream.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise SafetyViolationError("其他客户端正在使用该账号、设备或数据目录。") from exc
        yield


class Ledger:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.path = data_dir / "state" / "autopilot.sqlite3"

    @contextmanager
    def _open(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        uri = self.path.resolve().as_uri() + ("?mode=rwc" if write else "?mode=ro")
        db = sqlite3.connect(uri, uri=True, timeout=2)
        db.row_factory = sqlite3.Row
        try:
            with db:
                if write:
                    # A rejected first claim must not roll back the schema and leave an
                    # empty file that subsequent read-only previews cannot open.
                    db.execute("""CREATE TABLE IF NOT EXISTS actions(
                        id TEXT PRIMARY KEY, account_id TEXT, owner TEXT, step TEXT, target TEXT,
                        event TEXT, game_day TEXT, created_at TEXT, facts TEXT,
                        outcome TEXT NOT NULL, resolved_at TEXT, evidence TEXT)""")
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def pending(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        with self._open() as db:
            rows = db.execute("""SELECT id, account_id, owner, step, target, created_at, facts
                FROM actions WHERE outcome='pending' ORDER BY created_at""").fetchall()
        return [{**row, "facts": json.loads(row["facts"])} for row in rows]

    def rotation_checkpoint(self) -> tuple[str, int, int] | None:
        """The actions rowid watermark survives a crash between claim and task completion."""
        if not self.path.exists():
            return None
        with self._open() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rotation_checkpoint'").fetchone():
                return None
            row = db.execute("""SELECT doc, cursor, (SELECT count(*) FROM actions
                WHERE rowid>rotation_checkpoint.cursor) FROM rotation_checkpoint WHERE id=1""").fetchone()
            return tuple(row) if row else None

    def save_rotation_checkpoint(self, doc: str | None, cursor: int | None = None) -> int | None:
        with self._open(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS rotation_checkpoint(
                       id INTEGER PRIMARY KEY CHECK(id=1), doc TEXT NOT NULL, cursor INTEGER NOT NULL)""")
            db.execute("DELETE FROM rotation_checkpoint")
            if doc:
                if cursor is None:
                    cursor = db.execute("SELECT coalesce(max(rowid),0) FROM actions").fetchone()[0]
                db.execute("INSERT INTO rotation_checkpoint VALUES(1,?,?)", (doc, cursor))
            return cursor

    def review_outcomes(self, tokens: set[str]) -> dict[str, str]:
        """Read only manual conclusions, without exposing game evidence to the report."""
        if not tokens or not self.path.exists():
            return {}
        with self._open() as db:
            matches = {}
            for token in tokens:
                row = db.execute(
                    """SELECT outcome FROM actions WHERE id=?
                       AND outcome IN ('manual_applied','manual_not_applied')""", (token,)
                ).fetchone()
                if row:
                    matches[token] = row["outcome"]
            return matches

    def claim_rotation(self, slot: str, accounts: list[AccountConfig]) -> bool:
        """Under the device locks, reserve the whole time slot before waking any device."""
        with self._open(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS rotation_slots(
                owner TEXT, slot TEXT, PRIMARY KEY(owner, slot))""")
            owners = [identity(a) for a in accounts]
            if any(db.execute("SELECT 1 FROM rotation_slots WHERE owner=? AND slot=?",
                              (owner, slot)).fetchone() for owner in owners):
                return False
            db.executemany("INSERT INTO rotation_slots VALUES(?,?)", [(o, slot) for o in owners])
            return True

    def daily_usage(self, account: AccountConfig, day: str, now=None) -> dict:
        owner = identity(account)
        if not account.autopilot.expected_uid or not self.path.exists():
            return daily_policy.usage(None, owner, day, now)
        with self._open() as db:
            return daily_policy.usage(db, owner, day, now)

    def cert_usage(self, account: AccountConfig, period: str) -> dict:
        owner = identity(account)
        if not account.autopilot.expected_uid or not self.path.exists():
            return cert_policy.usage(None, owner, period)
        with self._open() as db:
            return cert_policy.usage(db, owner, period)

    def training_history(self, account, db=None, *, step="operator_training"):
        if not account.autopilot.expected_uid or not self.path.exists():
            return []
        if db is None:
            with self._open() as connection:
                return self.training_history(account, connection, step=step)
        return db.execute(
            """SELECT facts, evidence, outcome, resolved_at, target FROM actions
               WHERE owner=? AND step=? AND outcome IN ('verified','manual_applied')
               ORDER BY rowid""", (identity(account), step)
        ).fetchall()

    def material_scan(self, account: AccountConfig):
        if not account.autopilot.expected_uid or not self.path.exists():
            return None
        with self._open() as db:
            return material_policy.latest(db, identity(account))

    def penguin_notice(self, now, *, detail=False):
        from core.automation import penguin_cache

        if not self.path.exists():
            return penguin_cache.result(detail=detail)
        with self._open() as db:
            return penguin_cache.read(db, now, detail=detail)

    def growth_samples(self, owner, now):
        from core.automation import growth_feedback

        if not owner or not self.path.exists():
            return growth_feedback.Samples()
        with self._open() as db:
            return growth_feedback.read(db, owner, now)

    def growth_feedback(self, account, now):
        owner = identity(account) if account.autopilot.expected_uid else None
        return self.growth_samples(owner, now).summary()

    def growth_calendar_context(self, owner, now, p):
        from core.automation import growth_schedule

        if not owner or not self.path.exists():
            return growth_schedule.context(None, owner, now, p)
        with self._open() as db:
            return growth_schedule.context(db, owner, now, p)

    def observe_growth_room(self, account, kind, station, state, seconds=None, *, trainee=None, observed=None):
        from core.automation import rotation, work_history

        if not account.autopilot.expected_uid:
            return
        with self._open(write=True) as db:
            work_history.observe(db, identity(account), observed or rotation.utc_now(), kind, station, state,
                                 seconds, trainee=trainee)

    def observe_growth_energy(self, account, before, capacity, medicines=None):
        from core.automation import growth_energy, rotation

        if not account.autopilot.expected_uid:
            return
        with self._open(write=True) as db:
            growth_energy.save(db, identity(account), rotation.utc_now(), before, capacity, medicines)

    def attach_growth_drops(self, account, token, counts):
        from core.automation import growth_feedback, rotation

        with self._open(write=True) as db:
            return growth_feedback.attach(db, identity(account), token, counts, rotation.utc_now())

    def save_penguin_notice(self, now, rows, message):
        from core.automation import penguin_cache

        with self._open(write=True) as db:
            penguin_cache.save(db, now, rows, message)
            return penguin_cache.read(db, now)

    def activity_notice(self, now):
        from core.automation import activity_cache

        if not self.path.exists():
            return activity_cache.result()
        with self._open() as db:
            return activity_cache.read(db, now)

    def save_activity_notice(self, now, events, message):
        from core.automation import activity_cache

        with self._open(write=True) as db:
            activity_cache.save(db, now, events, message)
            return activity_cache.read(db, now)

    def opening_notice(self, now):
        if not self.path.exists():
            return opening_cache.result("empty")
        with self._open() as db:
            return opening_cache.read(db, now)

    def save_opening_notice(self, now, windows):
        with self._open(write=True) as db:
            opening_cache.save(db, now, windows)
            return opening_cache.read(db, now)

    def closed_resources(self, account, day):
        if not account.autopilot.expected_uid or not self.path.exists():
            return ()
        with self._open() as db:
            return growth_calendar.closed(db, identity(account), day)

    def record_closed(self, account, day, stage):
        if not account.autopilot.expected_uid:
            raise SafetyViolationError("未绑定仓库角色。")
        with self._open(write=True) as db:
            growth_calendar.mark_closed(db, identity(account), day, stage)

    def defer_offer(self, account, day, job, *, sold=False):
        if not account.autopilot.expected_uid or not account.autopilot.daily.growth_activity:
            raise SafetyViolationError("未绑定角色或未开启限时活动。")
        with self._open(write=True) as db:
            growth_calendar.defer_offer(db, identity(account), day, job, sold)

    def save_material_scan(self, account, day, digest, counts, choices, *, red_wait=None):
        if not account.autopilot.expected_uid:
            raise SafetyViolationError("未绑定仓库角色。")
        with self._open(write=True) as db:
            return material_policy.save_scan(db, identity(account), day, digest, counts, choices,
                                             red_wait=red_wait)

    def bind_currency_quote(self, account, facts, quote):
        """Attach one shop observation to this UID's still unused warehouse scan."""
        owner = identity(account)
        with self._open(write=True) as db:
            if not account.autopilot.expected_uid or db.execute(
                "SELECT 1 FROM actions WHERE outcome='pending'"
            ).fetchone():
                raise SafetyViolationError("角色未绑定或有待核实操作，不能登记报价。")
            material_policy.require_scan(db, owner, facts["game_day"], facts["templates"], facts["scan"])
            db.execute("""CREATE TABLE IF NOT EXISTS currency_quote(
                owner TEXT PRIMARY KEY, scan TEXT NOT NULL, details TEXT NOT NULL)""")
            if db.execute("SELECT 1 FROM currency_quote WHERE owner=? AND scan=?",
                          (owner, facts["scan"])).fetchone():
                raise SafetyViolationError("本次库存已有报价，请重新核对。")
            db.execute("INSERT OR REPLACE INTO currency_quote VALUES(?,?,?)", (
                owner, facts["scan"], json.dumps([facts["job"], quote], sort_keys=True),
            ))

    def reward_receipts(self, account: AccountConfig, day: str) -> dict[str, dict]:
        """The same game character can be rebound to a different local profile."""
        if not account.autopilot.expected_uid or not self.path.exists():
            return {}
        with self._open() as db:
            rows = db.execute(
                """SELECT step, outcome, created_at, resolved_at FROM actions
                   WHERE owner=? AND game_day=? AND step GLOB 'claim_*'
                   AND (step!='claim_event' OR event=?)
                   AND outcome IN ('pending','verified','manual_applied')
                   ORDER BY created_at, rowid""",
                (identity(account), day, game_label(account.autopilot.reward_event.name)),
            ).fetchall()
        return {row["step"]: dict(row) for row in rows if row["step"] in REWARD_TARGETS}

    def sss_rewards(self, account: AccountConfig, start: datetime, now: datetime) -> dict | None:
        """Only one verified receipt can establish both current-period reward counters."""
        if not self.path.exists() or not account.autopilot.expected_uid:
            return None
        try:
            with self._open() as db:
                row = db.execute(
                    """SELECT evidence, resolved_at FROM actions
                    WHERE account_id=? AND owner=? AND step='sss_delegate' AND outcome='verified'
                    AND created_at >= ? AND resolved_at >= created_at AND resolved_at <= ?
                    ORDER BY resolved_at DESC, rowid DESC LIMIT 1""",
                    (account.id, identity(account), start.astimezone(UTC).isoformat(), now.astimezone(UTC).isoformat()),
                ).fetchone()
            if row:
                evidence = json.loads(row["evidence"])
                strip, device = evidence["strip"], evidence["device"]
                if type(strip) is int and type(device) is int and 0 <= strip <= 60 and 0 <= device <= 24:
                    return {"strip": strip, "device": device, "at": row["resolved_at"],
                            "complete": (strip, device) == (60, 24)}
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            return None
        return None

    def review(self, account: AccountConfig) -> dict[str, Any]:
        """Read submissions only. Never infer a settlement from a preview or a task log."""
        policy = account.autopilot
        result: dict[str, Any] = {"receipts": [], "stages": {}}
        if not self.path.exists() or not policy.expected_uid:
            return result
        args = (account.id, identity(account))
        with self._open() as db:
            rows = db.execute(
                """SELECT step,target,event,created_at,resolved_at,outcome,facts,evidence
                   FROM actions WHERE account_id=? AND owner=?
                   ORDER BY created_at DESC, rowid DESC LIMIT 50""", args
            ).fetchall()
            if policy.event_name and policy.event_stages:
                since = (datetime.fromisoformat(policy.event_rotation.starts_at).replace(tzinfo=BEIJING_TZ)
                         .astimezone(UTC).isoformat() if policy.event_rotation.enabled else "")
                stages = db.execute(
                    """SELECT target,outcome FROM actions WHERE account_id=? AND owner=?
                       AND event=? AND step='event_clear' AND created_at >= ?
                       ORDER BY created_at DESC, rowid DESC""",
                    (*args, game_label(policy.event_name), since),
                )
                for stage in stages:
                    if stage["target"] in policy.event_stages:
                        result["stages"].setdefault(stage["target"], stage["outcome"])
        for row in rows:
            receipt = dict(row)
            for key in ("facts", "evidence"):
                decoded = json.loads(receipt[key] or "{}")
                if not isinstance(decoded, dict):
                    raise TypeError("Invalid receipt")
                receipt[key] = {
                    k: v for k, v in decoded.items()
                    if k in {"before", "after", "cost", "quantity", "cards", "device", "strip", "stars",
                             "slot", "discount", "visit", "permits", "minutes", "rarity",
                             "money","income","count","placed","minutes_left","gain","weekly","cap",
                             "product_before", "product_after"}
                    and type(v) is int
                }
                if decoded.get("currency") in ("green", "yellow", "event", "credit"):
                    receipt[key]["currency"] = decoded["currency"]
                if row["step"] == "material_craft" and key == "facts" and decoded.get("category") in ("chip", "book"):
                    expected = 2 if decoded["category"] == "chip" else 1
                    if type(decoded.get("output")) is int and decoded["output"] == expected:
                        receipt[key].update(category=decoded["category"], output=expected)
                if row["step"] == "material_craft" and key == "facts" and "padding" in decoded:
                    from core.automation.workshop import valid_pad
                    from core.services import workshop_data

                    bill = workshop_data.recipe(row["target"]) or workshop_data.padding_recipe(
                        row["target"], decoded.get("parts"))
                    if bill and valid_pad(decoded, bill):
                        receipt[key].update(padding=decoded["padding"], parts=decoded["parts"])
                        if "category" in bill:
                            receipt[key].update(category="building", output=bill["output"])
                if row["step"] in ("base_collect", "base_drone"):
                    from core.automation import income_policy

                    if key == "facts" and income_policy._matches(row["step"], row["target"], decoded):
                        # The validator requires exactly the six public job fields.
                        receipt[key]["income_job"] = decoded["income_job"]
                    job = receipt["facts"].get("income_job")
                    if job and decoded.get("kind") == job["kind"]:
                        receipt[key]["kind"] = job["kind"]
                        field = {"produce": "queue", "harvest": "received", "orders": "gold_after"}.get(job["kind"])
                        if key == "evidence" and field and type(decoded.get(field)) is int:
                            receipt[key][field] = decoded[field]
                if row["step"] == "expiring_medicine" and isinstance(decoded.get("need"), dict):
                    receipt[key]["need"] = {
                        k: v for k, v in decoded["need"].items()
                        if (k in ("stage", "source") and isinstance(v, str))
                        or (k in ("gap", "reserve", "cost") and type(v) is int)
                    }
                if row["step"] == growth_special.STEP:
                    job = decoded.get("job", decoded)
                    if isinstance(job, dict) and job.get("kind") in growth_special.LABELS:
                        detail = {"kind": job["kind"], "name": row["target"]}
                        if decoded.get("action") == "farm":
                            detail["name"] = job["name"]
                            receipt[key].update(action="farm", stage=row["target"])
                            for field in ("gap", "balance"):
                                if type(decoded.get(field)) is int:
                                    receipt[key][field] = decoded[field]
                            receipt[key]["quote"] = {
                                k: v for k, v in decoded["quote"].items()
                                if k in ("balance", "pack", "stock", "price") and type(v) is int
                            }
                        for field in ("gap", "product_before", "station"):
                            if type(job.get(field)) is int:
                                detail[field] = job[field]
                        for field in ("event", "shop"):
                            if isinstance(job.get(field), str) and job[field]:
                                detail[field] = job[field]
                        if key == "facts":
                            receipt[key]["job"] = detail
                        else:
                            receipt[key].update(detail)
                if row["step"] == "module_training":
                    if decoded.get("kind") in ("chapter","prerequisite","story","form","restore"):
                        receipt[key]["kind"] = decoded["kind"]
                        if decoded.get("node_type") in ("tutorial", "fixed", "battle"):
                            receipt[key]["node_type"] = decoded["node_type"]
                        if decoded.get("unlock_role") in ("MEDIC", "WARRIOR"):
                            receipt[key]["unlock_role"] = decoded["unlock_role"]
                        for flag in ("cross", "unlocked"):
                            if decoded.get(flag) is True:
                                receipt[key][flag] = True
                        for role in ("from_role","to_role"):
                            if decoded.get(role) in ("WARRIOR","MEDIC","CASTER"):
                                receipt[key][role] = decoded[role]
                        if type(decoded.get("sanity")) is int:
                            receipt[key]["sanity"] = decoded["sanity"]
                    job = decoded.get("copilot")
                    if isinstance(job, dict) and type(job.get("id")) is int:
                        if job["id"] > 0:
                            receipt[key]["job_id"] = job["id"]
                        if job.get("generated") is True:
                            receipt[key]["generated"] = True
                        if job.get("complex") is True:
                            receipt[key]["complex"] = True
                            if job.get("plan", {}).get("live"):
                                receipt[key]["live"] = True
                            if job.get("deployment") in ("balanced", "defense", "rush"):
                                receipt[key]["deployment"] = job["deployment"]
                            for field in ("variant", "waves", "routes", "enemy_total"):
                                if type(job.get(field)) is int:
                                    receipt[key][field] = job[field]
                        if isinstance(job.get("support"), str) and 0 < len(job["support"]) <= 40:
                            receipt[key]["support"] = job["support"]
                        pairs = job.get("replacements")
                        if isinstance(pairs, list) and 0 < len(pairs) <= 6 and all(
                            isinstance(pair, list) and len(pair) == 2
                            and all(isinstance(n, str) and 0 < len(n) <= 40 for n in pair)
                            for pair in pairs
                        ):
                            receipt[key]["replacements"] = pairs
                    if type(decoded.get("attempt")) is int:
                        receipt[key]["attempt"]=decoded["attempt"]
                    if key == "evidence" and isinstance(decoded.get("live"), dict):
                        fields = ("frames", "kills", "life", "deployments", "skills", "adjustments", "rescues")
                        if all(type(decoded["live"].get(n)) is int for n in fields):
                            receipt[key]["live"] = {n: decoded["live"][n] for n in fields}
                            tracking = ("tracked", "warnings", "interceptions", "repositions")
                            if all(type(decoded["live"].get(n)) is int for n in tracking):
                                receipt[key]["live"].update({n: decoded["live"][n] for n in tracking})
                                for field in ("barless_tracks", "camera_pans", "camera_locks", "pan_deployments", "pan_skill_checks"):
                                    if type(decoded["live"].get(field)) is int:
                                        receipt[key]["live"][field] = decoded["live"][field]
                            scenery = ("devices", "cards", "barrier_orders", "barriers")
                            if all(type(decoded["live"].get(n)) is int for n in scenery):
                                receipt[key]["live"].update({n: decoded["live"][n] for n in scenery})
                                if type(decoded["live"].get("assists")) is int:
                                    receipt[key]["live"]["assists"] = decoded["live"]["assists"]
                    if decoded.get("failure") in ("rejected","defeat"):
                        receipt[key]["failure"]=decoded["failure"]
                        if type(decoded.get("defeated_enemies")) is int:
                            receipt[key]["defeated_enemies"] = decoded["defeated_enemies"]
                    if decoded.get("recorded") is True:
                        receipt[key]["recorded"] = True
                        receipt[key]["replaced"] = decoded.get("replaced") is True
                if decoded.get("kind") in ("hire", "start", "shift", "orders", "harvest", "accelerate",
                                           "self","friends","insert","exchange"):
                    receipt[key]["kind"] = decoded["kind"]
                if row["step"] == "base_shift":
                    for field in ("before", "plan", "after"):
                        names = decoded.get(field)
                        if isinstance(names, list) and len(names) <= 5 and all(
                            isinstance(n, str) and 0 < len(n) <= 30 for n in names
                        ):
                            receipt[key][field] = names
                tags = decoded.get("tags")
                if row["step"] == "recruit" and isinstance(tags, list) and len(tags) <= 3 and all(
                    isinstance(tag, str) and 0 < len(tag) <= 12 for tag in tags
                ):
                    receipt[key]["tags"] = tags
            result["receipts"].append(receipt)
        return result

    def _shop_key(self, account: AccountConfig) -> tuple[str, ...]:
        p = account.autopilot
        return (identity(account), game_label(p.event_name),
                game_label(p.activity_shop_name or p.event_name),
                p.event_rotation.starts_at, p.event_rotation.shop_end)

    def mark_sold_out(self, account: AccountConfig) -> None:
        """Called only for a checked in-game banner and matching closing time."""
        with self._open(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS sold_out(
                owner TEXT, event TEXT, shop TEXT, start TEXT, expiry TEXT, observed TEXT,
                PRIMARY KEY(owner,event,shop,start,expiry))""")
            db.execute("INSERT OR REPLACE INTO sold_out VALUES(?,?,?,?,?,?)",
                       (*self._shop_key(account), datetime.now(UTC).isoformat()))

    def event_usage(self, account: AccountConfig) -> dict:
        """Count confirmed consumption, including reconciled submissions across slots/resumes."""
        usage = {"runs": 0, "spent": 0, "paid": [], "sold_out": False}
        if not self.path.exists():
            return usage
        with self._open() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sold_out'").fetchone():
                usage["sold_out"] = bool(db.execute(
                    "SELECT 1 FROM sold_out WHERE owner=? AND event=? AND shop=? AND start=? AND expiry=?",
                    self._shop_key(account),
                ).fetchone())
            for row in db.execute(
                """SELECT step,target,facts FROM actions WHERE owner=? AND game_day=?
                   AND outcome IN ('verified','manual_applied')
                   AND step IN ('event_farm','activity_shop_redeem')""",
                (identity(account), game_date()),
            ):
                if row["step"] == "event_farm":
                    usage["runs"] += 1
                else:
                    facts = json.loads(row["facts"])
                    if (not isinstance(facts, dict) or facts.get("currency") != "event"
                            or type(facts.get("cost")) is not int or facts["cost"] <= 0):
                        raise ValueError("无法核对本游戏日活动币支出。")
                    usage["spent"] += facts["cost"]
                    usage["paid"].append(game_label(row["target"]))
        return usage

    def _battle_history(self, account: AccountConfig, start: datetime | None = None,
                        synced: datetime | None = None) -> tuple[set[str], set[str], int]:
        done: set[str] = set()
        verified: set[str] = set()
        today = 0
        day = game_date()
        if self.path.exists():
            with self._open() as db:
                rows = db.execute(
                    """SELECT account_id,target,event,game_day,outcome,step,evidence,created_at,resolved_at FROM actions
                    WHERE owner=? AND step IN ('event_clear','event_farm')
                    AND outcome IN ('verified', 'manual_applied')""",
                    (identity(account),),
                ).fetchall()
            stale = False
            for row in rows:
                if row["game_day"] == day:
                    today += 1
                if game_label(row["event"]) == game_label(account.autopilot.event_name):
                    if start and datetime.fromisoformat(row["created_at"]) < start:
                        continue
                    done.add(row["target"])
                    if synced and (not row["resolved_at"] or datetime.fromisoformat(row["resolved_at"]) >= synced):
                        stale = True
                    if row["account_id"] != account.id or row["outcome"] != "verified":
                        continue
                    evidence = json.loads(row["evidence"])
                    if (isinstance(evidence, dict) and evidence.get("stage") == row["target"]
                            and evidence.get("stars") == 3 and evidence.get("difficulty") == "normal"):
                        verified.add(row["target"])
            if stale:
                verified.clear()
        return done, verified, today

    def farmable(self, account: AccountConfig, start: datetime | None = None,
                 synced: datetime | None = None) -> set[str]:
        _, verified, today = self._battle_history(account, start, synced)
        policy = account.autopilot
        if policy.event_clear_mode == "daily_cap" and today >= policy.max_auto_stages_per_day:
            return set()
        return {stage for stage in verified.intersection(policy.event_stages)
                if "-EX-" not in stage and "-S-" not in stage}

    def stages(self, account: AccountConfig, *, choose_one: bool = False,
               start: datetime | None = None, future: bool = False) -> list[str]:
        """An adaptive round may choose one confirmed candidate while daily capacity remains."""
        policy = account.autopilot
        stages = []
        for stage in dict.fromkeys(policy.event_stages):
            tier = "ex" if "-EX-" in stage else "s" if "-S-" in stage else "normal"
            if tier in policy.event_clear_tiers:
                stages.append(stage)
        done, _, today = self._battle_history(account, start)
        stages = [stage for stage in stages if stage not in done]
        if policy.event_clear_mode == "daily_cap" and not future:
            remaining = max(0, policy.max_auto_stages_per_day - today)
            if not choose_one or not remaining:
                stages = stages[:remaining]
        return stages

    def claim(self, account: AccountConfig, step: str, target: str, facts: dict[str, Any]) -> str:
        token = uuid4().hex
        with self._open(write=True) as db:
            if db.execute("SELECT 1 FROM actions WHERE outcome='pending'").fetchone():
                raise SafetyViolationError("上次提交结果待核实，已禁止重放。")
            day = game_date()
            if step == cert_policy.STEP and account.autopilot.cert_rotation:
                state = cert_policy.usage(db, identity(account), day[:7])
                cert_policy.authorize(account.autopilot, state, target, facts)
            if step in daily_policy.DAILY:
                usage = daily_policy.usage(db, identity(account), day)
                daily_policy.authorize(account.autopilot.daily, usage, day, step, target, facts)
                p = account.autopilot.daily
                if step in ("base_collect", "base_drone") and (p.growth_income or "income_job" in facts):
                    from core.automation import growth_income

                    growth_income.authorize(account, self.data_dir, db, identity(account), day, facts, usage)
                if step == "base_shift" and (p.growth_staff or p.growth_workshop or "staff" in facts):
                    from core.automation import growth_staffing

                    growth_staffing.authorize(account, self.data_dir, facts)
                if step == "expiring_medicine" and p.growth_sanity:
                    from core.automation import growth_medicine

                    growth_medicine.authorize(account, self.data_dir, db, identity(account), day, facts, usage)
                if p.growth_auto_train and step in (operator_policy.STEP, module_policy.STEP):
                    from core.automation import growth_training

                    growth_training.authorize(account, self.data_dir, db, step, facts)
                if step == operator_policy.STEP:
                    operator_policy.authorize(account, self.data_dir, db, target, facts)
                if step == module_policy.STEP:
                    module_policy.authorize(account, self.data_dir, db, target, facts)
                if step in (material_policy.CRAFT, growth_special.STEP) or (step == material_policy.FARM and p.by_demand()):
                    supply = choices = None
                    if p.uses_training():
                        from core.automation import depot, training_supply
                        try:
                            supply = training_supply.load(account, self.data_dir, db=db)
                            choices = material_policy.catalog(p, account.maa_dir, supply)
                            digest, _, _ = depot.inputs(account, step, choices, supply)
                        except (OSError, ValueError) as exc:
                            raise SafetyViolationError("无法重新核实培养计划。") from exc
                        if digest != facts.get("templates"):
                            raise SafetyViolationError("培养计划、练度或识别资源已变化。")
                        if p.growth_sanity:
                            from core.automation import growth_priority

                            report = growth_priority.authorize(p, db, identity(account), day, step, facts,
                                                               supply, choices, usage)
                            if p.growth_workshop and step == material_policy.CRAFT:
                                from core.automation import workshop_cycle

                                workshop_cycle.authorize(account, supply, report, facts)
                            if p.growth_penguin and (step == material_policy.FARM or
                                                     step == growth_special.STEP and facts.get("action") == "farm"):
                                from core.automation import growth_feedback

                                growth_feedback.bind(db, identity(account), token, step, target, facts, supply, report)
                    if step == growth_special.STEP:
                        try:
                            account.autopilot.check_growth_shop()
                        except ValueError as exc:
                            raise SafetyViolationError(str(exc)) from exc
                        growth_special.consume(db, identity(account), day, p, target, facts, supply,
                                               choices, usage["special"])
                    else:
                        material_policy.consume(db, identity(account), day, p, target, facts, supply,
                                                craft=step == material_policy.CRAFT, choices=choices,
                                                spent=usage["special"]["event"])
            event = game_label(account.autopilot.event_name)
            if step in REWARD_TARGETS:
                if facts.get("game_day") != day:
                    raise SafetyViolationError("领奖日期已变化，请重新演练。")
                if step == "claim_event":
                    event = game_label(account.autopilot.reward_event.name)
                    if not event or facts.get("event") != event:
                        raise SafetyViolationError("活动领奖与授权活动不符。")
                if db.execute(
                    """SELECT 1 FROM actions WHERE owner=? AND game_day=? AND step=?
                       AND (step!='claim_event' OR event=?)
                       AND outcome IN ('verified','manual_applied')""",
                    (identity(account), day, step, event),
                ).fetchone():
                    raise SafetyViolationError("本游戏日已领过该类奖励，禁止重复提交。")
            db.execute(
                """INSERT INTO actions(id, account_id, owner, step, target, event,
                game_day, created_at, facts, outcome) VALUES(?,?,?,?,?,?,?,?,?,'pending')""",
                (
                    token,
                    account.id,
                    identity(account),
                    step,
                    target,
                    event,
                    day,
                    datetime.now(UTC).isoformat(),
                    json.dumps(facts, ensure_ascii=False),
                ),
            )
            if step == "base_shift" and isinstance(facts.get("staff"), dict) and facts["staff"].get("kind") in (
                "workshop", "workshop_dorm", "workshop_return",
            ):
                from core.automation import workshop_journal

                workshop_journal.track(account, self.data_dir, db, token, facts)
            if step in ("base_collect", "base_shift") and account.autopilot.daily.growth_multi:
                from core.automation import production_journal

                production_journal.track(account, self.data_dir, db, token, step, facts)
        return token

    def close(self, token: str, outcome: str, evidence: dict[str, Any]) -> None:
        if outcome not in ("verified", "manual_applied", "manual_not_applied") or not evidence:
            raise SafetyViolationError("缺少必要的结果核验信息。")
        with self._open(write=True) as db:
            if outcome == "verified":
                workshop = db.execute(
                    """SELECT step,target,facts FROM actions WHERE id=? AND outcome='pending'
                       AND ((step='material_craft' AND json_type(facts,'$.worker')='object')
                       OR (step='base_shift' AND json_extract(facts,'$.staff.kind')
                           IN ('workshop','workshop_dorm','workshop_return')))""",
                    (token,),
                ).fetchone()
                if workshop and not daily_policy.settled(
                    workshop["step"], workshop["target"], json.loads(workshop["facts"]), evidence,
                ):
                    raise SafetyViolationError("加工站回执核对失败，保留待核实记录。")
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='production_edits'").fetchone():
                    edit = db.execute(
                        """SELECT step,target,facts FROM actions JOIN production_edits ON id=token
                           WHERE token=? AND outcome='pending'""", (token,),
                    ).fetchone()
                    if edit and not daily_policy.settled(edit["step"], edit["target"], json.loads(edit["facts"]), evidence):
                        raise SafetyViolationError("配方或班组回执不符，保留待核实记录。")
                pending = db.execute(
                    "SELECT target, facts, step, owner, game_day FROM actions "
                    "WHERE id=? AND step IN (?,?) AND outcome='pending'",
                    (token, growth_special.STEP, material_policy.FARM),
                ).fetchone()
                if pending:
                    facts = json.loads(pending["facts"])
                    if pending["step"] == growth_special.STEP and not growth_special.settled(
                        pending["target"], facts, evidence
                    ):
                        raise SafetyViolationError("专项补缺回执与提交不符，保留待核实记录。")
                    cid = facts.get("activity_id")
                    if facts.get("action") == "farm":
                        cid = facts["job"].get("activity", {}).get("id")
                    if cid:
                        growth_calendar.recheck_balance(db, pending["owner"], pending["game_day"], cid)
            row = db.execute(
                """UPDATE actions SET outcome=?, resolved_at=?, evidence=?
                WHERE id=? AND outcome='pending'""",
                (
                    outcome,
                    datetime.now(UTC).isoformat(),
                    json.dumps(evidence, ensure_ascii=False),
                    token,
                ),
            )
            if row.rowcount != 1:
                raise SafetyViolationError("待核实记录不存在或已经处理，请刷新。")
