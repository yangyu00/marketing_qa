"""CLI 参数解析、日期解析、退出码根因分类与自检入口。"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from marketing_qa import cli
from marketing_qa.clients.sftp_client import SftpConnectionError
from marketing_qa.config.settings import ConfigurationError
from marketing_qa.runtime.scheduler import BatchFailedError


class ArgsTest(unittest.TestCase):
    def test_valid_args(self):
        args = cli.parse_args(["--once", "2026-12-24", "--spec", "3"])
        self.assertEqual(args.spec, 3)
        self.assertEqual(args.once, "2026-12-24")

    def test_invalid_args(self):
        cases = [
            ["--spec", "5"], ["--spec", "2"],
            ["--once", "2026-12-24", "--cleanup-only"],
            ["--check", "--once", "2026-12-24"],
            ["--profile", "marketing"],
        ]
        for argv in cases:
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                cli.parse_args(argv)

    def test_parse_trigger_date(self):
        for raw in ("2026-12-24", "20261224", "20261224000000"):
            self.assertEqual(cli.parse_trigger_date(raw), datetime(2026, 12, 24))
        with self.assertRaises(ConfigurationError):
            cli.parse_trigger_date("yesterday")


class ClassifyTest(unittest.TestCase):
    def test_wrapped_root_cause(self):
        root = ConfigurationError("缺凭据")
        wrapped = BatchFailedError("2026-12-24", root)
        self.assertIs(cli._classify_failure(wrapped), root)
        conn_err = SftpConnectionError("auth")
        self.assertIs(cli._classify_failure(conn_err), conn_err)
        self.assertIsNone(cli._classify_failure(ValueError("other")))

    def test_upload_error_chain(self):
        from marketing_qa.pipeline.upload import SftpUploadError
        root = SftpConnectionError("认证")
        err = SftpUploadError("回传")  # 模拟 raise ... from
        err.__cause__ = root
        self.assertIs(cli._classify_failure(BatchFailedError("d", err)), root)


class MainTest(unittest.TestCase):
    def test_check_returns_zero_without_external_services(self):
        self.assertEqual(cli.main(["--check", "--no-env-file"]), 0)

    def test_env_file_error_is_exit_2(self):
        with patch.object(cli, "apply_env_file", side_effect=OSError("bad .env")):
            self.assertEqual(cli.main(["--check"]), 2)

    def test_check_rejects_incomplete_layout(self):
        from marketing_qa.config.settings import Settings
        with tempfile.TemporaryDirectory() as tmp, \
             patch("marketing_qa.config.settings.PROJECT_ROOT", Path(tmp)):
            with self.assertRaises(ConfigurationError):
                asyncio.run(cli.run(Settings.default(),
                                    cli.parse_args(["--check"])))

    def test_budget_computation(self):
        from marketing_qa.config.settings import Settings
        from marketing_qa.runtime import budget
        s = Settings.default()
        self.assertGreater(budget.compute_batch_budget(s), budget.compute_upload_reserve(s))
        self.assertLessEqual(budget.batch_budget(s), s.schedule_cycle_seconds())
        # 单线总闸即该配置的并发上限
        self.assertEqual(s.model_concurrency, 5)


if __name__ == "__main__":
    unittest.main()
