"""Write daily reports from verified scheduler activity."""

import json
import os
import re
from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

BEIJING = ZoneInfo("Asia/Shanghai")
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
KINDS = {"topic": "发帖", "ordinary": "回帖", "followup": "跟进回复", "like": "点赞"}
SOURCE_NAMES = {"mention": "被 @", "reply": "收到普通回复", "scan": "巡检楼中楼发现"}
ATTEMPT_LABELS = {"scheduled": "定时", "qq": "QQ 请求"}
REPORT_NAME = re.compile(r"(\d{4}-\d{2}-\d{2})\.md", re.ASCII)
PUBLIC_ID = re.compile(r"[0-9]{6,20}", re.ASCII)


def public_id(value):
    value = str(value)
    return value if PUBLIC_ID.fullmatch(value) else None


def inline(value):
    return re.sub(
        r"([\\\x60*{}\[\]()#+.!_|<>~])", r"\\\1", " ".join(str(value).split())
    )


def activity_url(kind, job, pid):
    tid = public_id(pid) if kind == "topic" else None
    tid = tid or public_id(job.get("tid"))
    if not tid:
        return None
    url = f"https://tieba.baidu.com/p/{tid}"
    parent = public_id(job.get("parent"))
    reply = public_id(pid)
    if kind in {"ordinary", "followup"} and reply:
        if parent:
            return f"{url}?pid={parent}&cid={reply}#{reply}"
        return f"{url}?pid={reply}#{reply}"
    if kind == "like":
        target = job.get("target")
        target = target if isinstance(target, dict) else {}
        target_pid = public_id(job.get("target_pid") or target.get("pid") or pid)
        target_parent = public_id(job.get("target_parent"))
        if target_pid and target_parent:
            return f"{url}?pid={target_parent}&cid={target_pid}#{target_pid}"
        if target_pid:
            return f"{url}?pid={target_pid}#{target_pid}"
    return url


def notification_source(job):
    entries = job.get("notice_sources", [])
    labels = [SOURCE_NAMES[source] for source in SOURCE_NAMES if source in entries]
    return "、".join(labels) if labels else "早期记录未保存来源"


def render_skips(db, day):
    rows = db.execute(
        """SELECT kind, job, created FROM jobs_v2
           WHERE day=? AND status='skipped'
           AND (kind='activity_skip' OR (kind='followup' AND json_extract(job,'$.skip_reason') IS NOT NULL))
           ORDER BY created, key""",
        (day.isoformat(),),
    )
    lines = []
    for kind, raw, created in rows:
        job = json.loads(raw)
        reason = job.get("skip_reason")
        if not reason:
            continue
        clock = datetime.fromtimestamp(created, BEIJING).strftime("%H:%M")
        task = KINDS.get(job.get("event_kind", kind), "贴吧任务")
        origin = ATTEMPT_LABELS.get(job.get("action_origin"))
        details = f"{job.get('forum') or '默认'}吧 · {task}"
        if origin:
            details += f" · {origin}"
        if job.get("title"):
            details += f" · {job['title']}"
        source = (
            notification_source(job)
            if kind == "followup" or job.get("notice_sources")
            else ""
        )
        lines.append(
            f"- {clock} {inline(details)}。{inline(reason)}"
            + (f" 来源为{source}。" if source else "")
        )
    return ["", "## 本日跳过与暂缓", "", *lines] if lines else []


