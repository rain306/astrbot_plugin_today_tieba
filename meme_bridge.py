"""Read-only browse integration for the existing meme manager."""

import asyncio
import json
import re
import tempfile
import time
from importlib import import_module
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import aiohttp
from astrbot.api import logger
from astrbot.api.message_components import Image


def adapter(context):
    slot = context.get_registered_star("meme_manager")
    plugin = getattr(slot, "star_cls", None)
    if (
        plugin is None
        or not getattr(slot, "activated", False)
        or not hasattr(plugin, "auto_collect_manager")
    ):
        return None
    return BrowseMemeBridge(plugin)


TIEBA_HOSTS = {
    "tiebapic.baidu.com",
    "imgsa.baidu.com",
    "imgsrc.baidu.com",
    "tbimg.baidu.com",
    "gss0.baidu.com",
}
BILI_HOSTS = {"i0.hdslb.com", "i1.hdslb.com", "i2.hdslb.com"}
MEME_WORDS = re.compile(
    r"\u8868\u60c5\u5305|\u6597\u56fe|\u53cd\u5e94\u56fe|\u52a8\u56fe|\u5b58\u56fe|\u5077\u56fe|reaction image|sticker|meme",
    re.I,
)
MAX_BYTES = 5 * 1024 * 1024
MAX_REQUEST = 8192


def eligible_image(source, value):
    image = value if isinstance(value, dict) else {"url": value}
    raw = image.get("url") or image.get("src")
    if not isinstance(raw, str) or len(raw) > 800:
        return None
    try:
        raw = "https:" + raw if raw.startswith("//") else raw
        url = urlsplit(raw)
        if url.scheme not in {"http", "https"} or url.netloc != url.hostname:
            return None
    except ValueError:
        return None
    path = url.path.split("@", 1)[0]
    hosts = TIEBA_HOSTS if source == "tieba" else BILI_HOSTS
    if url.hostname not in hosts or not re.search(
        r"\.(jpe?g|png|gif|webp)$", path, re.I
    ):
        return None
    if source == "bilibili" and not path.startswith(
        ("/bfs/new_dyn/", "/bfs/album/", "/bfs/comment/")
    ):
        return None
    if source == "tieba" and not re.search(r"/(?:forum|pic|sign)/", path):
        return None
    # Tieba may return its own placeholder with HTTP 200 if this signed query is removed.
    query = url.query if source == "tieba" else ""
    return urlunsplit(("https", url.netloc, path, query, ""))


