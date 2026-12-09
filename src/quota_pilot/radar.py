"""免费额度雷达卡：12 字段模型、必填校验、到期分组、YAML 往返。

纪律：卡片数据全部来自人工录入（或核实后录入）；本模块不联网抓取、不自动领取。
缺省值一律写「待验证 / 未知」，不猜不编。
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any, Iterable

import yaml

from .ledger import utcnow

FIELD_LABELS: list[tuple[str, str]] = [
    ("name", "名称"),
    ("category", "类别"),
    ("free_content", "免费内容"),
    ("claim_method", "领取方式"),
    ("region", "地区限制"),
    ("kyc", "绑卡要求"),
    ("expires_at", "到期时间"),
    ("claim_status", "领取状态"),
    ("verify_result", "验证结果"),
    ("verified_at", "最后验证时间"),
    ("url", "链接"),
    ("notes", "备注"),
]
FIELD_KEYS: list[str] = [key for key, _ in FIELD_LABELS]
LABELS: dict[str, str] = dict(FIELD_LABELS)

CATEGORIES = ("api_quota", "云算力", "会员体验", "其他")
CLAIM_STATUSES = ("未领", "已领", "已过期", "已失效")
VERIFY_RESULTS = ("真能领", "已失效", "待验证")

UNKNOWN = "未知"
PENDING = "待验证"
SOON_DAYS = 7

DEFAULTS: dict[str, str] = {
    "category": "其他",
    "free_content": UNKNOWN,
    "claim_method": UNKNOWN,
    "region": UNKNOWN,
    "kyc": UNKNOWN,
    "expires_at": UNKNOWN,
    "claim_status": "未领",
    "verify_result": PENDING,
    "verified_at": UNKNOWN,
    "url": UNKNOWN,
    "notes": UNKNOWN,
}

ENUM_FIELDS: dict[str, tuple[str, ...]] = {
    "category": CATEGORIES,
    "claim_status": CLAIM_STATUSES,
    "verify_result": VERIFY_RESULTS,
}

EXPIRED_LABEL = "已过期"


class RadarCardError(ValueError):
    """卡片数据不合法：缺字段、枚举越界或文件读不了。"""


def _text(value: Any, default: str = UNKNOWN) -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def _value_of(card: Any, key: str) -> Any:
    if isinstance(card, dict):
        return card.get(key)
    return getattr(card, key, None)


def to_utc(value: Any = None) -> dt.datetime:
    """把时间/日期/字符串统一成 UTC 时间；空值返回当前时间。"""
    if value is None:
        return utcnow()
    if isinstance(value, dt.datetime):
        stamp = value
    elif isinstance(value, dt.date):
        stamp = dt.datetime(value.year, value.month, value.day)
    else:
        parsed = parse_when(value)
        if parsed is None:
            return utcnow()
        return parsed
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.timezone.utc)
    return stamp.astimezone(dt.timezone.utc)


def parse_when(value: Any) -> dt.datetime | None:
    """解析 expires_at / verified_at / created_at；未知、空、解析不了都返回 None。"""
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        stamp = value
    elif isinstance(value, dt.date):
        stamp = dt.datetime(value.year, value.month, value.day, 23, 59, 59)
    else:
        raw = str(value).strip()
        if not raw or raw in (UNKNOWN, "-", "none", "None", "null"):
            return None
        try:
            stamp = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.timezone.utc)
    return stamp.astimezone(dt.timezone.utc)


def days_left(card: Any, as_of: Any = None) -> int | None:
    expires = parse_when(_value_of(card, "expires_at"))
    if expires is None:
        return None
    return (expires - to_utc(as_of)).days


def is_expired(card: Any, as_of: Any = None) -> bool:
    expires = parse_when(_value_of(card, "expires_at"))
    return expires is not None and expires < to_utc(as_of)


def normalize(data: Any) -> dict[str, str]:
    """校验并补全一张卡：12 字段齐全，缺的写「待验证 / 未知」，枚举越界直接报错。"""
    if not isinstance(data, dict):
        raise RadarCardError("卡片必须是键值对（YAML mapping）")
    name = _text(data.get("name"), "")
    if not name:
        raise RadarCardError("缺少必填字段：name（名称）")
    card: dict[str, str] = {"name": name}
    for key in FIELD_KEYS[1:]:
        card[key] = _text(data.get(key), DEFAULTS[key])
    for key, allowed in ENUM_FIELDS.items():
        if card[key] not in allowed:
            raise RadarCardError(f"字段 {key}（{LABELS[key]}）取值 {card[key]} 不合法，只能是：{'/'.join(allowed)}")
    return card


def load_cards_file(path: str | Path) -> list[dict[str, str]]:
    """读一个 YAML：单张卡（mapping）或卡片列表（list of mapping）都接受。"""
    target = Path(path).expanduser()
    if not target.exists():
        raise RadarCardError(f"找不到卡片文件：{target}")
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise RadarCardError(f"YAML 解析失败：{exc}") from exc
    if raw is None:
        raise RadarCardError("卡片文件是空的")
    if isinstance(raw, list):
        if not raw:
            raise RadarCardError("卡片列表是空的")
        return [normalize(item) for item in raw]
    return [normalize(raw)]


def load_card_file(path: str | Path) -> dict[str, str]:
    """只读一张卡（文件里有多张就报错，避免静默丢数据）。"""
    cards = load_cards_file(path)
    if len(cards) != 1:
        raise RadarCardError(f"卡片文件里有 {len(cards)} 张卡，先用 radar add 逐张导入")
    return cards[0]


def card_fields(card: Any) -> dict[str, str]:
    """取出 12 字段（缺的补默认值），导出与回导都用它。"""
    return {key: _text(_value_of(card, key), DEFAULTS.get(key, UNKNOWN)) for key in FIELD_KEYS}


def format_card(card: Any) -> str:
    """把一张卡渲染成 12 行全文，建卡前给人确认用。"""
    lines = []
    for index, (key, label) in enumerate(FIELD_LABELS, start=1):
        lines.append(f"{index:>2}. {label}：{_text(_value_of(card, key), DEFAULTS.get(key, UNKNOWN))}")
    return "\n".join(lines)


def sort_cards(cards: Iterable[Any], as_of: Any = None) -> list[Any]:
    """按到期日升序；到期日未知的排最后（保持原有顺序）。"""
    now = to_utc(as_of)

    def key(card: Any) -> tuple[int, dt.datetime]:
        expires = parse_when(_value_of(card, "expires_at"))
        return (1, now) if expires is None else (0, expires)

    return sorted(list(cards), key=key)


def group_cards(cards: Iterable[Any], as_of: Any = None, soon_days: int = SOON_DAYS) -> dict[str, list[Any]]:
    """分三组：即将到期 / 今日新上 / 已过期；组内按到期日升序。"""
    now = to_utc(as_of)
    today = now.date()
    soon_title = f"即将到期（≤{soon_days} 天）"
    buckets: dict[str, list[Any]] = {soon_title: [], "今日新上": [], "已过期": []}
    for card in sort_cards(cards, as_of=now):
        expires = parse_when(_value_of(card, "expires_at"))
        if expires is not None and expires < now:
            buckets["已过期"].append(card)
            continue
        if expires is not None and expires - now <= dt.timedelta(days=soon_days):
            buckets[soon_title].append(card)
            continue
        for stamp_key in ("created_at", "verified_at"):
            stamp = parse_when(_value_of(card, stamp_key))
            if stamp is not None and stamp.date() == today:
                buckets["今日新上"].append(card)
                break
    return buckets


def radar_priority(cards: Iterable[Any], as_of: Any = None) -> list[Any]:
    """MCP 用排序：未过期的按到期日由近到远，过期的排后面。"""
    now = to_utc(as_of)

    def key(card: Any) -> tuple[int, int, dt.datetime]:
        expires = parse_when(_value_of(card, "expires_at"))
        if expires is None:
            return (2, 1, now)
        return (1 if expires < now else 0, 0, expires)

    return sorted(list(cards), key=key)


def export_yaml(cards: Iterable[Any], as_of: Any = None) -> str:
    """导出 YAML：字段齐全、按到期日排序、只写 12 字段（不含任何凭据）。"""
    payload = [card_fields(card) for card in sort_cards(cards, as_of=as_of)]
    header = "# quota-pilot 雷达卡导出：12 字段齐全，按到期日排序，可直接 radar add --from-file 导回。\n"
    return header + yaml.safe_dump(payload, allow_unicode=True, sort_keys=False, default_flow_style=False)


def refresh_expired(ledger: Any, as_of: Any = None) -> int:
    """把已过期的卡写库标成「已过期」（不删卡），返回改动条数。"""
    return ledger.refresh_status(as_of=as_of)


def summary_line(cards: Iterable[Any]) -> str:
    items = list(cards)
    expired = sum(1 for card in items if _text(_value_of(card, "claim_status"), "") == EXPIRED_LABEL)
    return f"共 {len(items)} 张雷达卡，{expired} 张已过期。"
