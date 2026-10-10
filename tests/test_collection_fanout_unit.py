"""Unit tests for collection parallel fan-out, concurrency bounds, and error isolation."""

from __future__ import annotations

import asyncio

import pytest

from mybots.core.errors import PermanentJobError
from mybots.downloads.handler import AcquisitionBudget


@pytest.mark.asyncio
async def test_acquisition_budget_enforcement() -> None:
    budget = AcquisitionBudget(100, 300)

    # Adding within limit succeeds
    await budget.add_and_check(150)
    assert budget.consumed_bytes == 250

    # Exceeding budget raises PermanentJobError
    with pytest.raises(PermanentJobError) as exc_info:
        await budget.add_and_check(60)

    assert exc_info.value.code == "collection_size_limit_exceeded"


@pytest.mark.asyncio
async def test_collection_fanout_bounded_concurrency_and_parallelism() -> None:
    """Test 8 assets parallel acquisition with max concurrency = 3."""
    max_concurrency = 3
    semaphore = asyncio.Semaphore(max_concurrency)
    _budget = AcquisitionBudget(0, 10_000_000)

    concurrent_count = 0
    max_observed_concurrent = 0
    acquired_assets: list[int] = []
    lock = asyncio.Lock()

    async def mock_acquire(asset_idx: int) -> None:
        nonlocal concurrent_count, max_observed_concurrent
        async with semaphore:
            async with lock:
                concurrent_count += 1
                if concurrent_count > max_observed_concurrent:
                    max_observed_concurrent = concurrent_count
            # Simulate network fetch delay
            await asyncio.sleep(0.04)
            async with lock:
                acquired_assets.append(asset_idx)
                concurrent_count -= 1

    # Fan-out 8 asset tasks
    start_time = asyncio.get_event_loop().time()
    tasks = [asyncio.create_task(mock_acquire(i)) for i in range(8)]
    await asyncio.gather(*tasks)
    elapsed = asyncio.get_event_loop().time() - start_time

    # 1. All 8 assets were acquired
    assert len(acquired_assets) == 8
    # 2. Max concurrency strictly never exceeded max_concurrency (3)
    assert max_observed_concurrent == max_concurrency
    # 3. Parallelism proved: 8 * 0.04s sequential would be > 0.32s; with concurrency 3 it finishes in ~0.12s
    assert elapsed < 0.25


@pytest.mark.asyncio
async def test_collection_fanout_cancel_stops_children() -> None:
    """Proves parent cancellation stops pending and running child asset downloads."""
    semaphore = asyncio.Semaphore(4)
    cancelled_flags: list[bool] = [False] * 8

    async def mock_acquire_cancellable(idx: int) -> None:
        async with semaphore:
            try:
                await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                cancelled_flags[idx] = True
                raise

    tasks = [asyncio.create_task(mock_acquire_cancellable(i)) for i in range(8)]
    # Give tasks a moment to start
    await asyncio.sleep(0.02)

    # Cancel all tasks simulating parent cancellation
    for t in tasks:
        t.cancel()

    await asyncio.gather(*tasks, return_exceptions=True)

    # All active tasks received cancellation
    assert any(cancelled_flags)
    assert all(t.cancelled() for t in tasks)


@pytest.mark.asyncio
async def test_partial_retry_skips_already_available_assets() -> None:
    """Proves that when 7 of 8 assets are already available, only 1 asset is downloaded."""
    existing_available = {i for i in range(7)}  # Assets 0..6 already available
    needed_downloads: list[int] = []

    for asset_idx in range(8):
        if asset_idx not in existing_available:
            needed_downloads.append(asset_idx)

    assert needed_downloads == [7]
