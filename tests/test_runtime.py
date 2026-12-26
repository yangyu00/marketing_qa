"""调度、锁、状态、健康检查、清理、配额与日志格式的离线回归。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from marketing_qa.config.settings import Settings
from marketing_qa.runtime import healthcheck, lock, model_quota, retention
from marketing_qa.runtime import status as batch_status
from marketing_qa.runtime.logging_conf import configure_logging
from marketing_qa.runtime.scheduler import BatchFailedError, SequentialTaskScheduler


class SchedulerTest(unittest.TestCase):
    def test_order_and_failure(self):
        calls = []

        async def one(v):
            calls.append(v)

        s = SequentialTaskScheduler()
        s.create_batch([(one, ("a",), {}), (one, ("b",), {})], datetime(2026, 12, 24))
        asyncio.run(s.run())
        self.assertEqual(calls, ["a", "b"])

        async def boom():
            raise RuntimeError("boom")

        s2 = SequentialTaskScheduler()
        s2.create_batch([(one, ("x",), {}), (boom, (), {}), (one, ("y",), {})],
                        datetime(2026, 12, 24))
        with self.assertRaises(BatchFailedError):
            asyncio.run(s2.run())
        self.assertEqual(calls, ["a", "b", "x"])


class SchedulerHeartbeatTest(unittest.TestCase):
    """普通心跳分片不得刷「时钟跳变」WARNING，真跳变仍须告警。"""

    class FakeDatetime(datetime):
        seq: list = []

        @classmethod
        def now(cls, tz=None):
            return cls.seq.pop(0) if len(cls.seq) > 1 else cls.seq[0]

    @staticmethod
    async def _fake_sleep(seconds):
        return None

    def _run_wait(self, timeline):
        from marketing_qa.common import wallclock
        from marketing_qa.runtime import scheduler as sched
        self.FakeDatetime.seq = list(timeline)
        with patch.object(wallclock, "datetime", self.FakeDatetime), \
             patch.object(sched.asyncio, "sleep", self._fake_sleep), \
             patch.object(sched.logger, "warning") as warn:
            asyncio.run(sched._wait_with_heartbeat(
                datetime(2026, 12, 26, 1, 8, 0), lambda: None, 60))
        return warn

    def test_normal_slices_are_silent(self):
        warn = self._run_wait([
            datetime(2026, 12, 26, 1, 5, 0),
            datetime(2026, 12, 26, 1, 6, 0),
            datetime(2026, 12, 26, 1, 7, 0),
            datetime(2026, 12, 26, 1, 8, 0),
            datetime(2026, 12, 26, 1, 8, 0),
        ])
        warn.assert_not_called()

    def test_real_clock_skew_still_warns(self):
        warn = self._run_wait([
            datetime(2026, 12, 26, 1, 5, 0),
            datetime(2026, 12, 26, 1, 6, 0),
            datetime(2026, 12, 26, 1, 7, 0),
            datetime(2026, 12, 26, 1, 7, 30),
            datetime(2026, 12, 26, 1, 7, 30),
            datetime(2026, 12, 26, 1, 8, 0),
            datetime(2026, 12, 26, 1, 8, 0),
        ])
        self.assertEqual(warn.call_count, 1)
        self.assertIn("时钟跳变", warn.call_args[0][0])


class ModelQuotaInjectionTest(unittest.TestCase):
    def test_quota_is_request_scoped(self):
        from marketing_qa.clients.model_client import make_model_api
        from marketing_qa.pipeline import _batch_process
        quota = asyncio.Semaphore(2)
        client = make_model_api({"MODEL_CONCURRENCY": 2}, quota)
        self.assertIs(client._quota, quota)
        self.assertFalse(hasattr(client, "_semaphore"))

        async def fake(_client, sys_contents, _user):
            return ["" for _ in sys_contents]

        with patch.object(_batch_process, "async_llm_batch_queries", fake):
            got = asyncio.run(_batch_process.batch_query(
                None, ["s1", "s2"], ["u1", "u2"]))
        self.assertEqual(got, ["", ""])


class LockTest(unittest.TestCase):
    def test_acquire_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.lock"
            fd = lock.acquire(path)
            if fd is lock.UNSUPPORTED:
                self.skipTest("平台无 fcntl")
            self.assertIsNone(lock.acquire(path))
            lock.release(fd)
            fd2 = lock.acquire(path)
            self.assertIsNotNone(fd2)
            lock.release(fd2)


def _settings(root: Path, **extra) -> Settings:
    (root / "inbox").mkdir()
    (root / "output").mkdir()
    env = {"MQ_LOCAL_INPUT_DIR": str(root / "inbox"),
           "MQ_LOCAL_OUTPUT_DIR": str(root / "output")}
    env.update({k: str(v) for k, v in extra.items()})
    return Settings.from_env(env)


class StatusTest(unittest.TestCase):
    def test_start_result_and_failure_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp))
            batch_status.record_start(s)
            data = batch_status.read_status(s)
            self.assertEqual(data["phase"], "running")
            self.assertEqual(data["profile"], "marketing")
            batch_status.record_result(s, "failure", "oops")
            batch_status.record_result(s, "failure", "again")
            data = batch_status.read_status(s)
            self.assertEqual(data["consecutive_failures"], 2)
            self.assertEqual(data["last_error"], "again")
            batch_status.record_result(s, "success")
            self.assertEqual(batch_status.read_status(s)["consecutive_failures"], 0)
            batch_status.record_heartbeat(s)
            self.assertIn("heartbeat_at", batch_status.read_status(s))


class HealthcheckTest(unittest.TestCase):
    def test_fresh_and_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").mkdir()
            path = root / "output" / ".batch.status"
            now = datetime(2026, 12, 26, 12, 0, 0)
            path.write_text(json.dumps({"heartbeat_at": now.isoformat(timespec="seconds"),
                                        "stale_seconds": 300}), encoding="utf-8")
            with patch.object(healthcheck, "_PROC_CMDLINE", root / "none"):
                ok, _ = healthcheck.check(root=root, now=now)
                self.assertTrue(ok)
                bad, reason = healthcheck.check(
                    root=root, now=datetime(2026, 12, 26, 12, 10, 0))
                self.assertFalse(bad)
                self.assertIn("陈旧", reason)

    def test_no_status_file_is_healthy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").mkdir()
            with patch.object(healthcheck, "_PROC_CMDLINE", root / "none"):
                ok, reason = healthcheck.check(root=root)
                self.assertTrue(ok)
                self.assertIn("启动期", reason)

    def test_missing_status_dir_is_unhealthy(self):
        """脱卷 / 挂卷未挂载不能再用「启动期」掩盖。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(healthcheck, "_PROC_CMDLINE", root / "none"):
                ok, reason = healthcheck.check(root=root)
                self.assertFalse(ok)
                self.assertIn("状态目录不存在", reason)


