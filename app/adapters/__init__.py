"""适配器注册表：内置适配器自动发现 + 外部适配器注册。

- 新增适配器：在 ``app/adapters/`` 下新建模块，定义 ``BaseAdapter`` 子类并在模块末尾
  ``register(MyAdapter)``，即会被自动发现（无需修改其它代码）。
- 外部适配器：在任意可导入模块中调用 ``register()``，再把模块名加入 config.json 的
  ``adapter_modules`` 或环境变量 ``AICH_ADAPTER_MODULES``（逗号分隔）即可加载。
"""
from __future__ import annotations

import importlib
import logging
import os
import pkgutil
import re
import sys
from typing import Any, Iterable

from ..core import parse_hhmm
from .base import (
    AdapterError,
    BaseAdapter,
    ClaimOutcome,
    ClaimStatus,
    LaunchOutcome,
    LoginProbe,
    LoginState,
)

ADAPTER_MODULES_ENV = "AICH_ADAPTER_MODULES"
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_REGISTRY: dict[str, BaseAdapter] = {}

__all__ = [
    "AdapterError",
    "BaseAdapter",
    "ClaimOutcome",
    "ClaimStatus",
    "LaunchOutcome",
    "LoginProbe",
    "LoginState",
    "adapter_ids",
    "all_adapters",
    "discover",
    "get_adapter",
    "load_extra_modules",
    "register",
    "unregister",
]


def _validate(adapter: BaseAdapter) -> None:
    errors = []
    if not adapter.id or not _ID_RE.match(adapter.id):
        errors.append("id 必须是小写字母/数字/连字符")
    if not adapter.name:
        errors.append("name 不能为空")
    if isinstance(adapter.daily_amount, bool) or not isinstance(adapter.daily_amount, (int, float)) or adapter.daily_amount <= 0:
        errors.append("daily_amount 必须是正数")
    if adapter.refresh_time is not None:
        try:
            parse_hhmm(adapter.refresh_time)
        except ValueError:
            errors.append("refresh_time 必须是 None 或 HH:MM")
    if not adapter.claim_steps:
        errors.append("claim_steps 不能为空")
    if errors:
        raise AdapterError(f"{type(adapter).__name__} 定义不合法：{'；'.join(errors)}")


def register(adapter: BaseAdapter | type[BaseAdapter], *, replace: bool = False) -> BaseAdapter:
    """注册适配器（可传入类或实例）。ID 重复或定义不合法时抛 AdapterError。"""
    if isinstance(adapter, type):
        adapter = adapter()
    if not isinstance(adapter, BaseAdapter):
        raise AdapterError("适配器必须继承 BaseAdapter")
    _validate(adapter)
    if adapter.id in _REGISTRY and not replace:
        raise AdapterError(f"适配器 id 重复：{adapter.id}")
    _REGISTRY[adapter.id] = adapter
    return adapter


def unregister(tool_id: str) -> None:
    _REGISTRY.pop(tool_id, None)


def get_adapter(tool_id: str) -> BaseAdapter | None:
    return _REGISTRY.get(tool_id)


def adapter_ids() -> list[str]:
    return [a.id for a in all_adapters()]


def all_adapters() -> list[BaseAdapter]:
    """按 (order, id) 排序的全部已注册适配器实例。"""
    return sorted(_REGISTRY.values(), key=lambda a: (getattr(a, "order", 100), a.id))


def discover() -> list[str]:
    """导入本包下除 base/_ 开头之外的模块；单个模块失败只记录日志、不影响其它适配器。"""
    loaded = []
    for info in pkgutil.iter_modules(__path__):
        if info.ispkg or info.name.startswith("_") or info.name == "base":
            continue
        try:
            importlib.import_module(f"{__name__}.{info.name}")
        except Exception:  # 坏掉的适配器不应拖垮整个应用
            logging.getLogger("aich").exception("适配器模块加载失败，已跳过：adapters.%s", info.name)
            continue
        loaded.append(info.name)
    return loaded


def unregistered_adapters() -> list[BaseAdapter]:
    """包内已定义但没有调用 ``register()`` 的适配器（第二批骨架等）：只读列出，不进入看板与 ``claim --all``。"""
    discover()
    found: dict[str, BaseAdapter] = {}
    prefix = f"{__name__}."
    for name, module in list(sys.modules.items()):
        if not name.startswith(prefix) or module is None:
            continue
        for obj in vars(module).values():
            if (
                isinstance(obj, type)
                and issubclass(obj, BaseAdapter)
                and obj is not BaseAdapter
                and obj.__module__ == name
                and getattr(obj, "id", "")
                and obj.id not in _REGISTRY
                and obj.id not in found
            ):
                try:
                    found[obj.id] = obj()
                except Exception:  # 骨架构造失败不应影响列表
                    logging.getLogger("aich").exception("未注册适配器构造失败，已跳过：%s", obj.id)
    return sorted(found.values(), key=lambda a: (getattr(a, "order", 100), a.id))


def load_extra_modules(module_names: Iterable[str] | None = None) -> list[str]:
    """导入外部适配器模块（模块内自行调用 register）。也可用环境变量 AICH_ADAPTER_MODULES。"""
    names = [m for m in (module_names or []) if m]
    names += [m.strip() for m in os.environ.get(ADAPTER_MODULES_ENV, "").split(",") if m.strip()]
    loaded = []
    for name in names:
        if name in loaded:
            continue
        try:
            importlib.import_module(name)
        except Exception:
            logging.getLogger("aich").exception("外部适配器模块加载失败：%s", name)
            continue
        loaded.append(name)
    return loaded


# 导入包时自动发现内置适配器
discover()
