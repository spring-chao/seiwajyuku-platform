"""CloudBase container. Only the signed private relay can run here."""
import asyncio
from contextlib import suppress
import logging
import os
import signal
import ssl

import httpx

from . import worker

LOG = logging.getLogger("wecom.pilot")


async def health(reader, writer, ready):
    """Health checks have no access to bot configuration or user messages."""
    try:
        line = await asyncio.wait_for(reader.readline(), 3)
        if line == b"GET /health/ready HTTP/1.1\r\n":
            status = "200 OK" if ready.is_set() else "503 Service Unavailable"
        elif line in (b"GET / HTTP/1.1\r\n", b"GET /health/live HTTP/1.1\r\n"):
            status = "200 OK"
        else:
            status = "404 Not Found"
        writer.write((f"HTTP/1.1 {status}\r\nContent-Length: 0\r\n"
                      "Cache-Control: no-store\r\nConnection: close\r\n\r\n").encode())
        await writer.drain()
    except (TimeoutError, ConnectionError, ValueError):
        pass
    finally:
        writer.close()


async def probe():
    async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
        result = await client.get(worker.required("WECOM_PLATFORM_URL").rstrip("/") + "/health/live")
        result.raise_for_status()
    _, writer = await asyncio.wait_for(asyncio.open_connection(
        "openws.work.weixin.qq.com", 443, ssl=ssl.create_default_context()), 12)
    writer.close()
    LOG.info("XiaoshuEgressVerified")


async def serve():
    mode = worker.required("WECOM_CLOUD_MODE")
    if mode not in ("standby", "active"):
        raise ValueError("invalid mode")
    if mode == "active" and os.getenv("WECOM_SIGNED_STAFF_MODE") != "true":
        raise ValueError("signed mode required")
    ready = asyncio.Event()
    server = await asyncio.start_server(lambda r, w: health(r, w, ready), "0.0.0.0", 8080, limit=1024)
    async with server:
        if mode == "standby":
            # Inspect outbound TLS before cutover. Never subscribe to real messages here.
            while True:
                try:
                    await probe()
                    await asyncio.Event().wait()
                except (OSError, httpx.HTTPError):
                    LOG.warning("XiaoshuEgressRetry")
                    await asyncio.sleep(60)
        bot = asyncio.create_task(worker.main(connection_ready=ready))
        try:
            missed = 0
            while not bot.done():
                await asyncio.wait({bot}, timeout=30)
                if ready.is_set():
                    missed = 0
                    LOG.info("XiaoshuRelayReady")
                else:
                    missed += 1
                    if missed >= 6:
                        raise RuntimeError("long disconnect")
            await bot
            raise RuntimeError("unexpected worker exit")
        finally:
            bot.cancel()
            with suppress(asyncio.CancelledError):
                await bot


async def run():
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda *_: LOG.warning("XiaoshuAsyncError"))
    task = asyncio.create_task(serve())
    loop.add_signal_handler(signal.SIGTERM, task.cancel)
    with suppress(asyncio.CancelledError):
        await task


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    LOG.setLevel(logging.INFO)
    try:
        asyncio.run(run())
    except Exception as exc:
        LOG.error("XiaoshuWorkerExit %s", type(exc).__name__)
        raise SystemExit(1) from None
