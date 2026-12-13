import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import inline_faces as faces


class TestInlineFaces(unittest.TestCase):
    def test_web_and_sdk_match(self):
        for name in faces.FACES:
            for kind in ("ordinary", "followup"):
                body = "测试正文#(" + name + ")"
                draft, picture = faces.decode(body + "【配图】", {}, kind == "followup")
                self.assertTrue(picture)
                web = faces.for_web(dict(kind=kind, body=draft))
                self.assertEqual(web["body"], "测试正文")
                row = dict(text=web["body"], inline_faces=web["inlineFaces"])
                self.assertTrue(faces.matches(body, row))
                self.assertFalse(faces.matches(body, dict(text=body)))
                row["inline_faces"][0]["id"] = "wrong"
                self.assertFalse(faces.matches(body, row))

    def test_independent_switches(self):
        raw = "测试正文😂#(滑稽)【配图】"
        self.assertEqual(
            faces.decode(raw, dict(inline_nested=False), True), ("测试正文", True)
        )
        self.assertEqual(
            faces.decode(raw, dict(inline_unicode=False), False),
            ("测试正文#(滑稽)", True),
        )
        self.assertFalse(faces.decode(raw, dict(inline_mix=False), True)[1])
        self.assertEqual(
            faces.decode("测试正文[#image_emoticon25]", {}, False)[0], "测试正文"
        )

    def test_water(self):
        water = dict(kind="water", body="3")
        self.assertEqual(faces.for_web(water), water)
        self.assertTrue(faces.matches("3", dict(text="3")))
        self.assertFalse(
            faces.matches("3", dict(text="3", inline_faces=[dict(name="喷")]))
        )
