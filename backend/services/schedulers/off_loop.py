"""Run an async job away from the web server's event loop.

An AsyncIOScheduler awaits a coroutine job on the loop that serves requests, so any synchronous
work inside it (database, parsing) leaves /health unanswered (B093). A plain function it runs in
a thread; this wraps the coroutine in one, with an event loop of its own.
"""
from __future__ import annotations

import asyncio
import functools


def off_loop(coro_fn):
    @functools.wraps(coro_fn)
    def job():
        asyncio.run(coro_fn())
    return job
