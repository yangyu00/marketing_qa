"""离线全链路：注入假模型客户端，跑通 输入 → 质检明细 → ERROR 重分析。"""

from __future__ import annotations

import asyncio
import csv
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from marketing_qa.cli import run_pipeline
from marketing_qa.config.settings import Settings
from marketing_qa.contract.qa_io import INPUT_COLUMN_COUNT
from marketing_qa.pipeline import _batch_process
from marketing_qa.runtime.scheduler import BatchFailedError

ROOT = Path(__file__).resolve().parent.parent
INPUT_SAMPLE = ROOT / "io_samples" / "marketing" / "F0924320261224000000.AVL"
TRIGGER = datetime(2026, 12, 24)

FULL_JSON = ('{"res_1":1,"reason_1":"x","得分":100,"打分说明":"x",'
             '"质检1结果":"是","质检1说明":"x","质检2结果":"否","质检2说明":"x",'
             '"业务名称":"x","key_1":1,"key_2":1,"key_3":1,"key_4":1,'
             '"reasons":"[]","判定结果":"合理","判定说明":"x"}')


async def _fake_batch(model_api, sys_contents, user_contents):
    return [FULL_JSON for _ in sys_contents]


async def _empty_batch(model_api, sys_contents, user_contents):
    return ["" for _ in sys_contents]


def _tsv(path):
    with path.open("r", encoding="utf-8", newline="") as file:
        return [r for r in csv.reader(file, delimiter="\t") if r]


def _raw_rows(path):
    """ERROR / SKIP 明细写的是原始行，字段内可含换行，须按 38 列定长重组。"""
    from marketing_qa.contract.avl_reader import read_fixed_field_tsv
    return [r for chunk in read_fixed_field_tsv(path, 38, chunksize=10) for r in chunk]


