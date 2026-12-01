"""Background worker process: `python -m app.worker`."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket

import app.alerts.jobs  # noqa: F401  (registers alert job handlers)
import app.forecasting.jobs  # noqa: F401  (registers forecasting job handlers)
from app.config import settings
from app.core.logging import configure_logging
from app.database import engine
from app.platform import jobs

logger = logging.getLogger("stockmind.worker")
POLL_SECONDS = 2.0


async def run_forever() -> None:
    worker_id = f"{socket.gethostname()}-{os.getpid()}"
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            pass

    logger.info("Worker %s started; handlers: %s", worker_id, sorted(jobs.HANDLERS))
    while not stop.is_set():
        try:
            job_id = await jobs.run_once(worker_id)
        except Exception:
            logger.exception("Worker loop error")
            job_id = None
        if job_id is None:
            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
            except TimeoutError:
                pass
    await engine.dispose()
    logger.info("Worker %s stopped", worker_id)


def main() -> None:
    configure_logging(settings.LOG_LEVEL, settings.LOG_FORMAT)
    asyncio.run(run_forever())


if __name__ == "__main__":
    main()
