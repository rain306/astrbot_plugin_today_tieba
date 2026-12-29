import json
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"engine"))
import turn_style as t


class TurnTests(unittest.TestCase):
    def test_selection(self):
        offer=[dict(id="abc")]
        self.assertEqual(t.parse('{"reply":"这算工伤吗","choice":1}',offer),("这算工伤吗","abc"))
        self.assertEqual(t.parse('这算工伤吗',offer),("这算工伤吗",False))
        for s in ('{"reply":"test","choice":9}', '{"reply":"x"', 'choice:1', '正文：xxx'):
            self.assertFalse(t.parse(s,offer)[0])

    def test_repetition(self):
        old=["玻璃已经擦过","隔着玻璃看","他擦玻璃"]
        self.assertTrue(t.duplicate("回来又撞玻璃",old,"再找找"))
        self.assertFalse(t.duplicate("玻璃都结冰了",old,"那玻璃呢"))
        self.assertTrue(t.duplicate("门口等着签收",["门口等着签收#(滑稽)"],"换一个"))
        self.assertFalse(t.duplicate("手续齐全了",["门口等着签收"],"换一个"))

    def test_context(self):
        prompt = {"当前要回应的内容": "那再投一票？"}
        guide = t.prepare(prompt, {"turn_prompt": "短句"}, ["甲#(滑稽)", "甲", "乙", "丙", "丁", "戊", "己"], [], True)
        self.assertIn("短句", guide)
        self.assertIn("对照旧句的落点", guide)
        self.assertIn(["甲", "乙", "丙", "丁", "戊"], prompt.values())
        self.assertNotIn("对照旧句的落点", t.prepare({"当前要回应的内容":"甲"}, {}, [], [], False))

    def test_rotation(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "state").mkdir()
            db = sqlite3.connect(root/"state"/"replies.sqlite3")
            db.execute("create table jobs_v2(job,status,kind,created)")
            for i in range(5):
                j = dict(public_persona="p", forum="b", tid="2", body=str(i),
                         voice=dict(offered=[["bili",str(i)],["bili","chosen"]],selected="chosen"))
                db.execute("insert into jobs_v2 values(?,?,?,?)",(json.dumps(j),"verified","followup",i))
            db.commit()
            db.close()
            prev, prior, scores = t.history(root,"p","b","2",20,False)
            self.assertEqual(prev, ["4","3","2","1","0"])
            self.assertEqual(scores, {"4":-.48,"3":-.36,"2":-.24,"1":-.12})
            self.assertEqual(t.history(root,"p","other","2",20,True),([],[],{}))

    def test_signals(self):
        self.assertGreater(t.signal("这算工伤","那工伤可以申请报销了"),0)
        self.assertLess(t.signal("这算工伤","又是这句"),0)
        for s in ["哈哈哈哈","说得对工伤这就对了","不是吧","工伤工伤工伤工伤"]:
            self.assertEqual(t.signal("这算工伤",s),0)

    def test_scope_and_limit(self):
        db=sqlite3.connect(":memory:")
        db.execute("create table jobs_v2(pid,kind,status,job)")
        j=dict(voice=dict(selected="one"),public_persona="p",forum="f",actor="3",tid="4",body="这算工伤")
        db.execute("insert into jobs_v2 values('1','ordinary','verified',?)",(json.dumps(j),))
        item=dict(quote="1",channel="reply",type="comment",tid="4")
        event=dict(reply_to_id="3",text="那工伤可以申请报销了",author_id="8")
        for p in ["other","p","p"]:
            t.react(db,p,"f",item,event,"3")
        t.react(db,"p","f",item,dict(event,author_id="9"),"3")
        self.assertEqual(db.execute("select persona from voice_reactions").fetchall(),[("p",)])
        db.close()
    def test_offer_is_optional(self):
        prompt = {"当前要回应的内容":"看见新公告没"}
        guide = t.prepare(prompt, {}, [], [{"example":"问答","id":"a"}], False)
        self.assertIn("以对方原话为准", guide)
        self.assertIn("未用填0", prompt["输出要求"])
        self.assertEqual(t.parse('{"reply":"刚看完","choice":0}',[{"id":"a"}]),("刚看完",None))
