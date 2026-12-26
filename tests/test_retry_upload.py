"""回传重试、连接异常分型与取数等待的墙上钟复核。"""

from __future__ import annotations

import asyncio
import types
import unittest
from datetime import datetime
from unittest.mock import patch

from marketing_qa.clients import sftp_client
from marketing_qa.pipeline import fetch
from marketing_qa.pipeline import upload as upload_mod
from marketing_qa.pipeline.upload import SftpUploadError
from marketing_qa.runtime.scheduler import BatchFailedError


class UploadRetryTest(unittest.TestCase):
    def _cfg(self, **extra):
        return {
            "OUTPUT_PATH": __file__,
            "REMOTE_OUTPUT_PATH": "/remote/x",
            "UPLOAD_RETRY_TIMES": 3,
            "UPLOAD_INTERVAL_SECONDS": 0.001,
            **extra,
        }

    def test_transient_failure_is_retried(self):
        calls = []

        def flaky(config, local, remote):
            calls.append(1)
            if len(calls) < 3:
                raise IOError("临时中断")
            return True

        with patch.object(upload_mod, "_upload_once", flaky):
            asyncio.run(upload_mod.sftp_put(self._cfg()))
        self.assertEqual(len(calls), 3)

    def test_retry_budget_exhausted_raises(self):
        def always_fail(config, local, remote):
            raise IOError("持续不可用")

        with patch.object(upload_mod, "_upload_once", always_fail):
            with self.assertRaises(SftpUploadError):
                asyncio.run(upload_mod.sftp_put(self._cfg()))

    def test_auth_failure_fails_fast(self):
        calls = []

        def auth_fail(config, local, remote):
            calls.append(1)
            raise sftp_client.SftpConnectionError("认证失败")

        with patch.object(upload_mod, "_upload_once", auth_fail):
            with self.assertRaises(SftpUploadError):
                asyncio.run(upload_mod.sftp_put(self._cfg()))
        self.assertEqual(len(calls), 1)

    def test_cancel_blocks_upload(self):
        import threading
        event = threading.Event()
        event.set()
        with self.assertRaises(SftpUploadError):
            asyncio.run(upload_mod.sftp_put(self._cfg(CANCEL_EVENT=event)))

    def test_missing_output_rejected(self):
        with self.assertRaises(SftpUploadError):
            asyncio.run(upload_mod.sftp_put(self._cfg(OUTPUT_PATH="/no/such/file")))


class FetchClockTest(unittest.TestCase):
    def test_wakeup_rechecks_wall_clock(self):
        sleeps = []

        class FakeDatetime(datetime):
            seq: list = []

            @classmethod
            def now(cls, tz=None):
                return cls.seq.pop(0) if len(cls.seq) > 1 else cls.seq[0]

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        FakeDatetime.seq = [
            FakeDatetime(2026, 12, 25, 10, 0, 0),
            FakeDatetime(2026, 12, 25, 17, 59, 0),
            FakeDatetime(2026, 12, 25, 17, 59, 0),
            FakeDatetime(2026, 12, 25, 18, 0, 1),
            FakeDatetime(2026, 12, 25, 18, 0, 1),
        ]
        from marketing_qa.common import wallclock
        with patch.object(wallclock, "datetime", FakeDatetime), \
             patch.object(fetch.asyncio, "sleep", fake_sleep):
            asyncio.run(fetch._wait_until_wall_clock(
                datetime(2026, 12, 25, 18, 0, 0), None))
        self.assertEqual(sleeps, [28800, 60])


class SftpClassifyTest(unittest.TestCase):
    def test_auth_is_fast_other_is_retryable(self):
        class FakeAuth(Exception):
            pass

        fake = types.SimpleNamespace(AuthenticationException=FakeAuth,
                                     BadHostKeyException=FakeAuth)
        auth_err = sftp_client._classify_connect_error(FakeAuth("bad"), fake)
        self.assertIsInstance(auth_err, sftp_client.SftpConnectionError)
        self.assertIsInstance(sftp_client._classify_connect_error(ValueError("x"), fake),
                              sftp_client.SftpConnectionError)
        retry_err = sftp_client._classify_connect_error(OSError("dns"), fake)
        self.assertIsInstance(retry_err, sftp_client.RemoteNotReadyError)

    def test_batch_failure_carries_cause(self):
        root = ValueError("root")
        err = BatchFailedError("2026-12-24", root)
        self.assertIs(err.cause, root)
        self.assertIs(err.cause, root)


if __name__ == "__main__":
    unittest.main()
