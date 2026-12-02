"""Точка входа: python -m bot"""
import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramUnauthorizedError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, ErrorEvent

from .app import App
from .config import Config, load_config
from .db import Database
from .handlers.admin import router as admin_router
from .handlers.bcgroup import router as bcgroup_router
from .handlers.chats import router as chats_router
from .handlers.mirror import router as mirror_router
from .handlers.user import router as user_router
from .hub import Hub, make_bot
from .jobs import run_jobs
from .media import MediaStore
from .middlewares import GuardMiddleware, RouteMiddleware
from .seed import apply_seed
from .services.ads import AdService
from .services.autobc import AutoBroadcast
from .watchdog import Watchdog
from .services.bank import BankService
from .services.broadcast import Broadcaster
from .services.links import LinkService
from .services.mirrors import MirrorService
from .services.updates import UpdateNotifier
from .store import Store
from .telelog import TelegramLogHandler
from .web import Site

log = logging.getLogger("bot")


async def setup(config: Config, main: Bot, gen: Bot | None = None) -> tuple[App, Dispatcher, GuardMiddleware]:
    """Собирает приложение: база, кэш, сервисы, диспетчер. Отдельно от main - для тестов.
    Зеркала здесь ещё не подключаются: это делает app.mirrors.start_all()."""
    db = Database(config.db_path)
    await db.connect()
    await apply_seed(db)
    store = Store(db)
    await store.reload()

    # главного уже меняли из банка токенов - берём его токен из базы, а не из .env
    saved = store.setting("main_token", "")
    if saved and saved != main.token:
        candidate = make_bot(saved, main.session)
        try:
            await candidate.get_me()
            if gen is None or gen.id != candidate.id:
                main = candidate
        except TelegramAPIError:
            log.warning("Сохранённый токен главного не работает, беру BOT_TOKEN из .env")

    hub = Hub(config, main, gen)
    try:
        me = await main.get_me()
    except TelegramUnauthorizedError:
        raise SystemExit("BOT_TOKEN не работает: Telegram его не принял. Проверь токен главного бота в .env")
    hub.usernames[main.id] = me.username or ""
    hub.can_manage = bool(getattr(me, "can_manage_bots", False))
    if hub.gen is not main:
        try:
            gen_me = await hub.gen.get_me()
        except TelegramUnauthorizedError:
            raise SystemExit("GEN_TOKEN не работает: Telegram его не принял. Проверь токен генератора в .env "
                             "(или оставь GEN_TOKEN пустым, тогда ссылки делает главный бот)")
        hub.usernames[hub.gen.id] = gen_me.username or ""

    media = MediaStore(db, config.media_dir)
    await media.load()
    app = App(config, db, store, media, hub)
    app.links = LinkService(app)
    app.ads = AdService(app)
    app.broadcaster = Broadcaster(app)
    app.updates = UpdateNotifier(app)
    app.mirrors = MirrorService(app)
    app.site = Site(app)
    app.bank = BankService(app)
    app.autobc = AutoBroadcast(app)
    if config.web_login and config.web_hash and not store.setting("web_hash", ""):  # логин и пароль из установщика
        await app.set_setting("web_login", config.web_login)
        await app.set_setting("web_hash", config.web_hash)
    hub.on_unauthorized = app.mirrors.on_unauthorized
    await app.load_users()

    # пользователи из бэкапа старого бота (без user_bots) - считаем, что они пользовались главным
    await db.execute(
        "INSERT OR IGNORE INTO user_bots(user_id, bot_id, last_seen, is_blocked, screen_msg_id) "
        "SELECT id, ?, last_seen, is_blocked, screen_msg_id FROM users "
        "WHERE NOT EXISTS (SELECT 1 FROM user_bots WHERE user_bots.user_id = users.id)", (main.id,))

    async def on_missing(media_id: int) -> None:
        await app.notify_admins(f"⚠️ Картинка #{media_id} не найдена на диске, экран показан без неё. "
                                "Загрузите её заново.", perm="texts")
    media.on_missing = on_missing

    dp = Dispatcher(storage=MemoryStorage(), app=app)
    dp.update.outer_middleware(RouteMiddleware(app))
    guard = GuardMiddleware(app)
    dp.message.outer_middleware(guard)
    dp.callback_query.outer_middleware(guard)
    dp.include_router(bcgroup_router)  # рассылка из рабочей группы (/rass)
    dp.include_router(chats_router)
    dp.include_router(admin_router)  # раньше пользовательского: ввод админа важнее чистки чата
    dp.include_router(mirror_router)
    dp.include_router(user_router)
    hub.dp = dp

    @dp.errors()
    async def on_error(event: ErrorEvent) -> bool:
        if isinstance(event.exception, TelegramBadRequest) and "query is too old" in event.exception.message:
            return True
        log.exception("Необработанная ошибка", exc_info=event.exception)
        return True

    return app, dp, guard


