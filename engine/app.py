"""Tieba App reply transport. Wire layout reference: dsh-tieba-dive/lib/tieba.js (MIT)."""

import asyncio
import hashlib
import hmac
import html
import json
import re
import select
import sys
import time
import unicodedata
from contextlib import nullcontext
from importlib.metadata import version
from urllib.parse import unquote

if __name__ == "__main__":
    # Keep the standalone worker's reply stream separate from SDK diagnostics.
    import os

    _reply_stream = sys.stdout
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")

import httpx
from aiotieba import Client
from aiotieba.enums import CommentSortType, ReqUInfo

BOARD = ""
ENDPOINT = "https://tiebac.baidu.com/c/c/post/add?cmd=309731&format=protobuf"
PUBLIC_ID = re.compile(r"[1-9][0-9]{6,19}")
BLOCK_MARKERS = (
    ("captcha", re.compile(r"安全验证|验证码|\bcaptcha\b", re.I)),
    ("rate_limited", re.compile(r"频繁|频率|too many requests", re.I)),
    ("auth_required", re.compile(r"未登录|登录失效|not logged in", re.I)),
    ("permission_denied", re.compile(r"封禁|无权限|access denied", re.I)),
    ("risk_control", re.compile(r"风控|risk control", re.I)),
)
VERIFY_HINT = re.compile(r"\bverify\b|\bverification\b", re.I)


def wire_int(value):
    encoded = bytearray()
    while value >= 128:
        encoded.append((value & 127) | 128)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def wire_blob(field, value):
    raw = value.encode() if isinstance(value, str) else value
    return wire_int(field << 3 | 2) + wire_int(len(raw)) + raw


def add_message(job, user_name, fid, tbs, bduss, target=None, confirmation=None):
    common = (
        b"\x08\x02"
        + wire_blob(2, "22.12.1.0")
        + wire_blob(10, bduss)
        + wire_blob(11, tbs)
    )
    text = job["body"]
    data = {
        4: tbs,
        6: "1",
        16: "12",
        18: "1",
        26: fid,
        30: job.get("forum", BOARD),
        45: job["tid"],
        48: "0",
    }
    if job.get("parent"):
        pid = job["parent"]
        data.update(
            {20: str(target.author_id), 46: pid, 49: pid, 50: job.get("child") or "0"}
        )
        if job.get("child"):
            alias = display_name(target.user)
            portrait = str(target.user.portrait or "")
            alias = re.sub(r"[(),\r\n]", "", alias).strip()
            if not alias or not re.fullmatch(r"[A-Za-z0-9_~.:-]{6,160}", portrait):
                raise ValueError("invalid_quote_identity")
            text = f"回复 #(reply, {portrait}, {alias}) :{text}"
    else:
        data[55] = "13"
    if confirmation is not None:
        # Only the current user's successful interaction, for this submission.
        answer = confirmation["result"]
        challenge = confirmation["challenge"]
        if (
            not isinstance(answer, dict)
            or answer.get("pass") not in (True, "true", "1")
            or not challenge
            or len(challenge) > 2048
        ):
            raise ValueError("invalid_confirmation")
        data.update(
            {
                13: json.dumps(
                    answer, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                ),
                14: challenge,
                15: "6",
            }
        )
    data[19] = text
    if user_name:
        data[58] = user_name
    return wire_blob(
        1,
        wire_blob(1, common)
        + b"".join(wire_blob(k, str(v)) for k, v in sorted(data.items())),
    )


def value_at(data, i):
    number = 0
    for shift in range(0, 70, 7):
        octet = data[i]
        i += 1
        number |= (octet & 127) << shift
        if octet < 128:
            return number, i
    raise ValueError("invalid_varint")


