import runpy
import unittest
from pathlib import Path

policy = runpy.run_path(str(Path(__file__).resolve().parents[1] / "engine/topic_relevance.py"))


class TopicReview(unittest.TestCase):
    def setUp(self):
        self.data = {"标题": "十年后回帖", "正文": "十年后我回一句来了。#十周年#"}
        self.row = dict(topic="十周年", relation="intrinsic", excerpt="十年后我回一句来了", evidence="")

    def result(self, *rows):
        return policy["check"](dict(decision="publish", links=list(rows)), self.data,
                               policy["names"](self.data))["decision"]

    def test_real_link(self):
        self.assertEqual(self.result(self.row), "publish")
        for excerpt in ("#十周年#", "十年后回帖", "杜撰的内容"):
            self.assertEqual(self.result(dict(self.row, excerpt=excerpt)), "revise")

    def test_multiple(self):
        self.data["待关联的原生话题"] = ["十周年", "公益"]
        self.assertEqual(self.result(self.row), "revise")
        self.assertEqual(self.result(self.row, self.row), "revise")
        self.assertEqual(self.result(self.row, dict(self.row, topic="公益", relation="weak")), "revise")

    def test_documents(self):
        fact = "十周年活动发放头像框"
        row = dict(self.row, relation="documented", evidence=fact)
        self.data["逐话题规则原句"] = {"别的活动": [fact]}
        self.assertEqual(self.result(row), "revise")
        self.data["置顶规则"] = {"楼主规则": {2: fact}}
        self.assertEqual(self.result(row), "publish")

    def test_title_attribution(self):
        self.data["标题"] = "10周年有了新头像框"
        self.assertEqual(self.result(self.row), "revise")
        self.data["标题"] = "如果10周年有了新头像框"
        self.assertEqual(self.result(self.row), "publish")

    def test_missing(self):
        for rows in ([], [None], [{}], [dict(self.row, relation="unsupported")]):
            self.assertEqual(self.result(*rows), "revise")
