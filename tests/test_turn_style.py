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
