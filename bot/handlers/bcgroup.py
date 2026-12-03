"""Рассылка из рабочей группы: скинул пост в группу, ответил на него /rass и выбрал:
🚀 разослать в личку всем, кто запускал бота (главный и зеркала), или 🏠 показывать после /start.
Админка остаётся как есть, это ещё один способ.

Группа привязывается командой /rassgroup (пишет владелец или админ с правом рассылки). Главного бота лучше
сделать в группе админом, тогда он видит команды без @username. Генератор для этого не нужен.
Пост берётся как текст + медиа + кнопки и хранится у нас: зеркала не видят группу, а файл каждый бот
заливает себе сам один раз.
"""
import json
import logging
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from ..app import App
from ..media import MediaError
from ..richtext import CAPTION_LIMIT, html_to_plain, message_html
from ..services.broadcast import Content, audience_name, buttons_kb
from ..store import now
from ..ui import button, markup

log = logging.getLogger(__name__)
router = Router(name="bcgroup")
router.message.filter(F.chat.type.in_({"group", "supergroup"}))
router.callback_query.filter(F.data.startswith("bg:"))

pending: dict[int, dict] = {}  # id сообщения-подтверждения -> пост


def _allowed(app: App, user_id: int, chat_id: int | None = None) -> bool:
    """В привязанной группе: любой участник (по умолчанию) или только админы бота с правом рассылки."""
    if app.has_perm(user_id, "broadcast"):
        return True
    return (chat_id is not None and chat_id == app.store.setting("bc_group", 0)
            and bool(app.store.setting("bc_group_anyone", 1)))


def _post_buttons(message: Message) -> list[list]:
    kb = message.reply_markup
    return [[btn.text, btn.url, btn.icon_custom_emoji_id, btn.style]
            for row in (kb.inline_keyboard if kb else []) for btn in row if btn.url]


@router.message(Command("rassgroup"))
async def cmd_bind(message: Message, app: App) -> None:
    if message.from_user is None or not _allowed(app, message.from_user.id):
        return
    old = app.store.setting("bc_group", 0)
    await app.set_setting("bc_group", message.chat.id)
    await app.set_setting("bc_group_title", message.chat.title or "")
    if old and old != message.chat.id:  # прошлая группа больше не работает, бот из неё выходит
        try:
            await app.bot.send_message(old, "🔗 Рассылки перенесли в другую группу, здесь /rass больше не работает")
            await app.bot.leave_chat(old)
        except TelegramAPIError:
            pass
    await message.reply("✅ Группа привязана для рассылок\n\nСкинь сюда пост и ответь на него /rass. "
                        "Он уйдёт в личку всем, кто запускал бота и зеркала")


@router.message(Command("rass", "premrass"))
async def cmd_rass(message: Message, app: App) -> None:
    if message.chat.id != app.store.setting("bc_group", 0):
        return
    if message.from_user is None or not _allowed(app, message.from_user.id, message.chat.id):
        return
    src = message.reply_to_message
    if src is None:
        await message.reply("Ответь командой /rass на пост, который надо разослать")
        return
    if src.media_group_id:
        await message.reply("Альбомы не поддерживаются, нужен один пост")
        return
    html, plain = message_html(src)
    media_id = None
    if src.photo or src.animation or src.video or src.document:
        try:
            max_mb = float(app.store.setting("max_media_mb", 10))
            media_id = await app.media.save_from_message(app.bot, src, int(max_mb * 1048576))
        except MediaError as e:
            await message.reply(f"⚠️ {escape(str(e))}")
            return
    if not plain and media_id is None:
        await message.reply("В посте нет ни текста, ни медиа")
        return
    if media_id and len(plain) > CAPTION_LIMIT:
        await message.reply(f"С медиа текст не длиннее {CAPTION_LIMIT} символов")
        return
    post = {"html": html, "media_id": media_id, "buttons": _post_buttons(src), "aud": "all",
            "by": message.from_user.id}
    msg = await message.reply(await _confirm_text(app, post), reply_markup=_confirm_kb(post))
    pending[msg.message_id] = post
    if len(pending) > 50:  # старые подтверждения не копим
        for k in list(pending)[:-50]:
            pending.pop(k, None)


async def _confirm_text(app: App, post: dict) -> str:
    n = len(await app.broadcaster.audience(post["aud"]))
    post["count"] = n
    return (f"📣 <b>Что сделать с постом?</b>\n"
            f"🚀 Разослать: <b>{escape(audience_name(app, post['aud']).lower())}</b> · <b>{n}</b> чел.\n"
            "🏠 После /start: покажется каждому, кто нажмёт /start")


def _confirm_kb(post: dict):
    other = "active7" if post["aud"] == "all" else "all"
    return markup([[button(f"🚀 Разослать · {post.get('count', '')}".rstrip(" ·"), style="success", cb="bg:go")],
                   [button("🏠 Показывать после /start", style="primary", cb="bg:start")],
                   [button("👥 Только активные" if other == "active7" else "👥 Всем", cb=f"bg:aud:{other}"),
                    button("✖️ Отмена", cb="bg:no")]])


@router.callback_query()
async def cb_group(call: CallbackQuery, app: App) -> None:
    if not isinstance(call.message, Message) or not _allowed(app, call.from_user.id, call.message.chat.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    parts = (call.data or "").split(":")
    if parts[1] == "stop" and len(parts) == 3 and parts[2].isdigit():  # убрать пост после /start
        if int(parts[2]) in app.store.ads:
            await app.ads.finish(int(parts[2]), "убрали из группы")
        await call.message.edit_text("⏸ Пост больше не показывается после /start")
        await call.answer()
        return
    post = pending.get(call.message.message_id)
    if post is None:
        await call.answer("Устарело, ответь на пост /rass ещё раз", show_alert=True)
        return
    try:
        if parts[1] == "no":
            pending.pop(call.message.message_id, None)
            await call.message.edit_text("✖️ Рассылка отменена")
        elif parts[1] == "aud" and len(parts) == 3:
            post["aud"] = parts[2]
            await call.message.edit_text(await _confirm_text(app, post), reply_markup=_confirm_kb(post))
        elif parts[1] == "go":
            br = app.broadcaster
            if br.running:
                await call.answer("Сейчас уже идёт рассылка, подожди её конца", show_alert=True)
                return
            pending.pop(call.message.message_id, None)
            targets = await br.audience(post["aud"])
            br.start(call.from_user.id, Content(post["html"], post["media_id"], buttons_kb(post["buttons"])),
                     targets, title="Рассылка из группы")
            await call.message.edit_text(f"🚀 Рассылка пошла: {len(targets)} человек. Отчёт пришлю в личку")
        elif parts[1] == "start":
            pending.pop(call.message.message_id, None)
            title = (html_to_plain(post["html"]).strip().splitlines() or ["Пост из группы"])[0][:40] or "Пост из группы"
            ad_id = await app.db.execute(
                "INSERT INTO ads(title, html, media_id, buttons, placements, status, started_at, created_at) "
                "VALUES (?, ?, ?, ?, 'start', 'active', ?, ?)",
                (title, post["html"], post["media_id"], json.dumps(post["buttons"], ensure_ascii=False), now(), now()))
            await app.reload()
            await call.message.edit_text(
                f"🏠 Теперь показывается после /start\n<i>Настроить частоту и срок: /admin → 📢 Реклама → {escape(title)}</i>",
                reply_markup=markup([[button("⏸ Убрать", style="danger", cb=f"bg:stop:{ad_id}")]]))
    except TelegramAPIError as e:
        log.warning("Рассылка из группы: %s", e)
    await call.answer()
