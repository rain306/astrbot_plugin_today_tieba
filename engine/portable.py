"""Single-flight worker, owned by the plugin. Receives settings and credentials by pipe."""

import asyncio
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

if hasattr(os, "umask"):
    os.umask(0o077)
ENV = json.loads(sys.stdin.buffer.readline())
sys.path.extend(p for p in ENV.get("paths", []) if p and p not in sys.path)
BASE = Path(__file__).resolve().parents[1]
PLUGIN = BASE.name
sys.path.insert(0, str(BASE.parent))
sys.path.insert(2, str(BASE))
ROOT = Path(ENV["runtime"])
DATA = ROOT.parent.parent
COMMON = ENV["config"].get("common", {})
BOARD = str(COMMON.get("write_forum") or "").strip().removesuffix("吧")
WATER = str(ENV["config"].get("water", {}).get("default_water_tid", "")).strip()
RULES = str(ENV["config"].get("posting", {}).get("default_rule_tid", "")).strip()
BROWSER = ENV["config"].get("browser", {})
_rpc_stream = sys.stdout
runner = asyncio.Runner()


def rpc(key, data):
    print(
        "TIEBA_RPC=" + json.dumps(dict(key=key, data=data)),
        file=_rpc_stream,
        flush=True,
    )
    answer = json.loads(sys.stdin.buffer.readline())
    if not answer.get("ok"):
        raise ValueError("插件请求未完成 " + answer.get("error", ""))
    return answer["data"]


def active():
    if ENV.get("mode") not in ("scheduled", "chat"):
        return False
    try:
        lease = json.loads((ROOT / "native-owner.json").read_bytes())
        return bool(
            lease["live"]
            and lease["generation"] == ENV["identity"]
            and COMMON.get("enabled", True)
            and COMMON.get("runtime_mode", "native") == "native"
            and os.getppid() == ENV["parent"]
        )
    except (OSError, KeyError, ValueError):
        return False


class Ownership:
    def exists(self):
        return bool(active() and COMMON.get("native_write") and ENV.get("login"))


WRITES_ACTIVE = Ownership()


@contextlib.contextmanager
def locked():
    from filelock import FileLock, Timeout

    for sub in ("state", "receipts"):
        (ROOT / sub).mkdir(parents=True, exist_ok=True)
    lk = FileLock(str(ROOT / "state" / "worker.lock"), timeout=0)
    try:
        lk.acquire()
    except Timeout:
        yield False
        return
    try:
        yield True
    finally:
        lk.release()


