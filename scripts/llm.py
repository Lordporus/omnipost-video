"""Lightweight Multi-Provider LLM Engine for OmniPost Video.

Stdlib-only REST integrations (Gemini, OpenAI, Claude, OpenRouter, Ollama)
for generating video titles, captions, and niche hashtags when sidecar
metadata is absent, plus optional text-rotation synthesis if enabled.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_TIMEOUT = 45.0
USER_AGENT = "OmniPost-Video-LLM/1.0"

DEFAULT_MODELS: dict[str, str] = {
    "gemini": "gemini-flash-lite-latest",
    "openai": "gpt-4o-mini",
    "claude": "claude-3-5-sonnet-20241022",
    "anthropic": "claude-3-5-sonnet-20241022",
    "openrouter": "meta-llama/llama-3.3-70b-instruct",
    "ollama": "qwen2.5:latest",
    "local": "qwen2.5:latest",
}

ENV_MODEL_OVERRIDES: dict[str, str] = {
    "gemini": "GEMINI_MODEL",
    "openai": "OPENAI_MODEL",
    "claude": "ANTHROPIC_MODEL",
    "anthropic": "ANTHROPIC_MODEL",
    "openrouter": "OPENROUTER_MODEL",
    "ollama": "OLLAMA_MODEL",
    "local": "LOCAL_MODEL",
}

ENV_API_KEY_NAMES: dict[str, list[str]] = {
    "gemini": ["GEMINI_API_KEY"],
    "openai": ["OPENAI_API_KEY"],
    "claude": ["ANTHROPIC_API_KEY", "CLAUDE_API_KEY"],
    "anthropic": ["ANTHROPIC_API_KEY", "CLAUDE_API_KEY"],
    "openrouter": ["OPENROUTER_API_KEY"],
    "ollama": ["OLLAMA_API_KEY"],
    "local": ["LOCAL_API_KEY"],
}


def _read_env_fallback(env_path: Path | None = None) -> dict[str, str]:
    path = env_path or (ROOT / ".env")
    if not path.exists() or not path.is_file():
        return {}
    res: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                k, v = line.split("=", 1)
                res[k.strip()] = v.strip().strip("\"'")
    except Exception:
        pass
    return res


def get_env_var(key: str, default: str = "") -> str:
    val = os.environ.get(key)
    if val is not None and val.strip():
        return val.strip()
    val = _read_env_fallback().get(key)
    if val is not None and val.strip():
        return val.strip()
    return default


def resolve_model(
    provider: str,
    explicit_model: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> str:
    if explicit_model and explicit_model.strip():
        return explicit_model.strip()
    p = (provider or "").strip().lower()
    env_var_name = ENV_MODEL_OVERRIDES.get(p)
    if env_var_name:
        env_val = get_env_var(env_var_name)
        if env_val:
            return env_val
    if cfg:
        cfg_model = str((cfg.get("llm") or {}).get("model") or "").strip()
        if cfg_model:
            return cfg_model
    return DEFAULT_MODELS.get(p, "")


def resolve_api_key(provider: str, explicit_key: str | None = None) -> str:
    if explicit_key and explicit_key.strip():
        return explicit_key.strip()
    p = (provider or "").strip().lower()
    for kn in ENV_API_KEY_NAMES.get(p, []):
        val = get_env_var(kn)
        if val:
            return val
    return ""


def resolve_provider(
    explicit_provider: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> str:
    if explicit_provider and explicit_provider.strip():
        return explicit_provider.strip().lower()
    env_provider = get_env_var("LLM_PROVIDER")
    if env_provider:
        return env_provider.lower()
    if cfg:
        cfg_provider = str((cfg.get("llm") or {}).get("provider") or "").strip().lower()
        if cfg_provider:
            return cfg_provider
    if get_env_var("GEMINI_API_KEY"):
        return "gemini"
    if get_env_var("OPENAI_API_KEY"):
        return "openai"
    if get_env_var("ANTHROPIC_API_KEY") or get_env_var("CLAUDE_API_KEY"):
        return "claude"
    if get_env_var("OPENROUTER_API_KEY"):
        return "openrouter"
    return "local"


def strip_markdown_fences(text: str) -> str:
    t = text.strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", t, re.IGNORECASE)
    if m:
        return m.group(1).strip()
    if t.startswith("```"):
        lines = t.splitlines()
        end_idx = len(lines) - (1 if lines[-1].strip() == "```" else 0)
        return "\n".join(lines[1:end_idx]).strip()
    return t


def call_llm_api(
    provider: str,
    api_key: str,
    prompt: str,
    system_prompt: str = "",
    model: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> str:
    """Execute a REST call to the configured LLM provider using stdlib urllib."""
    p = (provider or "").strip().lower()
    active_model = resolve_model(p, explicit_model=model)
    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }

    if p == "gemini":
        encoded_key = urllib.parse.quote(api_key)
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{active_model}:generateContent?key={encoded_key}"
        )
        payload: dict[str, Any] = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "temperature": 0.7,
            },
        }
        if system_prompt:
            payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}
    elif p == "openai":
        url = "https://api.openai.com/v1/chat/completions"
        headers["Authorization"] = f"Bearer {api_key}"
        messages = ([{"role": "system", "content": system_prompt}] if system_prompt else []) + [
            {"role": "user", "content": prompt}
        ]
        payload = {
            "model": active_model,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "temperature": 0.7,
        }
    elif p in ("claude", "anthropic"):
        url = "https://api.anthropic.com/v1/messages"
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"
        payload = {
            "model": active_model,
            "max_tokens": 1024,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system_prompt:
            payload["system"] = system_prompt
    elif p == "openrouter":
        url = "https://openrouter.ai/api/v1/chat/completions"
        headers["Authorization"] = f"Bearer {api_key}"
        messages = ([{"role": "system", "content": system_prompt}] if system_prompt else []) + [
            {"role": "user", "content": prompt}
        ]
        payload = {
            "model": active_model,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "temperature": 0.7,
        }
    elif p in ("ollama", "local"):
        host = get_env_var("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
        url = f"{host}/v1/chat/completions"
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        messages = ([{"role": "system", "content": system_prompt}] if system_prompt else []) + [
            {"role": "user", "content": prompt}
        ]
        payload = {
            "model": active_model,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "temperature": 0.7,
        }
    else:
        raise ValueError(f"Unsupported LLM provider: '{provider}'")

    req_data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=req_data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))

    if p == "gemini":
        candidates = data.get("candidates", [])
        parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
        if not parts:
            raise KeyError("Gemini response contained no parts")
        return parts[0].get("text", "")
    if p in ("openai", "openrouter", "ollama", "local"):
        choices = data.get("choices", [])
        content = choices[0].get("message", {}).get("content", "") if choices else ""
        if not content:
            raise KeyError(f"{p} response contained empty content")
        return content
    content_list = data.get("content", [])
    text = content_list[0].get("text", "") if content_list else ""
    if not text:
        raise KeyError("Claude response contained empty text")
    return text


def _clean_filename_title(filename: str) -> str:
    stem = Path(filename).stem
    cleaned = re.sub(r"[_\-]+", " ", stem)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:90].title() if cleaned else "Featured Video Drop"


def generate_video_metadata(
    filename: str,
    niche: str = "affiliate marketing",
    tone: str = "engaging, direct affiliate creator",
    hint_text: str = "",
    default_hashtags: list[str] | None = None,
    max_hashtags: int = 5,
    provider: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Auto-generate video title, caption, and niche hashtags via LLM.

    Falls back deterministically to filename-derived title + default hashtags
    when no LLM key is configured or the API call fails.
    """
    fallback_title = _clean_filename_title(filename)
    fallback_tags = [
        t if str(t).startswith("#") else f"#{t}"
        for t in (default_hashtags or ["#affiliatemarketing", "#bonuscontent", "#mustwatch"])
    ][:max_hashtags]
    fallback = {
        "title": fallback_title,
        "caption": hint_text.strip() or fallback_title,
        "hashtags": fallback_tags,
        "source": "deterministic_fallback",
    }

    active_provider = resolve_provider(explicit_provider=provider, cfg=cfg)
    if active_provider in ("", "local", "none", "deterministic"):
        return fallback

    active_key = resolve_api_key(active_provider, explicit_key=api_key)
    if not active_key:
        return fallback

    system_prompt = (
        "You write scroll-stopping short-form video hooks, captions, and niche hashtags "
        "for social media syndication. Open with a sharp curiosity or benefit hook in 1 sentence "
        "(no generic filler), then 1 crisp value line. Return ONLY valid JSON with keys: "
        '"title" (string, <= 85 chars), "caption" (string, 1-2 punchy high-retention sentences), '
        '"hashtags" (array of 3-5 niche hashtag strings starting with #).'
    )
    user_prompt = (
        f"Niche: {niche}\n"
        f"Tone: {tone}\n"
        f"Video filename: {filename}\n"
        f"Optional context: {hint_text or 'None'}\n"
        f"Generate at most {max_hashtags} niche-relevant hashtags. "
        "Do NOT include a CTA (it will be appended automatically)."
    )

    try:
        raw = call_llm_api(
            provider=active_provider,
            api_key=active_key,
            prompt=user_prompt,
            system_prompt=system_prompt,
            model=model,
            timeout=timeout,
        )
        cleaned = strip_markdown_fences(raw)
        if not cleaned.startswith("{"):
            s, e = cleaned.find("{"), cleaned.rfind("}")
            if s != -1 and e > s:
                cleaned = cleaned[s : e + 1]
        parsed = json.loads(cleaned)
        title = str(parsed.get("title") or fallback_title).strip()[:95]
        caption = str(parsed.get("caption") or title).strip()
        raw_tags = parsed.get("hashtags") or fallback_tags
        if isinstance(raw_tags, str):
            raw_tags = raw_tags.split()
        tags: list[str] = []
        for t in raw_tags:
            clean_t = re.sub(r"[^\w]", "", str(t).strip().lstrip("#"))
            if clean_t:
                tags.append(f"#{clean_t}")
        if not tags:
            tags = fallback_tags
        return {
            "title": title,
            "caption": caption,
            "hashtags": tags[:max_hashtags],
            "source": f"llm:{active_provider}",
        }
    except Exception:
        return fallback
