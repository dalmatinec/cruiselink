"""Банк запасных токенов главного бота.

Заранее созданные боты лежат в запасе. Главного снесли (Telegram ответил 401) - через пару секунд главным
становится первый живой из банка: то же меню, кнопки, ссылки, реклама, база. Сайт и зеркала сразу ведут на него.
Чатов эти боты не касаются: ссылки делает скрытый генератор, поэтому замена мгновенная.

Токен текущего главного хранится в базе (settings.main_token) и после перезапуска берётся оттуда, а не из .env.
Тем, кто пользовался только старым ботом, новый написать первым не может (так устроен Telegram):
их приводят сайт, зеркала и рассылка через зеркала.
"""
import asyncio
import logging
import re
from dataclasses import dataclass
from html import escape

from aiogram.exceptions import TelegramAPIError, TelegramUnauthorizedError
from aiogram.types import BotCommand

from ..app import App
from ..store import now

log = logging.getLogger(__name__)

TOKEN_FIND = re.compile(r"\d{1,20}:[A-Za-z0-9_-]{30,64}")


@dataclass(slots=True)
class Spare:
    id: int
    token: str
    username: str
    ok: bool
    position: int


class BankService:
    def __init__(self, app: App) -> None:
        self.app = app
        self.lock = asyncio.Lock()
        self.pending_spare: dict[int, int] = {}  # владелец -> до какого времени ждём "запасного в один клик"

    async def spares(self) -> list[Spare]:
        return [Spare(r["id"], r["token"], r["username"], bool(r["ok"]), r["position"])
                for r in await self.app.db.fetchall("SELECT * FROM bank ORDER BY position, added_at")]

    async def add_tokens(self, text: str) -> list[str]:
        """Вставка пачкой: каждый токен проверяется. -> строки отчёта."""
        app, out = self.app, []
        tokens = list(dict.fromkeys(TOKEN_FIND.findall(text or "")))
        if not tokens:
            return ["⚠️ Не нашёл ни одного токена. Каждый с новой строки, вида 123456:AAH..."]
        pos = await app.db.fetchval("SELECT COALESCE(MAX(position), 0) + 1 FROM bank") or 1
        for token in tokens:
            bot = app.hub.new_bot(token)
            if bot.id in (app.main.id, app.gen.id) or bot.id in app.store.mirrors:
                out.append(f"⚠️ {bot.id}: этот бот уже работает (главный, генератор или зеркало)")
                continue
            try:
                me = await bot.get_me()
            except TelegramUnauthorizedError:
                out.append(f"❌ {bot.id}: Telegram не принял токен")
                continue
            except TelegramAPIError as e:
                out.append(f"⚠️ {bot.id}: Telegram не ответил ({e}), попробуй ещё раз")
                continue
            await app.db.execute("INSERT INTO bank(id, token, username, added_at, ok, position) VALUES (?, ?, ?, ?, 1, ?) "
                                 "ON CONFLICT(id) DO UPDATE SET token = excluded.token, username = excluded.username, ok = 1",
                                 (bot.id, token, me.username or "", now(), pos))
            pos += 1
            out.append(f"✅ @{escape(me.username or str(bot.id))} в банке")
        return out

    async def check(self) -> None:
        """Раз в сутки и по кнопке: живы ли запасные (getMe)."""
        for sp in await self.spares():
            ok = True
            try:
                await self.app.hub.new_bot(sp.token).get_me()
            except TelegramUnauthorizedError:
                ok = False
            except TelegramAPIError:
                continue
            if ok != sp.ok:
                await self.app.db.execute("UPDATE bank SET ok = ? WHERE id = ?", (int(ok), sp.id))
            await asyncio.sleep(0.2)

    async def remove(self, bot_id: int) -> None:
        await self.app.db.execute("DELETE FROM bank WHERE id = ?", (bot_id,))

    async def remove_bad(self) -> int:
        return await self.app.db.execute_rowcount("DELETE FROM bank WHERE ok = 0")

    async def promote(self, bot_id: int | None = None, reason: str = "") -> str | None:
        """Сделать запасного главным (первого живого или указанного). -> его username или None, если некого."""
        app = self.app
        async with self.lock:
            for sp in await self.spares():
                if bot_id is not None and sp.id != bot_id:
                    continue
                if bot_id is None and not sp.ok:
                    continue
                new = app.hub.new_bot(sp.token)
                try:
                    me = await new.get_me()
                except TelegramAPIError:
                    await app.db.execute("UPDATE bank SET ok = 0 WHERE id = ?", (sp.id,))
                    if bot_id is not None:
                        return None
                    continue
                old = await app.hub.replace_main(new, me.username or "")
                app.hub.can_manage = bool(getattr(me, "can_manage_bots", False))
                try:
                    await new.set_my_commands([BotCommand(command="start", description="Главное меню")])
                except TelegramAPIError:
                    pass
                await app.db.execute("DELETE FROM bank WHERE id = ?", (sp.id,))
                await app.set_setting("main_token", sp.token)
                await app.set_setting(f"hook_{new.id}", app.config.hook_url(new.id) if app.config.use_webhook else "")
                await app.flush()
                await app.db.execute("DELETE FROM user_bots WHERE bot_id = ?", (old.id,))
                await app.media.forget_bot(old.id)
                app.forget_bot(old.id)
                left = len([s for s in await self.spares() if s.ok])
                text = (f"🚨 <b>Главный бот сменился</b>{f' ({escape(reason)})' if reason else ''}\n"
                        f"✅ Теперь главный: <b>@{escape(me.username or '')}</b>\n"
                        "Меню, кнопки, ссылки и реклама те же. Сайт и зеркала уже ведут на него.\n"
                        f"В банке осталось: {left}")
                if app.gen is new:
                    text += ("\n\n⚠️ Отдельного генератора нет: новый главный не админ в чатах, ссылки не выдаются, "
                             "пока не добавишь его в чаты.")
                await app.alert_everywhere(text)
                return me.username or ""
        return None

    async def on_main_dead(self) -> bool:
        if not self.app.store.setting("bank_auto", 1):
            await self.app.alert_everywhere("🚨 Главный бот заблокирован, а автозамена выключена. "
                                            "Включи её или замени вручную в /admin → 🤖 Боты и токены.")
            return False
        username = await self.promote(reason="старый заблокирован")
        if username is None:
            await self.app.alert_everywhere("🚨 <b>Главный бот заблокирован, а в банке нет живых токенов.</b>\n"
                                            "Добавь токен: /admin → 🤖 Боты и токены (в зеркале или с сайта).")
            return False
        return True
