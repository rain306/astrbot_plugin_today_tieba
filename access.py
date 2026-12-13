"""Credential references are local to the plugin. Never log their contents."""

import json
import os
import re
from pathlib import Path


def credential(cfg, platform, root):
    key = platform + "_credential"
    value = str(cfg.get(key, "") or "").strip()
    if not value:
        return ""
    if value.startswith("env:"):
        var = value[4:]
        if not re.fullmatch("ASTRBOT_" + platform.upper() + "_[A-Z0-9_]{1,48}", var):
            raise ValueError("credential name")
        secret = os.environ.get(var, "").strip()
    else:
        if not re.fullmatch("[A-Za-z0-9_-]{1,62}(?:[.]json|[.]txt)?", value):
            raise ValueError("credential file")
        p = Path(root) / value
        if p.is_symlink() or p.resolve().parent != Path(root).resolve():
            raise ValueError("credential location")
        with p.open(encoding="utf-8-sig") as f:
            secret = f.read(8193).strip()
    if not secret or len(secret) > 8192:
        raise ValueError("credential unavailable")
    return secret


def fields(cfg, platform, root):
    raw = credential(cfg, platform, root)
    if not raw:
        return {}
    info = json.loads(raw)
    if not isinstance(info, dict):
        raise ValueError("credential schema")
    keys = {
        "tieba": {"BDUSS", "STOKEN"},
        "bili": {"sessdata", "bili_jct", "buvid3", "buvid4", "dedeuserid"},
    }
    result = {
        k: v.strip()
        for k, v in info.items()
        if k in keys[platform] and isinstance(v, str) and v.strip()
    }
    if not result.get("BDUSS" if platform == "tieba" else "sessdata"):
        raise ValueError("credential field")
    if any(not re.fullmatch(r"[!-~]+", v) or ";" in v for v in result.values()):
        raise ValueError("invalid credential")
    return result
