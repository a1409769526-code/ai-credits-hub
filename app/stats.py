"""领取历史统计与导出：按工具 / 按天的次数、成功率、失败原因分布，CSV / JSON 导出。

纯读取本地记录，不触发任何领取、不打开客户端：
- ``claims``：``tools.<id>.claims``（自动领取与手动“标记已领”都在内，按 ``source`` 区分）；
- ``runs``：``claim`` 运行摘要（Store 只保留最近 200 次），每次运行按工具展开成一行。

成功率 = 成功（success / already_claimed）/ 有效尝试；``not_open``（不在时段、未做任何尝试）不计入分母。
导出内容先经 ``redact`` 脱敏；CSV 中以 = + - @ 开头的单元格加单引号前缀，避免被表格软件当作公式。
"""
from __future__ import annotations

import csv
import io
import json
from collections import Counter
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from .core import display_width, pad, parse_iso, to_iso
from .redact import redact_obj
from .reliability import ERROR_CODES

if TYPE_CHECKING:  # pragma: no cover
    from .hub import Hub

OK_STATUSES = ("success", "already_claimed")
SKIPPED_STATUSES = ("not_open",)
MAX_RUNS = 200
CSV_COLUMNS = ("kind", "at", "date", "tool_id", "tool", "status", "code", "source")


def _parse(value: Any) -> datetime | None:
    try:
        return parse_iso(value) if isinstance(value, str) and value else None
    except ValueError:
        return None


def _since(now: datetime, days: int | None) -> datetime | None:
    """``days`` 为空或非正数表示不限制时间范围。"""
    return now - timedelta(days=days) if days and days > 0 else None


def _name_of(hub: "Hub", tool_id: str) -> str:
    try:
        return hub.name_of(tool_id)
    except KeyError:  # 已卸载的适配器 / 已停用的工具：保留历史，名称退回 ID
        return tool_id


def _rate(ok: int, total: int) -> float | None:
    return round(ok / total, 4) if total else None


def _new_tool(tool_id: str, name: str) -> dict[str, Any]:
    return {"tool_id": tool_id, "tool": name, "claims": 0, "attempts": 0, "ok": 0, "failed": 0, "skipped": 0}


def _new_day(day: str) -> dict[str, Any]:
    return {"date": day, "claims": 0, "attempts": 0, "ok": 0, "failed": 0}


def claim_records(hub: "Hub", *, since: datetime | None = None) -> list[dict[str, Any]]:
    """领取记录（最新在前），字段与 ``CSV_COLUMNS`` 一致。"""
    rows: list[dict[str, Any]] = []
    for tool_id in hub.store.tool_ids():
        for claim in hub.store.claims(tool_id):
            at = str(claim.get("claimed_at") or "")
            moment = _parse(at)
            if moment is None or (since is not None and moment < since):
                continue
            rows.append(
                {
                    "kind": "claim",
                    "at": at,
                    "date": moment.date().isoformat(),
                    "tool_id": tool_id,
                    "tool": _name_of(hub, tool_id),
                    "status": "claimed",
                    "code": "",
                    "source": str(claim.get("source") or "manual"),
                }
            )
    rows.sort(key=lambda row: (row["at"], row["tool_id"]), reverse=True)
    return rows


def run_records(hub: "Hub", *, since: datetime | None = None) -> list[dict[str, Any]]:
    """运行记录（最新在前）：每次 claim 运行的每个工具一行；dry-run 不落盘，也不在此出现。"""
    rows: list[dict[str, Any]] = []
    for run in hub.store.runs(MAX_RUNS):
        if run.get("dry_run"):
            continue
        at = str(run.get("at") or "")
        moment = _parse(at)
        if moment is None or (since is not None and moment < since):
            continue
        results = run.get("results") if isinstance(run.get("results"), dict) else {}
        for tool_id in run.get("tools") or []:
            result = results.get(tool_id) if isinstance(results.get(tool_id), dict) else {}
            status = str(result.get("status") or "")
            if not status:
                continue
            rows.append(
                {
                    "kind": "run",
                    "at": at,
                    "date": moment.date().isoformat(),
                    "tool_id": tool_id,
                    "tool": _name_of(hub, tool_id),
                    "status": status,
                    "code": str(result.get("code") or ""),
                    "source": str(run.get("mode") or "claim"),
                }
            )
    rows.sort(key=lambda row: (row["at"], row["tool_id"]), reverse=True)
    return rows


