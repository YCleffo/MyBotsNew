"""SourceRegistry — explicit, code-level registry of source adapters.

Design rules:
  - Adapters are registered in Python code only; never loaded from DB strings.
  - The DB row's ``adapter_key`` is matched against registered adapter keys.
  - Unknown DB rows are reported separately and never participate in routing.
  - ``importlib.import_module`` is NEVER called with DB-provided values.
  - Test adapters can be registered without monkey-patching globals.

Usage::

    registry = SourceRegistry()
    registry.register(MyAdapter())
    registry.freeze()                    # optional: lock further registrations

    adapter = registry.match_url("https://example.com/video")
    if adapter is None:
        raise SourceNotSupportedError(url)
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import structlog

from mybots.core.errors import SourceNotSupportedError, SourceRegistryError
from mybots.sources.models import Source

if TYPE_CHECKING:
    from mybots.sources.contracts import SourceAdapter


log = structlog.get_logger(__name__)


class SourceRegistry:
    """Holds all known source adapters and mediates URL → adapter matching.

    Adapters are keyed by ``adapter.key`` (a short slug like ``"direct_http"``).
    The registry validates DB sources against registered adapter keys.
    """

    def __init__(self) -> None:
        self._adapters: dict[str, SourceAdapter] = {}
        self._frozen = False

    # ── Registration ──────────────────────────────────────────────────────────

    def register(self, adapter: SourceAdapter) -> None:
        """Register a source adapter.

        Raises ``SourceRegistryError`` on duplicate key or if frozen.
        """
        if self._frozen:
            raise SourceRegistryError(f"SourceRegistry is frozen; cannot register {adapter.key!r}.")
        if adapter.key in self._adapters:
            raise SourceRegistryError(f"Duplicate adapter key {adapter.key!r}: already registered.")
        self._adapters[adapter.key] = adapter

    def freeze(self) -> None:
        """Prevent further registrations (call after bootstrap is complete)."""
        self._frozen = True

    # ── Lookup ────────────────────────────────────────────────────────────────

    def match_url(self, url: str) -> SourceAdapter | None:
        """Return the first adapter that matches the URL, or None.

        Matching order is deterministic: adapters are checked in the order
        they were registered.  More specific adapters should be registered first.
        """
        for adapter in self._adapters.values():
            if adapter.match(url):
                return adapter
        return None

    def require_match(self, url: str) -> SourceAdapter:
        """Return matching adapter or raise ``SourceNotSupportedError``."""
        adapter = self.match_url(url)
        if adapter is None:
            raise SourceNotSupportedError(url)
        return adapter

    def get_by_key(self, adapter_key: str) -> SourceAdapter | None:
        """Return adapter by its exact key, or None."""
        return self._adapters.get(adapter_key)

    # ── Validation against DB rows ────────────────────────────────────────────

    def unknown_sources(self, sources: list[Source]) -> list[Source]:
        return [source for source in sources if source.adapter_key not in self._adapters]

    def report_mismatches(self, sources: list[Source]) -> None:
        unknown = self.unknown_sources(sources)
        if unknown:
            log.warning(
                "source_registry_mismatch",
                unknown_count=len(unknown),
                unknown_enabled_count=sum(row.enabled for row in unknown),
                source_ids=[str(row.id) for row in unknown],
            )

    def validate_sources(self, sources: list[Source]) -> None:
        """Validate that all DB source rows reference registered adapters.

        Raises ``SourceRegistryError`` for any unknown adapter_key.
        This prevents the DB from triggering arbitrary code paths.
        """
        if unknown := self.unknown_sources(sources):
            source = unknown[0]
            raise SourceRegistryError(
                f"Source {source.key!r} references unknown adapter_key {source.adapter_key!r}."
            )

    def _eligible_sources(self, sources: list[Source]) -> list[Source]:
        return sorted(
            (row for row in sources if row.enabled and row.adapter_key in self._adapters),
            key=lambda row: (row.adapter_key == "generic_web", row.sort_order, row.key),
        )

    def enabled_adapters_for(self, sources: list[Source]) -> list[SourceAdapter]:
        """Return registered adapters for enabled sources in routing order."""
        return [self._adapters[source.adapter_key] for source in self._eligible_sources(sources)]

    def match_source(self, url: str, sources: list[Source]) -> tuple[Source, SourceAdapter] | None:
        """Find the matching DB source and its code adapter for a URL.

        Only enabled, registered sources participate. Generic Web is the fallback.
        """
        for source in self._eligible_sources(sources):
            adapter = self._adapters[source.adapter_key]
            if adapter.match(url):
                return source, adapter
        return None

    @property
    def registered_keys(self) -> frozenset[str]:
        return frozenset(self._adapters)

    def __len__(self) -> int:
        return len(self._adapters)
