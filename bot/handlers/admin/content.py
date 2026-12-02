"""Админка владельца: оформление (вид меню), тексты экранов и системные кнопки. Админы проекта сюда не попадают."""
from html import escape

from aiogram.types import Message

from ... import premium
from .core import (
    Ctx, InputError, Rows, ViewResult, action, b, back_btn, label_info, label_rows, media_line, on_input, preview,
    rich_rows, update_target, view,
)

USER = {"имя": "имя", "полное_имя": "имя и фамилия", "юзернейм": "@юзернейм (если нет, то имя)",
        "упоминание": "имя со ссылкой на профиль", "id": "Telegram ID"}

# ключ -> (название, где показывается, доп. плейсхолдеры, можно ли картинку)
TEXTS: dict[str, tuple[str, str, dict[str, str], bool]] = {
    "start": ("Приветствие", "Главный экран после /start, над кнопками.", {}, True),
    "empty_menu": ("Меню пустое", "Добавляется к приветствию, пока нет ни одной кнопки.", {}, False),
    "link_one_time": ("Одноразовая ссылка", "Сообщение со ссылкой для одноразовых ссылок.",
                      {"кнопка": "название нажатой кнопки", "ссылка": "сама ссылка"}, True),
    "link_request": ("Ссылка по заявке", "Сообщение со ссылкой для ссылок по заявке.",
                     {"кнопка": "название нажатой кнопки", "ссылка": "сама ссылка"}, True),
    "link_one_time_note": ("Строка про одноразовость", "Добавляется под одноразовой ссылкой (пусто - не добавлять).",
                           {}, False),
    "link_request_note": ("Строка про заявку", "Добавляется под ссылкой по заявке (пусто - не добавлять).", {}, False),
    "reserve_gone": ("Резерв уже снесён", "Всплывает, если человек жмёт резерв из старого меню, а его уже нет.",
                     {}, False),
    "links_updated": ("Ссылки обновлены (всем)", "Уходит всем пользователям через минуту после смены чата у кнопки.",
                      {"кнопки": "названия кнопок, у которых сменились ссылки"}, False),
    "link_ttl": ("Строка про срок", "Добавляется к экрану ссылки, если у кнопки есть срок.",
                 {"время": "сколько осталось"}, False),
    "link_sent": ("Ссылка уже в чате", "Всплывает, если человек снова жмёт кнопку, а ссылка уже прислана.", {}, False),
    "unavailable": ("Раздел недоступен", "Кнопка выключена или её чат недоступен.", {}, False),
    "busy": ("Много желающих", "Telegram попросил подождать с созданием ссылок.", {}, False),
    "banned": ("Сообщение забаненному", "Всплывает у забаненного пользователя.", {}, False),
    "flood": ("Слишком быстро", "Всплывает, если человек жмёт слишком часто.", {}, False),
    "mirror_intro": ("Создать зеркало", "Экран по кнопке Создать зеркало: что это и как получить токен.", {}, False),
    "mirror_oneclick": ("В один клик", "Строка под описанием, если создание в один клик включено.", {}, False),
    "mirror_manual": ("Вручную по шагам", "Подсказка, как сделать бота в @BotFather.",
                      {"пример": "случайный username вида cruise_k7f3q_bot"}, False),
    "mirror_ask_token": ("Пришлите токен", "Просьба прислать токен.", {}, False),
    "mirror_created": ("Зеркало готово", "После создания зеркала.", {"бот": "username зеркала",
                                                                    "дней": "через сколько дней тишины удалится"}, False),
    "mirror_info": ("Моё зеркало", "Экран владельца зеркала.", {"бот": "username", "создано": "дата",
                                                               "людей": "сколько человек запускали",
                                                               "активность": "последнее нажатие"}, False),
    "mirror_token_changed": ("Токен сменён", "После смены токена.", {"бот": "username"}, False),
    "mirror_deleted": ("Зеркало удалено", "После удаления владельцем.", {}, False),
    "mirror_limit": ("Лимит зеркал", "Когда зеркал уже максимум.", {}, False),
    "mirror_disabled": ("Зеркала выключены", "Когда создание зеркал выключено.", {}, False),
    "mirror_warn": ("Предупреждение о тишине", "Владельцу за несколько дней до удаления неактивного зеркала.",
                    {"бот": "username", "дней": "сколько дней осталось"}, False),
    "mirror_removed_idle": ("Удалено за тишину", "Владельцу после удаления неактивного зеркала.",
                            {"бот": "username", "дней": "сколько дней тишины"}, False),
    "mirror_removed_token": ("Удалено: токен умер", "Владельцу, если токен зеркала перестал работать.",
                             {"бот": "username"}, False),
}
POPUPS = {"link_sent", "unavailable", "busy", "banned", "flood", "reserve_gone"}

