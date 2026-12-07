"""到期计算。"""

from __future__ import annotations

from quota_pilot.ledger import Ledger


def _iso(dt_value) -> str:
    return dt_value.isoformat(timespec="seconds")


def test_expiring_within_window(ledger: Ledger, days_from_now):
    ledger.add_grant("bailian", "qwen-turbo", 1000, expires_at=days_from_now(5))
    ledger.add_usage("bailian", "qwen-turbo", 400)
    items = ledger.expiring(days=14)
    assert len(items) == 1
    assert items[0]["model"] == "qwen-turbo"
    assert items[0]["amount_expiring"] == 1000
    assert items[0]["remaining"] == 600
    assert 3 <= items[0]["days_left"] <= 5


def test_expiring_excludes_far_future(ledger: Ledger, days_from_now):
    ledger.add_grant("bailian", "qwen-plus", 1000, expires_at=days_from_now(60))
    assert ledger.expiring(days=14) == []
    assert len(ledger.expiring(days=90)) == 1


def test_expiring_excludes_already_expired(ledger: Ledger, days_from_now):
    ledger.add_grant("bailian", "qwen-max", 1000, expires_at=days_from_now(-3))
    assert ledger.expiring(days=14) == []


def test_expiring_boundary_is_inclusive(ledger: Ledger, days_from_now):
    now = days_from_now(0)
    ledger.add_grant("bailian", "qwen3-max", 500, expires_at=now)
    items = ledger.expiring(days=1, as_of=now)
    assert len(items) == 1
    assert items[0]["days_left"] == 0


def test_expiring_groups_grants(ledger: Ledger, days_from_now):
    ledger.add_grant("bailian", "qwen3-235b-a22b", 300, expires_at=days_from_now(10))
    ledger.add_grant("bailian", "qwen3-235b-a22b", 200, expires_at=days_from_now(12))
    items = ledger.expiring(days=14)
    assert len(items) == 1
    assert items[0]["grants"] == 2
    assert items[0]["amount_expiring"] == 500
    assert items[0]["days_left"] <= 10


def test_expiring_ignores_grants_without_expiry(ledger: Ledger):
    ledger.add_grant("deepseek", "deepseek-chat", 1000, expires_at=None)
    assert ledger.expiring(days=30) == []
