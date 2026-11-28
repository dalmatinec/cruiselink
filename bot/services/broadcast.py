"""Рассылка по всем ботам сразу: главный и все зеркала.

Каждый человек получает сообщение один раз - через бот, которым пользовался последним (и не заблокировал).
У каждого бота свой лимит Telegram (~30 сообщений в секунду), поэтому боты шлют параллельно:
10 зеркал - рассылка примерно в 10 раз быстрее. Прогресс виден в админке, можно остановить.

Сообщение хранится как текст + картинка + кнопки (а не "скопировать сообщение админа"): зеркала не видят
переписку админа с главным ботом, а файл с диска каждый бот заливает себе сам один раз.
"""
import asyncio
import logging
from dataclasses import dataclass, field

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter, TelegramUnauthorizedError,
)
from aiogram.types import InlineKeyboardMarkup

from ..app import App
from ..store import now
from ..ui import BLANK

log = logging.getLogger(__name__)

AUDIENCES = {
    "all": ("👥 Всем", ""),
    "active7": ("🔥 За 7 дней", "AND u.last_seen > ?"),
    "active30": ("📅 За 30 дней", "AND u.last_seen > ?"),
}
PER_BOT_PAUSE = 0.04   # ~25 сообщений в секунду на бота
PARALLEL_BOTS = 30     # сколько ботов шлют одновременно


@dataclass
class Content:
    html: str
    media_id: int | None = None
    kb: InlineKeyboardMarkup | None = None


@dataclass
class Broadcast:
    admin_id: int
    total: int
    bots: int = 0
    started: int = field(default_factory=now)
    sent: int = 0
    blocked: int = 0
    failed: int = 0
    cancelled: bool = False
    finished: int | None = None

    @property
    def done(self) -> int:
        return self.sent + self.blocked + self.failed

    def summary(self) -> str:
        return (f"✅ Доставлено: <b>{self.sent}</b>\n🚫 Заблокировали бота: <b>{self.blocked}</b>\n"
                f"⚠️ Ошибки: <b>{self.failed}</b>\nВсего: {self.done} из {self.total}, ботов: {self.bots}")


class Broadcaster:
    def __init__(self, app: App) -> None:
        self.app = app
        self.current: Broadcast | None = None
        self.task: asyncio.Task | None = None
        self.pause = PER_BOT_PAUSE

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    async def audience(self, key: str) -> list[tuple[int, int]]:
        """-> [(юзер, бот)]: каждому - бот, которым он пользовался последним."""
        await self.app.flush()
        cond = AUDIENCES.get(key, AUDIENCES["all"])[1]
        days = {"active7": 7, "active30": 30}.get(key)
        params = (now() - days * 86400,) if days else ()
        rows = await self.app.db.fetchall(
            "SELECT ub.user_id, ub.bot_id, MAX(ub.last_seen) FROM user_bots ub JOIN users u ON u.id = ub.user_id "
            f"WHERE ub.is_blocked = 0 AND u.is_banned = 0 {cond} GROUP BY ub.user_id", params)
        hub = self.app.hub
        return [(r["user_id"], r["bot_id"]) for r in rows if hub.is_front(r["bot_id"])]

    def start(self, admin_id: int, content: Content, targets: list[tuple[int, int]], title: str = "Рассылка") -> None:
        self.current = Broadcast(admin_id, len(targets))
        self.task = asyncio.create_task(self._run(self.current, content, targets, title))

    def start_text(self, admin_id: int, html: str, targets: list[tuple[int, int]], title: str = "Рассылка") -> None:
        self.start(admin_id, Content(html), targets, title)

    async def send(self, bot: Bot, user_id: int, content: Content) -> None:
        msg = None
        if content.media_id and self.app.media.get(content.media_id):
            msg = await self.app.media.send(bot, user_id, content.media_id, content.html, content.kb)
        if msg is None:
            await bot.send_message(user_id, content.html or BLANK, reply_markup=content.kb)

    async def _run(self, b: Broadcast, content: Content, targets: list[tuple[int, int]], title: str) -> None:
        by_bot: dict[int, list[int]] = {}
        for uid, bot_id in targets:
            by_bot.setdefault(bot_id, []).append(uid)
        b.bots = len(by_bot)
        sem = asyncio.Semaphore(PARALLEL_BOTS)

        async def worker(bot_id: int, ids: list[int]) -> None:
            async with sem:
                bot = self.app.hub.bots.get(bot_id)
                if bot is None:
                    b.failed += len(ids)
                    return
                for i, uid in enumerate(ids):
                    if b.cancelled:
                        return
                    while True:
                        try:
                            await self.send(bot, uid, content)
                            b.sent += 1
                        except TelegramRetryAfter as e:
                            await asyncio.sleep(e.retry_after + 1)
                            continue
                        except TelegramUnauthorizedError:
                            b.failed += len(ids) - i  # зеркало умерло посреди рассылки
                            return
                        except TelegramForbiddenError:
                            b.blocked += 1
                            await self.app.mark_blocked(uid, True, bot_id)
                        except TelegramAPIError:
                            b.failed += 1
                        except Exception:
                            log.exception("Рассылка: ошибка отправки")
                            b.failed += 1
                        break
                    await asyncio.sleep(self.pause)

        await asyncio.gather(*(worker(bot_id, ids) for bot_id, ids in by_bot.items()))
        b.finished = now()
        report = f"📣 <b>{title} {'остановлена' if b.cancelled else 'завершена'}</b>\n" + b.summary()
        try:
            await self.app.main.send_message(b.admin_id, report)
        except TelegramAPIError:
            log.warning("Не удалось отправить отчёт о рассылке")
        await self.app.log_event(report)
