"""台账：增减、汇总、单位隔离、耗尽标记。"""

from __future__ import annotations

import datetime as dt

import pytest

from quota_pilot.ledger import Ledger, to_iso


def test_grant_then_usage_remaining(ledger: Ledger):
    ledger.add_grant("bailian", "qwen-plus", 1000, expires_at="2099-01-01")
    ledger.add_usage("bailian", "qwen-plus", 100)
    status = [s for s in ledger.status() if s.model == "qwen-plus"][0]
    assert status.allocated == 1000
    assert status.used == 100
    assert status.remaining == 900
    assert status.state == "active"


def test_multiple_grants_sum(ledger: Ledger):
    ledger.add_grant("bailian", "qwen-turbo", 500, expires_at="2099-01-01")
    ledger.add_grant("bailian", "qwen-turbo", 500, expires_at="2099-06-01")
    status = [s for s in ledger.status() if s.model == "qwen-turbo"][0]
    assert status.allocated == 1000
    assert status.remaining == 1000
    # 最近的一个到期日是 2099-01-01
    assert status.expires_at.startswith("2099-01-01")


def test_usage_accumulates(ledger: Ledger):
    ledger.add_grant("bailian", "qwen-plus", 1000, expires_at="2099-01-01")
    for amount in (10, 20, 70):
        ledger.add_usage("bailian", "qwen-plus", amount, source="proxy")
    assert ledger.usage_total("bailian", "qwen-plus") == 100
    status = [s for s in ledger.status() if s.model == "qwen-plus"][0]
    assert status.remaining == 900
    assert status.used_ratio == pytest.approx(0.1)


def test_remaining_never_negative(ledger: Ledger):
    ledger.add_grant("bailian", "qwen-plus", 100, expires_at="2099-01-01")
    ledger.add_usage("bailian", "qwen-plus", 500)
    status = [s for s in ledger.status() if s.model == "qwen-plus"][0]
    assert status.remaining == 0
    assert status.state == "exhausted"


def test_units_are_separate(ledger: Ledger):
    ledger.add_grant("bailian", "wanx2.1-t2i-turbo", 500, unit="images", expires_at="2099-01-01")
    ledger.add_usage("bailian", "wanx2.1-t2i-turbo", 5, unit="images")
    statuses = [s for s in ledger.status() if s.model == "wanx2.1-t2i-turbo"]
    assert len(statuses) == 1
    assert statuses[0].unit == "images"
    assert statuses[0].remaining == 495


def test_usage_events_desc_and_meta(ledger: Ledger):
    ledger.add_usage("bailian", "qwen-plus", 1, meta={"path": "/v1/chat/completions"})
    ledger.add_usage("bailian", "qwen-plus", 2)
    rows = ledger.usage_events("bailian", "qwen-plus")
    assert [r["amount"] for r in rows] == [2, 1]
    assert rows[1]["meta"] and "chat/completions" in rows[1]["meta"]


def test_duplicate_grant_detection(ledger: Ledger):
    from quota_pilot.ledger import Grant

    ledger.add_grant("bailian", "qwen-plus", 1000, expires_at="2099-01-01")
    dup = Grant(provider="bailian", model="qwen-plus", amount=1000, unit="tokens", expires_at="2099-01-01T23:59:59")
    assert ledger.grant_duplicate_exists(dup) is True
    other = Grant(provider="bailian", model="qwen-plus", amount=2000, unit="tokens", expires_at="2099-01-01T23:59:59")
    assert ledger.grant_duplicate_exists(other) is False


def test_unknown_unit_rejected(ledger: Ledger):
    with pytest.raises(ValueError):
        ledger.add_grant("bailian", "qwen-plus", 1, unit="bananas")


def test_mark_exhausted_overrides_remaining(ledger: Ledger):
    ledger.add_grant("bailian", "qwen-image-3.0-pro", 100, unit="images", expires_at="2099-01-01")
    ledger.mark_exhausted("bailian", "qwen-image-3.0-pro", True, reason="AllocationQuota.FreeTierOnly")
    status = [s for s in ledger.status() if s.model == "qwen-image-3.0-pro"][0]
    assert status.remaining == 100
    assert status.state == "exhausted"
    ledger.mark_exhausted("bailian", "qwen-image-3.0-pro", False)
    assert [s for s in ledger.status() if s.model == "qwen-image-3.0-pro"][0].state == "active"


def test_expired_grant_state(ledger: Ledger):
    ledger.add_grant("bailian", "qwen-max", 1000, expires_at="2020-01-01")
    status = [s for s in ledger.status() if s.model == "qwen-max"][0]
    assert status.state == "expired"


def test_unknown_state_without_grants(ledger: Ledger):
    ledger.add_usage("bailian", "some-model", 5)
    status = [s for s in ledger.status() if s.model == "some-model"][0]
    assert status.state == "unknown"


def test_to_iso_date_pads_end_of_day():
    assert to_iso(dt.date(2027, 2, 4)) == "2027-02-04T23:59:59"
    assert to_iso("2027-02-04") == "2027-02-04T23:59:59"
    assert to_iso(None) is None
