"""Shared platform copy limits and counting rules for OmniPost Video.

Covers the 6 video syndication platforms (X, Threads, Instagram, YouTube Studio,
Facebook, Dailymotion) plus optional text-rotation platforms (Bluesky, LinkedIn).
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

try:
    from scripts.errors import CopyValidationError
except ImportError:
    from errors import CopyValidationError


LIMITS: dict[str, dict[str, int]] = {
    "x": {"min": 1, "max": 275, "hard_max": 280},
    "threads": {"min": 1, "max": 480, "hard_max": 500},
    "instagram": {"min": 1, "max": 2100, "hard_max": 2200},
    "youtube_studio": {"min": 1, "max": 4900, "hard_max": 5000},
    "facebook": {"min": 1, "max": 5000, "hard_max": 63206},
    "dailymotion": {"min": 1, "max": 2900, "hard_max": 3000},
    "bluesky": {"min": 170, "max": 295, "hard_max": 300},
    "linkedin": {"min": 500, "max": 2500, "hard_max": 3000},
}

TARGETS: dict[str, tuple[int, int]] = {
    "linkedin": (1300, 1800),
}

MAX_HASHTAGS: dict[str, int] = {
    "x": 3,
    "threads": 5,
    "instagram": 15,
    "youtube_studio": 15,
    "facebook": 10,
    "dailymotion": 10,
    "bluesky": 3,
    "linkedin": 5,
}

_ALIASES = {
    "twitter": "x",
    "bsky": "bluesky",
    "youtube": "youtube_studio",
    "yt": "youtube_studio",
    "ig": "instagram",
    "fb": "facebook",
    "dm": "dailymotion",
}

_X_WEIGHT_2_RANGES: tuple[tuple[int, int], ...] = (
    (0x1100, 0x115F),
    (0x2600, 0x27BF),
    (0x2E80, 0xA4CF),
    (0xA960, 0xA97F),
    (0xAC00, 0xD7A3),
    (0xF900, 0xFAFF),
    (0xFE10, 0xFE19),
    (0xFE30, 0xFE6F),
    (0xFF00, 0xFF60),
    (0xFFE0, 0xFFE6),
    (0x1F000, 0x1FAFF),
    (0x20000, 0x2FA1F),
)

_ZERO_WEIGHT_CODEPOINTS = {
    0x200D,
    0xFE0E,
    0xFE0F,
    0x20E3,
}


def _normalise_platform(platform: str) -> str:
    key = str(platform or "").strip().lower()
    return _ALIASES.get(key, key)


def _limits_for(platform: str) -> tuple[str, dict[str, int]]:
    key = _normalise_platform(platform)
    if key not in LIMITS:
        raise ValueError(f"Unknown platform for copy limits: {platform!r}")
    return key, LIMITS[key]


_HASHTAG_RE = re.compile(r"(?<!\w)#\w+")


def count_hashtags(text: str) -> int:
    """Count hashtags outside URLs."""
    return len(_HASHTAG_RE.findall(re.sub(r"https?://\S+", "", text or "")))


def normalise_hashtags(tags: Any, platform: str) -> list[str]:
    """Clean, de-duplicate, cap and canonicalise tags for one platform."""
    key = _normalise_platform(platform)
    limit = MAX_HASHTAGS.get(key, 5)
    if limit <= 0:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in tags or []:
        tag = re.sub(r"[^\w]", "", str(raw or "").strip().lstrip("#"))
        if not tag or len(tag) > 32:
            continue
        canonical = "#" + tag
        if canonical.lower() in seen:
            continue
        seen.add(canonical.lower())
        out.append(canonical)
        if len(out) >= limit:
            break
    return out


def _is_zero_weight(ch: str) -> bool:
    cp = ord(ch)
    if cp in _ZERO_WEIGHT_CODEPOINTS:
        return True
    if 0x1F3FB <= cp <= 0x1F3FF:
        return True
    if 0xE0020 <= cp <= 0xE007F:
        return True
    return unicodedata.category(ch) in ("Mn", "Me")


def _is_regional_indicator(ch: str) -> bool:
    return 0x1F1E6 <= ord(ch) <= 0x1F1FF


def _is_x_weight_2(ch: str) -> bool:
    cp = ord(ch)
    return any(start <= cp <= end for start, end in _X_WEIGHT_2_RANGES)


def count_x_weighted(text: str) -> int:
    """Return X's approximate weighted length for *text*."""
    total = 0
    previous_was_regional = False
    for ch in str(text or ""):
        if _is_zero_weight(ch):
            previous_was_regional = False
            continue
        if _is_regional_indicator(ch):
            if previous_was_regional:
                previous_was_regional = False
                continue
            total += 2
            previous_was_regional = True
            continue
        previous_was_regional = False
        total += 2 if _is_x_weight_2(ch) else 1
    return total


