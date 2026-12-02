"""Инвайт-ссылки и цепочки чатов.

Ссылки создаёт скрытый генератор (app.gen): он админ в чатах, а главный бот и зеркала - нет.
Поэтому снос любого зеркала не трогает доступ к чатам.

Смена генератора (например, бывший генератор стал главным ботом, а в GEN_TOKEN вписали новый): чаты не
умирают и не уходят в архив. Пока новый генератор не добавлен в чат, ссылки туда делает главный бот, если он
там админ (chats.via). Новый генератор добавили - главный сам выходит из чата.

Цепочка: у кнопки есть основной чат и резервы по порядку. Основной снесли - основным сразу становится
следующий, ссылки не прерываются ни на секунду. Админам приходит одно сообщение с кнопками
"сделать основным другой". Снесённые чаты уходят в архив цепочки.

Скорость: бот заранее держит по несколько готовых ссылок в основной чат каждой кнопки (пул). Нажатие -
это один UPDATE в базе, без ожидания Telegram. Пул пополняется в фоне. Ссылки в резервы и пустой пул -
создаются на лету.
"""
import asyncio
import logging
from dataclasses import dataclass
from html import escape

from aiogram import Bot
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import ChatMemberAdministrator

from ..app import App
from ..store import Item, now
from ..ui import button, markup

log = logging.getLogger(__name__)

DEAD_KEEP_DAYS = 30
CREATE_PAUSE = 0.3  # пауза между созданием ссылок в запас: бережём лимиты Telegram


class LinkUnavailable(Exception):
    """Чат недоступен: бота выкинули, отобрали права или чат удалён."""

    def __init__(self, reason: str, bot_id: int = 0) -> None:
        super().__init__(reason)
        self.bot_id = bot_id


class LinkBusy(Exception):
    """Флуд-контроль Telegram или сеть - стоит повторить чуть позже."""


@dataclass(slots=True)
class Issued:
    link: str
    expires_at: int | None
    chat_id: int


