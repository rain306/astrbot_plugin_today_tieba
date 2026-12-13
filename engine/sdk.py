"""Use the AstrBot container's SDK for the approved Tieba account."""

import asyncio
import re

from aiotieba import Client
from aiotieba.enums import CommentSortType, ReqUInfo

FORUM = ""


def error_info(error):
    code = getattr(error, "code", None)
    return {
        "error": type(error).__name__,
        "code": code if isinstance(code, int) else None,
    }


def feed_rows(result, channel, forum):
    if result.err is not None:
        return {"ok": False, **error_info(result.err), "events": []}
    events = [
        {
            "tid": str(row.thread.tid),
            "pid": str(row.pid),
            "quote": str(row.post.pid),
            "owner": str(row.post.user.user_id),
            "author": str(row.author_id),
            "created": row.create_time,
            "type": row.content_type.name.lower(),
            "channel": channel,
        }
        for row in result.objs
        if row.fname.strip().removesuffix("吧") == forum
    ]
    return {"ok": True, "events": events, "has_more": result.has_more}


async def following(client, forum):
    boards = await client.get_self_follow_forums()
    if boards.err is not None:
        return None
    return any(board.fname.strip().removesuffix("吧") == forum for board in boards.objs)


def like_id(value):
    return bool(re.fullmatch(r"[1-9][0-9]{6,19}", str(value)))


async def like_target(client, target, forum):
    tid = target["tid"]
    pid = target.get("pid")
    parent = target.get("parent")
    if (
        not like_id(tid)
        or (pid and not like_id(pid))
        or (parent and (not pid or not like_id(parent) or pid == parent))
    ):
        return {"ok": False, "state": "invalid_target"}
    if pid:
        result = await client.get_comments(
            int(tid), int(parent or pid), pn=1, sort=CommentSortType.DESC
        )
    else:
        result = await client.get_posts(int(tid), pn=1, rn=2)
    if result.err is not None:
        return {"ok": False, "state": "target_unavailable", **error_info(result.err)}
    if (
        result.forum.fname.removesuffix("吧").strip() != forum
        or str(result.thread.tid) != tid
    ):
        return {"ok": False, "state": "target_outside_forum"}
    if parent:
        row = next(
            (
                row
                for row in result.objs
                if str(row.pid) == pid
                and str(row.ppid) == parent
                and str(row.tid) == tid
            ),
            None,
        )
    elif pid:
        row = result.post if str(result.post.pid) == pid else None
    else:
        row = result.thread
    if not row or not like_id(row.author_id):
        return {"ok": False, "state": "target_unavailable"}
    user = row.user
    return {
        "ok": True,
        "tid": tid,
        "pid": pid,
        "parent": parent,
        "author": str(row.author_id),
        "recipient": str(
            getattr(user, "show_name", "")
            or getattr(user, "nick_name", "")
            or row.author_id
        ),
        "title": result.thread.title,
        "text": row.text.strip()[:240],
        "agree_count": row.agree,
    }


async def run(request):
    gap = request.get("gap_ms", 1200) / 1000
    forum = request.get("forum", FORUM)
    if (
        not isinstance(forum, str)
        or not forum.strip()
        or len(forum) > 100
        or re.search(r"[\x00-\x1f]", forum)
    ):
        return {"ok": False, "state": "invalid_forum"}
    async with (
        asyncio.timeout(45),
        Client(BDUSS=request["bduss"], try_ws=False) as client,
    ):
        user = await client.get_self_info(ReqUInfo.BASIC)
        if not user.user_id or str(user.user_id) != request["actor"]:
            return {"ok": False, "state": "account_mismatch"}
        operation = request["operation"]
        if operation == "like_target":
            target = await like_target(client, request["target"], forum)
            if target.get("ok") and target["author"] == request["actor"]:
                return {"ok": False, "state": "own_target"}
            return target
        if operation == "notifications":
            page = request.get("page", 1)
            feed = {}
            for name, channel, fetch in (
                ("replies", "reply", client.get_replys),
                ("mentions", "mention", client.get_ats),
            ):
                if request.get(name, True):
                    await asyncio.sleep(gap)
                    feed[name] = feed_rows(await fetch(page), channel, forum)
                else:
                    feed[name] = {"ok": True, "events": [], "disabled": True}
            return {"ok": True, **feed}
        if operation in {"follow_status", "sign_status"}:
            boards = await client.get_self_follow_forums()
            if boards.err is not None:
                return {
                    "ok": False,
                    "state": "follow_list_unavailable",
                    **error_info(boards.err),
                }
            followed = next(
                (
                    row
                    for row in boards.objs
                    if row.fname.strip().removesuffix("吧") == forum
                ),
                None,
            )
            return {
                "ok": True,
                "following": followed is not None,
                "signed": bool(followed and followed.is_signed),
            }
        if operation == "sign":
            if await following(client, forum) is not True:
                return {"ok": False, "state": "not_following_or_unavailable"}
            action = await client.sign_forum(forum)
            if action.err is not None:
                return {
                    "ok": False,
                    "state": "sign_unverified",
                    **error_info(action.err),
                }
            return {"ok": True, "state": "signed"}
        return {"ok": False, "state": "unknown_operation"}