# разделы: ключ -> (название, тексты)
GROUPS: dict[str, tuple[str, list[str]]] = {
    "home": ("🏠 Главный экран", ["start", "empty_menu"]),
    "link": ("🔗 Выдача ссылки", ["link_one_time", "link_request", "link_ttl", "link_one_time_note",
                                  "link_request_note", "links_updated"]),
    "mir": ("🪞 Зеркала", ["mirror_intro", "mirror_oneclick", "mirror_manual", "mirror_ask_token", "mirror_created", "mirror_info", "mirror_token_changed",
                          "mirror_deleted", "mirror_limit", "mirror_disabled", "mirror_warn", "mirror_removed_idle",
                          "mirror_removed_token"]),
    "pop": ("💬 Всплывающие сообщения", ["link_sent", "unavailable", "reserve_gone", "busy", "banned", "flood"]),
}

BUTTONS = {
    "back": ("Назад", "Возврат в главное меню."),
    "reserves_title": ("Заголовок резервов", "Строка-разделитель над резервами в меню (пустой текст - без неё)."),
    "reserve": ("Кнопки резервов", "Цвет и иконка всех кнопок резервов (подписи задаются у каждой кнопки)."),
    "mirror_create": ("Создать зеркало", "Внизу меню у тех, у кого ещё нет зеркала."),
    "mirror_my": ("Моё зеркало", "Внизу меню у владельцев зеркал."),
}

# вид меню: настройка -> (название, пояснение)
LOOK_TOGGLES = {
    "show_reserves": ("🛟 Блок резервов в меню", "резервы всех кнопок под основными, чтобы люди вступали заранее"),
    "mirror_button": ("🪞 Кнопка зеркала в меню", "внизу меню: Создать зеркало / Моё зеркало"),
    "link_preview": ("🖼 Карточка чата под ссылкой", "название и аватарка чата под ссылкой, как в старом боте"),
}


def group_of(key: str) -> str:
    return next((g for g, (_, keys) in GROUPS.items() if key in keys), "home")


@view("texts", "texts")
async def view_texts(ctx: Ctx) -> ViewResult:
    btns = [b(title, f"a:txg:{g}") for g, (title, _) in GROUPS.items()]
    rows: Rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    rows.append([b("🔘 Кнопки бота", "a:btns"), b("✨ Премиум-эмодзи", "x:prem")])
    rows.append(back_btn("a:cfg"))
    return ("🎨 <b>Тексты бота</b>\n\nВсё, что видят люди в главном боте и во всех зеркалах сразу. "
            "Видят только владельцы (/admin → ⚙️ Настройки).\nМожно писать с форматированием и премиум-эмодзи. "
            "Цвет, название и место каждой кнопки меню меняются прямо в её карточке (🔗 Кнопки и чаты)."), rows


@view("look", "texts")
async def view_look(ctx: Ctx) -> ViewResult:
    s = ctx.app.store.setting
    rows: Rows = [[b(f"{title}: {'да' if s(key, 1) else 'нет'}", f"x:looktog:{key}")]
                  for key, (title, _) in LOOK_TOGGLES.items()]
    per_row = int(s("reserves_per_row", 2))
    rows.append([b(("✅ " if per_row == n else "") + f"Резервов в ряду: {n}", f"x:lookrow:{n}") for n in (1, 2, 3)])
    rows.append(back_btn("a:cfg"))
    html = ("🎛 <b>Вид меню</b>\n\n" + "\n".join(f"{t}: {d}." for t, d in LOOK_TOGGLES.values())
            + "\n\nПорядок основных кнопок: 🔗 Кнопки и чаты → ↕️ Двигать кнопки. Резервы встают ниже сами.")
    return html, rows


@action("looktog", "texts")
async def act_look_toggle(ctx: Ctx, key: str):
    if key in LOOK_TOGGLES:
        await ctx.app.set_setting(key, 0 if ctx.app.store.setting(key, 1) else 1)
    return "a:look"


@action("lookrow", "texts")
async def act_look_row(ctx: Ctx, n: str):
    await ctx.app.set_setting("reserves_per_row", max(1, min(int(n), 3)))
    return "a:look"


@view("txg", "texts")
async def view_text_group(ctx: Ctx, group: str) -> ViewResult:
    title, keys = GROUPS.get(group, GROUPS["home"])
    rows: Rows = [[b(TEXTS[k][0], f"a:text:{k}")] for k in keys]
    rows.append(back_btn("a:texts"))
    hint = "Это всплывающие окна: короткий текст, без картинки." if group == "pop" else "Выбери текст."
    return f"{title}\n\n{hint}", rows


@view("text", "texts")
async def view_text(ctx: Ctx, key: str) -> ViewResult:
    if key == "start":
        return await view_start(ctx)
    if key not in TEXTS:
        return await view_texts(ctx)
    name, where, extra, rich = TEXTS[key]
    row = await ctx.app.db.fetchone("SELECT * FROM texts WHERE key = ?", (key,))
    placeholders = {**(USER if key not in POPUPS else {}), **extra}
    help_ = "\n".join(f"<code>{{{k}}}</code>  {v}" for k, v in placeholders.items())
    html = f"📝 <b>{escape(name)}</b>\n<i>{escape(where)}</i>\n\n<b>Сейчас:</b>\n<blockquote>{preview(row['html'] if row else '')}</blockquote>"
    if rich and row:
        html += f"\nКартинка: {media_line(ctx.app, row['media_id'])}"
    if help_:
        html += f"\n\n<b>Можно подставить:</b>\n{help_}"
    if key in POPUPS:
        html += "\n\nВсплывающее окно: только текст, до 190 символов."
    rows = rich_rows("text", key, row) if rich and row else [[b("📝 Изменить текст", f"x:htm:text:{key}")]]
    rows.append(back_btn(f"a:txg:{group_of(key)}"))
    return html, rows


