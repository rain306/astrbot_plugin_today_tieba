"""Explicit forum subscriptions and daily attendance. Never enters a post."""

import asyncio
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path


def names(items):
    out = {}
    for x in items:
        if not isinstance(x, str):
            raise ValueError("forum")
        key = x.strip().removesuffix("吧").strip()
        if not key or len(key) > 40 or re.search(r"[/\\?#:\x00-\x1f]", key):
            raise ValueError("forum")
        out[key] = None
    if len(out) > 40:
        raise ValueError("limit")
    return list(out)


def save(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(
        "w", dir=path.parent, delete=False, encoding="utf8"
    ) as f:
        json.dump(value, f, ensure_ascii=False)
    os.replace(f.name, path)


async def current(c):
    x = await c.get_self_follow_forums()
    if x.err or len(x.objs) >= 200:
        raise ValueError("incomplete list")
    return {r.fname: (int(r.fid), bool(r.is_signed)) for r in x.objs}


async def apply(c, expected, root, follow, sign, *, gap=2, verify_ids=None):
    from aiotieba.enums import ReqUInfo

    me = await c.get_self_info(ReqUInfo.BASIC)
    if not me.user_id or (expected and str(me.user_id) != str(expected)):
        raise ValueError("account mismatch")
    scope = hashlib.sha256(str(me.user_id).encode()).hexdigest()[:20]
    path = Path(root) / ("membership-" + scope + ".json")
    state = json.loads(path.read_text("utf8")) if path.is_file() else {}
    day = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    if state.get("day") != day:
        state = dict(day=day, follows=state.get("follows", {}), signs={})
    gap = max(1.5, min(6, float(gap)))
    follow, sign = names(follow), names(sign)
    have = await current(c)
    results = {}
    for action, targets, ledger in [
        ("follow", follow, state["follows"]),
        ("sign", sign, state["signs"]),
    ]:
        for n in targets:
            key = action + "/" + n
            if n in have and (action == "follow" or have[n][1]):
                results[key] = "already"
                ledger[n] = "verified"
                continue
            if action == "sign" and n not in have:
                results[key] = "not_followed"
                continue
            if n in ledger:
                results[key] = "held"
                continue
            await asyncio.sleep(gap)
            if action == "follow":
                info = await c.get_forum(n)
                if (
                    info.err
                    or info.fname != n
                    or not info.fid
                    or (verify_ids and int(info.fid) != verify_ids.get(n))
                ):
                    results[key] = "forum_unverified"
                    continue
                fid = int(info.fid)
                await asyncio.sleep(gap)
            else:
                fid = have[n][0]
            ledger[n] = "pending"
            save(path, state)
            try:
                r = await (
                    c.follow_forum(fid) if action == "follow" else c.sign_forum(n)
                )
                code = getattr(r.err, "code", None)
                await asyncio.sleep(gap)
                have = await current(c)
                if (
                    n in have
                    and have[n][0] == fid
                    and (action == "follow" or have[n][1])
                ):
                    ledger[n] = results[key] = "verified"
                else:
                    ledger[n] = results[key] = "unverified" + (
                        ":" + str(code) if isinstance(code, int) else ""
                    )
                    save(path, state)
                    if code in (5, 40, 403, 429, 340001) or not r.err:
                        return results
            except Exception as e:
                ledger[n] = results[key] = "unknown:" + type(e).__name__
                save(path, state)
                return results
            save(path, state)
    save(path, state)
    return results


async def native_loop(plugin):
    from aiotieba import Client
    from astrbot.api import logger

    from .access import fields

    cfg = plugin.config
    done = set()
    while True:
        try:
            now = datetime.now(timezone(timedelta(hours=8)))
            day = now.date().isoformat()
            if cfg.get("enabled") and cfg.get("tieba_credential"):
                follow = (
                    cfg.get("follow_forums", [])
                    if cfg.get("follow_enabled") and "follow" not in done
                    else []
                )
                sign = []
                if (
                    cfg.get("sign_enabled")
                    and now.strftime("%H:%M") == cfg.get("sign_time")
                    and day not in done
                ):
                    sign = list(cfg.get("sign_only_forums") or [])
                    if cfg.get("write_forum"):
                        sign.append(cfg["write_forum"])
                    if cfg.get("sign_follow_list"):
                        sign.extend(cfg.get("follow_forums", []))
                    if cfg.get("sign_follow_missing"):
                        follow = names([*follow, *sign])
                if follow or sign:
                    if follow:
                        done.add("follow")
                    if sign:
                        done.add(day)
                    creds = fields(cfg, "tieba", plugin.runtime)
                    async with Client(**creds, try_ws=False) as c:
                        result = await apply(
                            c,
                            cfg.get("tieba_expected_uid"),
                            plugin.runtime,
                            follow,
                            sign,
                        )
                        logger.info("贴吧关注与签到 %s", result)
        except Exception as exc:
            logger.warning("贴吧关注与签到暂停 (%s)", type(exc).__name__)
        await asyncio.sleep(25)