def fields(data):
    i = 0
    while i < len(data):
        tag, i = value_at(data, i)
        field, wire = divmod(tag, 8)
        if not field:
            raise ValueError("invalid_tag")
        if wire == 0:
            value, i = value_at(data, i)
        elif wire == 2:
            size, i = value_at(data, i)
            if i + size > len(data):
                raise ValueError("incomplete_field")
            value = data[i : i + size]
            i += size
        elif wire in (1, 5):
            i += 8 if wire == 1 else 4
            if i > len(data):
                raise ValueError("incomplete_field")
            continue
        else:
            raise ValueError("unsupported_wire_type")
        yield field, value


def display_name(user):
    return str(
        getattr(user, "show_name", "")
        or getattr(user, "nick_name", "")
        or getattr(user, "nick_name_new", "")
        or getattr(user, "nick_name_old", "")
        or ""
    )


def block_reason(text):
    for reason, marker in BLOCK_MARKERS:
        if marker.search(text):
            return reason
    return ""


ERROR_VALUE = re.compile(
    r"(?i)(?:(?<![a-z0-9_])(?:bduss|stoken|tbs|cookie|authorization|bearer|api[_-]?key|"
    r"[a-z0-9_-]*token|ticket|password|session[_-]?id|"
    r"(?:captcha|vcode|verify|challenge|trace|request|device|client|user)[_-]?(?:id|code)"
    r"|uid|imei|imsi|qq|phone|email)(?![a-z0-9_])|账号|用户名|昵称|手机号|请求编号|设备编号)"
    r"""["']?\s*[:=：]\s*(?:"[^"]*"|'[^']*'|[^\s，。；！？,;<>{}\[\]"']+)"""
)
ERROR_ADDRESS = re.compile(
    r"""(?i)(?:(?:[a-z][a-z0-9+.-]*:)?//|www\.)[^\s"'<>，。；！？、）】]+"""
    r"|[\w.+-]+@[\w.-]+\.[a-z]{2,63}"
    r"|(?<![\w:])(?:[0-9a-f]{0,4}:){2,}[0-9a-f:.]*(?![\w:])"
    r"|(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)"
    r"""|(?<![a-z0-9_.])(?:[a-z0-9-]+\.)+[a-z]{2,63}(?::\d+)?(?:[/\?#][^\s"'<>，。；！？、）】]*)?"""
)
ERROR_IDENTIFIER = re.compile(
    r"(?<![a-zA-Z0-9])(?:[a-zA-Z0-9._~+/=-]{20,}|[0-9]{4,})(?![a-zA-Z0-9])"
)
REDACTED = "[已脱敏]"


def error_message_fields(code, message, private_values):
    if code != 5 or not isinstance(message, (str, bytes)):
        return {}
    if isinstance(message, bytes):
        message = message[:8192].decode("utf-8", "ignore")
    text = unquote(html.unescape(message[:8192]))
    text = "".join(
        " " if char.isspace() else char
        for char in text
        if char.isspace() or not unicodedata.category(char).startswith("C")
    )
    for value in private_values:
        if value and len(value) >= 3:
            text = text.replace(value, REDACTED)
    text = re.sub(r"<[^>]*>", " ", text)
    text = re.sub(r"(?i)\bBearer\s+[a-z0-9._~+/=-]+", REDACTED, text)
    text = re.sub(
        r"""(验证码["']?\s*[:=：]\s*)["']?[A-Za-z0-9_-]{4,}["']?""",
        r"\g<1>[已脱敏]",
        text,
    )
    text = ERROR_VALUE.sub(REDACTED, text)
    text = ERROR_ADDRESS.sub(REDACTED, text)
    text = ERROR_IDENTIFIER.sub(REDACTED, text)
    text = " ".join(text.split())[:400]
    return {"errorMessage": text} if text else {}


