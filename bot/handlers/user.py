"""Пользовательская часть (главный бот и все зеркала). Всё строится из кэша в памяти; база - только при выдаче ссылки.

Callback-данные:
  m                 главное меню
  i:<id>            кнопка: ссылка в основной чат цепочки приходит отдельным сообщением
  r:<id>:<чат>      резерв кнопки: ссылка в этот резервный чат
  cl:<id>           закрыть сообщение со ссылкой
"""
import asyncio
import math

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, LinkPreviewOptions, Message, User

from ..app import App
from ..richtext import html_to_plain
from ..services.links import LinkBusy, LinkUnavailable
from ..store import Item, now
from ..ui import current_of, fill, markup, menu_rows, minutes_text, safe_delete, show, sys_button

router = Router(name="user")
router.message.filter(F.chat.type == "private")


def home(app: App, user: User) -> tuple[str, int | None, object]:
    store = app.store
    text = store.text("start")
    html = fill(text.html, user=user)
    rows = menu_rows(store)
    if not rows:
        html = f"{html}\n\n{store.text('empty_menu').html}".strip()
    if store.setting("mirrors_enabled", 1) and store.setting("mirror_button", 1):
        key = "mirror_my" if user.id in store.mirror_owners else "mirror_create"
        rows.append([sys_button(store, key, cb="mir")])
    return html, text.media_id, markup(rows)


@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject, state: FSMContext, app: App) -> None:
    await state.set_state(None)
    user, chat_id = message.from_user, message.chat.id
    if app.store.setting("clean_chat", 1):
        await safe_delete(app, chat_id, message.message_id)
    payload = command.args or ""
    plain = not (payload == "mirror" or (payload.startswith("i") and payload[1:].isdigit()))
    ad_before = plain and app.store.setting("ad_start_pos", "after") == "before"
    if ad_before:  # реклама над стартовым сообщением
        await app.ads.show(chat_id, user.id, "start")
    html, media_id, kb = home(app, user)
    await show(app, user.id, chat_id, html, media_id, kb)
    if payload == "mirror" and app.store.setting("mirrors_enabled", 1):  # с сайта: "Создать зеркало"
        from .mirror import screen
        html, kb = await screen(app, user)
        await show(app, user.id, chat_id, html, None, kb)
        return
    if payload.startswith("i") and payload[1:].isdigit():  # прямая ссылка на кнопку: t.me/bot?start=i5
        await open_item(app, user, chat_id, app.store.items.get(int(payload[1:])), None)
        return
    if ad_before:
        return
    delay = int(app.store.setting("ad_start_delay", 0))
    if delay > 0:  # реклама через N секунд после стартового сообщения, ответ на /start не ждёт
        bot = app.bot

        async def later() -> None:
            await asyncio.sleep(delay)
            await app.ads.show(chat_id, user.id, "start", bot)
        app.hub.spawn(later())
    else:
        await app.ads.show(chat_id, user.id, "start")


@router.callback_query(F.data == "m")
async def cb_home(call: CallbackQuery, app: App) -> None:
    await call.answer()
    html, media_id, kb = home(app, call.from_user)
    await show(app, call.from_user.id, call.message.chat.id, html, media_id, kb, current=current_of(call.message))


@router.callback_query(F.data.regexp(r"^i:\d+$"))
async def cb_item(call: CallbackQuery, app: App) -> None:
    item = app.store.items.get(int(call.data.split(":")[1]))
    await open_item(app, call.from_user, call.message.chat.id, item, call)


@router.callback_query(F.data.regexp(r"^r:\d+:-?\d+$"))
async def cb_reserve(call: CallbackQuery, app: App) -> None:
    _, item_id, chat = call.data.split(":")
    item = app.store.items.get(int(item_id))
    await open_item(app, call.from_user, call.message.chat.id, item, call, int(chat))


@router.callback_query(F.data.regexp(r"^cl:\d+(:-?\d+)?$"))
async def cb_close(call: CallbackQuery, app: App) -> None:
    """Закрыть сообщение со ссылкой. Главное меню остаётся."""
    parts = call.data.split(":")
    chat = int(parts[2]) if len(parts) > 2 else None
    app.link_msgs.pop((app.bot.id, call.from_user.id, int(parts[1]), chat), None)
    await call.answer()
    await safe_delete(app, call.message.chat.id, call.message.message_id)


