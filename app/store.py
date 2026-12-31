"""本地存储（JSON，标准库）：领取记录、余额、待处理提醒、事件日志、领取点击台账。

数据文件结构（version 1）::

    {
      "version": 1,
      "tools": {
        "qoder-cn": {
          "claims": [{"claimed_at": "2026-12-22T10:06:00", "source": "web"}],
          "balance": {"amount": 350, "updated_at": "2026-12-22T10:06:30"},
          "attention": null,
          "clicks": [{"at": "2026-12-25T10:14:11", "period_start": "2026-12-25T10:00:00", "result": "verify_failed"}]
        }
      },
      "reminders": {"qoder-cn": {"claim": "<period_start>", "expiry": "<claimed_at>"}},
      "events": [{"at": "...", "level": "info", "code": "...", "message": "...", "tool": "qoder-cn", "detail": {...}}],
      "runs": [{"at": "...", "dry_run": false, "tools": [...], "results": {...}}]
    }

``clicks`` 是真实领取点击台账（2026-12-25 WorkBuddy“实际领到但验证失败”事故后新增）：同一领取周期内
点击过且未得到 success / already_claimed 时，Hub 再次 claim 只识别不点击，防止重复领取。
``events[].detail``（可选）携带结构化原因（错误码 / 类别 / 可否重试），供统计与调度使用。
``runs`` 是每次 claim 运行的摘要（调度“错过窗口补跑判定”的依据），只保留最近 MAX_RUNS 条。

写入采用“临时文件 + os.replace + 目录 fsync”保证原子与持久；进程内用可重入锁串行化
（看板请求线程与调度线程会并发访问）。每次写入前把上一份好状态留作 ``.bak``：
文件损坏时先隔离损坏文件，再从 ``.bak`` 恢复；``.bak`` 也不可用才从空数据开始。

多进程同步（2026-12-27）：看板进程常驻时，``python3 -m app claim`` / ``mark`` 等命令行是另一个进程
写同一个数据文件。每次读写前先比对磁盘内容，被其他进程改过就重新加载——否则看板会一直显示旧状态，
且看板随后的任何写入都会用内存旧数据覆盖掉命令行刚写入的领取记录（“本轮已领”短路正是依据这些记录）。
读取与写入之间的极小窗口内若两个进程同时写，仍是后写覆盖先写（未加跨进程文件锁）。
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from .log import get_logger

MAX_EVENTS = 500
MAX_CLICKS = 50
MAX_RUNS = 200


def _fsync_dir(directory: Path) -> None:
    """目录项落盘（POSIX）；不支持的平台 / 无权限时静默跳过。"""
    if os.name != "posix":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.backup_path = self.path.with_name(self.path.name + ".bak")
        self.recovered_from_backup = False  # 启动时主文件损坏、从 .bak 恢复
        self._lock = threading.RLock()
        self._data = self._empty()
        self._raw: bytes | None = None  # 上次读入 / 写出的磁盘内容；None = 文件不存在
        self._rejected: bytes | None = None  # 运行期间读到且无法解析的内容（只告警一次）
        self._load()

    # ---- 读写文件 --------------------------------------------------------
    @staticmethod
    def _empty() -> dict[str, Any]:
        return {"version": 1, "tools": {}, "reminders": {}, "events": [], "runs": []}

    def _read_raw(self) -> bytes | None:
        """磁盘上的完整内容；文件不存在或暂时读不到返回 None。"""
        try:
            return self.path.read_bytes()
        except OSError:
            return None

    def _load(self) -> None:
        raw = self._read_raw()
        if raw is None:
            return  # 文件不存在（或被用户删除）：不自动从备份复活，尊重“清空”的意图
        try:
            data = self._parse(raw)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            restored = self._restore_from_backup()
            if restored is None:
                self._quarantine(exc)
            else:
                corrupt = self.path.with_name(f"{self.path.name}.corrupt-{datetime.now().strftime('%Y%m%d-%H%M%S')}")
                try:
                    os.replace(self.path, corrupt)
                except OSError:
                    corrupt = None
                self._raw = None
                self._data = restored
                self.recovered_from_backup = True
                self._save()
                get_logger().warning(
                    "数据文件 %s 损坏（%s），已从备份 %s 恢复%s", self.path, exc, self.backup_path, f"，损坏文件保留为 {corrupt}" if corrupt else ""
                )
            return
        self._raw = raw
        self._data = data

    def _sync(self) -> None:
        """磁盘内容被其他进程改过时重新加载；文件被删则保留内存数据（下次写入会重建）。"""
        raw = self._read_raw()
        if raw is None or raw == self._raw or raw == self._rejected:
            return
        self._adopt(raw, quarantine=False)

    def _adopt(self, raw: bytes, *, quarantine: bool) -> None:
        """解析并采用磁盘内容。启动时损坏 → 隔离备份后从空数据继续；运行期间损坏 → 保留现有数据，不动文件。"""
        try:
            data = self._parse(raw)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            if quarantine:
                self._quarantine(exc)
            elif raw != self._rejected:
                self._rejected = raw
                get_logger().warning("数据文件 %s 无法解析（%s），沿用内存中的数据，未改动文件", self.path, exc)
            return
        self._rejected = None
        self._raw = raw
        self._data = data

    def _parse(self, raw: bytes) -> dict[str, Any]:
        if not isinstance(raw, (bytes, bytearray)):
            raise ValueError("根节点必须是 JSON 对象")
        document = json.loads(raw.decode("utf-8"))
        if not isinstance(document, dict):
            raise ValueError("根节点必须是 JSON 对象")
        data = self._empty()
        tools = document.get("tools")
        if isinstance(tools, dict):
            for tool_id, tool in tools.items():
                if isinstance(tool, dict):
                    data["tools"][str(tool_id)] = _clean_tool(tool)
        if isinstance(document.get("reminders"), dict):
            data["reminders"] = {
                str(k): {str(kk): str(vv) for kk, vv in v.items()}
                for k, v in document["reminders"].items()
                if isinstance(v, dict)
            }
        if isinstance(document.get("events"), list):
            data["events"] = [e for e in document["events"] if isinstance(e, dict)]
        if isinstance(document.get("runs"), list):
            data["runs"] = [_clean_run(r) for r in document["runs"] if isinstance(r, dict)]
        return data

    def _restore_from_backup(self) -> dict[str, Any] | None:
        """``.bak`` 存在且可解析时返回其数据，否则 None（只读，不改任何文件）。"""
        try:
            return self._parse(self.backup_path.read_bytes())
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def _quarantine(self, error: Exception) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = self.path.with_name(f"{self.path.name}.corrupt-{stamp}")
        try:
            os.replace(self.path, backup)
            self._raw = None
            get_logger().warning("数据文件损坏，已备份为 %s 并从空数据继续（%s）", backup, error)
        except OSError as exc:
            get_logger().warning("数据文件损坏且无法备份（%s）：%s", error, exc)
        self._data = self._empty()

    def _save(self) -> None:
        payload = json.dumps(self._data, ensure_ascii=False, indent=2).encode("utf-8")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._write_atomic(self.path, payload)
        if self._raw is not None:
            # 上一份好状态留作备份（之后才是新内容）；备份失败不影响主写入
            try:
                self._write_atomic(self.backup_path, self._raw, fsync_dir=False)
            except OSError as exc:
                get_logger().warning("无法更新数据备份 %s：%s", self.backup_path, exc)
        self._raw = payload

    def _write_atomic(self, target: Path, payload: bytes, *, fsync_dir: bool = True) -> None:
        tmp = target.with_name(target.name + ".tmp")
        with open(tmp, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
        if fsync_dir:
            _fsync_dir(target.parent)

    # ---- 工具数据 --------------------------------------------------------
    def _tool(self, tool_id: str) -> dict[str, Any]:
        return self._data["tools"].setdefault(tool_id, _clean_tool({}))

    def tool_data(self, tool_id: str) -> dict[str, Any]:
        """返回某个工具的完整数据副本（不存在则返回空结构）。"""
        with self._lock:
            self._sync()
            return json.loads(json.dumps(self._tool(tool_id), ensure_ascii=False))

    def claims(self, tool_id: str) -> list[dict[str, Any]]:
        return self.tool_data(tool_id)["claims"]

    def tool_ids(self) -> list[str]:
        """有本地记录的工具 ID（含已停用 / 已卸载的工具），按名称排序。"""
        with self._lock:
            self._sync()
            return sorted(self._data["tools"])

    # ---- 领取记录 --------------------------------------------------------
    def add_claim(self, tool_id: str, claimed_at: str, source: str = "manual") -> dict[str, Any]:
        """追加一条领取记录（同一时间戳去重）。"""
        with self._lock:
            self._sync()
            tool = self._tool(tool_id)
            for record in tool["claims"]:
                if record.get("claimed_at") == claimed_at:
                    return dict(record)
            record = {"claimed_at": claimed_at, "source": source}
            tool["claims"].append(record)
            tool["claims"].sort(key=lambda r: r.get("claimed_at") or "")
            self._save()
            return dict(record)

    def remove_claims_since(self, tool_id: str, since_iso: str) -> int:
        """删除 claimed_at >= since_iso 的记录（用于“撤销本轮标记”），返回删除条数。"""
        with self._lock:
            self._sync()
            tool = self._tool(tool_id)
            keep = [r for r in tool["claims"] if (r.get("claimed_at") or "") < since_iso]
            removed = len(tool["claims"]) - len(keep)
            tool["claims"] = keep
            if removed:
                self._save()
            return removed

    # ---- 领取点击台账（防重复点击） ---------------------------------------
    def add_click(self, tool_id: str, at: str, period_start: str, result: str) -> dict[str, Any]:
        """记录一次真实领取点击及其结果（每次调用都是一次独立点击，不按时间合并；只保留最近 MAX_CLICKS 条）。"""
        with self._lock:
            self._sync()
            tool = self._tool(tool_id)
            record = {"at": at, "period_start": period_start, "result": result}
            tool["clicks"].append(record)
            tool["clicks"].sort(key=lambda r: r.get("at") or "")
            del tool["clicks"][:-MAX_CLICKS]
            self._save()
            return dict(record)

    def clicks_since(self, tool_id: str, since_iso: str) -> list[dict[str, Any]]:
        """since_iso 之后（含）的领取点击记录，按时间升序。"""
        with self._lock:
            self._sync()
            return [dict(r) for r in self._tool(tool_id)["clicks"] if (r.get("at") or "") >= since_iso]

    def remove_clicks_since(self, tool_id: str, since_iso: str) -> int:
        """删除 at >= since_iso 的点击记录（撤销本轮标记时一并清空），返回删除条数。"""
        with self._lock:
            self._sync()
            tool = self._tool(tool_id)
            keep = [r for r in tool["clicks"] if (r.get("at") or "") < since_iso]
            removed = len(tool["clicks"]) - len(keep)
            tool["clicks"] = keep
            if removed:
                self._save()
            return removed

    # ---- 余额 ------------------------------------------------------------
    def set_balance(self, tool_id: str, amount: float, updated_at: str, *, source: str = "manual", unit: str | None = None, verified: bool = False) -> dict[str, Any]:
        """记录余额。``source`` = 来源（manual = 用户手动录入；其它值只应由真正读取了客户端的适配器写入），
        ``verified`` 表示是否由工具实际核验过——手动录入永远不是核验过的值。"""
        with self._lock:
            self._sync()
            balance = {"amount": amount, "updated_at": updated_at, "source": source or "manual", "verified": bool(verified)}
            if unit:
                balance["unit"] = unit
            self._tool(tool_id)["balance"] = balance
            self._save()
            return dict(balance)

    # ---- 需人工处理（登录失效 / 验证码） ---------------------------------
    def set_attention(self, tool_id: str, info: dict[str, Any] | None) -> None:
        with self._lock:
            self._sync()
            self._tool(tool_id)["attention"] = info
            self._save()

    # ---- 提醒去重标记 ----------------------------------------------------
    def reminder_marker(self, tool_id: str, kind: str) -> str | None:
        with self._lock:
            self._sync()
            return self._data["reminders"].get(tool_id, {}).get(kind)

    def set_reminder_marker(self, tool_id: str, kind: str, value: str) -> None:
        with self._lock:
            self._sync()
            self._data["reminders"].setdefault(tool_id, {})[kind] = value
            self._save()

    # ---- 事件日志 --------------------------------------------------------
    def add_event(
        self,
        level: str,
        code: str,
        message: str,
        tool_id: str | None = None,
        at_iso: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """追加事件。``detail``（可选）只放结构化的非敏感字段（错误码 / 类别 / 可否重试等）。"""
        event = {
            "at": at_iso or datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "level": level,
            "code": code,
            "message": message,
            "tool": tool_id,
        }
        if isinstance(detail, dict) and detail:
            event["detail"] = json.loads(json.dumps(detail, ensure_ascii=False, default=str))
        with self._lock:
            self._sync()
            self._data["events"].append(event)
            del self._data["events"][:-MAX_EVENTS]
            self._save()
        return json.loads(json.dumps(event, ensure_ascii=False))

    def events(self, limit: int = 50) -> list[dict[str, Any]]:
        """最新在前（深拷贝，调用方修改不影响存储）。"""
        with self._lock:
            self._sync()
            return json.loads(json.dumps(list(reversed(self._data["events"][-limit:])), ensure_ascii=False))

    # ---- 领取运行历史（调度补跑判定的依据） ---------------------------------
    def add_run(self, run: dict[str, Any]) -> dict[str, Any]:
        """记录一次 claim 运行摘要：{at, dry_run, mode, tools: [...], results: {tool_id: {status, code}}}。"""
        record = _clean_run({**run, "at": run.get("at") or datetime.now().strftime("%Y-%m-%dT%H:%M:%S")})
        with self._lock:
            self._sync()
            self._data["runs"].append(record)
            self._data["runs"].sort(key=lambda r: r.get("at") or "")
            del self._data["runs"][:-MAX_RUNS]
            self._save()
        return json.loads(json.dumps(record, ensure_ascii=False))

    def runs(self, limit: int = 50) -> list[dict[str, Any]]:
        """最新在前。"""
        with self._lock:
            self._sync()
            return json.loads(json.dumps(list(reversed(self._data["runs"][-limit:])), ensure_ascii=False))

    def last_run(self) -> dict[str, Any] | None:
        with self._lock:
            self._sync()
            return dict(self._data["runs"][-1]) if self._data["runs"] else None


def _clean_run(run: dict[str, Any]) -> dict[str, Any]:
    results = run.get("results") if isinstance(run.get("results"), dict) else {}
    return {
        "at": str(run.get("at") or ""),
        "dry_run": bool(run.get("dry_run", False)),
        "mode": str(run.get("mode") or "claim"),
        "tools": [str(t) for t in (run.get("tools") or []) if isinstance(t, str)],
        "results": {
            str(tool_id): {
                "status": str((result or {}).get("status") or "") if isinstance(result, dict) else str(result or ""),
                "code": str((result or {}).get("code") or "") if isinstance(result, dict) else "",
            }
            for tool_id, result in results.items()
        },
    }


def _clean_tool(tool: dict[str, Any]) -> dict[str, Any]:
    claims = [
        {"claimed_at": str(c.get("claimed_at")), "source": str(c.get("source") or "manual")}
        for c in (tool.get("claims") or [])
        if isinstance(c, dict) and isinstance(c.get("claimed_at"), str)
    ]
    clicks = [
        {
            "at": str(c.get("at")),
            "period_start": str(c.get("period_start") or ""),
            "result": str(c.get("result") or ""),
        }
        for c in (tool.get("clicks") or [])
        if isinstance(c, dict) and isinstance(c.get("at"), str)
    ]
    balance = tool.get("balance")
    attention = tool.get("attention")
    return {
        "claims": claims,
        "clicks": clicks,
        "balance": dict(balance) if isinstance(balance, dict) else None,
        "attention": dict(attention) if isinstance(attention, dict) else None,
    }
