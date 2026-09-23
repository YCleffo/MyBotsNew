"""Unit tests for Phase 4: URL extraction, URL hashing, status transitions, and download models."""

from __future__ import annotations

import pytest

from mybots.downloads.models import (
    DownloadItemStatus,
    DownloadRequestStatus,
)
from mybots.downloads.transitions import (
    InvalidStatusTransitionError,
    calculate_aggregate_request_status,
    validate_item_transition,
    validate_request_transition,
)
from mybots.downloads.url_extractor import extract_urls
from mybots.downloads.url_hash import compute_url_hash, normalize_url_for_hashing

# ─── URL Extractor Tests ─────────────────────────────────────────────────────


def test_extract_urls_basic() -> None:
    text = "Check out https://example.com/video and http://foo.bar/test"
    urls = extract_urls(text)
    assert urls == ["https://example.com/video", "http://foo.bar/test"]


def test_extract_urls_punctuation_cleaning() -> None:
    text = "Look at this: (https://example.com/item1), and 'https://example.com/item2.' or <https://example.com/item3>!"
    urls = extract_urls(text)
    assert urls == [
        "https://example.com/item1",
        "https://example.com/item2",
        "https://example.com/item3",
    ]


def test_extract_urls_deduplication_preserves_order() -> None:
    text = "https://a.com/1 https://b.com/2 https://a.com/1 https://c.com/3"
    urls = extract_urls(text)
    assert urls == ["https://a.com/1", "https://b.com/2", "https://c.com/3"]


def test_extract_urls_max_items_cap() -> None:
    text = "https://a.com/1 https://b.com/2 https://c.com/3 https://d.com/4"
    urls = extract_urls(text, max_items=2)
    assert len(urls) == 2
    assert urls == ["https://a.com/1", "https://b.com/2"]


def test_extract_urls_ignores_non_http() -> None:
    text = "ftp://ftp.example.com/file tg://resolve?domain=bot data:text/html"
    assert extract_urls(text) == []


# ─── URL Hashing Tests ───────────────────────────────────────────────────────


def test_url_hash_canonical_normalization() -> None:
    u1 = "HTTPS://Example.COM:443/Path/To/Item?q=1#fragment"
    u2 = "https://example.com:443/Path/To/Item?q=1"
    # Fragment stripped, domain lowercased
    assert normalize_url_for_hashing(u1) == normalize_url_for_hashing(u2)
    assert compute_url_hash(u1) == compute_url_hash(u2)
    assert len(compute_url_hash(u1)) == 64


def test_url_hash_distinct_paths() -> None:
    h1 = compute_url_hash("https://example.com/v1")
    h2 = compute_url_hash("https://example.com/v2")
    assert h1 != h2


# ─── State Transitions Tests ─────────────────────────────────────────────────


def test_request_transition_valid() -> None:
    validate_request_transition(DownloadRequestStatus.RECEIVED, DownloadRequestStatus.QUEUED)
    validate_request_transition(DownloadRequestStatus.QUEUED, DownloadRequestStatus.RUNNING)
    validate_request_transition(DownloadRequestStatus.RUNNING, DownloadRequestStatus.COMPLETED)
    validate_request_transition(DownloadRequestStatus.RECEIVED, DownloadRequestStatus.CANCELLED)


def test_request_transition_invalid() -> None:
    # Cannot move backwards or jump illegally
    with pytest.raises(InvalidStatusTransitionError):
        validate_request_transition(DownloadRequestStatus.COMPLETED, DownloadRequestStatus.RUNNING)

    with pytest.raises(InvalidStatusTransitionError):
        validate_request_transition(DownloadRequestStatus.CANCELLED, DownloadRequestStatus.QUEUED)


def test_item_transition_valid() -> None:
    validate_item_transition(DownloadItemStatus.RECEIVED, DownloadItemStatus.NORMALIZED)
    validate_item_transition(DownloadItemStatus.NORMALIZED, DownloadItemStatus.QUEUED)
    validate_item_transition(DownloadItemStatus.QUEUED, DownloadItemStatus.RUNNING)
    validate_item_transition(DownloadItemStatus.RUNNING, DownloadItemStatus.COMPLETED)


def test_item_transition_invalid() -> None:
    with pytest.raises(InvalidStatusTransitionError):
        validate_item_transition(DownloadItemStatus.COMPLETED, DownloadItemStatus.RUNNING)


# ─── Aggregate Status Calculation Tests ──────────────────────────────────────


def test_calculate_aggregate_request_status() -> None:
    # Empty
    assert calculate_aggregate_request_status([]) == DownloadRequestStatus.RECEIVED

    # All completed
    assert (
        calculate_aggregate_request_status(
            [DownloadItemStatus.COMPLETED, DownloadItemStatus.COMPLETED]
        )
        == DownloadRequestStatus.COMPLETED
    )

    # All failed
    assert (
        calculate_aggregate_request_status([DownloadItemStatus.FAILED, DownloadItemStatus.FAILED])
        == DownloadRequestStatus.FAILED
    )

    # All cancelled
    assert (
        calculate_aggregate_request_status(
            [DownloadItemStatus.CANCELLED, DownloadItemStatus.CANCELLED]
        )
        == DownloadRequestStatus.CANCELLED
    )

    # Any running
    assert (
        calculate_aggregate_request_status(
            [
                DownloadItemStatus.COMPLETED,
                DownloadItemStatus.RUNNING,
                DownloadItemStatus.QUEUED,
            ]
        )
        == DownloadRequestStatus.RUNNING
    )

    # Partially completed (completed + failed, no active pending)
    assert (
        calculate_aggregate_request_status(
            [DownloadItemStatus.COMPLETED, DownloadItemStatus.FAILED]
        )
        == DownloadRequestStatus.PARTIALLY_COMPLETED
    )

    # Partially completed (completed + cancelled, no active pending)
    assert (
        calculate_aggregate_request_status(
            [DownloadItemStatus.COMPLETED, DownloadItemStatus.CANCELLED]
        )
        == DownloadRequestStatus.PARTIALLY_COMPLETED
    )

    # Pending / queued active items
    assert (
        calculate_aggregate_request_status(
            [DownloadItemStatus.NORMALIZED, DownloadItemStatus.QUEUED]
        )
        == DownloadRequestStatus.QUEUED
    )