VERIFICATION_TYPE_NAMES = {
    "none",
    "slide",
    "slider",
    "slide_verify",
    "slide_captcha",
    "slider_captcha",
    "puzzle",
    "text",
    "text_captcha",
    "image",
    "image_captcha",
    "pic",
    "picture",
    "sms",
    "sms_code",
    "sms_captcha",
    "click",
    "point",
    "voice",
    "geetest",
    "滑块",
    "滑块验证",
    "拼图",
    "图形验证码",
    "短信验证",
    "文字验证码",
    "点选",
}


def verification_label(value):
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return ""
    return str(value).strip().casefold() if type(value) in (str, int, bool) else ""


def verification_fields(need=None, mode=None):
    need_vcode = {"1": True, "true": True, "0": False, "false": False}.get(
        verification_label(need)
    )
    kind = verification_label(mode)
    if kind and not (
        re.fullmatch(r"[0-9]{1,3}", kind) or kind in VERIFICATION_TYPE_NAMES
    ):
        kind = "unrecognized"
    return {"need_vcode": need_vcode, "vcode_type": kind or None}


def protobuf_message(raw):
    if not isinstance(raw, bytes):
        return {}
    try:
        return dict(fields(raw))
    except (ValueError, IndexError):
        return {}


def challenge_parts(data):
    # Treat the ID, type and URL as one record. Never combine two challenges.
    info = protobuf_message(data.get(14))
    anti = protobuf_message(data.get(17))
    if info.get(4):
        return "info", info.get(4), info.get(6), info.get(12)
    if anti.get(1):
        return "anti", anti.get(1), anti.get(3), anti.get(2)
    return "none", None, info.get(6) or anti.get(3), None


def protobuf_verification(data):
    info = protobuf_message(data.get(14))
    source, _, mode, _ = challenge_parts(data)
    return dict(verification_fields(info.get(3), mode), challengeRecord=source)


def authenticated_transport(bduss):
    # Scope the existing App credential to the App reply endpoint. No web cookie import.
    if not re.fullmatch(r"[A-Za-z0-9_~.+=/-]{1,512}", bduss):
        raise ValueError("invalid_app_session")
    jar = httpx.Cookies()
    jar.set("BDUSS", bduss, domain="tiebac.baidu.com", path="/c/c/post/add")
    for cookie in jar.jar:
        cookie.secure = True
    return httpx.AsyncClient(
        timeout=25, follow_redirects=False, trust_env=False, cookies=jar
    )


def json_verification(payload):
    data = payload.get("data")
    containers = (data, payload) if isinstance(data, dict) else (payload,)
    sources = []
    for item in containers:
        sources.extend(
            obj
            for obj in (item.get("anti"), item.get("info"), item)
            if isinstance(obj, dict)
        )
    need = next(
        (
            obj[key]
            for obj in sources
            for key in ("need_vcode", "needVcode")
            if key in obj
        ),
        None,
    )
    mode = next(
        (
            obj[key]
            for obj in sources
            for key in ("vcode_type", "vcodeType")
            if obj.get(key) not in (None, "")
        ),
        None,
    )
    return verification_fields(need, mode)


