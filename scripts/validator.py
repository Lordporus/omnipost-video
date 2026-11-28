"""Live Credential, Multi-LLM Ping, Webhook Validation, and Guardrail Engine."""
from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from scripts.platform_limits import MAX_HASHTAGS, count_hashtags
except ImportError:
    from platform_limits import MAX_HASHTAGS, count_hashtags

STATUS_PUBLISHED_VERIFIED = "published_verified"

DEFAULT_TIMEOUT = 8.0
USER_AGENT = "OmniPost-Video-Validator/1.0"


def _extract_error_detail(err_body: str) -> str:
    if not err_body:
        return "Unknown error"
    try:
        parsed = json.loads(err_body)
        if isinstance(parsed, dict):
            if "description" in parsed:
                return str(parsed["description"])
            err_obj = parsed.get("error")
            if isinstance(err_obj, dict) and "message" in err_obj:
                return str(err_obj["message"])
            if isinstance(err_obj, str):
                return err_obj
            if "message" in parsed:
                return str(parsed["message"])
    except Exception:
        pass
    return err_body[:250]


def validate_llm_key(
    provider: str,
    api_key: str,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[bool, str]:
    """Validates Gemini, OpenAI, Claude, OpenRouter, or Local mode."""
    p = (provider or "").strip().lower()
    key = (api_key or "").strip()

    if p in ("", "local", "none", "deterministic"):
        return True, "Zero-cost local deterministic fallback enabled."

    if not key:
        return False, f"API key is required for provider '{provider}'."

    headers: dict[str, str] = {"User-Agent": USER_AGENT}
    if p == "gemini":
        display = "Gemini"
        encoded_key = urllib.parse.quote(key)
        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={encoded_key}"
        req = urllib.request.Request(url, headers=headers, method="GET")
    elif p == "openai":
        display = "OpenAI"
        url = "https://api.openai.com/v1/models"
        headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(url, headers=headers, method="GET")
    elif p in ("claude", "anthropic"):
        display = "Claude"
        url = "https://api.anthropic.com/v1/models"
        headers["x-api-key"] = key
        headers["anthropic-version"] = "2023-06-01"
        req = urllib.request.Request(url, headers=headers, method="GET")
    elif p == "openrouter":
        display = "OpenRouter"
        url = "https://openrouter.ai/api/v1/auth/key"
        headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(url, headers=headers, method="GET")
    else:
        return False, f"Unsupported LLM provider: '{provider}'."

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            _ = resp.read()
            return True, f"{display} API key verified successfully."
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", errors="replace")
        detail = _extract_error_detail(body)
        return False, f"{display} API validation failed ({err.code}): {detail}"
    except Exception as exc:
        return False, f"{display} network error: {exc}"


def validate_webhook(
    service: str,
    url_or_token: str,
    chat_id: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[bool, str]:
    """Sends a minimal test message to Telegram or Discord."""
    svc = (service or "").strip().lower()
    val = (url_or_token or "").strip()

    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }

    if svc == "telegram":
        if not val:
            return False, "Telegram bot token is required."
        if not chat_id or not str(chat_id).strip():
            return False, "Telegram chat_id is required."

        target_chat_id = str(chat_id).strip()
        url = f"https://api.telegram.org/bot{val}/sendMessage"
        payload = json.dumps({
            "chat_id": target_chat_id,
            "text": "🤖 OmniPost Video webhook test notification.",
        }).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")

        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
                parsed = json.loads(data.decode("utf-8")) if data else {}
                if parsed.get("ok"):
                    return True, "Telegram webhook verified successfully."
                desc = parsed.get("description", "Unknown Telegram error")
                return False, f"Telegram validation failed: {desc.replace(val, '[REDACTED_TOKEN]')}"
        except urllib.error.HTTPError as err:
            body = err.read().decode("utf-8", errors="replace")
            detail = _extract_error_detail(body).replace(val, "[REDACTED_TOKEN]")
            return False, f"Telegram validation failed ({err.code}): {detail}"
        except Exception as exc:
            safe_err = str(exc).replace(val, "[REDACTED_TOKEN]")
            return False, f"Telegram connection error: {safe_err}"

    if svc == "discord":
        if not val or not (val.startswith("http://") or val.startswith("https://")):
            return False, "A valid Discord webhook URL is required."

        payload = json.dumps({
            "content": "🤖 OmniPost Video webhook test notification.",
        }).encode("utf-8")
        req = urllib.request.Request(val, data=payload, headers=headers, method="POST")

        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                _ = resp.read()
                return True, "Discord webhook verified successfully."
        except urllib.error.HTTPError as err:
            body = err.read().decode("utf-8", errors="replace")
            detail = _extract_error_detail(body)
            return False, f"Discord webhook validation failed ({err.code}): {detail}"
        except Exception as exc:
            return False, f"Discord webhook error: {exc}"

    return False, f"Unsupported webhook service: '{service}'."


class GuardRailError(Exception):
    """Base exception for all publishing guard rail violations."""


class CharacterLimitNotMeasuredError(GuardRailError):
    """Raised when posting without an empirically measured character limit."""


class EngagementBaitError(GuardRailError):
    """Raised when text-rotation draft matches forbidden engagement bait."""


class FabricatedClaimError(GuardRailError):
    """Raised when claims do not trace to verified research sources."""


class DuplicatePostError(GuardRailError):
    """Raised when text has already been published in ledger history."""


class HandleMismatchError(GuardRailError):
    """Raised when session handle does not match configured target handle."""


class AccountWarmupError(GuardRailError):
    """Raised when excessive post volume is attempted during warmup."""


class HumanityGateError(GuardRailError):
    """Raised when a text-rotation draft fails the humanity gate."""


ENGAGEMENT_BAIT_PATTERNS = [
    r"\b(what do you think|what are your thoughts)",
    r"\b(agree\?|do you agree)",
    r"\b(like if you|retweet if you|rt if you)",
    r"\b(comment below|drop a comment|leave a comment)",
    r"\b(follow for more|follow me for more)",
    r"\b(share this post|repost this|retweet this)",
    r"\b(save this for later|bookmark this)",
    r"\b(let me know in the comments)",
    r"\bthoughts\?",
    r"\bsmash that like",
    r"type ['\"][a-z]+['\"] below",
]


def engagement_bait_pattern_detected(text: str) -> tuple[bool, str]:
    if not text:
        return False, ""
    lowered = text.lower()
    for pat in ENGAGEMENT_BAIT_PATTERNS:
        m = re.search(pat, lowered, flags=re.IGNORECASE)
        if m:
            return True, f"Forbidden engagement bait pattern detected: '{m.group(0)}'"
    return False, ""


HUMAN_TELL_PATTERNS = [
    r"\bdelve\b",
    r"\bgame[- ]changer\b",
    r"\bleverage\b",
    r"\bunlock\b",
    r"\btapestry\b",
    r"\btestament\b",
    r"\brevolutionize\b",
    r"\bseamless\b",
    r"\brobust\b",
    r"in today'?s fast[- ]paced",
    r"\bit'?s not just\b[^.!?\n]{0,60}\bit'?s\b",
]

HUMANITY_THRESHOLD = 70
_EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
_HASHTAG_RE = re.compile(r"(?<!\w)#\w+")


def score_humanity(text: str, platform: str = "x") -> tuple[int, list[str]]:
    """Scores text-rotation copy 0-100 for measurable AI tells."""
    body = (text or "").strip()
    if not body:
        return 100, []

    violations: list[str] = []
    score = 100
    lowered = body.lower()

    for pattern in HUMAN_TELL_PATTERNS:
        match = re.search(pattern, lowered)
        if match:
            violations.append(f"AI tell: '{match.group(0)}'")
            score -= 20

    if "•" in body or re.search(r"^\s*[-*▸]\s+", body, re.MULTILINE):
        violations.append("Bullet points used")
        score -= 30

    if body.rstrip().endswith("..."):
        violations.append("Dangling ellipsis (...)")
        score -= 30

    emoji_count = len(_EMOJI_RE.findall(body))
    if emoji_count > 0:
        violations.append(f"{emoji_count} emoji")
        score -= 10

    hashtag_count = count_hashtags(body)
    tag_limit = MAX_HASHTAGS.get(platform, 5)
    if hashtag_count > tag_limit:
        violations.append(f"Hashtag cap exceeded: {hashtag_count} > {tag_limit}")
        score -= 15

    return max(0, min(100, score)), violations


def verify_character_ceiling_measured(
    platform: str = "x",
    cfg: dict | None = None,
    state: dict | None = None,
) -> bool:
    p = (platform or "x").lower()
    if p != "x":
        return True
    c = cfg or {}
    st = state or {}
    if st.get("verified_character_ceiling") or st.get("max_chars_verified"):
        return True
    if c.get("max_chars_verified"):
        return True
    plat_cfg = c.get("platforms", {}).get("x", {})
    if plat_cfg.get("max_chars_verified"):
        return True
    try:
        from scripts import settings
        lim = settings.limit(c)
        if lim.get("verified"):
            return True
    except Exception:
        pass
    return False


def _normalize_text_for_comparison(text: str) -> str:
    if not text:
        return ""
    no_urls = re.sub(r"https?://\S+", "", text)
    cleaned = re.sub(r"[^a-zA-Z0-9\s]", "", no_urls.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _is_posted_status(status: Any) -> bool:
    return status in ("published", "published_verified", "submitted_unverified")


def check_duplicate_post(
    text: str,
    state: dict | None = None,
    platform: str | None = None,
) -> tuple[bool, str]:
    norm_candidate = _normalize_text_for_comparison(text)
    if len(norm_candidate) < 15:
        return False, ""

    st = state or {}
    for entry in st.get("posts", []):
        if platform:
            plat_data = entry.get("platforms", {}).get(platform.lower())
            if isinstance(plat_data, dict) and _is_posted_status(plat_data.get("status")):
                hist_text = plat_data.get("text") or entry.get("text", "")
                if hist_text and _normalize_text_for_comparison(hist_text) == norm_candidate:
                    date_str = plat_data.get("at") or entry.get("date") or "history"
                    return True, f"Duplicate content: already published to {platform} on {date_str}"
            continue

        hist_text = entry.get("text", "")
        if hist_text and _normalize_text_for_comparison(hist_text) == norm_candidate:
            date_str = entry.get("at") or entry.get("date") or "history"
            return True, f"Duplicate content: matches previous post from {date_str}"
    return False, ""


def validate_draft_guardrails(
    draft: dict | str,
    cfg: dict | None = None,
    state: dict | None = None,
    platform: str = "x",
    raise_on_error: bool = True,
    swipe_dir: Path | None = None,
    check_warmup: bool = False,
    check_measured: bool = True,
    video_mode: bool = False,
) -> tuple[bool, list[str]]:
    """Run guardrails on a draft.

    In ``video_mode=True`` (used for video syndication captions), engagement-bait
    and text-rotation humanity rules are skipped so the client's configured CTA
    (e.g. ``drop a comment and follow me``) and niche hashtags are allowed.
    """
    errors: list[str] = []

    if isinstance(draft, str):
        text = draft
        draft_dict: dict[str, Any] = {"text": draft}
    else:
        draft_dict = draft or {}
        platforms = draft_dict.get("platforms") or {}
        plat_dict = platforms.get(platform, {})
        if isinstance(plat_dict, dict) and plat_dict.get("text"):
            text = plat_dict["text"]
        elif platforms:
            return True, []
        else:
            text = draft_dict.get("text", "")

    text = (text or "").strip()
    if not text:
        errors.append("Draft text is empty.")
        if raise_on_error:
            raise GuardRailError("Draft text is empty.")
        return False, errors

    if video_mode or draft_dict.get("kind") == "video":
        from scripts.platform_limits import LIMITS, count_for
        lim = LIMITS.get(platform.lower())
        max_c = int(lim["hard_max"]) if lim else 280
        if platform.lower() == "x" and cfg:
            try:
                from scripts import settings
                max_c = max(max_c, int(settings.limit(cfg)["chars"]))
            except Exception:
                pass
        if count_for(platform, text) > max_c:
            msg = f"Video caption ({len(text)} chars) exceeds {platform} limit ({max_c})."
            errors.append(msg)
            if raise_on_error:
                raise GuardRailError(msg)
            return False, errors
        return True, []

    if check_measured and not verify_character_ceiling_measured(platform, cfg, state):
        msg = f"Character limit not measured for platform '{platform}'. Run post.py measure --save first."
        errors.append(msg)
        if raise_on_error:
            raise CharacterLimitNotMeasuredError(msg)

    max_c = 280
    if platform and platform.lower() != "x":
        from scripts.platform_limits import LIMITS
        lim = LIMITS.get(platform.lower())
        if lim:
            max_c = int(lim["max"])
    elif cfg:
        try:
            from scripts import settings
            max_c = settings.limit(cfg)["chars"]
        except Exception:
            max_c = cfg.get("max_chars", 280)
    if len(text) > max_c:
        msg = f"Draft length ({len(text)} chars) exceeds measured limit ({max_c} chars)."
        errors.append(msg)
        if raise_on_error:
            raise GuardRailError(msg)

    has_bait, bait_msg = engagement_bait_pattern_detected(text)
    if has_bait:
        errors.append(bait_msg)
        if raise_on_error:
            raise EngagementBaitError(bait_msg)

    is_dup, dup_msg = check_duplicate_post(text, state, platform=platform)
    if is_dup:
        errors.append(dup_msg)
        if raise_on_error:
            raise DuplicatePostError(dup_msg)

    if (cfg or {}).get("humanity_gate", True):
        humanity_score, humanity_violations = score_humanity(text, platform=platform)
        threshold = int((cfg or {}).get("humanity_threshold", HUMANITY_THRESHOLD))
        if humanity_score < threshold:
            msg = f"Humanity gate failed ({humanity_score}/100): " + "; ".join(humanity_violations)
            errors.append(msg)
            if raise_on_error:
                raise HumanityGateError(msg)

    return len(errors) == 0, errors
