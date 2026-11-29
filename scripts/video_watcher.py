#!/usr/bin/env python
"""Dual Video Watcher (Local Folder + Google Drive), Metadata Resolver, & Queue Runner.

Watches a local directory and optionally a Google Drive folder for new ``.mp4``
videos, resolves metadata (sidecar ``.json``/``.txt`` -> LLM fallback -> fixed CTA),
queues entries into ``state.json`` with crash-safe idempotency, dispatches due
slots across active platform adapters with per-platform retry (max 3 retries on
failed platforms only), sends Telegram summary alerts, and archives/deletes
completed videos.

CLI:
  python scripts/video_watcher.py scan      # Scan local + Drive and enqueue new .mp4s
  python scripts/video_watcher.py status    # Print queued/in-progress/completed videos
  python scripts/video_watcher.py run-once  # Scan + publish if a 3x/day slot is due
  python scripts/video_watcher.py run-once --now  # Scan + publish next video immediately
  python scripts/video_watcher.py watch     # Continuous watcher + scheduler daemon
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

try:
    from scripts import due, ledger, llm, notify, settings
except ImportError:
    import due  # type: ignore[no-redef]
    import ledger  # type: ignore[no-redef]
    import llm  # type: ignore[no-redef]
    import notify  # type: ignore[no-redef]
    import settings  # type: ignore[no-redef]
from adapters.base import PublishPayload, PublishResult  # noqa: E402
from scripts.platform_limits import LIMITS, count_for, normalise_hashtags, truncate_words  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

_HASHTAG_RE = re.compile(r"(?<!\w)#\w+")
_TEMP_PREFIXES = (".", "~")
_TEMP_SUFFIXES = (".part", ".tmp", ".crdownload", ".download")


# ------------------------------------------------------------------ Metadata & CTA

def compute_video_id(video_path: Path, drive_file_id: str | None = None) -> str:
    """Return a deterministic ID for a video so re-scans never duplicate it."""
    if drive_file_id:
        raw = f"gdrive:{drive_file_id}:{video_path.name}"
    else:
        stat = video_path.stat()
        raw = f"local:{video_path.name}:{stat.st_size}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def load_sidecar_metadata(video_path: Path) -> dict[str, Any] | None:
    """Read optional sidecar ``<stem>.json`` or ``<stem>.txt`` beside the video."""
    json_sidecar = video_path.with_suffix(".json")
    if json_sidecar.is_file():
        try:
            data = json.loads(json_sidecar.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                raw_tags = data.get("hashtags") or data.get("tags") or []
                if isinstance(raw_tags, str):
                    raw_tags = raw_tags.split()
                tags = [t if str(t).startswith("#") else f"#{t}" for t in raw_tags if str(t).strip()]
                title = str(data.get("title") or "").strip()
                caption = str(data.get("caption") or data.get("description") or title).strip()
                return {
                    "title": title,
                    "caption": caption,
                    "hashtags": tags,
                    "source": "sidecar_json",
                }
        except Exception as exc:
            print(f"[WATCHER] Invalid sidecar JSON {json_sidecar.name}: {exc}", file=sys.stderr)

    txt_sidecar = video_path.with_suffix(".txt")
    if txt_sidecar.is_file():
        try:
            raw_text = txt_sidecar.read_text(encoding="utf-8").strip()
            if raw_text:
                lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
                inline_tags = _HASHTAG_RE.findall(raw_text)
                if len(lines) > 1 and len(lines[0]) <= 100:
                    title = lines[0]
                    caption = "\n".join(lines[1:]).strip()
                else:
                    title = lines[0][:90]
                    caption = raw_text
                # Strip inline hashtags from caption body so we don't duplicate them later
                clean_caption = _HASHTAG_RE.sub("", caption).strip()
                return {
                    "title": title,
                    "caption": clean_caption or title,
                    "hashtags": inline_tags,
                    "source": "sidecar_txt",
                }
        except Exception as exc:
            print(f"[WATCHER] Invalid sidecar TXT {txt_sidecar.name}: {exc}", file=sys.stderr)

    return None


def append_cta_and_fit(
    body: str,
    hashtags: list[str],
    cta: str,
    platform: str | None = None,
    max_chars: int | None = None,
) -> str:
    """Assemble ``body + hashtags + cta``, preserving the CTA verbatim within platform limits."""
    clean_body = (body or "").strip()
    clean_cta = (cta or "").strip()
    clean_tags = normalise_hashtags(hashtags, platform or "instagram") if hashtags else []
    if platform:
        clean_tags = normalise_hashtags(hashtags, platform)
    tags_str = " ".join(clean_tags).strip()

    # Do not duplicate CTA if sidecar text already contains it
    if clean_cta and clean_cta.lower() in clean_body.lower():
        clean_cta = ""

    parts = [p for p in (clean_body, tags_str, clean_cta) if p]
    combined = "\n\n".join(parts)

    limit = max_chars
    if limit is None and platform:
        p_lim = LIMITS.get(platform.lower())
        if p_lim:
            limit = int(p_lim["max"])
    if limit is None:
        return combined

    measurer = platform or "instagram"
    if count_for(measurer, combined) <= limit:
        return combined

    # Preserve CTA first, then body, then hashtags
    cta_block = f"\n\n{clean_cta}" if clean_cta else ""
    cta_cost = count_for(measurer, cta_block)
    if cta_cost >= limit:
        return truncate_words(clean_cta or combined, limit, measurer, ellipsis="")

    # Try body + cta without hashtags
    if clean_body:
        body_plus_cta = f"{clean_body}{cta_block}".strip()
        if count_for(measurer, body_plus_cta) <= limit:
            # Fit as many tags as possible in remaining budget
            kept_tags: list[str] = []
            for tag in clean_tags:
                cand_tags = " ".join([*kept_tags, tag])
                cand = "\n\n".join(p for p in (clean_body, cand_tags, clean_cta) if p)
                if count_for(measurer, cand) <= limit:
                    kept_tags.append(tag)
                else:
                    break
            return "\n\n".join(p for p in (clean_body, " ".join(kept_tags), clean_cta) if p)

        budget_for_body = limit - cta_cost
        trimmed_body = truncate_words(clean_body, budget_for_body, measurer, ellipsis="...")
        return f"{trimmed_body}{cta_block}".strip()

    return truncate_words(combined, limit, measurer, ellipsis="...")


def resolve_video_metadata(video_path: Path, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Resolve title, caption, hashtags, and fixed CTA for a video file."""
    c = cfg or settings.load()
    cap_cfg = c.get("caption") or {}
    niche = str(cap_cfg.get("niche") or "affiliate marketing")
    tone = str(cap_cfg.get("tone") or "engaging, direct affiliate creator")
    cta = str(cap_cfg.get("cta") or settings.DEFAULT_CTA).strip()
    append_cta = bool(cap_cfg.get("append_cta", True))
    default_tags = list(cap_cfg.get("default_hashtags") or ["#affiliatemarketing", "#bonuscontent", "#mustwatch"])
    max_tags = int(cap_cfg.get("max_hashtags", 5) or 5)

    sidecar = load_sidecar_metadata(video_path)
    if sidecar and sidecar.get("title") and sidecar.get("hashtags"):
        title = sidecar["title"]
        caption = sidecar["caption"]
        hashtags = sidecar["hashtags"][:max_tags]
        source = sidecar["source"]
    else:
        hint = sidecar.get("caption", "") if sidecar else ""
        generated = llm.generate_video_metadata(
            filename=video_path.name,
            niche=niche,
            tone=tone,
            hint_text=hint,
            default_hashtags=default_tags,
            max_hashtags=max_tags,
            cfg=c,
        )
        title = (sidecar.get("title") if sidecar else "") or generated["title"]
        caption = (sidecar.get("caption") if sidecar else "") or generated["caption"]
        hashtags = (sidecar.get("hashtags") if sidecar and sidecar.get("hashtags") else generated["hashtags"])[:max_tags]
        source = sidecar["source"] if sidecar else generated["source"]

    effective_cta = cta if append_cta else ""
    full_caption = append_cta_and_fit(caption, hashtags, effective_cta)
    return {
        "title": title,
        "caption": caption,
        "hashtags": hashtags,
        "cta": effective_cta,
        "full_caption": full_caption,
        "source": source,
    }


