from __future__ import annotations

import json
import mimetypes
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, cast
from urllib.parse import urljoin, urlsplit

from mybots.downloads.models import DownloadAction
from mybots.sources.fetch import FetchSpec
from mybots.sources.models import (
    DownloadContext,
    MediaVariant,
    NormalizedSource,
    ResolvedContent,
    ResolvedItem,
)
from mybots.storage.http import SafeHttpClient

_MEDIA = {"image", "video", "audio", "document"}


def _kind(url: str, mime: str | None = None) -> str:
    value = (mime or mimetypes.guess_type(url)[0] or "").lower()
    if value.startswith("image/"):
        return "image"
    if value.startswith("video/"):
        return "video"
    if value.startswith("audio/"):
        return "audio"
    if value == "application/pdf" or value == "application/octet-stream":
        return "document"
    return "document"


class _Parser(HTMLParser):
    def __init__(self, base: str) -> None:
        super().__init__()
        self.base = base
        self.candidates: list[str] = []
        self.jsonld: list[Any] = []
        self._script = False
        self._buf = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "script" and values.get("type") == "application/ld+json":
            self._script, self._buf = True, ""
        if tag == "meta" and (values.get("property") or "").lower() in {
            "og:image",
            "og:video",
            "og:audio",
        }:
            self._add(values.get("content"))
        if tag == "meta" and (values.get("name") or "").lower() in {
            "twitter:image",
            "twitter:player",
        }:
            self._add(values.get("content"))
        if tag in {"img", "video", "audio", "source"}:
            for key in ("src", "data-src", "data-original", "data-lazy-src"):
                if values.get(key):
                    self._add(values[key])
            if values.get("srcset"):
                for entry in (values["srcset"] or "").split(","):
                    self._add(entry.strip().split()[0])
        if tag == "a" and values.get("href"):
            href = values["href"] or ""
            if urlsplit(urljoin(self.base, href)).path.lower().endswith(".pdf"):
                self._add(href)

    def handle_data(self, data: str) -> None:
        if self._script:
            self._buf += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._script:
            self._script = False
            try:
                self.jsonld.append(json.loads(self._buf))
            except json.JSONDecodeError:
                pass

    def _add(self, value: str | None) -> None:
        if value:
            candidate = urljoin(self.base, value.strip())
            if urlsplit(candidate).scheme in {"http", "https"}:
                self.candidates.append(candidate)

    def add_jsonld_candidates(self) -> None:
        def visit(value: Any) -> None:
            if isinstance(value, list):
                for child in cast(list[Any], value):
                    visit(child)
                return
            if not isinstance(value, dict):
                return
            node = cast(dict[str, Any], value)
            type_value = node.get("@type")
            types = {type_value} if isinstance(type_value, str) else set(type_value or [])
            if types & {"ImageObject", "VideoObject", "AudioObject"}:
                for key in ("contentUrl", "url", "thumbnailUrl", "embedUrl"):
                    candidate = node.get(key)
                    if isinstance(candidate, str):
                        self._add(candidate)
            for key in ("@graph", "mainEntity", "subjectOf", "associatedMedia"):
                if key in node:
                    visit(node[key])

        for document in self.jsonld:
            visit(document)


@dataclass
class GenericWebAdapter:
    key: str = "generic_web"
    max_items: int = 50
    http_client: SafeHttpClient | None = None
    max_html_bytes: int = 2 * 1024 * 1024
    max_asset_bytes: int = 100 * 1024 * 1024
    max_total_bytes: int | None = None

    def _variant(self, url: str, kind: str) -> MediaVariant:
        return MediaVariant(
            kind=kind,
            fetch_spec=FetchSpec(
                backend_key="safe_http",
                locator=url,
                variant_key=f"source-{kind}",
                max_bytes=self.max_asset_bytes,
            ),
        )

    def match(self, url: str) -> bool:
        return urlsplit(url).scheme in {"http", "https"} and bool(urlsplit(url).netloc)

    async def normalize(self, url: str) -> NormalizedSource:
        if not self.match(url):
            raise ValueError("unsupported URL")
        parts = urlsplit(url)
        canonical = parts._replace(fragment="").geturl()
        return NormalizedSource(canonical, canonical_url=canonical, adapter_key=self.key)

    async def resolve(
        self,
        context: DownloadContext,
        *,
        content_type: str | None = None,
        body: bytes | None = None,
    ) -> ResolvedContent:
        if content_type is None and body is None:
            if self.http_client is None:
                raise RuntimeError("GenericWebAdapter requires SafeHttpClient")
            async with self.http_client.fetch_stream(
                context.normalized_url, max_bytes=self.max_asset_bytes
            ) as response:
                content_type = response.content_type
                if content_type == "text/html" or content_type == "application/xhtml+xml":
                    if (
                        response.content_length is not None
                        and response.content_length > self.max_html_bytes
                    ):
                        raise ValueError("HTML response exceeds configured limit")
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.chunks:
                        total += len(chunk)
                        if total > self.max_html_bytes:
                            raise ValueError("HTML response exceeds configured limit")
                        chunks.append(chunk)
                    body = b"".join(chunks)
        if content_type and (
            content_type.startswith("image/")
            or content_type.startswith("video/")
            or content_type.startswith("audio/")
            or content_type == "application/pdf"
        ):
            kind = _kind(context.normalized_url, content_type)
            return ResolvedContent(
                self.key,
                context.normalized_url,
                None,
                "single",
                items=[
                    ResolvedItem(
                        1, None, kind, variants=[self._variant(context.normalized_url, kind)]
                    )
                ],
                max_total_bytes=self.max_total_bytes,
            )
        if body is None:
            raise ValueError("HTML body is required for page resolution")
        parser = _Parser(context.normalized_url)
        parser.feed(body[: 2 * 1024 * 1024].decode("utf-8", errors="replace"))
        parser.add_jsonld_candidates()
        candidates = list(dict.fromkeys(parser.candidates))[: self.max_items]
        action = context.action
        if action != DownloadAction.ALL.value and action in _MEDIA:
            candidates = [u for u in candidates if _kind(u) == action]
        items = [
            ResolvedItem(
                i,
                None,
                _kind(url),
                variants=[self._variant(url, _kind(url))],
                metadata={"url": url},
            )
            for i, url in enumerate(candidates, 1)
        ]
        if not items:
            raise ValueError("no supported media found")
        return ResolvedContent(
            self.key,
            context.normalized_url,
            None,
            "collection" if len(items) > 1 else "single",
            items=items,
            max_total_bytes=self.max_total_bytes,
        )