async def main() -> None:
    config = load_config()
    logging.basicConfig(level=config.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    try:
        import uvloop  # быстрее стандартного цикла, если установлен
        uvloop.install()
    except ImportError:
        pass
    main_bot = make_bot(config.bot_token)
    gen_bot = make_bot(config.gen_token, main_bot.session) if config.gen_token else None
    app, dp, guard = await setup(config, main_bot, gen_bot)
    hub = app.hub

    main_bot = app.main  # мог смениться на токен из банка
    await main_bot.set_my_commands([BotCommand(command="start", description="Главное меню")])
    if gen_bot is not None:
        await gen_bot.set_my_commands([])

    stop = asyncio.Event()
    dog = Watchdog()
    tasks = [dog.start(stop)]
    if config.use_webhook:
        tasks.append(dog.supervise("web", lambda: hub.run_web(app.site.routes)))  # вебхуки + сайт + веб-админка
        await asyncio.sleep(0.5)  # сервер поднялся - можно ставить вебхуки
    for bot in {main_bot.id: main_bot, hub.gen.id: hub.gen}.values():
        # главному и генератору вебхук ставим всегда (2 запроса), зеркалам - только если он не там, где нужно
        old = app.store.setting(f"hook_{bot.id}", "")
        hook = await hub.attach(bot, hub.username(bot), "" if config.use_webhook else old)
        await app.set_setting(f"hook_{bot.id}", hook)
    await app.mirrors.start_all()

    if app.store.setting("gen_id", 0) != hub.gen.id:
        if app.store.setting("gen_id", 0):
            log.warning("Генератор сменился: теперь @%s", app.gen_username)
        await app.set_setting("gen_id", hub.gen.id)
    tasks += [
        asyncio.create_task(app.links.check_chats()),  # сразу после старта: кто где админ, кого ждём
        dog.supervise("jobs", lambda: run_jobs(app, guard)),
        dog.supervise("refill", app.links.refill_loop),
        dog.supervise("revoke", app.links.revoke_worker),
    ]
    app.links.wake.set()
    if app.media.pending_warmup(main_bot.id):
        owner = min(config.owner_ids)

        async def warmup() -> None:
            ok, failed = await app.media.warmup(main_bot, owner)
            log.info("Прогрев медиа: загружено %s, ошибок %s", ok, failed)
        tasks.append(asyncio.create_task(warmup()))

    tg_log = TelegramLogHandler(app)
    logging.getLogger().addHandler(tg_log)
    tasks.append(asyncio.create_task(tg_log.run()))

    mode = "вебхуки" if config.use_webhook else "long polling"
    log.info("Запущено (%s): главный @%s, генератор @%s, зеркал %s", mode, app.main_username, app.gen_username,
             len(app.store.mirrors))
    await app.log_event(f"🟢 Запущено ({mode}). Главный @{app.main_username}, зеркал: {len(app.store.mirrors)}, "
                        f"кнопок: {len(app.store.menu)}, пользователей: {len(app.known_users)}."
                        + ("" if gen_bot else "\n⚠️ GEN_TOKEN не задан: ссылки делает главный бот, он должен быть "
                                              "админом в чатах. Лучше завести скрытый генератор."))
    import signal
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):  # Windows
            pass
    try:
        await stop.wait()
    finally:
        await app.log_event("🔴 Остановлено.")
        logging.getLogger().removeHandler(tg_log)
        for t in tasks:
            t.cancel()
        try:
            await asyncio.wait_for(app.flush(), 15)  # не даём зависнуть на выходе
        except Exception:
            log.exception("Не удалось сохранить буферы при остановке")
        await app.db.close()
        await hub.close()
    if dog.exit_code:
        raise SystemExit(dog.exit_code)  # systemd перезапустит


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
