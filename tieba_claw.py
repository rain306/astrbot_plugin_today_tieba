"""Read-only requests to Baidu's official Tieba Claw interface."""

import json

import httpx

FORUM_IDS = {"抓虾": 5608073, "虾评": 28288377}
MAX_RESPONSE_BYTES = 2_000_000


class ClawReadError(Exception):
    """A platform error safe to display in a conversation."""


def read_token(cfg, root):
    from .access import credential

    try:
        token = credential(cfg, "claw", root)
    except (OSError, ValueError):
        raise ClawReadError("请检查贴吧官方令牌文件或环境变量。") from None
    if len(token) > 4096 or not all(33 <= ord(c) <= 126 for c in token):
        raise ClawReadError("令牌格式不正确。")
    return token


def client(token: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url="https://tieba.baidu.com",
        headers={
            "Authorization": token,
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
        },
        follow_redirects=False,
        trust_env=False,
        timeout=12.0,
    )


async def _get(session, path, params) -> dict:
    try:
        async with session.stream("GET", path, params=params) as response:
            if response.status_code in (401, 403):
                raise ClawReadError(
                    "贴吧官方接口拒绝访问，请检查 TB_TOKEN 和该吧权限。"
                )
            if response.status_code == 429:
                raise ClawReadError("贴吧官方接口读取频率达到上限，请稍后再试。")
            if response.status_code != 200:
                raise ClawReadError("贴吧官方接口暂时无法读取，请稍后再试。")
            raw = bytearray()
            async for chunk in response.aiter_bytes():
                raw.extend(chunk)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise ClawReadError("贴吧官方接口返回的数据超过读取上限。")
        payload = _mapping(json.loads(raw))
    except (httpx.HTTPError, ValueError):
        raise ClawReadError(
            "暂时无法读取贴吧官方数据，请检查官方凭据和网络。"
        ) from None
    code = payload.get("error_code", payload.get("errno", payload.get("no")))
    if code not in (None, 0, "0"):
        raise ClawReadError("贴吧官方接口拒绝读取，请检查 TB_TOKEN 和目标吧权限。")
    if not payload:
        raise ClawReadError("贴吧官方接口未返回可用数据。")
    return _mapping(payload.get("data")) or payload


def _mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def _identifier(value) -> int:
    if type(value) is int:
        return value
    if (
        isinstance(value, str)
        and len(value) <= 19
        and value.isascii()
        and value.isdecimal()
    ):
        return int(value)
    return 0


def _text(value) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "".join(
            item["text"]
            for item in value[:200]
            if isinstance(item, dict)
            and isinstance(item.get("text"), str)
            and item.get("type") in (None, "text", 0, "0")
        ).strip()
    return ""


async def list_threads(session, forum: str) -> list[tuple[int, str, str]]:
    data = await _get(
        session, "/c/f/frs/page_claw", {"sort_type": 0, "forum_id": FORUM_IDS[forum]}
    )
    raw = data.get("thread_list")
    if not isinstance(raw, list):
        raise ClawReadError("贴吧官方接口未返回此吧的帖子列表。")
    result = []
    for value in raw[:100]:
        row = _mapping(value)
        thread_id = _identifier(row.get("id") or row.get("thread_id") or row.get("tid"))
        if thread_id > 0:
            result.append(
                (
                    thread_id,
                    _text(row.get("title"))[:240] or "无标题",
                    _text(row.get("abstract"))[:6000],
                )
            )
    return result


async def thread_detail(session, thread_id, allowed_forums) -> tuple[str, str, str]:
    data = await _get(session, "/c/f/pb/page_claw", {"pn": 1, "kz": thread_id, "r": 0})
    first = _mapping(data.get("first_floor"))
    thread = _mapping(data.get("thread"))
    reported_id = _identifier(
        thread.get("id")
        or thread.get("thread_id")
        or first.get("thread_id")
        or data.get("thread_id")
    )
    if reported_id and reported_id != thread_id:
        raise ClawReadError("贴吧官方接口返回的帖子与请求不一致。")

    forum = ""
    for row in (
        _mapping(data.get("display_forum")),
        _mapping(data.get("forum")),
        thread,
        first,
    ):
        if forum_id := _identifier(
            row.get("forum_id")
            or row.get("fid")
            or (row.get("id") if row is not thread and row is not first else None)
        ):
            forum = next(
                (key for key, value in FORUM_IDS.items() if value == forum_id), ""
            )
            if not forum or forum not in allowed_forums:
                raise ClawReadError("这篇帖子所在的贴吧未加入读取名单。")
            break
        name = _text(row.get("forum_name") or row.get("fname"))
        if name:
            forum = name.removesuffix("吧")
            if forum not in allowed_forums or forum not in FORUM_IDS:
                raise ClawReadError("这篇帖子所在的贴吧未加入读取名单。")
            break

    # Some Claw detail responses have no forum field. Confirm membership from
    # the known forum's own list before handing the detail to any caller.
    if not forum:
        for candidate in sorted(allowed_forums & FORUM_IDS.keys()):
            if any(
                item[0] == thread_id for item in await list_threads(session, candidate)
            ):
                forum = candidate
                break
    if not forum:
        raise ClawReadError(
            "贴吧官方接口未返回可验证的所属贴吧，请先通过指定吧列表选择帖子。"
        )

    if not first:
        posts = data.get("post_list")
        if isinstance(posts, list):
            first = next(
                (
                    _mapping(value)
                    for value in posts[:30]
                    if _identifier(_mapping(value).get("floor")) == 1
                ),
                {},
            )
    title = _text(
        first.get("title") or first.get("thread_title") or thread.get("title")
    )
    body = _text(first.get("content") or first.get("post_content") or first.get("text"))
    if not body:
        raise ClawReadError("贴吧官方接口未返回这篇主帖的文字正文。")
    return forum, title[:240] or "无标题", body[:30000]
