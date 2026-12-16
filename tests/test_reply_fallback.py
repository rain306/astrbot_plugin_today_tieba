"""Run without AstrBot, login data, network access or a browser."""

import io
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "engine"))
with patch.object(
    sys,
    "stdin",
    io.TextIOWrapper(
        io.BytesIO(
            json.dumps(
                {"mode": "test", "config": {}, "runtime": ".", "login": {}}
            ).encode()
        )
    ),
):
    import engine as e


class TestTopicRouting(unittest.TestCase):
    def test_preserve_required_labels(self):
        body = "发在【闲聊】分区。正文"
        self.assertEqual(e.clean_topic_draft("标题", body, "闲聊", []), "正文")
        for text, rules in [(body, ["正文必须标注分区"]), ("发在闲聊分区？", [])]:
            self.assertEqual(e.clean_topic_draft("标题", text, "闲聊", rules), text)

    def test_joint_selection_with_different_review_settings(self):
        cfg = dict(decision_provider="model", decision_effort="medium", review_effort="high")
        nested = dict(cfg, review_effort="medium", draft_provider="other")
        targets = {"2": {"text": "reply"}}
        with patch.object(e, "feature_config", return_value=nested), patch.object(
            e, "reply_content", return_value=("top", "answer")
        ) as decide:
            self.assertEqual(e.decide_replies(cfg, {}, targets, top=True, nested=True,
                                              rules="", dry=True), ("top", "answer"))
            decide.assert_called_once()
            self.assertTrue(decide.call_args.args[0]["top_level_enabled"])
            self.assertEqual(decide.call_args.kwargs["nested_route"]["draft_provider"], "other")

    def test_priority_expires(self):
        db = Mock()
        db.execute.return_value.fetchone.return_value = (1000,)
        cfg = {"_board": "test", "own_topic_priority_hours": 4}
        now = Mock()
        for ts, expected in [(999, False), (1000, True), (15399, True), (15400, False)]:
            now.timestamp.return_value = ts
            self.assertEqual(e.fresh_topic_comment(db, cfg, "1", now), expected)


