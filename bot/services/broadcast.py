"""Рассылка по всем ботам сразу: главный и все зеркала.

Каждый человек получает сообщение один раз - через бот, которым пользовался последним (и не заблокировал).
У каждого бота свой лимит Telegram (~30 сообщений в секунду), поэтому боты шлют параллельно:
10 зеркал - рассылка примерно в 10 раз быстрее. Прогресс виден в админке, можно остановить.

Сообщение хранится как текст + картинка + кнопки (а не "скопировать сообщение админа"): зеркала не видят
переписку админа с главным ботом, а файл с диска каждый бот заливает себе сам один раз.
"""
import asyncio
import logging
from html import escape
from dataclasses import dataclass, field

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter, TelegramUnauthorizedError,
)
from aiogram.types import InlineKeyboardMarkup

from ..app import App
from ..store import now
from ..ui import BLANK, button, markup

log = logging.getLogger(__name__)

AUDIENCES = {
    "all": "Все",
    "active7": "Активные за 7 дн",
    "active30": "Активные за 30 дн",
    "new7": "Новые за 7 дн",
    "main": "Только главный бот",
    "mirrors": "Только зеркала",
}  # плюс "i<id>": кто брал ссылку в кнопку


def audience_name(app: App, key: str) -> str:
    if key.startswith("i") and key[1:].isdigit():
        item = app.store.items.get(int(key[1:]))
        return f"Брали ссылку в {item.label}" if item else "Кнопка удалена"
    return AUDIENCES.get(key, AUDIENCES["all"])


PER_BOT_PAUSE = 0.04   # ~25 сообщений в секунду на бота
PARALLEL_BOTS = 30     # сколько ботов шлют одновременно


@dataclass
class Content:
    html: str
    media_id: int | None = None
    kb: InlineKeyboardMarkup | None = None


def buttons_kb(buttons: list[list], preview: bool = False) -> InlineKeyboardMarkup | None:
    """[[текст, ссылка, иконка, цвет], ...] -> клавиатура. В предпросмотре снизу кнопка закрыть."""
    rows = [[button(b[0], b[2] if len(b) > 2 else None, b[3] if len(b) > 3 else None, url=b[1])] for b in buttons]
    if preview:
        rows.append([button("✖️ Закрыть предпросмотр", cb="pvx")])
    return markup(rows)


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

    def eta(self) -> str:
        """Сколько примерно осталось по текущей скорости."""
        spent = max(1, now() - self.started)
        if not self.done:
            return "считаю…"
        left = (self.total - self.done) * spent / self.done
        return f"≈ {max(1, round(left / 60))} мин" if left >= 60 else f"≈ {int(left)} сек"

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
        """-> [(юзер, бот)]: только те, кто запускал бота, каждому - бот, которым он пользовался последним."""
        await self.app.flush()
        t, cond, params = now(), "", []
        if key in ("active7", "active30"):
            cond, params = "AND u.last_seen > ?", [t - (7 if key == "active7" else 30) * 86400]
        elif key == "new7":
            cond, params = "AND u.created_at > ?", [t - 7 * 86400]
        elif key.startswith("i") and key[1:].isdigit():
            cond = ("AND ub.user_id IN (SELECT user_id FROM joins WHERE item_id = ? "
                    "UNION SELECT user_id FROM invite_links WHERE item_id = ? AND user_id IS NOT NULL)")
            params = [int(key[1:]), int(key[1:])]
        rows = await self.app.db.fetchall(
            "SELECT ub.user_id, ub.bot_id, MAX(ub.last_seen) FROM user_bots ub JOIN users u ON u.id = ub.user_id "
            f"WHERE ub.is_blocked = 0 AND u.is_banned = 0 {cond} GROUP BY ub.user_id", params)
        hub, main = self.app.hub, self.app.main.id
        out = [(r["user_id"], r["bot_id"]) for r in rows if hub.is_front(r["bot_id"])]
        if key == "main":
            out = [x for x in out if x[1] == main]
        elif key == "mirrors":
            out = [x for x in out if x[1] != main]
        return out

    async def audience_counts(self) -> list[tuple[str, str, int]]:
        """Для экрана "Кому": все варианты и сколько в каждом людей. Один проход по базе, а не запрос на вариант."""
        await self.app.flush()
        t, hub, main = now(), self.app.hub, self.app.main.id
        rows = await self.app.db.fetchall(
            "SELECT ub.user_id, ub.bot_id, MAX(ub.last_seen), u.last_seen AS seen, u.created_at AS created "
            "FROM user_bots ub JOIN users u ON u.id = ub.user_id "
            "WHERE ub.is_blocked = 0 AND u.is_banned = 0 GROUP BY ub.user_id")
        rows = [r for r in rows if hub.is_front(r["bot_id"])]
        ids = {r["user_id"] for r in rows}
        counts = {
            "all": len(rows),
            "active7": sum(r["seen"] > t - 7 * 86400 for r in rows),
            "active30": sum(r["seen"] > t - 30 * 86400 for r in rows),
            "new7": sum(r["created"] > t - 7 * 86400 for r in rows),
            "main": sum(r["bot_id"] == main for r in rows),
            "mirrors": sum(r["bot_id"] != main for r in rows),
        }
        out = [(k, name, counts[k]) for k, name in AUDIENCES.items()]
        for item in [i for i in self.app.store.items.values() if i.kind == "invite"][:10]:
            got = await self.app.db.fetchall(
                "SELECT user_id FROM joins WHERE item_id = ? "
                "UNION SELECT user_id FROM invite_links WHERE item_id = ? AND user_id IS NOT NULL", (item.id, item.id))
            out.append((f"i{item.id}", f"Брали ссылку в {item.label}", len(ids & {r["user_id"] for r in got})))
        return out

    def start(self, admin_id: int, content: Content, targets: list[tuple[int, int]], title: str = "Рассылка",
              notify: bool = True) -> None:
        self.current = Broadcast(admin_id, len(targets))
        self.task = asyncio.create_task(self._run(self.current, content, targets, title, notify))

    def start_text(self, admin_id: int, html: str, targets: list[tuple[int, int]], title: str = "Рассылка") -> None:
        self.start(admin_id, Content(html), targets, title)

    async def send(self, bot: Bot, user_id: int, content: Content) -> None:
        msg = None
        if content.media_id and self.app.media.get(content.media_id):
            msg = await self.app.media.send(bot, user_id, content.media_id, content.html, content.kb)
        if msg is None:
            await bot.send_message(user_id, content.html or BLANK, reply_markup=content.kb)

    async def _run(self, b: Broadcast, content: Content, targets: list[tuple[int, int]], title: str,
                   notify: bool = True) -> None:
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
        report = f"📣 <b>{escape(title)} {'остановлена' if b.cancelled else 'завершена'}</b>\n" + b.summary()
        if notify:
            try:
                await self.app.main.send_message(b.admin_id, report)
            except TelegramAPIError:
                log.warning("Не удалось отправить отчёт о рассылке")
        await self.app.log_event(report)
