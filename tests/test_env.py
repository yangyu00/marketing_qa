"""轻量 .env 加载与路径唯一解析点。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from marketing_qa.config import env as env_mod
from marketing_qa.config.env import apply_env_file, env_file_path, parse_env_file


class EnvTest(unittest.TestCase):
    def test_parse_quotes_comments_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                "# comment\n\n"
                "export MQ_SFTP_HOST='host.example'\n"
                'MQ_MODEL_KEY="sk-abc"\n'
                "MQ_BATCH_SIZE=7\n"
                "BAD_LINE\n", encoding="utf-8")
            data = parse_env_file(path)
        self.assertEqual(data, {"MQ_SFTP_HOST": "host.example",
                               "MQ_MODEL_KEY": "sk-abc", "MQ_BATCH_SIZE": "7"})

    def test_apply_does_not_override_process_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("MQ_BATCH_SIZE=7\nMQ_MODEL_NAME=from-file\n", encoding="utf-8")
            with patch.dict(os.environ, {"MQ_BATCH_SIZE": "99"}, clear=False):
                applied = apply_env_file(path)
                self.assertEqual(os.environ["MQ_BATCH_SIZE"], "99")
                self.assertEqual(os.environ["MQ_MODEL_NAME"], "from-file")
                self.assertEqual(applied, ["MQ_MODEL_NAME"])
            os.environ.pop("MQ_MODEL_NAME", None)

    def test_env_file_path_uses_override_key(self):
        with patch.dict(os.environ, {env_mod.ENV_FILE_ENV_KEY: "/tmp/custom.env"}, clear=False):
            self.assertEqual(env_file_path(), Path("/tmp/custom.env"))

    def test_missing_file_is_silent(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(parse_env_file(Path(tmp) / "none.env"), {})
            self.assertEqual(apply_env_file(Path(tmp) / "none.env"), [])


if __name__ == "__main__":
    unittest.main()