class TestReplyFallback(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "receipts").mkdir()
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute(
            "CREATE TABLE jobs_v2(key TEXT PRIMARY KEY,kind,day,status,job,pid,created)"
        )
        self.day = e.datetime.now(e.ZONE).date().isoformat()
        self.config = dict(
            cdp_enabled=True, nested_transport="app_api", top_transport="app_api"
        )
        self.app = Mock(
            return_value=dict(state="blocked", platformCode=5, reason="captcha")
        )
        self.web = Mock()
        self.wait = Mock()
        self.proof = Mock(return_value=dict(state="unknown"))
        self.before = dict(
            state="blocked_before_click",
            dispatchStarted=False,
            reason="browser_operation_failed",
        )
        self.sent = dict(state="pending_mcp_readback", dispatchStarted=True)
        self.job = dict(
            key="testing",
            kind="followup",
            parent="123456789",
            tid="999999999",
            body="示例文字",
        )

        def snapshot(cfg, job):
            job.update(actor="1", prior=[], attemptTime=int(time.time()))

        self.enterContext(
            patch.multiple(
                e,
                ROOT=self.root,
                WRITES_ACTIVE=Mock(exists=lambda: True),
                active=lambda: True,
                sdk_account=lambda: dict(actor="1", profile="test"),
                current_default_persona=lambda: ("", ""),
                nested_snapshot=snapshot,
                read=lambda *a, **k: [],
                app_reply=self.app,
                browser=self.web,
                prepare_reply_meme=lambda j: None,
                readback=self.proof,
                rpc=Mock(side_effect=AssertionError("unexpected RPC")),
            )
        )
        self.enterContext(patch.object(e.legacy, "log", Mock()))
        self.enterContext(patch.object(e.time, "sleep", self.wait))

    def send(self):
        return e.execute(self.db, self.config, self.job, self.day)

    def test_success_and_idempotence(self):
        self.web.side_effect = [self.before, self.before, self.sent]
        self.proof.return_value = dict(state="verified", pid="111111111")
        self.assertEqual(self.send()["state"], "verified")
        self.assertEqual(self.send()["state"], "verified")
        self.assertEqual(self.web.call_count, 3)
        self.assertEqual([c.args[0] for c in self.wait.call_args_list], [2, 5])
        self.assertEqual(self.app.call_count, 1)
        self.assertEqual(self.job["appReceipt"]["platformCode"], 5)
        self.assertEqual(self.job["browserReceipt"]["state"], "pending_mcp_readback")

    def test_all_routes(self):
        for n, (kind, parent) in enumerate(
            [
                ("water", None),
                ("water", "111111111"),
                ("ordinary", None),
                ("ordinary", "111111111"),
                ("followup", "111111111"),
            ]
        ):
            self.job = dict(
                key="job-" + str(n), kind=kind, tid="123456789", parent=parent, body="3"
            )
            self.web.return_value = self.sent
            self.assertEqual(self.send()["state"], "unknown")
            self.assertEqual(self.web.call_count, n + 1)

    def test_disabled_and_no_browser(self):
        for n, key in enumerate(("reply_web_fallback", "cdp_enabled")):
            self.config.update(reply_web_fallback=True, cdp_enabled=True)
            self.config[key] = False
            self.job["key"] = "off-" + str(n)
            self.assertEqual(self.send()["state"], "blocked")
        self.web.assert_not_called()

    def test_limit_and_spacing(self):
        self.config.update(reply_web_attempts=4, reply_web_intervals=["3", "8"])
        self.web.return_value = self.before
        self.assertEqual(self.send()["state"], "blocked_before_click")
        self.assertEqual(self.web.call_count, 5)
        self.assertTrue(self.job["cdpFinalAttempt"])
        self.assertEqual([c.args[0] for c in self.wait.call_args_list], [3, 8, 8])
        self.assertEqual(
            e.web_fallback_policy(
                dict(reply_web_attempts=999, reply_web_intervals=[0, 800])
            ),
            (5, [1, 60]),
        )

    def test_no_second_submission(self):
        for n, result in enumerate(
            [
                dict(state="unknown", dispatchStarted=True),
                dict(self.before, reason="account_mismatch"),
                dict(self.before, dispatchStarted=True),
                dict(self.before, browserAck="request_finished"),
                self.sent,
            ]
        ):
            self.job["key"] = "once-" + str(n)
            self.web.return_value = result
            self.send()
            self.send()
            self.assertEqual(self.web.call_count, n + 1)

    def test_receipt_survives(self):
        f = self.root / "receipts/v2-testing.attempt.json"

        def ambiguous(*args):
            f.write_text("{}")
            return self.before

        self.web.side_effect = ambiguous
        self.assertEqual(self.send()["state"], "unknown")
        self.assertTrue(f.exists())
        self.web.assert_called_once()

    def test_already_attempted(self):
        (self.root / "receipts/v2-testing.ack.json").write_text("{}")
        self.assertEqual(self.send()["state"], "unknown")
        self.web.assert_not_called()

    def test_app_failures(self):
        for n, result in enumerate(
            [
                dict(state="unknown", reason="captcha"),
                dict(state="submitted"),
                dict(state="blocked", platformCode=5, pid="111111111"),
                dict(state="rejected", platformCode=3280004),
                dict(state="blocked_before_send", reason="account_mismatch"),
            ]
        ):
            self.job["key"] = "app-" + str(n)
            self.app.return_value = result
            self.send()
        self.web.assert_not_called()

    def test_browser_timeout(self):
        self.web.side_effect = e.subprocess.TimeoutExpired("browser", 30)
        self.assertEqual(self.send()["state"], "unknown")
        self.web.assert_called_once()

    def test_snapshot_change(self):
        with patch.object(e, "target_unchanged", return_value=False):
            self.assertEqual(self.send()["state"], "unknown")
        self.web.assert_not_called()

    def test_verification_then_success(self):
        files = []

        def web(job, *args):
            # An explicit verification result can arrive after the click.
            self.proof.assert_not_called()
            path = e.reply_file(job, "attempt")
            with path.open("x") as stream:
                stream.write("{}")
            files.append(path)
            if len(files) < 3:
                return dict(state="unknown", verification=True, dispatchStarted=True)
            return self.sent

        self.web.side_effect = web
        self.proof.return_value = dict(state="verified", pid="111111111")
        with patch.object(e, "target_unchanged", return_value=True) as preflight:
            self.assertEqual(self.send()["state"], "verified")
            preflight.assert_called_once()
        self.proof.assert_called_once()
        self.assertEqual(self.job["webVerifications"], 2)
        self.assertEqual(self.job["webAttempts"], 3)
        self.assertEqual([c.args[0] for c in self.wait.call_args_list], [2, 5])
        self.assertEqual(len(set(files)), 3)
        self.assertTrue(all(p.exists() for p in files))
        self.assertEqual(files[-1].name, "v2-testing.web-3.attempt.json")

    def test_verification_exhaustion(self):
        self.config.update(reply_web_attempts=2, reply_web_intervals=["7"])
        self.web.side_effect = [
            dict(self.before, reason="captcha"),
            dict(state="pending_mcp_readback", browserAck="verification_required"),
            dict(state="unknown", verification=True, dispatchStarted=True),
        ]
        self.assertEqual(self.send()["state"], "blocked")
        self.proof.assert_not_called()
        self.web.assert_called()
        self.assertEqual(self.web.call_count, 3)
        self.assertEqual(self.job["webAttempts"], 2)
        self.assertEqual(self.job["webVerifications"], 3)
        self.assertTrue(self.job["cdpFinalAttempt"])
        self.wait.assert_called_once_with(7)
        self.assertEqual(self.send()["state"], "blocked")
        self.assertEqual(self.web.call_count, 3)

    def test_final_mouse_click(self):
        for limit in (1, 3, 5):
            self.proof.reset_mock()
            self.wait.reset_mock()
            self.config.update(reply_web_attempts=limit)
            self.job = dict(
                key=f"last-{limit}", kind="ordinary", tid="111111111", body="测试"
            )
            routes = []

            def browser(job, *args, routes=routes):
                self.proof.assert_not_called()
                routes.append(job["via"])
                path = e.reply_file(job, "attempt")
                with path.open("x") as stream:
                    stream.write("{}")
                if job["via"] == "web_form":
                    return dict(
                        state="pending_mcp_readback",
                        verification=True,
                        dispatchStarted=True,
                    )
                return self.sent

            self.web.side_effect = browser
            self.proof.return_value = dict(state="verified", pid="111111112")
            self.assertEqual(self.send()["state"], "verified")
            self.assertEqual(self.send()["state"], "verified")
            self.proof.assert_called_once()
            self.assertEqual(routes, ["web_form"] * limit + ["cdp"])
            self.assertEqual(self.wait.call_count, limit - 1)
            self.assertEqual(self.job["webReceiptAttempt"], limit + 1)
            self.assertTrue(self.job["cdpFinalAttempt"])

    def test_verification_then_ambiguous(self):
        self.web.side_effect = [
            dict(self.before, verification=True),
            dict(state="unknown", dispatchStarted=True),
        ]
        self.assertEqual(self.send()["state"], "unknown")
        self.assertEqual(self.web.call_count, 2)
        self.proof.assert_called_once()

