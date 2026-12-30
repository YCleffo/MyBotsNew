from __future__ import annotations

import traceback

import httpx
import pytest
from pydantic import SecretStr

from mybots.db.models.delivery import DeliveryItemRow, DeliveryRow
from mybots.telegram.attribution import SourceLink
from mybots.telegram.client import TelegramBotApiClient
from mybots.telegram.commands import parse_command
from mybots.telegram.delivery import TelegramDeliveryAsset, TelegramDeliveryPlanner
from mybots.telegram.errors import TelegramApiError, TelegramTransportError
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


@pytest.mark.parametrize("kind", ["image", "document"])
@pytest.mark.parametrize(
    ("count", "sizes"), [(2, [2]), (10, [10]), (11, [9, 2]), (20, [10, 10]), (21, [10, 9, 2])]
)
def test_albums_have_no_stray_final_slide(kind: str, count: int, sizes: list[int]) -> None:
    assets = [asset(i, kind) for i in range(1, count + 1)]
    plan = TelegramDeliveryPlanner().plan(assets[::-1])
    assert [len(b.assets) for b in plan.batches] == sizes
    assert all(b.method == "media_group" for b in plan.batches)
    assert [a for b in plan.batches for a in b.assets] == assets


def test_documents_never_share_an_album_with_previews() -> None:
    assets = [
        asset(1),
        asset(2, "video", "video/mp4"),
        asset(3, "document"),
        asset(4, "document"),
        asset(5),
    ]
    plan = TelegramDeliveryPlanner().plan(assets)
    assert [[a.position for a in b.assets] for b in plan.batches] == [[1, 2], [3, 4], [5]]
    assert [b.method for b in plan.batches] == ["media_group", "media_group", "photo"]


def test_source_on_every_long_text_chunk_is_escaped_only_once() -> None:
    link = SourceLink("https://example.org/?x=1&y=2", "News & more")
    messages = list(link.messages("x" * 3499 + "&<tag>"))
    prefix = 'Источник: <a href="https://example.org/?x=1&amp;y=2">News &amp; more</a>\n'
    assert messages == [prefix + "x" * 3499 + "&amp;", prefix + "&lt;tag&gt;"]


async def test_delete_distinguishes_already_removed_message_from_other_errors() -> None:
    descriptions = iter(["Bad Request: message to delete not found", "private detail"])

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"ok": False, "description": next(descriptions)})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        gateway = TelegramGateway(
            TelegramBotApiClient(
                base_url="http://telegram.local", token=SecretStr("fixture"), client=http
            )
        )
        with pytest.raises(TelegramApiError, match="message to delete not found"):
            await gateway.delete_message(123, 456)
        with pytest.raises(TelegramApiError, match="request failed") as error:
            await gateway.delete_message(123, 456)
        assert "private detail" not in str(error.value)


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


@pytest.mark.asyncio
async def test_download_transport_traceback_omits_request_url() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(str(request.url), request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as http:
        client = TelegramBotApiClient(
            base_url="http://telegram.local", token=SecretStr("synthetic-marker"), client=http
        )
        with pytest.raises(TelegramTransportError, match="ConnectError") as caught:
            await anext(client.download_file("photos/p.jpg"))
        assert not caught.value.outcome_unknown
        assert "synthetic-marker" not in "".join(traceback.format_exception(caught.value))
