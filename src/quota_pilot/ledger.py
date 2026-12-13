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
_EPS = 1e-9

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

-- v0.3 免费额度雷达卡：12 字段，数据全部人工录入
CREATE TABLE IF NOT EXISTS radar_card (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    name           TEXT NOT NULL,
    category       TEXT NOT NULL DEFAULT '其他',
    free_content   TEXT NOT NULL DEFAULT '未知',
    claim_method   TEXT NOT NULL DEFAULT '未知',
    region         TEXT NOT NULL DEFAULT '未知',
    kyc            TEXT NOT NULL DEFAULT '未知',
    expires_at     TEXT,
    claim_status   TEXT NOT NULL DEFAULT '未领',
    verify_result  TEXT NOT NULL DEFAULT '待验证',
    verified_at    TEXT,
    url            TEXT NOT NULL DEFAULT '未知',
    notes          TEXT NOT NULL DEFAULT '未知',
    link_model     TEXT,
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_radar_expires ON radar_card(expires_at);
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
    active_allocated: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "unit": self.unit,
            "allocated": round(self.allocated, 4),
            "active_allocated": round(self.active_allocated, 4),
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


RADAR_CATEGORIES = ("api_quota", "云算力", "会员体验", "其他")
RADAR_CLAIM_STATUSES = ("未领", "已领", "已过期", "已失效")
RADAR_VERIFY_RESULTS = ("真能领", "已失效", "待验证")

# 英文别名 → 规范值（大小写不敏感）：真用户手写 YAML 时英文写法同样接受。
RADAR_ENUM_ALIASES: dict[str, dict[str, str]] = {
    "category": {
        "api": "api_quota", "api_quota": "api_quota", "quota": "api_quota",
        "cloud": "云算力", "compute": "云算力", "gpu": "云算力",
        "membership": "会员体验", "trial": "会员体验", "subscription": "会员体验",
        "other": "其他", "misc": "其他",
    },
    "claim_status": {
        "unclaimed": "未领", "pending": "未领",
        "claimed": "已领", "done": "已领",
        "expired": "已过期",
        "invalid": "已失效", "dead": "已失效",
    },
    "verify_result": {
        "ok": "真能领", "verified": "真能领", "works": "真能领", "available": "真能领",
        "failed": "已失效", "invalid": "已失效", "dead": "已失效",
        "pending": "待验证", "unverified": "待验证", "partial": "待验证", "unknown": "待验证",
    },
}

RADAR_ENUMS: dict[str, tuple[str, ...]] = {
    "category": RADAR_CATEGORIES,
    "claim_status": RADAR_CLAIM_STATUSES,
    "verify_result": RADAR_VERIFY_RESULTS,
}


def canonical_radar_enum(field: str, value: Any) -> str | None:
    """把枚举写法归一到规范值：规范值原样返回，英文别名映射，认不出返回 None。"""
    text = str(value or "").strip()
    allowed = RADAR_ENUMS[field]
    if text in allowed:
        return text
    return RADAR_ENUM_ALIASES[field].get(text.lower())


def radar_enum_error(field: str, value: Any) -> str:
    allowed = RADAR_ENUMS[field]
    aliases = "/".join(sorted(RADAR_ENUM_ALIASES[field]))
    return f"{field} 取值 {value} 不合法，只能是：{'/'.join(allowed)}（英文别名也可：{aliases}）"
RADAR_UNKNOWN = "未知"


@dataclass
class RadarCard:
    """一张免费额度雷达卡（12 字段）。"""

    name: str
    category: str = "其他"
    free_content: str = "未知"
    claim_method: str = "未知"
    region: str = "未知"
    kyc: str = "未知"
    expires_at: str | None = None
    claim_status: str = "未领"
    verify_result: str = "待验证"
    verified_at: str | None = None
    url: str = "未知"
    notes: str = "未知"
    link_model: str | None = None
    created_at: str | None = None
    id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "free_content": self.free_content,
            "claim_method": self.claim_method,
            "region": self.region,
            "kyc": self.kyc,
            "expires_at": self.expires_at,
            "claim_status": self.claim_status,
            "verify_result": self.verify_result,
            "verified_at": self.verified_at,
            "url": self.url,
            "notes": self.notes,
            "link_model": self.link_model,
            "created_at": self.created_at,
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
                    to_iso(granted_at),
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

    def set_import_usage(self, provider: str, model: str, amount: float, unit: str = "tokens") -> None:
        """初始用量 upsert：重复 init 替换旧的 import 记录，不追加翻倍。"""
        with self.connect() as conn:
            conn.execute(
                "DELETE FROM usage_events WHERE provider=? AND model=? AND source='import'",
                (provider, model),
            )
        if amount:
            self.add_usage(
                provider, model, float(amount), unit=unit, source="import",
                meta={"note": "初始用量（来自 grants.yaml）"},
            )

    def clear_ledger(self) -> None:
        """--replace 清空重来：删额度/用量/状态/价格，雷达卡保留。"""
        self.init_schema()
        with self.connect() as conn:
            for table in ("grants", "usage_events", "model_state", "pricing"):
                conn.execute(f"DELETE FROM {table}")

    def snapshot(self, dest: str | Path) -> Path:
        """把当前台账一致地备份到 dest（走 sqlite backup，WAL 里的已提交数据也会带上）。"""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            dest.unlink()
        src = self.connect()
        try:
            dst = sqlite3.connect(str(dest))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        return dest

    def restore(self, source: str | Path) -> None:
        """用 snapshot() 的备份整体替换当前台账，用于 --replace 失败回滚。

        走 sqlite backup 反向写回，不在文件系统层面覆盖数据库：Windows 上 WAL/SHM
        可能仍被占用，直接删文件会失败，而 backup 是数据库层的原子覆盖。
        """
        source = Path(source)
        dst = self.connect()
        try:
            src = sqlite3.connect(str(source))
            try:
                src.backup(dst)
            finally:
                src.close()
        finally:
            dst.close()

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
                usage_rows = conn.execute(
                    "SELECT * FROM usage_events WHERE provider=? AND model=? ORDER BY ts ASC, id ASC",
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
                unit_grants = [g for g in grant_rows if g["unit"] == unit]
                # 时间窗核销：用量只扣事件发生时有效的批次（最早到期优先）；
                # 过期后发生的用量不能冲抵已过期批次。
                # granted_at 为 NULL 表示"没有下界"，所以先记账后补录额度也能扣到。
                # 负向用量（reconcile 下调）按相反顺序回补事件发生时有效的批次，
                # 保证 remaining 随 used 一起回升，而不是把额度还进已过期批次。
                caps = [float(g["amount"]) for g in unit_grants]
                balances = list(caps)
                windows = [
                    (parse_iso(g["granted_at"]), parse_iso(g["expires_at"]))
                    for g in unit_grants
                ]
                for ev in usage_rows:
                    if ev["unit"] != unit:
                        continue
                    ts = parse_iso(ev["ts"]) or now
                    left = float(ev["amount"])
                    if left > 0:
                        for i, (granted, expires) in enumerate(windows):
                            if left <= _EPS:
                                break
                            if granted and ts < granted:
                                continue
                            if expires and ts > expires:
                                continue
                            take = min(balances[i], left)
                            balances[i] -= take
                            left -= take
                    elif left < 0:
                        need = -left
                        for i in range(len(windows) - 1, -1, -1):
                            if need <= _EPS:
                                break
                            granted, expires = windows[i]
                            if granted and ts < granted:
                                continue
                            if expires and ts > expires:
                                continue
                            room = caps[i] - balances[i]
                            if room <= 0:
                                continue
                            back = min(room, need)
                            balances[i] += back
                            need -= back
                active_allocated = sum(
                    cap for cap, (_, expires) in zip(caps, windows)
                    if expires is None or expires >= now
                )
                remaining = sum(
                    bal for bal, (_, expires) in zip(balances, windows)
                    if expires is None or expires >= now
                )
                remaining = max(0.0, remaining)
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
                        used_ratio=((active_allocated - remaining) / active_allocated) if active_allocated > 0 else 0.0,
                        expires_at=next_expiry.isoformat(timespec="seconds") if next_expiry else None,
                        days_left=days_left,
                        state=state,
                        tasks=self.tasks_for(provider, model),
                        last_grant_note=note,
                        estimated_used=self.estimated_total(provider, model, unit),
                        source=source,
                        active_allocated=active_allocated,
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

    # ---- 免费额度雷达卡（v0.3）：数据全靠人工录入，不抓取、不自动领取 ----
    def add_card(self, card: dict[str, Any]) -> int:
        """建卡：name 必填，其余缺省补「待验证 / 未知」，枚举越界直接报错。"""
        data = dict(card)
        name = str(data.get("name") or "").strip()
        if not name:
            raise ValueError("缺少必填字段：name（名称）")
        errors: list[str] = []
        enums: dict[str, str] = {}
        for field, default in (("category", "其他"), ("claim_status", "未领"), ("verify_result", "待验证")):
            raw = str(data.get(field) or default)
            canon = canonical_radar_enum(field, raw)
            if canon is None:
                errors.append(radar_enum_error(field, raw))
            else:
                enums[field] = canon
        if errors:
            raise ValueError("雷达卡校验失败：" + "；".join(errors))
        category = enums["category"]
        claim_status = enums["claim_status"]
        verify_result = enums["verify_result"]
        created_at = str(data.get("created_at") or to_iso(utcnow()))
        values = (
            name,
            category,
            str(data.get("free_content") or RADAR_UNKNOWN),
            str(data.get("claim_method") or RADAR_UNKNOWN),
            str(data.get("region") or RADAR_UNKNOWN),
            str(data.get("kyc") or RADAR_UNKNOWN),
            str(data.get("expires_at") or "") or None,
            claim_status,
            verify_result,
            str(data.get("verified_at") or "") or None,
            str(data.get("url") or RADAR_UNKNOWN),
            str(data.get("notes") or RADAR_UNKNOWN),
            str(data.get("link_model") or "") or None,
            created_at,
        )
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO radar_card (name, category, free_content, claim_method, region, kyc, "
                "expires_at, claim_status, verify_result, verified_at, url, notes, link_model, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                values,
            )
            return int(cur.lastrowid)

    def get_card(self, card_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM radar_card WHERE id = ?", (int(card_id),)).fetchone()
        return dict(row) if row is not None else None

    def list_cards(self) -> list[dict[str, Any]]:
        """按到期日升序；到期日为空的排最后。"""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM radar_card "
                "ORDER BY (expires_at IS NULL OR expires_at = ''), expires_at ASC, id ASC"
            ).fetchall()
        return [dict(row) for row in rows]

    def update_verify(self, card_id: int, result: str, ts: Any = None) -> dict[str, Any]:
        """更新验证结果与最后验证时间（默认现在）。"""
        canon = canonical_radar_enum("verify_result", result)
        if canon is None:
            raise ValueError(radar_enum_error("verify_result", result))
        result = canon
        stamp = to_iso(ts) if ts is not None else to_iso(utcnow())
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE radar_card SET verify_result = ?, verified_at = ? WHERE id = ?",
                (result, stamp, int(card_id)),
            )
        if not cur.rowcount:
            raise LookupError("没有 id=" + str(card_id) + " 的雷达卡")
        return self.get_card(card_id) or {}

    def mark_claimed(self, card_id: int, provider: str | None = None, model: str | None = None) -> dict[str, Any]:
        """标已领；给了 provider/model 就记下关联模型，status 里回显雷达来源。"""
        link = provider + "/" + model if provider and model else None
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE radar_card SET claim_status = '已领', link_model = COALESCE(?, link_model) "
                "WHERE id = ?",
                (link, int(card_id)),
            )
        if not cur.rowcount:
            raise LookupError("没有 id=" + str(card_id) + " 的雷达卡")
        return self.get_card(card_id) or {}

    def refresh_status(self, as_of: Any = None) -> int:
        """把已过期的卡写库标成「已过期」（不删卡），返回改动条数。"""
        now = to_iso(as_of) if as_of is not None else to_iso(utcnow())
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE radar_card SET claim_status = '已过期' "
                "WHERE claim_status <> '已过期' AND expires_at IS NOT NULL "
                "AND expires_at <> '' AND expires_at < ?",
                (now,),
            )
            return int(cur.rowcount or 0)

    def card_links(self) -> dict[tuple[str, str], str]:
        """(provider, model) -> 雷达卡名，用于 status 标注额度来源。"""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT name, link_model FROM radar_card "
                "WHERE link_model IS NOT NULL AND link_model <> ''"
            ).fetchall()
        out: dict[tuple[str, str], str] = {}
        for row in rows:
            link = str(row["link_model"])
            if "/" not in link:
                continue
            provider, model = link.split("/", 1)
            out[(provider, model)] = str(row["name"])
        return out
