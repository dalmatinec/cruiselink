"""Фоновые задачи: сброс буферов, отзыв протухших ссылок, сроки рекламы, проверка чатов и зеркал, бэкап."""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile

from .app import App
from .backup import make_backup
from .middlewares import GuardMiddleware
from .store import now

log = logging.getLogger(__name__)

TICK = 30
MAINTENANCE_EVERY = 60
CHAT_CHECK_EVERY = 15 * 60
MIRROR_IDLE_EVERY = 60 * 60
LOG_KEEP_DAYS = 90
SEND_LIMIT = 49 * 1024 * 1024  # бот может отправить файл до 50 МБ


async def run_jobs(app: App, guard: GuardMiddleware) -> None:
    ticks = 0
    while True:
        await asyncio.sleep(TICK)
        ticks += TICK
        try:
            await app.flush()
            await app.ads.delete_due()
            if app.autobc is not None:
                await app.autobc.tick()
            if ticks % MAINTENANCE_EVERY == 0:
                guard.cleanup()
                await app.links.cleanup()
                await app.ads.check_schedule()
                await expire_bans(app)
                await daily(app)
            if ticks % CHAT_CHECK_EVERY == 0:
                await app.links.check_chats()
            if ticks % MIRROR_IDLE_EVERY == 0:
                await app.mirrors.check_idle()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Ошибка фоновой задачи")


async def expire_bans(app: App) -> None:
    t = now()
    for uid in [u for u, until in app.banned.items() if until is not None and until <= t]:
        await app.unban(uid)


async def daily(app: App) -> None:
    s = app.store.setting
    local = datetime.now(timezone(timedelta(hours=int(s("tz_offset", 3)))))
    today = local.strftime("%Y-%m-%d")
    if local.hour < int(s("backup_hour", 4)) or s("last_backup_day", "") == today:
        return
    await app.set_setting("last_backup_day", today)
    await app.db.execute("DELETE FROM admin_log WHERE ts < ?", (now() - LOG_KEEP_DAYS * 86400,))
    await app.db.execute("PRAGMA optimize")
    removed = await app.media.collect_garbage()
    if removed:
        log.info("Удалено неиспользуемых медиа: %s", removed)
    await send_backup(app, "💾 Ежедневный бэкап")
    await app.mirrors.check_tokens()
    if app.bank is not None:
        await app.bank.check()


async def send_backup(app: App, caption: str) -> str:
    """Бэкап: на сервере остаётся только свежий архив, в канал бэкапов уходит новый, а прошлый оттуда удаляется.
    В личку бэкапы не шлются никогда. Нет канала - архив лежит только на сервере."""
    path = await make_backup(app)
    size = f"{path.stat().st_size / 1048576:.1f} МБ"
    on_server = f"На сервере: <code>{escape(str(path.resolve()))}</code>"
    chat = app.backup_chat
    if not chat:
        await app.log_event(f"{caption}: {escape(path.name)} ({size}). Канал бэкапов не подключён.\n{on_server}")
        return f"✅ Бэкап готов, {size}. Канал бэкапов не подключён, архив только на сервере.\n{on_server}"
    if path.stat().st_size > SEND_LIMIT:
        await app.log_event(f"{caption}: {escape(path.name)} ({size}), в Telegram не влезает.\n{on_server}")
        return f"✅ Бэкап готов, {size}. В Telegram не влезает, забирайте с сервера.\n{on_server}"
    data = await asyncio.to_thread(path.read_bytes)
    try:
        msg = await app.main.send_document(chat, BufferedInputFile(data, filename=path.name),
                                           caption=f"{caption} ({size})", disable_notification=True)
    except TelegramAPIError as e:
        await app.log_event(f"⚠️ {caption} не ушёл в канал бэкапов: {escape(str(e))[:200]}")
        return f"⚠️ Бэкап готов ({size}), но в канал не ушёл: {escape(str(e))[:200]}\n{on_server}"
    prev = app.store.setting("backup_msg", None)
    if prev and isinstance(prev, list) and len(prev) == 2:
        try:
            await app.main.delete_message(prev[0], prev[1])
        except TelegramAPIError:
            pass  # уже удалён руками или старше, чем можно удалить
    await app.set_setting("backup_msg", [chat, msg.message_id])
    return f"✅ Бэкап готов, {size}, отправлен в канал бэкапов (прошлый оттуда удалён).\n{on_server}"
