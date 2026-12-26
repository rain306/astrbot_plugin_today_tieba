"""Dashboard summary and management endpoints."""

import asyncio
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone


class Dashboard:
    def __init__(self, plugin, name):
        self.p = plugin
        self.closed = False
        self.learning = name.endswith("_learning")
        if hasattr(plugin.context, "register_web_api"):
            from .studio_api import Console

            self.console = Console(self, name)
            plugin.context.register_web_api(
                "/" + name + "/studio", self.console.api, ["POST"], "插件工作台"
            )
            plugin.context.register_web_api(
                "/" + name + "/overview", self.overview, ["GET"], "任务概览与联动状态"
            )

    async def overview(self):
        if self.closed:
            return dict(status="error", message="插件已停用")
        now = datetime.now(timezone(timedelta(hours=8)))
        p = self.p
        c = p.config
        host = getattr(p.context, "host", p.context) if self.learning else p.context
        partners = []

        def slot(name):
            try:
                return host.get_registered_star(
                    name if name == "meme_manager" else "astrbot_plugin_" + name
                )
            except Exception:
                return None

        def add(name, label, enabled, probe, role, alt):
            m = slot(name)
            obj = getattr(m, "star_cls", None)
            alive = bool(obj and getattr(m, "activated", False))
            good = False
            if alive and enabled:
                try:
                    good = bool(probe(obj))
                except Exception:
                    pass
            status = (
                "未安装"
                if m is None
                else "未启用"
                if not alive
                else "联动关闭"
                if not enabled
                else "接口就绪"
                if good
                else "暂不可用"
            )
            partners.append(
                [
                    label,
                    status,
                    role if good else alt,
                    str(getattr(m, "version", "") or "")[:25],
                    good,
                ]
            )

        def gcp(o):
            return callable(getattr(o, "on_llm_request", None))

        rows = []
        metrics = []
        timeline = []
        steps = []
        add(
            "today_learning",
            "今日多平台学习",
            c.get("use_shared_learning", True),
            lambda o: (
                callable(getattr(o, "public_context", None))
                and callable(getattr(o, "record_public_activity", None))
            ),
            "同人格公开语料与已确认的活动",
            "使用所选人格与帖子上下文",
        )
        add(
            "meme_manager",
            "表情包管理器",
            c.get("browse_meme_enabled") or c.get("reply_meme_enabled"),
            lambda o: getattr(getattr(p, "media", None), "current", None),
            "按语境匹配并复用收录规则",
            "使用文字回复",
        )
        add(
            "group_chat_plus",
            "Group Chat Plus",
            c.get("chat_jobs_enabled", True),
            gcp,
            "沿用当前对话可用的工具集",
            "通过 AstrBot 管理员会话使用工具",
        )
        day = now.date().isoformat()

        def totals():
            db = p.runtime / "state" / "replies.sqlite3"
            if not db.is_file():
                return [0, 0, 0]
            with closing(
                sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
            ) as con:
                return [
                    int(n or 0)
                    for n in con.execute(
                        "select sum(status='verified'),sum(status in ('attempted','unconfirmed','awaiting_verification')),sum(status in ('rejected','skipped','blocked_before_click','blocked')) from jobs_v2 where day=? and kind not in ('sign','water')",
                        (day,),
                    ).fetchone()
                ]

        try:
            values = await asyncio.to_thread(totals)
        except sqlite3.Error:
            values = ["—"] * 3
        metrics = list(zip(["已确认互动", "待核对", "跳过与拦截"], values))
        def trace_counts():
            path=p.runtime/"state"/"replies.sqlite3"
            if not path.exists():return []
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as conn:
                a,b=conn.execute("""SELECT count(*),count(json_extract(job,'$.voice.selected'))
                    FROM jobs_v2 WHERE day=? AND status='verified' AND json_array_length(job,'$.voice.offered')>0""",(day,)).fetchone()
                n=0
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name='voice_reactions'").fetchone():
                    n=conn.execute("SELECT count(*) FROM voice_reactions WHERE created>strftime('%s','now','-30 days')").fetchone()[0]
                return [["今日有候选的已发回复",a],["今日模型自报选用",b],["近30天有效反馈",n]]
        try:
            metrics.extend(await asyncio.to_thread(trace_counts))
        except sqlite3.Error:
            pass
        enabled = bool(c.get("enabled", True))
        active = bool(
            enabled
            and p.coordinator
            and p.coordinator.task
            and not p.coordinator.task.done()
        )
        summary = (
            "账号任务已启用" if active else "阅读与拟稿" if enabled else "调度已关闭"
        )
        extra = (
            "今日统计不含签到和水楼。另有 "
            + str(len(c.get("sign_only_forums", [])))
            + " 个仅签到贴吧。"
        )
        home = str(c.get("write_forum", "")).removesuffix("吧")
        scopes = {home: (c, active)} if home else {}
        for entry in c.get("forum_profiles", []):
            name = str(entry.get("forum", "")).removesuffix("吧")
            if not entry.get("profile_enabled", True):
                scopes.pop(name, None)
                continue
            settings = dict(c)
            for v in entry.values():
                if isinstance(v, dict):
                    settings.update(v)
            scopes[name] = (settings, active and entry.get("profile_write_enabled"))
        for name, (v, w) in scopes.items():
            topics = (
                w
                and c.get("cdp_enabled")
                and v.get("topic_enabled")
                and v.get("topic_auto_enabled")
            )
            rows.append(
                [
                    name + "吧",
                    " · ".join(
                        label
                        for key, label in [
                            ("top_level_enabled", "回帖"),
                            ("nested_enabled", "楼中楼"),
                            ("like_enabled", "点赞"),
                        ]
                        if w
                        and v.get(key)
                        and (key != "like_enabled" or c.get("cdp_enabled"))
                    )
                    or "无自动回复",
                    "允许互动" if w else "只读",
                    bool(w),
                ]
            )
            for title, on, slots in [
                ("浏览", enabled and v.get("read_enabled"), v.get("browse_times", [])),
                ("自主发帖", topics, v.get("topic_times", [])),
                ("签到", w and v.get("sign_enabled"), [v.get("sign_time")]),
                ("水楼", w and v.get("water_enabled"), [v.get("water_time")]),
            ]:
                if on:
                    timeline.extend(
                        [[str(t), name + "吧 · " + title] for t in slots if t]
                    )
            if w and v.get("followup_enabled"):
                rows.append(
                    [
                        "通知跟进",
                        name + "吧 · 回复和 @",
                        "每 " + str(v.get("followup_minutes")) + " 分钟",
                        True,
                    ]
                )
        if active and c.get("activity_record_enabled"):
            timeline.append([c.get("activity_record_time", "23:30"), "生成当天记录"])
        timeline.sort()
        rows.append(
            [
                "图片理解",
                "独立于表情收录 · 每次最多 " + str(c.get("vision_count", 2)) + " 张",
                "启用" if c.get("vision_enabled") else "关闭",
                bool(c.get("vision_enabled")),
            ]
        )
        from .tieba_alerts import incidents

        try:
            alerts = await asyncio.to_thread(
                incidents, p.runtime, now, getattr(p.coordinator, "worker_fault", None)
            )
        except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
            alerts = None
        return dict(
            status="ok",
            data=dict(
                alerts=alerts,
                steps=steps,
                metrics=metrics,
                boardChecks=board_checks(c, scopes),
                partners=partners,
                rows=rows,
                timeline=timeline,
                summary=summary,
                extra=extra,
                time=now.strftime("%m-%d %H:%M:%S"),
            ),
        )

