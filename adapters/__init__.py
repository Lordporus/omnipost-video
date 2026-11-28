"""OmniPost Video platform adapters package (6 video channels)."""
from adapters.base import (
    PlatformAdapter,
    PlatformCapabilities,
    PublishPayload,
    PublishResult,
)
from adapters.dailymotion import DailymotionAdapter
from adapters.facebook import FacebookAdapter
from adapters.instagram import InstagramAdapter
from adapters.threads import ThreadsAdapter
from adapters.x import XAdapter
from adapters.youtube_studio import YouTubeStudioAdapter

__all__ = [
    "PlatformAdapter",
    "PlatformCapabilities",
    "PublishPayload",
    "PublishResult",
    "XAdapter",
    "ThreadsAdapter",
    "InstagramAdapter",
    "YouTubeStudioAdapter",
    "FacebookAdapter",
    "DailymotionAdapter",
]
