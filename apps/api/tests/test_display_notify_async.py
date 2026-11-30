from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from presensi_api import display_notify as notify


def test_idle_waiters_leave_executor_free_and_cleanup() -> None:
    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=2))
        lab = uuid4()
        seen = notify.current_display_version(lab)
        tasks = [
            asyncio.create_task(notify.wait_for_display_version_async(seen, 2.0, lab))
            for _ in range(8)
        ]
        try:
            await asyncio.sleep(0)
            assert len(notify._async_waiters[lab]) == 8
            sentinel = await asyncio.wait_for(asyncio.to_thread(lambda: 42), 0.5)
            assert sentinel == 42
            assert all(not task.done() for task in tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        assert lab not in notify._async_waiters
        assert await notify.wait_for_display_version_async(seen, 0.01, lab) == seen
        assert lab not in notify._async_waiters

    asyncio.run(scenario())


def test_notify_from_worker_scopes_wake_and_retains_version() -> None:
    async def scenario() -> None:
        lab_a, lab_b = uuid4(), uuid4()
        seen_a = notify.current_display_version(lab_a)
        seen_b = notify.current_display_version(lab_b)
        a = asyncio.create_task(notify.wait_for_display_version_async(seen_a, 2, lab_a))
        b = asyncio.create_task(notify.wait_for_display_version_async(seen_b, 2, lab_b))
        await asyncio.sleep(0)
        updated_a = await asyncio.to_thread(notify.notify_display_changed, lab_a)
        assert await asyncio.wait_for(a, 0.5) == updated_a > seen_a
        assert not b.done()
        assert (
            await notify.wait_for_display_version_async(seen_a, 0, lab_a) == updated_a
        )
        broadcast = await asyncio.to_thread(notify.notify_display_changed)
        assert await asyncio.wait_for(b, 0.5) == broadcast > updated_a
        assert not notify._async_waiters.get(lab_a)
        assert not notify._async_waiters.get(lab_b)

    asyncio.run(scenario())
