"""CLI：init / status / record / expiring / recommend 冒烟。"""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from quota_pilot.cli import app

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "bailian-grants.example.yaml"
runner = CliRunner()


def _init(db: Path):
    return runner.invoke(app, ["init", str(EXAMPLES), "--db", str(db)])


def test_cli_init_and_status_json(tmp_path: Path):
    db = tmp_path / "cli.db"
    res = _init(db)
    assert res.exit_code == 0, res.stdout
    assert "已导入" in res.stdout
    res = runner.invoke(app, ["status", "--json", "--db", str(db)])
    assert res.exit_code == 0
    data = json.loads(res.stdout)
    assert data["count"] >= 10
    models = {m["model"] for m in data["models"]}
    assert "qwen-plus" in models


def test_cli_status_table(tmp_path: Path):
    db = tmp_path / "cli.db"
    _init(db)
    res = runner.invoke(app, ["status", "--db", str(db)])
    assert res.exit_code == 0
    assert "PROVIDER" in res.stdout and "qwen-plus" in res.stdout


def test_cli_record_decreases_remaining(tmp_path: Path):
    db = tmp_path / "cli.db"
    _init(db)
    res = runner.invoke(
        app, ["record", "--provider", "bailian", "--model", "qwen-plus", "--tokens", "12345", "--db", str(db)]
    )
    assert res.exit_code == 0, res.stdout
    assert "已记账" in res.stdout
    res = runner.invoke(app, ["status", "--json", "--db", str(db)])
    row = [m for m in json.loads(res.stdout)["models"] if m["model"] == "qwen-plus" and m["unit"] == "tokens"][0]
    assert row["used"] == 12345
    assert row["remaining"] == 1000000 - 12345


def test_cli_record_requires_amount(tmp_path: Path):
    db = tmp_path / "cli.db"
    _init(db)
    res = runner.invoke(app, ["record", "--provider", "bailian", "--model", "qwen-plus", "--db", str(db)])
    assert res.exit_code == 2


def test_cli_expiring_json(tmp_path: Path):
    db = tmp_path / "cli.db"
    _init(db)
    res = runner.invoke(app, ["expiring", "--days", "14", "--json", "--db", str(db)])
    assert res.exit_code == 0
    data = json.loads(res.stdout)
    assert data["days"] == 14
    assert isinstance(data["items"], list)
    assert data["count"] == len(data["items"])


def test_cli_recommend_json(tmp_path: Path):
    db = tmp_path / "cli.db"
    _init(db)
    res = runner.invoke(app, ["recommend", "--task", "chat", "--json", "--db", str(db)])
    assert res.exit_code == 0, res.stdout
    rec = json.loads(res.stdout)
    assert rec["found"] is True
    assert rec["task"] == "chat"


def test_cli_recommend_bad_task(tmp_path: Path):
    db = tmp_path / "cli.db"
    _init(db)
    res = runner.invoke(app, ["recommend", "--task", "astrology", "--db", str(db)])
    assert res.exit_code == 2


def test_cli_init_missing_file(tmp_path: Path):
    res = runner.invoke(app, ["init", str(tmp_path / "nope.yaml"), "--db", str(tmp_path / "x.db")])
    assert res.exit_code == 2
