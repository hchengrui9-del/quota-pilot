"""P1 回归：二进制透传 / 重复 init / --replace 原子性 / 过期批次核销 / N1 历史用量 / N2 负向对账。"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from quota_pilot.cli import app
from quota_pilot.grants import GrantsFileError, import_grants
from quota_pilot.ledger import Ledger, utcnow

AUTH = {"Authorization": "Bearer test-proxy-token"}
runner = CliRunner()

YAML = """
models:
  - provider: bailian
    model: qwen-plus
    unit: tokens
    tasks: [chat]
    grants:
      - amount: 1000000
        unit: tokens
        expires_at: 2099-02-04
    used: 5000
"""

OLD_YAML = """
models:
  - provider: bailian
    model: old-model
    unit: tokens
    grants:
      - amount: 777
        expires_at: 2099-02-04
    used: 77
"""

NEW_YAML = """
models:
  - provider: bailian
    model: new-model
    unit: tokens
    grants:
      - amount: 1000
        expires_at: 2099-02-04
    used: 100
"""


def _write(tmp_path: Path, text: str, name: str = "grants.yaml") -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def _status_json(db: Path) -> dict:
    res = runner.invoke(app, ["status", "--json", "--db", str(db)])
    assert res.exit_code == 0, res.stdout
    return json.loads(res.stdout)


# ---------- 代理二进制透传 ----------


def test_binary_response_passthrough(proxy, mock_upstream):
    url, _ = proxy
    resp = httpx.post(
        url + "/v1/audio/speech",
        json={"model": "qwen-tts", "input": "你好"},
        headers=AUTH, timeout=15.0, trust_env=False,
    )
    assert resp.status_code == 200
    assert resp.content == b"ID3" + b"\xff" * 20


# ---------- 重复 init / --replace 基础语义 ----------


def test_repeated_init_used_not_doubled(tmp_path):
    led = Ledger(tmp_path / "l.db")
    f = _write(tmp_path, YAML)
    import_grants(f, led)
    import_grants(f, led)
    status = led.status()[0]
    assert status.used == 5000
    assert status.allocated == 1000000


def test_replace_clears_ledger(tmp_path):
    led = Ledger(tmp_path / "l.db")
    f = _write(tmp_path, YAML)
    import_grants(f, led)
    import_grants(f, led, replace=True)
    status = led.status()[0]
    assert status.allocated == 1000000
    assert status.used == 5000


def test_replace_success_removes_backup(tmp_path):
    led = Ledger(tmp_path / "l.db")
    import_grants(_write(tmp_path, OLD_YAML), led)
    import_grants(_write(tmp_path, NEW_YAML), led, replace=True)
    assert not list(tmp_path.glob("*.replace-backup"))


# ---------- P1-A：时间窗核销 ----------


def test_usage_before_expiry_burns_expired_grant_first(ledger):
    """过期前用量先烧最早到期的批次，但已过期批次的剩余不计入 remaining。"""
    now = utcnow()
    ledger.add_grant("bailian", "m", 10, expires_at=now - dt.timedelta(days=1))
    ledger.add_grant("bailian", "m", 50, expires_at=now + dt.timedelta(days=30))
    ledger.add_usage("bailian", "m", 6, ts=now - dt.timedelta(days=2))
    status = ledger.status()[0]
    assert status.used == 6
    assert status.active_allocated == 50
    assert status.remaining == 50


def test_expired_spill_uses_active_grant(ledger):
    """过期批 10 + 有效批 50，过期前用量 60：先烧 10，再溢出到有效批。"""
    now = utcnow()
    ledger.add_grant("bailian", "m", 10, expires_at=now - dt.timedelta(days=1))
    ledger.add_grant("bailian", "m", 50, expires_at=now + dt.timedelta(days=30))
    ledger.add_usage("bailian", "m", 60, ts=now - dt.timedelta(days=2))
    status = ledger.status()[0]
    assert status.active_allocated == 50
    assert status.remaining == 0


def test_usage_after_expiry_burns_active_grant(ledger):
    now = utcnow()
    ledger.add_grant("bailian", "m", 100, expires_at=now - dt.timedelta(days=1))
    ledger.add_grant("bailian", "m", 50, expires_at=now + dt.timedelta(days=30))
    ledger.add_usage("bailian", "m", 60)  # 过期后用量不能冲抵过期批次
    status = ledger.status()[0]
    assert status.remaining == 0


# ---------- N1：缺省 granted_at 不再写成导入时刻 ----------


def test_usage_recorded_before_import_is_still_charged(ledger):
    now = utcnow()
    ledger.add_usage("bailian", "m", 30, ts=now - dt.timedelta(days=5))
    ledger.add_grant("bailian", "m", 100, expires_at=now + dt.timedelta(days=30))
    status = ledger.status()[0]
    assert status.used == 30
    assert status.remaining == 70
    assert status.used + status.remaining == status.allocated
    with sqlite3.connect(ledger.path) as conn:
        row = conn.execute("SELECT granted_at FROM grants").fetchone()
    assert row[0] is None, "未显式给 granted_at 时应存 NULL（无下界），不能写成导入时刻"


def test_cli_record_before_init_is_charged(tmp_path):
    db = tmp_path / "cli.db"
    res = runner.invoke(
        app, ["record", "--provider", "bailian", "--model", "m", "--tokens", "60", "--db", str(db)]
    )
    assert res.exit_code == 0, res.stdout
    f = _write(
        tmp_path,
        "models:\n  - {provider: bailian, model: m, grants: [{amount: 100, expires_at: 2099-01-01}]}\n",
    )
    res = runner.invoke(app, ["init", str(f), "--db", str(db)])
    assert res.exit_code == 0, res.stdout
    row = [m for m in _status_json(db)["models"] if m["model"] == "m"][0]
    assert row["used"] == 60
    assert row["remaining"] == 40


def test_usage_before_explicit_granted_at_not_charged(ledger):
    """显式写了 granted_at 时仍保留下界语义：授予之前发生的用量不占这笔额度。"""
    now = utcnow()
    ledger.add_usage("bailian", "m", 30, ts=now - dt.timedelta(days=5))
    ledger.add_grant("bailian", "m", 100, granted_at=now, expires_at=now + dt.timedelta(days=30))
    status = ledger.status()[0]
    assert status.used == 30
    assert status.remaining == 100


# ---------- N2：负向用量回补 ----------


def test_negative_usage_restores_remaining(ledger):
    now = utcnow()
    ledger.add_grant("bailian", "m", 50, expires_at=now + dt.timedelta(days=30))
    ledger.add_usage("bailian", "m", 50)
    assert ledger.status()[0].remaining == 0
    ledger.add_usage("bailian", "m", -20, source="reconcile")
    status = ledger.status()[0]
    assert status.used == 30
    assert status.remaining == 20


def test_reconcile_down_restores_active_capacity(ledger):
    now = utcnow()
    ledger.add_grant("bailian", "m", 1000, expires_at=now + dt.timedelta(days=30))
    ledger.add_usage("bailian", "m", 500)
    ledger.add_usage("bailian", "m", -200, source="reconcile")
    status = ledger.status()[0]
    assert status.used == 300
    assert status.remaining == 700
    assert status.state == "active"


def test_negative_usage_to_zero_is_not_exhausted(ledger):
    now = utcnow()
    ledger.add_grant("bailian", "m", 100, expires_at=now + dt.timedelta(days=30))
    ledger.add_usage("bailian", "m", 100)
    ledger.add_usage("bailian", "m", -100, source="reconcile")
    status = ledger.status()[0]
    assert status.used == 0
    assert status.remaining == 100
    assert status.state == "active"


def test_negative_usage_refunds_active_not_expired_batch(ledger):
    """过期批已被烧完时，下调对账必须回补有效批，不能还进已过期批次。"""
    now = utcnow()
    ledger.add_grant("bailian", "m", 10, expires_at=now - dt.timedelta(days=1))
    ledger.add_grant("bailian", "m", 50, expires_at=now + dt.timedelta(days=30))
    ledger.add_usage("bailian", "m", 60, ts=now - dt.timedelta(days=2))
    assert ledger.status()[0].remaining == 0
    ledger.add_usage("bailian", "m", -20, source="reconcile")
    status = ledger.status()[0]
    assert status.used == 40
    assert status.remaining == 20
    assert status.state == "active"


# ---------- P1-B：--replace 校验不通过不得清空；写入失败必须回滚 ----------


def _seed_old(tmp_path: Path) -> Ledger:
    led = Ledger(tmp_path / "l.db")
    import_grants(_write(tmp_path, OLD_YAML), led)
    return led


def _assert_old_intact(led: Ledger) -> None:
    rows = [(s.model, s.allocated, s.used, s.remaining) for s in led.status()]
    assert rows == [("old-model", 777.0, 77.0, 700.0)]


BAD_INPUTS = {
    "unit": "models:\n  - provider: bailian\n    model: x\n    unit: mb\n    grants: [{amount: 1}]\n",
    "empty": "models:\n  - provider: bailian\n",
    "mixed": "models:\n  - provider: bailian\n    model: x\n    grants: [{amount: 1}]\n  - provider: bailian\n",
    "binding": "models:\n  - provider: bailian\n    model: x\n    grants: [{amount: 1, note: {a: 1}}]\n",
    "date": "models:\n  - provider: bailian\n    model: x\n    grants: [{amount: 1, granted_at: {a: 1}}]\n",
    "used": "models:\n  - provider: bailian\n    model: x\n    grants: [{amount: 1}]\n    used: [1]\n",
    "pricing_input": "models:\n  - provider: bailian\n    model: x\n    grants: [{amount: 1}]\npricing:\n  bailian:\n    x: {input_per_1k: [1]}\n",
    "pricing_note": "models:\n  - provider: bailian\n    model: x\n    grants: [{amount: 1}]\npricing:\n  bailian:\n    x: {input_per_1k: 1, note: {a: 1}}\n",
    "pricing_currency": "models:\n  - provider: bailian\n    model: x\n    grants: [{amount: 1}]\npricing:\n  bailian:\n    x: {input_per_1k: 1, currency: {a: 1}}\n",
}


@pytest.mark.parametrize("name", sorted(BAD_INPUTS))
def test_replace_invalid_input_keeps_ledger(tmp_path, name):
    led = _seed_old(tmp_path)
    with pytest.raises(GrantsFileError):
        import_grants(_write(tmp_path, BAD_INPUTS[name], name), led, replace=True)
    _assert_old_intact(led)


@pytest.mark.parametrize("name", sorted(BAD_INPUTS))
def test_cli_replace_invalid_exits_2_and_keeps_ledger(tmp_path, name):
    db = tmp_path / "cli.db"
    res = runner.invoke(app, ["init", str(_write(tmp_path, OLD_YAML, "old.yaml")), "--db", str(db)])
    assert res.exit_code == 0, res.stdout
    res = runner.invoke(app, ["init", str(_write(tmp_path, BAD_INPUTS[name], name)), "--db", str(db), "--replace"])
    assert res.exit_code == 2
    assert "导入失败" in (res.stderr + res.output)
    models = {m["model"]: m for m in _status_json(db)["models"]}
    assert set(models) == {"old-model"}
    assert models["old-model"]["allocated"] == 777


def test_replace_rolls_back_on_unexpected_write_error(tmp_path, monkeypatch):
    """校验挡不住的意外写入错误（例如磁盘错误）也必须回滚，不能丢旧台账。"""
    led = _seed_old(tmp_path)
    bad_pricing = NEW_YAML + "\npricing:\n  bailian:\n    new-model: {input_per_1k: 1}\n"

    def boom(**kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(led, "set_pricing", boom)
    with pytest.raises(GrantsFileError) as info:
        import_grants(_write(tmp_path, bad_pricing, "new.yaml"), led, replace=True)
    assert "已回滚" in str(info.value)
    _assert_old_intact(led)


# ---------- 旧结构兼容 ----------


def test_readme_nested_structure_accepted(tmp_path):
    led = Ledger(tmp_path / "l.db")
    f = _write(tmp_path, """
providers:
  bailian:
    models:
      qwen-plus:
        unit: tokens
        tasks: [chat]
        grants:
          - amount: 1000
            expires_at: 2099-02-04
        used: 10
pricing:
  - provider: deepseek
    model: deepseek-chat
    input_per_1k: 0.002
    output_per_1k: 0.008
""")
    result = import_grants(f, led)
    assert result["grants_added"] == 1
    assert result["pricing_added"] == 1
    assert led.status()[0].remaining == 990
