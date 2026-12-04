from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any


async def gather_limited(jobs: list[Callable[[], Awaitable[Any]]], limit: int) -> list[Any]:
    """jobs를 한 번에 limit개씩 돌리고 결과를 넣은 순서대로 돌려준다.
    하나가 예외로 끝나면 나머지를 취소하고 그 예외를 올린다(남은 호출이 뒤에서 계속 돌지 않게)."""
    if not jobs:
        return []
    slots = asyncio.Semaphore(max(1, limit))

    async def run(job):
        async with slots:
            return await job()

    tasks = [asyncio.ensure_future(run(job)) for job in jobs]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


class Pending:
    """같은 키의 조회가 동시에 들어오면 한 번만 부르고 결과를 나눠 쓴다."""

    def __init__(self):
        self.waiting: dict[Any, asyncio.Future] = {}

    async def once(self, key, fetch: Callable[[], Awaitable[Any]]):
        running = self.waiting.get(key)
        if running is not None:
            return await asyncio.shield(running)
        future = asyncio.get_running_loop().create_future()
        self.waiting[key] = future
        try:
            result = await fetch()
        except asyncio.CancelledError:
            future.cancel()
            raise
        except BaseException as error:
            future.set_exception(error)
            future.exception()  # 기다리는 쪽이 없어도 '예외를 아무도 읽지 않음' 경고가 나지 않게 한다
            raise
        else:
            future.set_result(result)
            return result
        finally:
            self.waiting.pop(key, None)