def count_graphemes(text: str) -> int:
    """Return an approximate grapheme-cluster count for *text*."""
    count = 0
    previous_was_regional = False
    join_next = False
    previous_was_cr = False
    for ch in str(text or ""):
        if ch == "\n" and previous_was_cr:
            previous_was_cr = False
            continue
        previous_was_cr = ch == "\r"
        if join_next:
            join_next = False
            previous_was_regional = False
            continue
        if ch == "\u200d":
            join_next = True
            previous_was_regional = False
            continue
        if _is_zero_weight(ch):
            if count == 0:
                count = 1
            previous_was_regional = False
            continue
        if _is_regional_indicator(ch):
            if previous_was_regional:
                previous_was_regional = False
                continue
            count += 1
            previous_was_regional = True
            continue
        previous_was_regional = False
        count += 1
    return count


def count_chars(text: str) -> int:
    """Return the Unicode code-point count for *text*."""
    return len(str(text or ""))


def count_for(platform: str, text: str) -> int:
    """Count *text* using the platform's real limit rule."""
    key = _normalise_platform(platform)
    if key == "x":
        return count_x_weighted(text)
    if key == "bluesky":
        return count_graphemes(text)
    if key in LIMITS:
        return count_chars(text)
    raise ValueError(f"Unknown platform for copy counting: {platform!r}")


DANGLING_TAIL_RE = re.compile(
    r"\s+(?:and|or|but|with|for|to|in|on|at|by|of|the|a|an|that|which|as)\s*$",
    re.IGNORECASE,
)


def truncate_words(
    text: str,
    limit: int,
    platform: str,
    ellipsis: str = "...",
) -> str:
    """Truncate *text* to *limit* measured units on a word boundary."""
    raw = str(text or "")
    limit = int(limit)
    if limit <= 0:
        return ""
    if count_for(platform, raw) <= limit:
        return raw

    ellipsis_cost = count_for(platform, ellipsis)
    if ellipsis_cost > limit:
        return ""

    best = ""
    for match in re.finditer(r"\S+", raw):
        candidate = raw[: match.end()].strip()
        if not candidate:
            continue

        cleaned = candidate
        while True:
            prev = cleaned
            cleaned = re.sub(r"[\s,;:\-\–\—\•]+$", "", cleaned)
            cleaned = DANGLING_TAIL_RE.sub("", cleaned).strip()
            if cleaned == prev:
                break

        if not cleaned:
            continue

        with_ellipsis = f"{cleaned}{ellipsis}"
        if count_for(platform, with_ellipsis) <= limit:
            best = with_ellipsis
            continue
        break

    if best:
        return best
    return ellipsis


def validate(platform: str, text: str) -> None:
    """Raise :class:`CopyValidationError` when *text* is outside the limits."""
    key, limits = _limits_for(platform)
    measured = count_for(key, text)
    if measured < limits["min"] or measured > limits["hard_max"]:
        raise CopyValidationError(
            (
                f"{key} copy is {measured} units; expected "
                f"{limits['min']}-{limits['max']} (hard max {limits['hard_max']})"
            ),
            platform=key,
            count=measured,
            limits=limits,
        )


def fit(platform: str, text: str) -> str:
    """Fit *text* to the platform's target maximum."""
    key, limits = _limits_for(platform)
    if count_for(key, text) <= limits["max"]:
        fitted = text
    else:
        fitted = truncate_words(text, limits["max"], key, ellipsis="")
        if fitted and not fitted.endswith((".", "!", "?")):
            fitted = re.sub(r"[,;:\-\–\—\s]+$", "", fitted)
            if not fitted.endswith((".", "!", "?")):
                if count_for(key, fitted + ".") <= limits["max"]:
                    fitted += "."
                else:
                    shorter = truncate_words(text, limits["max"] - 1, key, ellipsis="")
                    shorter = re.sub(r"[,;:\-\–\—\s]+$", "", shorter)
                    if shorter and not shorter.endswith((".", "!", "?")):
                        shorter += "."
                    if shorter:
                        fitted = shorter
    measured = count_for(key, fitted)
    if measured < limits["min"]:
        raise CopyValidationError(
            (
                f"{key} copy is only {measured} units after fitting; "
                f"minimum is {limits['min']}"
            ),
            platform=key,
            count=measured,
            limits=limits,
        )
    return fitted
