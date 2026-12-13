"""Model and persona selection. Resolve IDs at runtime, never persist a fallback."""

import re


def levels(model):
    name = str(model).lower().split("/")[-1]
    base = ["low", "medium", "high"]
    if name.startswith(
        ("gpt-6.1-sol", "gpt-6-astra", "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.3-")
    ):
        return [*base, "xhigh", "max"]
    if name.startswith(("gpt-6-luna", "gpt-6.1-terra", "gpt-6-sol")):
        return ["none", *base, "xhigh", "max"]
    if name.startswith(("gpt-5.2", "gpt-5.3", "gpt-5.4", "gpt-5.5")):
        if "pro" in name:
            return ["medium", "high", "xhigh"]
        if "codex" in name:
            return [*base, "xhigh"]
        return ["none", *base, "xhigh"]
    if name.startswith("gpt-5.1"):
        return ["none", *base]
    if re.match(r"gpt-5(?:$|-(?:mini|nano|20))", name):
        return ["minimal", *base]
    if name.startswith(("o1", "o3", "o4")) and "pro" not in name:
        return base
    return []


async def selected(ctx, cfg):
    name = str(cfg.get("persona_id") or "").strip()
    if not name:
        return await ctx.persona_manager.get_default_persona_v3()
    result = ctx.persona_manager.get_persona_v3_by_id(name)
    if not result or result.get("name") != name:
        raise ValueError("所选人格不可用")
    return result


def default_prompts(config, schema):
    resolved = dict(config)
    for section, s in schema.items():
        items = s.get("items", {})
        if not items:
            continue
        row = dict(config.get(section) or {})
        for k, f in items.items():
            if f.get("placeholder") and not str(row.get(k) or "").strip():
                if (
                    f.get("default") == ""
                    and f["placeholder"] != "沿用内置任务说明与当前人格"
                ):
                    row[k] = f["placeholder"]
        resolved[section] = row
    return resolved


def ident(p):
    try:
        return str(p.meta().id)
    except Exception:
        return str(getattr(p, "provider_config", {}).get("id") or "")


def model_name(p):
    value = ""
    try:
        value = p.get_model()
    except (AttributeError, KeyError, RuntimeError, TypeError, NotImplementedError):
        pass
    return str(value or getattr(p, "provider_config", {}).get("model") or "")


def media_defaults(ctx, main):
    from contextlib import suppress

    stt = embedding = vision = ""
    with suppress(Exception):
        stt = ident(ctx.get_using_stt_provider())
    with suppress(Exception):
        stt = stt or next(
            (ident(p) for p in ctx.get_all_stt_providers() if ident(p)), ""
        )
    with suppress(Exception):
        embedding = next(
            (ident(p) for p in ctx.get_all_embedding_providers() if ident(p)), ""
        )
    with suppress(Exception):
        providers = ctx.get_all_providers()
        available = [
            ident(p)
            for p in providers
            if "image" in str(p.provider_config.get("modalities", "")).lower()
            or p.provider_config.get("support_image") is True
            or re.search(
                r"(^|/)(gpt-[456]|qwen.*vl|gemini-|claude-)", model_name(p), re.I
            )
        ]
        vision = main if main in available else next(iter(available), main)
    return dict(
        bili_audio_provider=stt,
        recall_provider=embedding,
        bili_vision_provider=vision,
        vision_provider=vision,
    )
