"""SourceAdapter Protocol — the interface every source adapter must satisfy.

Adapters are registered in code via ``SourceRegistry``.
The database stores adapter keys and enabled states, but NEVER provides
executable Python import paths — no ``importlib.import_module`` from DB rows.

Adapters must NOT:
  - import or accept aiogram types (Message, Bot, etc.)
  - write to the database directly
  - call Telegram APIs
  - depend on global state or settings singletons
  - own ffmpeg command logic
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from mybots.sources.models import (
    DownloadContext,
    DownloadResult,
    NormalizedSource,
    ResolvedContent,
    SourceMetadata,
)


@runtime_checkable
class SourceAdapter(Protocol):
    """Protocol that all source adapters must satisfy.

    ``key`` must be unique across the registry.  It matches
    ``sources.sources.adapter_key`` in the database.
    """

    key: str

    def match(self, url: str) -> bool:
        """Return True if this adapter can handle the given URL."""
        ...

    async def normalize(self, url: str) -> NormalizedSource:
        """Parse/normalize a URL without network access.

        Returns a ``NormalizedSource`` with the canonical form.
        May raise ``SourceNotSupportedError`` if the URL is malformed.
        """
        ...

    async def probe(self, context: DownloadContext) -> SourceMetadata:
        """Fetch metadata about the media without downloading it.

        Requires network access.  Reserved for Phase 6+.
        """
        ...

    async def resolve(self, context: DownloadContext) -> ResolvedContent:
        """Resolve a URL into one media item or an ordered collection."""
        ...

    async def download(self, context: DownloadContext) -> DownloadResult:
        """Download the media referenced by the context.

        Reserved for Phase 6+.  Production adapters are NOT implemented yet.
        """
        ...