class PipelineOfflineTest(unittest.TestCase):
    def _settings(self, root: Path, **extra) -> Settings:
        inbox = root / "inbox"
        output = root / "output"
        inbox.mkdir()
        output.mkdir()
        env = {"MQ_LOCAL_INPUT_DIR": str(inbox), "MQ_LOCAL_OUTPUT_DIR": str(output)}
        env.update({k: str(v) for k, v in extra.items()})
        return Settings.from_env(env)

    def _prepare(self, settings, content=None):
        target = settings.input_path(TRIGGER)
        target.write_bytes(INPUT_SAMPLE.read_bytes() if content is None
                           else content.encode("utf-8"))

    def _run_spec(self, settings, spec, batch=None):
        with patch.object(_batch_process, "async_llm_batch_queries", batch or _fake_batch):
            asyncio.run(run_pipeline(settings, TRIGGER, spec=spec))

    def test_spec2_generates_detail_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp))
            self._prepare(s)
            self._run_spec(s, 2)
            out = s.output_path(TRIGGER)
            rows = _tsv(out)
            self.assertEqual(len(rows), 6)
            self.assertTrue(all(len(r) == INPUT_COLUMN_COUNT for r in rows))
            self.assertEqual([r[0][:3] for r in rows],
                             ["301", "401", "302", "101", "103", "102"])
            self.assertTrue(all(any(r[8:]) for r in rows))
            self.assertEqual(_tsv(s.error_path(TRIGGER)), [])
            self.assertEqual(_tsv(s.skip_path(TRIGGER)), [])
            self.assertFalse(list(s.local_output_dir.glob("*.part")))

    def test_null_markers_never_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp))
            self._prepare(s)
            self._run_spec(s, 2)
            text = s.output_path(TRIGGER).read_text(encoding="utf-8")
            self.assertNotIn("\\N", text)
            self.assertNotIn("nan", text)

    def test_missing_input_fails_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp))
            with self.assertRaises(BatchFailedError):
                self._run_spec(s, 2)
            self.assertFalse(list(s.local_output_dir.glob("*.part")))

    def test_all_empty_goes_to_error_when_guard_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp), MQ_MAX_EMPTY_QA_RATIO=1)
            self._prepare(s)
            self._run_spec(s, 2, _empty_batch)
            self.assertEqual(_tsv(s.output_path(TRIGGER)), [])
            self.assertEqual(len(_raw_rows(s.error_path(TRIGGER))), 6)
            self.assertTrue(all(len(r) == INPUT_COLUMN_COUNT for r in _raw_rows(s.error_path(TRIGGER))))
            self.assertFalse(list(s.local_output_dir.glob("*.part")))

    def test_empty_ratio_guard_blocks_batch(self):
        """守卫后移：阶段 2 保留 ERROR 明细，阶段 3 收尾判定阻止回传且产物不丢。"""
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp), MQ_RETRY_ROUNDS=1,
                               MQ_RETRY_INTERVAL_SECONDS=0)
            self._prepare(s)
            self._run_spec(s, 2, _empty_batch)
            self.assertEqual(_tsv(s.output_path(TRIGGER)), [])
            self.assertEqual(len(_raw_rows(s.error_path(TRIGGER))), 6)
            self.assertFalse(list(s.local_output_dir.glob("*.part")))
            with self.assertRaises(BatchFailedError):
                self._run_spec(s, 3, _empty_batch)
            self.assertEqual(len(_raw_rows(s.error_path(TRIGGER))), 6)
            self.assertFalse(list(s.local_output_dir.glob("*.part")))

    def test_guard_passes_after_recovery(self):
        """模型恢复后，严格阈值下重分析仍能放行，无需全量重调模型。"""
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp), MQ_RETRY_ROUNDS=1,
                               MQ_RETRY_INTERVAL_SECONDS=0)
            self._prepare(s)
            self._run_spec(s, 2, _empty_batch)
            self._run_spec(s, 3)
            self.assertEqual(len(_tsv(s.output_path(TRIGGER))), 6)
            self.assertEqual(_tsv(s.error_path(TRIGGER)), [])
            self.assertFalse(list(s.local_output_dir.glob("*.part")))

    def test_guard_runs_even_with_zero_retry_rounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp), MQ_RETRY_ROUNDS=0)
            self._prepare(s)
            self._run_spec(s, 2, _empty_batch)
            with self.assertRaises(BatchFailedError):
                self._run_spec(s, 3, _empty_batch)
            self.assertEqual(len(_raw_rows(s.error_path(TRIGGER))), 6)

    def test_spec3_recovers_error_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp), MQ_MAX_EMPTY_QA_RATIO=1,
                               MQ_RETRY_INTERVAL_SECONDS=0)
            self._prepare(s)
            self._run_spec(s, 2, _empty_batch)
            self.assertEqual(len(_raw_rows(s.error_path(TRIGGER))), 6)
            self._run_spec(s, 3)
            self.assertEqual(len(_tsv(s.output_path(TRIGGER))), 6)
            self.assertEqual(_tsv(s.error_path(TRIGGER)), [])
            self.assertFalse(s.error_bak_path(TRIGGER).exists())
            self.assertFalse(list(s.local_output_dir.glob("*.part")))

    def test_skip_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp))
            # 单条 38 列构造（样例首条含字段内换行，这里用规整行）
            values = ["999", "2026-12-24", "13900000000", "烟台", "flow", "座席", "客户"]
            values += ["\\N"] * 31
            rows = ["\t".join(values)] + ["\t".join(
                ["301", "2026-12-24", "13900000000", "烟台", "flow", "座席", "客户"]
                + ["\\N"] * 30 + ["业务定义"])]
            self._prepare(s, "\n".join(rows) + "\n")
            self._run_spec(s, 2)
            self.assertEqual(len(_tsv(s.skip_path(TRIGGER))), 1)
            self.assertEqual(len(_tsv(s.output_path(TRIGGER))), 1)
            self.assertEqual(_tsv(s.skip_path(TRIGGER))[0][0], "999")

    def test_commit_failure_keeps_error_and_main_product(self):
        """主产物提交失败时 ERROR 必须复原，不能既丢找回行又不追加主产物。"""
        import marketing_qa.common.atomic_io as atomic_io
        from marketing_qa.runtime.scheduler import BatchFailedError as BFE
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp), MQ_MAX_EMPTY_QA_RATIO=1,
                               MQ_RETRY_INTERVAL_SECONDS=0)
            self._prepare(s)
            self._run_spec(s, 2, _empty_batch)
            before = s.error_path(TRIGGER).read_text(encoding="utf-8")
            real_replace = os.replace
            blocked = []

            def flaky_replace(src, dst):
                if str(dst) == str(s.output_path(TRIGGER)) and not blocked:
                    blocked.append(dst)
                    raise OSError("模拟主产物提交失败")
                return real_replace(src, dst)

            with patch.object(_batch_process, "async_llm_batch_queries", _fake_batch), \
                 patch.object(atomic_io.os, "replace", flaky_replace):
                with self.assertRaises(BFE):
                    asyncio.run(run_pipeline(s, TRIGGER, spec=3))
            self.assertEqual(s.error_path(TRIGGER).read_text(encoding="utf-8"), before)
            self.assertEqual(_tsv(s.output_path(TRIGGER)), [])
            self.assertEqual(len(_raw_rows(s.error_path(TRIGGER))), 6)
            self.assertFalse(list(s.local_output_dir.glob("*.part")))

    def test_column_mismatch_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp))
            self._prepare(s, "a\tb\tc\n")
            with self.assertRaises(BatchFailedError):
                self._run_spec(s, 2)


if __name__ == "__main__":
    unittest.main()
