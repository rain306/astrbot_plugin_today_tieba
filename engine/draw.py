"""Generate a private forum attachment using the configured OpenAI image route."""
import asyncio
import base64
import io
import json
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

import aiohttp
from PIL import Image

payload=json.load(sys.stdin)
sys.path.extend(payload["paths"])
PLUGIN_DIR=Path(payload["data"])/"plugins"
sys.path.insert(0, str(PLUGIN_DIR))
import re
extension=payload.get('image')=='extension'
if extension:
    from astrbot_plugin_openai_image.image_guard import check_image
    from astrbot_plugin_openai_image.text_guard import check_text

DATA=Path(payload["data"])
DEST = DATA / "plugin_data" / "astrbot_plugin_today_tieba" / "generated-images"
MAX_ATTACHMENT = 5 * 1024 * 1024


async def draw(prompt, preview):
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 1200:
        return {"reason": "请给出不超过 1200 字的绘图描述。"}
    if extension:
        cfg_file = DATA / "config" / "openai_image_config.json"
    else:
        name=payload.get("image","")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}\.json",name):
            return {"reason":"请先配置绘图服务。"}
        cfg_file=DEST.parent/name
        if cfg_file.is_symlink():raise ValueError("invalid path")
    cfg = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
    key = str(cfg.get("api_key") or "").strip()
    if not key:
        return {"reason": "ChatGPT 生图入口暂未配置。"}
    passed, _ = await check_text(prompt) if extension else (True,None)
    if not passed:
        return {"reason": "绘图描述未通过检查。"}
    model = cfg.get("model") or "gpt-image-1"
    base = (cfg.get("base_url") or "https://api.openai.com/v1").rstrip("/")
    if not base.startswith("https://"):raise ValueError("HTTPS required")
    size = "1024x1024" if preview else cfg.get("default_size") or "1024x1024"
    if size not in {"1024x1024", "1024x1536", "1536x1024"}:
        if not base.startswith("https://"):raise ValueError("HTTPS required")
    size = "1024x1024"
    quality = str("low" if preview else cfg.get("default_quality") or "medium").strip().lower()
    if quality not in {"low", "medium", "high", "auto"}:
        quality = "medium"
    timeout = aiohttp.ClientTimeout(total=min(300, int(cfg.get("timeout") or 300)))
    request = {"model": model, "prompt": prompt.strip(), "size": size, "quality": quality,
               "n": 1, "output_format": "png"}
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(base + "/images/generations", json=request,
                                headers={"Authorization": "Bearer " + key}, proxy=cfg.get("proxy") or None,
                                allow_redirects=False) as response:
            if response.status != 200:
                return {"reason": f"ChatGPT 生图失败（HTTP {response.status}）。"}
            result = await response.json(content_type=None)
    encoded = result["data"][0]["b64_json"]
    blob = base64.b64decode(encoded, validate=True)
    with Image.open(io.BytesIO(blob)) as source:
        if source.format != "PNG":
            return {"reason": "ChatGPT 返回的不是可用的 PNG 图片。"}
        source.load()
        dimensions = source.size
        suffix = ".png"
        if len(blob) > MAX_ATTACHMENT:
            normalized = io.BytesIO()
            canvas = Image.new("RGB", source.size, "white")
            foreground = source.convert("RGBA")
            canvas.paste(foreground, mask=foreground.getchannel("A"))
            canvas.save(normalized, "JPEG", quality=90, optimize=True)
            blob, suffix = normalized.getvalue(), ".jpg"
    if not blob or len(blob) > MAX_ATTACHMENT:
        return {"reason": "图片超出贴吧附件的 5 MiB 上限。"}
    passed, _ = await check_image("base64://" + base64.b64encode(blob).decode()) if extension else (True,None)
    if not passed:
        return {"reason": "生成图未通过图片检查。"}
    DEST.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=DEST, suffix=suffix, prefix="draw-", delete=False) as file:
        file.write(blob)
        filename = Path(file.name).name
    return {"file": filename, "bytes": len(blob), "width": dimensions[0], "height": dimensions[1],
            "model": model, "quality": quality}


if __name__ == "__main__":
    try:

        result = asyncio.run(draw(payload["prompt"], payload.get("preview") is True))
    except (TimeoutError, aiohttp.ClientError):
        result = {"reason": "ChatGPT 生图请求未能完成。"}
    except (OSError, ValueError, KeyError, IndexError, TypeError, ImportError) as error:
        result = {"reason": f"ChatGPT 图片处理没有完成（{type(error).__name__}）。"}
    print("TIEBA_DRAW=" + json.dumps(result, ensure_ascii=False))

