#!/usr/bin/env python
"""Unified Crash-Safe State Ledger (Schema v4.0) for OmniPost Video.

Maintains truthful, per-platform publishing status in state.json for both
video syndication queue items (`state["videos"]`) and optional legacy slot
posts (`state["posts"]`):
  - pending: queued, not yet attempted
  - in_progress: reserved by an active worker
  - published_verified: post/video confirmed live
  - submitted_unverified: platform accepted submission, read-back unverified
  - failed: attempt failed, eligible for retry while retries < max_retries
  - skipped: terminal failure after max_retries reached

State reads and writes are serialized with a cross-process lock, writes are
atomic, a validated backup (.bak) is refreshed on every save, and corrupt state
is quarantined instead of being silently replaced with an empty document.
"""
from __future__ import annotations

import errno
import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

try:
    from scripts import settings
except ImportError:
    import settings  # type: ignore[no-redef]
from adapters.base import PublishResult  # noqa: E402

try:
    from scripts.errors import StateCorruptionError, StateError, StateLockTimeout
except ImportError:
    from errors import StateCorruptionError, StateError, StateLockTimeout

STATE_PATH = ROOT / "state.json"
CURRENT_SCHEMA_VERSION = "4.0"

STATUS_PUBLISHED_VERIFIED = "published_verified"
STATUS_SUBMITTED_UNVERIFIED = "submitted_unverified"
STATUS_FAILED = "failed"
STATUS_PENDING = "pending"
STATUS_IN_PROGRESS = "in_progress"
STATUS_SKIPPED = "skipped"

TERMINAL_PLATFORM_STATUSES = {
    STATUS_PUBLISHED_VERIFIED,
    STATUS_SUBMITTED_UNVERIFIED,
    STATUS_SKIPPED,
}

NON_RETRYABLE_SUCCESS_STATUSES = {
    STATUS_PUBLISHED_VERIFIED,
    STATUS_SUBMITTED_UNVERIFIED,
}

