"""Exercise the real notification mailbox without starting AstrBot or its worker."""

import asyncio
import importlib.util
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


def load_mailbox():
    api = MagicMock()
    api.star.Star = object
    api.event.filter.event_message_type.return_value = lambda fn: fn
    api.event.filter.llm_tool.return_value = lambda fn: fn
    modules = {
        "astrbot": MagicMock(api=api),
        "astrbot.api": api,
        "astrbot.api.event": api.event,
        "astrbot.api.star": api.star,
        "astrbot.api.message_components": api.message_components,
    }
    path = Path(__file__).resolve().parents[1] / "main.py"
    spec = importlib.util.spec_from_file_location("mailbox_test_plugin", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module._TopicMailbox


class TestMailbox(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.mailbox = load_mailbox()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.result = self.root / "results" / "example.json"
        self.result.parent.mkdir()
        self.box = self.mailbox(self.root)
        self.receipt = dict(action="publish_topic", notify_umo="test", note="queued")
        self.save()

    def save(self, **updates):
        self.receipt.update(updates)
        self.result.write_text(json.dumps(self.receipt), encoding="utf8")

    async def test_idle_reuses_receipts_but_missing_marker_allows_retry(self):
        (job,) = self.box.scan()
        self.assertTrue(await self.box.claim(*job[:3]))
        self.assertEqual(self.box.scan(), [])
        with patch.object(Path, "read_text", side_effect=AssertionError("reread")):
            for _ in range(3):
                self.box.recheck = 0
                self.assertEqual(self.box.scan(), [])
        job[2].unlink()
        self.assertEqual(self.box.scan(), [job])

    async def test_edited_receipt_invalidates_claim_and_advances_status(self):
        (old,) = self.box.scan()
        self.save(url="https://example.invalid/post", title="example")
        self.assertFalse(await self.box.claim(*old[:3]))
        (published,) = self.box.scan()
        self.assertEqual(published[2].name, "example-published.json")
        self.assertTrue(await self.box.claim(*published[:3]))
        self.assertEqual(self.box.scan(), [])
        self.save(state="verified")
        self.box.recheck = 0
        (verified,) = self.box.scan()
        self.assertEqual(verified[2].name, "example-verified.json")
        self.assertTrue(await self.box.claim(*verified[:3]))
        self.assertEqual(self.mailbox(self.root).scan(), [])

    def test_malformed_receipt_does_not_block_later_replacement(self):
        self.result.write_text("{", encoding="utf8")
        self.assertEqual(self.box.scan(), [])
        replacement = self.result.with_suffix(".tmp")
        replacement.write_text(json.dumps(self.receipt), encoding="utf8")
        replacement.replace(self.result)
        self.box.recheck = 0
        (job,) = self.box.scan()
        self.assertEqual(job[3], self.receipt)

    async def test_only_one_consumer_can_claim(self):
        (job,) = self.box.scan()
        claims = await asyncio.gather(*(self.box.claim(*job[:3]) for _ in range(4)))
        self.assertEqual(sum(claims), 1)

    async def test_cancel_before_delivery_releases_only_own_marker(self):
        (job,) = self.box.scan()
        loop = asyncio.get_running_loop()
        reserved = asyncio.Event()
        finish = threading.Event()
        reserve = self.box.reserve

        def delayed(*args):
            claimed = reserve(*args)
            loop.call_soon_threadsafe(reserved.set)
            finish.wait(timeout=5)
            return claimed

        for already_claimed in (False, True):
            if already_claimed:
                self.assertTrue(await self.box.claim(*job[:3]))
            reserved.clear()
            finish.clear()
            with patch.object(self.box, "reserve", delayed):
                task = asyncio.create_task(self.box.claim(*job[:3]))
                try:
                    await asyncio.wait_for(reserved.wait(), timeout=3)
                    task.cancel()
                finally:
                    finish.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertEqual(job[2].exists(), already_claimed)
