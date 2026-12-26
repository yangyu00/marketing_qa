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
        """模板给出基线键；.env 只允许追加平台级可覆盖键。

        部署侧按 .env.full.example 的指引追加一个可选键（如 MQ_RETENTION_DAYS）
        是正常的配置变更，不应让离线回归变红；契约键仍由
        reject_contract_overrides() 在启动时拒绝，这里再兜一层。
        """
        from marketing_qa.config import settings as cfg
        real = _active_keys(ROOT / ".env")
        template = _active_keys(ROOT / ".env.example")
        contract_keys = {cfg._KEY_BY_ATTR[attr] for attr in contract_fields()
                         if attr in cfg._KEY_BY_ATTR}
        overridable = ({key for key in cfg._KEY_BY_ATTR.values()
                        if key not in contract_keys}
                       | {"MQ_PROFILES", "MQ_PROJECT_ROOT"})
        self.assertEqual(template - real, set(),
                         f".env 缺少部署模板的基线键: {sorted(template - real)}")
        extra = real - template
        self.assertTrue(extra.issubset(overridable),
                        f".env 含非平台级或未知键: {sorted(extra - overridable)}")
        self.assertFalse(real & contract_keys,
                         f".env 不得启用契约键: {sorted(real & contract_keys)}")

    def test_optional_platform_key_is_allowed_in_env(self):
        """守卫必须允许 .env 追加合法的平台级键。"""
        from marketing_qa.config import settings as cfg
        self.assertIn("MQ_RETENTION_DAYS", cfg._KEY_BY_ATTR.values())
        self.assertIn("MQ_CATCH_UP_ON_START", cfg._KEY_BY_ATTR.values())

    def test_full_example_has_no_active_keys(self):
        self.assertEqual(_active_keys(ROOT / ".env.full.example"), set())
        text = (ROOT / ".env.full.example").read_text(encoding="utf-8")
        for key in ("MQ_INPUT_PREFIX", "MQ_UPDATE_HOUR", "MQ_TYPE_IDS",
                    "MQ_REMOTE_INPUT_DIR", "MQ_INTERVAL_SECONDS"):
            self.assertRegex(text, rf"(?m)^#\s*{key}=", f"{key} 应注释化并标注查阅用途")

    def test_contract_keys_documented(self):
        """逐行解析注释示例键，与 contract_fields() 派生集合直接比对。"""
        text = (ROOT / ".env.full.example").read_text(encoding="utf-8")
        documented = set()
        for line in text.splitlines():
            matched = re.match(r"\s*#\s*(MQ_[A-Z_]+)=", line)
            if matched:
                documented.add(matched.group(1))
        from marketing_qa.config import settings as cfg
        expected = {cfg._KEY_BY_ATTR[attr] for attr in contract_fields()
                    if attr in cfg._KEY_BY_ATTR}
        self.assertTrue(expected.issubset(documented),
                        f"契约键未在清单中列出: {sorted(expected - documented)}")

    def test_requirements_are_pinned(self):
        """结构化校验：逐行精确锁定、pyproject 动态取依赖、包名确有惰性导入。

        不再断言「依赖恰好 N 行」，避免正常加依赖时守卫先红。
        """
        lines = [line.strip() for line in
                 (ROOT / "requirements.txt").read_text().splitlines()
                 if line.strip()]
        self.assertTrue(lines)
        for line in lines:
            self.assertRegex(line, r"^[a-z0-9_-]+==[0-9.]+$")
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('dependencies = {file = ["requirements.txt"]}', pyproject)
        self.assertIn("marketing_qa.__version__", pyproject)
        source = "\n".join(path.read_text(encoding="utf-8")
                           for path in (ROOT / "marketing_qa").rglob("*.py"))
        for line in lines:
            name = line.split("==", 1)[0]
            self.assertIn(f"import {name}", source,
                          f"{name} 在 requirements.txt 但源码未惰性导入")

    def test_readme_sections(self):
        """结构化校验：章节标题、表格列头与真实配置键声明表，而非零散关键词。"""
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for header in ("## 1. 工程化现状总览", "## 2. marketing 业务线做什么",
                       "## 3. 目录结构", "## 4. 配置",
                       "## 5. 长期运行与故障恢复", "## 6. 测试与运行"):
            self.assertIn(header, readme, header)
        self.assertIn("| 项 | 现状 |", readme)
        self.assertIn("| 分组 | 键 | 默认 | 说明 |", readme)
        from marketing_qa.config import settings as cfg
        documented = set(re.findall(r"MQ_[A-Z_]+", readme))
        self.assertTrue(set(cfg._KEY_BY_ATTR.values()).issubset(documented),
                        f"README 配置表缺少: "
                        f"{sorted(set(cfg._KEY_BY_ATTR.values()) - documented)}")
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

    def test_usage_lists_all_modes(self):
        """usage() 的模式段必须覆盖 MODES 全集（含别名 rm）。"""
        text = (ROOT / "run.sh").read_text(encoding="utf-8")
        declared = set(re.search(r"MODES=\(([^)]*)\)", text).group(1).split())
        usage = text.split("cat <<'EOF'", 1)[1].split("\nEOF", 1)[0]
        for mode in declared:
            self.assertIn(mode, usage, f"usage() 缺少模式 {mode}")

    def test_ignore_rules_are_in_sync(self):
        """两份忽略清单的核心规则由测试守卫，不再靠人工同步。"""
        def rules(name: str) -> set[str]:
            return {line.strip() for line in
                    (ROOT / name).read_text(encoding="utf-8").splitlines()
                    if line.strip() and not line.strip().startswith("#")}
        gi, di = rules(".gitignore"), rules(".dockerignore")
        core = {".idea/", ".vscode/", "*.iml", "__pycache__/", "*.py[cod]",
                "inbox/", "output/", "*.log", "*.part", "*.tmp", "build/", "dist/"}
        self.assertTrue(core <= gi, f".gitignore 缺少: {sorted(core - gi)}")
        self.assertTrue(core <= di, f".dockerignore 缺少: {sorted(core - di)}")
        for key in (".env", ".env.*", "!.env.example"):
            self.assertIn(key, gi)
            self.assertIn(key, di)

    def test_revision_tracks_version_and_stop_timeout(self):
        """无 .git 的交付包靠 REVISION 追溯版本；stop 必须走优雅关闭链路。"""
        rev = (ROOT / "REVISION").read_text(encoding="utf-8").strip()
        self.assertTrue(rev.startswith(__version__),
                        f"REVISION={rev!r} 与 __version__={__version__!r} 不同源")
        run_sh = (ROOT / "run.sh").read_text(encoding="utf-8")
        self.assertIn("$PROJECT_ROOT/REVISION", run_sh)
        self.assertIn("docker stop -t \"$STOP_TIMEOUT\"", run_sh)
        self.assertIn("STOP_TIMEOUT=", (ROOT / "how_to_run.txt").read_text(encoding="utf-8"))

    def test_version_is_semver_like(self):
        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")

    def test_referenced_files_exist(self):
        """文档/CI 引用的路径必须真实存在，不能只靠关键词守卫。"""
        for rel in ("Dockerfile", "run.sh", "requirements.txt", "pyproject.toml",
                    "README.md", "how_to_run.txt", ".env.example",
                    ".env.full.example", "REVISION",
                    ".github/workflows/ci.yml", "scripts/alert_status.py"):
            with self.subTest(path=rel):
                self.assertTrue((ROOT / rel).is_file(), f"缺少 {rel}")

    def test_no_ide_artifacts(self):
        self.assertFalse((ROOT / ".idea").exists(), ".idea/ 不应随交付包提交")
        self.assertFalse((ROOT / ".vscode").exists())

    def test_no_monthly_schedule_wording(self):
        """已收敛为每日调度，旧调度表述不得回流到实现或文档。"""
        forbidden = ("update_day_of_month", "MQ_UPDATE_DAY_OF_MONTH",
                     "CATCH_UP_MAX_LATE_SECONDS", "每月特定日", "日 / 月调度通用",
                     "日/月线通用", "day_of_month", "月线")
        targets = [ROOT / "README.md", ROOT / "how_to_run.txt",
                   ROOT / ".env.full.example", ROOT / "run.sh",
                   ROOT / ".github/workflows/ci.yml"]
        targets += sorted((ROOT / "marketing_qa").rglob("*.py"))
        targets += sorted(p for p in (ROOT / "tests").rglob("*.py")
                          if p.name != "test_doc_consistency.py")
        for path in targets:
            text = path.read_text(encoding="utf-8")
            for word in forbidden:
                with self.subTest(path=path.name, word=word):
                    self.assertNotIn(word, text, f"{path.name} 仍含旧调度表述 {word}")


if __name__ == "__main__":
    unittest.main()
