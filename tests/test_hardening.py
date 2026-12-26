"""整改回归守卫：输出定长契约、单线配额、统一批次链路、状态分片与远端残留。"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from string import Template
from unittest.mock import patch

from marketing_qa import cli
from marketing_qa.clients import sftp_client
from marketing_qa.config.settings import Settings
from marketing_qa.contract.qa_io import (
    INPUT_COLUMN_COUNT,
    OUTPUT_FIELDS,
    QaInput,
    QaOutput,
    escape_output_value,
)
from marketing_qa.prompts.base import PromptPackage
from marketing_qa.runtime import batch, budget, model_quota
from marketing_qa.runtime import status as batch_status


def _settings(root: Path, **extra) -> Settings:
    (root / "inbox").mkdir(exist_ok=True)
    (root / "output").mkdir(exist_ok=True)
    env = {"MQ_LOCAL_INPUT_DIR": str(root / "inbox"),
           "MQ_LOCAL_OUTPUT_DIR": str(root / "output")}
    env.update({k: str(v) for k, v in extra.items()})
    return Settings.from_env(env)


def _qa_input() -> QaInput:
    return QaInput(["301", "2026-12-24", "13900000000", "烟台", "flow",
                    "坐席", "客户"] + ["\\N"] * 30 + ["业务定义"])


class OutputContractTest(unittest.TestCase):
    def test_separator_values_keep_38_columns(self):
        out = QaOutput(_qa_input())
        out.parse('{"key_1":"a\\tb\\nc\\rd","reasons":"x\\\\y"}',
                  {"key_1": "res_1", "reasons": "res_2"})
        line = str(out)
        self.assertEqual(len(line.split("\t")), len(OUTPUT_FIELDS))
        self.assertNotIn("\n", line)
        self.assertNotIn("\r", line)
        self.assertIn("\\t", line)
        self.assertIn("\\n", line)
        self.assertEqual(len(line.split("\t")), INPUT_COLUMN_COUNT)

    def test_escape_is_idempotent_on_plain_values(self):
        self.assertEqual(escape_output_value("合理"), "合理")
        self.assertEqual(escape_output_value(None), "")

    def test_parse_failure_rolls_back_partial_results(self):
        package = PromptPackage(("301",), "sys", Template("$seat_text"),
                                {"key_1": "res_1"})
        out = QaOutput(_qa_input())
        with patch.object(QaOutput, "parse", side_effect=ValueError("boom")):
            package.parse(out, "{}")
        self.assertTrue(out.is_empty())
        self.assertEqual(len(str(out).split("\t")), len(OUTPUT_FIELDS))


class SingleQuotaTest(unittest.TestCase):
    def test_token_files_use_fixed_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            quota = model_quota.build(Path(tmp), 2)
            if isinstance(quota, asyncio.Semaphore):
                self.skipTest("平台无 fcntl")

            async def use():
                async with quota:
                    pass

            asyncio.run(use())
            names = sorted(p.name for p in Path(tmp).glob(".model_quota.*.token"))
            self.assertEqual(names, [".model_quota.0.token"])

    def test_quota_returns_registered_object(self):
        token = object()
        model_quota.set_quota(token)
        try:
            self.assertIs(model_quota.quota(), token)
        finally:
            model_quota.set_quota(None)

    def test_global_limit_is_the_single_line_limit(self):
        s = Settings.default()
        self.assertEqual(s.model_concurrency, 5)


class BudgetHardeningTest(unittest.TestCase):
    def test_cap_is_bounded_by_cycle_ratio(self):
        s = Settings.default()
        self.assertLessEqual(budget.batch_budget(s),
                             s.schedule_cycle_seconds() * budget.MAX_CYCLE_RATIO)
        self.assertGreater(budget.compute_model_reserve(s), 0)
        self.assertGreater(budget.compute_batch_budget(s),
                           budget.compute_model_reserve(s)
                           + budget.compute_upload_reserve(s))

    def test_fetch_window_leaves_room_for_model_stage(self):
        s = Settings.default()
        cap = budget.batch_budget(s)
        self.assertGreater(cap - budget.fetch_budget(s, cap),
                           budget.compute_model_reserve(s)
                           + budget.compute_upload_reserve(s)
                           + budget.FINISH_MARGIN_SECONDS)


class SharedExecutionTest(unittest.TestCase):
    def test_once_and_resident_share_execute_batch(self):
        s = Settings.default()
        calls = []

        async def fake(settings, trigger, **kwargs):
            calls.append((settings.profile, kwargs["strict"],
                          kwargs["status_owner"], kwargs.get("spec", 0)))

        with patch.object(batch, "execute_batch", fake):
            asyncio.run(cli.run_pipeline(s, datetime(2026, 12, 24), spec=2))
            asyncio.run(cli._run_batch_cycle(s, datetime(2026, 12, 24)))
        self.assertEqual(calls, [("marketing", True, "once", 2),
                                 ("marketing", False, "resident", 0)])

    def test_execute_batch_injects_cancel_and_fetch_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp))
            seen = {}

            async def fake_scheduler(scheduler, cfg):
                seen["cfg"] = cfg

            def fake_pipeline(settings, trigger_time, cancel_event=None,
                              fetch_deadline=None):
                cfg = {"MODEL_CLIENT": None}
                if cancel_event is not None:
                    cfg["CANCEL_EVENT"] = cancel_event
                if fetch_deadline is not None:
                    cfg["FETCH_DEADLINE"] = fetch_deadline
                return [(fake_scheduler, (), {})], cfg

            with patch.object(batch, "task_pipeline", fake_pipeline), \
                 patch.object(batch, "run_scheduler", fake_scheduler):
                asyncio.run(batch.execute_batch(
                    s, datetime(2026, 12, 24), strict=True,
                    status_owner=batch_status.STATUS_OWNER_ONCE))
            self.assertIn("CANCEL_EVENT", seen["cfg"])
            self.assertIn("FETCH_DEADLINE", seen["cfg"])
            self.assertFalse(batch_status.status_path(s, "once").exists())
            # 补跑只写自己的分片，不覆盖常驻状态
            self.assertFalse(batch_status.status_path(s).exists())

    def test_once_shard_is_visible_while_running_and_removed_after(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp))
            snapshots = []

            async def slow(scheduler, cfg):
                snapshots.append(batch_status.read_status(s, "once"))

            def fake_pipeline(settings, trigger_time, *args, **kwargs):
                return [(slow, (), {})], {"MODEL_CLIENT": None}

            with patch.object(batch, "run_scheduler", slow), \
                 patch.object(batch, "task_pipeline", fake_pipeline):
                asyncio.run(batch.execute_batch(
                    s, datetime(2026, 12, 24), strict=True,
                    status_owner=batch_status.STATUS_OWNER_ONCE))
            self.assertEqual(snapshots[0]["phase"], "running")
            self.assertEqual(snapshots[0]["owner"], "once")
            self.assertFalse(batch_status.status_path(s, "once").exists())


class StatusShardTest(unittest.TestCase):
    def test_shards_do_not_overwrite_each_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s = _settings(root)
            batch_status.record_idle(s)
            batch_status.record_start(s, owner="once")
            self.assertEqual(batch_status.read_status(s)["phase"], "idle")
            self.assertEqual(batch_status.read_status(s, "once")["phase"], "running")
            self.assertEqual(len(batch_status.collect_statuses(root)), 2)
            batch_status.remove_status(s, owner="once")
            self.assertEqual(len(batch_status.collect_statuses(root)), 1)
            self.assertTrue(batch_status.status_path(s).exists())

    def test_lock_conflict_is_alertable(self):
        """补跑被锁拒绝也要留下 once 分片，供 ./run.sh alert 读到原因。"""
        from marketing_qa.runtime import lock as file_lock
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s = _settings(root)
            fd = file_lock.acquire(s.lock_path())
            if fd is file_lock.UNSUPPORTED:
                self.skipTest("平台无 fcntl")
            try:
                with self.assertRaises(file_lock.BatchLockError):
                    asyncio.run(batch.execute_batch(
                        s, datetime(2026, 12, 24), strict=True,
                        status_owner=batch_status.STATUS_OWNER_ONCE,
                        observe=False, cleanup_after=False))
                alerts = batch_status.status_alerts(
                    root, datetime.now(), consecutive_threshold=1)
                self.assertTrue(any("补跑拒绝执行" in a for a in alerts))
            finally:
                file_lock.release(fd)

    def test_once_failure_is_alertable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s = _settings(root)
            batch_status.record_start(s, owner="once")
            batch_status.record_result(s, "failure", "boom", owner="once")
            alerts = batch_status.status_alerts(root, datetime.now(),
                                                consecutive_threshold=1)
            self.assertTrue(any("连续失败" in a for a in alerts))


class UploadPartCleanupTest(unittest.TestCase):
    class FakeSftp:
        def __init__(self, fail_rename=False):
            self.fail_rename = fail_rename
            self.part = None
            self.removed = []
            self.renamed = []

        def put(self, local_path, part):
            self.part = part

        def rename(self, part, remote_path):
            if self.fail_rename:
                raise IOError("rename failed")
            self.renamed.append(remote_path)

        def remove(self, part):
            self.removed.append(part)

        def close(self):
            pass

    def test_failed_rename_removes_part(self):
        fake = self.FakeSftp(fail_rename=True)
        with patch.object(sftp_client, "_open_sftp", return_value=fake):
            with self.assertRaises(IOError):
                sftp_client.upload(None, "local", "/remote/x")
        self.assertEqual(len(fake.removed), 1)
        self.assertTrue(fake.part.endswith(".part"))

    def test_cancel_removes_part(self):
        fake = self.FakeSftp()
        with patch.object(sftp_client, "_open_sftp", return_value=fake):
            result = sftp_client.upload(None, "local", "/remote/x",
                                        cancel_check=lambda: True)
        self.assertFalse(result)
        self.assertEqual(len(fake.removed), 1)
        self.assertEqual(fake.renamed, [])

    def test_attempt_names_are_unique(self):
        fakes = [self.FakeSftp(), self.FakeSftp()]
        with patch.object(sftp_client, "_open_sftp", side_effect=fakes):
            sftp_client.upload(None, "local", "/remote/x")
            sftp_client.upload(None, "local", "/remote/x")
        self.assertNotEqual(fakes[0].part, fakes[1].part)


class LocalPartCleanupTest(unittest.TestCase):
    def test_local_part_names_are_unique(self):
        """本地原子写/下载重试也不得复用同一个 .part 名。"""
        from marketing_qa.common.atomic_io import atomic_download, part_path
        with tempfile.TemporaryDirectory() as tmp:
            target = str(Path(tmp) / "y")
            first, second = part_path(target), part_path(target)
            self.assertNotEqual(first, second)
            self.assertTrue(first.endswith(".part") and second.endswith(".part"))
            seen = []

            def fake_fetch(part):
                Path(part).write_text("x", encoding="utf-8")
                seen.append(part)

            self.assertTrue(atomic_download(fake_fetch, target))
            self.assertTrue(atomic_download(fake_fetch, target))
            self.assertNotEqual(seen[0], seen[1])


if __name__ == "__main__":
    unittest.main()
