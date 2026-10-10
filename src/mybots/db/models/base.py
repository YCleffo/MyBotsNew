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
