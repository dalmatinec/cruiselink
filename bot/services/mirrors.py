"""Зеркала: копии главного бота, которые создают сами пользователи.

У зеркала нет прав ни в одном чате - ссылки за него делает скрытый генератор. Поэтому токен зеркала
ничего не стоит: владелец может его забрать, сменить или удалить бота - доступ к чатам не пострадает.

Правила:
- одно зеркало на человека, всего не больше mirror_limit (500);
- токен перестал работать (Telegram ответил 401) - зеркало удаляется из базы и отовсюду сразу;
- в зеркале никто ничего не нажимал mirror_idle_days (15) дней - удаляется,
  за mirror_warn_days (3) дня владельцу приходит предупреждение.
"""
import asyncio
import logging
import re
import time
from collections import deque
from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter, TelegramUnauthorizedError
from aiogram.types import BotCommand

from ..app import App
from ..store import Mirror, now
from ..ui import fill

log = logging.getLogger(__name__)

TOKEN_RE = re.compile(r"^\d{1,20}:[A-Za-z0-9_-]{30,64}$")
ATTEMPTS = 5            # попыток ввести токен
ATTEMPTS_WINDOW = 600   # за 10 минут


def suggest_username(prefix: str = "cruise") -> str:
    """Свободный на вид username для нового зеркала: cruise_k7f3q_bot."""
    import secrets
    import string
    tail = "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(5))
    return f"{prefix}_{tail}_bot"


class MirrorError(Exception):
    """Ошибка, текст которой можно показать человеку."""


def find_token(text: str) -> str | None:
    for word in (text or "").replace("\n", " ").split():
        word = word.strip("`'\"<>")
        if TOKEN_RE.match(word):
            return word
    return None