def parse_reply(status, raw, content_type="", private_values=()):
    prefix = raw.lstrip()[:16].lower()
    media = content_type.partition(";")[0].strip().lower()
    format_ = (
        "html"
        if "html" in media or prefix.startswith((b"<!doctype", b"<html"))
        else "json"
        if "json" in media or prefix.startswith(b"{")
        else "protobuf"
        if "protobuf" in media
        else "unknown"
    )
    out = {"httpStatus": status, "responseFormat": format_}
    http_blocks = {401: "auth_required", 403: "permission_denied", 429: "rate_limited"}
    if status in http_blocks or 300 <= status < 400:
        return {
            **out,
            "state": "blocked",
            "reason": http_blocks.get(status, "redirect"),
        }
    if not 200 <= status < 300 or len(raw) > 100000:
        return {**out, "state": "unknown", "reason": "unexpected_response"}

    try:
        reply = dict(fields(raw))
        error = dict(fields(reply.get(1, b"")))
        code = error.get(1, 0)
        if type(code) is not int:
            raise ValueError("invalid_status")
        if code:
            detail = " ".join(
                value.decode("utf8", "ignore")[:1000]
                for value in error.values()
                if isinstance(value, bytes)
            )
            reason = block_reason(detail)
            verification = (
                protobuf_verification(protobuf_message(reply.get(2)))
                if code == 5 or reason == "captcha"
                else {}
            )
            return {
                **out,
                "responseFormat": "protobuf",
                "state": "blocked" if reason else "rejected",
                "reason": reason or "platform_rejected",
                "platformCode": code,
                **verification,
                **error_message_fields(code, error.get(2), private_values),
            }
        data = protobuf_message(reply.get(2))
        pid = data.get(3, b"").decode()
        if PUBLIC_ID.fullmatch(pid):
            return {
                **out,
                "responseFormat": "protobuf",
                "state": "submitted",
                "pid": pid,
                "platformCode": 0,
            }
        verification = protobuf_verification(data)
        if any(value is not None for value in verification.values()):
            out.update(responseFormat="protobuf", **verification)
    except (AttributeError, IndexError, UnicodeError, TypeError, ValueError):
        pass

    # Retain the dedicated redacted error message and allowlisted verification metadata only.
    text = raw[:8192].decode("utf8", "ignore")
    if format_ == "json":
        try:
            payload = json.loads(text)
            if isinstance(payload, dict):
                text = json.dumps(payload, ensure_ascii=False)[:8192]
                error = payload.get("error")
                for item in (payload, error):
                    if not isinstance(item, dict):
                        continue
                    for key in ("err_no", "errno", "error_code", "code"):
                        code = item.get(key)
                        if type(code) is int and code:
                            out["platformCode"] = code
                            break
                if out.get("platformCode") == 5:
                    message = next(
                        (
                            item[key]
                            for item in (error, payload)
                            if isinstance(item, dict)
                            for key in (
                                "errmsg",
                                "error_msg",
                                "message",
                                "errorMessage",
                                "msg",
                            )
                            if isinstance(item.get(key), str) and item[key].strip()
                        ),
                        None,
                    )
                    out.update(error_message_fields(5, message, private_values))
                verification = json_verification(payload)
                if out.get("platformCode") == 5 or any(
                    value is not None for value in verification.values()
                ):
                    out.update(verification)
        except ValueError:
            pass
    reason = block_reason(text)
    if reason:
        if reason == "captcha" and "need_vcode" not in out:
            out.update(verification_fields())
        return {**out, "state": "blocked", "reason": reason}
    if "platformCode" in out:
        return {**out, "state": "rejected", "reason": "platform_rejected"}
    return {
        **out,
        "state": "unknown",
        "reason": "verification_hint"
        if VERIFY_HINT.search(text)
        else "missing_receipt",
    }


def check_target(response, tid, expected=BOARD):
    if response.err is not None:
        return False
    forum = (response.forum.fname or response.thread.fname or "").removesuffix("吧")
    return forum == expected and str(response.thread.tid) == tid


class ReplyTrace:
    """One request, no payloads, credentials, URLs, or raw SDK errors."""

    def __init__(self):
        self.steps = {}
        self.phase = "validate"
        self.start = time.monotonic()
        self.dispatch_started = False

    def enter(self, name):
        now = time.monotonic()
        self.steps[self.phase] = round((now - self.start) * 1000)
        self.phase, self.start = name, now

    def finish(self, result):
        phase = self.phase
        self.enter("done")
        return {
            **result,
            "replyPhase": phase,
            "phaseMs": self.steps,
            "dispatchStarted": self.dispatch_started,
        }

    @staticmethod
    def code(error):
        code = getattr(error, "code", None)
        return {"sdkCode": code} if type(code) is int and abs(code) < 100000000 else {}


