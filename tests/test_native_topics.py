import ast
import re
import unittest
from types import SimpleNamespace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class NativeTopicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tree = ast.parse((ROOT / "engine/engine.py").read_text(encoding="utf8"))
        funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                 and n.name in {"native_suffix", "topic_readback"}]
        cls.env = {"re": re}
        exec(compile(ast.Module(funcs, type_ignores=[]), "topic", "exec"), cls.env)

    def test_suffix(self):
        parse = self.env["native_suffix"]
        self.assertEqual(parse("第一行\n\n第二行#话题甲##话题乙#", 2), ["话题甲", "话题乙"])
        self.assertEqual(parse("这里讨论#标签#，后面还有字", 2), [])
        for text in ["#话题甲#", "内容#话题甲##话题甲#", "内容#话题甲##话题乙#", "内容# 话题#"]:
            self.assertIsNone(parse(text, 1))

    def test_require_native_readback(self):
        job = dict(key="test", kind="topic", title="测试话题内容", body="正文#话题甲#",
                   section="讨论", nativeTopics=["话题甲"], candidateTid="123")
        env = self.env
        env.update(legacy=SimpleNamespace(public_id=str.isdigit),
                   sdk_account=lambda: {"actor": "me"},
                   read=lambda *a, **kw: dict(title=job["title"], author_id="me", text=job["body"]),
                   reply_media_matches=lambda *a: True)
        def verify(topics):
            def cdp(target, mode):
                self.assertEqual(mode, "topic_section")
                self.assertEqual(target["nativeTopics"], job["nativeTopics"])
                return dict(state="section_verified", tid="123", section="讨论", nativeTopics=topics)
            env["cdp"] = cdp
            return env["topic_readback"]({}, job)["state"]
        self.assertEqual(verify([]), "unknown")
        self.assertEqual(verify(["话题乙"]), "unknown")
        self.assertEqual(verify(["话题甲"]), "verified")
