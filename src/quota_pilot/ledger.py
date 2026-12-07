"""SQLite 额度台账：grant（额度授予）+ usage_event（用量）+ model_state（耗尽标记）。"""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

UNITS = ("tokens", "images", "chars", "seconds", "requests")
DEFAULT_DB = "~/.quota-pilot/ledger.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS grants (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    provider    TEXT NOT NULL,
    model       TEXT NOT NULL,
    amount      REAL NOT NULL,
    unit        TEXT NOT NULL DEFAULT 'tokens',
    granted_at  TEXT,
    expires_at  TEXT,
    note        TEXT
);
CREATE TABLE IF NOT EXISTS usage_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    provider    TEXT NOT NULL,
    model       TEXT NOT NULL,
    amount      REAL NOT NULL,
    unit        TEXT NOT NULL DEFAULT 'tokens',
    source      TEXT NOT NULL DEFAULT 'manual',
    estimated   INTEGER NOT NULL DEFAULT 0,
    meta        TEXT
);
CREATE TABLE IF NOT EXISTS model_state (
    provider        TEXT NOT NULL,
    model           TEXT NOT NULL,
    exhausted       INTEGER NOT NULL DEFAULT 0,
    exhausted_at    TEXT,
    exhausted_reason TEXT,
    probed_at       TEXT,
    reconciled_at   TEXT,
    tasks           TEXT,
    PRIMARY KEY (provider, model)
);
CREATE TABLE IF NOT EXISTS pricing (
    provider        TEXT NOT NULL,
    model           TEXT NOT NULL,
    tasks           TEXT,
    input_per_1k    REAL,
    output_per_1k   REAL,
    currency        TEXT DEFAULT 'CNY',
    note            TEXT,
    PRIMARY KEY (provider, model)
);
CREATE INDEX IF NOT EXISTS idx_grants_model ON grants(provider, model);
CREATE INDEX IF NOT EXISTS idx_usage_model ON usage_events(provider, model);
"""


def default_db_path() -> Path:
    raw = os.environ.get("QUOTA_PILOT_DB") or DEFAULT_DB
    return Path(os.path.expanduser(raw))


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def to_iso(value: Any) -> str | None:
    """把 YAML 里的 date/datetime/str 归一成 ISO 字符串。日期补到当天 23:59:59，表示"当天仍可用"。"""
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=dt.timezone.utc)
        return value.isoformat(timespec="seconds")
    if isinstance(value, dt.date):
        return value.isoformat() + "T23:59:59"
    text = str(value).strip()
    if not text:
        return None
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return text + "T23:59:59"
    return text


def parse_iso(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed


@dataclass
class Grant:
    provider: str
    model: str
    amount: float
    unit: str = "tokens"
    granted_at: str | None = None
    expires_at: str | None = None
    note: str | None = None
    id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "provider": self.provider,
            "model": self.model,
            "amount": self.amount,
            "unit": self.unit,
            "granted_at": self.granted_at,
            "expires_at": self.expires_at,
            "note": self.note,
        }


@dataclass
class ModelStatus:
    provider: str
    model: str
    unit: str
    allocated: float
    used: float
    remaining: float
    used_ratio: float
    expires_at: str | None
    days_left: int | None
    state: str
    tasks: list[str] = field(default_factory=list)
    last_grant_note: str | None = None
    estimated_used: float = 0.0
    source: str = "ledger"

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "unit": self.unit,
            "allocated": round(self.allocated, 4),
            "used": round(self.used, 4),
            "remaining": round(self.remaining, 4),
            "used_ratio": round(self.used_ratio, 4),
            "expires_at": self.expires_at,
            "days_left": self.days_left,
            "state": self.state,
            "tasks": self.tasks,
            "last_grant_note": self.last_grant_note,
            "estimated_used": round(self.estimated_used, 4),
            "source": self.source,
        }


class Ledger:
    """额度台账。每次操作独立建立连接，线程安全（代理多线程记账也安全）。"""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(os.path.expanduser(str(path))) if path else default_db_path()

    # ---------- 基础设施 ----------
    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """v0.1 的库直接升级：缺列就补，不动已有数据。"""
        wanted = {
            "usage_events": {"estimated": "INTEGER NOT NULL DEFAULT 0"},
            "model_state": {"probed_at": "TEXT", "reconciled_at": "TEXT"},
        }
        for table, columns in wanted.items():
            have = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            for name, ddl in columns.items():
                if name not in have:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    def exists(self) -> bool:
        return self.path.exists()

    # ---------- 写入 ----------
    def add_grant(
        self,
        provider: str,
        model: str,
        amount: float,
        unit: str = "tokens",
        granted_at: Any = None,
        expires_at: Any = None,
        note: str | None = None,
    ) -> int:
        if unit not in UNITS:
            raise ValueError(f"unsupported unit: {unit}")
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO grants (provider, model, amount, unit, granted_at, expires_at, note)"
                " VALUES (?,?,?,?,?,?,?)",
                (
                    provider,
                    model,
                    float(amount),
                    unit,
                    to_iso(granted_at) or utcnow().isoformat(timespec="seconds"),
                    to_iso(expires_at),
                    note,
                ),
            )
            return int(cur.lastrowid)

    def add_usage(
        self,
        provider: str,
        model: str,
        amount: float,
        unit: str = "tokens",
        source: str = "manual",
        meta: dict[str, Any] | None = None,
        ts: Any = None,
        estimated: bool = False,
    ) -> int:
        if unit not in UNITS:
            raise ValueError(f"unsupported unit: {unit}")
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO usage_events (ts, provider, model, amount, unit, source, estimated, meta)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (
                    to_iso(ts) or utcnow().isoformat(timespec="seconds"),
                    provider,
                    model,
                    float(amount),
                    unit,
                    source,
                    1 if estimated else 0,
                    json.dumps(meta, ensure_ascii=False) if meta else None,
                ),
            )
            return int(cur.lastrowid)

    def grant_duplicate_exists(self, grant: Grant) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM grants WHERE provider=? AND model=? AND amount=? AND unit=?"
                " AND IFNULL(expires_at,'')=IFNULL(?,'') LIMIT 1",
                (grant.provider, grant.model, float(grant.amount), grant.unit, grant.expires_at),
            ).fetchone()
        return row is not None

    def set_tasks(self, provider: str, model: str, tasks: Iterable[str]) -> None:
        payload = ",".join(sorted({str(t).strip() for t in tasks if str(t).strip()}))
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO model_state (provider, model, tasks) VALUES (?,?,?)"
                " ON CONFLICT(provider, model) DO UPDATE SET tasks=excluded.tasks",
                (provider, model, payload or None),
            )

    def set_pricing(
        self,
        provider: str,
        model: str,
        input_per_1k: float | None,
        output_per_1k: float | None,
        tasks: Iterable[str] | None = None,
        currency: str = "CNY",
        note: str | None = None,
    ) -> None:
        payload = ",".join(sorted({str(t).strip() for t in (tasks or []) if str(t).strip()}))
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO pricing (provider, model, tasks, input_per_1k, output_per_1k, currency, note)"
                " VALUES (?,?,?,?,?,?,?) ON CONFLICT(provider, model) DO UPDATE SET"
                " tasks=excluded.tasks, input_per_1k=excluded.input_per_1k,"
                " output_per_1k=excluded.output_per_1k, currency=excluded.currency, note=excluded.note",
                (provider, model, payload or None, input_per_1k, output_per_1k, currency, note),
            )

    def mark_exhausted(self, provider: str, model: str, exhausted: bool = True, reason: str | None = None) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO model_state (provider, model, exhausted, exhausted_at, exhausted_reason)"
                " VALUES (?,?,?,?,?) ON CONFLICT(provider, model) DO UPDATE SET"
                " exhausted=excluded.exhausted, exhausted_at=excluded.exhausted_at,"
                " exhausted_reason=COALESCE(excluded.exhausted_reason, model_state.exhausted_reason)",
                (
                    provider,
                    model,
                    1 if exhausted else 0,
                    utcnow().isoformat(timespec="seconds") if exhausted else None,
                    reason,
                ),
            )

    def _stamp(self, column: str, provider: str, model: str, at: Any = None) -> None:
        if column not in ("probed_at", "reconciled_at"):
            raise ValueError(f"bad stamp column: {column}")
        stamp = to_iso(at) or utcnow().isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute(
                f"INSERT INTO model_state (provider, model, {column}) VALUES (?,?,?)"
                f" ON CONFLICT(provider, model) DO UPDATE SET {column}=excluded.{column}",
                (provider, model, stamp),
            )

    def mark_probed(self, provider: str, model: str, at: Any = None) -> None:
        """探测确认过这个模型的存活状态，状态来源升级为 probed。"""
        self._stamp("probed_at", provider, model, at)

    def mark_reconciled(self, provider: str, model: str, at: Any = None) -> None:
        """和控制台数字对过账，状态来源升级为 reconciled。"""
        self._stamp("reconciled_at", provider, model, at)

    def stamps(self, provider: str, model: str) -> dict[str, str | None]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT probed_at, reconciled_at FROM model_state WHERE provider=? AND model=?",
                (provider, model),
            ).fetchone()
        if not row:
            return {"probed_at": None, "reconciled_at": None}
        return {"probed_at": row["probed_at"], "reconciled_at": row["reconciled_at"]}

    # ---------- 查询 ----------
    def is_exhausted(self, provider: str, model: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT exhausted FROM model_state WHERE provider=? AND model=?", (provider, model)
            ).fetchone()
        return bool(row and row["exhausted"])

    def tasks_for(self, provider: str, model: str) -> list[str]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT tasks FROM model_state WHERE provider=? AND model=?", (provider, model)
            ).fetchone()
        if not row or not row["tasks"]:
            return []
        return [t for t in row["tasks"].split(",") if t]

    def usage_total(self, provider: str, model: str, unit: str | None = None) -> float:
        sql = "SELECT COALESCE(SUM(amount),0) AS total FROM usage_events WHERE provider=? AND model=?"
        args: list[Any] = [provider, model]
        if unit:
            sql += " AND unit=?"
            args.append(unit)
        with self.connect() as conn:
            return float(conn.execute(sql, args).fetchone()["total"])

    def estimated_total(self, provider: str, model: str, unit: str | None = None) -> float:
        sql = ("SELECT COALESCE(SUM(amount),0) AS total FROM usage_events"
               " WHERE provider=? AND model=? AND estimated=1")
        args: list[Any] = [provider, model]
        if unit:
            sql += " AND unit=?"
            args.append(unit)
        with self.connect() as conn:
            return float(conn.execute(sql, args).fetchone()["total"])

    def grant_total(self, provider: str, model: str, unit: str | None = None) -> float:
        sql = "SELECT COALESCE(SUM(amount),0) AS total FROM grants WHERE provider=? AND model=?"
        args: list[Any] = [provider, model]
        if unit:
            sql += " AND unit=?"
            args.append(unit)
        with self.connect() as conn:
            return float(conn.execute(sql, args).fetchone()["total"])

    def usage_events(self, provider: str | None = None, model: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        sql = "SELECT * FROM usage_events WHERE 1=1"
        args: list[Any] = []
        if provider:
            sql += " AND provider=?"
            args.append(provider)
        if model:
            sql += " AND model=?"
            args.append(model)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

    @staticmethod
    def _source_of(stamps: dict[str, str | None]) -> str:
        """台账数字的可信度来源：对过账 > 探测过 > 纯本地记账。"""
        reconciled = stamps.get("reconciled_at")
        if reconciled:
            return f"reconciled@{reconciled[:16].replace('T', ' ')}"
        probed = stamps.get("probed_at")
        if probed:
            return f"probed@{probed[:16].replace('T', ' ')}"
        return "ledger"

    def _models(self) -> list[tuple[str, str]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT provider, model FROM grants UNION SELECT provider, model FROM usage_events"
                " UNION SELECT provider, model FROM model_state"
            ).fetchall()
        return [(r["provider"], r["model"]) for r in rows]

    def status(self, as_of: Any = None, include_empty: bool = True) -> list[ModelStatus]:
        now = parse_iso(to_iso(as_of)) or utcnow()
        result: list[ModelStatus] = []
        for provider, model in sorted(self._models()):
            with self.connect() as conn:
                unit_rows = conn.execute(
                    "SELECT unit, COALESCE(SUM(amount),0) AS total FROM grants WHERE provider=? AND model=?"
                    " GROUP BY unit",
                    (provider, model),
                ).fetchall()
                grant_rows = conn.execute(
                    "SELECT * FROM grants WHERE provider=? AND model=? ORDER BY IFNULL(expires_at,'9999') ASC",
                    (provider, model),
                ).fetchall()
            units = [r["unit"] for r in unit_rows] or ["tokens"]
            source = self._source_of(self.stamps(provider, model))
            for unit in units:
                allocated = float(
                    next((r["total"] for r in unit_rows if r["unit"] == unit), 0.0)
                )
                used = self.usage_total(provider, model, unit)
                if not include_empty and allocated == 0 and used == 0:
                    continue
                remaining = max(0.0, allocated - used)
                unit_grants = [g for g in grant_rows if g["unit"] == unit]
                future = [parse_iso(g["expires_at"]) for g in unit_grants if g["expires_at"]]
                future = [f for f in future if f and f >= now]
                all_expired = bool(unit_grants) and all(
                    (parse_iso(g["expires_at"]) is not None and parse_iso(g["expires_at"]) < now)
                    for g in unit_grants
                )
                next_expiry = min(future) if future else None
                days_left = (next_expiry - now).days if next_expiry else None
                if self.is_exhausted(provider, model):
                    state = "exhausted"
                elif all_expired:
                    state = "expired"
                elif not unit_grants:
                    state = "unknown"
                elif remaining <= 0:
                    state = "exhausted"
                else:
                    state = "active"
                note = None
                for g in unit_grants:
                    if g["note"]:
                        note = g["note"]
                        break
                result.append(
                    ModelStatus(
                        provider=provider,
                        model=model,
                        unit=unit,
                        allocated=allocated,
                        used=used,
                        remaining=remaining,
                        used_ratio=(used / allocated) if allocated > 0 else 0.0,
                        expires_at=next_expiry.isoformat(timespec="seconds") if next_expiry else None,
                        days_left=days_left,
                        state=state,
                        tasks=self.tasks_for(provider, model),
                        last_grant_note=note,
                        estimated_used=self.estimated_total(provider, model, unit),
                        source=source,
                    )
                )
        return result

    def expiring(self, days: int = 14, as_of: Any = None) -> list[dict[str, Any]]:
        now = parse_iso(to_iso(as_of)) or utcnow()
        horizon = now + dt.timedelta(days=int(days))
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM grants WHERE expires_at IS NOT NULL").fetchall()
        buckets: dict[tuple[str, str, str], dict[str, Any]] = {}
        for row in rows:
            exp = parse_iso(row["expires_at"])
            if not exp or exp < now or exp > horizon:
                continue
            key = (row["provider"], row["model"], row["unit"])
            bucket = buckets.setdefault(
                key,
                {
                    "provider": row["provider"],
                    "model": row["model"],
                    "unit": row["unit"],
                    "amount_expiring": 0.0,
                    "expires_at": exp.isoformat(timespec="seconds"),
                    "days_left": (exp - now).days,
                    "grants": 0,
                    "note": row["note"],
                    "remaining": 0.0,
                },
            )
            bucket["amount_expiring"] += float(row["amount"])
            bucket["grants"] += 1
            if exp < parse_iso(bucket["expires_at"]):
                bucket["expires_at"] = exp.isoformat(timespec="seconds")
                bucket["days_left"] = (exp - now).days
        for status in self.status(as_of=as_of):
            key = (status.provider, status.model, status.unit)
            if key in buckets:
                buckets[key]["remaining"] = round(status.remaining, 4)
                buckets[key]["state"] = status.state
        out = sorted(buckets.values(), key=lambda b: (b["days_left"], b["provider"], b["model"]))
        for item in out:
            item["amount_expiring"] = round(item["amount_expiring"], 4)
        return out

    def pricing_rows(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM pricing").fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["tasks"] = [t for t in (row["tasks"] or "").split(",") if t]
            out.append(item)
        return out