class LinkService:
    def __init__(self, app: App) -> None:
        self.app = app
        self.revoke_queue: asyncio.Queue[tuple[int, str, int]] = asyncio.Queue()  # (чат, ссылка, кто создал)
        self.pool_counts: dict[int, int] = {}
        self.wake = asyncio.Event()
        self.create_pause = CREATE_PAUSE

    # ---------- выдача ----------
    async def issue(self, item: Item, user_id: int, chat_id: int | None = None) -> Issued:
        """Личная ссылка в основной чат кнопки или в указанный резерв.
        Основной чат оказался мёртвым - он уходит в архив, и ссылка выдаётся в новый основной."""
        target = chat_id if chat_id is not None else item.chat_id
        for _ in range(3):
            if target is None:
                raise LinkUnavailable("в цепочке нет живых чатов")
            try:
                return await self._issue(item, user_id, target)
            except LinkUnavailable as e:
                was_main = target == item.chat_id
                if not await self.create_failed(target, e):
                    raise  # чат не умер, а ждёт нового генератора: в резерв не перескакиваем
                if chat_id is not None or not was_main:
                    raise
                item = self.app.store.items.get(item.id) or item
                target = item.chat_id
        raise LinkUnavailable("чаты цепочки недоступны")

    async def _issue(self, item: Item, user_id: int, chat_id: int) -> Issued:
        db, t = self.app.db, now()
        row = await db.fetchone(
            "SELECT link, expires_at FROM invite_links WHERE user_id = ? AND item_id = ? AND revoked = 0 "
            "AND used_at IS NULL AND chat_id = ? AND mode = ? AND (expires_at IS NULL OR expires_at > ?) LIMIT 1",
            (user_id, item.id, chat_id, item.mode, t + 60),
        )
        if row is not None:
            return Issued(row["link"], row["expires_at"], chat_id)

        ttl = int(self.app.store.setting("link_ttl_minutes", 60))  # один срок для всех кнопок, в настройках
        expires = t + ttl * 60 if ttl > 0 else None
        if chat_id == item.chat_id:
            link = await db.returning(
                "UPDATE invite_links SET user_id = ?, assigned_at = ?, expires_at = ? WHERE link = ("
                " SELECT link FROM invite_links WHERE item_id = ? AND chat_id = ? AND mode = ?"
                " AND user_id IS NULL AND revoked = 0 ORDER BY created_at LIMIT 1) RETURNING link",
                (user_id, t, expires, item.id, chat_id, item.mode),
            )
            self.wake.set()  # пул стал меньше - пополнить
            if link:
                self.pool_counts[item.id] = max(0, self.pool_counts.get(item.id, 1) - 1)
                return Issued(link, expires, chat_id)

        link, creator = await self._create(item, chat_id, expire_date=expires)
        await db.execute(
            "INSERT INTO invite_links(link, item_id, chat_id, mode, user_id, created_at, assigned_at, expires_at, creator)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (link, item.id, chat_id, item.mode, user_id, t, t, expires, creator),
        )
        return Issued(link, expires, chat_id)

    def bot_for(self, chat_id: int) -> Bot:
        """Кто делает ссылки в этот чат: генератор, а пока его меняют - главный бот, если он там админ."""
        chat = self.app.store.chats.get(chat_id)
        if chat is not None and chat.via and chat.via != self.app.gen.id and chat.via == self.app.main.id:
            return self.app.main
        return self.app.gen

    async def _create(self, item: Item, chat_id: int, expire_date: int | None = None) -> tuple[str, int]:
        kwargs: dict = {"chat_id": chat_id, "name": item.label[:32] or None, "expire_date": expire_date}
        if item.mode == "request":
            kwargs["creates_join_request"] = True
        else:
            kwargs["member_limit"] = 1
        bot = self.bot_for(chat_id)
        try:
            invite = await bot.create_chat_invite_link(**kwargs)
        except TelegramRetryAfter as e:
            raise LinkBusy(f"флуд-контроль, {e.retry_after} с") from e
        except (TelegramForbiddenError, TelegramBadRequest) as e:
            raise LinkUnavailable(e.message, bot.id) from e
        except TelegramAPIError as e:
            raise LinkBusy(str(e)) from e
        chat = self.app.store.chats.get(chat_id)
        if chat is not None and not chat.via:  # первая удачная ссылка подтверждает, кто тут админ
            chat.via = bot.id
            await self.app.db.execute("UPDATE chats SET via = ? WHERE id = ?", (bot.id, chat_id))
        return invite.invite_link, bot.id

    async def create_failed(self, chat_id: int, e: LinkUnavailable) -> bool:
        """Ссылка не создалась. Чат считается снесённым, только если это сказал генератор, который точно
        был там админом. Иначе (генератор сменился, его ещё не добавили) чат ждёт генератора. -> снесён ли."""
        chat = self.app.store.chats.get(chat_id)
        gen = self.app.gen
        if e.bot_id == gen.id and (chat is None or chat.via == gen.id):
            await self.chat_failed(chat_id, str(e))
            return True
        await self.mark_waiting(chat_id)
        return False

    # ---------- пул ----------
    async def refill_loop(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=30)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()
            try:
                await self.refill()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Ошибка пополнения пула ссылок")
                await asyncio.sleep(10)

    async def refill(self) -> None:
        store, db = self.app.store, self.app.db
        target = max(0, int(store.setting("pool_size", 5)))
        ready = {i.id: i for i in store.menu if i.kind == "invite" and store.item_ready(i)}
        counts: dict[int, int] = {}
        stale: list[tuple[int, str]] = []
        for r in await db.fetchall("SELECT link, item_id, chat_id, mode, creator FROM invite_links "
                                   "WHERE user_id IS NULL AND revoked = 0"):
            item = ready.get(r["item_id"])
            if (item is None or item.chat_id != r["chat_id"] or item.mode != r["mode"]
                    or (r["creator"] and r["creator"] != self.bot_for(r["chat_id"]).id)):
                # кнопку выключили, сменился основной чат, режим или бот, который делает ссылки в этот чат
                stale.append((r["chat_id"], r["link"], r["creator"]))
            else:
                counts[item.id] = counts.get(item.id, 0) + 1
        if stale:
            await db.executemany("UPDATE invite_links SET revoked = 1 WHERE link = ?",
                                 ((link,) for _, link, _ in stale))
            for triple in stale:
                self.revoke_queue.put_nowait(triple)
        self.pool_counts = {item_id: counts.get(item_id, 0) for item_id in ready}

        for item in ready.values():
            chat_id = item.chat_id
            while chat_id is not None and self.pool_counts[item.id] < target:
                try:
                    link, creator = await self._create(item, chat_id)
                except LinkBusy:
                    await asyncio.sleep(5)
                    return  # продолжим на следующем круге
                except LinkUnavailable as e:
                    await self.create_failed(chat_id, e)
                    break
                await db.execute(
                    "INSERT INTO invite_links(link, item_id, chat_id, mode, created_at, creator) VALUES (?, ?, ?, ?, ?, ?)",
                    (link, item.id, chat_id, item.mode, now(), creator),
                )
                self.pool_counts[item.id] += 1
                await asyncio.sleep(self.create_pause)

    # ---------- отзыв ----------
    async def revoke(self, where: str, params: tuple = ()) -> int:
        """Отзывает живые ссылки по условию: сразу в базе, в Telegram - фоновой очередью."""
        rows = await self.app.db.fetchall(
            f"SELECT link, chat_id, creator FROM invite_links WHERE revoked = 0 AND used_at IS NULL AND ({where})",
            params)
        if rows:
            await self.app.db.executemany("UPDATE invite_links SET revoked = 1 WHERE link = ?",
                                          ((r["link"],) for r in rows))
            for r in rows:
                self.revoke_queue.put_nowait((r["chat_id"], r["link"], r["creator"]))
        return len(rows)

    async def revoke_worker(self) -> None:
        while True:
            chat_id, link, creator = await self.revoke_queue.get()
            bot = self.app.hub.bots.get(creator) if creator else None
            try:
                await (bot or self.app.gen).revoke_chat_invite_link(chat_id, link)
            except TelegramRetryAfter as e:
                self.revoke_queue.put_nowait((chat_id, link, creator))
                await asyncio.sleep(e.retry_after + 1)
            except TelegramAPIError:
                pass  # чат недоступен или ссылка уже мертва
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Ошибка отзыва ссылки")
            await asyncio.sleep(0.05)

    async def cleanup(self) -> None:
        t = now()
        await self.revoke("user_id IS NOT NULL AND expires_at IS NOT NULL AND expires_at <= ?", (t,))
        hours = int(self.app.store.setting("cleanup_hours", 24))
        if hours > 0:
            await self.revoke("user_id IS NOT NULL AND assigned_at < ?", (t - hours * 3600,))
        await self.app.db.execute("DELETE FROM invite_links WHERE revoked = 1 AND created_at < ?",
                                  (t - DEAD_KEEP_DAYS * 86400,))

    # ---------- события ----------
    async def register_join(self, chat_id: int, link: str, user_id: int) -> bool:
        """Юзер вступил по нашей ссылке: статистика + ссылку в отзыв, чтобы не висела в чате."""
        db = self.app.db
        row = await db.fetchone("SELECT item_id, chat_id, revoked, creator FROM invite_links WHERE link = ?", (link,))
        if row is None or row["chat_id"] != chat_id:
            return False
        if await db.execute_rowcount(
                "UPDATE invite_links SET used_at = ?, revoked = 1 WHERE link = ? AND used_at IS NULL", (now(), link)):
            await db.execute("INSERT INTO joins(item_id, chat_id, user_id, ts) VALUES (?, ?, ?, ?)",
                             (row["item_id"], chat_id, user_id, now()))
            self.app.hub.spawn(self.app.ads.show_join(user_id))
            if not row["revoked"]:
                self.revoke_queue.put_nowait((chat_id, link, row["creator"]))
        return True

    async def owner_of(self, link: str) -> int | None:
        """Кому выдана ссылка. None - ссылка не наша."""
        row = await self.app.db.fetchone("SELECT user_id FROM invite_links WHERE link = ?", (link,))
        return None if row is None else (row["user_id"] or 0)

    # ---------- цепочки ----------
    async def _set_order(self, item_id: int, chain: list[int]) -> None:
        await self.app.db.executemany("UPDATE item_chats SET position = ? WHERE item_id = ? AND chat_id = ?",
                                      ((p, item_id, c) for p, c in enumerate(chain)))

    async def add_chat(self, item_id: int, chat_id: int) -> int:
        """Добавляет чат в конец цепочки (пустая цепочка - он сразу основной). -> место в цепочке (0 - основной)."""
        item = self.app.store.items.get(item_id)
        if item is None:
            return -1
        if chat_id in item.chain:
            return item.chain.index(chat_id)
        pos = await self.app.db.fetchval(
            "SELECT COALESCE(MAX(position), -1) + 1 FROM item_chats WHERE item_id = ? AND dead = 0", (item_id,))
        await self.app.db.execute(
            "INSERT INTO item_chats(item_id, chat_id, position) VALUES (?, ?, ?) "
            "ON CONFLICT(item_id, chat_id) DO UPDATE SET position = excluded.position, dead = 0, dead_at = NULL, "
            "dead_reason = NULL", (item_id, chat_id, pos))
        await self.app.db.execute("UPDATE items SET kind = 'invite', broken = 0 WHERE id = ?", (item_id,))
        await self.app.reload()
        self.wake.set()
        item = self.app.store.items[item_id]
        return item.chain.index(chat_id)

    async def promote(self, item_id: int, chat_id: int) -> bool:
        """Сделать чат основным. Остальные сохраняют свой порядок: R1 R2 R3 → выбрали R3 → R3 R1 R2."""
        item = self.app.store.items.get(item_id)
        if item is None or chat_id not in item.chain:
            return False
        if item.chain[0] == chat_id:
            return True
        old_main = item.chain[0]
        chain = [chat_id] + [c for c in item.chain if c != chat_id]
        await self._set_order(item_id, chain)
        await self.app.reload()
        self.wake.set()
        if old_main != chat_id and item.is_active:
            self.app.updates.changed(item_id, item.label)
        return True

    async def move_chat(self, item_id: int, chat_id: int, delta: int) -> None:
        item = self.app.store.items.get(item_id)
        if item is None or chat_id not in item.chain:
            return
        chain = list(item.chain)
        i = chain.index(chat_id)
        j = min(max(i + delta, 0), len(chain) - 1)
        chain.insert(j, chain.pop(i))
        await self._set_order(item_id, chain)
        await self.app.reload()
        self.wake.set()

    async def remove_chat(self, item_id: int, chat_id: int) -> None:
        """Убрать чат из цепочки совсем (и из архива). Его неиспользованные ссылки отзываются."""
        await self.revoke("item_id = ? AND chat_id = ?", (item_id, chat_id))
        await self.app.db.execute("DELETE FROM item_chats WHERE item_id = ? AND chat_id = ?", (item_id, chat_id))
        await self.app.reload()
        await self.forget_if_dead(chat_id)
        self.wake.set()

    async def clear_archive(self, item_id: int) -> int:
        item = self.app.store.items.get(item_id)
        dead = list(item.archived) if item else []
        await self.app.db.execute("DELETE FROM item_chats WHERE item_id = ? AND dead = 1", (item_id,))
        await self.app.reload()
        for chat_id in dead:
            await self.forget_if_dead(chat_id)
        return len(dead)

    async def forget_if_dead(self, chat_id: int) -> None:
        """Мёртвый чат, которого нет ни в одной цепочке (даже в архиве), убирается из списка подключённых."""
        if await self.app.db.execute_rowcount(
                "DELETE FROM chats WHERE id = ? AND is_present = 0 "
                "AND id NOT IN (SELECT chat_id FROM item_chats)", (chat_id,)):
            await self.app.reload()

    # ---------- живость чатов ----------
    async def chat_gone(self, chat_id: int, reason: str) -> None:
        """Чат удалён, заморожен или генератора там больше нет."""
        await self.app.db.execute("UPDATE chats SET is_present = 0, can_invite = 0, updated_at = ? WHERE id = ?",
                                  (now(), chat_id))
        await self.chat_failed(chat_id, reason)
        await self.forget_if_dead(chat_id)

    async def _touch_link(self, chat_id: int, bot: Bot) -> None:
        """Пересохраняет одну живую ссылку этого бота в чате без изменений: новых ссылок не появляется.
        Берём ссылку из запаса (у неё нет срока), чтобы протухшая ссылка не выдала себя за мёртвый чат."""
        row = await self.app.db.fetchone(
            "SELECT link, item_id FROM invite_links WHERE chat_id = ? AND revoked = 0 AND used_at IS NULL "
            "AND creator = ? ORDER BY user_id IS NOT NULL, created_at DESC LIMIT 1", (chat_id, bot.id))
        if row is None:
            return
        item = self.app.store.items.get(row["item_id"])
        try:
            await bot.edit_chat_invite_link(chat_id, row["link"], name=item.label[:32] if item else None)
        except TelegramBadRequest as e:
            if "INVITE" in e.message.upper() or "LINK" in e.message.upper():
                await self.app.db.execute("UPDATE invite_links SET revoked = 1 WHERE link = ?", (row["link"],))
                return  # протухла сама ссылка, с чатом всё в порядке
            raise

    async def _probe(self, bot: Bot, chat_id: int) -> str:
        """ok - бот админ с правом приглашать и может действовать; norights; gone; unknown (сбой сети)."""
        try:
            me = await bot.get_chat_member(chat_id, bot.id)
            if me.status in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED):
                return "gone"
            if not (isinstance(me, ChatMemberAdministrator) and me.can_invite_users):
                return "norights"
            await self._touch_link(chat_id, bot)
        except TelegramRetryAfter:
            raise
        except (TelegramBadRequest, TelegramForbiddenError):
            return "gone"
        except TelegramAPIError:
            return "unknown"
        return "ok"

    async def check_chats(self) -> None:
        """Проверка всех чатов без создания новых ссылок: есть ли генератор и права, а в чатах с запасом ссылок
        ещё и настоящее действие: пересохранить одну готовую ссылку с тем же названием.
        Так ловятся и удалённые, и замороженные чаты, о которых Telegram ничего не присылает.

        Снесённым чат считается, только если его не видит генератор, который раньше точно был там админом.
        Генератора сменили, а новый ещё не в чате - чат ждёт (ссылки пока делает главный бот, если он там).
        Сбои сети и сервера Telegram чат мёртвым не делают: проверим в следующий раз."""
        gen, main, db = self.app.gen, self.app.main, self.app.db
        for chat in list(self.app.store.chats.values()):
            try:
                res = {gen.id: await self._probe(gen, chat.id)}
                if res[gen.id] != "ok" and main is not gen:
                    res[main.id] = await self._probe(main, chat.id)
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
                continue
            ok = gen.id if res[gen.id] == "ok" else (main.id if res.get(main.id) == "ok" else None)
            if ok is not None:
                if not (chat.can_invite and chat.is_present) or chat.via != ok:
                    await db.execute("UPDATE chats SET is_present = 1, can_invite = 1, via = ? WHERE id = ?",
                                     (ok, chat.id))
                    await self.app.reload()
                    self.wake.set()
                if ok == gen.id and chat.via == main.id and main is not gen:
                    await self.leave_main(chat.id)
                await self.chat_restored(chat.id)
            elif "unknown" in res.values():
                continue
            elif chat.via == gen.id:  # генератор точно был тут админом, а теперь нет
                if res[gen.id] == "gone":
                    await self.chat_gone(chat.id, "чат удалён, заморожен или генератора там больше нет")
                elif chat.can_invite or not chat.is_present:
                    await db.execute("UPDATE chats SET is_present = 1, can_invite = 0 WHERE id = ?", (chat.id,))
                    await self.app.reload()
                    await self.chat_failed(chat.id, "у генератора нет права Приглашать пользователей")
            else:
                await self.mark_waiting(chat.id)
            await asyncio.sleep(0.3)
        await self.remind_waiting()

    async def leave_main(self, chat_id: int) -> None:
        """Новый генератор уже в чате: главный бот (бывший генератор) выходит, чтобы не светиться
        в списке админов и не получать сообщения из чата."""
        if self.app.main is self.app.gen:
            return
        try:
            await self.app.main.leave_chat(chat_id)
        except TelegramAPIError:
            pass

    async def mark_waiting(self, chat_id: int) -> None:
        """Чат жив, но генератор там не админ (его сменили). В архив не уходит, ждёт генератора."""
        chat = self.app.store.chats.get(chat_id)
        if chat is not None and chat.can_invite:
            await self.app.db.execute("UPDATE chats SET can_invite = 0 WHERE id = ?", (chat_id,))
            await self.app.reload()

    def needs_gen(self) -> list:
        """Чаты из цепочек, где генератор ещё не админ: ссылки туда делает главный бот или их пока нет."""
        store = self.app.store
        used = {c for i in store.items.values() for c in i.chain}
        return [c for c in store.chats.values() if c.id in used and c.via != self.app.gen.id
                and (c.is_present or not c.can_invite)]

    def waiting(self) -> list:
        """Из них те, куда сейчас вообще некому делать ссылки."""
        return [c for c in self.needs_gen() if not c.can_invite]

    async def remind_waiting(self) -> None:
        """Один раз на каждый новый генератор: список чатов, куда его надо добавить."""
        need = self.needs_gen()
        gen_id = self.app.gen.id
        if not need or self.app.store.setting("waiting_reminded", 0) == gen_id:
            return
        await self.app.set_setting("waiting_reminded", gen_id)
        titles = "\n".join(f"{'🔁' if c.can_invite else '⏳'} {escape(c.title)}" for c in need[:40])
        waiting = need
        base = f"https://t.me/{self.app.gen_username}"
        kb = markup([[button("➕ В канал", url=f"{base}?startchannel&admin=invite_users"),
                      button("➕ В группу", url=f"{base}?startgroup=bind&admin=invite_users+anonymous")],
                     [button("🔌 Чаты генератора", cb="a:chats")]])
        await self.app.alert(
            f"🔁 <b>Генератор сменился: @{escape(self.app.gen_username)}</b>\n\nДобавь его админом "
            f"(право Приглашать пользователей) в чаты, где его ещё нет ({len(waiting)}):\n{titles}\n\n"
            "Цепочки и резервы на месте.\n🔁 ссылки туда пока делает главный бот\n"
            "⏳ ссылок туда нет, пока не добавишь генератора\nДобавишь, и главный бот сам выйдет из чата.",
            perm="links", reply_markup=kb)

    def _title(self, chat_id: int | None) -> str:
        chat = self.app.store.chats.get(chat_id or 0)
        return escape(chat.title if chat else str(chat_id))

    async def chat_failed(self, chat_id: int, reason: str) -> None:
        """Чат недоступен: уходит в архив всех цепочек, где он был живым; основным становится следующий.
        Админам одно сообщение на кнопку, с выбором другого основного."""
        store, db = self.app.store, self.app.db
        before = {i.id: list(i.chain) for i in store.items.values() if chat_id in i.chain}
        await db.execute(
            "UPDATE invite_links SET revoked = 1 WHERE chat_id = ? AND used_at IS NULL AND revoked = 0", (chat_id,))
        if not before:
            return
        await db.execute("UPDATE item_chats SET dead = 1, dead_at = ?, dead_reason = ? WHERE chat_id = ? AND dead = 0",
                         (now(), reason[:200], chat_id))
        await self.app.reload()
        self.wake.set()
        title = self._title(chat_id)
        for item_id, chain in before.items():
            item = store.items.get(item_id)
            if item is None:
                continue
            was_main = chain[0] == chat_id
            name = escape(item.label)
            kb_rows = []
            if was_main and item.chain:
                text = (f"🔁 <b>{name}</b>: основной чат <b>{title}</b> недоступен ({escape(reason)[:120]}).\n"
                        f"Основным автоматически стал <b>{self._title(item.chat_id)}</b>, ссылки уже ведут туда.")
                if item.reserves:
                    text += "\n\nСделать основным другой резерв:"
                    kb_rows += [[button(f"⭐️ {self.app.store.chats[c].title if c in self.app.store.chats else c}",
                                        cb=f"x:promote:{item.id}:{c}")] for c in item.reserves]
                else:
                    text += "\n\n⚠️ Резервов больше нет, добавь новый чат."
                if item.is_active:
                    self.app.updates.changed(item.id, item.label)
            elif was_main:
                # резервов нет: замена в одно действие - добавить бота в новый чат прямо из этого сообщения
                text = (f"⚠️ <b>{name}</b>: основной чат <b>{title}</b> недоступен ({escape(reason)[:120]}), "
                        "резервов нет.\n\nНажми ➕ ниже и выбери новый чат: он сразу станет основным "
                        "у этой кнопки, больше ничего делать не нужно (в течение часа).")
                for uid in self.app.admin_ids("links"):
                    self.app.start_bind(uid, "item", item.id, wait=3600)
                base = f"https://t.me/{self.app.gen_username}"
                kb_rows.append([button("➕ Новая группа", url=f"{base}?startgroup=bind&admin=invite_users+anonymous"),
                                button("➕ Новый канал", url=f"{base}?startchannel&admin=invite_users")])
            else:
                text = (f"⚠️ <b>{name}</b>: резерв <b>{title}</b> недоступен и убран из цепочки. "
                        f"Резервов осталось: {len(item.reserves)}.")
            kb_rows.append([button("⚙️ Цепочка чатов", cb=f"a:chain:{item.id}")])
            await self.app.alert(text, perm="links", reply_markup=markup(kb_rows))

    async def chat_restored(self, chat_id: int) -> None:
        """Чат снова доступен. Если он лежал в архиве цепочки - возвращается в её конец резервом."""
        rows = await self.app.db.fetchall("SELECT item_id FROM item_chats WHERE chat_id = ? AND dead = 1", (chat_id,))
        for r in rows:
            pos = await self.app.db.fetchval(
                "SELECT COALESCE(MAX(position), -1) + 1 FROM item_chats WHERE item_id = ? AND dead = 0", (r["item_id"],))
            await self.app.db.execute("UPDATE item_chats SET dead = 0, dead_at = NULL, dead_reason = NULL, position = ? "
                                      "WHERE item_id = ? AND chat_id = ?", (pos, r["item_id"], chat_id))
        if rows:
            await self.app.reload()
            names = ", ".join(escape(self.app.store.items[r["item_id"]].label) for r in rows
                              if r["item_id"] in self.app.store.items)
            await self.app.alert(f"✅ Чат <b>{self._title(chat_id)}</b> снова доступен и вернулся в конец цепочки "
                                 f"резервом: {names}.", perm="links")
        self.wake.set()
