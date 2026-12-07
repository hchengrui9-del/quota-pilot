"""推荐引擎：同任务类别内先烧最早到期的免费额度，没有免费额度就给最便宜的付费选项。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .ledger import Ledger, ModelStatus

TASKS = ("chat", "code", "vision", "embedding", "tts", "image")


@dataclass
class Recommendation:
    task: str
    found: bool
    paid: bool = False
    provider: str | None = None
    model: str | None = None
    unit: str | None = None
    remaining: float = 0.0
    expires_at: str | None = None
    days_left: int | None = None
    reason: str = ""
    price_note: str | None = None
    alternatives: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "found": self.found,
            "paid": self.paid,
            "provider": self.provider,
            "model": self.model,
            "unit": self.unit,
            "remaining": round(self.remaining, 4),
            "expires_at": self.expires_at,
            "days_left": self.days_left,
            "reason": self.reason,
            "price_note": self.price_note,
            "alternatives": self.alternatives,
        }


def _sort_key(item: ModelStatus) -> tuple:
    # 先烧最早到期；到期日相同则剩余多的优先；无到期日排最后（不会过期，不着急烧）
    return (
        item.days_left if item.days_left is not None else 10**6,
        -item.remaining,
        item.provider,
        item.model,
    )


def recommend(ledger: Ledger, task: str, top: int = 3) -> Recommendation:
    task = (task or "").strip().lower()
    if task not in TASKS:
        raise ValueError(f"unknown task: {task}（可选：{', '.join(TASKS)}）")

    candidates = [s for s in ledger.status() if task in s.tasks]
    free = [s for s in candidates if s.state == "active" and s.remaining > 0]
    free.sort(key=_sort_key)

    alternatives = []
    for item in free[: max(top, 1)]:
        alternatives.append(
            {
                "provider": item.provider,
                "model": item.model,
                "remaining": round(item.remaining, 4),
                "unit": item.unit,
                "expires_at": item.expires_at,
                "days_left": item.days_left,
                "state": item.state,
            }
        )

    if free:
        best = free[0]
        if best.days_left is not None:
            reason = f"{task} 任务里最早到期的免费额度：{best.days_left} 天后到期，先烧它"
        else:
            reason = f"{task} 任务里唯一可用的免费额度（无到期日）"
        return Recommendation(
            task=task,
            found=True,
            paid=False,
            provider=best.provider,
            model=best.model,
            unit=best.unit,
            remaining=best.remaining,
            expires_at=best.expires_at,
            days_left=best.days_left,
            reason=reason,
            alternatives=alternatives,
        )

    # 无免费额度：找最便宜的付费模型
    priced = [p for p in ledger.pricing_rows() if task in (p.get("tasks") or [])]
    if priced:
        def cost(p: dict[str, Any]) -> float:
            return float(p.get("input_per_1k") or 0) + float(p.get("output_per_1k") or 0)

        priced.sort(key=cost)
        best = priced[0]
        note = (
            f"{best['provider']}/{best['model']}：输入 {best.get('input_per_1k')} / 输出 "
            f"{best.get('output_per_1k')} {best.get('currency') or 'CNY'}/1K tokens"
        )
        return Recommendation(
            task=task,
            found=True,
            paid=True,
            provider=best["provider"],
            model=best["model"],
            unit="tokens",
            reason=f"{task} 任务暂无可用免费额度，给出最便宜的付费选项",
            price_note=note,
            alternatives=[
                {
                    "provider": p["provider"],
                    "model": p["model"],
                    "input_per_1k": p.get("input_per_1k"),
                    "output_per_1k": p.get("output_per_1k"),
                }
                for p in priced[: max(top, 1)]
            ],
        )

    return Recommendation(
        task=task,
        found=False,
        reason=f"{task} 任务既没有可用免费额度，也没有配置价格表",
    )
