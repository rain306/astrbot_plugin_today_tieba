"""Read-only incident projection. Only display fields leave the server."""

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta

KINDS = {
    "ordinary": "普通回帖",
    "followup": "通知跟进",
    "like": "点赞",
    "topic": "发主帖",
    "sign": "签到",
    "water": "水楼",
    "browse": "刷帖",
    "worker": "调度器",
}
FINISHED = {"verified", "already_liked"}
WAITING = {"attempted", "unconfirmed", "unknown", "awaiting_verification"}
BLOCKED = {
    "blocked",
    "rejected",
    "blocked_before_click",
    "blocked_before_send",
    "failed",
}
STAGES = {
    "topic_verification_retry": "发帖遇到浏览器验证",
    "topic_deferred": "模型调用暂时失败",
    "topic_retry_exhausted": "模型重试次数已用完",
    "reply_verification_required": "回复需要验证",
    "reply_captcha_guard": "曾触发账号冷却",
    "scheduled_failure": "定时任务未完成",
    "readback_unavailable": "暂时无法回读",
    "reply_error": "回复操作未完成",
    "sdk_notifications_unavailable": "通知读取失败",
    "notification_target_unavailable": "通知目标暂不可读",
    "notification_processing_error": "通知后续处理异常",
    "water_unavailable": "水楼任务异常",
    "water_batch_paused": "本轮水楼已暂停",
    "engine_error": "任务进程异常",
    "forum_worker_error": "贴吧任务执行异常",
    "account_actions_unavailable": "账号操作未完成",
    "topic_model_error": "模型调用失败",
    "reply_preflight_failed": "提交前检查失败",
    "sign_unavailable": "签到状态无法核对",
    "manual_reply": "人工验证",
}
NOTICE_REASON = {
    "verification": "平台要求安全验证",
    "deleted": "平台明确提示内容已删除",
    "floor_mismatch": "楼层编号未能核对",
    "scope_mismatch": "贴吧或主帖不匹配",
    "not_visible": "当前页未找到目标评论，删除状态未知",
    "author_mismatch": "评论作者与通知不一致",
    "empty": "目标没有可读文字",
    "recipient_unknown": "回复对象无法核实",
    "invalid_quote": "缺少有效引用楼层",
    "timeout": "读取超时",
    "network": "网络连接异常",
    "sdk_error": "SDK 返回错误",
    "read_error": "接口或数据解析异常",
}
ROLES = {"plan": "选题", "draft": "拟稿", "review": "审核"}
CHANNELS = {"app_api": "App 接口", "sdk": "SDK", "cdp": "浏览器", "web_form": "浏览器"}
ERRORS = {
    "APIConnectionError",
    "APITimeoutError",
    "TimeoutError",
    "ConnectError",
    "ReadTimeout",
    "ConnectTimeout",
    "RateLimitError",
    "AuthenticationError",
    "PermissionDeniedError",
    "InternalServerError",
    "RuntimeError",
    "InvalidResponse",
    "ValueError",
    "KeyError",
    "ImportError",
    "ConnectionError",
    "TimeoutExpired",
    "OSError",
    "JSONDecodeError",
}


def number(value):
    try:
        return int(value) if 0 < int(value) < 9999999999 else 0
    except (TypeError, ValueError, OverflowError):
        return 0


def unpack(raw):
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def diagnostic(r):
    """Receipts can contain account data. Never serialize a raw receipt or arbitrary error."""
    parts = []
    for k, label in (
        ("platformCode", "平台码"),
        ("sdkCode", "SDK 码"),
        ("code", "错误码"),
        ("vcode_type", "验证类型"),
    ):
        v = str(r.get(k, ""))
        if re.fullmatch(r"-?\d{1,8}", v) and v != "0":
            parts.append(f"{label} {v}")
    if r.get("need_vcode") is True:
        parts.append("需要验证码")
    for name in ("state", "error", "status"):
        value = str(r.get(name, ""))
        if value in ERRORS:
            parts.append(value)
    # Only short, recognisable platform messages. Never echo URLs, identifiers or user text.
    msg = r.get("errorMessage")
    if isinstance(msg, str) and re.fullmatch(
        r"(?:请输入验证码|验证码(?:不正确|错误|已过期|失效|无效)|请完成安全验证|操作太频繁|登录已失效)"
        r"(?:[，, ]?请(?:重试|重新输入|稍后再试))?[！!。]?",
        msg.strip(),
    ):
        parts.append(msg.strip())
    return parts


