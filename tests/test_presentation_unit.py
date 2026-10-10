"""Unit tests for text normalization and ResultPresentation (Section 71)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from mybots.core.presentation import (
    ResultAction,
    ResultAsset,
    ResultPresentation,
)
from mybots.core.text import normalize_for_caption, normalize_text


class TestNormalizeText:
    def test_empty_and_none(self) -> None:
        assert normalize_text(None) == ""
        assert normalize_text("") == ""
        assert normalize_text("   ") == ""

    def test_html_entities_unescaping(self) -> None:
        assert (
            normalize_text("Tom &amp; Jerry &#39;Special&#39; &quot;2026&quot;")
            == "Tom & Jerry 'Special' \"2026\""
        )

    def test_html_tags_and_br_handling(self) -> None:
        raw = (
            "<p>First line<br>Second line<br/>Third line <a href='https://example.com'>link</a></p>"
        )
        expected = "First line Second line Third line link"
        assert normalize_text(raw) == expected

    def test_whitespace_and_newline_collapsing(self) -> None:
        raw = "Line 1\r\n\t  Line 2\n\n\n   \xa0 Line 3\u200b"
        assert normalize_text(raw) == "Line 1 Line 2 Line 3"

    def test_control_characters_stripped(self) -> None:
        raw = "Clean\x00Text\x07With\x1bEscapes"
        assert normalize_text(raw) == "CleanTextWithEscapes"

    def test_unicode_and_emoji_preserved(self) -> None:
        text = "Видео про космос 🚀🪐! Привет, мир. 東京 100%"
        assert normalize_text(text) == text

    def test_max_length_truncation(self) -> None:
        text = "A long string that exceeds limit"
        assert normalize_text(text, max_length=10) == "A long str"


class TestNormalizeForCaption:
    def test_pair_normalization(self) -> None:
        title, desc = normalize_for_caption(
            "  <b>Big Title</b>  ",
            "Line 1<br/>Line 2",
        )
        assert title == "Big Title"
        assert desc == "Line 1 Line 2"


class TestResultPresentation:
    def _make_presentation(
        self,
        *,
        title: str | None = "Awesome Video",
        description: str | None = "Original source description.",
        source: str = "youtube",
        source_label: str = "YouTube",
        assets: tuple[ResultAsset, ...] = (),
    ) -> ResultPresentation:
        return ResultPresentation(
            request_id=uuid4(),
            source=source,
            source_label=source_label,
            original_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            canonical_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            content_kind="single",
            collection_kind=None,
            title=title,
            description=description,
            author="Rick",
            published_at=datetime.now(UTC),
            assets=assets,
            available_actions=(
                ResultAction("description", "Описание"),
                ResultAction("audio", "Аудио"),
            ),
        )

    def test_short_description_caption_fits_without_truncation(self) -> None:
        pres = self._make_presentation(
            title="Short Title",
            description="Brief text",
        )
        caption, truncated = pres.build_caption()
        assert not truncated
        assert "Источник: YouTube" in caption
        assert "Short Title" in caption
        assert "Brief text" in caption

    def test_multiline_and_html_description_normalized_in_caption(self) -> None:
        pres = self._make_presentation(
            title="Video <b>Title</b>",
            description="First paragraph.<br><br>Second paragraph &amp; more.",
        )
        caption, _ = pres.build_caption()
        assert "<b>" not in caption
        assert "<br>" not in caption
        assert "\n" not in caption
        assert "Second paragraph & more." in caption

    def test_long_description_truncated_with_ellipsis(self) -> None:
        long_title = "Title " * 50  # 300 chars, exceeds max_caption_length=100
        pres = self._make_presentation(
            title=long_title,
            description="Short desc",
        )
        caption, truncated = pres.build_caption(max_caption_length=100)
        assert truncated
        assert caption.endswith("…")
        assert len(caption) <= 100

    def test_no_description_caption(self) -> None:
        pres = self._make_presentation(
            title="Only Title",
            description=None,
        )
        caption, truncated = pres.build_caption()
        assert not truncated
        assert caption == "Источник: YouTube Only Title"

    def test_no_title_and_no_description(self) -> None:
        pres = self._make_presentation(
            title=None,
            description=None,
        )
        caption, truncated = pres.build_caption()
        assert not truncated
        assert caption == "Источник: YouTube"

    def test_has_extractable_audio(self) -> None:
        video_asset = ResultAsset(
            asset_id=uuid4(),
            media_kind="video",
            asset_role="original",
            mime_type="video/mp4",
            size_bytes=10_000_000,
            duration_ms=60_000,
            filename="vid.mp4",
            position=0,
        )
        pres_with_video = self._make_presentation(assets=(video_asset,))
        assert pres_with_video.has_deliverable_audio

        image_asset = ResultAsset(
            asset_id=uuid4(),
            media_kind="image",
            asset_role="original",
            mime_type="image/jpeg",
            size_bytes=500_000,
            duration_ms=None,
            filename="img.jpg",
            position=0,
        )
        pres_with_image = self._make_presentation(assets=(image_asset,))
        assert not pres_with_image.has_deliverable_audio
