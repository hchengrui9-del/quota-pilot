"""推荐规则：先烧最早到期；跳过耗尽/过期；无免费额度给付费。"""

from __future__ import annotations

import pytest

from quota_pilot.ledger import Ledger
from quota_pilot.recommend import recommend


def test_recommend_earliest_expiry_wins(ledger: Ledger, days_from_now):
    ledger.set_tasks("bailian", "qwen-plus", ["chat"])
    ledger.set_tasks("bailian", "qwen-turbo", ["chat"])
    ledger.add_grant("bailian", "qwen-plus", 1000, expires_at=days_from_now(90))
    ledger.add_grant("bailian", "qwen-turbo", 1000, expires_at=days_from_now(10))
    rec = recommend(ledger, "chat")
    assert rec.found and not rec.paid
    assert rec.model == "qwen-turbo"
    assert "最早到期" in rec.reason
    assert rec.alternatives[0]["model"] == "qwen-turbo"


def test_recommend_skips_exhausted(ledger: Ledger, days_from_now):
    ledger.set_tasks("bailian", "qwen-turbo", ["chat"])
    ledger.set_tasks("bailian", "qwen-plus", ["chat"])
    ledger.add_grant("bailian", "qwen-turbo", 1000, expires_at=days_from_now(5))
    ledger.add_grant("bailian", "qwen-plus", 1000, expires_at=days_from_now(30))
    ledger.mark_exhausted("bailian", "qwen-turbo", True, reason="FreeTierOnly")
    rec = recommend(ledger, "chat")
    assert rec.model == "qwen-plus"


def test_recommend_skips_expired(ledger: Ledger, days_from_now):
    ledger.set_tasks("bailian", "qwen-max", ["chat"])
    ledger.set_tasks("bailian", "qwen-plus", ["chat"])
    ledger.add_grant("bailian", "qwen-max", 1000, expires_at=days_from_now(-2))
    ledger.add_grant("bailian", "qwen-plus", 1000, expires_at=days_from_now(20))
    assert recommend(ledger, "chat").model == "qwen-plus"


def test_recommend_task_filter(ledger: Ledger, days_from_now):
    ledger.set_tasks("bailian", "qwen-plus", ["chat"])
    ledger.set_tasks("bailian", "text-embedding-v4", ["embedding"])
    ledger.add_grant("bailian", "qwen-plus", 1000, expires_at=days_from_now(5))
    ledger.add_grant("bailian", "text-embedding-v4", 1000, expires_at=days_from_now(9))
    assert recommend(ledger, "embedding").model == "text-embedding-v4"
    assert recommend(ledger, "chat").model == "qwen-plus"


def test_recommend_paid_fallback(ledger: Ledger):
    ledger.set_pricing("deepseek", "deepseek-chat", 0.002, 0.008, tasks=["chat"])
    ledger.set_pricing("bailian", "qwen-max", 0.0024, 0.0096, tasks=["chat"])
    rec = recommend(ledger, "chat")
    assert rec.found and rec.paid
    assert rec.model == "deepseek-chat"
    assert "暂无可用免费额度" in rec.reason  # 理由里说的是"暂无可用免费额度"
    assert rec.price_note and "1K tokens" in rec.price_note


def test_recommend_unknown_task_raises(ledger: Ledger):
    with pytest.raises(ValueError):
        recommend(ledger, "astrology")


def test_recommend_empty_ledger(ledger: Ledger):
    rec = recommend(ledger, "chat")
    assert rec.found is False
    assert "没有可用免费额度" in rec.reason


def test_recommend_no_expiry_ranks_last(ledger: Ledger, days_from_now):
    ledger.set_tasks("bailian", "qwen-plus", ["chat"])
    ledger.set_tasks("bailian", "qwen-max", ["chat"])
    ledger.add_grant("bailian", "qwen-plus", 1000, expires_at=None)
    ledger.add_grant("bailian", "qwen-max", 1000, expires_at=days_from_now(50))
    assert recommend(ledger, "chat").model == "qwen-max"
