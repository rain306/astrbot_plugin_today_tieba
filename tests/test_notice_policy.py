import unittest
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"engine"))
import notice_policy as policy
sys.path.pop(0)


class TestIntent(unittest.TestCase):
    def check_rate(self, kind, base, previous, expected, priority=False, **options):
        config = dict(_notice_base=base, _priority_notice=priority, **options)
        ok, trace = policy.assess(config, dict(action="reply", intent=kind),
                                  [{"范围":"同一串"}]*previous + [{"范围":"同帖其他楼"}], lambda: .45)
        self.assertEqual(trace["effective"], expected)
        self.assertEqual(ok, expected > 45)

    def test_floor(self):
        self.check_rate("question", .15, 4, 100)
        self.check_rate("new", .15, 1, 85)
        self.check_rate("play", .60, 3, 75)
        self.check_rate("new", .90, 1, 90)
        self.check_rate("question", .15, 0, 35, notice_question_floor=35)

    def test_quiet_and_priority(self):
        self.check_rate("question", 0, 0, 0)
        self.check_rate("repeat", 1, 0, 0, True)
        self.check_rate("chat", 1, 4, 100, True)
        self.check_rate("chat", .60, 2, 21.6)
        self.check_rate("chat", .60, 2, 60, notice_chat_retention=100)

    def test_veto(self):
        for action in ["skip", "review"]:
            ok, _ = policy.assess({"_notice_base":1},dict(action=action,intent="question"),[],None)
            self.assertFalse(ok)

    def test_schema(self):
        base = dict(properties={},required=[])
        result = policy.schema(base)
        self.assertIn("intent",result["required"])
        self.assertNotIn("intent",base["properties"])
