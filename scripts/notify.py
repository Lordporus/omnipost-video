"""Desktop Notifications & Operator Alerts for OmniPost Video.

Delivers system toast notifications on Windows or console alerts on Linux,
plus remote webhook dispatching (Telegram and Discord) and fast-fail
session expiry alerts for headless Docker and VPS deployments.
"""
from __future__ import annotations

import subprocess
import sys
from typing import Any

try:
    from scripts.notify_webhook import (
        dispatch_summary_card,
        dispatch_webhook,
        send_session_expired_alert,
    )
except ImportError:
    from notify_webhook import (
        dispatch_summary_card,
        dispatch_webhook,
        send_session_expired_alert,
    )


def send_notification(title: str, message: str, webhook: bool = False) -> None:
    """Dispatches a Windows PowerShell Toast notification on win32 or logs to console."""
    if sys.platform == "win32":
        safe_title = str(title).replace("'", "''")
        safe_message = str(message).replace("'", "''")
        ps_cmd = f"""
        [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
        $template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
        $textNodes = $template.GetElementsByTagName('text')
        $textNodes.Item(0).AppendChild($template.CreateTextNode('{safe_title}')) > $null
        $textNodes.Item(1).AppendChild($template.CreateTextNode('{safe_message}')) > $null
        $toast = [Windows.UI.Notifications.ToastNotification]::new($template)
        [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('OmniPost Video').Show($toast)
        """
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                timeout=5,
            )
        except Exception:
            print(f"[NOTIFY] {title}: {message}")
    else:
        print(f"[NOTIFY] {title}: {message}")

    if webhook:
        try:
            dispatch_webhook("notification", title, message)
        except Exception:
            pass


def notify_publish(slot: str, results: dict[str, Any], video_name: str | None = None) -> None:
    """Formats and dispatches publication summary across desktop toast and remote webhooks."""
    verified = [
        p.upper()
        for p, res in (results or {}).items()
        if res.get("success") and res.get("verified", True)
    ]
    unverified = [
        p.upper()
        for p, res in (results or {}).items()
        if res.get("success") and not res.get("verified", True)
    ]
    failed = [p.upper() for p, res in (results or {}).items() if not res.get("success")]

    label = f"{video_name} @ {slot}" if video_name else f"Slot {slot}"
    if verified:
        title = "OmniPost Video Published" if not (failed or unverified) else "OmniPost Video Partial Publish"
        msg = f"{label} verified on: {', '.join(verified)}"
        if unverified:
            msg += f" (Unverified: {', '.join(unverified)})"
        if failed:
            msg += f" (Failed: {', '.join(failed)})"
    elif unverified:
        title = "OmniPost Video Unverified"
        msg = f"{label} submitted but unverified on: {', '.join(unverified)}"
        if failed:
            msg += f" (Failed: {', '.join(failed)})"
    elif failed:
        title = "OmniPost Video Publish Failed"
        msg = f"{label} failed on: {', '.join(failed)}"
    else:
        title = "OmniPost Video Info"
        msg = f"{label} had no publishing targets"

    send_notification(title, msg)

    try:
        dispatch_summary_card(results=results, slot=slot, video_name=video_name)
    except Exception as exc:
        print(f"[NOTIFY] Webhook dispatch error: {exc}", file=sys.stderr)

    for platform, res in (results or {}).items():
        if not res.get("success"):
            err = str(res.get("error", "")).lower()
            if any(k in err for k in ("session expired", "session", "expired", "re-login", "unauthorized", "auth", "not logged in")):
                action = (
                    res.get("action_required")
                    or f"Operator re-login required for {platform.upper()} in automation browser (noVNC)"
                )
                try:
                    send_session_expired_alert(platform=platform, action_required=action)
                except Exception as exc:
                    print(f"[ALERT] Session alert error: {exc}", file=sys.stderr)