class RetentionTest(unittest.TestCase):
    def _touch(self, path: Path, mtime=None):
        path.write_text("x", encoding="utf-8")
        if mtime:
            os.utime(path, (mtime.timestamp(), mtime.timestamp()))

    def test_expired_details_and_active_tmp_protection(self):
        now = datetime(2026, 12, 26)
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp), MQ_RETENTION_DAYS=1)
            old = datetime(2020, 1, 1)
            names = [
                s.input_filename(now), s.output_filename(now),
                s.input_filename(old), s.output_filename(old),
                s.error_filename(old), s.skip_filename(old),
                s.error_bak_filename(old),
            ]
            for name in names:
                directory = s.local_input_dir if name.startswith(s.input_prefix) \
                    else s.local_output_dir
                self._touch(directory / name)
            active = s.local_output_dir / (s.output_filename(now) + ".123.part")
            self._touch(active, now)
            result = retention.cleanup(s, now=now)
            self.assertFalse(result["dry_run"])
            self.assertEqual(len(result["removed"]), 5)
            self.assertTrue((s.local_input_dir / s.input_filename(now)).exists())
            self.assertTrue((s.local_output_dir / s.output_filename(now)).exists())
            self.assertTrue(active.exists())

    def test_dry_run(self):
        now = datetime(2026, 12, 26)
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp), MQ_RETENTION_DAYS=1, MQ_RETENTION_DRY_RUN="true")
            self._touch(s.local_output_dir / s.error_filename(datetime(2020, 1, 1)))
            result = retention.cleanup(s, now=now)
            self.assertTrue(result["dry_run"])
            self.assertEqual(len(result["candidates"]), 1)

    def test_single_scan_covers_details(self):
        now = datetime(2026, 12, 26)
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp), MQ_RETENTION_DAYS=1)
            self._touch(s.local_output_dir / s.skip_filename(datetime(2020, 1, 1)))
            self._touch(s.local_input_dir / s.input_filename(datetime(2020, 1, 1)))
            result = retention.cleanup(s, now=now)
            self.assertEqual(len(result["removed"]), 2)

    def test_profile_scope_keeps_other_prefixes(self):
        now = datetime(2026, 12, 26)
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp))
            own = s.local_output_dir / (s.output_filename(now) + ".1.part")
            other = s.local_output_dir / "OTHER_PREFIX.1.part"
            self._touch(own)
            self._touch(other)
            retention.cleanup(s, now=now, tmp_max_age_seconds=0, tmp_scope="profile")
            self.assertFalse(own.exists())
            self.assertTrue(other.exists())


class QuotaTest(unittest.TestCase):
    def test_cross_process_quota_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            quota = model_quota.build(Path(tmp), 2)
            if isinstance(quota, asyncio.Semaphore):
                self.skipTest("平台无 fcntl")

            async def run():
                async with quota:
                    self.assertIsNotNone(model_quota._LEASE.get())
                self.assertIsNone(model_quota._LEASE.get())

            asyncio.run(run())
            self.assertTrue(list(Path(tmp).glob(".model_quota.*.token")))


class OrphanShardTest(unittest.TestCase):
    def test_orphan_once_shard_is_pruned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").mkdir()
            now = datetime(2026, 12, 26, 12, 0, 0)
            old = root / "output" / ".batch.once.status"
            old.write_text(json.dumps({
                "owner": "once", "heartbeat_at": now.isoformat(timespec="seconds"),
                "stale_seconds": 300}), encoding="utf-8")
            resident = root / "output" / ".batch.status"
            resident.write_text(json.dumps({
                "heartbeat_at": now.isoformat(timespec="seconds"),
                "stale_seconds": 300}), encoding="utf-8")
            paths = batch_status.collect_statuses(root, now + timedelta(seconds=3600))
            self.assertFalse(old.exists())
            self.assertEqual(paths, [resident])

    def test_fresh_once_shard_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").mkdir()
            now = datetime(2026, 12, 26, 12, 0, 0)
            fresh = root / "output" / ".batch.once.status"
            fresh.write_text(json.dumps({
                "owner": "once", "heartbeat_at": now.isoformat(timespec="seconds"),
                "stale_seconds": 300}), encoding="utf-8")
            self.assertEqual(batch_status.collect_statuses(root, now), [fresh])


class LoggingTest(unittest.TestCase):
    def test_single_format_definition(self):
        configure_logging("DEBUG")
        root = logging.getLogger()
        self.assertEqual(root.level, logging.DEBUG)
        self.assertEqual(root.handlers[0].formatter._fmt,
                         "%(asctime)s %(levelname)s [%(name)s] %(message)s")


if __name__ == "__main__":
    unittest.main()
