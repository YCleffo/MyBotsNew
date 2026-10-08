from __future__ import annotations

import httpx
import pytest
from pydantic import SecretStr

from mybots.db.models.delivery import DeliveryItemRow, DeliveryRow
from mybots.telegram.client import TelegramBotApiClient
from mybots.telegram.commands import parse_command
from mybots.telegram.delivery import TelegramDeliveryAsset, TelegramDeliveryPlanner
from mybots.telegram.errors import TelegramApiError
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.models import parse_update


def asset(position: int, kind: str = "image", mime: str = "image/jpeg") -> TelegramDeliveryAsset:
    return TelegramDeliveryAsset(str(position), position, kind, mime)


def test_command_and_update_parsing() -> None:
    command = parse_command("/video https://example.test/a.mp4")
    assert command is not None and command.action is not None and command.action.value == "video"
    update = parse_update(
        {
            "update_id": 9,
            "message": {
                "message_id": 3,
                "text": "https://example.test/a",
                "chat": {"id": 2**40, "type": "private"},
                "from": {"id": 2**41, "is_bot": False, "first_name": "A"},
            },
        }
    )
    assert update.message is not None
    assert update.message.chat.id == 2**40
    assert update.message.from_user and update.message.from_user.id == 2**41


def test_delivery_planner_chunks_and_preserves_mixed_order() -> None:
    plan = TelegramDeliveryPlanner().plan([asset(i) for i in range(1, 24)])
    assert [len(batch.assets) for batch in plan.batches] == [10, 10, 3]
    mixed = TelegramDeliveryPlanner().plan(
        [
            asset(1),
            asset(2, "video", "video/mp4"),
            asset(3, "audio", "audio/mpeg"),
            asset(4),
            asset(5, "document", "application/pdf"),
        ]
    )
    assert [batch.method for batch in mixed.batches] == [
        "media_group",
        "audio",
        "photo",
        "document",
    ]


def test_delivery_orm_matches_execution_migration_contract() -> None:
    assert DeliveryRow.__table__.c.media_item_id.nullable
    assert DeliveryRow.__table__.c.kind.nullable
    assert {
        "status",
        "telegram_message_id",
        "telegram_file_id",
        "telegram_file_unique_id",
        "response_metadata",
        "last_error_code",
        "last_error_message",
        "sent_at",
        "updated_at",
    } <= {column.name for column in DeliveryItemRow.__table__.columns}


@pytest.mark.asyncio
async def test_gateway_constructs_configurable_request_and_maps_429() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            429, json={"ok": False, "description": "retry", "parameters": {"retry_after": 7}}
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = TelegramBotApiClient(
        base_url="http://telegram.local", token=SecretStr("secret-token"), client=http
    )
    gateway = TelegramGateway(client)
    with pytest.raises(TelegramApiError) as caught:
        await gateway.get_me()
    assert caught.value.retry_after == 7 and caught.value.retryable
    assert seen[0].url.host == "telegram.local"
    assert "secret-token" not in str(caught.value)
    await http.aclose()
