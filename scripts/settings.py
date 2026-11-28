"""Shared settings for OmniPost Video.

Everything install-specific lives in config.json (git-ignored). Scripts read
from config.json merged over DEFAULTS so fresh installs and tests work cleanly.
"""
from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
CONFIG_PATH = ROOT / "config.json"
EXAMPLE_PATH = ROOT / "config.example.json"
STATE_PATH = ROOT / "state.json"

ASSUMED_LIMIT = 280
DEFAULT_CTA = "for bonus content check link in bio. drop a comment and follow me"

VIDEO_PLATFORMS = (
    "x",
    "threads",
    "instagram",
    "youtube_studio",
    "facebook",
    "dailymotion",
)

TEXT_ROTATION_PLATFORMS = ("x", "threads", "linkedin", "bluesky")

DEFAULTS: dict[str, Any] = {
    "handle": "",
    "premium": None,
    "max_chars": None,
    "max_chars_verified": False,
    "timezone": "local",
    "slots": ["10:00", "15:00", "20:00"],
    "jitter_minutes": 15,
    "jitter_min_minutes": 7,
    "jitter_max_minutes": 15,
    "allow_skipped_slots": False,
    "min_gap_hours": 3,
    "enable_text_rotation": False,
    "caption": {
        "niche": "affiliate marketing",
        "tone": "engaging, direct affiliate creator",
        "cta": DEFAULT_CTA,
        "append_cta": True,
        "default_hashtags": ["#affiliatemarketing", "#bonuscontent", "#mustwatch"],
        "max_hashtags": 5,
        "platform_max_hashtags": {
            "x": 3,
            "threads": 3,
            "instagram": 5,
            "youtube_studio": 5,
            "facebook": 5,
            "dailymotion": 5,
        },
    },
    "watcher": {
        "local_dir": "./incoming_videos",
        "archive_dir": "./archived_videos",
        "archive_retention_days": 14,
        "post_action": "archive",  # "archive" | "delete" | "keep"
        "poll_interval_seconds": 30,
        "stable_seconds": 3,
        "extensions": [".mp4"],
        "google_drive": {
            "enabled": False,
            "folder_id": "",
            "credentials_file": "credentials/gdrive-service-account.json",
            "token_file": "credentials/gdrive-token.json",
            "download_dir": "./incoming_videos",
            "poll_interval_seconds": 60,
        },
    },
    "publish": {
        "max_retries": 3,
        "retry_failed": True,
        "per_platform_timeout_seconds": 300,
    },
    "notifications": {
        "telegram_enabled": True,
        "proxy": "",
    },
    "llm": {
        "provider": "gemini",
        "model": "",
    },
    "browser": {
        "port": 9444,
        "profile_dir": "",
        "chrome_path": "",
        "headless": False,
        "cursor_overlay": True,
        "human_pacing": True,
    },
    "platforms": {
        "x": {
            "enabled": True,
            "handle": "",
            "premium": None,
            "max_chars": None,
        },
        "threads": {
            "enabled": True,
            "handle": "",
        },
        "instagram": {
            "enabled": True,
            "handle": "",
        },
        "youtube_studio": {
            "enabled": True,
            "channel_name": "",
            "visibility": "public",
            "made_for_kids": False,
        },
        "facebook": {
            "enabled": True,
            "page_name": "",
        },
        "dailymotion": {
            "enabled": True,
            "channel": "lifestyle",
            "published": True,
            "is_created_for_kids": False,
        },
        "bluesky": {
            "enabled": False,
            "identifier": "",
            "app_password_env": "BSKY_APP_PASSWORD",
        },
        "linkedin": {
            "enabled": False,
            "profile_url": "",
            "min_gap_hours": 4,
        },
    },
}