def render(db, day):
    rows = db.execute(
        """SELECT kind, job, pid FROM jobs_v2
           WHERE day=? AND status='verified' AND kind IN ('topic','ordinary','followup','like')
           ORDER BY created, key""",
        (day.isoformat(),),
    ).fetchall()
    counts = Counter(kind for kind, _, _ in rows)
    lines = [f"# {day.isoformat()} 刷帖记录", ""]
    lines.extend(f"- {label} {counts[kind]} 条" for kind, label in KINDS.items())
    for kind, raw, pid in rows:
        job = json.loads(raw)
        title = job.get("title")
        lines.extend(
            ("", f"## {KINDS[kind]}" + (f" · {inline(title)}" if title else ""))
        )
        url = activity_url(kind, job, pid)
        if url:
            lines.extend(("", f"[查看贴吧记录]({url})"))
        if kind == "followup":
            lines.extend(("", f"通知来源：{notification_source(job)}"))
        if kind == "like":
            target = job.get("target")
            detail = target if isinstance(target, dict) else {}
            recipient = (
                job.get("recipient") or detail.get("name") or detail.get("author")
            )
            if recipient:
                lines.extend(("", f"收到点赞的用户：{inline(recipient)}"))
            target_text = (
                job.get("target_text")
                or detail.get("text")
                or (target if isinstance(target, str) else None)
            )
            if target_text:
                lines.extend(("", f"点赞对象：{inline(target_text)}"))
        if job.get("meme_expected"):
            caption = inline(job.get("meme_caption") or "一张已审核的表情包")
            lines.extend(("", f"附表情包：{caption}"))
        if job.get("drawn_image_expected"):
            lines.extend(("", "附图：ChatGPT 生图"))
        body = job.get("body")
        if body:
            body = str(body)
            fence_length = (
                max((len(run) for run in re.findall(r"`+", body)), default=0) + 1
            )
            fence = "`" * max(3, fence_length)
            lines.extend(("", fence + "text", body, fence))
    lines.extend(render_skips(db, day))
    return "\n".join(lines) + "\n"


def reports(directory):
    for path in directory.iterdir():
        matched = REPORT_NAME.fullmatch(path.name)
        if not matched or path.is_symlink() or not path.is_file():
            continue
        try:
            day = date.fromisoformat(matched[1])
        except ValueError:
            continue
        yield day, path


def write_report(path, contents):
    if path.is_symlink():
        raise ValueError(f"浏览记录不能写入符号链接 {path.name}")
    payload = contents.encode("utf-8")
    if path.is_file() and path.read_bytes() == payload:
        return
    temporary = None
    try:
        with NamedTemporaryFile(
            dir=path.parent, prefix=".report-", delete=False
        ) as handle:
            temporary = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def maintain(db, cfg, now, directory):
    """Refresh due reports and prune expired reports on the configured weekday."""
    if not cfg.get("activity_record_enabled", True):
        return
    publish_at = time.fromisoformat(cfg.get("activity_record_time", "23:30"))
    weekday = cfg.get("activity_record_cleanup_weekday", "周日")
    cleanup_weekday = WEEKDAYS.index(weekday) if weekday in WEEKDAYS else 6
    retention = max(1, int(cfg.get("activity_record_retention_days", 7)))
    now = now.replace(tzinfo=BEIJING) if now.tzinfo is None else now.astimezone(BEIJING)
    today = now.date()
    cutoff = today - timedelta(days=retention - 1)
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    existing = dict(reports(directory))
    removed = directory / ".deleted"
    due = {day for day in existing if cutoff <= day <= today}
    yesterday = today - timedelta(days=1)
    if (
        yesterday >= cutoff
        and db.execute(
            """SELECT 1 FROM jobs_v2 WHERE day=? AND (
           (status='verified' AND kind IN ('topic','ordinary','followup','like'))
           OR (status='skipped' AND (kind='activity_skip' OR
               (kind='followup' AND json_extract(job,'$.skip_reason') IS NOT NULL)))) LIMIT 1""",
            (yesterday.isoformat(),),
        ).fetchone()
    ):
        due.add(yesterday)
    if now.time() >= publish_at:
        due.add(today)
    for day in sorted(due):
        marker = removed / day.isoformat()
        if not marker.is_file() or marker.is_symlink():
            write_report(directory / f"{day.isoformat()}.md", render(db, day))

    iso = today.isocalendar()
    cleanup_key = f"activity-report-cleanup-{iso.year}-W{iso.week:02d}"
    if (
        today.weekday() == cleanup_weekday
        and now.time() >= publish_at
        and not db.execute(
            "SELECT 1 FROM slots_v2 WHERE key=?", (cleanup_key,)
        ).fetchone()
    ):
        for day, path in existing.items():
            if day < cutoff:
                path.unlink(missing_ok=True)
        if removed.is_dir() and not removed.is_symlink():
            for marker in removed.iterdir():
                if (
                    marker.is_symlink()
                    or not marker.is_file()
                    or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", marker.name)
                ):
                    continue
                try:
                    day = date.fromisoformat(marker.name)
                except ValueError:
                    continue
                if day < cutoff:
                    marker.unlink(missing_ok=True)
        db.execute("INSERT OR IGNORE INTO slots_v2(key) VALUES(?)", (cleanup_key,))
        db.commit()
