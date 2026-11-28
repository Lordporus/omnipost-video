"""Global pytest fixtures and test isolation guardrails for OmniPost Video."""
from __future__ import annotations

from unittest.mock import patch
import pytest


@pytest.fixture(autouse=True)
def block_real_dispatch_and_webhooks(request):
    """Prevent tests from hitting real Chrome CDP workers or Telegram webhooks."""
    with patch(
        "scripts.video_watcher._dispatch_worker",
        side_effect=RuntimeError("real publish blocked in tests; mock _dispatch_worker"),
    ), patch("scripts.notify_webhook.dispatch_webhook", return_value=True), patch(
        "scripts.notify.dispatch_summary_card", return_value=True
    ), patch(
        "scripts.notify_webhook.send_session_expired_alert", return_value=True
    ):
        yield
