"""Plugin-owned dispatch. Only the parent has access to AstrBot providers."""

import asyncio
import contextlib
import json
import os
import sys
import time
from pathlib import Path

from astrbot.api import logger

from .access import fields


class Coordinator:
    def __init__(self, plugin):
        self.p = plugin
        self.wake = asyncio.Event()
        self.path = plugin.runtime
        self.code = Path(__file__).parent / "engine"
        self.task = None
        self.process = None
        self.worker_fault = None
        self.generation = os.urandom(16).hex()

    def lease(self, live):
        from .membership import save

        save(
            self.path / "native-owner.json",
            dict(live=live, generation=self.generation, at=time.time()),
        )

    async def model(self, r):
        from jsonschema import validate

        ctx = self.p.context
        provider = (
            await ctx.provider_manager.get_provider_by_id(r["provider"])
            if r.get("provider")
            else await ctx.get_using_provider_async()
        )
        if not provider:
            raise ValueError("missing provider")
        decision = r["purpose"] == "decision"
        pictures = r.get("image_urls") or []
        typ = provider.provider_config.get("type")
        system = r["system"]
        if typ == "openai_responses" and hasattr(provider, "client"):
            extras = {}
            if decision:
                from .routes import levels

                if r.get("effort") in levels(provider.get_model()):
                    extras["reasoning"] = {"effort": r["effort"]}
                extras["text"] = {
                    "format": {
                        "type": "json_schema",
                        "name": "tieba_task",
                        "strict": True,
                        "schema": r["schema"],
                    }
                }
            material = (
                [
                    {"type": "input_text", "text": r["prompt"]},
                    *[{"type": "input_image", "image_url": v} for v in pictures],
                ]
                if pictures
                else r["prompt"]
            )
            answer = await provider.client.responses.create(
                model=provider.get_model(),
                store=False,
                max_output_tokens=1500 if decision else 650,
                input=[
                    dict(role="developer", content=system),
                    dict(role="user", content=material),
                ],
                timeout=60,
                **extras,
            )
            if answer.status != "completed":
                raise ValueError("incomplete")
            value = answer.output_text
        else:
            if decision:
                system += "\n仅返回符合此 JSON Schema 的对象。\n" + json.dumps(
                    r["schema"], ensure_ascii=False
                )
            kw = dict(
                prompt=r["prompt"], system_prompt=system, contexts=[], func_tool=None
            )
            if pictures:
                kw["image_urls"] = pictures
            answer = await provider.text_chat(**kw)
            value = answer.completion_text
        if not value or not value.strip():
            raise ValueError("empty answer")
        value = value.strip()
        if decision:
            validate(json.loads(value), r["schema"])
        return value

    async def request(self, key, r):
        ctx = self.p.context
        if key == "model":
            return await self.model(r)
        if key == "persona":
            from .routes import selected

            v = await selected(ctx, self.p.config)
            return {k: v.get(k) for k in ("name", "prompt", "begin_dialogs")}
        if key == "shared":
            if not self.p.config.get("use_shared_learning", True):
                return {}
            s = ctx.get_registered_star("astrbot_plugin_today_learning")
            if not s or not s.activated:
                return {}
            if r.get("turn_examples"):
                fn = getattr(s.star_cls, "tieba_examples", None)
                return await fn(r) if fn else []
            if r.get("event"):
                return {
                    "stored": await s.star_cls.record_public_activity(
                        r["persona"], r["event"]
                    )
                }
            return await s.star_cls.public_context(r["persona"], r["text"], "tieba")
        if key == "vision":
            from .vision import describe

            return await describe(self.p, "tieba", r.get("images", []))
        if key == "media":
            if not self.p.config.get("use_meme_manager"):
                return {}
            m = getattr(self.p.media, "current", None)
            if not m:
                return {}
            if r.get("op") == "search":
                return await m.search(r)
            if r.get("op") == "collect":
                return await m.collect(r)
        if key == "log":
            logger.info("今日贴吧 %s", r)
            return True
        return {}

    def _worker_files(self):
        return fields(self.p.config, "tieba", self.path), str(self.path.resolve())

    async def run_child(self, mode="scheduled"):
        login, runtime = await asyncio.to_thread(self._worker_files)
        model = None
        with contextlib.suppress(ValueError, KeyError, RuntimeError):
            model = await self.p.context.get_using_provider_async()
        provider = model.meta().id if model else ""
        providers = {
            m.meta().id: m.get_model()
            for m in self.p.context.get_all_providers()
            if callable(getattr(m, "get_model", None))
        }
        start = dict(
            parent=os.getpid(),
            mode=mode,
            identity=self.generation,
            login=login,
            main=provider,
            providers=providers,
            config=self.p.resolved_config,
            runtime=runtime,
            paths=list(filter(None, sys.path)),
        )
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-B",
            "-u",
            str(self.code / "engine.py"),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=3000000,
        )
        self.process = child

        async def send(v):
            child.stdin.write(json.dumps(v, ensure_ascii=False).encode() + b"\n")
            await child.stdin.drain()

        try:
            await send(start)
            async with asyncio.timeout(1800):
                while line := await child.stdout.readline():
                    if not line.startswith(b"TIEBA_RPC="):
                        continue
                    msg = json.loads(line[10:])
                    try:
                        timeout = 85 if msg["key"] in ("model", "vision") else 20
                        value = await asyncio.wait_for(
                            self.request(msg["key"], msg["data"]), timeout
                        )
                        reply = dict(ok=True, data=value)
                        json.dumps(reply)
                    except Exception as exc:
                        reply = dict(ok=False, error=type(exc).__name__)
                        logger.warning(
                            "贴吧任务 %s 暂不可用 (%s)", msg["key"], type(exc).__name__
                        )
                    await send(reply)
                if await child.wait():
                    raise RuntimeError("engine unavailable")
        finally:
            if child.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    child.terminate()
                try:
                    await asyncio.wait_for(child.wait(), 5)
                except asyncio.TimeoutError:
                    child.kill()
                    await child.wait()
            self.process = None

    def _has_chat_job(self):
        return any((self.p.mailbox / "inbox").glob("*.json"))

    async def loop(self):
        self.lease(True)
        last = None
        while True:
            try:
                minute = int(time.time() // 60)
                ready = False
                if last == minute and not self.wake.is_set() and self.p.config.get("enabled", True):
                    ready = await asyncio.to_thread(self._has_chat_job)
                    minute = int(time.time() // 60)
                # Enqueues can wake the worker while its inbox is being checked.
                ready = ready or self.wake.is_set()
                self.wake.clear()
                if self.p.config.get("enabled", True) and (last != minute or ready):
                    mode = "scheduled" if last != minute else "chat"
                    last = minute
                    await self.run_child(mode)
                    if self.worker_fault and not self.worker_fault.get("resolved"):
                        self.worker_fault["resolved"] = int(time.time())
            except Exception as exc:
                self.worker_fault = {
                    "at": int(time.time()),
                    "error": type(exc).__name__,
                }
                logger.warning(
                    "贴吧内置任务暂停 (%s)，请检查登录配置及运行日志",
                    type(exc).__name__,
                )
            try:
                await asyncio.wait_for(self.wake.wait(), 15)
            except asyncio.TimeoutError:
                pass

    async def stop(self):
        self.lease(False)
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