async def run(request, live=None):
    trace = ReplyTrace()
    try:
        result = await _run(request, trace, live)
    except Exception as error:
        result = {
            "state": "unknown" if trace.dispatch_started else "blocked_before_send",
            "reason": type(error).__name__,
            **trace.code(error),
        }
    return trace.finish(result)


def session_tag(bduss, actor, job, challenge, session):
    # Bind the short-lived continuation to this exact account, target and text.
    data = json.dumps(
        [actor, job, challenge, session], sort_keys=True, separators=(",", ":")
    )
    return hmac.digest(bduss.encode(), data.encode(), "sha256").hex()


def local_failure(user, reason, confirmation):
    # Proof for the caller exists only in memory and only after target checks.
    result = {"state": "blocked_before_send", "reason": reason}
    portrait = str(getattr(user, "portrait", "") or "").partition("?")[0]
    if confirmation is None and portrait:
        result["_webProfile"] = hashlib.sha256(portrait.encode()).hexdigest()
    return result


async def _run(request, trace, live=None):
    job = request["job"]
    mode = request["mode"]
    if mode not in {"preview", "send"} or not PUBLIC_ID.fullmatch(job["tid"]):
        raise ValueError("invalid_job")
    body = job["body"]
    if not isinstance(body, str) or not 1 <= len(body) <= 140 or body != body.strip():
        raise ValueError("invalid_body")
    parent, child = job.get("parent"), job.get("child")
    if (parent and not PUBLIC_ID.fullmatch(parent)) or (
        child and (not parent or not PUBLIC_ID.fullmatch(child))
    ):
        raise ValueError("invalid_reply_target")
    actor, bduss = request["actor"], request["bduss"]
    trace.enter("sdk_init")
    sdk = nullcontext(live[0]) if live else Client(BDUSS=bduss, try_ws=False)
    async with sdk as client:
        trace.enter("account")
        user = await client.get_self_info(ReqUInfo.BASIC)
        if str(user.user_id) != actor:
            return {
                "state": "blocked_before_send",
                "reason": "account_mismatch",
                **trace.code(getattr(user, "err", None)),
            }
        trace.enter("tbs")
        await client._Client__init_tbs()
        tbs = client.account.tbs
        if not tbs or str(client.account.user.user_id) != actor:
            return {"state": "blocked_before_send", "reason": "login_unverified"}
        confirmation = request.get("confirmation")
        session_source = None
        if confirmation is not None:
            trace.enter("verification_context")
            session = confirmation.get("session") or {}
            stamp = session.get("tag", "")
            context = {key: session.get(key) for key in ("tbs", "source", "until")}
            expected = session_tag(
                bduss, actor, job, confirmation["challenge"], context
            )
            if (
                not hmac.compare_digest(stamp, expected)
                or time.time() > context["until"]
                or not context["tbs"]
                or context["source"] not in ("refreshed", "original")
            ):
                return {
                    "state": "blocked_before_send",
                    "reason": "verification_context_invalid",
                }
            # Keep any TBS returned with the original challenge for this task.
            session_source = context["source"]
            session_changed = tbs != context["tbs"]
            tbs = context["tbs"]
        trace.enter("thread")
        result = await client.get_posts(int(job["tid"]), pn=1, rn=1)
        if not check_target(result, job["tid"], job.get("forum", BOARD)):
            return {
                "state": "blocked_before_send",
                "reason": "thread_unverified",
                **trace.code(getattr(result, "err", None)),
            }
        trace.enter("forum")
        fid = result.forum.fid
        if not fid:
            return {"state": "blocked_before_send", "reason": "forum_unverified"}
        target = None
        if parent:
            trace.enter("floor")
            replies = await client.get_comments(
                int(job["tid"]), int(parent), pn=1, sort=CommentSortType.DESC
            )
            if (
                not check_target(replies, job["tid"], job.get("forum", BOARD))
                or str(replies.post.pid) != parent
            ):
                return {
                    "state": "blocked_before_send",
                    "reason": "parent_unverified",
                    **trace.code(getattr(replies, "err", None)),
                }
            if job.get("ownParent") and str(replies.post.author_id) != actor:
                return {"state": "blocked_before_send", "reason": "parent_is_not_owned"}
            trace.enter("reply_target")
            if child:
                target = next(
                    (
                        row
                        for row in replies.objs
                        if str(row.pid) == child
                        and str(row.ppid) == parent
                        and str(row.tid) == job["tid"]
                    ),
                    None,
                )
            else:
                target = replies.post
            if target is None or not PUBLIC_ID.fullmatch(str(target.author_id)):
                return {
                    "state": "blocked_before_send",
                    "reason": "reply_target_unverified",
                }
            if job.get("ownParent") and str(target.author_id) != actor:
                return {
                    "state": "blocked_before_send",
                    "reason": "reply_target_is_not_owned",
                }
        trace.enter("encode")
        if confirmation is not None and time.time() > context["until"]:
            return {"state": "blocked_before_send", "reason": "verification_expired"}
        try:
            packet = add_message(
                job, display_name(user), fid, tbs, bduss, target, confirmation
            )
        except (AttributeError, TypeError, OverflowError):
            return local_failure(user, "encoder_incompatible", confirmation)
    if mode == "preview":
        trace.enter("preview")
        return {
            "state": "preview_ready",
            "tid": job["tid"],
            "parent": parent,
            "child": child,
            "sent": False,
            "channel": "app_api",
        }
    try:
        trace.enter("transport")
        transport = nullcontext(live[1]) if live else authenticated_transport(bduss)
        async with transport as http:
            trace.enter("submit")
            trace.dispatch_started = True
            response = await http.post(
                ENDPOINT,
                files={"data": ("file", packet)},
                headers={
                    "x_bd_data_type": "protobuf",
                    "User-Agent": f"aiotieba/{version('aiotieba')}",
                },
            )
    except (httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ConnectError) as error:
        # Direct HTTP client, redirects off. Never reclassify read/write timeouts
        # or a failure while closing a transport after receiving a response.
        if not trace.dispatch_started or "response" in locals():
            return {"state": "unknown", "reason": type(error).__name__}
        if isinstance(error, httpx.ConnectError):
            import errno
            import socket

            cause = error.__cause__
            while cause and not isinstance(cause, OSError):
                cause = cause.__cause__
            if not (
                isinstance(cause, socket.gaierror)
                or getattr(cause, "errno", None)
                in (errno.ECONNREFUSED, errno.ENETUNREACH, errno.EHOSTUNREACH)
            ):
                return {"state": "unknown", "reason": "ConnectError"}
        trace.dispatch_started = False
        trace.enter("connect")
        return local_failure(user, type(error).__name__, confirmation)
    except httpx.HTTPError as error:
        return {
            "state": "unknown" if trace.dispatch_started else "blocked_before_send",
            "reason": type(error).__name__,
        }
    trace.enter("response")
    result = parse_reply(
        response.status_code,
        response.content,
        response.headers.get("content-type", ""),
        (bduss, tbs, str(actor), display_name(user)),
    )
    if live:
        result["sessionRetained"] = bool(confirmation)
    if request.get("confirmation") is not None:
        result.pop("errorMessage", None)  # never log an echoed verification response
        result.update(
            humanVerified=True,
            sessionSource=session_source,
            preflightTbsDifferent=session_changed,
        )
        if (
            result.get("platformCode") == 5
            and result.get("responseFormat") == "protobuf"
        ):
            envelope = protobuf_message(response.content)
            _, returned, _, _ = challenge_parts(protobuf_message(envelope.get(2)))
            result["challengeStatus"] = (
                "absent"
                if not returned
                else "same"
                if returned == request["confirmation"]["challenge"].encode()
                else "changed"
            )
    elif (
        request.get("humanWindow")
        and result.get("platformCode") == 5
        and result.get("need_vcode") is True
        and result.get("vcode_type") == "6"
        and result.get("responseFormat") == "protobuf"
        and not result.get("pid")
    ):
        envelope = protobuf_message(response.content)
        _, cid, _, href = challenge_parts(protobuf_message(envelope.get(2)))
        if not isinstance(cid, bytes) or not isinstance(href, bytes):
            return result
        challenge = cid.decode("utf-8")
        url = href.decode("utf-8")
        profile = str(getattr(user, "portrait", "") or "").split("?", 1)[0]
        if not profile:
            result["browserIdentity"] = "unavailable"
            return result
        if (
            0 < len(challenge) <= 2048
            and len(url) <= 8192
            and re.fullmatch(
                r"https?://tieba[.]baidu[.]com/mo/q/wise-grow-operate/aiCode[?][!-~]+",
                url,
            )
            and not re.search(r"(?i)bduss|stoken|pass_token", url)
        ):
            # AddPostRes.DataRes.anti_stat.tbs is optional. Keep it task-local.
            anti_stat = protobuf_message(protobuf_message(envelope.get(2)).get(15))
            new = anti_stat.get(1, b"")
            if not isinstance(new, bytes) or (
                new and not re.fullmatch(rb"[!-~]{1,512}", new)
            ):
                result["sessionSource"] = "invalid"
                return result
            session = dict(
                tbs=new.decode("ascii") if new else tbs,
                source="refreshed" if new else "original",
                until=int(time.time()) + 420,
            )
            result["sessionSource"] = session["source"]
            session["tag"] = session_tag(bduss, actor, job, challenge, session)
            result["_manual"] = dict(
                url="https://" + url.split("://", 1)[1],
                challenge=challenge,
                session=session,
                profile=hashlib.sha256(profile.encode()).hexdigest(),
            )
    return result


