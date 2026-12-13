"""quota-pilot 命令行入口。"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Optional

import typer

from . import __version__
from .grants import GrantsFileError, import_grants
from . import radar
from .ledger import Ledger, UNITS, utcnow
from .probe import probe_models
from .providers import get_adapter
from .recommend import TASKS, recommend as recommend_model

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="额度管家 quota-pilot：百炼/DeepSeek 免费额度的本地台账 + 用量代理。",
)

DB_OPTION = typer.Option(None, "--db", help="台账路径，默认 ~/.quota-pilot/ledger.db")
JSON_OPTION = typer.Option(False, "--json", help="输出 JSON")


def _ledger(db: Optional[str]) -> Ledger:
    ledger = Ledger(db)
    ledger.init_schema()
    return ledger


def _print_table(headers: list[str], rows: list[list[str]]) -> None:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))
    line = "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
    print(line)
    print("  ".join("-" * w for w in widths))
    for row in rows:
        print("  ".join(str(c).ljust(widths[i]) for i, c in enumerate(row)))


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"quota-pilot {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(False, "--version", callback=_version_callback, is_eager=True, help="显示版本"),
) -> None:
    """额度管家：把国产 LLM 的免费额度管起来。"""


@app.command()
def init(
    grants_file: Optional[Path] = typer.Argument(None, help="额度目录 YAML，例如 examples/bailian-grants.example.yaml"),
    db: Optional[str] = DB_OPTION,
    replace: bool = typer.Option(False, "--replace", help="清空台账后重建（额度/用量/状态/价格，雷达卡保留；校验失败不清空，写入失败自动回滚）"),
) -> None:
    """导入额度目录到本地台账。"""
    if grants_file is None:
        typer.echo("用法：quota-pilot init examples/bailian-grants.example.yaml", err=True)
        raise typer.Exit(code=2)
    ledger = _ledger(db)
    try:
        result = import_grants(grants_file, ledger, replace=replace)
    except GrantsFileError as exc:
        typer.echo(f"导入失败：{exc}", err=True)
        raise typer.Exit(code=2)
    typer.echo(
        f"已导入 {result['models']} 个模型、{result['grants_added']} 条额度"
        f"（跳过重复 {result['grants_skipped']} 条）、{result['pricing_added']} 条价格"
    )
    typer.echo(f"台账：{ledger.path}")


@app.command()
def status(
    db: Optional[str] = DB_OPTION,
    json_out: bool = typer.Option(False, "--json", help="输出 JSON"),
    provider: Optional[str] = typer.Option(None, "--provider", help="只显示某个供应商"),
) -> None:
    """按供应商/模型列出剩余额度、已用比例、到期日、状态。"""
    ledger = _ledger(db)
    rows = [s.to_dict() for s in ledger.status()]
    links = ledger.card_links()
    if links and not json_out:
        for r in rows:
            card_name = links.get((r["provider"], r["model"]))
            if card_name:
                r["model"] = r["model"] + "(雷达:" + str(card_name) + ")"
    if provider:
        rows = [r for r in rows if r["provider"] == provider]
    if json_out:
        typer.echo(json.dumps({"models": rows, "count": len(rows)}, ensure_ascii=False, indent=2))
        return
    if not rows:
        typer.echo("台账为空，先跑：quota-pilot init examples/bailian-grants.example.yaml")
        return
    table = []
    for r in rows:
        ratio = "-" if not r["allocated"] else f"{r['used_ratio'] * 100:.1f}%"
        table.append(
            [
                r["provider"],
                r["model"],
                r["unit"],
                f"{r['remaining']:.0f}",
                f"{r['allocated']:.0f}",
                f"{r['used']:.0f}",
                ratio,
                (r["expires_at"] or "-")[:10],
                "-" if r["days_left"] is None else str(r["days_left"]),
                r["state"],
                f"{r['estimated_used']:.0f}" if r["estimated_used"] else "-",
                r["source"],
            ]
        )
    _print_table(
        [
            "PROVIDER",
            "MODEL",
            "UNIT",
            "REMAIN",
            "GRANT",
            "USED",
            "USED%",
            "EXPIRES",
            "D-LEFT",
            "STATE",
            "EST",
            "SOURCE",
        ],
        table,
    )
    active = sum(1 for r in rows if r["state"] == "active")
    typer.echo(f"\n共 {len(rows)} 条额度记录，{active} 条 active。")


@app.command()
def expiring(
    days: int = typer.Option(14, "--days", "-d", help="N 天内到期"),
    db: Optional[str] = DB_OPTION,
    json_out: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """列出 N 天内到期的额度及剩余量。"""
    ledger = _ledger(db)
    items = ledger.expiring(days=days)
    if json_out:
        typer.echo(json.dumps({"days": days, "items": items, "count": len(items)}, ensure_ascii=False, indent=2))
        return
    if not items:
        typer.echo(f"{days} 天内没有到期的额度。")
        return
    _print_table(
        ["PROVIDER", "MODEL", "UNIT", "EXPIRING", "REMAIN", "EXPIRES", "D-LEFT"],
        [
            [
                i["provider"],
                i["model"],
                i["unit"],
                f"{i['amount_expiring']:.0f}",
                f"{i.get('remaining', 0):.0f}",
                i["expires_at"][:10],
                str(i["days_left"]),
            ]
            for i in items
        ],
    )
    typer.echo(f"\n{days} 天内到期 {len(items)} 个模型，记得先烧。")


@app.command()
def recommend(
    task: str = typer.Option(..., "--task", "-t", help=f"任务类型：{'/'.join(TASKS)}"),
    db: Optional[str] = DB_OPTION,
    json_out: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """按任务推荐模型：先烧最早到期的免费额度。"""
    ledger = _ledger(db)
    try:
        rec = recommend_model(ledger, task)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2)
    if json_out:
        typer.echo(json.dumps(rec.to_dict(), ensure_ascii=False, indent=2))
        return
    if not rec.found:
        typer.echo(rec.reason)
        return
    tag = "付费" if rec.paid else "免费额度"
    typer.echo(f"task={rec.task}  →  {rec.provider}/{rec.model}  [{tag}]")
    if not rec.paid:
        typer.echo(f"剩余 {rec.remaining:.0f} {rec.unit}，到期 {rec.expires_at[:10] if rec.expires_at else '-'}（{rec.days_left} 天）")
    if rec.price_note:
        typer.echo(f"价格：{rec.price_note}")
    typer.echo(f"理由：{rec.reason}")
    if rec.alternatives and len(rec.alternatives) > 1:
        typer.echo("备选：" + ", ".join(f"{a['provider']}/{a['model']}" for a in rec.alternatives[1:]))


@app.command()
def record(
    provider: str = typer.Option(..., "--provider", "-p", help="bailian / deepseek"),
    model: str = typer.Option(..., "--model", "-m"),
    tokens: Optional[float] = typer.Option(None, "--tokens", help="Token 用量（等价 --amount + --unit tokens）"),
    amount: Optional[float] = typer.Option(None, "--amount", help="用量数值"),
    unit: str = typer.Option("tokens", "--unit", help=f"单位：{'/'.join(UNITS)}"),
    source: str = typer.Option("manual", "--source", help="proxy / manual / probe"),
    note: Optional[str] = typer.Option(None, "--note", help="备注，写进 meta"),
    db: Optional[str] = DB_OPTION,
) -> None:
    """手动记一笔用量。"""
    if tokens is None and amount is None:
        typer.echo("要么给 --tokens，要么给 --amount（可配 --unit）", err=True)
        raise typer.Exit(code=2)
    value = tokens if tokens is not None else amount
    if tokens is not None:
        unit = "tokens"
    if unit not in UNITS:
        typer.echo(f"不支持的 unit：{unit}", err=True)
        raise typer.Exit(code=2)
    ledger = _ledger(db)
    event_id = ledger.add_usage(provider, model, float(value), unit=unit, source=source, meta={"note": note} if note else None)
    after = [s for s in ledger.status() if s.provider == provider and s.model == model]
    typer.echo(f"已记账 #{event_id}：{provider}/{model} 用掉 {value:.0f} {unit}（source={source}）")
    for s in after:
        if s.unit == unit:
            typer.echo(f"剩余 {s.remaining:.0f} {unit} / 共 {s.allocated:.0f}（{s.state}）")


@app.command()
def balance(
    provider: str = typer.Option("deepseek", "--provider", "-p", help="目前只有 deepseek 有官方余额接口"),
    db: Optional[str] = DB_OPTION,
) -> None:
    """直查供应商官方余额（需要环境变量里的 key）。"""
    try:
        adapter = get_adapter(provider)
    except KeyError:
        typer.echo(f"未知供应商：{provider}", err=True)
        raise typer.Exit(code=2)
    result = adapter.fetch_balance()
    mine = [m for m in _ledger(db).status() if m.provider == provider]
    result["local"] = {"models": len(mine), "remaining": {m.model: m.remaining for m in mine}}
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command()
def proxy(
    port: int = typer.Option(8787, "--port", help="监听端口（只绑 127.0.0.1）"),
    db: Optional[str] = DB_OPTION,
    default_provider: str = typer.Option("bailian", "--default-provider", help="无法从 model 前缀判断时走哪家"),
    token: Optional[str] = typer.Option(
        None, "--token", help="代理访问 token（不填则读 QUOTA_PILOT_PROXY_TOKEN，再不填每次启动随机生成并打印）"
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """起本地 OpenAI 兼容用量代理，自动记账。"""
    from .proxy import ProxyConfig, serve

    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    if default_provider not in ("bailian", "deepseek"):
        typer.echo("--default-provider 只能是 bailian 或 deepseek", err=True)
        raise typer.Exit(code=2)
    serve(ProxyConfig(port=port, db=db, default_provider=default_provider, token=token))


@app.command()
def probe(
    model: Optional[list[str]] = typer.Option(None, "--model", "-m", help="只探测这些模型，可重复"),
    db: Optional[str] = DB_OPTION,
    dry_run: bool = typer.Option(False, "--dry-run", help="只列出会探测哪些模型"),
    yes: bool = typer.Option(False, "--yes", "-y", help="真的发请求（不加只打印计划）"),
    timeout: float = typer.Option(15.0, "--timeout"),
) -> None:
    """对配置内模型发最小请求探测是否耗尽（默认只打印计划，加 --yes 才真发请求）。"""
    if not yes and not dry_run:
        typer.echo("默认只打印计划，不发任何请求；确认要探活请加 --yes。")
        dry_run = True
    ledger = _ledger(db)
    results = probe_models(ledger, models=model, timeout=timeout, dry_run=dry_run)
    if not results:
        typer.echo("没有可探测的模型（台账为空或都非 chat 类）。")
        return
    _print_table(
        ["PROVIDER", "MODEL", "BEFORE", "ACTION"],
        [[r["provider"], r["model"], r["state_before"], r.get("action", "-")] for r in results],
    )
    drifts = [r for r in results if r.get("drift_hint")]
    if drifts:
        typer.echo("")
        typer.echo(
            f"{len(drifts)} 个模型探测存活但台账标记耗尽，台账可能漂移，建议跑 quota-pilot reconcile 对账。"
        )


@app.command()
def reconcile(
    db: Optional[str] = DB_OPTION,
    from_file: Optional[str] = typer.Option(
        None, "--from-file", help="CSV（model,used[,unit]），第一行可为表头"
    ),
    apply: bool = typer.Option(False, "--apply", help="按控制台数字修正台账（记一条 reconcile 事件）"),
    provider: str = typer.Option("bailian", "--provider", help="这些数字属于哪个供应商"),
    unit: str = typer.Option("tokens", "--unit", help="CSV 未写单位时的默认单位"),
) -> None:
    """用百炼控制台抄下来的「已用」数字对账，输出漂移并可选修正台账。"""
    ledger = _ledger(db)
    rows = ledger.status()

    def lookup(model: str, u: str) -> Any:
        for row in rows:
            if row.model == model and row.unit == u:
                return row
        return None

    entries: list[tuple[str, str, float]] = []
    if from_file:
        path = Path(from_file).expanduser()
        if not path.exists():
            typer.echo(f"找不到文件：{path}")
            raise typer.Exit(code=2)
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 2:
                continue
            model, used = parts[0], parts[1]
            row_unit = parts[2] if len(parts) > 2 and parts[2] else unit
            if model.lower() in ("model", "模型"):
                continue
            try:
                entries.append((model, row_unit, float(used)))
            except ValueError:
                typer.echo(f"跳过无法解析的行：{line}")
    else:
        typer.echo("逐条输入：模型名 已用数字（直接回车结束）")
        while True:
            model = typer.prompt("model", default="", show_default=False)
            if not model:
                break
            used_raw = typer.prompt("used", default="", show_default=False)
            if not used_raw:
                break
            try:
                entries.append((model.strip(), unit, float(used_raw)))
            except ValueError:
                typer.echo("数字不合法，跳过")

    if not entries:
        typer.echo("没有可对账的数据。")
        return

    report: list[list[str]] = []
    drift_count = 0
    for model, row_unit, console_used in entries:
        status = lookup(model, row_unit)
        if status is None:
            report.append([provider, model, row_unit, "-", f"{console_used:.0f}", "-", "台账无此模型"])
            continue
        diff = console_used - status.used
        ratio = "0.0%" if not status.used else f"{diff / status.used * 100:+.1f}%"
        drift = abs(diff) > max(1.0, status.used * 0.01)
        drift_count += 1 if drift else 0
        report.append(
            [
                provider,
                model,
                row_unit,
                f"{status.used:.0f}",
                f"{console_used:.0f}",
                ratio,
                "漂移" if drift else "一致",
            ]
        )
        if apply and diff:
            ledger.add_usage(
                provider,
                model,
                diff,
                unit=row_unit,
                source="reconcile",
                meta={"console_used": console_used, "ledger_used": status.used},
            )
            ledger.mark_reconciled(provider, model)

    _print_table(
        ["PROVIDER", "MODEL", "UNIT", "LEDGER", "CONSOLE", "DIFF%", "VERDICT"], report
    )
    if apply:
        typer.echo("")
        typer.echo(f"已按控制台数字修正 {sum(1 for e in entries)} 条，其中 {drift_count} 条有漂移。")
    else:
        typer.echo("")
        typer.echo(f"{drift_count} 条有漂移；确认无误后加 --apply 写回台账。")
    typer.echo("提示：百炼没有余额接口，台账数字来自本地记账，控制台才是权威值。")


@app.command()
def mcp(
    db: Optional[str] = DB_OPTION,
    read_only: bool = typer.Option(False, "--read-only", help="关闭 record_usage 写工具"),
) -> None:
    """以 stdio 方式启动 MCP server。"""
    from .mcp_server import run_mcp

    logging.basicConfig(level=logging.WARNING)
    run_mcp(db_path=db, read_only=read_only)


radar_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="免费额度雷达卡：人工录入免费额度、到期提醒、验证结果与领取关联。",
)
app.add_typer(radar_app, name="radar")


def _card_line(card: dict) -> str:
    """radar list 的一行摘要。"""
    expires = str(card.get("expires_at") or "未知")
    left = card.get("_days_left")
    when = expires + "（还剩 " + str(left) + " 天）" if left is not None else expires
    head = "#" + str(card.get("id")) + " " + str(card.get("name")) + "｜" + str(card.get("category"))
    tail = "｜" + str(card.get("claim_status")) + "｜" + str(card.get("verify_result"))
    return head + "｜到期 " + when + tail + "｜验证 " + str(card.get("verified_at") or "未知")


@radar_app.command("add")
def radar_add(
    from_file: str = typer.Option(..., "--from-file", help="卡片 YAML 文件（单张或列表）"),
    yes: bool = typer.Option(False, "--yes", "-y", help="确认后真的入库（不加只打印全文）"),
    db: Optional[str] = DB_OPTION,
) -> None:
    """建雷达卡：先打印 12 字段全文，加 --yes 才写库。"""
    try:
        cards = radar.load_cards_file(from_file)
    except radar.RadarCardError as exc:
        typer.echo("卡片校验失败：" + str(exc), err=True)
        raise typer.Exit(code=2)
    for index, card in enumerate(cards, start=1):
        typer.echo("== 卡片 " + str(index) + "/" + str(len(cards)) + " ==")
        typer.echo(radar.format_card(card))
        typer.echo("")
    if not yes:
        typer.echo("已打印，确认后加 --yes 入库。")
        return
    ledger = _ledger(db)
    ids = [ledger.add_card(card) for card in cards]
    typer.echo("已入库 " + str(len(ids)) + " 张雷达卡，id：" + ", ".join(str(i) for i in ids))


@radar_app.command("list")
def radar_list(
    json_out: bool = typer.Option(False, "--json", help="输出 JSON"),
    db: Optional[str] = DB_OPTION,
) -> None:
    """按到期日分组列出雷达卡：即将到期 / 今日新上 / 已过期。"""
    ledger = _ledger(db)
    radar.refresh_expired(ledger)
    cards = ledger.list_cards()
    for card in cards:
        card["_days_left"] = radar.days_left(card)
    if json_out:
        payload = []
        for card in cards:
            item = {k: v for k, v in card.items() if not k.startswith("_")}
            item["days_left"] = card["_days_left"]
            payload.append(item)
        typer.echo(json.dumps(payload, ensure_ascii=False))
        return
    groups = radar.group_cards(cards)
    for title, items in groups.items():
        typer.echo("== " + title + "：" + str(len(items)) + " 张 ==")
        if not items:
            typer.echo("  （无）")
        for card in items:
            typer.echo("  " + _card_line(card))
        typer.echo("")
    typer.echo(radar.summary_line(cards))


@radar_app.command("verify")
def radar_verify(
    card_id: int = typer.Argument(..., help="卡片 id"),
    result: str = typer.Option(..., "--result", help="真能领 / 已失效 / 待验证（英文别名 ok/failed/pending 也可）"),
    db: Optional[str] = DB_OPTION,
) -> None:
    """记录一次验证结果，并推进最后验证时间。"""
    canon = radar.canonical_radar_enum("verify_result", result)
    if canon is None:
        typer.echo("--result " + radar.radar_enum_error("verify_result", result), err=True)
        raise typer.Exit(code=2)
    result = canon
    ledger = _ledger(db)
    try:
        card = ledger.update_verify(card_id, result)
    except LookupError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1)
    typer.echo(
        "已记录：#" + str(card["id"]) + " " + str(card["name"]) + " → "
        + str(card["verify_result"]) + "（" + str(card["verified_at"]) + "）"
    )


@radar_app.command("claim")
def radar_claim(
    card_id: int = typer.Argument(..., help="卡片 id"),
    link_model: Optional[str] = typer.Option(None, "--link-model", help="关联台账模型，如 bailian/qwen-plus"),
    db: Optional[str] = DB_OPTION,
) -> None:
    """标已领；--link-model 把卡和台账模型绑定，status 里回显雷达来源。"""
    provider = model = None
    if link_model:
        if "/" not in link_model:
            typer.echo("--link-model 要写成 provider/model", err=True)
            raise typer.Exit(code=2)
        provider, model = link_model.split("/", 1)
    ledger = _ledger(db)
    try:
        card = ledger.mark_claimed(card_id, provider=provider, model=model)
    except LookupError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1)
    message = "已标记：#" + str(card["id"]) + " " + str(card["name"]) + " → " + str(card["claim_status"])
    if card["link_model"]:
        message += "，关联 " + str(card["link_model"])
    typer.echo(message)


@radar_app.command("export")
def radar_export(
    output: Optional[str] = typer.Option(None, "--output", "-o", help="写入文件，默认打到 stdout"),
    db: Optional[str] = DB_OPTION,
) -> None:
    """导出 YAML：字段齐全、按到期日排序，不含任何凭据。"""
    ledger = _ledger(db)
    cards = ledger.list_cards()
    text = radar.export_yaml(cards)
    if output:
        Path(output).expanduser().write_text(text, encoding="utf-8")
        typer.echo("已导出 " + str(len(cards)) + " 张卡到 " + output)
        return
    typer.echo(text, nl=False)


if __name__ == "__main__":
    app()