class TestNoticeResolution(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE jobs_v2(key TEXT PRIMARY KEY,kind,day,status,job,pid,created)")
        self.item = dict(pid="12345001", quote="12345002", tid="12345003", type="comment",
                         author="42", channel="reply", created=int(time.time()))
        self.visible = dict(parent=dict(pid="12345004", floor=4, author_id="12"),
                            rows=[dict(pid=self.item["pid"], reply_to_id="23", author_id="42", text="test")])
        self.feed = dict(ok=True, replies=dict(ok=True, events=[self.item]), mentions=dict(ok=True, events=[]))
        self.cfg = dict(_board="example", mentions_enabled=True, reply_notifications_enabled=True)
        self.args = (self.db, self.cfg, dict(actor="91", since=0), "2026-01-01")

    def run_twice(self):
        with patch.object(e, "sdk_request", return_value=self.feed), patch.object(
            e, "followup_wait", return_value=("", "")
        ), patch.object(e.legacy, "log"), patch.object(
            e, "_read", return_value=self.visible
        ) as read, patch.object(e, "respond_to_notification") as send:
            e.sdk_followup(*self.args)
            e.sdk_followup(*self.args)
            self.assertEqual(read.call_count, 1)
            send.assert_not_called()

    def test_other_members_skip_once_allow_later_mention(self):
        self.run_twice()
        raw, state = self.db.execute("SELECT job,status FROM jobs_v2").fetchone()
        self.assertEqual(state, "skipped")
        self.assertEqual(json.loads(raw)["parent"], self.visible["parent"]["pid"])
        self.assertTrue(e.notification_pending(self.db, self.item["pid"], True))

    def test_direct_reply_and_mention(self):
        with patch.object(e,"_read",return_value=self.visible):
            for mode, recipient in (("mention","23"), ("reply","91"), ("reply","0")):
                self.item["channel"] = mode
                self.visible["parent"]["author_id"] = "91"
                self.visible["rows"][0]["reply_to_id"] = recipient
                target = e.notification_target(self.db, self.cfg, self.item, "91")
                self.assertEqual(target[0], "12345004")
                self.assertEqual(target[1]["pid"], self.item["pid"])

    def test_missing_and_mismatch_never_cached_as_skips(self):
        with patch.object(e,"_read",return_value=self.visible):
            for reason, changes in (("notice_author",dict(author="43")),
                                    ("parent mismatch",dict(type="post")),
                                    ("notice_missing",dict(pid="12345999"))):
                with self.assertRaisesRegex(ValueError, reason):
                    e.notification_target(self.db, self.cfg, dict(self.item, **changes), "91")
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs_v2").fetchone()[0], 0)

    def test_diagnostics(self):
        for error,label in [(TimeoutError(),"timeout"),(ConnectionError(),"network"),
                            (ValueError("notice_deleted"),"deleted"),
                            (ValueError("notice_verification"),"verification"),
                            (ValueError("贴吧 SDK 未返回内容（29）"),"sdk_error"),
                            (ValueError("private"),"read_error")]:
            self.assertEqual(e.notice_error(error), label)
