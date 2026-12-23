"""Server-sent events: job changes and model switches."""

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from yomiflow.interfaces.web.jobs.manager import JobManager
from yomiflow.interfaces.web.jobs.watch import JobWatcher
from yomiflow.usecases.config import Settings

SSE_POLL_S = 0.5
SSE_HEARTBEAT_S = 15.0
SSE_RETRY_MS = 3000


def _sse(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"


def add_routes(r: APIRouter, settings: Settings, manager: JobManager) -> None:
    @r.get("/events", response_class=StreamingResponse)
    async def events(
        request: Request, limit: Annotated[int | None, Query(ge=1)] = None
    ) -> StreamingResponse:
        """Server-sent events: ``job`` = :class:`JobEvent` JSON on every change of a job;
        ``route`` = :class:`RouteEvent` when a running job switches model.

        The desktop client reads it with ``fetch`` + a stream reader, since ``EventSource``
        cannot send the Authorization header and the token must stay out of URLs. ``limit``
        ends the stream after that many events (tests, one-shot polling).
        """

        async def stream() -> AsyncIterator[str]:
            watcher = await run_in_threadpool(JobWatcher, settings.db_path)

            def poll() -> list[tuple[str, BaseModel]]:
                manager.sweep()  # a job whose window was killed must not stay "running" here
                jobs: list[tuple[str, BaseModel]] = [("job", e) for e in watcher.poll()]
                return jobs + [("route", e) for e in watcher.poll_routes()]

            sent, quiet, held = 0, 0.0, False
            try:
                yield f"retry: {SSE_RETRY_MS}\n\n"
                while True:
                    for name, ev in await run_in_threadpool(poll):
                        yield _sse(name, ev.model_dump_json())
                        sent, quiet, held = sent + 1, 0.0, True
                        if limit is not None and sent >= limit:
                            return
                    if await request.is_disconnected():
                        return
                    await asyncio.sleep(SSE_POLL_S)
                    quiet += SSE_POLL_S
                    # The heartbeat keeps idle proxies/WebViews from timing out. The one right
                    # after an event pushes it through: WebKitGTK holds the tail of a chunk until
                    # more bytes arrive, so a job's end showed up to 15 s late.
                    if held or quiet >= SSE_HEARTBEAT_S:
                        yield ": ping\n\n"
                        quiet, held = 0.0, False
            finally:
                watcher.close()

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
