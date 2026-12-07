"""Точка входа worker: очередь задач, агент и песочница, без HTTP.

`python -m api.worker` запускает цикл, который берёт задачи из БД и выполняет их
через ядро. Только у этого процесса есть доступ к Docker, веб-контейнер (`NEMO_ROLE=web`)
его не получает.

`python -m api.worker --check` проверяет БД и песочницу (код выхода 0 или 1) и
используется как healthcheck контейнера.

Остановка по SIGTERM или SIGINT: текущие задачи получают сигнал отмены, процесс ждёт
их до 5 секунд и выходит.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import logging
import signal
import sys
from collections.abc import Sequence

from sqlalchemy import text

from .config import Settings
from .db import database

log = logging.getLogger("nemo")


def worker_settings(settings: Settings | None = None) -> Settings:
    base = settings or Settings.from_env()
    return dataclasses.replace(base, role="worker")


def configure_logging() -> None:
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False


async def serve(gateway, stop: asyncio.Event) -> None:
    """Запускает worker шлюза и ждёт сигнала остановки."""
    try:
        await gateway.start()
        log.info('{"service":"nemo-worker","event":"started"}')
        await stop.wait()
    finally:
        log.info('{"service":"nemo-worker","event":"stopping"}')
        await gateway.close()


async def run(settings: Settings, stop: asyncio.Event) -> None:
    from .integrated import IntegratedGateway

    engine, sessions = database(settings.database_url)
    try:
        await serve(IntegratedGateway(settings, sessions), stop)
    finally:
        engine.dispose()


async def check(settings: Settings) -> bool:
    """Доступны ли БД и песочница (Docker и образ)."""
    from memory.config import Settings as MemorySettings
    from runtime.service import RuntimeService
    from storage.database import Database

    from .integrated import async_url

    db = Database(async_url(settings.database_url))
    try:
        async with db.session() as session:
            await session.execute(text("SELECT 1"))
        runtime = RuntimeService.create(
            db.session_factory, MemorySettings(database_url=async_url(settings.database_url))
        )
        try:
            return bool(await runtime.sandbox.health())
        finally:
            await runtime.sandbox.close()
    except Exception as exc:  # noqa: BLE001 - healthcheck отвечает только да или нет
        print(f"worker check failed: {type(exc).__name__}", file=sys.stderr)
        return False
    finally:
        await db.dispose()


async def _main(settings: Settings) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    installed = []
    for name in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(name, stop.set)
        except NotImplementedError:  # Windows ProactorEventLoop
            previous = signal.signal(name, lambda *_: loop.call_soon_threadsafe(stop.set))
            installed.append((name, previous, False))
        else:
            installed.append((name, None, True))
    try:
        await run(settings, stop)
    finally:
        for name, previous, native in installed:
            if native:
                loop.remove_signal_handler(name)
            else:
                signal.signal(name, previous)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m api.worker")
    parser.add_argument("--check", action="store_true", help="проверить БД и песочницу и выйти")
    args = parser.parse_args(argv)
    settings = worker_settings()
    if args.check:
        return 0 if asyncio.run(check(settings)) else 1
    configure_logging()
    asyncio.run(_main(settings))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