def canonical(key):
    match = re.fullmatch(
        r"(?:recover-)?(\d{4}-\d\d-\d\d)(-[a-f0-9]{12})?-topic-(\d\d):(\d\d)", key
    )
    if match:
        day, suffix, hour, minute = match.groups()
        return f"auto-topic-{day}-{hour}{minute}{suffix or ''}"
    return key


def read_events(state, cutoff):
    for name in ("engine.log.old", "engine.log"):
        path = state / name
        try:
            with path.open("rb") as stream:
                for line in stream:
                    event = unpack(line)
                    if number(event.get("at")) >= cutoff:
                        yield event
        except FileNotFoundError:
            continue


def incidents(root, now, fault=None):
    state = root / "state"
    since = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
    cutoff, current = int(since.timestamp()), int(now.timestamp())
    tasks = {}

    def entry(key, at):
        return tasks.setdefault(
            key,
            dict(
                at=at,
                kind="",
                forum="",
                reasons=[],
                info=[],
                status="",
                until=0,
                retry=0,
                due=0,
                recovered=False,
            ),
        )

    if fault and number(fault.get("at")) >= cutoff:
        health = entry("worker", fault["at"])
        health["reasons"].append("调度进程暂时不可用")
        health["info"].extend(diagnostic(fault))
        health["recovered"] = bool(fault.get("resolved"))

    for event in read_events(state, cutoff):
        stage, status = str(event.get("stage")), str(event.get("state", ""))
        at = number(event["at"])
        key = canonical(str(event.get("key") or ""))
        if stage in ("notification_target_read", "notification_other_dialogue"):
            if key.startswith("notice-read-") and key in tasks:
                tasks[key].update(recovered=True, at=at)
                tasks[key]["info"].append("已确认是旁人对话，正常跳过" if stage == "notification_other_dialogue" else "目标已可读")
            continue
        if stage in ("readback", "topic_cycle") and status in FINISHED:
            if key and key in tasks:
                tasks[key]["recovered"] = True
            continue
        if stage == "sdk_sign" and status != "signed":
            stage = "sign_unavailable"
        if stage not in STAGES:
            continue
        if stage == "topic_model_error" and not key:
            continue
        if stage == "manual_reply" and (not key or status == "waiting"):
            continue
        row = entry(key or f"{stage}:{at}:{event.get('forum', '')}", at)
        row["at"] = max(row["at"], at)
        row["forum"] = event.get("forum") or row["forum"]
        kind = str(event.get("kind", ""))
        if kind in KINDS:
            row["kind"] = kind
        elif stage.startswith("topic_") or "topic-" in key:
            row["kind"] = "topic"
        elif stage.startswith("water_") or key.startswith("water-"):
            row["kind"] = "water"
        elif stage.startswith("sign_") or key.startswith("sign-"):
            row["kind"] = "sign"
        elif stage.startswith("sdk_notifications") or key.startswith("followup"):
            row["kind"] = "followup"
        elif "browse-" in key:
            row["kind"] = "browse"
        reason = STAGES[stage]
        if stage in ("notification_target_unavailable", "notification_processing_error"):
            row["recovered"] = False
            if status in NOTICE_REASON:
                reason += " · " + NOTICE_REASON[status]
            if stage == "notification_target_unavailable" and status in NOTICE_REASON:
                row["info"].append("未进入回帖流程")
            if number(event.get("elapsed_ms")):
                row["info"].append(f"用时 {number(event['elapsed_ms'])} ms")
        if stage == "topic_verification_retry":
            row["retry"] = max(row["retry"] + 1, number(event.get("attempt")))
        if stage == "manual_reply" and status == "expired":
            reason = "人工验证已超时"
        if stage == "topic_deferred" and status == "cooldown":
            reason = "曾因账号冷却暂停"
        if kind in ROLES:
            reason = ROLES[kind] + " · " + reason
        row["reasons"].append(reason)
        row["info"].extend(diagnostic(event))

    path = state / "replies.sqlite3"
    if path.is_file():
        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
        ) as db:
            db.execute("BEGIN")
            tables = {
                r[0]
                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if "topic_pending_v1" in tables:
                for key, forum, due, count in db.execute(
                    "SELECT job_key,forum,next_at,failures FROM topic_pending_v1 WHERE day=?",
                    (now.date().isoformat(),),
                ):
                    row = entry(key, current)
                    row.update(kind="topic", forum=forum, due=number(due))
                    row["reasons"].append(
                        f"模型连接重试 · 第 {count} 次" if count else "等待调度"
                    )
            if "jobs_v2" in tables:
                for key, kind, status, raw, created in db.execute(
                    "SELECT key,kind,status,job,created FROM jobs_v2 WHERE day>=? AND kind != 'activity_skip'",
                    (since.date().isoformat(),),
                ):
                    job = unpack(raw)
                    if status == "skipped" and key not in tasks:
                        continue
                    row = entry(key, number(created))
                    row.update(
                        kind=kind,
                        status=status,
                        forum=job.get("forum") or row["forum"],
                        until=number(job.get("manualUntil")),
                        nested=bool(job.get("parent")),
                    )
                    row["retry"] = max(
                        row["retry"], number(job.get("verificationAttempts"))
                    )
                    if row["retry"]:
                        row["reasons"].append("发帖遇到浏览器验证")
                    if job.get("webFallback"):
                        row["reasons"].append("App 接口转网页处理")
                        row["info"].append(
                            f"网页尝试 {number(job.get('webAttempts'))} 次"
                        )
                        if job.get("cdpFinalAttempt"):
                            row["info"].append("CDP 鼠标尝试 1 次")
                        if job.get("webVerifications"):
                            row["info"].append(
                                f"浏览器触发验证 {number(job.get('webVerifications'))} 次"
                            )
                    if job.get("manualOutcome") == "expired":
                        row["reasons"].append("人工验证已超时")
                    elif job.get("manualUntil"):
                        row["reasons"].append("曾请求人工验证")
                    elif job.get("manualOutcome") in (
                        "closed",
                        "unavailable",
                        "stopped_after_verification",
                    ):
                        row["reasons"].append("验证窗口关闭或流程中断")
                    for field, label in (
                        ("appReceipt", "App 接口"),
                        ("browserReceipt", "浏览器"),
                    ):
                        r = job.get(field)
                        if not isinstance(r, dict):
                            continue
                        if (
                            r.get("need_vcode")
                            or r.get("verification")
                            or r.get("platformCode") == 5
                            or r.get("reason") == "captcha"
                        ):
                            row["reasons"].append(label + "要求验证")
                        elif r.get("state") in BLOCKED:
                            row["reasons"].append(label + "未完成提交")
                        if r.get("reason") in (
                            "account_mismatch",
                            "auth_required",
                            "login_required",
                        ):
                            row["reasons"].append("登录状态或账号不匹配")
                        row["info"].extend(diagnostic(r))
                    if job.get("via") in CHANNELS:
                        row["info"].append("执行方式 · " + CHANNELS[job["via"]])
                    if status in FINISHED and row["reasons"]:
                        row["at"] = max(row["at"], number(job.get("verifiedAt")))
    rows = []
    for row in tasks.values():
        status, reasons, info = row["status"], row["reasons"], row["info"]
        until, due = row["until"], row["due"]
        deadline = 0
        if status in FINISHED or row["recovered"]:
            if not reasons:
                continue
            level, label = "ok", "已恢复"
            info.append("最终结果已确认")
        elif status == "awaiting_verification" and until > current:
            level, label, deadline = "action", "等待人工验证", until
        elif status == "awaiting_verification" or "人工验证已超时" in reasons:
            level, label = "warn", "验证超时"
        elif due and current <= due + 900:
            level, label, deadline = "pending", "等待重试", due
        elif status in WAITING:
            level, label = "pending", "待回读"
            info.append("结果尚未确认，请勿重复提交")
        elif reasons or status in BLOCKED or due:
            level, label = "warn", "未完成"
        else:
            continue
        if row["retry"]:
            info.append(f"浏览器验证触发 {row['retry']} 次")
        task = KINDS.get(row["kind"], "调度器")
        if row.get("nested") and row["kind"] == "ordinary":
            task = "楼中楼"
        board = str(row["forum"] or "").strip()
        board = board[:60] + "吧" if board and not board.endswith("吧") else board[:60]
        when = datetime.fromtimestamp(row["at"], now.tzinfo)
        rows.append(
            dict(
                time=when.strftime("%Y-%m-%d %H:%M:%S"),
                task=task,
                forum=board or "未记录贴吧",
                level=level,
                label=label,
                deadline=deadline,
                details=list(dict.fromkeys(info)),
                reason="；".join(dict.fromkeys(reasons)) or label,
            )
        )
    rows.sort(key=lambda x: x["time"], reverse=True)
    return {
        "items": rows,
        "today": now.date().isoformat(),
        "since": since.date().isoformat(),
        "now": current,
    }
