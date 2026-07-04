"""LLM clients, best-model discovery, and vision JSON extraction."""

from __future__ import annotations

import base64
import json
from functools import lru_cache

from . import config


@lru_cache(maxsize=1)
def openai_client():
    from openai import OpenAI

    # explicit timeout + retries so a hung request fails fast (default is ~10 min,
    # which freezes threaded batch jobs); SDK retries transient/429 with backoff.
    return OpenAI(api_key=config.OPENAI_API_KEY, timeout=60.0, max_retries=3)


@lru_cache(maxsize=1)
def anthropic_client():
    import anthropic

    return anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY, timeout=60.0, max_retries=3)


def list_openai_models() -> list[str]:
    try:
        return sorted(m.id for m in openai_client().models.list().data)
    except Exception:
        return []


def list_anthropic_models() -> list[str]:
    try:
        return sorted(m.id for m in anthropic_client().models.list().data)
    except Exception:
        return []


def _pick(ids: list[str], prefs: list[str], avoid: list[str]) -> str | None:
    """Best model id: newest (reverse-sorted) match of the earliest-listed
    preference whose name avoids the `avoid` substrings."""
    for p in prefs:
        cands = [i for i in sorted(ids, reverse=True) if p in i]
        clean = [c for c in cands if not any(a in c for a in avoid)]
        if clean:
            return clean[0]
        if cands:
            return cands[0]
    return None


@lru_cache(maxsize=1)
def resolve_openai_vision_model() -> str:
    if config.OPENAI_VISION_MODEL:
        return config.OPENAI_VISION_MODEL
    ids = list_openai_models()
    # For OCR/transcription the flagship (non-reasoning) multimodal model is the
    # right "best": top accuracy, seconds/page. Reserve 'pro'/reasoning models
    # for the generation + verification stages where deliberation matters.
    picked = _pick(
        ids,
        prefs=["gpt-5.5", "gpt-5.4", "gpt-5.2", "gpt-5.1", "gpt-5", "gpt-4.1", "gpt-4o"],
        avoid=[
            "pro", "chat", "codex", "search", "mini", "nano",
            "audio", "realtime", "transcribe", "tts", "embedding",
        ],
    )
    return picked or "gpt-4o"


@lru_cache(maxsize=1)
def resolve_anthropic_vision_model() -> str:
    if config.ANTHROPIC_VISION_MODEL:
        return config.ANTHROPIC_VISION_MODEL
    ids = list_anthropic_models()
    picked = _pick(
        ids,
        prefs=["opus-4", "opus", "sonnet-4", "3-7-sonnet", "sonnet"],
        avoid=["haiku"],
    )
    return picked or "claude-3-5-sonnet-latest"


def encode_image(path) -> str:
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode()


def _chat_vision_fallback() -> str:
    """A chat/completions-compatible vision model (for models that only serve
    via the Responses API)."""
    ids = list_openai_models()
    return (
        _pick(
            ids,
            prefs=["gpt-5.5", "gpt-5", "gpt-4.1", "gpt-4o"],
            avoid=["pro", "mini", "nano", "audio", "realtime", "o1", "o3", "o4"],
        )
        or "gpt-4o"
    )


def openai_vision_json(prompt: str, image_path, model: str | None = None) -> dict:
    """One vision call returning parsed JSON. Uses the modern Responses API
    (supports the newest + 'pro'/reasoning + vision models); falls back to
    chat/completions with a chat-vision model if needed."""
    client = openai_client()
    model = model or resolve_openai_vision_model()
    data_url = f"data:image/png;base64,{encode_image(image_path)}"
    try:
        resp = client.responses.create(
            model=model,
            input=[
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": prompt},
                        {"type": "input_image", "image_url": data_url},
                    ],
                }
            ],
        )
        return _loads_lenient(resp.output_text)
    except Exception:
        fb = _chat_vision_fallback()
        resp = client.chat.completions.create(
            model=fb,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                }
            ],
        )
        return _loads_lenient(resp.choices[0].message.content or "{}")


def openai_text_json(system: str, user: str, model: str | None = None) -> dict:
    """One text call returning parsed JSON (Responses API + chat fallback)."""
    client = openai_client()
    model = model or resolve_openai_vision_model()
    prompt = f"{system}\n\n{user}"
    try:
        resp = client.responses.create(model=model, input=prompt)
        return _loads_lenient(resp.output_text)
    except Exception:
        fb = _chat_vision_fallback()
        resp = client.chat.completions.create(
            model=fb,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        )
        return _loads_lenient(resp.choices[0].message.content or "{}")


def anthropic_json(system: str, user: str, model: str | None = None) -> dict:
    """One Anthropic call returning parsed JSON."""
    client = anthropic_client()
    model = model or resolve_anthropic_vision_model()
    resp = client.messages.create(model=model, max_tokens=800,
                                   messages=[{"role": "user", "content": system + "\n\n" + user}])
    return _loads_lenient(resp.content[0].text or "{}")


def _loads_lenient(text: str) -> dict:
    try:
        return json.loads(text)
    except Exception:
        # strip markdown fences / find the outermost JSON object
        t = text.strip()
        if t.startswith("```"):
            t = t.split("```", 2)[1] if "```" in t[3:] else t
            t = t.removeprefix("json").strip()
        start, end = t.find("{"), t.rfind("}")
        if 0 <= start < end:
            try:
                return json.loads(t[start : end + 1])
            except Exception:
                pass
        return {"_parse_error": True, "raw": text}
