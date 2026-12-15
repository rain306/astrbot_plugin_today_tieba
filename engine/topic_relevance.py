"""Bind each topic to the post itself, keeping unrelated sources separate."""
import re

TAG = re.compile(r"#([^#\r\n]{1,40})#")
PLAN = (
    "话题是选题的起点。先选一个可核对的细节，想清它如何引出正文的具体问题、反差或笑点。"
    "标题本身也不能暗示未经证实的关联。不把同期上线、同吧置顶、独立福利说成活动安排。"
    "节日或周年可以利用该时间跨度开假设玩笑，不编造亲历。选不到强关联角度就不挂标签。"
)
CHECK = (
    "逐个检查话题。先去掉标题、井号标签、日期前缀和口号，再判断正文的核心问题、反差或结论是否依赖该话题。"
    "替换成其他热点依然成立、只在末句点名、多个活动仅同处一吧，均为 weak。"
    "如果标题或正文将两个独立事项说成主办、发放、联动、奖励或因果关系，必须有本话题的同一条规则原文明确支持。"
    "相同日期、同一份列表、选题理由、用户请求、模型常识、引文里同时出现两个名称，都不能证明关系。"
    "没有依据就判 unsupported，指出需删除的断言。明确的假设、个人观点或与时间跨度直接相关的笑点可判 intrinsic。"
    "不要把普通讨论当作报名。每个话题均需独立成立，不能用强关联的话题替另一个话题背书。"
)
FORMAT = (
    "links 每个话题恰好一项。topic 复制不带井号的话题，excerpt 从正文逐字摘取关键句（不含标签），"
    "relation 填 intrinsic（直接讨论、假设或由话题特性产生的笑点）、documented（需要规则支持的事实关系）、"
    "weak（仅蹭词）或 unsupported（关系无证据）。evidence 仅 documented 时逐字摘取一条该话题规则事实，其余填空字符串。"
    "不通过时选 revise 并指出具体问题。明确违规仍选 skip。"
)


def names(material):
    native = material.get("待关联的原生话题", [])
    extra = [s.strip() for k in ("标题", "正文") for s in TAG.findall(material.get(k, "")) if s.strip()]
    return list(dict.fromkeys([*native, *extra]))


def sources(feed, topics):
    return {t["name"]: [s["evidence"][:260] for s in t.get("stages", []) if s.get("evidence")][:8]
            for t in feed.get("topics", []) if t["name"] in topics}


def records_for(material, topic):
    yield from material.get("逐话题规则原句", {}).get(topic, [])
    pinned = material.get("置顶规则") or {}
    for rule in [pinned, *pinned.get("其他置顶规则", [])]:
        for floor in rule.get("楼主规则", {}).values():
            for line in re.split(r"[。！？\n]", floor or ""):
                if topic in line:
                    yield line


def schema(base, topics):
    fields = dict(topic=dict(type="string", enum=topics), excerpt=dict(type="string"),
                  relation=dict(type="string", enum=["intrinsic","documented","weak","unsupported"]),
                  evidence=dict(type="string"))
    links = dict(type="array", items=dict(type="object", properties=fields,
                 required=list(fields), additionalProperties=False))
    return dict(base, properties=dict(base["properties"], links=links),
                required=[*base["required"], "links"])


CLAIM = re.compile(
    r"(?P<event>\d+\s*周年|周年庆|庆典|纪念日|活动|赛事|大赛)"
    r"(?:期间|之际|这次|还|又|竟然|官方|居然|直接|居然还){0,3}"
    r"(?:有了|推出|上线|发(?:了|个|放|送)|新增|赠送|送出|送了|专属|联动|奖励)"
    r"[^，。？！、\n]{0,12}?(?P<item>头像框|徽章|礼包|挂件|勋章|皮肤|称号|奖品|积分)"
)


def claims(material):
    for key in ("标题", "正文"):
        for line in re.split(r"[。！？\n]", TAG.sub("", material.get(key, ""))):
            for match in CLAIM.finditer(line):
                if not re.search(r"如果|假如|要是|假设|不妨|希望", line[:match.start()]):
                    yield match["event"], match["item"]


def check(verdict, material, topics):
    if verdict["decision"] != "publish":
        return verdict
    links = verdict.get("links") or []
    if not isinstance(links, list) or any(not isinstance(x, dict) or
            x.get("topic") not in topics or not isinstance(x.get("excerpt"), str) or
            not isinstance(x.get("evidence"), str) or x.get("relation") not in
            ("intrinsic", "documented", "weak", "unsupported") for x in links):
        return dict(decision="revise", reason="话题核对信息不完整。")
    if sorted(row["topic"] for row in links) != sorted(topics):
        return dict(decision="revise", reason="逐项核对每个话题，不要遗漏或重复。")
    body = TAG.sub("", material["正文"]).strip()
    for row in links:
        topic = row["topic"]
        excerpt = row["excerpt"].strip()
        fact = row["evidence"].strip()
        if row["relation"] in ("weak","unsupported"):
            return dict(decision="revise", reason=f"「{topic}」关联薄弱或缺乏依据，换用可验证的细节。")
        if len(excerpt) < 3 or excerpt not in body or not re.search(r"\w", excerpt.replace(topic, "")):
            return dict(decision="revise", reason=f"正文缺少与「{topic}」直接相关的具体内容。")
        if row["relation"] == "documented":
            records = records_for(material, topic)
            if len(fact) < 6 or not any(fact in r and not re.search(r"不发放|不赠送|未推出|未上线|不提供|无此奖励", r) for r in records):
                return dict(decision="revise", reason=f"「{topic}」没有原文支持这项事实关系，去掉该断言。")
    for event, item in claims(material):
        if not any(row["relation"] == "documented" and
                   (event in row["topic"] or event in row["evidence"]) and
                   item in row["evidence"] and re.search(r"奖励|领取|获得|赠|送|发放|推出|解锁|上线", row["evidence"])
                   for row in links):
            return dict(decision="revise", reason=f"标题或正文将{item}归于{event}，缺少对应活动规则依据。")
    return verdict