def _streak(days_with_claims: set[str], today: date) -> int:
    """连续领取天数：从今天（今天还没领则从昨天）往前数。"""
    cursor = today
    if cursor.isoformat() not in days_with_claims:
        cursor -= timedelta(days=1)
    streak = 0
    while cursor.isoformat() in days_with_claims:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def build_stats(hub: "Hub", *, days: int | None = None, now: datetime | None = None, include_records: bool = False) -> dict[str, Any]:
    """领取统计：汇总、按工具、按天、失败原因分布、领取来源。``include_records=True`` 时附带原始记录。"""
    now = now or hub.clock()
    since = _since(now, days)
    claims = claim_records(hub, since=since)
    runs = run_records(hub, since=since)

    per_tool: dict[str, dict[str, Any]] = {}
    per_day: dict[str, dict[str, Any]] = {}
    codes: Counter[str] = Counter()
    sources: Counter[str] = Counter()
    for row in claims:
        tool = per_tool.setdefault(row["tool_id"], _new_tool(row["tool_id"], row["tool"]))
        tool["claims"] += 1
        per_day.setdefault(row["date"], _new_day(row["date"]))["claims"] += 1
        sources[row["source"]] += 1
    for row in runs:
        tool = per_tool.setdefault(row["tool_id"], _new_tool(row["tool_id"], row["tool"]))
        if row["status"] in SKIPPED_STATUSES:
            tool["skipped"] += 1
            continue
        day = per_day.setdefault(row["date"], _new_day(row["date"]))
        tool["attempts"] += 1
        day["attempts"] += 1
        if row["status"] in OK_STATUSES:
            tool["ok"] += 1
            day["ok"] += 1
        else:
            tool["failed"] += 1
            day["failed"] += 1
            codes[row["code"] or f"status:{row['status']}"] += 1

    tools = sorted(per_tool.values(), key=lambda entry: entry["tool_id"])
    for entry in tools:
        entry["success_rate"] = _rate(entry["ok"], entry["attempts"])
    attempts = sum(entry["attempts"] for entry in tools)
    ok = sum(entry["ok"] for entry in tools)
    claim_days = {row["date"] for row in claims}
    stats: dict[str, Any] = {
        "generated_at": to_iso(now),
        "days": days if days and days > 0 else None,
        "since": to_iso(since) if since else None,
        "summary": {
            "claims": len(claims),
            "claim_days": len(claim_days),
            "current_streak_days": _streak(claim_days, now.date()),
            "first_claim_at": claims[-1]["at"] if claims else None,
            "last_claim_at": claims[0]["at"] if claims else None,
            "attempts": attempts,
            "ok": ok,
            "failed": attempts - ok,
            "success_rate": _rate(ok, attempts),
        },
        "per_tool": tools,
        "per_day": [per_day[key] for key in sorted(per_day)],
        "failure_reasons": [
            {"code": code, "count": count, "label": ERROR_CODES[code][2] if code in ERROR_CODES else code.removeprefix("status:")}
            for code, count in codes.most_common()
        ],
        "sources": dict(sorted(sources.items())),
    }
    if include_records:
        stats["claims"] = claims
        stats["runs"] = runs
    return stats


def _table(rows: list[list[str]]) -> list[str]:
    widths = [max(display_width(row[i]) for row in rows) for i in range(len(rows[0]))]
    return ["  ".join(pad(cell, widths[i]) for i, cell in enumerate(row)).rstrip() for row in rows]


def _percent(value: float | None) -> str:
    return "--" if value is None else f"{value * 100:.1f}%"


def format_stats(stats: dict[str, Any]) -> str:
    """统计文本（纯读取，不触发任何领取）。"""
    summary = stats["summary"]
    scope = f"最近 {stats['days']} 天（{stats['since']} 起）" if stats["since"] else "全部记录"
    lines = [f"领取统计 · {stats['generated_at']}（{scope}）"]
    if not summary["claims"] and not summary["attempts"]:
        lines.append("暂无领取与运行记录。")
        return "\n".join(lines)
    if summary["claims"]:
        lines.append(
            f"共 {summary['claims']} 次领取，覆盖 {summary['claim_days']} 天，当前连续 {summary['current_streak_days']} 天；"
            f"首次 {summary['first_claim_at']}，最近 {summary['last_claim_at']}"
        )
    else:
        lines.append("暂无领取记录。")
    if summary["attempts"]:
        lines.append(
            f"自动领取尝试 {summary['attempts']} 次：成功 {summary['ok']}，失败 {summary['failed']}，成功率 {_percent(summary['success_rate'])}"
        )
    else:
        lines.append("暂无自动领取运行记录。")
    if stats["sources"]:
        lines.append("领取来源：" + "，".join(f"{source} {count}" for source, count in stats["sources"].items()))
    if stats["per_tool"]:
        lines.append("")
        lines.append("按工具")
        lines.extend(_table([["工具", "领取", "尝试", "成功", "失败", "成功率"]] + [[
            entry["tool_id"], str(entry["claims"]), str(entry["attempts"]), str(entry["ok"]), str(entry["failed"]), _percent(entry["success_rate"])
        ] for entry in stats["per_tool"]]))
    if stats["per_day"]:
        lines.append("")
        lines.append("按天")
        lines.extend(_table([["日期", "领取", "尝试", "成功", "失败"]] + [[
            day["date"], str(day["claims"]), str(day["attempts"]), str(day["ok"]), str(day["failed"])
        ] for day in reversed(stats["per_day"])]))
    if stats["failure_reasons"]:
        lines.append("")
        lines.append("失败原因")
        lines.extend(f"  {reason['code']}  {reason['count']}  {reason['label']}" for reason in stats["failure_reasons"])
    return "\n".join(lines)


def _csv_safe(value: Any) -> str:
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@") else text


def export_data(hub: "Hub", *, fmt: str = "json", days: int | None = None, now: datetime | None = None) -> str:
    """导出领取与运行记录（脱敏后）：``json`` 或 ``csv``。"""
    stats = build_stats(hub, days=days, now=now, include_records=True)
    payload = redact_obj(
        {
            "exported_at": stats["generated_at"],
            "days": stats["days"],
            "since": stats["since"],
            "summary": stats["summary"],
            "claims": stats["claims"],
            "runs": stats["runs"],
        }
    )
    if fmt == "json":
        return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for row in payload["claims"] + payload["runs"]:
        writer.writerow([_csv_safe(row.get(column, "")) for column in CSV_COLUMNS])
    return buffer.getvalue()


__all__ = [
    "CSV_COLUMNS",
    "OK_STATUSES",
    "SKIPPED_STATUSES",
    "build_stats",
    "claim_records",
    "export_data",
    "format_stats",
    "run_records",
]
