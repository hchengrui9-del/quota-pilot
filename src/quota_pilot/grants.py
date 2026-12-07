"""grants.yaml 导入：额度目录 + 任务标签 + 价格表。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .ledger import Grant, Ledger


class GrantsFileError(ValueError):
    pass


def load_grants_data(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    if not p.exists():
        raise GrantsFileError(f"找不到额度文件：{p}")
    with p.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise GrantsFileError("额度文件顶层必须是 mapping")
    if not data.get("models"):
        raise GrantsFileError("额度文件缺少 models 列表")
    return data


def import_grants(path: str | Path, ledger: Ledger, replace: bool = False) -> dict[str, Any]:
    """把 YAML 导入台账。重复的 grant（同 provider/model/amount/unit/expires_at）默认跳过。"""
    data = load_grants_data(path)
    ledger.init_schema()
    added = 0
    skipped = 0
    models = 0
    for entry in data.get("models") or []:
        if not isinstance(entry, dict):
            continue
        provider = str(entry.get("provider") or "bailian")
        model = entry.get("model")
        if not model:
            continue
        models += 1
        tasks = entry.get("tasks") or []
        ledger.set_tasks(provider, str(model), tasks)
        for raw in entry.get("grants") or []:
            if not isinstance(raw, dict):
                continue
            grant = Grant(
                provider=provider,
                model=str(model),
                amount=float(raw.get("amount") or 0),
                unit=str(raw.get("unit") or "tokens"),
                granted_at=None,
                expires_at=None,
                note=raw.get("note"),
            )
            from .ledger import to_iso

            grant.granted_at = to_iso(raw.get("granted_at"))
            grant.expires_at = to_iso(raw.get("expires_at"))
            if not replace and ledger.grant_duplicate_exists(grant):
                skipped += 1
                continue
            ledger.add_grant(
                provider=grant.provider,
                model=grant.model,
                amount=grant.amount,
                unit=grant.unit,
                granted_at=raw.get("granted_at"),
                expires_at=raw.get("expires_at"),
                note=grant.note,
            )
            added += 1

        if entry.get("used"):
            ledger.add_usage(
                provider,
                str(model),
                float(entry["used"]),
                unit=str(entry.get("unit") or "tokens"),
                source="import",
                meta={"note": "初始用量（来自 grants.yaml）"},
            )
        if entry.get("exhausted"):
            ledger.mark_exhausted(provider, str(model), True, reason="YAML 标记为已耗尽")

    pricing_added = 0
    pricing = data.get("pricing") or {}
    for provider, models_map in pricing.items():
        if not isinstance(models_map, dict):
            continue
        for model, spec in models_map.items():
            if not isinstance(spec, dict):
                continue
            ledger.set_pricing(
                provider=str(provider),
                model=str(model),
                input_per_1k=spec.get("input_per_1k"),
                output_per_1k=spec.get("output_per_1k"),
                tasks=spec.get("tasks") or [],
                currency=spec.get("currency") or "CNY",
                note=spec.get("note"),
            )
            pricing_added += 1

    return {
        "models": models,
        "grants_added": added,
        "grants_skipped": skipped,
        "pricing_added": pricing_added,
        "providers": sorted(data.get("providers", {}).keys()) if isinstance(data.get("providers"), dict) else [],
    }
