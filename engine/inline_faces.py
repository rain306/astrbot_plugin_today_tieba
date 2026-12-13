"""Tieba inline expressions. Pictures always remain separate attachments."""

import hashlib
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import httpx

# User-facing names, with short ambiguity cues for the drafting model.
FACES = {
    "滑稽": "反串、自嘲",
    "喷": "出乎意料",
    "笑尿": "绷不住",
    "太开心": "真开心",
    "你懂的": "心照不宣",
    "嘿嘿嘿": "小得意",
    "吐舌": "调皮",
    "汗": "尴尬",
    "疑问": "没看懂",
    "泪": "委屈或共情",
    "惊讶": "意外",
    "真棒": "认可",
    "委屈": "装可怜",
    "花心": "喜欢",
    "怒": "佯怒",
    "不高兴": "小情绪",
    "呵呵": "冷幽默",
    "哈哈": "轻松打趣",
    "心碎": "失落",
    "乖": "卖乖",
}
IDS = dict(
    zip(
        FACES,
        [
            "image_emoticon" + str(n)
            for n in [
                25,
                33,
                72,
                24,
                68,
                88,
                3,
                8,
                15,
                9,
                32,
                13,
                19,
                20,
                6,
                12,
                "",
                2,
                35,
                28,
            ]
        ],
        strict=True,
    )
)


def for_web(job):
    if job.get("kind") not in ("ordinary", "followup"):
        return job
    body = job["body"]
    names = TOKEN.findall(body)
    if not names:
        return job
    return {
        **job,
        "body": TOKEN.sub("", body).strip(),
        "inlineFaces": [dict(name=n, id=IDS[n]) for n in names],
    }


TOKEN = re.compile(r"#\(([^()\r\n]{1,32})\)")
UNICODE = re.compile(
    r"(?:[0-9#*]\ufe0f?\u20e3|[\U0001f000-\U0001faff\u2600-\u27bf\u2300-\u23ff\u2b50\u2b55]\ufe0f?[\U0001f3fb-\U0001f3ff]?(?:\u200d[\U0001f000-\U0001faff\u2600-\u27bf\u2640\u2642]\ufe0f?[\U0001f3fb-\U0001f3ff]?)*)"
)
RAW = re.compile(r"\[?#?image_emoticon\d*\]?|\[#?表情[:：]?.*?\]", re.I)


def allowed(cfg, nested):
    return cfg.get("inline_enabled", True) and (
        not nested or cfg.get("inline_nested", True)
    )


def recent(root, board, depth):
    p = Path(root) / "state" / "replies.sqlite3"
    if not depth or not p.is_file():
        return []
    try:
        with closing(
            sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=0.15)
        ) as db:
            rows = db.execute(
                """SELECT json_extract(job,'$.body'),json_extract(job,'$.meme_caption')
                FROM jobs_v2 WHERE status='verified' AND kind IN ('ordinary','followup')
                AND json_extract(job,'$.forum')=? ORDER BY created DESC LIMIT ?""",
                (board, min(30, max(0, int(depth)))),
            )
            result = []
            for text, caption in rows:
                glyphs = TOKEN.findall(text or "") + UNICODE.findall(text or "")
                if caption:
                    glyphs.append("图片：" + caption[:45])
                result.append("、".join(glyphs) or "纯文字")
            return result
    except (ValueError, sqlite3.Error):
        return []


def instructions(cfg, nested, root, board, material, image):
    inline = allowed(cfg, nested)
    native = inline and cfg.get("inline_native", True)
    unicode = inline and cfg.get("inline_unicode", True)
    images = (
        not image
        and cfg.get("reply_meme_enabled")
        and cfg.get("use_meme_manager")
        and cfg.get("cdp_enabled")
    )
    guide = "\n" + str(
        cfg.get("inline_prompt")
        or "按当前人格、吧规和对话语境决定是否用表情。纯文字能接住就收。"
    )
    guide += "\n只允许以下表情形式，禁止输出其他标记或编号。"
    if native:
        guide += "贴吧原生写成 #(名称)，例如 #(滑稽)，只在句末用，按需选用。"
        material["可用贴吧表情"] = FACES
    if unicode:
        guide += "可直接写 Unicode Emoji。"
    if native and unicode and cfg.get("inline_prefer_native", True):
        guide += "同样的语气优先选贴吧原生。"
    if not native and not unicode:
        guide += "不使用任何行内表情。"
    if images:
        guide += "如果另配一张图片表情包能补足笑点，在整条末尾追加【配图】供检索，没图时正文也须成立。"
        guide += (
            "可与行内表情并用。"
            if cfg.get("inline_mix", True)
            else "使用图片时不要加行内表情。"
        )
    if inline or images:
        history = recent(root, board, cfg.get("inline_recent", 6))
        if history:
            material["同吧近期表情，最新在前，仅供避免重复"] = history
    return guide


def decode(raw, cfg, nested):
    raw = raw.strip()
    want = raw.endswith("【配图】")
    text = raw.replace("【配图】", "").strip()
    enabled = allowed(cfg, nested)
    names = (
        [s for s in TOKEN.findall(text) if s in FACES]
        if enabled and cfg.get("inline_native", True)
        else []
    )
    text = RAW.sub("", TOKEN.sub("", text)).strip()
    if not enabled or not cfg.get("inline_unicode", True):
        text = UNICODE.sub("", text).strip()
    if (
        "#(" in text
        or "＃(" in text
        or "【配图" in text
        or not UNICODE.sub("", text).strip()
    ):
        return "", False
    full = text + "".join("#(" + n + ")" for n in names)
    if len(full.encode("utf-16-le")) > 280:
        full = text
    if not cfg.get("inline_mix", True) and (TOKEN.search(full) or UNICODE.search(full)):
        want = False
    return full, want


def fragments(post):
    return [
        dict(name=str(m.desc), id=str(m.id))
        for m in getattr(getattr(post, "contents", None), "emojis", ())
    ]


def matches(body, row):
    names = TOKEN.findall(body)
    observed = row.get("inline_faces") or []
    if names != [item.get("name") for item in observed]:
        return False
    if not all(IDS.get(item.get("name")) == item.get("id") for item in observed):
        return False
    return row["text"].strip() == TOKEN.sub("", body).strip()


def original_matches(url, digest):
    """One bounded, unauthenticated read from the SDK original's CDN."""
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        return False
    try:
        u = urlsplit(url)
        if (
            u.scheme != "https"
            or u.netloc != "tiebapic.baidu.com"
            or not u.path.startswith("/forum/")
            or u.fragment
            or len(url) > 2048
        ):
            return False
        h = hashlib.sha256()
        size = 0
        with httpx.stream(
            "GET",
            url,
            headers={"Referer": "https://tieba.baidu.com/"},
            timeout=6,
            follow_redirects=False,
            trust_env=False,
        ) as r:
            if r.status_code != 200 or not r.headers.get(
                "content-type", ""
            ).lower().startswith("image/"):
                return False
            for chunk in r.iter_raw():
                size += len(chunk)
                if size > 5 * 1024 * 1024:
                    return False
                h.update(chunk)
        return size > 0 and h.hexdigest() == digest
    except (ValueError, OSError, httpx.HTTPError):
        return False
