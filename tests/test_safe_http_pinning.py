from __future__ import annotations

import httpx
import pytest

from mybots.storage.http import SafeHttpClient, UnsafeDestinationError


class SequenceResolver:
    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.calls: list[str] = []

    def resolve(self, hostname: str, port: int) -> list[str]:
        self.calls.append(f"{hostname}:{port}")
        return [self.answers.pop(0)]


@pytest.mark.asyncio
async def test_dns_rebinding_is_blocked_at_tcp_dial() -> None:
    resolver = SequenceResolver("8.8.8.8", "127.0.0.1")
    client = SafeHttpClient(resolver=resolver)
    with pytest.raises(UnsafeDestinationError):
        async with client.fetch_stream("https://example.com/image.png"):
            pass
    assert resolver.calls == ["example.com:443", "example.com:443"]


@pytest.mark.asyncio
async def test_redirect_to_private_address_is_blocked() -> None:
    resolver = SequenceResolver("8.8.8.8", "127.0.0.1")
    seen: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://internal.example/secret"})

    client = SafeHttpClient(resolver=resolver, transport=httpx.MockTransport(respond))
    with pytest.raises(UnsafeDestinationError):
        async with client.fetch_stream("https://example.com/start"):
            pass
    assert seen == ["https://example.com/start"]
