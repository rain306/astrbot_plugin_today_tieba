"""Forum-local discovery. No subscriptions, posts, browser actions or model calls."""

import asyncio
import re
import time
import unicodedata
from copy import deepcopy

RULE = re.compile(
    r"AGENTS\s*\.\s*MD|吧规|版规|发言规[则范]|发[帖贴]须知|发帖规[则范]|入吧须知|社区公约|管理条例",
    re.I,
)
BUILTINS = {
    "全部",
    "首页",
    "最新",
    "最热",
    "热门",
    "视频",
    "吧主推荐",
    "精华",
    "全部帖子",
    "综合",
    "推荐",
}


def board_name(x):
    return (
        unicodedata.normalize("NFKC", str(x or "")).strip().removesuffix("吧").strip()
    )


def options(raw):
    name = board_name(raw.get("common", {}).get("write_forum"))
    result = {name: (None, raw.get("posting", {}))} if name else {}
    for i, card in enumerate(raw.get("forum_profiles") or []):
        key = board_name(card.get("forum"))
        if not key:
            continue
        if not card.get("profile_enabled", True):
            result.pop(key, None)
        else:
            result[key] = (i, card.get("posting", {}))
    return result


def rule_ids(rows, keyword=""):
    pinned = [
        x
        for x in rows
        if x.get("pinned") and re.fullmatch(r"[1-9]\d{6,18}", str(x.get("tid", "")))
    ]
    if keyword:
        match = [x for x in pinned if keyword.casefold() in x["title"].casefold()]
    else:
        match = [x for x in pinned if RULE.search(x["title"])]
    match.sort(key=lambda x: not re.search(r"AGENTS\s*\.\s*MD", x["title"], re.I))
    return list(dict.fromkeys(str(x["tid"]) for x in match))


async def author_rules(client, board, tid, *, gap=1.2):
    from aiotieba.enums import PostSortType

    author = title = None
    seen = {}
    blocks = {}
    more = True
    for page in range(1, 21):
        response = await client.get_posts(
            int(tid), pn=page, rn=30, sort=PostSortType.ASC, only_thread_author=True
        )
        if response.err:
            raise ValueError("规则帖读取失败")
        forum = response.forum.fname or response.thread.fname
        if board_name(forum).casefold() != board_name(board).casefold() or str(
            response.thread.tid
        ) != str(tid):
            raise ValueError("规则帖所属贴吧不一致")
        info = response.page
        if int(info.current_page) != page or int(info.total_page) < page:
            raise ValueError("规则帖分页信息不完整")
        rows = [r for r in response.objs if str(r.tid) == str(tid)]
        if page == 1:
            head = next((r for r in rows if r.floor == 1 and r.author_id), None)
            if not head:
                raise ValueError("规则帖首楼未核实")
            author = head.author_id
            title = response.thread.title.strip()
        count = len(seen)
        for r in rows:
            if r.author_id != author:
                continue
            text = (r.text or "").strip()
            key = int(r.floor)
            if key in seen and seen[key] != text:
                raise ValueError("读取期间规则帖内容有变化")
            seen[key] = text
            if text:
                blocks[key] = text
            elif getattr(r, "contents", None):
                raise ValueError("规则帖包含无法核实的非文字楼层")
        if count == len(seen):
            raise ValueError("规则帖分页重复或缺失")
        if sum(map(len, blocks.values())) > 64000:
            raise ValueError("规则正文过长，无法完整送审")
        more = bool(info.has_more or page < info.total_page)
        if not more:
            break
        await asyncio.sleep(gap)
    if more or not blocks:
        raise ValueError("未能完整读取规则帖")
    return dict(
        tid=str(tid),
        forum=board,
        title=title,
        url="https://tieba.baidu.com/p/" + str(tid),
        pages=page,
        floors=[dict(floor=k, text=v) for k, v in sorted(blocks.items())],
    )


