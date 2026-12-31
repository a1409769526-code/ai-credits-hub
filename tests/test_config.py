"""配置加载：默认值、深合并、环境变量、校验、路径解析。"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from .helpers import PROJECT_ROOT
except ImportError:  # pragma: no cover
    from helpers import PROJECT_ROOT

from app.config import (  # noqa: E402
    DEFAULTS,
    EXAMPLE_CONFIG_FILE,
    TOOL_DEFAULTS,
    ConfigError,
    deep_merge,
    expand_path,
    load_config,
    resolve_config_path,
)


def _write(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        # 屏蔽可能影响路径解析的环境变量
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in ("AICH_CONFIG", "AICH_DATA_FILE", "AICH_LOG_FILE"):
            os.environ.pop(key, None)

    def test_defaults_when_file_missing(self):
        config = load_config(self.root / "missing.json")
        self.assertFalse(config.exists)
        self.assertEqual(config.server["port"], 8765)
        self.assertEqual(config.server["host"], "127.0.0.1")
        self.assertEqual(config.schedule["remind_at"], "10:05")
        self.assertEqual(config.tool_config("workbuddy"), TOOL_DEFAULTS)
        self.assertEqual(config.data_file, PROJECT_ROOT / "data" / "credits.json")
        self.assertEqual(config.log_file, PROJECT_ROOT / "data" / "app.log")

    def test_example_file_loads_and_validates(self):
        config = load_config(EXAMPLE_CONFIG_FILE)
        self.assertTrue(config.exists)
        self.assertEqual(config.warnings, [])
        # 示例只放通用安装路径或占位符，不得出现某台机器的家目录真实路径（发布前隐私要求）
        expected = {
            "workbuddy": "/opt/WorkBuddy/workbuddy",
            "qoder-cn": "/path/to/Qoder-CN/qoder-cn",
            "trae-cn": "/path/to/trae-cn/trae-cn",
        }
        for tool_id, launch in expected.items():
            tool = config.tool_config(tool_id)
            self.assertEqual(tool["launch_command"], launch)
            self.assertNotIn("_hint", tool)  # 注释键不会进入运行时配置
            self.assertIsInstance(tool["ui_profile"], dict)
        # trae-cn 必须指向国内版，不能指向国际版 ~/opt/trae
        self.assertNotIn("/opt/trae/usr/share/trae/bin", config.tool_config("trae-cn")["launch_command"])
        self.assertEqual(config.server["port"], 8765)

    def test_example_has_no_real_home_paths_or_credentials(self):
        text = EXAMPLE_CONFIG_FILE.read_text(encoding="utf-8")
        # 通用家目录前缀 + 当前用户的真实家目录（任何机器上跑都不得出现在示例里）
        for private in ("/home/", "/Users/", "/root/", str(Path.home())):
            self.assertNotIn(private, text, f"配置示例不应包含本机路径：{private}")
        lowered = text.lower()
        for secret in ("password", "passwd", "token=", "cookie:", "api_key", "secret_key", "@gmail.", "@qq.", "@163."):
            self.assertNotIn(secret, lowered, f"配置示例不应包含凭据/账号字样：{secret}")

    def test_user_values_merge_over_defaults(self):
        path = _write(
            self.root / "config.json",
            {"server": {"port": 9000}, "schedule": {"remind_per_tool": {"workbuddy": "09:00"}}, "tools": {"qoder-cn": {"launch_command": "qoder"}}},
        )
        config = load_config(path)
        self.assertEqual(config.server["port"], 9000)
        self.assertEqual(config.server["host"], "127.0.0.1")  # 深合并保留默认值
        self.assertEqual(config.schedule["remind_at"], "10:05")
        self.assertEqual(config.schedule["remind_per_tool"], {"workbuddy": "09:00"})
        self.assertEqual(config.tool_config("qoder-cn")["launch_command"], "qoder")
        self.assertTrue(config.tool_config("qoder-cn")["enabled"])
        self.assertEqual(DEFAULTS["server"]["port"], 8765)  # 默认值未被污染

    def test_env_var_selects_config_file(self):
        path = _write(self.root / "env.json", {"server": {"port": 9100}})
        with mock.patch.dict(os.environ, {"AICH_CONFIG": str(path)}):
            self.assertEqual(resolve_config_path(), path)
            self.assertEqual(load_config().server["port"], 9100)

    def test_explicit_path_wins_over_env(self):
        a = _write(self.root / "a.json", {"server": {"port": 1}})
        b = _write(self.root / "b.json", {"server": {"port": 2}})
        with mock.patch.dict(os.environ, {"AICH_CONFIG": str(b)}):
            self.assertEqual(load_config(a).server["port"], 1)

    def test_invalid_json_raises_config_error(self):
        path = self.root / "config.json"
        path.write_text("{ not json", encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_config(path)

    def test_non_object_root_raises(self):
        path = self.root / "config.json"
        path.write_text("[]", encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_config(path)

    def test_invalid_values_raise_config_error(self):
        cases = [
            {"server": {"port": "abc"}},
            {"server": {"port": 70000}},
            {"server": {"host": ""}},
            {"schedule": {"remind_at": "25:00"}},
            {"schedule": {"remind_per_tool": {"qoder-cn": "nope"}}},
            {"schedule": {"enabled": "yes"}},
            {"schedule": {"tick_seconds": 0}},
            {"schedule": {"notify_command": 5}},
            {"tools": {"workbuddy": {"launch_args": "-a"}}},
            {"tools": {"workbuddy": {"expiry_days": -1}}},
            {"tools": {"workbuddy": "not-an-object"}},
            {"adapter_modules": "module"},
            {"default_refresh_time": "noon"},
        ]
        for index, data in enumerate(cases):
            with self.subTest(index):
                path = _write(self.root / f"cfg{index}.json", data)
                with self.assertRaises(ConfigError):
                    load_config(path)

    def test_unknown_tool_id_only_warns(self):
        path = _write(self.root / "config.json", {"tools": {"does-not-exist": {"launch_command": "x"}}})
        config = load_config(path)
        self.assertTrue(any("does-not-exist" in w for w in config.warnings))

    def test_data_file_resolution_order(self):
        custom = self.root / "custom.json"
        path = _write(self.root / "config.json", {"data_file": str(custom)})
        config = load_config(path)
        self.assertEqual(config.data_file, custom)
        with mock.patch.dict(os.environ, {"AICH_DATA_FILE": str(self.root / "env.json")}):
            self.assertEqual(load_config(path).data_file, self.root / "env.json")
        config = load_config(path)
        config.set_data_file(self.root / "cli.json")
        self.assertEqual(config.data_file, self.root / "cli.json")  # 命令行 > 环境变量 > 配置文件

    def test_relative_paths_resolve_against_project_root(self):
        config = load_config(self.root / "missing.json")
        self.assertEqual(config.data_file, PROJECT_ROOT / "data" / "credits.json")
        self.assertEqual(expand_path("~/x.json"), Path.home() / "x.json")
        self.assertEqual(expand_path("/abs/x.json"), Path("/abs/x.json"))
        with mock.patch.dict(os.environ, {"AICH_LOG_FILE": ""}):
            config = load_config(self.root / "missing.json")
            self.assertEqual(config.log_file, PROJECT_ROOT / "data" / "app.log")

    def test_empty_log_file_disables_file_logging(self):
        path = _write(self.root / "config.json", {"log_file": ""})
        self.assertIsNone(load_config(path).log_file)

    def test_deep_merge_returns_new_structure(self):
        base = {"a": {"b": 1, "c": 2}, "d": [1]}
        merged = deep_merge(base, {"a": {"b": 9}, "d": [2]})
        self.assertEqual(merged, {"a": {"b": 9, "c": 2}, "d": [2]})
        self.assertEqual(base, {"a": {"b": 1, "c": 2}, "d": [1]})


if __name__ == "__main__":
    unittest.main()
