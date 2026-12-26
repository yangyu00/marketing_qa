"""预算约束、启动补跑、会话复用、告警同源与契约清理的回归守卫。"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import scripts.alert_status as alert_status
from marketing_qa import cli
from marketing_qa.config.settings import Settings
from marketing_qa.runtime import batch, budget, healthcheck
from marketing_qa.runtime import status as batch_status
from marketing_qa.runtime.scheduler import SequentialTaskScheduler

ROOT = Path(__file__).resolve().parent.parent


def _settings(root: Path, **extra) -> Settings:
    (root / "inbox").mkdir(exist_ok=True)
    (root / "output").mkdir(exist_ok=True)
    env = {"MQ_LOCAL_INPUT_DIR": str(root / "inbox"),
           "MQ_LOCAL_OUTPUT_DIR": str(root / "output")}
    env.update({k: str(v) for k, v in extra.items()})
    return Settings.from_env(env)


class BudgetTest(unittest.TestCase):
    def test_batch_budget_never_exceeds_cycle(self):
        s = Settings.default()
        self.assertGreater(budget.compute_batch_budget(s), s.schedule_cycle_seconds())
        self.assertLessEqual(budget.batch_budget(s),
                             s.schedule_cycle_seconds() - budget.FINISH_MARGIN_SECONDS)

    def test_fetch_window_leaves_room_for_other_stages(self):
        s = Settings.default()
        cap = budget.batch_budget(s)
        fetch = budget.fetch_budget(s, cap)
        self.assertLessEqual(fetch, cap * budget.FETCH_WINDOW_RATIO)
        # 取数之外仍要留足阶段 2~4、回传预留与收尾余量
        self.assertGreater(cap - fetch, budget.compute_upload_reserve(s)
                           + budget.FINISH_MARGIN_SECONDS)
        self.assertLess(fetch, 8 * 3600 + 600)

    def test_effective_fetch_retries_matches_window(self):
        s = Settings.default()
        cap = budget.batch_budget(s)
        retries = budget.effective_fetch_retries(s, cap)
        per_attempt = budget.attempt_seconds(s)
        self.assertEqual(per_attempt, s.interval_seconds + budget.SFTP_ATTEMPT_IO_OVERHEAD)
        self.assertLess(retries, s.retry_times)
        self.assertLessEqual(retries * per_attempt, budget.fetch_budget(s, cap))
        self.assertEqual(retries, int(budget.fetch_budget(s, cap) // per_attempt))

    def test_execute_batch_uses_effective_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp))
            seen = {}

            async def fake_scheduler(scheduler, cfg):
                seen["cfg"] = cfg

            with patch.object(batch, "run_scheduler", fake_scheduler):
                asyncio.run(batch.execute_batch(
                    s, datetime(2026, 12, 24), strict=True,
                    status_owner=batch_status.STATUS_OWNER_ONCE,
                    observe=False, cleanup_after=False))
            self.assertEqual(seen["cfg"]["RETRY_TIMES"],
                             budget.effective_fetch_retries(s, budget.batch_budget(s)))
            self.assertLess(seen["cfg"]["RETRY_TIMES"], s.retry_times)
            self.assertEqual(seen["cfg"]["NOMINAL_RETRY_TIMES"], s.retry_times)


class CatchUpTest(unittest.TestCase):
    def setUp(self):
        cli._CATCH_UP_ATTEMPTED = False

    @staticmethod
    def _catch_up(settings, now=None):
        return asyncio.run(cli._catch_up_if_missed(settings, now=now))

    def test_recent_due_daily(self):
        s = Settings.default()
        now = datetime(2026, 12, 26, 0, 30)  # 尚未到今日 01:05
        self.assertEqual(cli._recent_due(s, now), datetime(2026, 12, 25, 1, 5))
        now = datetime(2026, 12, 26, 2, 0)
        self.assertEqual(cli._recent_due(s, now), datetime(2026, 12, 26, 1, 5))

    def test_catch_up_horizon_follows_cycle(self):
        self.assertEqual(cli.CATCH_UP_MAX_CYCLES, 3)
        self.assertEqual(Settings.default().schedule_cycle_seconds(), 24 * 3600)

    def test_daily_missed_window_triggers_catch_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp))
            now = datetime(2026, 12, 26, 2, 0)
            calls = []

            async def fake_cycle(settings, trigger_time=None):
                calls.append(trigger_time)

            with patch.object(cli, "_run_batch_cycle", fake_cycle):
                self._catch_up(s, now=now)
            self.assertEqual(calls, [datetime(2026, 12, 26, 1, 10)])

    def test_existing_output_skips_catch_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp))
            now = datetime(2026, 12, 26, 2, 0)
            s.output_path(now).write_text("done", encoding="utf-8")
            calls = []

            async def fake_cycle(settings, trigger_time=None):
                calls.append(trigger_time)

            with patch.object(cli, "_run_batch_cycle", fake_cycle):
                self._catch_up(s, now=now)
            self.assertEqual(calls, [])

    def test_guard_allows_only_one_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp))
            now = datetime(2026, 12, 26, 2, 0)
            calls = []

            async def fake_cycle(settings, trigger_time=None):
                calls.append(trigger_time)

            with patch.object(cli, "_run_batch_cycle", fake_cycle):
                self._catch_up(s, now=now)
                self._catch_up(s, now=now)
            self.assertEqual(len(calls), 1)


class SessionReuseTest(unittest.TestCase):
    def test_pipeline_injects_single_client(self):
        s = Settings.default()
        tasks, cfg = batch.task_pipeline(s, datetime(2026, 12, 24))
        self.assertEqual(len(tasks), 4)
        self.assertIs(cfg["MODEL_CLIENT"], cfg["MODEL_CLIENT"])
        for _, args, _ in tasks:
            self.assertIs(args[0], cfg)

    def test_scheduler_closes_batch_client(self):
        closed = []

        class FakeClient:
            async def aclose(self):
                closed.append(True)

        class FakeScheduler(SequentialTaskScheduler):
            async def run(self):
                return None

        client = FakeClient()
        asyncio.run(batch.run_scheduler(FakeScheduler(), {"MODEL_CLIENT": client}))
        self.assertEqual(closed, [True])


class AlertParityTest(unittest.TestCase):
    def test_healthcheck_and_alert_share_judgement(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").mkdir()
            now = datetime(2026, 12, 26, 12, 0, 0)
            path = root / "output" / ".batch.status"
            path.write_text(json.dumps({
                "heartbeat_at": now.isoformat(timespec="seconds"),
                "stale_seconds": 300, "consecutive_failures": 2,
                "last_error": "boom"}), encoding="utf-8")
            alerts = batch_status.status_alerts(root, now, consecutive_threshold=1)
            self.assertTrue(any("连续失败" in a for a in alerts))

            with patch.object(healthcheck, "_PROC_CMDLINE", root / "none"):
                ok, reason = healthcheck.check(
                    root=root, now=now + timedelta(seconds=600))
            self.assertFalse(ok)
            self.assertIn("陈旧", reason)

    def test_alert_defaults_to_script_project_root(self):
        self.assertEqual(alert_status.status_dirs(), [alert_status.ROOT / "output"])

    def test_alert_from_foreign_cwd_uses_script_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            code = ("import sys; sys.path.insert(0, %r); "
                    "import scripts.alert_status as a; print(a.status_dirs()[0])" % str(ROOT))
            out = subprocess.check_output([sys.executable, "-c", code],
                                          cwd=tmp, text=True)
        self.assertEqual(out.strip(), str(ROOT / "output"))

    def test_explicit_root_respects_custom_output_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "custom").mkdir()
            with patch.dict(os.environ, {"MQ_LOCAL_OUTPUT_DIR": "custom"}):
                self.assertEqual(batch_status.configured_status_dirs(root),
                                 [root / "custom"])

    def test_alert_reports_missing_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(alert_status.evaluate(Path(tmp)))

    def test_alert_advises_rerun(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").mkdir()
            now = datetime(2026, 12, 26, 12, 0, 0)
            (root / "output" / ".batch.status").write_text(json.dumps({
                "heartbeat_at": now.isoformat(timespec="seconds"),
                "stale_seconds": 3600, "consecutive_failures": 1,
                "last_error": "boom"}), encoding="utf-8")
            self.assertTrue(any("补跑" in a for a in
                                alert_status.evaluate(root, now=now)))


class ContractCleanupTest(unittest.TestCase):
    def test_singular_profile_key_is_ignored(self):
        s = Settings.from_env({"MQ_PROFILE": "nope"})
        self.assertEqual(s.profile, "marketing")

    def test_qa01_mirror_has_no_silent_drops(self):
        from marketing_qa.contract.qa_io import RES_FIELDS
        from marketing_qa.profiles.marketing import packages
        values = set(packages.prompt_registry.get("101").mirror_dict.values())
        self.assertEqual(len(values), 30)
        self.assertTrue(values.issubset(set(RES_FIELDS)))


if __name__ == "__main__":
    unittest.main()
