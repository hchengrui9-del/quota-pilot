"""grants.yaml 导入：额度目录 + 任务标签 + 价格表。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .ledger import UNITS, Grant, Ledger, parse_iso, to_iso


class GrantsFileError(ValueError):
    pass


_BACKUP_SUFFIX = ".replace-backup"


def load_grants_data(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    if not p.exists():
        raise GrantsFileError(f"找不到额度文件：{p}")
    with p.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise GrantsFileError("额度文件顶层必须是 mapping")
    # 兼容 README 旧写法：providers.<name>.models.<model> 嵌套结构
    if not data.get("models") and isinstance(data.get("providers"), dict):
        models = []
        for provider, spec in data["providers"].items():
            if not isinstance(spec, dict) or not isinstance(spec.get("models"), dict):
                continue
            for model, entry in spec["models"].items():
                if isinstance(entry, dict):
                    models.append({"provider": provider, "model": model, **entry})
        if models:
            data["models"] = models
    if not data.get("models"):
        raise GrantsFileError("额度文件缺少 models 列表")
    # 兼容 pricing 写成列表：[{provider, model, input_per_1k, ...}]
    pricing = data.get("pricing")
    if isinstance(pricing, list):
        merged: dict[str, Any] = {}
        for idx, item in enumerate(pricing):
            if not isinstance(item, dict) or not item.get("provider") or not item.get("model"):
                raise GrantsFileError(f"pricing[{idx}] 必须是含 provider/model 的 mapping")
            merged.setdefault(str(item["provider"]), {})[str(item["model"])] = item
        data["pricing"] = merged
    elif pricing is not None and not isinstance(pricing, dict):
        raise GrantsFileError("pricing 必须是 mapping 或列表")
    return data


# ---------- 写入前整份校验 / 归一 ----------
# 目标：凡是会被绑定进 SQLite 的值，都在 clear_ledger() 之前变成确定类型，
# 不允许"清空之后才发现某个 note/currency 是 mapping"的情况发生。

_CONTAINERS = (dict, list, tuple, set)


def _reject_container(value: Any, field: str) -> None:
    if isinstance(value, _CONTAINERS):
        raise GrantsFileError(f"{field} 必须是标量，不能是 mapping/列表")


def _as_text(value: Any, field: str, default: str | None = None) -> str | None:
    if value is None:
        return default
    _reject_container(value, field)
    return str(value)


def _as_number(value: Any, field: str, default: float = 0.0) -> float:
    if value is None:
        return default
    _reject_container(value, field)
    if isinstance(value, bool):
        raise GrantsFileError(f"{field} 必须是数字：{value!r}")
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise GrantsFileError(f"{field} 必须是数字：{value!r}") from exc


def _as_unit(value: Any, field: str, default: str | None = None) -> str | None:
    if value is None:
        return default
    _reject_container(value, field)
    text = str(value)
    if text not in UNITS:
        raise GrantsFileError(f"{field} 不支持的 unit：{text}（支持 {', '.join(UNITS)}）")
    return text


def _as_tasks(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if not isinstance(value, (list, tuple)):
        raise GrantsFileError(f"{field} 必须是任务列表")
    tasks: list[str] = []
    for item in value:
        _reject_container(item, f"{field} 的条目")
        text = str(item).strip()
        if text:
            tasks.append(text)
    return tasks


def _as_date(value: Any, field: str) -> str | None:
    if value is None:
        return None
    _reject_container(value, field)
    iso = to_iso(value)
    if iso is None:
        return None
    if parse_iso(iso) is None:
        raise GrantsFileError(f"{field} 不是可解析的日期：{value!r}")
    return iso


def _as_note(value: Any, field: str) -> str | None:
    if value is None:
        return None
    _reject_container(value, field)
    return str(value)


def _build_plan(data: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """把整份 YAML 归一成可安全写入的计划；任何一条不合法都抛 GrantsFileError。"""
    raw_models = data.get("models")
    if not isinstance(raw_models, list) or not raw_models:
        raise GrantsFileError("models 必须是至少含一个模型的列表")
    models: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_models):
        where = f"models[{idx}]"
        if not isinstance(entry, dict):
            raise GrantsFileError(f"{where} 必须是 mapping")
        if not entry.get("model"):
            raise GrantsFileError(f"{where} 缺少 model")
        grants = entry.get("grants")
        if grants is None:
            grants = []
        if not isinstance(grants, list):
            raise GrantsFileError(f"{where}.grants 必须是列表")
        planned_grants: list[dict[str, Any]] = []
        for j, raw in enumerate(grants):
            gw = f"{where}.grants[{j}]"
            if not isinstance(raw, dict):
                raise GrantsFileError(f"{gw} 必须是 mapping")
            planned_grants.append(
                {
                    "amount": _as_number(raw.get("amount"), f"{gw}.amount"),
                    "unit": _as_unit(raw.get("unit"), f"{gw}.unit"),
                    "granted_at": _as_date(raw.get("granted_at"), f"{gw}.granted_at"),
                    "expires_at": _as_date(raw.get("expires_at"), f"{gw}.expires_at"),
                    "note": _as_note(raw.get("note"), f"{gw}.note"),
                }
            )
        models.append(
            {
                "provider": _as_text(entry.get("provider"), f"{where}.provider", default="bailian") or "bailian",
                "model": _as_text(entry.get("model"), f"{where}.model") or "",
                "unit": _as_unit(entry.get("unit"), f"{where}.unit"),
                "tasks": _as_tasks(entry.get("tasks"), f"{where}.tasks"),
                "used": None if entry.get("used") is None else _as_number(entry["used"], f"{where}.used"),
                "exhausted": bool(entry.get("exhausted")),
                "grants": planned_grants,
            }
        )

    pricing_plan: list[dict[str, Any]] = []
    pricing = data.get("pricing") or {}
    for provider, models_map in pricing.items():
        if not isinstance(models_map, dict):
            raise GrantsFileError(f"pricing.{provider} 必须是 mapping")
        for model, spec in models_map.items():
            where = f"pricing.{provider}.{model}"
            if not isinstance(spec, dict):
                raise GrantsFileError(f"{where} 必须是 mapping")
            pricing_plan.append(
                {
                    "provider": str(provider),
                    "model": str(model),
                    "input_per_1k": (
                        None
                        if spec.get("input_per_1k") is None
                        else _as_number(spec["input_per_1k"], f"{where}.input_per_1k")
                    ),
                    "output_per_1k": (
                        None
                        if spec.get("output_per_1k") is None
                        else _as_number(spec["output_per_1k"], f"{where}.output_per_1k")
                    ),
                    "tasks": _as_tasks(spec.get("tasks"), f"{where}.tasks"),
                    "currency": _as_text(spec.get("currency"), f"{where}.currency", default="CNY") or "CNY",
                    "note": _as_note(spec.get("note"), f"{where}.note"),
                }
            )
    return models, pricing_plan


def _apply_plan(
    models: list[dict[str, Any]],
    pricing_plan: list[dict[str, Any]],
    ledger: Ledger,
) -> dict[str, Any]:
    """按已校验的计划写库。调用方负责在 replace 时先备份。"""
    added = 0
    skipped = 0
    for entry in models:
        provider = entry["provider"]
        model = entry["model"]
        unit_default = entry["unit"] or "tokens"
        ledger.set_tasks(provider, model, entry["tasks"])
        for raw in entry["grants"]:
            grant = Grant(
                provider=provider,
                model=model,
                amount=raw["amount"],
                unit=raw["unit"] or unit_default,
                granted_at=raw["granted_at"],
                expires_at=raw["expires_at"],
                note=raw["note"],
            )
            if ledger.grant_duplicate_exists(grant):
                skipped += 1
                continue
            ledger.add_grant(
                provider=grant.provider,
                model=grant.model,
                amount=grant.amount,
                unit=grant.unit,
                granted_at=grant.granted_at,
                expires_at=grant.expires_at,
                note=grant.note,
            )
            added += 1
        if entry["used"] is not None:
            ledger.set_import_usage(provider, model, entry["used"], unit=unit_default)
        if entry["exhausted"]:
            ledger.mark_exhausted(provider, model, True, reason="YAML 标记为已耗尽")
    for item in pricing_plan:
        ledger.set_pricing(**item)
    return {
        "models": len(models),
        "grants_added": added,
        "grants_skipped": skipped,
        "pricing_added": len(pricing_plan),
    }


def import_grants(path: str | Path, ledger: Ledger, replace: bool = False) -> dict[str, Any]:
    """把 YAML 导入台账。重复的 grant（同 provider/model/amount/unit/expires_at）默认跳过。

    --replace 会清空后重建：先整份校验，再备份、清空、写入；写入中途任何异常都会
    自动回滚到导入前的台账，保证失败不丢数据。
    """
    data = load_grants_data(path)
    models, pricing_plan = _build_plan(data)
    ledger.init_schema()
    providers = sorted(data.get("providers", {}).keys()) if isinstance(data.get("providers"), dict) else []

    if not replace:
        result = _apply_plan(models, pricing_plan, ledger)
        result["providers"] = providers
        return result

    backup = Path(str(ledger.path) + _BACKUP_SUFFIX)
    try:
        ledger.snapshot(backup)
    except Exception as exc:
        raise GrantsFileError(f"无法备份当前台账，已取消导入（旧台账未动）：{exc}") from exc
    try:
        ledger.clear_ledger()
        result = _apply_plan(models, pricing_plan, ledger)
    except Exception as exc:
        try:
            ledger.restore(backup)
        except Exception as restore_exc:
            raise GrantsFileError(
                f"导入失败，自动回滚也失败；导入前的备份保留在 {backup}。"
                f"原始错误：{exc}；回滚错误：{restore_exc}"
            ) from exc
        try:
            backup.unlink()
        except OSError:
            pass
        if isinstance(exc, GrantsFileError):
            raise
        raise GrantsFileError(f"导入失败，已回滚到导入前的台账：{exc}") from exc
    try:
        backup.unlink()
    except OSError:
        pass
    result["providers"] = providers
    return result
