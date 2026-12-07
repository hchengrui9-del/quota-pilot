"""reconcile：CSV 数字对账、漂移报告、--apply 修正与来源标注。"""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from quota_pilot.cli import app
from quota_pilot.ledger import Ledger

runner = CliRunner()


def _prep(db: Path) -> Ledger:
    led = Ledger(db)
    led.init_schema()
    led.add_grant("bailian", "qwen-plus", 1_000_000, expires_at="2099-01-01")
    led.add_grant("bailian", "qwen-turbo", 1_000_000, expires_at="2099-01-01")
    led.add_usage("bailian", "qwen-plus", 1000, source="proxy")
    led.add_usage("bailian", "qwen-turbo", 500, source="proxy")
    return led


def test_reconcile_reports_drift_without_writing(tmp_path: Path):
    db = tmp_path / "ledger.db"
    led = _prep(db)
    console = tmp_path / "console.csv"
    console.write_text("model,used\nqwen-plus,1500\nqwen-turbo,500\n", encoding="utf-8")
    res = runner.invoke(app, ["reconcile", "--db", str(db), "--from-file", str(console)])
    assert res.exit_code == 0
    assert "qwen-plus" in res.stdout and "漂移" in res.stdout
    assert "一致" in res.stdout
    assert "1 条有漂移" in res.stdout
    rows = {r.model: r for r in led.status()}
    assert rows["qwen-plus"].used == 1000
    assert rows["qwen-plus"].source == "ledger"


def test_reconcile_apply_writes_delta_and_marks_source(tmp_path: Path):
    db = tmp_path / "ledger.db"
    led = _prep(db)
    console = tmp_path / "console.csv"
    console.write_text("qwen-plus,1500\n", encoding="utf-8")
    res = runner.invoke(app, ["reconcile", "--db", str(db), "--from-file", str(console), "--apply"])
    assert res.exit_code == 0
    rows = {r.model: r for r in led.status()}
    assert rows["qwen-plus"].used == 1500
    assert rows["qwen-plus"].source.startswith("reconciled@")
    assert rows["qwen-turbo"].source == "ledger"


def test_reconcile_missing_file_exits_two(tmp_path: Path):
    db = tmp_path / "ledger.db"
    _prep(db)
    res = runner.invoke(app, ["reconcile", "--db", str(db), "--from-file", str(tmp_path / "nope.csv")])
    assert res.exit_code == 2


def test_reconcile_ignores_header_and_blank_lines(tmp_path: Path):
    db = tmp_path / "ledger.db"
    _prep(db)
    console = tmp_path / "console.csv"
    console.write_text("# 控制台抄下来的\n模型,已用\n\nqwen-plus,1000\n", encoding="utf-8")
    res = runner.invoke(app, ["reconcile", "--db", str(db), "--from-file", str(console)])
    assert res.exit_code == 0
    assert "0 条有漂移" in res.stdout


def test_estimated_usage_is_tracked_separately(tmp_path: Path):
    led = Ledger(tmp_path / "ledger.db")
    led.init_schema()
    led.add_grant("bailian", "wanx-v1", 100, unit="images", expires_at="2099-01-01")
    led.add_usage("bailian", "wanx-v1", 2, unit="images", source="proxy", estimated=True)
    led.add_usage("bailian", "wanx-v1", 3, unit="images", source="proxy")
    row = [r for r in led.status() if r.model == "wanx-v1"][0]
    assert row.used == 5
    assert row.estimated_used == 2