import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tieba_alerts import incidents


class TestAlerts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.now = datetime(2026, 1, 3, 14, tzinfo=timezone(timedelta(hours=8)))
        self.t = int(self.now.timestamp())
        self.db = sqlite3.connect(self.state / "replies.sqlite3")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE jobs_v2(key TEXT PRIMARY KEY,kind,day,status,job,created);
            CREATE TABLE topic_pending_v1(job_key,forum,next_at,failures,day);
        """)

    def job(self, key, status, kind="topic", **kwargs):
        data = dict(forum="示例", body="PRIVATE", actor="123456789", **kwargs)
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO jobs_v2 VALUES (?,?,?,?,?,?)",
                (key, kind, "2026-01-03", status, json.dumps(data), self.t - 60),
            )

    def event(self, key, stage, **kwargs):
        with (self.state / "engine.log").open("a") as log:
            print(
                json.dumps(dict(key=key, stage=stage, at=self.t - 30, **kwargs)),
                file=log,
            )

    def items(self):
        return incidents(self.root, self.now)["items"]

    def test_read_alert_recovers_and_redacts(self):
        key = "notice-read-12345001"
        self.event(key, "notification_target_unavailable", kind="followup",
                   state="not_visible", reason="PRIVATE", sdkCode=29)
        first = self.items()[0]
        self.assertIn("删除状态未知", first["reason"])
        self.assertNotIn("PRIVATE", str(first))
        self.assertNotIn("12345001", str(first))
        self.event(key, "notification_other_dialogue", state="skipped")
        self.assertEqual(self.items()[0]["level"], "ok")

    def test_skip_not_an_alert(self):
        self.event("notice-read-12345002", "notification_other_dialogue", state="skipped")
        self.assertEqual(self.items(), [])

    def test_cdp_retries_one_result(self):
        key = "auto-topic-2026-01-03-1300"
        self.event("2026-01-03-topic-13:00", "scheduled_failure")
        for attempt in (1, 2):
            self.event(key, "topic_verification_retry", attempt=attempt)
        self.job(key, "attempted")
        self.assertEqual([r["level"] for r in self.items()], ["pending"])
        self.job(key, "verified", verificationAttempts=2)
        (result,) = self.items()
        self.assertEqual(result["level"], "ok")
        self.assertIn("浏览器验证触发 2 次", result["details"])

    def test_reply_fallback_and_privacy(self):
        self.job(
            "r",
            "verified",
            "ordinary",
            manualOutcome="expired",
            appReceipt={
                "platformCode": 5,
                "vcode_type": "6",
                "need_vcode": True,
                "errorMessage": "验证码不正确 BDUSS=PRIVATE",
            },
            browserReceipt={"state": "submitted"},
        )
        (result,) = self.items()
        self.assertEqual(result["level"], "ok")
        self.assertIn("平台码 5", result["details"])
        self.assertNotIn("PRIVATE", str(result))
        self.assertNotIn("123456789", str(result))

    def test_expiry_and_late_readback(self):
        self.job("f", "awaiting_verification", "followup", manualUntil=self.t + 120)
        self.assertEqual(self.items()[0]["level"], "action")
        self.now += timedelta(seconds=125)
        self.assertEqual(self.items()[0]["label"], "验证超时")
        self.job("f", "blocked", "followup", manualOutcome="expired")
        self.assertEqual(self.items()[0]["label"], "验证超时")
        self.job("f", "verified", "followup", manualOutcome="expired")
        self.assertEqual(self.items()[0]["label"], "已恢复")

    def test_queue_and_new_day(self):
        self.event("topic-x", "topic_deferred", state="APIConnectionError", kind="plan")
        with self.db:
            self.db.execute(
                "INSERT INTO topic_pending_v1 VALUES('topic-x','示例',?,1,'2026-01-03')",
                (self.t + 60,),
            )
        self.assertEqual(self.items()[0]["label"], "等待重试")
        self.job("topic-x", "verified")
        self.assertEqual(self.items()[0]["label"], "已恢复")
        self.now += timedelta(days=7)
        self.assertEqual(self.items(), [])
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM jobs_v2").fetchone()[0], 1
        )

    def test_distinct_tasks_and_read_only(self):
        self.job("a", "blocked", "sign")
        self.job("b", "rejected", "water", appReceipt={"errorMessage": "验证码不正确"})
        self.job("c", "verified", "ordinary")
        self.job("d", "skipped", "followup")
        before = self.db.total_changes
        self.assertEqual({r["task"] for r in self.items()}, {"签到", "水楼"})
        self.assertIn("验证码不正确", str(self.items()))
        self.assertEqual(self.db.total_changes, before)
