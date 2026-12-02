"""Все боты проекта в одном процессе.

gen      скрытый генератор ссылок: админ во всех чатах, людям не отвечает, его username нигде не светится
main     главный бот: меню для людей + админка
зеркала  то же меню, что у главного; прав в чатах у них нет, ссылки за них делает генератор

Обновления приходят вебхуком на /tg/<id бота> (или long polling, если домена нет) и идут в один Dispatcher.
Бот, которому написал человек, лежит в contextvar: `app.bot` в обработчике - это всегда он.
Все боты ходят в Telegram через одну общую HTTP-сессию: сотня зеркал не плодит сотню соединений.
"""
import asyncio
import contextvars
import logging
from typing import Awaitable, Callable

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter, TelegramUnauthorizedError
from aiogram.types import Update

from .config import Config

log = logging.getLogger(__name__)

current_bot: contextvars.ContextVar[Bot | None] = contextvars.ContextVar("current_bot", default=None)

FRONT_UPDATES = ["message", "callback_query", "my_chat_member"]
MAIN_UPDATES = FRONT_UPDATES + ["managed_bot"]  # главный ещё и создаёт зеркала в один клик
# без "message": генератор - админ в чатах на сотни человек, иначе Telegram слал бы нам каждое сообщение из них
GEN_UPDATES = ["my_chat_member", "chat_member", "chat_join_request"]
MAX_PARALLEL = 256  # одновременно обрабатываемых обновлений: при наплыве остальные ждут очереди, а не роняют сервер


UPDATE_TIMEOUT = 600  # с запасом: проверка токенов 500 зеркал идёт прямо в обработчике


def make_bot(token: str, session: BaseSession | None = None) -> Bot:
    return Bot(token, session=session, default=DefaultBotProperties(parse_mode="HTML", link_preview_is_disabled=True))


class _UnauthorizedWatch(BaseRequestMiddleware):
    """Telegram ответил 401 - токен больше не работает (бота удалили или сменили токен)."""

    def __init__(self, hub: "Hub") -> None:
        self.hub = hub

    async def __call__(self, make_request, bot, method):
        try:
            return await make_request(bot, method)
        except TelegramUnauthorizedError:
            self.hub.report_unauthorized(bot.id)
            raise


