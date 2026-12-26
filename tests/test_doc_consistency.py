"""文档 / 实现口径一致性自检：配置模板、契约键、依赖与版本单源。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from marketing_qa import __version__
from marketing_qa.config.settings import contract_fields

ROOT = Path(__file__).resolve().parent.parent


def _active_keys(path: Path) -> set[str]:
    keys = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        keys.add(line.split("=", 1)[0].strip())
    return keys


class DocConsistencyTest(unittest.TestCase):
    def test_env_and_template_are_isomorphic(self):
        real = _active_keys(ROOT / ".env")
        template = _active_keys(ROOT / ".env.example")
        self.assertEqual(real, template)
        self.assertEqual(len(real), 8)

    def test_full_example_has_no_active_keys(self):
        self.assertEqual(_active_keys(ROOT / ".env.full.example"), set())
        text = (ROOT / ".env.full.example").read_text(encoding="utf-8")
        for key in ("MQ_INPUT_PREFIX", "MQ_UPDATE_HOUR", "MQ_TYPE_IDS",
                    "MQ_REMOTE_INPUT_DIR", "MQ_INTERVAL_SECONDS"):
            self.assertRegex(text, rf"(?m)^#\s*{key}=", f"{key} 应注释化并标注查阅用途")

    def test_contract_keys_documented(self):
        text = (ROOT / ".env.full.example").read_text(encoding="utf-8")
        documented = set(re.findall(r"#\s*(MQ_[A-Z_]+)=", text))
        from marketing_qa.config import settings as cfg
        expected = {cfg._KEY_BY_ATTR[attr] for attr in contract_fields()
                    if attr in cfg._KEY_BY_ATTR}
        self.assertTrue(expected.issubset(documented),
                        f"契约键未在清单中列出: {sorted(expected - documented)}")

    def test_requirements_are_pinned(self):
        lines = [l.strip() for l in (ROOT / "requirements.txt").read_text().splitlines()
                 if l.strip()]
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertRegex(line, r"^[a-z0-9_-]+==[0-9.]+$")
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('dependencies = {file = ["requirements.txt"]}', pyproject)
        self.assertIn("marketing_qa.__version__", pyproject)

    def test_readme_sections(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for keyword in ("工程化现状总览", "目录结构", "配置", "数据契约",
                        "提示词", "测试", ".env"):
            self.assertIn(keyword, readme, keyword)
        how = (ROOT / "how_to_run.txt").read_text(encoding="utf-8")
        self.assertIn("--spec 1|2|3|4", how)

    def test_dockerfile_healthcheck(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("marketing_qa.runtime.healthcheck", dockerfile)
        self.assertIn("COPY requirements.txt", dockerfile)
        for line in dockerfile.splitlines():
            if line.strip() and not line.strip().startswith("#"):
                self.assertNotIn("EXPOSE", line)

    def test_run_sh_modes_are_in_sync(self):
        """MODES 数组、case 分支与运行手册的模式集合必须一致。"""
        text = (ROOT / "run.sh").read_text(encoding="utf-8")
        declared = set(re.search(r"MODES=\(([^)]*)\)", text).group(1).split())
        case_block = text.split('case "$MODE" in', 1)[1].split("esac", 1)[0]
        branches = set()
        for line in case_block.splitlines():
            matched = re.match(r"\s*([A-Za-z0-9_|\-*]+)\)", line)
            if matched:
                branches.update(p for p in matched.group(1).split("|") if p)
        branches = {p for p in branches if not p.startswith("-") and p != "*"}
        self.assertEqual(declared, branches)
        how = (ROOT / "how_to_run.txt").read_text(encoding="utf-8")
        for mode in declared:
            self.assertIn(mode, how, f"how_to_run.txt 缺少模式 {mode}")

    def test_version_is_semver_like(self):
        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")


if __name__ == "__main__":
    unittest.main()