def board_checks(c, scopes):
    """Only expose effective requirements, never identity or endpoints."""
    if not c.get("enabled", True):
        return []
    home = str(c.get("write_forum", "")).removesuffix("吧")
    writable = {home} if home else set()
    for row in c.get("forum_profiles", []):
        name = str(row.get("forum","")).removesuffix("吧")
        if row.get("profile_enabled",True) and row.get("profile_write_enabled"):
            writable.add(name)
        else:
            writable.discard(name)
    result = []
    for name,(v,_) in scopes.items():
        if not name:
            continue
        write = name in writable
        posting = write and v.get("topic_enabled") and (
            v.get("topic_auto_enabled") or v.get("chat_publish_topic_enabled"))
        lanes = [("top_level_enabled","top_transport"),("nested_enabled","nested_transport"),
                 ("reply_notifications_enabled","nested_transport"),("mentions_enabled","nested_transport")]
        browser = write and (posting or v.get("like_enabled") or any(
            v.get(s) and (v.get(t) or c.get("global_reply_transport"))=="cdp" for s,t in lanes))
        need = write and (posting or v.get("like_enabled") or any(v.get(k) for k,_ in lanes))
        tid = v.get("forum_water_tid") or (c.get("default_water_tid") if name==home else "")
        result.append(dict(name=name, account=bool(write and (need or v.get("water_enabled") or v.get("sign_enabled"))),
            models=bool(need or (v.get("read_enabled") and v.get("read_summary_enabled"))),
            water=bool(write and v.get("water_enabled") and (not str(tid or "").isdigit() or not str(tid).strip("0"))),
            browser=bool(browser and not(c.get("cdp_enabled") and c.get("cdp_endpoint"))),
            times=bool(posting and v.get("topic_auto_enabled") and not v.get("topic_times"))))
    return result