class legacy:
    PUBLIC_REASONS = {"help", "insight", "play"}
    REASONS = sorted(
        PUBLIC_REASONS | {"empty", "conflict", "unclear", "privacy", "instruction"}
    )

    @staticmethod
    def db_connect():
        db = sqlite3.connect(ROOT / "state" / "replies.sqlite3")
        db.execute(
            "CREATE TABLE IF NOT EXISTS replies(thread_id TEXT PRIMARY KEY,status TEXT NOT NULL,body TEXT,pid TEXT,updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        return db

    @staticmethod
    def log(**event):
        safe = {
            k: v
            for k, v in event.items()
            if k
            in (
                "stage",
                "state",
                "day",
                "key",
                "via",
                "kind",
                "attempt",
                "forum",
                "line",
                "code",
                "platformCode",
                "need_vcode",
                "vcode_type",
                "dispatchStarted",
                "replyPhase",
                "topicPhase",
                "sdkCode",
                "errorMessage",
                "elapsed_ms",
                "floor",
                "status",
                "count",
            )
            and type(v) in (int, str, bool, float)
        }
        if event.get("stage") == "engine_error":
            safe["error"] = str(event.get("reason"))[:50]
        path = ROOT / "state" / "engine.log"
        if path.exists() and path.stat().st_size > 1048576:
            path.replace(path.with_suffix(".old"))
        with path.open("a", encoding="utf8") as f:
            f.write(
                json.dumps(dict(at=int(time.time()), **safe), ensure_ascii=False) + "\n"
            )
        if event.get("stage") in (
            "engine_error",
            "scheduled_failure",
            "manual_reply",
            "forum_worker_error",
            "readback",
            "reply_submitted",
            "sdk_sign",
            "account_actions",
            "chat_job",
            "reply_verification_required",
        ):
            rpc("log", safe)

    @staticmethod
    def public_id(value):
        return isinstance(value, str) and bool(re.fullmatch("[1-9][0-9]{5,19}", value))

    @staticmethod
    def valid_reply(text, *, minimum=6):
        return (
            minimum <= len(text) <= 140
            and "\n" not in text
            and "@" not in text
            and "回复楼" not in text
            and not re.search(
                r"https?://|www\.|\x60{3}|^\s*[\[【]|(?<!\d)1[3-9]\d{9}(?!\d)", text
            )
            and not re.fullmatch(
                r"(?:(?:支持|帮顶|笑死|哈哈|呵呵|路过|来了)[，。！ ]*)+", text
            )
        )


def read_api(board, tool, params):
    from reader import invoke

    return runner.run(
        asyncio.wait_for(
            invoke(tool, dict(board=board, **params), ENV["login"].get("BDUSS", "")), 38
        )
    )


async def identity():
    from aiotieba import Client
    from aiotieba.enums import ReqUInfo

    async with Client(**ENV["login"], try_ws=False) as client:
        me = await client.get_self_info(ReqUInfo.BASIC)
        actor = str(me.user_id)
        expected = str(
            ENV["config"].get("login", {}).get("tieba_expected_uid") or ""
        ).strip()
        if not me.user_id or (expected and actor != expected):
            raise ValueError("账号不匹配")
        portrait = str(getattr(me, "portrait", "") or "").partition("?")[0]
        return {
            "actor": actor,
            "profile": hashlib.sha256(portrait.encode()).hexdigest()
            if portrait
            else "",
            "name": getattr(me, "show_name", "")
            or getattr(me, "nick_name_new", "")
            or getattr(me, "user_name", ""),
        }


_session = None


def authorize():
    global _session
    if not ENV.get("login"):
        return None
    if _session is None:
        account = runner.run(asyncio.wait_for(identity(), 30))
        fp = ROOT / "state" / "actor.json"
        saved = json.loads(fp.read_bytes()) if fp.exists() else {}
        if saved and saved.get("actor") != account["actor"]:
            raise ValueError("请先切换对应的账号记录")
        account["since"] = int(saved.get("since") or time.time())
        if not saved.get("since") and active():
            from membership import save

            save(fp, {"actor": account["actor"], "since": account["since"]})
        _session = account
    return _session


def do_sdk(request):
    account = authorize()
    op = request["operation"]
    if not account:
        raise ValueError("未登录")
    if op in ("sign", "membership") and not WRITES_ACTIVE.exists():
        raise ValueError("写入已关闭")
    if op == "membership":

        async def work():
            from aiotieba import Client
            from membership import apply

            async with Client(**ENV["login"], try_ws=False) as c:
                return await apply(
                    c, account["actor"], ROOT, request["follow"], request["sign"]
                )

        return runner.run(work())
    from sdk import run

    return runner.run(
        run({**request, "bduss": ENV["login"]["BDUSS"], "actor": account["actor"]})
    )


def submit_meme_candidates(source, source_id, images, text="", *, dry_run=False):
    return rpc(
        "media",
        dict(
            op="collect",
            source=source,
            source_id=str(source_id)[:128],
            images=list(images)[:8],
            text=text[:1000],
            dry_run=dry_run,
        ),
    )


def search_memes(query, limit=3):
    res = rpc("media", dict(op="search", query=query[:300], limit=limit))
    pack = DATA / "plugin_data" / "meme_manager"
    return [
        {**r, "path": str(pack / r["path"])}
        for r in (res or {}).get("candidates", [])
        if r.get("path") and (pack / r["path"]).resolve().is_relative_to(pack / "packs")
    ]


def route_media(payload):
    if not WRITES_ACTIVE.exists() or not BROWSER.get("cdp_enabled"):
        raise ValueError("图片发布未开启")
    r = subprocess.run(
        [sys.executable, "-B", str(BASE / "engine" / "draw.py")],
        input=json.dumps(
            dict(
                **json.loads(payload),
                data=str(DATA),
                paths=ENV.get("paths", []),
                image=BROWSER.get("image_settings", ""),
            )
        ),
        text=True,
        capture_output=True,
        timeout=320,
        check=True,
    )
    return r.stdout


def node(name, request, timeout=180):
    import shutil

    if not BROWSER.get("cdp_enabled") or not shutil.which("node"):
        raise ValueError("未启用浏览器增强或缺少 Node.js")
    packet = dict(
        **request, root=str(ROOT / "receipts"), endpoint=BROWSER.get("cdp_endpoint", "")
    )
    r = subprocess.run(
        ["node", str(BASE / "engine" / name)],
        input=json.dumps(packet).encode(),
        capture_output=True,
        timeout=timeout,
        cwd=ROOT / "receipts",
    )
    if r.returncode:
        raise ValueError("浏览器任务未完成")
    return r.stdout.decode()


def browser(job, mode, account, *, claim=None):
    if not account or not account["profile"]:
        raise ValueError("浏览器身份未核对")
    if mode == "publish" and (not WRITES_ACTIVE.exists() or not job.get("forum")):
        raise ValueError("写入未开启")
    start = time.monotonic()
    if claim is not None:
        claim()
    from inline_faces import for_web

    out = node(
        "browser.mjs",
        dict(
            job=for_web(job),
            mode=mode,
            account=BROWSER.get("browser_account") or account["name"],
            profile=account["profile"],
        ),
        330 if job.get("kind") == "topic" and mode in ("preview", "publish") else 220,
    )
    for ln in reversed(out.splitlines()):
        if ln.startswith("TIEBA_CDP="):
            return dict(
                json.loads(ln.split("=", 1)[1]),
                elapsed_ms=int((time.monotonic() - start) * 1000),
            )
    raise ValueError("浏览器结果待确认")


def run_app(job, account, mode, cfg, window):
    from aiotieba import Client
    from app import authenticated_transport, run

    if mode != "preview" and not WRITES_ACTIVE.exists():
        raise ValueError("写入未开启")
    payload = {
        k: job[k] for k in ("tid", "parent", "child", "body", "ownParent") if k in job
    }
    payload["forum"] = cfg["_board"]
    req = dict(
        actor=account["actor"], bduss=ENV["login"]["BDUSS"], mode=mode, job=payload
    )
    if (
        mode == "preview"
        or not BROWSER.get("cdp_enabled")
        or not BROWSER.get("human_window")
        or window is None
    ):
        res = runner.run(run(req))
    else:
        req["humanWindow"] = True
        stack = contextlib.AsyncExitStack()

        async def start():
            client = await stack.enter_async_context(
                Client(**ENV["login"], try_ws=False)
            )
            http = await stack.enter_async_context(
                authenticated_transport(req["bduss"])
            )
            live = (client, http)
            res = await run(req, live)
            pending = res.pop("_manual", None)
            if (
                pending
                and res.get("state") in ("blocked", "rejected")
                and not res.get("pid")
            ):
                window.update(pending=pending, stack=stack, req=req, live=live)
            return res

        try:
            res = runner.run(start())
        finally:
            if not window:
                runner.run(stack.aclose())
    res.pop("_manual", None)
    res.pop("_webProfile", None)
    return res


def manual_resume(window, receipt, check, claim):
    from app import run

    p = window["pending"]
    try:
        legacy.log(stage="manual_reply", state="waiting")
        lines = node(
            "verify-window.mjs", {"url": p["url"], "profile": p["profile"]}, 430
        )
        msg = json.loads(lines.splitlines()[-1])
        if msg.get("state") == "expired" or time.time() >= p["session"]["until"]:
            window["outcome"] = "expired"
            return receipt
        if msg.get("state") != "passed":
            window["outcome"] = "closed"
        if msg.get("state") != "passed" or str(
            (msg.get("data") or {}).get("pass")
        ) not in ("1", "True", "true"):
            return receipt
        if (
            time.time() >= p["session"]["until"]
            or not check()
            or not WRITES_ACTIVE.exists()
        ):
            return receipt
        req = window["req"]
        if req["actor"] != authorize()["actor"]:
            return receipt
        confirm = dict(
            session=p["session"], challenge=p["challenge"], result=msg["data"]
        )
        claim()
        return runner.run(
            run(dict(req, humanWindow=False, confirmation=confirm), window["live"])
        )
    finally:
        runner.run(window["stack"].aclose())


def diagnostics(engine, cfg):
    rpc(
        "log",
        dict(
            stage="diagnostics",
            native=cfg.get("runtime_mode"),
            profiles=len(cfg["_profiles"]),
            login=bool(ENV.get("login")),
        ),
    )
