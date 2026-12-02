"""Защита от зависаний и падений.

1. Пульс: задача в цикле событий раз в 5 секунд отмечается. Отдельный поток проверяет пульс. Если цикл событий
   встал больше чем на 2 минуты (что-то заблокировало его намертво), процесс завершается с ошибкой, а systemd
   поднимает бота заново через 5 секунд.
2. Важные фоновые задачи под присмотром: если какая-то упала или тихо закончилась, это видно в логах
   и бот перезапускается целиком, а не работает наполовину.
Буферы пишутся в базу каждые 30 секунд, поэтому при перезапуске теряется максимум пара секунд статистики.
"""
import asyncio
import logging
import os
import threading
import time
from typing import Awaitable, Callable

log = logging.getLogger(__name__)

BEAT = 5
FREEZE_LIMIT = 120


class Watchdog:
    def __init__(self, freeze_limit: int = FREEZE_LIMIT) -> None:
        self.last = time.monotonic()
        self.freeze_limit = freeze_limit
        self.stop_event: asyncio.Event | None = None
        self.exit_code = 0
        self._thread: threading.Thread | None = None

    async def heartbeat(self) -> None:
        while True:
            self.last = time.monotonic()
            await asyncio.sleep(BEAT)

    def _watch(self) -> None:
        while True:
            time.sleep(BEAT * 2)
            stuck = time.monotonic() - self.last
            if stuck > self.freeze_limit:
                log.critical("Цикл событий завис на %.0f сек, перезапускаюсь", stuck)
                logging.shutdown()
                os._exit(3)  # systemd (Restart=always) поднимет бота заново

    def start(self, stop_event: asyncio.Event) -> asyncio.Task:
        self.stop_event = stop_event
        self._thread = threading.Thread(target=self._watch, name="watchdog", daemon=True)
        self._thread.start()
        return asyncio.create_task(self.heartbeat())

    def supervise(self, name: str, factory: Callable[[], Awaitable]) -> asyncio.Task:
        """Важная задача: упала или закончилась сама, значит перезапускаем весь бот."""
        task = asyncio.create_task(factory(), name=name)

        def done(t: asyncio.Task) -> None:
            if t.cancelled() or (self.stop_event is not None and self.stop_event.is_set()):
                return
            err = t.exception()
            if err is not None:
                log.critical("Фоновая задача %s упала: %r, перезапускаю бота", name, err, exc_info=err)
            else:
                log.critical("Фоновая задача %s неожиданно завершилась, перезапускаю бота", name)
            self.exit_code = 1
            if self.stop_event is not None:
                self.stop_event.set()

        task.add_done_callback(done)
        return task
