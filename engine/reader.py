"""Local MCP endpoint for public Tieba reads."""

import asyncio
import importlib
import re
import sys
import types
from pathlib import Path

from aiotieba import Client
from aiotieba.enums import CommentSortType, PostSortType
from inline_faces import fragments

module = types.ModuleType("tieba_reader")
module.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[module.__name__] = module
reader = importlib.import_module(module.__name__ + ".tieba")

IDENTIFIER = re.compile(r"[1-9][0-9]{6,18}")
ACTIVITY = re.compile(
    r"活动|征集|投票|征稿|同人赛|接龙|比赛|投稿|挑战|报名|先到先得|给吧友画|头像框上线"
)
PARAMETERS = {
    "tieba_list": ("board",),
    "tieba_thread": ("board", "tid"),
    "tieba_rule_thread": ("board", "tid"),
    "tieba_floors": ("board", "tid"),
    "tieba_latest_floors": ("board", "tid"),
    "tieba_dialogues": ("board", "tid"),
    "tieba_thread_tree": ("board", "tid"),
    "tieba_sub_replies": ("board", "tid", "pid"),
    "tieba_notice_floor": ("board", "tid", "pid"),
}


def check(response, board, tid):
    if response.err is not None:
        code = getattr(response.err, "code", None)
        raise ValueError(
            f"贴吧 SDK 未返回内容（{code if isinstance(code, int) else type(response.err).__name__}）"
        )
    forum = reader._forum_name(response.forum.fname or response.thread.fname or "")
    if forum.casefold() != board.casefold() or str(response.thread.tid) != tid:
        raise ValueError("forum or thread mismatch")


def post_info(post):
    return {
        "pid": str(post.pid),
        "author_id": str(post.author_id),
        "floor": int(post.floor),
        "text": post.text.strip()[:450],
        "inline_faces": fragments(post),
        "images": reader.sdk_images(post),
        "created": int(post.create_time),
        "name": str(
            getattr(post.user, "show_name", "") or getattr(post.user, "nick_name", "")
        )[:120],
    }


def comments_info(posts, tid, pid):
    return [
        {**post_info(row), "reply_to_id": str(row.reply_to_id)}
        for row in posts
        if str(row.tid) == tid and str(row.ppid) == pid
    ]


async def list_forum_sdk(client, board):
    result = await client.get_threads(board, rn=30)
    if result.err is not None:
        code = getattr(result.err, "code", None)
        raise ValueError(
            f"贴吧 SDK 未返回列表（{code if isinstance(code, int) else type(result.err).__name__}）"
        )
    if reader._forum_name(result.forum.fname or "").casefold() != board.casefold():
        raise ValueError("forum identity could not be verified")
    return [
        {
            "tid": str(row.tid),
            "pinned": bool(row.is_top),
            "title": row.title.strip()[:180],
            "activity": bool(ACTIVITY.search(row.title)),
            "reply_count": int(row.reply_num),
            "images": reader.sdk_images(row),
        }
        for row in result.objs
        if IDENTIFIER.fullmatch(str(row.tid))
    ]


async def thread_sdk(client, board, tid):
    result = await client.get_posts(int(tid), pn=1, rn=12, sort=PostSortType.ASC)
    check(result, board, tid)
    title = result.thread.title.strip() or "无标题"
    head = next(
        (row for row in result.objs if row.floor == 1 and str(row.tid) == tid), None
    )
    content = head.text.strip() if head else ""
    if not content:
        fallback = result.thread.text.strip()
        content = fallback if fallback != title else ""
    images = reader.sdk_images(head) or reader.sdk_images(result.thread)
    if not content and not images:
        raise ValueError("贴吧 SDK 未返回主帖正文")
    return {
        "tid": tid,
        "title": title,
        "forum": board,
        "text": content[:4200],
        "images": images,
        "inline_faces": fragments(head),
        "author_id": str(head.author_id) if head else None,
        "url": "https://tieba.baidu.com/p/" + tid,
    }