def emit(result):
    output = _reply_stream if __name__ == "__main__" else sys.stdout
    print(
        "TIEBA_APP=" + json.dumps(result, ensure_ascii=False), file=output, flush=True
    )


def continuation_line(until):
    left = max(0, until - time.time())
    if not select.select([sys.stdin], [], [], left)[0]:
        return ""
    return sys.stdin.readline(131072)


async def serve(request):
    if not request.get("holdSession"):
        if request.get("confirmation") is not None:
            raise ValueError("no_live_session")
        emit(await run(request))
        return
    if request.get("mode") != "send" or request.get("confirmation") is not None:
        raise ValueError("invalid_initial_task")
    async with (
        Client(BDUSS=request["bduss"], try_ws=False) as client,
        authenticated_transport(request["bduss"]) as http,
    ):
        live = (client, http)
        initial = await run(request, live)
        pending = initial.get("_manual")
        emit(initial)
        if not pending:
            return
        # Keep the same logged-in SDK and HTTP client while the user is at Baidu.
        # Only accept a verification result, never a replacement task or credentials.
        line = await asyncio.to_thread(continuation_line, pending["session"]["until"])
        if not line:
            return
        answer = json.loads(line)
        confirm = dict(
            session=pending["session"], challenge=pending["challenge"], result=answer
        )
        final = await run(dict(request, confirmation=confirm, humanWindow=False), live)
        emit(final)


if __name__ == "__main__":
    try:
        initial = json.loads(sys.stdin.readline(131072))
    except Exception:
        emit(
            {
                "state": "blocked_before_send",
                "replyPhase": "input",
                "dispatchStarted": False,
                "reason": "invalid_input",
            }
        )
    else:
        try:
            asyncio.run(serve(initial))
        except Exception as error:
            emit(
                {
                    "state": "unknown",
                    "replyPhase": "worker",
                    "dispatchStarted": None,
                    "reason": type(error).__name__,
                }
            )
