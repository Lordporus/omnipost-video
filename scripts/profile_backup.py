#!/usr/bin/env python
"""Safe Chrome/Chromium session profile snapshot & restore for OmniPost Video.

Backs up critical session state (Cookies, Preferences, Local Storage, Local State)
from the active CDP profile directory so logins survive unclean container stops.
"""
from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

try:
    from scripts import settings
except ImportError:
    import settings  # type: ignore[no-redef]

CRITICAL_FILES = (
    "Local State",
    "Default/Cookies",
    "Default/Network/Cookies",
    "Default/Preferences",
)
CRITICAL_DIRS = (
    "Default/Local Storage",
)


def default_backup_dir(profile_dir: Path) -> Path:
    """Return the sibling ``.backup`` directory for a Chrome profile."""
    return profile_dir.parent / f"{profile_dir.name}.backup"


def backup_profile(
    profile_dir: Path | None = None,
    backup_dir: Path | None = None,
) -> dict[str, Any]:
    """Copy critical session files/dirs to a sibling backup directory."""
    src = profile_dir or settings.profile_dir(settings.load())
    if not src.exists():
        return {"ok": False, "reason": "profile_missing", "copied": []}

    dst = backup_dir or default_backup_dir(src)
    staging = dst.parent / f"{dst.name}.staging.{int(time.time())}"
    copied: list[str] = []
    skipped_locked: list[str] = []
    try:
        staging.mkdir(parents=True, exist_ok=True)
        for rel in CRITICAL_FILES:
            f_src = src / rel
            if f_src.exists() and f_src.is_file():
                f_dst = staging / rel
                f_dst.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.copy2(f_src, f_dst)
                    copied.append(rel)
                except PermissionError:
                    skipped_locked.append(rel)
        for rel in CRITICAL_DIRS:
            d_src = src / rel
            if d_src.exists() and d_src.is_dir():
                d_dst = staging / rel
                d_dst.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.copytree(d_src, d_dst, dirs_exist_ok=True)
                    copied.append(rel)
                except (PermissionError, shutil.Error):
                    skipped_locked.append(rel)

        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        shutil.move(str(staging), str(dst))
        return {
            "ok": True,
            "backup_dir": str(dst),
            "copied": copied,
            "skipped_locked": skipped_locked,
        }
    except Exception as exc:
        shutil.rmtree(staging, ignore_errors=True)
        return {"ok": False, "error": str(exc), "copied": copied}


def restore_profile_backup(
    profile_dir: Path | None = None,
    backup_dir: Path | None = None,
) -> dict[str, Any]:
    """Restore critical session files/dirs from backup into the active profile."""
    dst = profile_dir or settings.profile_dir(settings.load())
    src = backup_dir or default_backup_dir(dst)
    if not src.exists():
        return {"ok": False, "reason": "backup_missing", "restored": []}

    restored: list[str] = []
    try:
        dst.mkdir(parents=True, exist_ok=True)
        for rel in CRITICAL_FILES:
            f_src = src / rel
            if f_src.exists() and f_src.is_file():
                f_dst = dst / rel
                f_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f_src, f_dst)
                restored.append(rel)
        for rel in CRITICAL_DIRS:
            d_src = src / rel
            if d_src.exists() and d_src.is_dir():
                d_dst = dst / rel
                if d_dst.exists():
                    shutil.rmtree(d_dst, ignore_errors=True)
                d_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(d_src, d_dst)
                restored.append(rel)
        return {"ok": True, "profile_dir": str(dst), "restored": restored}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "restored": restored}