@view("start", "texts")
async def view_start(ctx: Ctx) -> ViewResult:
    """Стартовое сообщение: медиа и текст меняются отдельно, предпросмотр и откат одним нажатием."""
    app = ctx.app
    row = await app.db.fetchone("SELECT * FROM texts WHERE key = 'start'")
    m = app.media.get(row["media_id"]) if row else None
    kinds = {"photo": "🖼 фото", "animation": "🎞 GIF", "video": "🎬 видео"}
    html = ("📝 <b>Стартовое сообщение</b>\n━━━━━━━━━━━━━━\n"
            f"Медиа: <b>{kinds.get(m.kind, m.kind) if m else 'нет'}</b>\n\n"
            f"<b>Текст:</b>\n<blockquote>{preview(row['html'] if row else '')}</blockquote>\n"
            "<i>Премиум-эмодзи, жирный и ссылки сохраняются как отправил. {имя} подставит имя человека.</i>")
    rows: Rows = [[b("📝 Текст", "x:htm:text:start"), b("🖼 Медиа", "x:med:text:start")]]
    line = [b("👁 Как у людей", "x:stprev")]
    if m:
        line.append(b("✖️ Убрать медиа", "x:nomed:text:start"))
    rows.append(line)
    if app.store.setting("prev_text:start", None):
        rows.append([b("↩️ Вернуть прошлое", "x:strev")])
    rows.append(back_btn("a:cfg"))
    return html, rows


@action("stprev", "texts")
async def act_start_preview(ctx: Ctx):
    """Присылает стартовое сообщение так, как его видят люди."""
    from ..user import home
    user = ctx.extra["call"].from_user
    html, media_id, kb = home(ctx.app, user)
    msg = None
    if ctx.app.media.get(media_id):
        msg = await ctx.app.media.send(ctx.app.bot, ctx.chat_id, media_id, html, kb)
    if msg is None:
        await ctx.app.bot.send_message(ctx.chat_id, html, reply_markup=kb)
    await ctx.toast("👇 Так видят люди")
    return None


@action("strev", "texts")
async def act_start_revert(ctx: Ctx):
    prev = ctx.app.store.setting("prev_text:start", None)
    if not prev:
        return "a:start"
    media_id = prev.get("media_id") if ctx.app.media.get(prev.get("media_id")) else None
    await update_target(ctx, "text", "start", html=prev.get("html") or "", media_id=media_id)
    await ctx.log("text.revert", "start")
    ctx.notice = "↩️ Вернул прошлое стартовое сообщение"
    return "a:start"


@view("btns", "texts")
async def view_buttons(ctx: Ctx) -> ViewResult:
    store = ctx.app.store
    rows: Rows = []
    for k, (name, _) in BUTTONS.items():
        btn = store.button(k)
        rows.append([b(f"{name}: {btn.label}", f"a:btn:{k}", btn.style, btn.icon)])
    rows.append(back_btn("a:texts"))
    return "🔘 <b>Кнопки бота</b>\nПоказаны так, как их видят юзеры. Можно поменять текст, иконку и цвет.", rows


@view("btn", "texts")
async def view_button(ctx: Ctx, key: str) -> ViewResult:
    if key not in BUTTONS:
        return await view_buttons(ctx)
    row = await ctx.app.db.fetchone("SELECT * FROM buttons WHERE key = ?", (key,))
    name, where = BUTTONS[key]
    html = (f"🔘 <b>{escape(name)}</b>\n<i>{escape(where)}</i>\n\n"
            f"Текст: {escape(row['label'])}\n{label_info(row)}")
    rows = label_rows("btn", key, row)
    rows.append(back_btn("a:btns"))
    return html, rows


@action("prem", "texts")
async def act_premium_check(ctx: Ctx):
    return await ctx.ask("prem", "✨ Пришли любое <b>премиум-эмодзи</b>. Бот проверит, показывает ли Telegram "
                                 "премиум-эмодзи от этого бота в тексте и на кнопках.", "a:texts")


@on_input("prem", "texts")
async def in_premium_check(ctx: Ctx, message: Message):
    ids = premium.custom_emoji_ids(message)
    if not ids:
        raise InputError("В сообщении нет премиум-эмодзи. Выбери эмодзи из премиум-набора.")
    result = await premium.check(ctx.app.bot, ctx.chat_id, ids[0], force=True)
    ctx.notice = premium.describe(result)
    return "a:texts"
