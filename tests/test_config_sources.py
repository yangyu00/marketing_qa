"""配置单源、差异补丁与契约键拒绝的离线自检。"""

from __future__ import annotations

import dataclasses
import unittest

from marketing_qa.config.defaults import PLATFORM_SETTING_DEFAULTS
from marketing_qa.config import settings as cfg
from marketing_qa.config.settings import (ConfigurationError, Settings,
                                          contract_fields, reject_contract_overrides)
from marketing_qa.profiles import PROFILE_NAMES, get_profile


class ConfigSourcesTest(unittest.TestCase):
    def test_dataclass_defaults_reference_platform_table(self):
        """三个 dataclass 的字段默认值直接引用 PLATFORM_SETTING_DEFAULTS。"""
        for cls in (Settings, cfg.SftpSettings, cfg.ModelSettings):
            for f in dataclasses.fields(cls):
                if f.default is dataclasses.MISSING or isinstance(f.default, (tuple, type(None))):
                    continue
                prefix = ""
                if cls is cfg.SftpSettings:
                    prefix = "sftp_"
                elif cls is cfg.ModelSettings:
                    prefix = "model_"
                key = f"{prefix}{f.name}"
                if key in PLATFORM_SETTING_DEFAULTS:
                    self.assertEqual(f.default, PLATFORM_SETTING_DEFAULTS[key], key)

    def test_profile_does_not_reverse_depend_on_config(self):
        """profiles 层源码不得反向引用 config 层。"""
        from pathlib import Path
        root = Path(cfg.__file__).resolve().parent.parent / "profiles"
        for path in root.rglob("*.py"):
            self.assertNotIn("marketing_qa.config", path.read_text(encoding="utf-8"),
                             f"{path.name} 不应引用 config 层")

    def test_declared_tables_only_keys_and_types(self):
        for spec in cfg._SETTINGS_FIELDS + cfg._MODEL_FIELDS + cfg._SFTP_FIELDS:
            self.assertTrue(spec.key.startswith("MQ_"), spec.key)
            self.assertIn(spec.kind, ("str", "int", "float", "bool"))

    def test_contract_fields_come_from_reserved_and_patch(self):
        contract = contract_fields()
        self.assertTrue(cfg._PROFILE_RESERVED_FIELDS.issubset(contract))
        for name in PROFILE_NAMES:
            self.assertTrue(set(get_profile(name).setting_defaults).issubset(contract))

    def test_contract_overrides_are_rejected(self):
        for key in ("MQ_INPUT_PREFIX", "MQ_UPDATE_HOUR", "MQ_TYPE_IDS",
                    "MQ_INPUT_SUFFIX", "MQ_REMOTE_OUTPUT_DIR"):
            with self.subTest(key=key), self.assertRaises(ConfigurationError):
                reject_contract_overrides({key: "x"})
        # 空串不算显式覆盖
        reject_contract_overrides({"MQ_INPUT_PREFIX": ""})

    def test_platform_keys_are_overridable(self):
        s = Settings.from_env({"MQ_BATCH_SIZE": "17", "MQ_MODEL_CONCURRENCY": "9"})
        self.assertEqual(s.batch_size, 17)
        self.assertEqual(s.model_concurrency, 9)
        # 契约键不受同名 env 影响
        s2 = Settings.from_env({"MQ_BATCH_SIZE": "17"})
        self.assertEqual(s2.input_prefix, "F09243")
        self.assertEqual(s2.update_hour, 1)
        self.assertEqual(s2.input_suffix, "AVL")

    def test_default_uses_production_path_bare_instance_differs(self):
        s = Settings.default()
        self.assertEqual(s.profile, "marketing")
        self.assertEqual(s.input_prefix, "F09243")
        self.assertEqual(s.type_ids, get_profile("marketing").setting_defaults["type_ids"])
        bare = Settings()
        self.assertEqual(bare.input_prefix, "")
        self.assertEqual(bare.type_ids, frozenset())


if __name__ == "__main__":
    unittest.main()
