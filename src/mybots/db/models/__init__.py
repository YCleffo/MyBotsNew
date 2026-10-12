"""Shared SQLAlchemy DeclarativeBase for all ORM row models.

All ORM models in ``mybots.db.models.*`` inherit from ``Base``.
This module must NOT import any domain or application code.
"""

from __future__ import annotations

from mybots.db.models.auth import WebAppSessionRow
from mybots.db.models.base import Base
from mybots.db.models.core import (
    PermissionRow,
    RolePermissionRow,
    RoleRow,
    TelegramChatRow,
    TelegramIdentityRow,
    UserRoleRow,
    UserRow,
    UserSettingsRow,
)
from mybots.db.models.delivery import DeliveryItemRow, DeliveryRow, TelegramFileCacheRow
from mybots.db.models.downloads import (
    DownloadRequestItemRow,
    DownloadRequestRow,
)
from mybots.db.models.jobs import (
    JobAttemptRow,
    JobDependencyRow,
    JobRow,
)
from mybots.db.models.media import (
    MediaAssetRow,
    MediaCollectionItemRow,
    MediaCollectionRow,
    MediaItemRow,
    MediaOriginRow,
)
from mybots.db.models.sources import SourceAuthProfileRow, SourceRow
from mybots.db.models.telegram import (
    TelegramActionTokenRow,
    TelegramPollingStateRow,
    TelegramUpdateRow,
)

__all__ = [
    "Base",
    "DeliveryItemRow",
    "DeliveryRow",
    "DownloadRequestItemRow",
    "DownloadRequestRow",
    "JobAttemptRow",
    "JobDependencyRow",
    "JobRow",
    "MediaAssetRow",
    "MediaCollectionItemRow",
    "MediaCollectionRow",
    "MediaItemRow",
    "MediaOriginRow",
    "PermissionRow",
    "RolePermissionRow",
    "RoleRow",
    "SourceAuthProfileRow",
    "SourceRow",
    "TelegramActionTokenRow",
    "TelegramChatRow",
    "TelegramFileCacheRow",
    "TelegramIdentityRow",
    "TelegramPollingStateRow",
    "TelegramUpdateRow",
    "UserRoleRow",
    "UserRow",
    "UserSettingsRow",
    "WebAppSessionRow",
]