# ------------------------------------------------------------------ Local & Google Drive Watchers

def _is_stable_video_file(path: Path, allowed_exts: tuple[str, ...], stable_seconds: float) -> bool:
    if not path.is_file():
        return False
    name = path.name.lower()
    if name.startswith(_TEMP_PREFIXES) or name.endswith(_TEMP_SUFFIXES):
        return False
    if path.suffix.lower() not in allowed_exts:
        return False
    try:
        stat = path.stat()
    except OSError:
        return False
    if stat.st_size <= 0:
        return False
    if stable_seconds > 0 and (time.time() - stat.st_mtime) < stable_seconds:
        return False
    return True


def scan_local_videos(
    cfg: dict[str, Any] | None = None,
    state_path: Path | None = None,
    source_map: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Scan local watcher directory for new ``.mp4`` files and enqueue into state.json."""
    c = cfg or settings.load()
    wcfg = c.get("watcher") or {}
    local_dir = settings.resolve_path(wcfg.get("local_dir") or "./incoming_videos")
    local_dir.mkdir(parents=True, exist_ok=True)

    exts = tuple(str(e).lower() for e in (wcfg.get("extensions") or [".mp4"]))
    stable_sec = float(wcfg.get("stable_seconds", 3) or 0)
    target_platforms = settings.get_enabled_video_platforms(c)
    max_retries = int((c.get("publish") or {}).get("max_retries", 3) or 3)

    enqueued: list[dict[str, Any]] = []
    source_map = source_map or {}

    for candidate in sorted(local_dir.iterdir(), key=lambda p: p.name.lower()):
        drive_id = source_map.get(candidate.name)
        eff_stable = 0 if drive_id else stable_sec
        if not _is_stable_video_file(candidate, exts, eff_stable):
            continue
        vid = compute_video_id(candidate, drive_file_id=drive_id)
        meta = resolve_video_metadata(candidate, cfg=c)
        record = {
            "video_id": vid,
            "filename": candidate.name,
            "local_path": str(candidate.resolve()),
            "source": "gdrive" if drive_id else "local",
            "drive_file_id": drive_id,
            "size_bytes": candidate.stat().st_size,
            "metadata": meta,
        }
        added, stored = ledger.enqueue_video(
            record,
            target_platforms=target_platforms,
            max_retries=max_retries,
            path=state_path,
        )
        if added:
            enqueued.append(stored)
            print(f"[WATCHER] Enqueued {candidate.name} (id={vid}, meta={meta['source']})")

    return enqueued


def _build_gdrive_service(gcfg: dict[str, Any]) -> Any:
    """Construct an authenticated Google Drive v3 API service."""
    from googleapiclient.discovery import build

    cred_raw = os.environ.get("GDRIVE_CREDENTIALS_FILE") or gcfg.get("credentials_file") or ""
    cred_path = settings.resolve_path(cred_raw) if cred_raw else None
    if not cred_path or not cred_path.exists():
        raise FileNotFoundError(f"Google Drive credentials file not found: {cred_path}")

    scopes = ["https://www.googleapis.com/auth/drive.readonly"]
    info = json.loads(cred_path.read_text(encoding="utf-8"))
    if info.get("type") == "service_account":
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_file(str(cred_path), scopes=scopes)
        return build("drive", "v3", credentials=creds, cache_discovery=False)

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    token_raw = gcfg.get("token_file") or "credentials/gdrive-token.json"
    token_path = settings.resolve_path(token_raw)
    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), scopes)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(cred_path), scopes)
            creds = flow.run_local_server(port=0)
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(creds.to_json(), encoding="utf-8")
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def _download_drive_file(service: Any, file_id: str, dest_path: Path) -> Path:
    from googleapiclient.http import MediaIoBaseDownload

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(dest_path.name + ".part")
    request = service.files().get_media(fileId=file_id)
    with io.FileIO(tmp_path, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while not done:
            _status, done = downloader.next_chunk()
    os.replace(tmp_path, dest_path)
    return dest_path


def sync_google_drive(
    cfg: dict[str, Any] | None = None,
    state_path: Path | None = None,
) -> dict[str, str]:
    """Download new ``.mp4`` videos and sidecars from the configured Google Drive folder.

    Returns a mapping ``{local_filename: drive_file_id}`` for newly downloaded videos.
    """
    c = cfg or settings.load()
    wcfg = c.get("watcher") or {}
    gcfg = wcfg.get("google_drive") or {}
    if not gcfg.get("enabled", False):
        return {}

    folder_id = (os.environ.get("GDRIVE_FOLDER_ID") or gcfg.get("folder_id") or "").strip()
    if not folder_id or folder_id == "YOUR_GOOGLE_DRIVE_FOLDER_ID":
        print("[GDRIVE] Enabled in config, but folder_id is unset.", file=sys.stderr)
        return {}

    try:
        service = _build_gdrive_service(gcfg)
    except Exception as exc:
        print(f"[GDRIVE] Auth/init failed: {exc}", file=sys.stderr)
        return {}

    download_dir = settings.resolve_path(gcfg.get("download_dir") or wcfg.get("local_dir") or "./incoming_videos")
    download_dir.mkdir(parents=True, exist_ok=True)

    st = ledger.load_state(state_path)
    seen_ids = {
        v.get("drive_file_id")
        for v in st.get("videos", [])
        if isinstance(v, dict) and v.get("drive_file_id")
    }

    query = f"'{folder_id}' in parents and trashed = false"
    files: list[dict[str, Any]] = []
    page_token: str | None = None
    try:
        while True:
            req_kwargs: dict[str, Any] = {
                "q": query,
                "fields": "nextPageToken, files(id, name, mimeType, size)",
                "pageSize": 100,
            }
            if page_token:
                req_kwargs["pageToken"] = page_token
            resp = service.files().list(**req_kwargs).execute()
            files.extend(resp.get("files", []))
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
    except Exception as exc:
        print(f"[GDRIVE] Folder list failed: {exc}", file=sys.stderr)
        return {}

    by_name = {f.get("name"): f for f in files if f.get("name")}
    exts = tuple(str(e).lower() for e in (wcfg.get("extensions") or [".mp4"]))
    downloaded: dict[str, str] = {}

    for item in files:
        name = str(item.get("name") or "")
        file_id = str(item.get("id") or "")
        if not name or not file_id:
            continue
        if Path(name).suffix.lower() not in exts:
            continue
        if file_id in seen_ids:
            continue

        dest = download_dir / name
        if dest.exists():
            stem = Path(name).stem
            suffix = Path(name).suffix
            dest = download_dir / f"{file_id[:6]}_{stem}{suffix}"
        local_name = dest.name
        try:
            _download_drive_file(service, file_id, dest)
            downloaded[local_name] = file_id
            print(f"[GDRIVE] Downloaded {local_name} (drive_id={file_id})")

            stem = Path(name).stem
            for sidecar_ext in (".json", ".txt"):
                sc_name = f"{stem}{sidecar_ext}"
                if sc_name in by_name:
                    _download_drive_file(service, by_name[sc_name]["id"], dest.with_suffix(sidecar_ext))
        except Exception as exc:
            print(f"[GDRIVE] Download failed for {name}: {exc}", file=sys.stderr)

    return downloaded


def prune_old_archives(cfg: dict[str, Any] | None = None, now_ts: float | None = None) -> int:
    """Delete archived videos & sidecars older than ``archive_retention_days``."""
    c = cfg or settings.load()
    wcfg = c.get("watcher") or {}
    retention_days = int(wcfg.get("archive_retention_days", 14) or 0)
    if retention_days <= 0:
        return 0
    archive_dir = settings.resolve_path(wcfg.get("archive_dir") or "./archived_videos")
    if not archive_dir.exists() or not archive_dir.is_dir():
        return 0

    cutoff = (now_ts if now_ts is not None else time.time()) - (retention_days * 86400)
    removed = 0
    for item in archive_dir.iterdir():
        if not item.is_file():
            continue
        try:
            if item.stat().st_mtime < cutoff:
                item.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def scan_all(
    cfg: dict[str, Any] | None = None,
    state_path: Path | None = None,
    *,
    sync_drive: bool = True,
) -> list[dict[str, Any]]:
    """Run archive pruning, Google Drive sync (if enabled), and local folder scan."""
    c = cfg or settings.load()
    prune_old_archives(cfg=c)
    drive_map = sync_google_drive(cfg=c, state_path=state_path) if sync_drive else {}
    return scan_local_videos(cfg=c, state_path=state_path, source_map=drive_map)


# ------------------------------------------------------------------ Dispatch, Retry, Archive

def _dispatch_worker(adapter: Any, payload: PublishPayload, timeout: float) -> PublishResult:
    """Execute an adapter publish inside an isolated killable subprocess."""
    platform = adapter.platform_name.lower()
    fd, raw_result_path = tempfile.mkstemp(prefix="omnipost_video_", suffix=".json")
    os.close(fd)
    result_path = Path(raw_result_path)
    worker_input = {"platform": platform, **payload.to_dict()}

    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "scripts.publish_worker", "--result-file", str(result_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=str(ROOT),
        )
        try:
            stdout, stderr = proc.communicate(
                json.dumps(worker_input, ensure_ascii=False, default=str),
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.communicate(timeout=5)
            except Exception:
                pass
            return PublishResult(
                platform=platform,
                success=False,
                verified=False,
                error=f"publish worker timed out after {timeout:.0f}s",
            )

        if proc.returncode != 0 and not result_path.exists():
            err = (stderr or stdout or f"worker_exit_{proc.returncode}").strip()
            return PublishResult(platform=platform, success=False, verified=False, error=err)

        data = json.loads(result_path.read_text(encoding="utf-8"))
        res = PublishResult.from_dict(data)
        if not res.platform:
            res.platform = platform
        return res
    except Exception as exc:
        return PublishResult(platform=platform, success=False, verified=False, error=str(exc))
    finally:
        try:
            result_path.unlink(missing_ok=True)
        except OSError:
            pass


def cleanup_completed_video(
    video_entry: dict[str, Any],
    cfg: dict[str, Any] | None = None,
    state_path: Path | None = None,
    target_platforms: list[str] | None = None,
) -> str:
    """Archive or delete the local .mp4 (and sidecars) once all platforms are terminal."""
    c = cfg or settings.load()
    plat_map = video_entry.get("platforms") or {}
    check_platforms = target_platforms if target_platforms is not None else settings.get_enabled_video_platforms(c)
    if check_platforms and any(
        (plat_map.get(p) or {}).get("status") not in ledger.TERMINAL_PLATFORM_STATUSES
        for p in check_platforms
    ):
        return "deferred:pending_retry"

    wcfg = c.get("watcher") or {}
    action = str(wcfg.get("post_action") or "archive").lower()
    src = Path(video_entry.get("local_path") or "")
    vid = str(video_entry.get("video_id") or "")

    if not src.exists():
        ledger.mark_video_post_action(vid, f"{action}:missing", path=state_path)
        return f"{action}:missing"

    sidecars = [src.with_suffix(".json"), src.with_suffix(".txt")]
    if action == "delete":
        for p in [src, *sidecars]:
            if p.exists():
                p.unlink()
        ledger.mark_video_post_action(vid, "deleted", path=state_path)
        return "deleted"

    if action == "archive":
        archive_dir = settings.resolve_path(wcfg.get("archive_dir") or "./archived_videos")
        archive_dir.mkdir(parents=True, exist_ok=True)
        dest = archive_dir / src.name
        if dest.exists():
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
            dest = archive_dir / f"{src.stem}_{stamp}{src.suffix}"
        shutil.move(str(src), str(dest))
        for sc in sidecars:
            if sc.exists():
                sc_dest = dest.with_suffix(sc.suffix)
                shutil.move(str(sc), str(sc_dest))
        ledger.mark_video_post_action(vid, "archived", archived_path=str(dest), path=state_path)
        return f"archived:{dest}"

    ledger.mark_video_post_action(vid, "kept", path=state_path)
    return "kept"


def process_video(
    video_entry: dict[str, Any],
    slot_label: str = "manual",
    cfg: dict[str, Any] | None = None,
    state_path: Path | None = None,
    dry_run: bool = False,
    retry_delay_seconds: float = 5.0,
) -> dict[str, Any]:
    """Syndicate one video across enabled adapters with per-platform retry (max 3 retries).

    Retries ONLY failed platforms; never double-posts to platforms already marked
    ``published_verified`` or ``submitted_unverified``. Once all platforms are
    terminal, dispatches a Telegram summary alert and archives/deletes the file.
    """
    c = cfg or settings.load()
    vid = str(video_entry["video_id"])
    video_path = Path(video_entry["local_path"])
    max_retries = int((c.get("publish") or {}).get("max_retries", 3) or 3)
    timeout = float((c.get("publish") or {}).get("per_platform_timeout_seconds", 300) or 300)

    adapters = settings.get_active_adapters(c)
    adapter_map = {a.platform_name.lower(): a for a in adapters}
    target_platforms = [a.platform_name.lower() for a in adapters]

    if not adapters:
        return {"video_id": vid, "status": "no_adapters", "results": {}}

    meta = video_entry.get("metadata") or {}
    title = str(meta.get("title") or video_path.stem)
    caption = str(meta.get("caption") or title)
    hashtags = list(meta.get("hashtags") or [])
    cta = str(meta.get("cta") or "")

    if dry_run:
        return {
            "video_id": vid,
            "filename": video_entry.get("filename"),
            "dry_run": True,
            "target_platforms": target_platforms,
            "title": title,
            "full_caption": meta.get("full_caption") or append_cta_and_fit(caption, hashtags, cta),
        }

    # Loop until every targeted platform reaches a terminal state (success or skipped after max_retries)
    attempt_round = 0
    while True:
        st = ledger.load_state(state_path)
        current = ledger.find_video_entry(st, video_id=vid)
        if current is None:
            break

        actionable = ledger.get_actionable_platforms(
            current,
            target_platforms=target_platforms,
            max_retries=max_retries,
            include_interrupted_in_progress=True,
        )
        if not actionable:
            break

        attempt_round += 1
        had_retryable_failure = False
        had_auth_failure = False
        for plat in actionable:
            adapter = adapter_map.get(plat)
            if adapter is None:
                continue

            reserved, prior_retries = ledger.reserve_video_platform(
                vid,
                plat,
                max_retries=max_retries,
                allow_interrupted_in_progress=True,
                path=state_path,
            )
            if not reserved:
                continue

            plat_limit = min(
                int(adapter.capabilities.max_characters),
                int((LIMITS.get(plat) or {}).get("max", adapter.capabilities.max_characters)),
            )
            plat_tag_caps = (c.get("caption") or {}).get("platform_max_hashtags") or {}
            plat_max_tags = int(plat_tag_caps.get(plat, (c.get("caption") or {}).get("max_hashtags", 5)) or 5)
            plat_tags = hashtags[:plat_max_tags]
            plat_text = append_cta_and_fit(
                caption,
                plat_tags,
                cta,
                platform=plat,
                max_chars=plat_limit,
            )

            payload = PublishPayload(
                text=plat_text,
                media_paths=[video_path],
                media_type="video",
                extra_metadata={
                    "kind": "video",
                    "video_id": vid,
                    "title": title,
                    "hashtags": plat_tags,
                    "cta": cta,
                },
            )

            print(
                f"[PUBLISH] {video_path.name} -> {plat.upper()} "
                f"(attempt {prior_retries + 1}/{max_retries})"
            )
            res = _dispatch_worker(adapter, payload, timeout=timeout)
            updated = ledger.record_video_platform_result(
                vid,
                plat,
                res,
                max_retries=max_retries,
                target_platforms=target_platforms,
                path=state_path,
            )
            rec = (updated.get("platforms") or {}).get(plat) or {}
            err_lower = str(res.error or "").lower()
            if not res.success and any(
                tok in err_lower for tok in ("not logged in", "session expired", "no active x session", "login required")
            ):
                had_auth_failure = True
            elif rec.get("status") == ledger.STATUS_FAILED:
                had_retryable_failure = True

        # Re-check whether any failed platforms remain retryable
        st_after = ledger.load_state(state_path)
        entry_after = ledger.find_video_entry(st_after, video_id=vid)
        if not entry_after or had_auth_failure:
            break
        remaining = ledger.get_actionable_platforms(
            entry_after,
            target_platforms=target_platforms,
            max_retries=max_retries,
        )
        if not remaining:
            break
        if had_retryable_failure and retry_delay_seconds > 0:
            time.sleep(retry_delay_seconds * attempt_round)

    final_state = ledger.load_state(state_path)
    final_entry = ledger.find_video_entry(final_state, video_id=vid) or video_entry
    plat_results = {
        p: (final_entry.get("platforms") or {}).get(p, {})
        for p in target_platforms
    }

    # Build notify-compatible result mapping
    notify_map = {
        p: {
            "success": rec.get("status") in ledger.NON_RETRYABLE_SUCCESS_STATUSES,
            "verified": rec.get("status") == ledger.STATUS_PUBLISHED_VERIFIED,
            "status": rec.get("status"),
            "retries": rec.get("retries", 0),
            "url": rec.get("url"),
            "error": rec.get("error"),
        }
        for p, rec in plat_results.items()
    }
    try:
        notify.notify_publish(slot=slot_label, results=notify_map, video_name=video_entry.get("filename"))
    except Exception as exc:
        print(f"[NOTIFY] Alert dispatch failed: {exc}", file=sys.stderr)

    action_taken = cleanup_completed_video(
        final_entry,
        cfg=c,
        state_path=state_path,
        target_platforms=target_platforms,
    )
    return {
        "video_id": vid,
        "filename": final_entry.get("filename"),
        "status": final_entry.get("status"),
        "post_action": action_taken,
        "platforms": plat_results,
    }


@contextmanager
def _watcher_lock(state_path: Path | None = None, timeout: float = 2.0) -> Iterator[bool]:
    """Cross-process non-blocking/short-wait lock preventing concurrent watcher runs."""
    target = (state_path or ledger.STATE_PATH).with_suffix(".watcher.lock")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(target), os.O_CREAT | os.O_RDWR, 0o666)
    locked = False
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.1)
        yield locked
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def run_once(
    *,
    now_override: bool = False,
    dry_run: bool = False,
    sync_drive: bool = True,
    cfg: dict[str, Any] | None = None,
    state_path: Path | None = None,
) -> dict[str, Any]:
    """Scan local + Drive, then publish one video if a slot is due (or ``--now``)."""
    with _watcher_lock(state_path) as acquired:
        if not acquired:
            return {"status": "locked_busy", "newly_queued": 0}

        c = cfg or settings.load()
        newly_queued = scan_all(cfg=c, state_path=state_path, sync_drive=sync_drive)

        due_slot = None if now_override else due.next_due_slot(cfg=c)
        if not now_override and not due_slot:
            return {"status": "idle", "newly_queued": len(newly_queued)}

        st = ledger.load_state(state_path)
        target_platforms = settings.get_enabled_video_platforms(c)
        max_retries = int((c.get("publish") or {}).get("max_retries", 3) or 3)
        next_video = ledger.get_next_queued_video(st, target_platforms=target_platforms, max_retries=max_retries)
        if not next_video:
            return {"status": "queue_empty", "newly_queued": len(newly_queued), "slot": due_slot}

        slot_label = due_slot["slot"] if due_slot else "manual-now"
        result = process_video(
            next_video,
            slot_label=slot_label,
            cfg=c,
            state_path=state_path,
            dry_run=dry_run,
        )
        if due_slot and not dry_run:
            due.mark_slot_completed(due_slot["date"], due_slot["slot"], video_id=next_video["video_id"])

        return {"status": "processed", "newly_queued": len(newly_queued), "result": result}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("cmd", nargs="?", default="status", choices=["scan", "status", "run-once", "watch"])
    parser.add_argument("--now", action="store_true", help="Publish next queued video immediately regardless of slot time")
    parser.add_argument("--dry-run", action="store_true", help="Evaluate without publishing or mutating video files")
    parser.add_argument("--interval", type=int, default=0, help="Override watcher poll interval seconds")
    args = parser.parse_args()

    cfg = settings.load()

    if args.cmd == "scan":
        added = scan_all(cfg=cfg)
        print(json.dumps({"newly_queued": len(added), "videos": [v["filename"] for v in added]}, indent=2))
        return 0

    if args.cmd == "status":
        st = ledger.load_state()
        videos = st.get("videos", [])
        summary = [
            {
                "video_id": v.get("video_id"),
                "filename": v.get("filename"),
                "status": v.get("status"),
                "source": v.get("source"),
                "platforms": {
                    p: {"status": r.get("status"), "retries": r.get("retries", 0), "url": r.get("url")}
                    for p, r in (v.get("platforms") or {}).items()
                },
            }
            for v in videos
        ]
        print(json.dumps({"total_videos": len(summary), "videos": summary}, indent=2))
        return 0

    if args.cmd == "run-once":
        out = run_once(now_override=args.now, dry_run=args.dry_run, cfg=cfg)
        print(json.dumps(out, indent=2, default=str))
        return 0

    interval = args.interval or int((cfg.get("watcher") or {}).get("poll_interval_seconds", 30) or 30)
    drive_interval = int((((cfg.get("watcher") or {}).get("google_drive") or {}).get("poll_interval_seconds", 60)) or 60)
    keepalive_hours = float((cfg.get("watcher") or {}).get("keepalive_interval_hours", 24) or 24)
    last_drive_sync = 0.0
    last_keepalive = 0.0
    print(f"[WATCHER] OmniPost Video watcher started (poll every {interval}s).")
    while True:
        try:
            now_m = time.monotonic()
            should_sync_drive = (now_m - last_drive_sync) >= drive_interval
            if should_sync_drive:
                last_drive_sync = now_m
            out = run_once(dry_run=args.dry_run, sync_drive=should_sync_drive, cfg=cfg)
            if out.get("status") != "idle" or out.get("newly_queued"):
                print(f"[WATCHER] {json.dumps(out, default=str)}")
            if keepalive_hours > 0 and (now_m - last_keepalive) >= (keepalive_hours * 3600):
                last_keepalive = now_m
                if not args.dry_run:
                    try:
                        from scripts import open_browser
                        ka = open_browser.check_and_backup()
                        plats = ((ka.get("checks") or {}).get("platforms") or ka.get("platforms") or {})
                        expired = [p for p, r in plats.items() if not r.get("ok")]
                        if expired:
                            notify.send_session_expired_alert(
                                ",".join(expired),
                                "Run: python scripts/open_browser.py",
                            )
                    except Exception as ka_exc:
                        print(f"[KEEPALIVE] Check error: {ka_exc}", file=sys.stderr)
        except Exception as exc:
            print(f"[WATCHER] Cycle error: {exc}", file=sys.stderr)
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\n[WATCHER] Stopped by user.")
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())
