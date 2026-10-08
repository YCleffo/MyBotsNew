"""Telegram transport adapter.

This package deliberately contains Bot API DTOs and transport orchestration only;
application services remain independent of aiogram and Telegram wire objects.
"""

from mybots.telegram.client import TelegramBotApiClient
from mybots.telegram.gateway import TelegramGateway

__all__ = ["TelegramBotApiClient", "TelegramGateway"]