_HELD_LOCKS = threading.local()
_THREAD_LOCKS: dict[str, threading.Lock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _held_locks() -> set[str]:
    locks = getattr(_HELD_LOCKS, "paths", None)
    if locks is None:
        locks = set()
        _HELD_LOCKS.paths = locks
    return locks


def _resolved(path: Path) -> str:
    return str(path.resolve())


def _thread_lock_for(lock_path: Path) -> threading.Lock:
    key = _resolved(lock_path)
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


def _ensure_lock_byte(lock_file: Any) -> None:
    lock_file.seek(0, os.SEEK_END)
    if lock_file.tell() == 0:
        lock_file.write(b"\0")
        lock_file.flush()
    lock_file.seek(0)


def _acquire_os_lock(lock_file: Any, timeout: float) -> None:
    started = time.monotonic()
    while True:
        try:
            if os.name == "nt":
                import msvcrt

                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError as exc:
            if time.monotonic() - started >= timeout:
                raise StateLockTimeout(
                    f"timed out after {timeout:.1f}s waiting for state lock"
                ) from exc
            time.sleep(0.05)


def _release_os_lock(lock_file: Any) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


@contextmanager
def _state_lock(target: Path, timeout: float = 30.0) -> Iterator[None]:
    """Serialize state access across threads and processes."""
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.with_name(target.name + ".lock")
    thread_lock = _thread_lock_for(lock_path)
    if not thread_lock.acquire(timeout=timeout):
        raise StateLockTimeout(f"timed out after {timeout:.1f}s waiting for state lock")

    lock_file = None
    try:
        lock_file = open(lock_path, "a+b")
        if os.name == "nt":
            _ensure_lock_byte(lock_file)
        _acquire_os_lock(lock_file, timeout)
        yield
    finally:
        if lock_file is not None:
            _release_os_lock(lock_file)
            lock_file.close()
        thread_lock.release()


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / (
        f"{target.name}.tmp.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}"
    )
    journal = target.with_name(target.name + ".next")
    try:
        tmp_path.write_text(content, encoding="utf-8")
        try:
            os.replace(tmp_path, target)
        except OSError as err:
            if getattr(err, "errno", None) not in (errno.EBUSY, errno.EXDEV, errno.EPERM):
                raise
            os.replace(tmp_path, journal)
            with open(journal, "rb") as src, open(target, "wb") as dst:
                dst.write(src.read())
                dst.flush()
                os.fsync(dst.fileno())
            journal.unlink(missing_ok=True)
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _save_state_locked(data: dict, target: Path) -> None:
    content = json.dumps(data, indent=2, ensure_ascii=False)
    json.loads(content)
    _atomic_write_text(target, content)
    backup = target.with_name(target.name + ".bak")
    _atomic_write_text(backup, content)


def _clean_state() -> dict:
    try:
        cfg = settings.load()
    except Exception:
        cfg = {}
    return {
        "version": CURRENT_SCHEMA_VERSION,
        "handle": cfg.get("handle", ""),
        "ai_update_day": 0,
        "last_ai_update": None,
        "posts": [],
        "videos": [],
    }


def _quarantine_corrupt(target: Path, exc: Exception) -> Path:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    corrupt_path = target.with_name(f"{target.name}.corrupt.{timestamp}")
    try:
        os.replace(target, corrupt_path)
    except OSError:
        try:
            corrupt_path.write_bytes(target.read_bytes())
            target.unlink()
        except OSError:
            pass
    print(
        f"[WARN] Failed to read {target}: {exc}. Quarantined as {corrupt_path}.",
        file=sys.stderr,
    )
    return corrupt_path


def migrate_state(data: dict) -> dict:
    """Migrate legacy state to schema v4.0 without losing history or unknown fields."""
    if not isinstance(data, dict):
        raise ValueError("state root must be a JSON object")

    version = str(data.get("version", "1.0"))
    migrated = dict(data)
    migrated["version"] = CURRENT_SCHEMA_VERSION
    if version != CURRENT_SCHEMA_VERSION:
        migrated.setdefault("migrated_from", version)

    posts = data.get("posts", [])
    if not isinstance(posts, list):
        raise ValueError("state.posts must be a list")

    migrated_posts = []
    for post in posts:
        if not isinstance(post, dict):
            continue
        p_copy = dict(post)
        platforms = p_copy.get("platforms")
        if not isinstance(platforms, dict):
            platforms = {}
            tweet_url = p_copy.get("tweet_url")
            verified = bool(p_copy.get("verified", False))
            platform_name = p_copy.get("platform") or "x"
            if verified:
                status = STATUS_PUBLISHED_VERIFIED
            elif tweet_url:
                status = STATUS_SUBMITTED_UNVERIFIED
            else:
                status = STATUS_FAILED
            platforms[platform_name] = {
                "status": status,
                "url": tweet_url or p_copy.get("url"),
                "verified": verified,
                "at": p_copy.get("at"),
                "error": p_copy.get("error"),
            }
        else:
            normalized = {}
            for platform_name, record in platforms.items():
                if not isinstance(record, dict):
                    normalized[platform_name] = {"status": str(record)}
                    continue
                rec = dict(record)
                if rec.get("status") == "published":
                    rec["status"] = (
                        STATUS_PUBLISHED_VERIFIED
                        if bool(rec.get("verified", False))
                        else STATUS_SUBMITTED_UNVERIFIED
                    )
                normalized[platform_name] = rec
            platforms = normalized

        p_copy["platforms"] = platforms
        if "date" not in p_copy:
            at_val = p_copy.get("at", "")
            if at_val:
                try:
                    p_copy["date"] = datetime.fromisoformat(
                        str(at_val).replace("Z", "+00:00")
                    ).strftime("%Y-%m-%d")
                except Exception:
                    p_copy["date"] = ""
            else:
                p_copy["date"] = ""
        migrated_posts.append(p_copy)

    migrated["posts"] = migrated_posts
    videos = data.get("videos", [])
    if not isinstance(videos, list):
        raise ValueError("state.videos must be a list")
    migrated["videos"] = [dict(v) for v in videos if isinstance(v, dict)]
    return migrated


def load_state(path: Path | None = None) -> dict:
    """Load and migrate state, quarantining corruption and restoring the backup."""
    target = Path(path) if path else STATE_PATH
    journal = target.with_name(target.name + ".next")
    if journal.exists():
        try:
            raw = json.loads(journal.read_text(encoding="utf-8"))
        except Exception:
            try:
                journal.unlink()
            except OSError:
                pass
        else:
            migrated = migrate_state(raw)
            _atomic_write_text(
                target,
                json.dumps(migrated, indent=2, ensure_ascii=False),
            )
            try:
                journal.unlink()
            except OSError:
                pass
            return migrated

    if not target.exists():
        return _clean_state()

    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        return migrate_state(raw)
    except Exception as exc:
        corrupt_path = _quarantine_corrupt(target, exc)
        backup = target.with_name(target.name + ".bak")
        if backup.exists():
            try:
                raw_backup = json.loads(backup.read_text(encoding="utf-8"))
                migrated = migrate_state(raw_backup)
                _atomic_write_text(
                    target,
                    json.dumps(migrated, indent=2, ensure_ascii=False),
                )
                print(
                    f"[WARN] Restored {target} from {backup.name}.",
                    file=sys.stderr,
                )
                return migrated
            except Exception as backup_exc:
                raise StateCorruptionError(
                    f"{target} is corrupt ({exc}); backup {backup.name} is unusable "
                    f"({backup_exc}); quarantined at {corrupt_path}"
                ) from backup_exc

        raise StateCorruptionError(
            f"{target} is corrupt ({exc}); no valid backup was available; "
            f"quarantined at {corrupt_path}"
        ) from exc


def save_state(data: dict, path: Path | None = None) -> None:
    target = Path(path) if path else STATE_PATH
    if _resolved(target) in _held_locks():
        _save_state_locked(data, target)
        return

    with _state_lock(target):
        _save_state_locked(data, target)


@contextmanager
def state_transaction(path: Path | None = None, timeout: float = 30.0) -> Iterator[dict]:
    """Lock, load, yield for mutation, then atomically save on clean exit."""
    target = Path(path) if path else STATE_PATH
    with _state_lock(target, timeout=timeout):
        resolved = _resolved(target)
        _held_locks().add(resolved)
        try:
            state = load_state(target)
            yield state
            _save_state_locked(state, target)
        finally:
            _held_locks().discard(resolved)


# ------------------------------------------------------------------ Video Queue Helpers

def find_video_entry(
    state: dict,
    *,
    video_id: str | None = None,
    drive_file_id: str | None = None,
    local_path: str | None = None,
) -> dict | None:
    """Locate a video queue record by video_id, drive_file_id, or active local_path."""
    for entry in state.get("videos", []):
        if not isinstance(entry, dict):
            continue
        if video_id and entry.get("video_id") == video_id:
            return entry
        if drive_file_id and entry.get("drive_file_id") == drive_file_id:
            return entry
        if local_path and entry.get("local_path") == local_path and entry.get("status") not in ("completed", "completed_with_skips", "failed"):
            return entry
    return None


def enqueue_video(
    video_record: dict[str, Any],
    target_platforms: list[str],
    max_retries: int = 3,
    path: Path | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Atomically enqueue a discovered video if not already tracked in state.json."""
    target = Path(path) if path else STATE_PATH
    vid = str(video_record.get("video_id") or "").strip()
    if not vid:
        raise StateError("video_record must include a non-empty video_id")

    drive_id = video_record.get("drive_file_id")
    local_path = video_record.get("local_path")
    now_iso = datetime.now(timezone.utc).isoformat()

    with state_transaction(target) as state:
        existing = find_video_entry(
            state,
            video_id=vid,
            drive_file_id=drive_id,
            local_path=local_path,
        )
        if existing is not None:
            return False, dict(existing)

        platforms_map: dict[str, dict[str, Any]] = {}
        for plat in target_platforms:
            platforms_map[plat] = {
                "status": STATUS_PENDING,
                "retries": 0,
                "max_retries": int(max_retries),
                "url": None,
                "post_id": None,
                "verified": False,
                "error": None,
                "reserved_at": None,
                "last_attempt_at": None,
                "published_at": None,
            }

        entry = {
            "video_id": vid,
            "filename": video_record.get("filename", ""),
            "local_path": local_path or "",
            "source": video_record.get("source", "local"),
            "drive_file_id": drive_id,
            "size_bytes": int(video_record.get("size_bytes", 0) or 0),
            "status": "queued",
            "queued_at": now_iso,
            "started_at": None,
            "completed_at": None,
            "archived_path": None,
            "post_action_taken": None,
            "metadata": dict(video_record.get("metadata") or {}),
            "platforms": platforms_map,
        }
        state.setdefault("videos", []).append(entry)
        return True, dict(entry)


def get_actionable_platforms(
    video_entry: dict[str, Any],
    target_platforms: list[str] | None = None,
    max_retries: int = 3,
    include_interrupted_in_progress: bool = False,
) -> list[str]:
    """Return platforms that still need publishing or retry (never double-posts)."""
    platforms = video_entry.get("platforms") or {}
    candidates = list(target_platforms) if target_platforms is not None else list(platforms.keys())
    out: list[str] = []
    for plat in candidates:
        rec = platforms.get(plat)
        if rec is None:
            out.append(plat)
            continue
        status = rec.get("status")
        retries = int(rec.get("retries", 0) or 0)
        plat_max = int(rec.get("max_retries", max_retries) or max_retries)
        if status in TERMINAL_PLATFORM_STATUSES:
            continue
        if status == STATUS_PENDING:
            out.append(plat)
        elif status == STATUS_FAILED and retries < plat_max:
            out.append(plat)
        elif status == STATUS_IN_PROGRESS and include_interrupted_in_progress:
            out.append(plat)
    return out


def get_next_queued_video(
    state: dict,
    target_platforms: list[str],
    max_retries: int = 3,
) -> dict[str, Any] | None:
    """Return the next video requiring work (resumes partial_failed before queued)."""
    videos = [v for v in state.get("videos", []) if isinstance(v, dict)]
    for priority_statuses in ({"partial_failed", "in_progress"}, {"queued"}):
        for entry in videos:
            if entry.get("status") not in priority_statuses:
                continue
            actionable = get_actionable_platforms(
                entry,
                target_platforms=target_platforms,
                max_retries=max_retries,
                include_interrupted_in_progress=(entry.get("status") == "partial_failed"),
            )
            if actionable:
                return entry
    return None


def reserve_video_platform(
    video_id: str,
    platform: str,
    max_retries: int = 3,
    allow_interrupted_in_progress: bool = False,
    path: Path | None = None,
    timeout: float = 30.0,
) -> tuple[bool, int]:
    """Atomically reserve one platform for a video to prevent double-posts."""
    target = Path(path) if path else STATE_PATH
    now_iso = datetime.now(timezone.utc).isoformat()

    with state_transaction(target, timeout=timeout) as state:
        entry = find_video_entry(state, video_id=video_id)
        if entry is None:
            return False, 0

        platforms = entry.setdefault("platforms", {})
        rec = platforms.get(platform)
        if rec is None:
            rec = {
                "status": STATUS_PENDING,
                "retries": 0,
                "max_retries": int(max_retries),
                "url": None,
                "post_id": None,
                "verified": False,
                "error": None,
            }
            platforms[platform] = rec

        status = rec.get("status")
        retries = int(rec.get("retries", 0) or 0)
        plat_max = int(rec.get("max_retries", max_retries) or max_retries)

        if status in TERMINAL_PLATFORM_STATUSES:
            return False, retries
        if status == STATUS_IN_PROGRESS and not allow_interrupted_in_progress:
            return False, retries
        if status == STATUS_FAILED and retries >= plat_max:
            return False, retries

        rec["status"] = STATUS_IN_PROGRESS
        rec["reserved_at"] = now_iso
        rec["pid"] = os.getpid()
        if not entry.get("started_at"):
            entry["started_at"] = now_iso
        entry["status"] = "in_progress"
        return True, retries


def is_video_terminal(
    video_entry: dict[str, Any],
    target_platforms: list[str] | None = None,
) -> bool:
    """Return True when every targeted platform on the video is in a terminal state."""
    platforms = video_entry.get("platforms") or {}
    if not platforms:
        return False
    keys = list(target_platforms) if target_platforms is not None else list(platforms.keys())
    if not keys:
        return False
    return all(
        isinstance(platforms.get(k), dict) and platforms[k].get("status") in TERMINAL_PLATFORM_STATUSES
        for k in keys
    )


def record_video_platform_result(
    video_id: str,
    platform: str,
    result: PublishResult | dict[str, Any],
    max_retries: int = 3,
    target_platforms: list[str] | None = None,
    path: Path | None = None,
) -> dict[str, Any]:
    """Record a single platform's publish outcome and update retry/terminal state."""
    target = Path(path) if path else STATE_PATH
    now_iso = datetime.now(timezone.utc).isoformat()

    if isinstance(result, PublishResult):
        success = bool(result.success)
        verified = bool(result.verified)
        url = result.url
        post_id = result.post_id
        error = result.error
    else:
        success = bool(result.get("success", False))
        verified = bool(result.get("verified", False))
        url = result.get("url")
        post_id = result.get("post_id")
        error = result.get("error")

    with state_transaction(target) as state:
        entry = find_video_entry(state, video_id=video_id)
        if entry is None:
            raise StateError(f"video_id not found in state: {video_id}")

        platforms = entry.setdefault("platforms", {})
        rec = platforms.get(platform) or {}
        retries = int(rec.get("retries", 0) or 0)
        plat_max = int(rec.get("max_retries", max_retries) or max_retries)

        if success and verified:
            status = STATUS_PUBLISHED_VERIFIED
            published_at = now_iso
        elif success:
            status = STATUS_SUBMITTED_UNVERIFIED
            published_at = now_iso
        else:
            retries += 1
            published_at = rec.get("published_at")
            status = STATUS_SKIPPED if retries >= plat_max else STATUS_FAILED

        platforms[platform] = {
            "status": status,
            "retries": retries,
            "max_retries": plat_max,
            "url": url,
            "post_id": post_id,
            "verified": verified,
            "error": error,
            "reserved_at": rec.get("reserved_at"),
            "last_attempt_at": now_iso,
            "published_at": published_at,
        }

        if is_video_terminal(entry, target_platforms=target_platforms):
            check_keys = list(target_platforms) if target_platforms is not None else list(platforms.keys())
            statuses = [
                platforms[k].get("status")
                for k in check_keys
                if isinstance(platforms.get(k), dict)
            ]
            if all(s in NON_RETRYABLE_SUCCESS_STATUSES for s in statuses):
                entry["status"] = "completed"
            elif any(s in NON_RETRYABLE_SUCCESS_STATUSES for s in statuses):
                entry["status"] = "completed_with_skips"
            else:
                entry["status"] = "failed"
            entry["completed_at"] = now_iso
        else:
            entry["status"] = "partial_failed"

        return dict(entry)


def mark_video_post_action(
    video_id: str,
    action: str,
    archived_path: str | None = None,
    path: Path | None = None,
) -> dict[str, Any]:
    """Record archive/delete completion for a finished video."""
    target = Path(path) if path else STATE_PATH
    with state_transaction(target) as state:
        entry = find_video_entry(state, video_id=video_id)
        if entry is None:
            raise StateError(f"video_id not found in state: {video_id}")
        entry["post_action_taken"] = action
        entry["archived_path"] = archived_path
        entry["cleaned_up_at"] = datetime.now(timezone.utc).isoformat()
        return dict(entry)


# ------------------------------------------------------------------ Slot Ledger Helpers (Text Rotation / Compatibility)

def get_slot_entry(state: dict, date: str, slot: str) -> dict | None:
    for post in state.get("posts", []):
        if post.get("slot") == slot and (post.get("date") == date or not date):
            return post
    return None


def get_platform_status(state: dict, date: str, slot: str, platform: str) -> dict | None:
    entry = get_slot_entry(state, date, slot)
    if not entry or "platforms" not in entry:
        return None
    return entry["platforms"].get(platform)


def is_platform_done(state: dict, date: str, slot: str, platform: str) -> bool:
    status = get_platform_status(state, date, slot, platform)
    if not status:
        return False
    return status.get("status") == STATUS_PUBLISHED_VERIFIED


def get_pending_platforms(state: dict, date: str, slot: str, target_platforms: list[str]) -> list[str]:
    return [p for p in target_platforms if not is_platform_done(state, date, slot, p)]


def is_slot_fully_published(state: dict, date: str, slot: str, target_platforms: list[str]) -> bool:
    if not target_platforms:
        return False
    return len(get_pending_platforms(state, date, slot, target_platforms)) == 0


def has_idempotency_key(state: dict, key: str) -> bool:
    return get_idempotency_record(state, key) is not None


def get_idempotency_record(state: dict, key: str) -> dict | None:
    for post in state.get("posts", []):
        if not isinstance(post, dict):
            continue
        keys = post.get("idempotency_keys")
        if isinstance(keys, dict) and key in keys:
            platform = keys[key]
            record = post.get("platforms", {}).get(platform)
            if isinstance(record, dict):
                return record
        for record in post.get("platforms", {}).values():
            if isinstance(record, dict) and record.get("idempotency_key") == key:
                return record
    return None


def reserve_idempotency(
    key: str,
    platform: str,
    force: bool = False,
    allow_failed: bool = False,
    path: Path | None = None,
    timeout: float = 30.0,
) -> bool:
    try:
        date_slot, _key_platform = key.rsplit(":", 1)
        date, slot = date_slot.split(":", 1)
    except ValueError as exc:
        raise StateError(f"invalid idempotency key: {key}") from exc

    target = Path(path) if path else STATE_PATH
    with state_transaction(target, timeout=timeout) as state:
        existing = get_idempotency_record(state, key)
        if existing is not None and not force:
            if not (existing.get("status") == STATUS_FAILED and allow_failed):
                return False

        attempt = int(existing.get("attempt", 1) or 1) + 1 if existing else 1
        now_iso = datetime.now(timezone.utc).isoformat()

        entry = get_slot_entry(state, date, slot)
        if not entry:
            entry = {
                "date": date,
                "slot": slot,
                "kind": "value",
                "at": now_iso,
                "text": "",
                "platforms": {},
            }
            state.setdefault("posts", []).append(entry)

        entry.setdefault("platforms", {})[platform] = {
            "status": STATUS_PENDING,
            "idempotency_key": key,
            "reserved_at": now_iso,
            "pid": os.getpid(),
            "attempt": attempt,
            "verified": False,
            "url": None,
            "post_id": None,
            "error": None,
            "at": None,
        }
        entry.setdefault("idempotency_keys", {})[key] = platform
        return True


def _record_platform_status_locked(
    state: dict,
    date: str,
    slot: str,
    platform: str,
    result: PublishResult | dict[str, Any],
    text: str = "",
    kind: str = "value",
    idempotency_key: str | None = None,
) -> dict:
    if isinstance(result, PublishResult):
        success = result.success
        url = result.url
        verified = result.verified
        error = result.error
        post_id = result.post_id
    else:
        success = bool(result.get("success", False))
        url = result.get("url")
        verified = bool(result.get("verified", False))
        error = result.get("error")
        post_id = result.get("post_id")

    if success and verified:
        status = STATUS_PUBLISHED_VERIFIED
    elif success:
        status = STATUS_SUBMITTED_UNVERIFIED
    else:
        status = STATUS_FAILED

    now_iso = datetime.now(timezone.utc).isoformat()
    entry = get_slot_entry(state, date, slot)
    if not entry:
        entry = {
            "date": date,
            "slot": slot,
            "kind": kind,
            "at": now_iso,
            "text": text,
            "platforms": {},
        }
        state.setdefault("posts", []).append(entry)

    if not entry.get("text") and text:
        entry["text"] = text

    existing = entry.setdefault("platforms", {}).get(platform) or {}
    key = idempotency_key if idempotency_key is not None else existing.get("idempotency_key")

    entry["platforms"][platform] = {
        "status": status,
        "url": url,
        "post_id": post_id,
        "verified": bool(verified),
        "at": now_iso,
        "error": error,
        "idempotency_key": key,
        "attempt": int(existing.get("attempt", 1) or 1),
        "reserved_at": existing.get("reserved_at"),
    }
    if key:
        entry.setdefault("idempotency_keys", {})[key] = platform

    if platform == "x":
        if success:
            entry["tweet_url"] = url
            entry["at"] = now_iso
        entry["verified"] = bool(verified) if success else False

    return state


def record_platform_status(
    state: dict,
    date: str,
    slot: str,
    platform: str,
    result: PublishResult | dict[str, Any],
    text: str = "",
    kind: str = "value",
    auto_save: bool = True,
    path: Path | None = None,
    idempotency_key: str | None = None,
) -> dict:
    if not auto_save:
        return _record_platform_status_locked(
            state,
            date,
            slot,
            platform,
            result,
            text=text,
            kind=kind,
            idempotency_key=idempotency_key,
        )

    target = Path(path) if path else STATE_PATH
    with state_transaction(target) as fresh:
        _record_platform_status_locked(
            fresh,
            date,
            slot,
            platform,
            result,
            text=text,
            kind=kind,
            idempotency_key=idempotency_key,
        )
        state.clear()
        state.update(fresh)
    return state
