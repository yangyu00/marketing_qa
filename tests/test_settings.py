"""Settings 取值范围、文件名契约与 transport_config 投影。"""

from __future__ import annotations

import dataclasses
import unittest

from marketing_qa.config import settings as cfg
from datetime import datetime

from marketing_qa.config.settings import ConfigurationError, Settings, resolve_profiles
from marketing_qa.contract.qa_io import OUTPUT_FIELDS


class SettingsTest(unittest.TestCase):
    def test_required_credentials(self):
        s = Settings.default()
        with self.assertRaises(ConfigurationError):
            s.validate(strict=True)
        s.validate(strict=False)

    def test_range_guards(self):
        cases = [
            ("MQ_BATCH_SIZE", "0"),
            ("MQ_UPLOAD_RETRY_TIMES", "0"), ("MQ_MODEL_CONCURRENCY", "0"),
            ("MQ_RETENTION_DAYS", "0"), ("MQ_MODEL_TIMEOUT_SECONDS", "0"),
            ("MQ_MODEL_MAX_RETRIES", "-1"), ("MQ_SFTP_PORT", "70000"),
            ("MQ_MAX_EMPTY_QA_RATIO", "1.5"), ("MQ_RETRY_ROUNDS", "-1"),
            ("MQ_STATUS_HEARTBEAT_SECONDS", "0"), ("MQ_STATUS_STALE_SECONDS", "1"),
            ("MQ_CANCEL_GRACE_SECONDS", "-1"),
        ]
        for key, value in cases:
            with self.subTest(key=key):
                s = Settings.from_env({key: value})
                with self.assertRaises(ConfigurationError):
                    s.validate(strict=False)

        # 契约键不接受 env 覆盖，越界校验从已构造实例走 validate 路径
        for field, value in (("interval_seconds", 0), ("retry_times", -1)):
            with self.subTest(field=field):
                s = dataclasses.replace(Settings.default(), **{field: value})
                with self.assertRaises(ConfigurationError):
                    s.validate(strict=False)

    def test_filename_contract(self):
        s = Settings.default()
        t = datetime(2026, 12, 24, 1, 10)
        self.assertEqual(s.input_filename(t), "F0924320261224000000.AVL")
        self.assertEqual(s.output_filename(t), "WA029620261224000000.csv")
        self.assertEqual(s.error_filename(t), "WA029620261224000000_ERROR.csv")
        self.assertEqual(s.skip_filename(t), "WA029620261224000000_SKIP.csv")
        self.assertEqual(s.error_bak_filename(t), "WA029620261224000000_ERROR_BAK.csv")
        self.assertEqual(s.remote_input_path(t),
                         "/ftpdata2/data_reverse/wangsi/F0924320261224000000.AVL")
        self.assertEqual(s.remote_output_path(t),
                         "/ftpdata2/data_reverse/wangsi/WA029620261224000000.csv")
        self.assertEqual(s.lock_path().name, ".batch.marketing.lock")

    def test_transport_config_keys(self):
        s = Settings.default()
        conf = s.transport_config(datetime(2026, 12, 24))
        required = {
            "trigger_time", "PROFILE", "PROMPT_REGISTRY", "PROMPT_KEY", "TYPE_IDS",
            "BATCH_SIZE", "RETRY_ROUNDS", "RETRY_INTERVAL_SECONDS",
            "INTERVAL_SECONDS", "RETRY_TIMES", "UPLOAD_RETRY_TIMES",
            "UPLOAD_INTERVAL_SECONDS", "MODEL_CONCURRENCY", "INPUT_COLUMN_COUNT",
            "OUTPUT_COLUMN_COUNT", "INPUT_PATH", "OUTPUT_PATH", "ERROR_PATH",
            "ERROR_BAK_PATH", "SKIP_PATH", "REMOTE_INPUT_PATH", "REMOTE_OUTPUT_PATH",
            "SFTP_HOSTNAME", "SFTP_PORT", "SFTP_USERNAME", "SFTP_PASSWORD",
            "BASE_URL", "MODEL_NAME", "MODEL_KEY", "MODEL_TEMPERATURE",
            "MODEL_TIMEOUT_SECONDS", "MODEL_MAX_RETRIES", "MAX_EMPTY_QA_RATIO",
        }
        self.assertEqual(required, set(conf))
        self.assertEqual(conf["INPUT_COLUMN_COUNT"], 38)
        self.assertEqual(conf["OUTPUT_COLUMN_COUNT"], len(OUTPUT_FIELDS))
        self.assertEqual(len(conf["TYPE_IDS"]), 9)

    def test_trigger_time_and_cycle(self):
        s = Settings.default()
        self.assertEqual(s.trigger_time(datetime(2026, 12, 24, 23, 59)),
                         datetime(2026, 12, 24, 1, 10))
        self.assertEqual(s.schedule_cycle_seconds(), 24 * 3600)

    def test_resolve_profiles(self):
        self.assertEqual(resolve_profiles({}), ("marketing",))
        self.assertEqual(resolve_profiles({"MQ_PROFILES": "marketing,marketing"}),
                         ("marketing",))
        with self.assertRaises(ConfigurationError):
            resolve_profiles({"MQ_PROFILES": "nope"})

    def test_declaration_tables_cover_dataclass_fields(self):
        declared = {spec.attr for spec in cfg._SETTINGS_FIELDS} | \
                   {f"model_{spec.attr}" for spec in cfg._MODEL_FIELDS} | \
                   {f"sftp_{spec.attr}" for spec in cfg._SFTP_FIELDS}
        # profile 由 resolve_profiles() 显式下传，不再是 env 声明项
        special = {"profile", "update_day_of_month", "type_ids", "local_input_dir",
                  "local_output_dir", "sftp", "model"}
        for f in dataclasses.fields(Settings):
            if f.name not in special:
                self.assertIn(f.name, declared, f.name)
        self.assertNotIn("MQ_PROFILE", set(cfg._KEY_BY_ATTR.values()))


if __name__ == "__main__":
    unittest.main()
