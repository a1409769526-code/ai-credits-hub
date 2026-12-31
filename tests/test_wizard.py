"""配置向导：交互生成、只读校验、示例；敏感项只提示、不落明文输出。全部使用假输入 / 临时目录。"""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

try:
    from .helpers import discover
except ImportError:  # pragma: no cover
    from helpers import discover

discover()

from app.cli import main  # noqa: E402
from app.config import EXAMPLE_CONFIG_FILE, Config, ConfigError, load_config  # noqa: E402
from app.wizard import NEW_CONFIG_NAME, check_config, collect_answers, format_issues, write_target  # noqa: E402

SECRET = "curl -X POST https://hooks.example.com/x?token=sk-abcdefghijklmnopqrstuvwxyz123456"


def scripted(*answers: str):
    """按提问顺序喂入回答；记下提出的问题，便于断言“从不询问密码”。"""
    queue = list(answers)
    asked: list[str] = []

    def input_fn() -> str:
        if not queue:
            raise AssertionError("提问多于预期的回答")
        return queue.pop(0)

    def output_fn(text: str) -> None:
        asked.append(text)

    return input_fn, output_fn, asked


class CollectAnswersTests(unittest.TestCase):
    def test_answers_produce_a_valid_config(self):
        hub_cfg = {"data_file": "data/x.json", "tools": {"trae-cn": {"launch_command": "/opt/trae", "launch_args": ["--x"]}}, "schedule": {"claim_at": "09:30"}}
        input_fn, output_fn, asked = scripted(
            "y", "", "", "",  # workbuddy：启用，其余默认（每个启用的工具 4 个问题）
            "n",  # qoder-cn：停用
            "y", "", "--minimized --lang zh", "7",  # trae-cn：回车沿用 /opt/trae，补参数与有效期
            "y", "", "", "",  # zcode
            "10:20", "",  # 调度：领取时刻 10:20，提醒时刻沿用默认
            "",  # 不配置通知命令
        )
        data = collect_answers(hub_cfg, input_fn=input_fn, output_fn=output_fn)
        config = Config(data, Path("config.json"), exists=True)
        config.validate()  # 不抛异常
        self.assertEqual(data["data_file"], "data/x.json")  # 未提问的顶层设置原样保留
        self.assertEqual(data["tools"]["trae-cn"], {"enabled": True, "launch_command": "/opt/trae", "launch_args": ["--minimized", "--lang", "zh"], "expiry_days": 7})
        self.assertEqual(data["tools"]["qoder-cn"], {"enabled": False})
        self.assertEqual(data["tools"]["workbuddy"], {"enabled": True})
        self.assertEqual((data["schedule"]["claim_at"], data["schedule"]["remind_at"]), ("10:20", "10:05"))
        self.assertEqual(data["schedule"]["notify_command"], "")
        self.assertFalse(any("密码" in q and "？" in q for q in asked))
        self.assertIn("不会询问密码 / token", "".join(asked))

    def test_secret_notify_command_is_flagged_and_never_echoed(self):
        input_fn, output_fn, asked = scripted("n", "n", "n", "n", "", "", SECRET)
        data = collect_answers({}, input_fn=input_fn, output_fn=output_fn)
        self.assertEqual(data["schedule"]["notify_command"], SECRET.split())
        joined = "".join(asked)
        self.assertIn("含密钥 / 令牌样式的内容", joined)
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz123456", joined)  # 终端提示里不回显令牌

    def test_existing_notify_command_is_kept_but_never_echoed(self):
        existing = {"schedule": {"notify_command": ["send", "tok_SuperSecretValue123456"]}}
        input_fn, output_fn, asked = scripted("n", "n", "n", "n", "", "", "")
        data = collect_answers(existing, input_fn=input_fn, output_fn=output_fn)
        self.assertEqual(data["schedule"]["notify_command"], ["send", "tok_SuperSecretValue123456"])  # 回车 = 保留
        self.assertNotIn("SuperSecretValue123456", "".join(asked))  # 但从不回显
        self.assertIn("已配置（回车保留）", "".join(asked))
        input_fn, output_fn, asked = scripted("n", "n", "n", "n", "", "", "notify-send ok")
        data = collect_answers(existing, input_fn=input_fn, output_fn=output_fn)
        self.assertEqual(data["schedule"]["notify_command"], ["notify-send", "ok"])  # 输入新命令才替换


class CheckConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def load(self, data: dict | None) -> Config:
        path = self.root / "config.json"
        if data is not None:
            path.write_text(json.dumps(data), encoding="utf-8")
        return load_config(path)

    def test_missing_and_default_config(self):
        issues = check_config(self.load(None))
        keys = {(i["level"], i["key"]) for i in issues}
        self.assertIn(("info", "config"), keys)  # 未找到配置文件
        self.assertIn(("warning", "tools.trae-cn.launch_command"), keys)  # 启用但未配置启动命令
        self.assertIn(("warning", "tools.workbuddy.launch_command"), keys)
        self.assertIn(("info", "tools.zcode"), keys)  # 不支持自动领取
        self.assertIn(("info", "tools.trae-cn.expiry_days"), keys)
        self.assertIn(("info", "tools.qoder-cn.expiry_days"), keys)
        text = format_issues(issues)
        self.assertIn("配置检查：通过", text)
        self.assertIn("[警告] tools.workbuddy.launch_command", text)

    def test_secret_notify_command_is_redacted(self):
        config = self.load({"schedule": {"notify_command": SECRET}})
        issues = check_config(config)
        notify = next(i for i in issues if i["key"] == "schedule.notify_command")
        self.assertEqual(notify["level"], "warning")
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz123456", notify["message"])
        self.assertIn("含密钥 / 令牌样式", notify["message"])
        self.assertNotIn("hooks.example.com", notify["message"])  # 地址也脱敏

    def test_disabled_tool_and_failure_notify_without_command(self):
        config = self.load({"tools": {"trae-cn": {"enabled": False}}, "schedule": {"notify_failure": True}})
        issues = check_config(config)
        by_key = {i["key"]: i for i in issues}
        self.assertIn("已停用", by_key["tools.trae-cn"]["message"])
        self.assertEqual(by_key["schedule.notify_failure"]["level"], "warning")

    def test_write_target_never_overwrites_by_default(self):
        config = self.load({})
        self.assertEqual(write_target(config, force=False).name, NEW_CONFIG_NAME)
        self.assertEqual(write_target(config, force=True), config.file_path)
        missing = load_config(self.root / "nope.json")
        self.assertEqual(write_target(missing, force=False), missing.file_path)


class WizardCliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config_path = self.root / "config.json"
        env = {"AICH_CONFIG": str(self.config_path), "AICH_DATA_FILE": str(self.root / "credits.json"), "AICH_LOG_FILE": str(self.root / "app.log")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run(self, *args, answers=()) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out), mock.patch("builtins.input", side_effect=list(answers) + [EOFError()]):
            code = main(list(args))
        return code, out.getvalue()

    def test_non_interactive_modes(self):
        code, out = self._run("wizard", "--example")
        self.assertEqual((code, out.rstrip("\n")), (0, EXAMPLE_CONFIG_FILE.read_text(encoding="utf-8").rstrip()))
        code, out = self._run("wizard", "--check")
        self.assertEqual(code, 0)
        self.assertIn("未找到配置文件", out)
        self.assertIn("配置检查：通过", out)
        self.config_path.write_text(json.dumps({"server": {"port": 0}}), encoding="utf-8")
        code, out = self._run("wizard", "--check")
        self.assertEqual(code, 1)  # 配置错误：非 0 退出
        self.assertIn("配置错误", out)
        self.config_path.unlink()  # 清掉上面的错误配置，避免先撞上“配置错误”
        code, out = self._run("wizard")  # 没有可提问的输入
        self.assertEqual(code, 2)
        self.assertIn("不是交互式终端", out)

    def test_interactive_write_goes_to_new_file_and_hides_secret(self):
        answers = ["n", "n", "n", "n", "", "", SECRET, "y"]
        code, out = self._run("wizard", "--print", answers=answers)
        self.assertEqual(code, 0)
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz123456", out)  # 预览脱敏
        self.assertIn("[已脱敏]", out)
        self.assertFalse(self.config_path.exists())
        code, out = self._run("wizard", answers=answers)
        self.assertEqual(code, 0)
        self.assertTrue(self.config_path.exists())  # 原本没有配置文件：直接写 config.json
        self.assertEqual(json.loads(self.config_path.read_text(encoding="utf-8"))["schedule"]["notify_command"], SECRET.split())
        self.assertFalse((self.root / NEW_CONFIG_NAME).exists())
        log = (self.root / "app.log").read_text(encoding="utf-8") if (self.root / "app.log").exists() else ""
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz123456", log)  # 日志里没有明文令牌

    def test_existing_config_is_not_overwritten_without_force(self):
        self.config_path.write_text(json.dumps({"server": {"port": 8765}}), encoding="utf-8")
        code, out = self._run("wizard", answers=["n", "n", "n", "n", "", "", "", "y"])
        self.assertEqual(code, 0)
        self.assertIn("不会覆盖", out)
        self.assertEqual(json.loads(self.config_path.read_text(encoding="utf-8")), {"server": {"port": 8765}})
        code, out = self._run("wizard", "--force", "--yes", answers=["n", "n", "n", "n", "", "", ""])
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(self.config_path.read_text(encoding="utf-8"))["tools"]["trae-cn"]["enabled"])

    def test_invalid_answer_is_reported_not_written(self):
        code, out = self._run("wizard", "--yes", answers=["n", "n", "n", "n", "25:99", "", ""])
        self.assertEqual(code, 2)
        self.assertIn("生成的配置不合法", out)
        self.assertFalse(self.config_path.exists())


if __name__ == "__main__":
    unittest.main()
