"""Resolve notification frequency after the existing decision call."""
LABELS = {"question": "具体追问", "new": "新增信息", "play": "新笑点",
          "chat": "普通闲聊", "repeat": "重复或收尾"}
DEFAULT = (
    "结合当前来信、主帖和同一串的已发回复，判断这次是否值得继续。"
    "intent 填 question 表示可具体回答的追问，new 表示新事实或纠错，play 表示能接出新笑点，"
    "chat 表示普通闲聊，repeat 表示纯附和、礼貌收尾、无新意的反复套话。"
    "反问或带问号不必然是提问。具体新问题优先，不能仅因来回轮数多而忽略。"
    "对方已经讲完的梗，没有新角度就选 skip。不要照搬来信的文风。"
)


def schema(base):
    field = {"type":"string", "enum":list(LABELS)}
    return {**base, "properties":{**base["properties"], "intent":field},
            "required":[*base["required"],"intent"]}


def assess(cfg, decision, history, draw):
    intent = decision.get("intent", "chat")
    prior = sum(r["范围"] == "同一串" for r in history)
    base = cfg["_notice_base"]
    effective = base
    if base and intent in ("question","new","play"):
        floor = cfg.get("notice_" + intent + "_floor", {"question":100,"new":85,"play":75}[intent])
        effective = max(base, min(100,max(0,int(floor))) / 100)
    if intent == "chat" and prior and not cfg.get("_priority_notice"):
        factor = max(0,min(100,int(cfg.get("notice_chat_retention",60)))) / 100
        effective *= factor ** prior
    if intent == "repeat" or decision.get("action") != "reply":
        effective = 0
    ok = effective >= 1 or (effective > 0 and draw() < effective)
    return ok, {"intent":LABELS.get(intent,"普通闲聊"),"base":round(base*100),
                "effective":round(effective*100,2),"previous":prior}