@router.callback_query(F.data == "noop")
async def cb_noop(call: CallbackQuery) -> None:
    await call.answer()


async def open_item(app: App, user: User, chat_id: int, item: Item | None, call: CallbackQuery | None,
                    reserve_chat: int | None = None) -> None:
    """Каждая кнопка присылает ссылку отдельным сообщением с кнопкой Закрыть. Меню остаётся на месте.
    Основной чат снесли прямо сейчас - человек всё равно получит ссылку: уже в новый основной."""
    store = app.store

    async def popup(key: str | None = None) -> None:
        if call is not None:
            text = html_to_plain(store.text(key).html)[:190] if key else None
            await call.answer(text, show_alert=bool(key) and key != "link_sent")

    if item is None or not item.is_active or item.kind != "invite":
        return await popup("unavailable")
    if reserve_chat is not None and reserve_chat not in item.reserves:
        if reserve_chat == item.chat_id:  # резерв уже стал основным - отдаём основной
            reserve_chat = None
        else:
            return await popup("reserve_gone")
    target = reserve_chat if reserve_chat is not None else item.chat_id
    if not store.item_ready(item, target):
        return await popup("unavailable")
    try:
        issued = await app.links.issue(item, user.id, reserve_chat)
    except LinkBusy:
        return await popup("busy")
    except LinkUnavailable:
        return await popup("unavailable")

    item = store.items.get(item.id) or item  # цепочка могла сдвинуться во время выдачи
    if issued.chat_id in item.reserves:
        title = item.reserve_name(item.reserves.index(issued.chat_id) + 1)
        key = (app.bot.id, user.id, item.id, issued.chat_id)
    else:
        title = item.label
        key = (app.bot.id, user.id, item.id, None)
    sent = app.link_msgs.get(key)
    if sent is not None:
        if sent[1] == issued.link:  # эта ссылка уже лежит в чате: второй раз не шлём
            return await popup("link_sent")
        await safe_delete(app, chat_id, sent[0])  # прошлая ссылка использована или истекла
    await popup()

    text = store.text("link_request" if item.mode == "request" else "link_one_time")
    html = fill(text.html, user=user, button=title, link=issued.link)
    if issued.expires_at:
        left = max(1, math.ceil((issued.expires_at - now()) / 60))
        html += "\n" + fill(store.text("link_ttl").html, time=minutes_text(left))
    note = store.text("link_request_note" if item.mode == "request" else "link_one_time_note").html
    if note.strip():
        html += "\n" + note
    kb = None  # ссылка прямо в тексте с карточкой чата, кнопок под ней нет
    msg = await send_link(app, user.id, chat_id, html, text.media_id, kb, issued.link)
    if msg is not None:
        app.remember_link_msg(key, msg.message_id, issued.link)
    await app.ads.show(chat_id, user.id, "reserve" if issued.chat_id in item.reserves else "link")


async def send_link(app: App, user_id: int, chat_id: int, html: str, media_id: int | None, kb,
                    link: str = "") -> Message | None:
    protect = bool(app.store.setting("protect_content", 0)) and app.perms(user_id) is None
    try:
        msg = None
        if app.media.get(media_id):
            msg = await app.media.send(app.bot, chat_id, media_id, html, kb, protect_content=protect)
        if msg is None:
            # карточка чата под ссылкой (название и аватарка), как в старом боте
            preview = LinkPreviewOptions(is_disabled=False, url=link) if link and app.store.setting(
                "link_preview", 1) else None
            msg = await app.bot.send_message(chat_id, html, reply_markup=kb, protect_content=protect,
                                             link_preview_options=preview)
        return msg
    except TelegramForbiddenError:
        await app.mark_blocked(user_id)
    except TelegramAPIError:
        pass
    return None


@router.message()
async def any_message(message: Message, app: App) -> None:
    """Случайные сообщения не засоряют чат."""
    if app.store.setting("clean_chat", 1):
        await safe_delete(app, message.chat.id, message.message_id)
