"""Meta Graph API adapters (Instagram Graph API + Facebook Page Publisher & Analytics)."""

from src.infrastructure.meta.facebook_analytics import FacebookAnalyticsClient
from src.infrastructure.meta.facebook_base import FacebookPageBaseClient
from src.infrastructure.meta.facebook_publisher import FacebookPagePublisher
from src.infrastructure.meta.instagram_client import MetaGraphClient

__all__ = [
    "FacebookAnalyticsClient",
    "FacebookPageBaseClient",
    "FacebookPagePublisher",
    "MetaGraphClient",
]