def _merged(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merged(out[k], v)
        else:
            out[k] = v
    return out


def load(required: bool = False) -> dict:
    """Merged config. With required=True, exits with guidance if missing."""
    if not CONFIG_PATH.exists():
        if required:
            print(json.dumps({
                "error": "config.json not found",
                "fix": f"cp {EXAMPLE_PATH.name} config.json  — then configure accounts & paths",
            }, indent=2), file=sys.stderr)
            raise SystemExit(2)
        return dict(DEFAULTS)
    try:
        user = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as err:
        raise SystemExit(f"config.json is not valid JSON: {err}")
    return _merged(DEFAULTS, user)


def home() -> Path:
    try:
        h = Path(os.path.expanduser("~"))
        if str(h) != "~":
            return h
    except Exception:
        pass
    env_h = os.environ.get("USERPROFILE") or os.environ.get("HOME")
    if env_h:
        return Path(env_h)
    return Path(".")


def profile_dir(cfg: dict | None = None) -> Path:
    if cfg is None:
        cfg = load()
    raw = (cfg.get("browser") or {}).get("profile_dir") or os.environ.get("BROWSER_PROFILE") or ""
    if raw:
        p = Path(os.path.expanduser(raw))
    else:
        p = home() / ".omnipost-video" / "chrome-profile"
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return p


def find_chrome(explicit: str = "") -> Path | None:
    """Locate a Chrome/Chromium/Edge binary on desktop or Linux VPS."""
    import shutil

    if explicit:
        p = Path(os.path.expanduser(explicit))
        return p if p.exists() else None

    env_chrome = os.environ.get("CHROME_PATH")
    if env_chrome:
        p = Path(os.path.expanduser(env_chrome))
        if p.exists():
            return p

    candidates: list[str] = []
    if sys.platform.startswith("win"):
        for base in (os.environ.get("PROGRAMFILES", r"C:\Program Files"),
                     os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
                     os.environ.get("LOCALAPPDATA", "")):
            if base:
                candidates.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
                candidates.append(os.path.join(base, "Chromium", "Application", "chrome.exe"))
        candidates += [
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        ]
    elif sys.platform == "darwin":
        candidates += [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ]
    else:
        for name in ("google-chrome", "google-chrome-stable", "chromium",
                     "chromium-browser", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                candidates.append(found)

    for c in candidates:
        if c and Path(c).exists():
            return Path(c)
    return None


def state_path() -> Path:
    return ROOT / "state.json"


def data_dir(name: str) -> Path:
    p = ROOT / name
    p.mkdir(parents=True, exist_ok=True)
    return p


def resolve_path(raw_path: str | Path) -> Path:
    """Resolve a relative path against ROOT, or expand an absolute/user path."""
    p = Path(os.path.expanduser(str(raw_path)))
    if not p.is_absolute():
        return (ROOT / p).resolve()
    return p


def limit(cfg: dict | None = None) -> dict:
    """The character ceiling for the X account."""
    if cfg is None:
        cfg = load()
    x_cfg = (cfg.get("platforms") or {}).get("x") or {}
    raw = x_cfg.get("max_chars") or cfg.get("max_chars")
    verified = bool(x_cfg.get("max_chars_verified") or cfg.get("max_chars_verified"))
    fix = "run: python scripts/post.py measure --save"
    if not raw:
        return {"chars": ASSUMED_LIMIT, "verified": False,
                "source": f"ASSUMED free-tier minimum ({ASSUMED_LIMIT}), not measured",
                "fix": fix}
    if not verified:
        return {"chars": int(raw), "verified": False,
                "source": f"from config ({int(raw)}), never measured on this account",
                "fix": fix}
    return {"chars": int(raw), "verified": True, "source": "measured on this account",
            "fix": None}


def save_limit(chars: int, premium: bool | None = None) -> dict:
    """Persist a MEASURED ceiling into config.json."""
    cfg = {}
    if CONFIG_PATH.exists():
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    cfg["max_chars"] = int(chars)
    cfg["max_chars_verified"] = True
    if premium is None:
        premium = int(chars) > ASSUMED_LIMIT
    cfg["premium"] = bool(premium)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"max_chars": cfg["max_chars"], "premium": cfg["premium"],
            "max_chars_verified": True, "saved_to": str(CONFIG_PATH)}


def tzinfo():
    """The timezone slots are interpreted in."""
    from datetime import datetime, timedelta, timezone
    name = (load().get("timezone") or "local")
    if name and name.lower() != "local":
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(name)
        except Exception:
            pass
    return datetime.now().astimezone().tzinfo or timezone(timedelta(0))


def get_platforms(cfg: dict | None = None) -> dict[str, Any]:
    """Return configured platforms mapping with backwards compatibility."""
    if cfg is None:
        cfg = load()
    platforms = dict(cfg.get("platforms") or {})
    x_cfg = dict(platforms.get("x") or {})

    if not x_cfg.get("handle") and cfg.get("handle"):
        x_cfg["handle"] = cfg["handle"]
    if x_cfg.get("premium") is None and cfg.get("premium") is not None:
        x_cfg["premium"] = cfg["premium"]
    if x_cfg.get("max_chars") is None and cfg.get("max_chars") is not None:
        x_cfg["max_chars"] = cfg["max_chars"]
    if "enabled" not in x_cfg:
        x_cfg["enabled"] = True

    platforms["x"] = x_cfg
    return platforms


def get_enabled_video_platforms(cfg: dict | None = None) -> list[str]:
    """Return ordered list of enabled video-syndication platform keys."""
    platforms = get_platforms(cfg)
    return [
        p for p in VIDEO_PLATFORMS
        if bool((platforms.get(p) or {}).get("enabled", True))
    ]


def is_text_rotation_enabled(cfg: dict | None = None) -> bool:
    """Return True only when optional legacy text-rotation mode is explicitly enabled."""
    if cfg is None:
        cfg = load()
    return bool(cfg.get("enable_text_rotation", False))


_ADAPTER_REGISTRY: dict[str, tuple[str, str]] = {
    "x": ("adapters.x", "XAdapter"),
    "threads": ("adapters.threads", "ThreadsAdapter"),
    "instagram": ("adapters.instagram", "InstagramAdapter"),
    "youtube_studio": ("adapters.youtube_studio", "YouTubeStudioAdapter"),
    "facebook": ("adapters.facebook", "FacebookAdapter"),
    "dailymotion": ("adapters.dailymotion", "DailymotionAdapter"),
    "bluesky": ("adapters.bluesky", "BlueskyAdapter"),
    "linkedin": ("adapters.linkedin", "LinkedInAdapter"),
}


def get_active_adapters(cfg: dict | None = None) -> list[Any]:
    """Instantiate and return PlatformAdapter objects for all enabled platforms.

    Text-rotation-only adapters (bluesky, linkedin) are loaded only when
    ``enable_text_rotation`` is True in config. Unimplemented future video
    adapters are skipped cleanly with a warning until their adapter module exists.
    """
    if cfg is None:
        cfg = load()
    platforms = get_platforms(cfg)
    text_rotation = is_text_rotation_enabled(cfg)
    adapters: list[Any] = []

    for key, (mod_name, cls_name) in _ADAPTER_REGISTRY.items():
        if key in ("bluesky", "linkedin") and not text_rotation:
            continue
        plat_cfg = platforms.get(key) or {}
        if not plat_cfg.get("enabled", False):
            continue
        try:
            mod = importlib.import_module(mod_name)
            cls = getattr(mod, cls_name)
        except ModuleNotFoundError:
            print(f"[SETTINGS] Adapter '{key}' enabled in config but {mod_name} not installed yet.", file=sys.stderr)
            continue

        if key == "bluesky":
            ident = plat_cfg.get("identifier")
            pwd_env = plat_cfg.get("app_password_env", "BSKY_APP_PASSWORD")
            pwd = os.environ.get(pwd_env) or plat_cfg.get("app_password")
            adapters.append(cls(identifier=ident, app_password=pwd))
        else:
            adapters.append(cls())

    return adapters


def get_browser_config(cfg: dict | None = None) -> dict[str, Any]:
    """Return the browser automation configuration."""
    if cfg is None:
        cfg = load()
    return cfg.get("browser", {})
