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
with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps({
    "mode": "test", "config": {}, "runtime": ".", "login": {}
}).encode()))):
    import engine as e


class TestReplyFallback(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "receipts").mkdir()
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE jobs_v2(key TEXT PRIMARY KEY,kind,day,status,job,pid,created)")
        self.day = e.datetime.now(e.ZONE).date().isoformat()
        self.config = dict(cdp_enabled=True, nested_transport="app_api", top_transport="app_api")
        self.app = Mock(return_value=dict(state="blocked", platformCode=5, reason="captcha"))
        self.web = Mock()
        self.wait = Mock()
        self.proof = Mock(return_value=dict(state="unknown"))
        self.before = dict(state="blocked_before_click", dispatchStarted=False, reason="browser_operation_failed")
        self.sent = dict(state="pending_mcp_readback", dispatchStarted=True)
        self.job = dict(key="testing",kind="followup",parent="123456789",tid="999999999",body="示例文字")
        def snapshot(cfg, job):
            job.update(actor="1", prior=[], attemptTime=int(time.time()))
        self.enterContext(patch.multiple(e, ROOT=self.root, WRITES_ACTIVE=Mock(exists=lambda:True),
            active=lambda:True, sdk_account=lambda:dict(actor="1",profile="test"),
            current_default_persona=lambda:("", ""), nested_snapshot=snapshot, read=lambda *a,**k:[],
            app_reply=self.app, browser=self.web, prepare_reply_meme=lambda j:None, readback=self.proof,
            rpc=Mock(side_effect=AssertionError("unexpected RPC"))))
        self.enterContext(patch.object(e.legacy, "log", Mock()))
        self.enterContext(patch.object(e.time, "sleep", self.wait))

    def send(self):
        return e.execute(self.db, self.config, self.job, self.day)

    def test_success_and_idempotence(self):
        self.web.side_effect=[self.before,self.before,self.sent]
        self.proof.return_value=dict(state="verified",pid="111111111")
        self.assertEqual(self.send()["state"], "verified")
        self.assertEqual(self.send()["state"], "verified")
        self.assertEqual(self.web.call_count,3)
        self.assertEqual([c.args[0] for c in self.wait.call_args_list],[2,5])
        self.assertEqual(self.app.call_count,1)
        self.assertEqual(self.job["appReceipt"]["platformCode"],5)
        self.assertEqual(self.job["browserReceipt"]["state"],"pending_mcp_readback")

    def test_all_routes(self):
        for n,(kind,parent) in enumerate([("water",None),("water","111111111"),("ordinary",None),
                                           ("ordinary","111111111"),("followup","111111111")]):
            self.job=dict(key="job-"+str(n),kind=kind,tid="123456789",parent=parent,body="3")
            self.web.return_value=self.sent
            self.assertEqual(self.send()["state"],"unknown")
            self.assertEqual(self.web.call_count,n+1)

    def test_disabled_and_no_browser(self):
        for n,key in enumerate(("reply_web_fallback","cdp_enabled")):
            self.config.update(reply_web_fallback=True,cdp_enabled=True)
            self.config[key]=False
            self.job["key"]="off-"+str(n)
            self.assertEqual(self.send()["state"],"blocked")
        self.web.assert_not_called()

    def test_limit_and_spacing(self):
        self.config.update(reply_web_attempts=4,reply_web_intervals=["3","8"])
        self.web.return_value=self.before
        self.assertEqual(self.send()["state"],"blocked_before_click")
        self.assertEqual(self.web.call_count,4)
        self.assertEqual([c.args[0] for c in self.wait.call_args_list],[3,8,8])
        self.assertEqual(e.web_fallback_policy(dict(reply_web_attempts=999,reply_web_intervals=[0,800])),(5,[1,60]))

    def test_no_second_submission(self):
        for n,result in enumerate([dict(state="unknown",verification=True,dispatchStarted=True),
                dict(self.before,verification=True),dict(self.before,reason="account_mismatch"),
                dict(self.before,dispatchStarted=True),dict(self.before,browserAck="request_finished"),
                dict(self.before,reason="captcha"),self.sent]):
            self.job["key"]="once-"+str(n)
            self.web.return_value=result
            self.send()
            self.send()
            self.assertEqual(self.web.call_count,n+1)

    def test_receipt_survives(self):
        f=self.root/"receipts/v2-testing.attempt.json"
        def ambiguous(*args):
            f.write_text("{}")
            return self.before
        self.web.side_effect=ambiguous
        self.assertEqual(self.send()["state"],"unknown")
        self.assertTrue(f.exists())
        self.web.assert_called_once()

    def test_already_attempted(self):
        (self.root/"receipts/v2-testing.ack.json").write_text("{}")
        self.assertEqual(self.send()["state"],"unknown")
        self.web.assert_not_called()

    def test_app_failures(self):
        for n,result in enumerate([dict(state="unknown",reason="captcha"),dict(state="submitted"),
                dict(state="blocked",platformCode=5,pid="111111111"),dict(state="rejected",platformCode=3280004),
                dict(state="blocked_before_send",reason="account_mismatch")]):
            self.job["key"]="app-"+str(n)
            self.app.return_value=result
            self.send()
        self.web.assert_not_called()

    def test_browser_timeout(self):
        self.web.side_effect=e.subprocess.TimeoutExpired("browser",30)
        self.assertEqual(self.send()["state"],"unknown")
        self.web.assert_called_once()

    def test_snapshot_change(self):
        with patch.object(e,"target_unchanged",return_value=False):
            self.assertEqual(self.send()["state"],"unknown")
        self.web.assert_not_called()
