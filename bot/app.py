"""Общий контейнер сервисов и буферы записи (чтобы не дёргать базу на каждый клик)."""
import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError

from .config import Config
from .db import Database
from .hub import Hub, current_bot
from .media import MediaStore
from .store import Store, now

if TYPE_CHECKING:
    from .services.ads import AdService
    from .services.broadcast import Broadcaster
    from .services.links import LinkService
    from .services.mirrors import MirrorService
    from .services.updates import UpdateNotifier

log = logging.getLogger(__name__)

BIND_WAIT = 10 * 60


@dataclass(slots=True)
class Screen:
    """Где у пользователя висит текущий экран бота."""
    message_id: int
    has_media: bool


@dataclass(slots=True)
class PendingBind:
    """Админ нажал Добавить чат и сейчас добавит генератор в канал/группу."""
    kind: str      # item
    ref: int       # id кнопки
    until: int


@dataclass
class App:
    config: Config
    db: Database
    store: Store
    media: MediaStore
    hub: Hub
    links: "LinkService" = None  # type: ignore[assignment]
    ads: "AdService" = None  # type: ignore[assignment]
    broadcaster: "Broadcaster" = None  # type: ignore[assignment]
    updates: "UpdateNotifier" = None  # type: ignore[assignment]
    mirrors: "MirrorService" = None  # type: ignore[assignment]
    site: Any = None  # сайт и веб-админка (bot/web.py)
    bank: Any = None  # банк запасных токенов (services/bank.py)
    autobc: Any = None  # авторассылка по кругу (services/autobc.py)
    known_users: set[int] = field(default_factory=set)
    banned: dict[int, int | None] = field(default_factory=dict)  # user_id -> until (None = навсегда)
    screens: dict[tuple[int, int], Screen] = field(default_factory=dict)  # (бот, юзер) -> экран
    pending_binds: dict[int, PendingBind] = field(default_factory=dict)
    link_msgs: dict[tuple, tuple[int, str]] = field(default_factory=dict)  # (бот, юзер, кнопка, чат) -> (сообщение, ссылка)
    _seen: dict[int, tuple[int, str | None, str | None]] = field(default_factory=dict)
    _bot_seen: dict[tuple[int, int], int] = field(default_factory=dict)      # (юзер, бот) -> ts
    _mirror_seen: dict[int, int] = field(default_factory=dict)               # зеркало -> ts
    _screen_ids: dict[tuple[int, int], int] = field(default_factory=dict)    # (бот, юзер) -> сообщение

    # ---------- боты ----------
    @property
    def bot(self) -> Bot:
        """Бот, которому сейчас пишет человек. Вне обработчиков (фоновые задачи) - главный."""
        return current_bot.get() or self.hub.main

    @property
    def main(self) -> Bot:
        return self.hub.main

    @property
    def gen(self) -> Bot:
        return self.hub.gen

    @property
    def bot_username(self) -> str:
        """Username бота, с которым идёт разговор (для ссылок вида t.me/бот?start=...)."""
        return self.hub.username(self.bot) or self.hub.username(self.main)

    @property
    def main_username(self) -> str:
        return self.hub.username(self.main)

    @property
    def gen_username(self) -> str:
        return self.hub.username(self.gen)

    def in_main(self) -> bool:
        return self.bot.id == self.main.id

    async def load_users(self) -> None:
        self.known_users = {r["id"] for r in await self.db.fetchall("SELECT id FROM users")}
        self.banned = {r["id"]: r["banned_until"]
                       for r in await self.db.fetchall("SELECT id, banned_until FROM users WHERE is_banned = 1")}

    async def reload(self) -> None:
        """Перечитать кэш. Сначала сбрасываем буферы - иначе живые счётчики затрутся старыми из базы."""
        await self.flush()
        await self.store.reload()

    async def set_setting(self, key: str, value: Any) -> None:
        await self.db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)", (key, json.dumps(value)))
        self.store.settings[key] = value

    # ---------- пользователи ----------
    async def touch_user(self, user_id: int, username: str | None, first_name: str | None) -> None:
        ts = now()
        bot_id = self.bot.id
        self._bot_seen[(user_id, bot_id)] = ts
        if self.hub.is_mirror(bot_id):
            self._mirror_seen[bot_id] = ts
            m = self.store.mirrors.get(bot_id)
            if m is not None:
                m.last_activity = ts
        if user_id not in self.known_users:
            self.known_users.add(user_id)
            await self.db.execute(
                "INSERT OR IGNORE INTO users(id, username, first_name, created_at, last_seen) VALUES (?, ?, ?, ?, ?)",
                (user_id, username, first_name, ts, ts),
            )
            return
        self._seen[user_id] = (ts, username, first_name)

    async def mark_blocked(self, user_id: int, blocked: bool = True, bot_id: int | None = None) -> None:
        """Человек заблокировал бота (или разблокировал). Помечается пара человек-бот;
        users.is_blocked = 1, только если до человека больше не достучаться ни одним ботом."""
        bot_id = bot_id or self.bot.id
        await self.flush_seen()
        await self.db.execute("UPDATE user_bots SET is_blocked = ? WHERE user_id = ? AND bot_id = ?",
                              (int(blocked), user_id, bot_id))
        await self.db.execute(
            "UPDATE users SET is_blocked = NOT EXISTS("
            " SELECT 1 FROM user_bots WHERE user_id = ? AND is_blocked = 0) WHERE id = ?", (user_id, user_id))

    def is_banned(self, user_id: int) -> bool:
        if user_id not in self.banned:
            return False
        until = self.banned[user_id]
        return until is None or until > now()

    async def ban(self, user_id: int, until: int | None, reason: str) -> None:
        if user_id not in self.known_users:
            self.known_users.add(user_id)
            await self.db.execute("INSERT OR IGNORE INTO users(id, created_at, last_seen) VALUES (?, ?, ?)",
                                  (user_id, now(), now()))
        self.banned[user_id] = until
        await self.db.execute("UPDATE users SET is_banned = 1, banned_until = ?, ban_reason = ? WHERE id = ?",
                              (until, reason, user_id))

    async def unban(self, user_id: int) -> None:
        self.banned.pop(user_id, None)
        await self.db.execute(
            "UPDATE users SET is_banned = 0, banned_until = NULL, ban_reason = NULL WHERE id = ?", (user_id,))

    async def best_bots(self, user_id: int) -> list[Bot]:
        """Боты, через которые можно написать человеку: сначала тот, которым он пользовался последним."""
        await self.flush_seen()
        rows = await self.db.fetchall(
            "SELECT bot_id FROM user_bots WHERE user_id = ? AND is_blocked = 0 ORDER BY last_seen DESC", (user_id,))
        return [self.hub.bots[r["bot_id"]] for r in rows if self.hub.is_front(r["bot_id"])]

    async def send_to_user(self, user_id: int, html: str, **kwargs) -> bool:
        """Личное уведомление (например, владельцу зеркала) через любой живой бот, которым он пользовался."""
        for bot in await self.best_bots(user_id) or [self.main]:
            try:
                await bot.send_message(user_id, html, **kwargs)
                return True
            except TelegramForbiddenError:
                await self.mark_blocked(user_id, True, bot.id)
            except TelegramAPIError:
                continue
        return False

    # ---------- экраны ----------
    def set_screen(self, user_id: int, message_id: int, has_media: bool) -> None:
        key = (self.bot.id, user_id)
        self.screens[key] = Screen(message_id, has_media)
        self._screen_ids[key] = message_id

    def screen_of(self, user_id: int) -> Screen | None:
        return self.screens.get((self.bot.id, user_id))

    async def last_screen_id(self, user_id: int) -> int | None:
        """Id прошлого экрана - из памяти или (после перезапуска) из базы."""
        screen = self.screen_of(user_id)
        if screen is not None:
            return screen.message_id
        return await self.db.fetchval("SELECT screen_msg_id FROM user_bots WHERE user_id = ? AND bot_id = ?",
                                      (user_id, self.bot.id))

    def remember_link_msg(self, key: tuple, message_id: int, link: str) -> None:
        if len(self.link_msgs) > 300_000:  # память под контролем
            self.link_msgs.clear()
        self.link_msgs[key] = (message_id, link)

    def forget_bot(self, bot_id: int) -> None:
        """Зеркало удалено: убрать его следы из памяти."""
        for d in (self.screens, self._screen_ids):
            for k in [k for k in d if k[0] == bot_id]:
                d.pop(k, None)
        for k in [k for k in self.link_msgs if k[0] == bot_id]:
            self.link_msgs.pop(k, None)
        for k in [k for k in self._bot_seen if k[1] == bot_id]:
            self._bot_seen.pop(k, None)
        self._mirror_seen.pop(bot_id, None)

    # ---------- привязка чатов ----------
    def start_bind(self, admin_id: int, kind: str, ref: int = 0, wait: int = BIND_WAIT) -> None:
        self.pending_binds[admin_id] = PendingBind(kind, ref, now() + wait)

    def pending_bind(self, admin_id: int) -> PendingBind | None:
        p = self.pending_binds.get(admin_id)
        if p is None or p.until < now():
            self.pending_binds.pop(admin_id, None)
            return None
        return p

    # ---------- буферы ----------
    async def flush_seen(self) -> None:
        bot_seen, self._bot_seen = self._bot_seen, {}
        if bot_seen:
            await self.db.executemany(
                "INSERT INTO user_bots(user_id, bot_id, last_seen) VALUES (?, ?, ?) "
                "ON CONFLICT(user_id, bot_id) DO UPDATE SET last_seen = excluded.last_seen, is_blocked = 0",
                ((uid, bid, ts) for (uid, bid), ts in bot_seen.items()))

    async def flush(self) -> None:
        """Сбрасывает накопленные записи в базу одной пачкой."""
        seen, self._seen = self._seen, {}
        screen_ids, self._screen_ids = self._screen_ids, {}
        mirror_seen, self._mirror_seen = self._mirror_seen, {}
        if seen:
            await self.db.executemany(
                "UPDATE users SET last_seen = ?, username = ?, first_name = ?, is_blocked = 0 WHERE id = ?",
                ((ts, un, fn, uid) for uid, (ts, un, fn) in seen.items()),
            )
        await self.flush_seen()
        if screen_ids:
            await self.db.executemany("UPDATE user_bots SET screen_msg_id = ? WHERE bot_id = ? AND user_id = ?",
                                      ((mid, bid, uid) for (bid, uid), mid in screen_ids.items()))
        if mirror_seen:
            await self.db.executemany("UPDATE mirrors SET last_activity = ?, warned_at = NULL WHERE id = ?",
                                      ((ts, bid) for bid, ts in mirror_seen.items()))
            for bid in mirror_seen:
                m = self.store.mirrors.get(bid)
                if m is not None:
                    m.warned_at = None
        if self.ads is not None:
            await self.ads.flush()
        if self.site is not None:
            await self.site.flush()

    # ---------- админы ----------
    def is_owner(self, user_id: int) -> bool:
        return user_id in self.config.owner_ids

    def admin_ids(self, perm: str | None = None) -> list[int]:
        ids = set(self.config.owner_ids)
        for uid, perms in self.store.admins.items():
            if perm is None or perm in perms:
                ids.add(uid)
        return sorted(ids)

    def perms(self, user_id: int) -> set[str] | None:
        return self.store.perms_of(user_id, self.config.owner_ids)

    def has_perm(self, user_id: int, perm: str) -> bool:
        perms = self.perms(user_id)
        return perms is not None and ("*" in perms or perm in perms)

    async def notify_admins(self, html: str, perm: str | None = None, **kwargs) -> None:
        """Админам - только через главного бота: генератор с людьми не разговаривает, а зеркала чужие."""
        for uid in self.admin_ids(perm):
            try:
                await self.main.send_message(uid, html, **kwargs)
            except TelegramForbiddenError:
                pass
            except TelegramAPIError as e:
                log.warning("Не удалось уведомить админа %s: %s", uid, e)

    async def alert(self, html: str, perm: str | None = None, **kwargs) -> None:
        """Важное событие: админам в личку и в канал логов."""
        await self.notify_admins(html, perm, **kwargs)
        await self.log_event(html)

    async def log_action(self, admin_id: int, action: str, details: str = "", pretty: str = "") -> None:
        await self.db.execute("INSERT INTO admin_log(admin_id, action, details, ts) VALUES (?, ?, ?, ?)",
                              (admin_id, action, details[:500], now()))
        if pretty and self.store.setting("log_admin_actions", 1):
            await self.log_event(f"📜 {pretty}")

    # ---------- канал логов ----------
    @property
    def log_chat(self) -> int:
        return int(self.store.setting("log_chat_id", 0) or 0)

    @property
    def backup_chat(self) -> int:
        return int(self.store.setting("backup_chat_id", 0) or 0)

    async def log_event(self, html: str, **kwargs) -> bool:
        """В канал логов: главным ботом, а если его там нет (главного только что сменили) - генератором."""
        chat = self.log_chat
        if not chat:
            return False
        for bot in dict.fromkeys([self.main, self.gen]):
            try:
                await bot.send_message(chat, html[:4000], disable_notification=True, **kwargs)
                return True
            except TelegramAPIError as e:
                last = e
        log.warning("Канал логов недоступен: %s", last)
        return False

    async def alert_everywhere(self, html: str, **kwargs) -> None:
        """Важное (сменился главный бот): каждому админу любым ботом, который до него достучится, и в логи."""
        for uid in self.admin_ids():
            for bot in dict.fromkeys([self.main, self.gen]):
                try:
                    await bot.send_message(uid, html, **kwargs)
                    break
                except TelegramAPIError:
                    continue
            else:
                await self.send_to_user(uid, html, **kwargs)  # через зеркало, которым человек пользовался
        await self.log_event(html)