class Hub:
    def __init__(self, config: Config, main: Bot, gen: Bot | None = None) -> None:
        self.config = config
        self.main = main
        self.gen = gen or main
        self.session = main.session  # общая для всех: зеркала создаются на ней же
        self.session.middleware(_UnauthorizedWatch(self))
        if self.gen.session is not self.session:
            self.gen.session.middleware(_UnauthorizedWatch(self))
        self.bots: dict[int, Bot] = {main.id: main, self.gen.id: self.gen}
        self.usernames: dict[int, str] = {}
        self.dp: Dispatcher | None = None
        self.pollers: dict[int, asyncio.Task] = {}
        self.on_unauthorized: Callable[[int], Awaitable[None]] | None = None
        self._sem = asyncio.Semaphore(MAX_PARALLEL)
        self._tasks: set[asyncio.Task] = set()
        self._dead: set[int] = set()
        self.can_manage = False  # главный бот может создавать ботов (Bot Management в @BotFather)

    # ---------- кто есть кто ----------
    def is_gen(self, bot_id: int) -> bool:
        return bot_id == self.gen.id and self.gen is not self.main

    def is_front(self, bot_id: int) -> bool:
        """Бот, который общается с людьми: главный или зеркало."""
        return bot_id in self.bots and not self.is_gen(bot_id)

    def is_mirror(self, bot_id: int) -> bool:
        return self.is_front(bot_id) and bot_id != self.main.id

    def front_bots(self) -> list[Bot]:
        return [b for i, b in self.bots.items() if self.is_front(i)]

    def username(self, bot: Bot | int) -> str:
        return self.usernames.get(bot if isinstance(bot, int) else bot.id, "")

    def new_bot(self, token: str) -> Bot:
        return make_bot(token, self.session)

    def allowed_updates(self, bot_id: int) -> list[str]:
        if self.gen is self.main and bot_id == self.main.id:
            return sorted(set(MAIN_UPDATES) | set(GEN_UPDATES))
        if bot_id == self.main.id:
            return MAIN_UPDATES
        return GEN_UPDATES if self.is_gen(bot_id) else FRONT_UPDATES

    # ---------- подключение ботов ----------
    async def attach(self, bot: Bot, username: str = "", known_hook: str = "") -> str:
        """Подключает бота к приёму обновлений. Возвращает адрес вебхука (пусто при polling).
        Вебхук ставится, только если он ещё не стоит там, где нужно: перезапуск с 500 зеркалами не дёргает Telegram."""
        self.bots[bot.id] = bot
        self._dead.discard(bot.id)
        if username:
            self.usernames[bot.id] = username
        if self.config.use_webhook:
            url = self.config.hook_url(bot.id)
            if known_hook != url:
                await bot.set_webhook(url, secret_token=self.config.hook_secret(bot.id),
                                      allowed_updates=self.allowed_updates(bot.id), max_connections=40)
            return url
        if bot.id not in self.pollers or self.pollers[bot.id].done():
            if known_hook:
                await bot.delete_webhook()
            self.pollers[bot.id] = asyncio.create_task(self._poll(bot))
        return ""

    async def detach(self, bot_id: int, delete_hook: bool = True) -> None:
        task = self.pollers.pop(bot_id, None)
        if task is not None:
            task.cancel()
        bot = self.bots.pop(bot_id, None)
        self.usernames.pop(bot_id, None)
        if bot is not None and delete_hook:
            try:
                await bot.delete_webhook()
            except TelegramAPIError:
                pass

    async def replace_main(self, new: Bot, username: str) -> Bot:
        """Новый главный бот вместо снесённого (из банка токенов). Возвращает старого."""
        old = self.main
        task = self.pollers.pop(old.id, None)
        if task is not None:
            task.cancel()
        self.bots.pop(old.id, None)
        self.usernames.pop(old.id, None)
        if self.gen is old:  # режим без отдельного генератора: новый главный и ссылки делает
            self.gen = new
        self.main = new
        self.can_manage = False
        await self.attach(new, username)
        return old

    def report_unauthorized(self, bot_id: int) -> None:
        if bot_id in self._dead:
            return
        self._dead.add(bot_id)
        if self.on_unauthorized is not None:
            self.spawn(self.on_unauthorized(bot_id))

    # ---------- приём обновлений ----------
    def spawn(self, coro: Awaitable) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def feed(self, bot: Bot, update: Update) -> None:
        assert self.dp is not None
        async with self._sem:
            token = current_bot.set(bot)
            try:
                # одно зависшее обновление не держит слот вечно: через 10 минут его бросаем
                await asyncio.wait_for(self.dp.feed_update(bot, update), UPDATE_TIMEOUT)
            except asyncio.TimeoutError:
                log.error("Обновление %s обрабатывалось дольше %s сек, брошено", update.update_id, UPDATE_TIMEOUT)
            except Exception:
                log.exception("Ошибка обработки обновления")
            finally:
                current_bot.reset(token)

    async def handle_webhook(self, request):
        from aiohttp import web
        try:
            bot_id = int(request.match_info["bot_id"])
        except ValueError:
            return web.Response(status=404)
        bot = self.bots.get(bot_id)
        if bot is None:
            return web.Response()  # зеркало удалено: молча принимаем, Telegram перестанет слать
        if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != self.config.hook_secret(bot_id):
            return web.Response(status=403)
        try:
            update = Update.model_validate(await request.json(), context={"bot": bot})
        except Exception:
            return web.Response(status=400)
        self.spawn(self.feed(bot, update))  # отвечаем Telegram сразу, обработка идёт в фоне
        return web.Response()

    def web_app(self, extra=None):
        """aiohttp-приложение: вебхуки ботов + (если передано) сайт и веб-админка."""
        from aiohttp import web
        app = web.Application(client_max_size=30 * 1024 * 1024)  # видео для сайта из веб-админки
        app.router.add_post("/tg/{bot_id}", self.handle_webhook)
        app.router.add_get("/health", lambda _: web.Response(text="ok"))
        if extra is not None:
            extra(app)
        return app

    async def run_web(self, extra=None) -> None:
        from aiohttp import web
        app = self.web_app(extra)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, self.config.web_host, self.config.web_port)
        await site.start()
        log.info("Вебхуки слушаются на %s:%s", self.config.web_host, self.config.web_port)
        try:
            await asyncio.Event().wait()
        finally:
            await runner.cleanup()

    async def _poll(self, bot: Bot) -> None:
        offset: int | None = None
        allowed = self.allowed_updates(bot.id)
        while True:
            try:
                updates = await bot.get_updates(offset=offset, timeout=25, allowed_updates=allowed,
                                                request_timeout=40)
            except asyncio.CancelledError:
                raise
            except TelegramUnauthorizedError:
                return
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after)
                continue
            except Exception as e:
                log.warning("Polling @%s: %s", self.username(bot) or bot.id, e)
                await asyncio.sleep(3)
                continue
            for u in updates:
                offset = u.update_id + 1
                self.spawn(self.feed(bot, u))

    async def close(self) -> None:
        for task in list(self.pollers.values()):
            task.cancel()
        for task in list(self._tasks):
            task.cancel()
        await self.session.close()
        if self.gen.session is not self.session:
            await self.gen.session.close()