async def rule_thread_sdk(client, board, tid):
    rules = importlib.import_module(module.__name__ + ".board_info")
    return await rules.author_rules(client, board, tid)


async def invoke(method, args, bduss=""):
    if method not in PARAMETERS or tuple(sorted(args)) != tuple(
        sorted(PARAMETERS[method])
    ):
        raise ValueError("unknown read operation or invalid arguments")
    board = reader._forum_name(args["board"])
    if not board or len(board) > 30:
        raise ValueError("invalid forum name")
    tid = args.get("tid")
    if method != "tieba_list" and (
        not isinstance(tid, str) or not IDENTIFIER.fullmatch(tid)
    ):
        raise ValueError("invalid thread")
    if method == "tieba_thread" and not bduss:
        item = await reader.read_thread("https://tieba.baidu.com/p/" + tid, [board])
        return {
            "tid": str(item.thread_id),
            "title": item.title,
            "forum": item.forum,
            "text": item.text[:2200],
            "url": item.url,
            "images": item.images,
        }
    async with (
        asyncio.timeout(35 if method == "tieba_rule_thread" else 20),
        Client(BDUSS=bduss, try_ws=False) as client,
    ):
        if method == "tieba_list":
            return await list_forum_sdk(client, board)
        if method == "tieba_thread":
            return await thread_sdk(client, board, tid)
        if method == "tieba_rule_thread":
            if not bduss:
                raise ValueError("核对规则帖需要贴吧 SDK 登录态")
            return await rule_thread_sdk(client, board, tid)
        if method in {"tieba_floors", "tieba_latest_floors"}:
            result = await client.get_posts(
                int(tid), pn=1, rn=12, sort=PostSortType.ASC
            )
            check(result, board, tid)
            if method == "tieba_latest_floors":
                page = max(1, result.page.total_page)
                if page > 1:
                    result = await client.get_posts(
                        int(tid), pn=page, rn=12, sort=PostSortType.ASC
                    )
                    check(result, board, tid)
                return [
                    post_info(row)
                    for row in sorted(result.objs, key=lambda r: r.floor, reverse=True)
                    if row.floor > 1 and str(row.tid) == tid
                ]
            return [
                post_info(row)
                for row in result.objs
                if row.floor > 1 and str(row.tid) == tid
            ]
        if method in {"tieba_dialogues", "tieba_thread_tree"}:
            minimum = 2 if method == "tieba_dialogues" else 0
            result = await client.get_posts(
                int(tid),
                pn=1,
                rn=24,
                with_comments=True,
                comment_rn=8,
                comment_sort_by_agree=False,
            )
            check(result, board, tid)
            return [
                {
                    "parent": post_info(row),
                    "rows": comments_info(row.comments, tid, str(row.pid)),
                }
                for row in result.objs
                if row.floor > 1
                and str(row.tid) == tid
                and len(row.comments) >= minimum
            ]
        pid = args["pid"]
        if not IDENTIFIER.fullmatch(pid):
            raise ValueError("invalid parent")
        result = await client.get_comments(
            int(tid), int(pid), pn=1, sort=CommentSortType.DESC
        )
        if method == "tieba_notice_floor" and result.err is not None:
            message = str(result.err)
            if re.search(r"验证码|安全验证|人机验证", message):
                raise ValueError("notice_verification")
            if re.search(r"(?:帖子|回复|评论|楼层|贴子).{0,6}(?:已被删除|已删除|被删除)", message):
                raise ValueError("notice_deleted")
            if re.search(r"超时|timed? ?out", message, re.I):
                raise TimeoutError("notice_timeout")
        check(result, board, tid)
        if method == "tieba_notice_floor":
            # The notification can quote another comment instead of a floor.
            pid = str(result.post.pid)
            if not IDENTIFIER.fullmatch(pid) or str(result.post.tid) != tid:
                raise ValueError("parent mismatch")
        if str(result.post.pid) != pid:
            raise ValueError("parent mismatch")
        return {
            "parent": post_info(result.post),
            "rows": comments_info(result.objs, tid, pid),
        }