class BrowseMemeBridge:
    def __init__(self, plugin):
        self.plugin = plugin
        self.pkg = type(plugin).__module__.rsplit(".", 1)[0]
        self.root = Path(import_module(self.pkg + ".config").PLUGIN_DATA_DIR)
        self.temp = Path(
            import_module(self.pkg + ".backend.auto_collect").AUTO_COLLECT_TEMP_DIR
        )
        self.socket = self.root / "browse-meme.sock"
        self.server = None
        self.lock = asyncio.Lock()
        self.next_intake = {}
        self.seen_urls = {}
        self.tasks = set()

    async def start(self):
        if self.server is not None:
            return
        if self.socket.is_socket():
            try:
                _, wr = await asyncio.wait_for(
                    asyncio.open_unix_connection(self.socket), 1
                )
            except ConnectionRefusedError:
                self.socket.unlink(missing_ok=True)
            else:
                wr.close()
                return
        self.server = await asyncio.start_unix_server(
            self.handle, path=self.socket, limit=MAX_REQUEST
        )
        self.socket.chmod(0o600)
        self.inode = self.socket.stat().st_ino

    async def close(self):
        if self.server is None:
            return
        self.server.close()
        await self.server.wait_closed()
        self.server = None
        if self.socket.is_socket() and self.inode == self.socket.stat().st_ino:
            self.socket.unlink(missing_ok=True)
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        try:
            raw = await asyncio.wait_for(reader.readline(), 3)
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                return
            if payload.get("op") == "collect":
                result = await self.collect(payload)
            elif payload.get("op") == "search":
                result = await asyncio.wait_for(self.search(payload), 12)
            elif payload.get("op") == "status":
                manager = self.plugin.auto_collect_manager
                pack = (
                    manager.target_pack_id
                    or self.plugin._resolve_runtime_pack_context().get("pack_id")
                )
                result = {
                    "ready": manager._ready,
                    "manual_review": manager.manual_review,
                    "pack_id": pack,
                }
            else:
                result = {"status": "invalid_operation"}
            writer.write(json.dumps(result, ensure_ascii=False).encode() + b"\n")
            await writer.drain()
        except (ValueError, TimeoutError, asyncio.TimeoutError, OSError):
            pass
        except Exception:
            logger.exception("Browse meme request failed")
        finally:
            writer.close()
            self.tasks.discard(task)

    async def collect(self, payload):
        source = payload.get("source")
        source_id = payload.get("source_id")
        images = payload.get("images")
        if (
            source not in ("tieba", "bilibili")
            or not isinstance(source_id, str)
            or not re.fullmatch(r"[A-Za-z0-9:_-]{1,128}", source_id)
            or not isinstance(images, list)
        ):
            return {"status": "invalid_input"}
        priority_by_url = {}
        for value in images[:8]:
            url = eligible_image(source, value)
            if url is None:
                continue
            image_text = ""
            if isinstance(value, dict):
                image_text = " ".join(
                    str(value.get(key) or "")[:120]
                    for key in ("alt", "title", "caption")
                )
            key = url.split("?", 1)[0]
            priority = (
                bool(MEME_WORDS.search(image_text)),
                key.lower().endswith(".gif"),
            )
            if key not in priority_by_url or priority > priority_by_url[key][0]:
                priority_by_url[key] = (priority, url)
        candidates = sorted(
            priority_by_url.values(), key=lambda value: value[0], reverse=True
        )[:2]
        candidates = [url for _, url in candidates]
        if payload.get("dry_run") is True:
            return {"status": "dry_run", "eligible": len(candidates)}
        if not candidates:
            return {"status": "no_candidate"}
        manager = self.plugin.auto_collect_manager
        if not (manager.enabled and manager._ready):
            return {"status": "disabled"}
        if self.lock.locked():
            return {"status": "busy"}
        async with self.lock:
            if not manager._daily_call_available() or manager.queue.qsize() >= 5:
                return {"status": "limited"}
            now = time.monotonic()
            candidates = [
                url
                for url in candidates
                if now >= self.seen_urls.get(url.split("?", 1)[0], 0)
            ]
            if not candidates:
                return {"status": "duplicate_url"}
            if now < self.next_intake.get(source, 0):
                return {"status": "cooldown"}
            pack_id, categories = await manager.prepare_manual(None)
            self.seen_urls = {
                url: expires for url, expires in self.seen_urls.items() if expires > now
            }
            for url in candidates:
                try:
                    content = await self.download(source, url)
                except (
                    aiohttp.ClientError,
                    TimeoutError,
                    asyncio.TimeoutError,
                    ValueError,
                ):
                    continue
                self.temp.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=self.temp, delete=False) as store:
                    store.write(content)
                    store.flush()
                try:
                    accepted = await manager._snapshot_and_enqueue(
                        Image.fromFileSystem(store.name),
                        pack_id,
                        categories,
                        source,
                        source_id,
                        marked=False,
                        message_key=source + ":" + source_id,
                    )
                finally:
                    await asyncio.to_thread(Path(store.name).unlink, missing_ok=True)
                self.seen_urls[url.split("?", 1)[0]] = now + 3600
                if accepted:
                    self.next_intake[source] = now + 900
                    return {"status": "queued"}
        return {"status": "skipped"}

    async def download(self, source, url):
        referer = (
            "https://tieba.baidu.com/"
            if source == "tieba"
            else "https://www.bilibili.com/"
        )
        timeout = aiohttp.ClientTimeout(total=5)
        async with aiohttp.ClientSession(
            timeout=timeout, cookie_jar=aiohttp.DummyCookieJar()
        ) as session:
            async with session.get(
                url, allow_redirects=False, headers={"Referer": referer}
            ) as response:
                if response.status != 200 or not response.content_type.startswith(
                    "image/"
                ):
                    raise ValueError("Invalid image response")
                if (
                    response.content_length is not None
                    and response.content_length > MAX_BYTES
                ):
                    raise ValueError("Image too large")
                content = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    content.extend(chunk)
                    if len(content) > MAX_BYTES:
                        raise ValueError("Image too large")
                return bytes(content)

    async def search(self, payload):
        get_pack_paths = import_module(
            self.pkg + ".backend.packs.resolver"
        ).get_pack_paths
        index = import_module(self.pkg + ".backend.semantic.index")
        EmbeddingAdapter, index_is_ready, search_index = (
            index.EmbeddingAdapter,
            index.index_is_ready,
            index.search_index,
        )
        REVIEW_CATEGORY = import_module(
            self.pkg + ".backend.semantic.models"
        ).REVIEW_CATEGORY
        storage = import_module(self.pkg + ".backend.semantic.storage")
        load_metadata, safe_relative_path = (
            storage.load_metadata,
            storage.safe_relative_path,
        )
        query = payload.get("query")
        if (
            not self.plugin.semantic_enabled
            or not isinstance(query, str)
            or not query.strip()
        ):
            return {"candidates": []}
        limit = payload.get("limit", 3)
        limit = min(5, max(1, limit)) if isinstance(limit, int) else 3
        context = self.plugin._resolve_runtime_pack_context()
        candidates = []
        for pack_id in context.get("pack_ids", []):
            pack_dir = get_pack_paths(pack_id)["pack_dir"]
            metadata = await asyncio.to_thread(load_metadata, pack_dir)
            if not metadata.get("images"):
                continue
            try:
                embedding = EmbeddingAdapter(
                    self.plugin._resolve_embedding_provider(pack_id)
                )
            except (ValueError, TypeError, AttributeError, RuntimeError):
                continue
            ready = await asyncio.to_thread(
                index_is_ready,
                self.root,
                pack_id,
                metadata,
                embedding.provider_id,
                embedding.model_name,
                embedding.dimension,
                allow_partial=True,
            )
            if not ready:
                continue
            found = await search_index(
                self.root,
                pack_id,
                query.strip()[:300],
                embedding,
                metadata,
                top_k=limit,
                min_score=self.plugin.semantic_min_score,
                pack_dir=pack_dir,
            )
            for item in found:
                record = metadata["images"].get(item["entry_id"], {})
                path = safe_relative_path(pack_dir, record.get("relative_path", ""))
                if path and path.is_file() and item["category"] != REVIEW_CATEGORY:
                    candidates.append(
                        {
                            "id": item["id"],
                            "pack_id": pack_id,
                            "path": str(path.relative_to(self.root)),
                            "caption": item["caption"],
                            "category": item["category"],
                            "score": item["score"],
                        }
                    )
        candidates.sort(key=lambda item: item["score"], reverse=True)
        return {"candidates": candidates[:limit]}


class Integration:
    def __init__(self, owner):
        self.owner = owner
        self.current = None
        self.monitor = None

    async def update(self):
        if not self.owner.config.get("use_meme_manager"):
            return
        slot = self.owner.context.get_registered_star("meme_manager")
        plugin = (
            getattr(slot, "star_cls", None)
            if getattr(slot, "activated", False)
            else None
        )
        if self.current and self.current.plugin is not plugin:
            await self.current.close()
            self.current = None
        if plugin and self.current is None:
            self.current = adapter(self.owner.context)
        if (
            self.current
            and not self.owner.reader
            and not getattr(self.owner, "coordinator", None)
            and hasattr(asyncio, "start_unix_server")
        ):
            await self.current.start()

    async def run(self):
        while True:
            try:
                await self.update()
            except Exception as exc:
                logger.warning("表情联动暂不可用 %s", type(exc).__name__)
                await asyncio.sleep(45)
            await asyncio.sleep(4)

    async def close(self):
        if self.monitor:
            self.monitor.cancel()
            await asyncio.gather(self.monitor, return_exceptions=True)
        if self.current:
            await self.current.close()
