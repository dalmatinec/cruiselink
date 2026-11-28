"""Зеркала глазами пользователя: создать, сменить токен, удалить. Работает в главном боте и во всех зеркалах.

Callback-данные:
  mir        экран "Создать зеркало" или "Моё зеркало"
  mir:new    ввести токен нового зеркала
  mir:tok    сменить токен своего зеркала
  mir:del    удалить (с подтверждением mir:del2)
"""
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, User

from ..app import App
from ..services.mirrors import MirrorError, find_token
from ..ui import button, current_of, fill, markup, safe_delete, show, sys_button

router = Router(name="mirror")
router.message.filter(F.chat.type == "private")


class MirrorInput(StatesGroup):
    new = State()
    token = State()


def _date(app: App, ts: int) -> str:
    tz = timezone(timedelta(hours=int(app.store.setting("tz_offset", 5))))
    return datetime.fromtimestamp(ts, tz).strftime("%d.%m.%Y %H:%M")


async def screen(app: App, user: User) -> tuple[str, object]:
    store = app.store
    m = app.mirrors.of_owner(user.id)
    back = [sys_button(store, "back", cb="m")]
    if m is None:
        rows = [[button("🔑 Ввести токен", style="success", cb="mir:new")], back]
        html = store.text("mirror_intro").html
        if app.mirrors.count() >= app.mirrors.limit:
            html += "\n\n" + store.text("mirror_limit").html
        return html, markup(rows)
    html = fill(store.text("mirror_info").html, user=user, bot=m.username, **{
        "создано": _date(app, m.created_at), "людей": await app.mirrors.users_of(m.id),
        "активность": _date(app, m.last_activity)})
    rows = [[button(f"↗️ Открыть @{m.username}", url=f"https://t.me/{m.username}")],
            [button("🔄 Сменить токен", cb="mir:tok"), button("🗑 Удалить", style="danger", cb="mir:del")],
            back]
    return html, markup(rows)


@router.message(Command("mirror"))
async def cmd_mirror(message: Message, state: FSMContext, app: App) -> None:
    await state.set_state(None)
    await safe_delete(app, message.chat.id, message.message_id)
    html, kb = await screen(app, message.from_user)
    await show(app, message.from_user.id, message.chat.id, html, None, kb)


@router.callback_query(F.data == "mir")
async def cb_mirror(call: CallbackQuery, state: FSMContext, app: App) -> None:
    await state.set_state(None)
    await call.answer()
    html, kb = await screen(app, call.from_user)
    await show(app, call.from_user.id, call.message.chat.id, html, None, kb, current=current_of(call.message))


@router.callback_query(F.data.in_({"mir:new", "mir:tok"}))
async def cb_ask_token(call: CallbackQuery, state: FSMContext, app: App) -> None:
    new = call.data == "mir:new"
    if new and app.mirrors.of_owner(call.from_user.id) is not None:
        return await cb_mirror(call, state, app)
    if not new and app.mirrors.of_owner(call.from_user.id) is None:
        return await cb_mirror(call, state, app)
    if new and app.mirrors.count() >= app.mirrors.limit and not app.is_owner(call.from_user.id):
        await call.answer(app.store.text("mirror_limit").html[:190], show_alert=True)
        return
    await call.answer()
    await state.set_state(MirrorInput.new if new else MirrorInput.token)
    kb = markup([[button("✖️ Отмена", cb="mir")]])
    await show(app, call.from_user.id, call.message.chat.id, app.store.text("mirror_ask_token").html, None, kb,
               current=current_of(call.message))


@router.message(MirrorInput.new, ~F.text.startswith("/"))
@router.message(MirrorInput.token, ~F.text.startswith("/"))
async def on_token(message: Message, state: FSMContext, app: App) -> None:
    await safe_delete(app, message.chat.id, message.message_id)  # токен не должен висеть в чате
    user = message.from_user
    is_new = await state.get_state() == MirrorInput.new.state
    token = find_token(message.text or "")
    kb_retry = markup([[button("✖️ Отмена", cb="mir")]])
    if token is None:
        html = "⚠️ Это не похоже на токен. Скопируйте его из @BotFather целиком.\n\n" + app.store.text(
            "mirror_ask_token").html
        await show(app, user.id, message.chat.id, html, None, kb_retry)
        return
    try:
        if is_new:
            m = await app.mirrors.create(user.id, token)
            html = fill(app.store.text("mirror_created").html, user=user, bot=m.username,
                        **{"дней": int(app.store.setting("mirror_idle_days", 15))})
        else:
            m = await app.mirrors.change_token(user.id, token)
            html = fill(app.store.text("mirror_token_changed").html, user=user, bot=m.username)
    except MirrorError as e:
        await show(app, user.id, message.chat.id, f"⚠️ {e}", None, kb_retry)
        return
    await state.set_state(None)
    kb = markup([[button(f"↗️ Открыть @{m.username}", url=f"https://t.me/{m.username}")],
                 [sys_button(app.store, "back", cb="m")]])
    await show(app, user.id, message.chat.id, html, None, kb)


@router.callback_query(F.data == "mir:del")
async def cb_delete(call: CallbackQuery, app: App) -> None:
    m = app.mirrors.of_owner(call.from_user.id)
    if m is None:
        await call.answer()
        return
    await call.answer()
    kb = markup([[button("🗑 Да, удалить", style="danger", cb="mir:del2"), button("✖️ Отмена", cb="mir")]])
    await show(app, call.from_user.id, call.message.chat.id,
               f"🗑 Удалить зеркало @{escape(m.username)}?\nЕго пользователи перестанут получать ссылки через него.",
               None, kb, current=current_of(call.message))


@router.callback_query(F.data == "mir:del2")
async def cb_delete_confirm(call: CallbackQuery, app: App) -> None:
    m = app.mirrors.of_owner(call.from_user.id)
    await call.answer()
    if m is not None:
        await app.mirrors.delete(m.id, "owner")
    if m is not None and m.id == app.bot.id:
        return  # удалили зеркало, в котором сейчас идёт разговор: этот бот больше не отвечает
    kb = markup([[sys_button(app.store, "back", cb="m")]])
    await show(app, call.from_user.id, call.message.chat.id, app.store.text("mirror_deleted").html, None, kb,
               current=current_of(call.message))