class Boards:
    def __init__(self, studio):
        self.studio = studio
        self.cache = {}
        self.lock = asyncio.Lock()

    def listing(self):
        raw = self.studio.p.raw_config
        return [
            dict(
                name=name,
                profile=i is not None,
                selected=post.get("topic_sections", []),
                tid=post.get("forum_rule_tid", "")
                if i is not None
                else post.get("default_rule_tid", ""),
                limit=post.get("forum_rule_floor_limit", 0),
                keyword=post.get("forum_rule_title", ""),
            )
            for name, (i, post) in options(raw).items()
        ]

    async def run(self, d):
        from aiotieba import Client

        from .access import fields
        from .studio_api import UserError

        studio = self.studio
        raw = studio.p.raw_config
        name = d.get("board")
        row = next((x for x in self.listing() if x["name"] == name), None)
        if row is None:
            raise UserError("请先在原生配置中添加并启用这个贴吧")
        revision = studio.revision()
        if d.get("revision") != revision:
            raise UserError("配置已变化，请刷新")
        index, _ = options(raw)[name]
        op = d["op"]
        cached = self.cache.get(name)
        if op == "board_save":
            async with studio.lock:
                if (
                    not cached
                    or cached["revision"] != studio.revision()
                    or time.monotonic() - cached["at"] > 900
                ):
                    raise UserError("请刷新当前贴吧后再保存")
                sect = d.get("sections")
                tid = d.get("tid")
                if not isinstance(sect, list) or not all(
                    x in cached["sections"] or x in row["selected"] for x in sect
                ):
                    raise ValueError
                if tid and not any(x["tid"] == tid for x in cached["pins"]):
                    raise ValueError
                changes = dict(topic_sections=list(dict.fromkeys(sect)))
                if index is None:
                    return studio.persist(
                        {
                            "posting": {
                                **raw.get("posting", {}),
                                **changes,
                                "default_rule_tid": tid,
                            }
                        }
                    )
                cards = deepcopy(raw["forum_profiles"])
                limit = d.get("limit", 0)
                keyword = d.get("keyword", "")
                if (
                    not isinstance(keyword, str)
                    or len(keyword) > 80
                    or type(limit) is not int
                    or not 0 <= limit <= 600
                ):
                    raise ValueError
                cards[index].setdefault("posting", {}).update(
                    **changes,
                    forum_rule_tid=tid,
                    forum_rule_floor_limit=limit,
                    forum_rule_title=keyword.strip(),
                )
                return studio.persist({"forum_profiles": cards})
        async with self.lock, asyncio.timeout(40):
            creds = fields(studio.p.config, "tieba", studio.root)
            async with Client(**creds, try_ws=False) as client:
                if op == "board_lookup":
                    result = await client.get_threads(name, rn=30)
                    if (
                        result.err
                        or board_name(result.forum.fname).casefold() != name.casefold()
                    ):
                        raise UserError("未能核对贴吧信息，原设置已保留")
                    sections = list(
                        dict.fromkeys(
                            k.strip()
                            for k, v in result.tab_map.items()
                            if k.strip() and k.strip() not in BUILTINS and int(v) > 0
                        )
                    )
                    pins = [
                        dict(title=x.title.strip()[:200], tid=str(x.tid), pinned=True)
                        for x in result.objs
                        if x.is_top and re.fullmatch(r"[1-9]\d{6,18}", str(x.tid))
                    ]
                    if row["tid"] and all(x["tid"] != row["tid"] for x in pins):
                        pins.append(
                            dict(
                                tid=row["tid"],
                                title="原配置（当前未置顶）",
                                pinned=False,
                            )
                        )
                    ids = rule_ids(pins, row["keyword"])
                    self.cache[name] = dict(
                        at=time.monotonic(),
                        revision=revision,
                        pins=pins,
                        sections=sections,
                    )
                    return dict(**row, pins=pins, sections=sections, auto=ids)
                if op == "board_rule":
                    tid = d.get("tid")
                    if (
                        not cached
                        or cached["revision"] != revision
                        or not any(x["tid"] == tid for x in cached["pins"])
                    ):
                        raise ValueError
                    try:
                        result = await author_rules(client, name, tid)
                    except ValueError as e:
                        raise UserError(
                            "未能核实完整规则，请检查归属、页码及楼主正文"
                        ) from e
                    floors = {x["floor"] for x in result["floors"]}
                    return dict(
                        **result,
                        missing=[
                            i for i in range(1, row["limit"] + 1) if i not in floors
                        ],
                    )
                raise ValueError
