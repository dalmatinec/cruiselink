"""Зеркала глазами пользователя: создать, сменить токен, удалить. Работает в главном боте и во всех зеркалах.
Только через кнопку в меню: команд, кроме /start, у людей нет.

Callback-данные:
  mir        экран "Создать зеркало" или "Моё зеркало"
  mir:man    пошаговая подсказка: бот вручную в @BotFather
  mir:new    ввести токен нового зеркала
  (в один клик - кнопка-ссылка t.me/newbot/..., зеркало подключается в on_managed_bot)
  mir:tok    сменить токен своего зеркала
  mir:del    удалить (с подтверждением mir:del2)
"""
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import quote

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, CopyTextButton, InlineKeyboardButton, ManagedBotUpdated, Message, User

from ..app import App
from ..services.mirrors import MirrorError, find_token, suggest_username
from ..ui import button, current_of, fill, markup, safe_delete, show, sys_button

router = Router(name="mirror")
router.message.filter(F.chat.type == "private")


class MirrorInput(StatesGroup):
    new = State()
    token = State()


def _date(app: App, ts: int) -> str:
    tz = timezone(timedelta(hours=int(app.store.setting("tz_offset", 5))))
    return datetime.fromtimestamp(ts, tz).strftime("%d.%m.%Y %H:%M")


def oneclick_url(app: App) -> str | None:
    """Ссылка Telegram на создание бота, которым будет управлять главный (managed bots).
    Работает, если в @BotFather у главного бота включено управление ботами."""
    if not (app.hub.can_manage and app.store.setting("mirror_oneclick", 1) and app.main_username):
        return None
    site = app.store.setting("site", {}) or {}
    name = quote((site.get("title") if isinstance(site, dict) else None) or "Cruise Link")
    return f"https://t.me/newbot/{app.main_username}/{suggest_username(app.store.setting('mirror_prefix', 'cruise'))}" \
           f"?name={name}"


_checked = [0.0]


async def refresh_can_manage(app: App) -> None:
    """Включили Bot Management в @BotFather - подхватываем без перезапуска (проверка не чаще раза в минуту)."""
    import time
    if app.hub.can_manage or time.monotonic() - _checked[0] < 60:
        return
    _checked[0] = time.monotonic()
    try:
        app.hub.can_manage = bool(getattr(await app.main.get_me(), "can_manage_bots", False))
    except TelegramAPIError:
        pass


async def screen(app: App, user: User) -> tuple[str, object]:
    store = app.store
    m = app.mirrors.of_owner(user.id)
    if m is None:
        await refresh_can_manage(app)
    back = [sys_button(store, "back", cb="m")]
    if m is None:
        html = store.text("mirror_intro").html
        rows = []
        url = oneclick_url(app)
        if url:
            html += "\n\n" + store.text("mirror_oneclick").html
            rows.append([button("⚡ Создать в один клик", style="success", url=url)])
        rows.append([button("🛠 Вручную через BotFather", style=None if url else "success", cb="mir:man")])
        rows.append(back)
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


@router.callback_query(F.data == "mir:man")
async def cb_manual(call: CallbackQuery, state: FSMContext, app: App) -> None:
    """Пошаговая подсказка: как сделать бота в @BotFather самому."""
    await state.set_state(None)
    await call.answer()
    example = suggest_username(app.store.setting("mirror_prefix", "cruise"))
    html = fill(app.store.text("mirror_manual").html, user=call.from_user, **{"пример": example})
    kb = markup([[button("↗️ Открыть @BotFather", url="https://t.me/BotFather")],
                 [InlineKeyboardButton(text=f"📋 {example}", copy_text=CopyTextButton(text=example))],
                 [button("🔑 Ввести токен", style="success", cb="mir:new")],
                 [button("◀️ Назад", cb="mir")]])
    await show(app, call.from_user.id, call.message.chat.id, html, None, kb, current=current_of(call.message))


@router.managed_bot()
async def on_managed_bot(event: ManagedBotUpdated, app: App) -> None:
    """Человек создал бота по ссылке "в один клик" (или сменил ему токен): забираем токен и подключаем зеркало."""
    if app.bot.id != app.main.id:
        return
    owner, new = event.user, event.bot_user
    if app.is_banned(owner.id):
        return
    try:
        token = await app.main.get_managed_bot_token(user_id=new.id)
    except TelegramAPIError as e:
        await app.send_to_user(owner.id, f"⚠️ Не получилось забрать токен @{escape(new.username or '')}: {escape(str(e))}")
        return
    from ..store import now as _now
    if app.is_owner(owner.id) and app.bank is not None and app.bank.pending_spare.get(owner.id, 0) > _now():
        app.bank.pending_spare.pop(owner.id, None)  # владелец создавал запасного главного, а не зеркало
        report = await app.bank.add_tokens(token)
        await app.send_to_user(owner.id, "🏦 " + "\n".join(report))
        return
    existing = app.mirrors.of_owner(owner.id)
    try:
        if existing is not None and existing.id != new.id:
            await app.send_to_user(owner.id, f"У тебя уже есть зеркало @{escape(existing.username)}. Чтобы подключить "
                                             f"@{escape(new.username or '')}, сначала удали старое в 🪞 Моё зеркало.")
            return
        if existing is not None:
            m = await app.mirrors.change_token(owner.id, token, trusted=True)
            html = fill(app.store.text("mirror_token_changed").html, user=owner, bot=m.username)
        else:
            m = await app.mirrors.create(owner.id, token, trusted=True)
            html = fill(app.store.text("mirror_created").html, user=owner, bot=m.username,
                        **{"дней": int(app.store.setting("mirror_idle_days", 15))})
    except MirrorError as e:
        await app.send_to_user(owner.id, f"⚠️ {e}")
        return
    kb = markup([[button(f"↗️ Открыть @{m.username}", url=f"https://t.me/{m.username}")]])
    await app.send_to_user(owner.id, html, reply_markup=kb)


@router.callback_query(F.data == "mir")
async def cb_mirror(call: CallbackQuery, state: FSMContext, app: App) -> None:
    await state.set_state(None)
    await call.answer()
    html, kb = await screen(app, call.from_user)
    await show(app, call.from_user.id, call.message.chat.id, html, None, kb, current=current_of(call.message))
    await app.ads.show(call.message.chat.id, call.from_user.id, "mirror")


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
    html = app.store.text("mirror_deleted").html
    if m is not None and m.id == app.bot.id:
        # удаляют прямо из зеркала: пока токен жив, этот же бот говорит, что всё, и куда идти дальше
        main = app.main_username
        kb = markup([[button(f"↗️ Открыть @{main}", style="success", url=f"https://t.me/{main}")]])
        await show(app, call.from_user.id, call.message.chat.id,
                   f"{html}\n\nЭтот бот больше не отвечает. Все чаты и ссылки в основном боте @{escape(main)}",
                   None, kb, current=current_of(call.message))
        await app.mirrors.delete(m.id, "owner")
        return
    if m is not None:
        await app.mirrors.delete(m.id, "owner")
    kb = markup([[sys_button(app.store, "back", cb="m")]])
    await show(app, call.from_user.id, call.message.chat.id,
               f"{html}" + (f"\n\n@{escape(m.username)} больше не работает" if m else ""), None, kb,
               current=current_of(call.message))
