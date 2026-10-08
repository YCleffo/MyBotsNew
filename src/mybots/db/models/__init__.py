"""Shared SQLAlchemy DeclarativeBase for all ORM row models.

All ORM models in ``mybots.db.models.*`` inherit from ``Base``.
This module must NOT import any domain or application code.
"""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar

from sqlalchemy import DateTime
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Common base for all MyBots ORM models."""

    type_annotation_map: ClassVar[dict[type[datetime], DateTime]] = {
        datetime: DateTime(timezone=True),
    }


from mybots.db.models.auth import WebAppSessionRow  # noqa: E402
from mybots.db.models.core import (  # noqa: E402
    PermissionRow,
    RolePermissionRow,
    RoleRow,
    TelegramChatRow,
    TelegramIdentityRow,
    UserRoleRow,
    UserRow,
    UserSettingsRow,
)
from mybots.db.models.delivery import DeliveryItemRow, DeliveryRow  # noqa: E402
from mybots.db.models.downloads import (  # noqa: E402
    DownloadRequestItemRow,
    DownloadRequestRow,
)
from mybots.db.models.jobs import (  # noqa: E402
    JobAttemptRow,
    JobDependencyRow,
    JobRow,
)
from mybots.db.models.media import (  # noqa: E402
    MediaAssetRow,
    MediaCollectionItemRow,
    MediaCollectionRow,
    MediaItemRow,
    MediaOriginRow,
)
from mybots.db.models.sources import SourceRow  # noqa: E402
from mybots.db.models.telegram import TelegramPollingStateRow, TelegramUpdateRow  # noqa: E402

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
    "SourceRow",
    "TelegramChatRow",
    "TelegramIdentityRow",
    "TelegramPollingStateRow",
    "TelegramUpdateRow",
    "UserRoleRow",
    "UserRow",
    "UserSettingsRow",
    "WebAppSessionRow",
]