class MirrorService:
    def __init__(self, app: App) -> None:
        self.app = app
        self.lock = asyncio.Lock()
        self.attempts: dict[int, deque[float]] = {}
        self.check_pause = 0.2
        self._deleting: set[int] = set()

    @property
    def limit(self) -> int:
        return int(self.app.store.setting("mirror_limit", 500))

    def count(self) -> int:
        return len(self.app.store.mirrors)

    def of_owner(self, owner_id: int) -> Mirror | None:
        bot_id = self.app.store.mirror_owners.get(owner_id)
        return self.app.store.mirrors.get(bot_id) if bot_id else None

    # ---------- запуск ----------
    async def start_all(self) -> None:
        """Подключить все зеркала из базы. Вебхук ставится только тем, у кого он ещё не стоит."""
        sem = asyncio.Semaphore(10)

        async def one(m: Mirror) -> None:
            async with sem:
                bot = self.app.hub.new_bot(m.token)
                try:
                    hook = await self.app.hub.attach(bot, m.username, m.hook)
                except TelegramUnauthorizedError:
                    return  # удалится через on_unauthorized
                except TelegramAPIError as e:
                    log.warning("Зеркало @%s не подключилось: %s", m.username, e)
                    return
                if hook != m.hook:
                    await self.app.db.execute("UPDATE mirrors SET hook = ? WHERE id = ?", (hook, m.id))
                    m.hook = hook

        await asyncio.gather(*(one(m) for m in list(self.app.store.mirrors.values())))
        known = [self.app.main.id, *self.app.store.mirrors]
        # следы ботов, которых больше нет (старый главный после смены токена, удалённые зеркала)
        await self.app.db.execute(
            f"DELETE FROM user_bots WHERE bot_id NOT IN ({','.join('?' * len(known))})", known)

    async def resync(self) -> None:
        """После восстановления из бэкапа: подключить зеркала из базы и отключить те, которых в ней больше нет."""
        hub = self.app.hub
        for bot_id in [i for i in hub.bots if hub.is_mirror(i) and i not in self.app.store.mirrors]:
            await hub.detach(bot_id, delete_hook=False)
        for m in self.app.store.mirrors.values():
            m.hook = "" if m.id not in hub.bots else m.hook
        await self.start_all()

    # ---------- проверки ----------
    def _rate_limited(self, user_id: int) -> bool:
        t = time.monotonic()
        q = self.attempts.setdefault(user_id, deque())
        while q and t - q[0] > ATTEMPTS_WINDOW:
            q.popleft()
        if len(q) >= ATTEMPTS:
            return True
        q.append(t)
        return False

    async def _validate(self, user_id: int, token: str, own_id: int | None = None,
                        trusted: bool = False) -> tuple[Bot, str]:
        if not trusted and self._rate_limited(user_id):
            raise MirrorError("Слишком много попыток. Подождите 10 минут.")
        if not TOKEN_RE.match(token):
            raise MirrorError("Это не похоже на токен. Скопируйте его из @BotFather целиком.")
        bot = self.app.hub.new_bot(token)
        if bot.id in (self.app.main.id, self.app.gen.id):
            raise MirrorError("Этот бот нельзя сделать зеркалом.")
        taken = self.app.store.mirrors.get(bot.id)
        if taken is not None and bot.id != own_id:
            raise MirrorError("Этот бот уже подключён как зеркало.")
        try:
            me = await bot.get_me()
        except TelegramUnauthorizedError:
            raise MirrorError("Токен не подходит: Telegram его не принял. Проверьте, что скопировали его целиком, "
                              "или получите новый в @BotFather.")
        except TelegramAPIError:
            raise MirrorError("Telegram сейчас не ответил. Попробуйте ещё раз через минуту.")
        return bot, me.username or ""

    async def _setup(self, bot: Bot) -> None:
        try:
            await bot.set_my_commands([BotCommand(command="start", description="Главное меню")])
        except TelegramAPIError:
            pass

    # ---------- создание и изменение ----------
    async def create(self, owner_id: int, token: str, trusted: bool = False) -> Mirror:
        app = self.app
        if not app.store.setting("mirrors_enabled", 1) and not app.is_owner(owner_id):
            raise MirrorError(app.store.text("mirror_disabled").html)
        async with self.lock:
            if self.of_owner(owner_id) is not None:
                raise MirrorError("У вас уже есть зеркало. Можно сменить ему токен или удалить его.")
            if self.count() >= self.limit:
                raise MirrorError(app.store.text("mirror_limit").html)
            bot, username = await self._validate(owner_id, token, trusted=trusted)
            await self._setup(bot)
            try:
                hook = await app.hub.attach(bot, username)
            except TelegramAPIError as e:
                await app.hub.detach(bot.id, delete_hook=False)
                raise MirrorError(f"Не получилось подключить бота: {e}")
            t = now()
            await app.db.execute(
                "INSERT INTO mirrors(id, token, username, owner_id, created_at, last_activity, hook) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)", (bot.id, token, username, owner_id, t, t, hook))
            await app.reload()
        await app.log_event(f"🪞 Новое зеркало @{escape(username)} (владелец <code>{owner_id}</code>). "
                            f"Всего: {self.count()} из {self.limit}.")
        return app.store.mirrors[bot.id]

    async def change_token(self, owner_id: int, token: str, trusted: bool = False) -> Mirror:
        """Новый токен того же бота (перевыпустили в @BotFather) или вообще другой бот вместо старого."""
        app = self.app
        async with self.lock:
            m = self.of_owner(owner_id)
            if m is None:
                raise MirrorError("У вас нет зеркала.")
            bot, username = await self._validate(owner_id, token, own_id=m.id, trusted=trusted)
            await self._setup(bot)
            if bot.id == m.id:
                await app.hub.detach(m.id, delete_hook=False)
                hook = await app.hub.attach(bot, username)  # тот же адрес, но ставим заново: токен новый
                await app.db.execute("UPDATE mirrors SET token = ?, username = ?, hook = ?, last_activity = ?, "
                                     "warned_at = NULL WHERE id = ?", (token, username, hook, now(), m.id))
                await app.reload()
                return app.store.mirrors[m.id]
        await self.delete(m.id, "replaced")
        return await self.create(owner_id, token)

    async def delete(self, bot_id: int, reason: str, by: int | None = None) -> bool:
        """reason: owner (сам владелец), admin, token (токен умер), idle (неактивно), replaced (заменён другим ботом)."""
        app = self.app
        m = app.store.mirrors.get(bot_id)
        if m is None or bot_id in self._deleting:
            return False
        self._deleting.add(bot_id)
        try:
            await self._delete(m, reason, by)
        finally:
            self._deleting.discard(bot_id)
        return True

    async def _delete(self, m: Mirror, reason: str, by: int | None) -> None:
        app, bot_id = self.app, m.id
        await app.hub.detach(bot_id, delete_hook=reason != "token")
        await app.flush()
        # кто был только в этом зеркале, становится недостижимым
        await app.db.execute(
            "UPDATE users SET is_blocked = 1 WHERE id IN (SELECT user_id FROM user_bots WHERE bot_id = ?) "
            "AND NOT EXISTS (SELECT 1 FROM user_bots u2 WHERE u2.user_id = users.id AND u2.bot_id != ? "
            "AND u2.is_blocked = 0)", (bot_id, bot_id))
        await app.db.execute("DELETE FROM user_bots WHERE bot_id = ?", (bot_id,))
        await app.db.execute("DELETE FROM mirrors WHERE id = ?", (bot_id,))
        await app.media.forget_bot(bot_id)
        app.forget_bot(bot_id)
        await app.reload()
        days = int(app.store.setting("mirror_idle_days", 15))
        key = {"token": "mirror_removed_token", "idle": "mirror_removed_idle",
               "admin": "mirror_removed_token"}.get(reason)
        if reason == "admin":
            key = None
            await app.send_to_user(m.owner_id, f"🗑 Твоё зеркало @{escape(m.username)} удалил администратор. "
                                               "Новое можно создать в меню бота")
        if key:
            await app.send_to_user(m.owner_id, fill(app.store.text(key).html, bot=m.username, **{"дней": days}))
        why = {"owner": "удалил владелец", "admin": f"удалил админ {by}", "token": "токен больше не работает",
               "idle": f"нет активности {days} дней", "replaced": "владелец подключил другого бота"}.get(reason, reason)
        await app.log_event(f"🗑 Зеркало @{escape(m.username)} удалено: {escape(why)}. Осталось: {self.count()}.")

    # ---------- фоновые проверки ----------
    async def on_unauthorized(self, bot_id: int) -> None:
        app = self.app
        if bot_id in app.store.mirrors:
            await self.delete(bot_id, "token")
        elif bot_id == app.gen.id and app.gen is not app.main:
            await app.alert("🚨 <b>Скрытый генератор недоступен</b>: Telegram не принимает его токен. "
                            "Ссылки не выдаются! Создайте нового бота, впишите его токен в GEN_TOKEN, перезапустите "
                            "и добавьте его админом во все чаты.")
        elif bot_id == app.main.id:
            log.critical("Главный бот @%s заблокирован, пробую банк токенов", app.main_username)
            if app.bank is None or not await app.bank.on_main_dead():
                log.critical("Замены нет: добавьте токены в банк или замените BOT_TOKEN")

    async def check_tokens(self) -> int:
        """Проверка всех токенов (getMe). Мёртвые удаляются сами через on_unauthorized. -> сколько удалено."""
        before = self.count()
        for m in list(self.app.store.mirrors.values()):
            bot = self.app.hub.bots.get(m.id) or self.app.hub.new_bot(m.token)
            try:
                me = await bot.get_me()
                if (me.username or "") != m.username:
                    await self.app.db.execute("UPDATE mirrors SET username = ? WHERE id = ?", (me.username or "", m.id))
                    m.username = me.username or ""
                    self.app.hub.usernames[m.id] = m.username
                await self._check_hook(bot, m)
            except TelegramUnauthorizedError:
                await self.delete(m.id, "token")
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except TelegramAPIError:
                pass
            await asyncio.sleep(self.check_pause)
        return max(0, before - self.count())

    async def _check_hook(self, bot: Bot, m: Mirror) -> None:
        """Вебхук на месте? (его мог сбросить сам владелец бота) Нет - ставим заново."""
        config = self.app.config
        if not config.use_webhook or bot.id not in self.app.hub.bots:
            return
        info = await bot.get_webhook_info()
        if info.url != config.hook_url(bot.id):
            m.hook = await self.app.hub.attach(bot, m.username)
            await self.app.db.execute("UPDATE mirrors SET hook = ? WHERE id = ?", (m.hook, m.id))

    async def check_idle(self) -> None:
        app = self.app
        await app.flush()
        s = app.store.setting
        idle_days, warn_days = int(s("mirror_idle_days", 15)), int(s("mirror_warn_days", 3))
        if idle_days <= 0:
            return
        t = now()
        for m in list(app.store.mirrors.values()):
            idle = t - m.last_activity
            if idle >= idle_days * 86400:
                await self.delete(m.id, "idle")
            elif warn_days > 0 and idle >= (idle_days - warn_days) * 86400 and not m.warned_at:
                left = max(1, idle_days - idle // 86400)
                await app.send_to_user(m.owner_id, fill(app.store.text("mirror_warn").html, bot=m.username,
                                                        **{"дней": left}))
                m.warned_at = t
                await app.db.execute("UPDATE mirrors SET warned_at = ? WHERE id = ?", (t, m.id))

    async def users_of(self, bot_id: int) -> int:
        await self.app.flush_seen()
        return await self.app.db.fetchval("SELECT COUNT(*) FROM user_bots WHERE bot_id = ?", (bot_id,)) or 0
