"""Админка: кнопки меню (личные ссылки в чаты и обычные ссылки) и их цепочки чатов: основной + резервы."""
from html import escape

from aiogram.types import Message

from ...layout import grid_of, move, rows_of
from ...richtext import normalize_url, parse_contacts, parse_label
from ...services.updates import safe_edit
from ...store import Item, now
from ...ui import button, markup, minutes_text
from .core import (
    Ctx, InputError, Rows, ViewResult, action, allowed, b, back_btn, fmt_date, label_info, on_input, premium_notice,
    style_name, view,
)

MODES = {"one_time": "🔂 Одноразовая", "request": "📨 По заявке"}
MODE_SHORT = {"one_time": "Одноразовая", "request": "По заявке"}
MODE_HELP = {
    "one_time": "ссылка на 1 вход, сгорает после использования",
    "request": "человек подаёт заявку, принимают админы канала",
}
TTL_PRESETS = [0, 15, 60, 360, 1440, 10080]


def status_icon(ctx: Ctx, item: Item) -> str:
    if not item.is_active:
        return "⏸"
    if item.kind == "url":
        return ""
    if item.chat_id is None:
        return "🔌"
    return "" if ctx.app.store.item_ready(item) else "⚠️"


def chat_title(ctx: Ctx, chat_id: int | None) -> str:
    chat = ctx.app.store.chats.get(chat_id or 0)
    if chat is None:
        return "не привязан" if chat_id is None else f"чат {chat_id}"
    return f"{escape(chat.title)} ({chat.kind_name})"


def plain_title(ctx: Ctx, chat_id: int) -> str:
    chat = ctx.app.store.chats.get(chat_id)
    return chat.title if chat else str(chat_id)


def item_or_none(ctx: Ctx, item_id: str) -> Item | None:
    return ctx.app.store.items.get(int(item_id)) if item_id.isdigit() else None


# ---------- меню как у юзеров ----------
def title_html(item: Item) -> str:
    icon = f'<tg-emoji emoji-id="{item.icon}">⭐️</tg-emoji> ' if item.icon else ""
    return f"{icon}<b>{escape(item.label)}</b>"


def _grid_rows(ctx: Ctx, cb, selected: int | None = None, marks: bool = True) -> Rows:
    """Основные кнопки ровно так, как они стоят в меню у юзеров (ряды, иконки, цвета)."""
    store = ctx.app.store
    rows: Rows = []
    for row in grid_of(store.items.values()):
        line = []
        for item_id in row:
            i = store.items[item_id]
            icon = status_icon(ctx, i) if marks else ""
            mark = "👉 " if item_id == selected else (f"{icon} " if icon else "")
            line.append(b(mark + i.label, cb(i), i.style, i.icon))
        rows.append(line)
    return rows


def menu_grid(ctx: Ctx) -> Rows:
    """Меню целиком, как его видят люди: основные кнопки, разделитель, резервы. Нажал - и сразу к делу:
    основная кнопка открывает свою цепочку чатов, резерв - свой чат в цепочке."""
    store = ctx.app.store
    rows = _grid_rows(ctx, lambda i: f"a:item:{i.id}")
    reserve = store.button("reserve")
    btns = [b(("" if store.chat_ready(c) else "⚠️ ") + i.reserve_name(n), f"a:chc:{i.id}:{c}",
              reserve.style or i.style, reserve.icon)
            for i in store.items.values() if i.kind == "invite" and i.is_active and i.show_reserves
            for n, c in enumerate(i.reserves, 1)]
    if btns and store.setting("show_reserves", 1):
        title = store.button("reserves_title")
        rows.append([b(title.label or "резервы", "noop", title.style, title.icon)])
        per = max(1, int(store.setting("reserves_per_row", 2)))
        rows += [btns[i:i + per] for i in range(0, len(btns), per)]
    return rows


def _num(n: int) -> str:
    return f"{n:,}".replace(",", " ")


@view("home")
async def view_home(ctx: Ctx) -> ViewResult:
    app = ctx.app
    store = app.store
    owner = app.is_owner(ctx.user_id)
    rows: Rows = []
    broken = [i for i in store.items.values() if i.kind == "invite" and i.is_active and not store.item_ready(i)]
    if allowed(app, ctx.user_id, "links"):
        rows.append([b(f"🔗 Кнопки и чаты{f'  ⚠️ {len(broken)}' if broken else ''}", "a:items", "primary")])
    sections = [
        ("ads", "📢 Реклама", "a:ads"),
        ("broadcast", "📣 Рассылка", "a:bc"),
        ("stats", "📊 Статистика", "a:stats"),
        ("users", "👥 Люди", "a:users"),
        ("mirrors", f"🪞 Зеркала · {len(store.mirrors)}", "a:mirrors:0"),
        ("settings", "⚙️ Настройки", "a:cfg"),
    ]
    btns = [b(t, cb) for p, t, cb in sections if allowed(app, ctx.user_id, p)]
    if owner and app.config.use_webhook:
        btns.append(b("🌐 Сайт", "x:weblogin"))
    rows += [btns[i:i + 2] for i in range(0, len(btns), 2)]
    rows.append([b("✖️ Закрыть", "x:close")])
    t = now()
    joins = await app.db.fetchval("SELECT COUNT(*) FROM joins WHERE ts > ?", (t - 86400,))
    issued = await app.db.fetchval("SELECT COUNT(*) FROM invite_links WHERE assigned_at > ?", (t - 86400,))
    html = (("👑 <b>Панель владельца</b>" if owner else "🛠 <b>Админ-панель</b>") + "\n"
            "━━━━━━━━━━━━━━\n"
            f"👥 Людей: <b>{_num(len(app.known_users))}</b>\n"
            f"🔗 Ссылок за сутки: <b>{_num(issued)}</b> · вступили <b>{_num(joins)}</b>\n"
            f"🪞 Зеркал: <b>{len(store.mirrors)}</b> из {store.setting('mirror_limit', 500)}\n"
            f"🔘 Кнопок в меню: <b>{len(store.menu)}</b>")
    if broken:
        html += "\n\n⚠️ Не работают: " + ", ".join(escape(i.label) for i in broken[:5])
    waiting = app.links.waiting()
    if waiting:
        html += f"\n⏳ Ждут генератора: {len(waiting)} чат(ов)"
    return html, rows


@view("items", "links")
async def view_items(ctx: Ctx) -> ViewResult:
    """Все кнопки сразу, как в меню у людей. Основная - её цепочка чатов, резерв - сразу его чат."""
    rows = menu_grid(ctx)
    rows.append([b("➕ Новая кнопка", "x:inew", "success"), b("🌐 Кнопка-ссылка", "x:iunew")])
    rows.append([b("◀️ Назад", "a:home")])
    html = ("🔗 <b>Кнопки и чаты</b>\n━━━━━━━━━━━━━━\n"
            "Меню как у людей 👇\nКнопка: её чаты · резерв: сделать основным\n"
            "<i>⚠️ чат недоступен · 🔌 нет чатов · ⏸ выключена</i>")
    waiting = ctx.app.links.waiting()
    if waiting:
        html += f"\n\n⏳ Ждут генератора: {len(waiting)} чат(ов) - добавь его туда админом"
    return html, rows


@action("weblogin", "settings")
async def act_web_login(ctx: Ctx):
    """Одноразовая ссылка входа в веб-админку сайта (10 минут). Только владельцу."""
    app = ctx.app
    if not app.is_owner(ctx.user_id) or app.site is None or not app.config.use_webhook:
        await ctx.toast("Сайт работает, когда подключён домен.", alert=True)
        return None
    link = app.site.login_link(ctx.user_id)
    await app.main.send_message(
        ctx.chat_id, f"🌐 <b>Сайт</b>: {escape(app.config.webhook_base)}\n\nВход в веб-админку - кнопка ниже. "
                     "Ссылка одноразовая и живёт 10 минут, никому её не пересылай.",
        reply_markup=markup([[button("🔐 Войти в веб-админку", url=link)],
                             [button("↗️ Открыть сайт", url=app.config.webhook_base)]]))
    await ctx.toast("👇 Ссылка для входа ниже")
    return None


# ---------- расположение (оформление, только владелец) ----------
ARROWS = [("⬅️", "left"), ("⬆️", "up"), ("⬇️", "down"), ("➡️", "right")]


@view("lay", "texts")
async def view_layout(ctx: Ctx, item_id: str = "") -> ViewResult:
    store = ctx.app.store
    sel = int(item_id) if item_id.isdigit() and int(item_id) in store.items else None
    rows = _grid_rows(ctx, lambda i: f"a:lay:{i.id}", sel, marks=False)
    if sel is not None:
        rows.append([b(arrow, f"x:laymv:{sel}:{d}", "primary") for arrow, d in ARROWS])
    rows.append([b("✅ Готово", "a:dsg", "success")])
    if sel is None:
        html = ("↕️ <b>Двигать кнопки</b>\n\n"
                "Это меню так, как его видят юзеры. <b>Нажми на кнопку</b>, которую хочешь передвинуть.")
    else:
        html = (f"↕️ Двигаем 👉 <b>{escape(store.items[sel].label)}</b>\n\n"
                "⬅️ ➡️ поменяться местами с соседом в ряду\n"
                "⬆️ уйти в свой ряд выше, нажать ещё раз: встать в ряд выше\n"
                "⬇️ так же вниз\n\n"
                "Каждое нажатие сразу меняет меню у юзеров. Резервы всегда стоят ниже основных кнопок.")
    return html, rows


@action("laymv", "texts")
async def act_layout_move(ctx: Ctx, item_id: str, direction: str):
    store = ctx.app.store
    grid = move(grid_of(store.items.values()), int(item_id), direction)
    await ctx.app.db.executemany("UPDATE items SET row = ?, position = ? WHERE id = ?", rows_of(grid))
    await ctx.reload()
    return f"a:lay:{item_id}"


# ---------- карточка кнопки = её цепочка чатов ----------
def _chat_icon(ctx: Ctx, chat_id: int) -> str:
    store = ctx.app.store
    chat = store.chats.get(chat_id)
    if not store.chat_ready(chat_id):
        return "⏳" if chat is not None and chat.via != ctx.app.gen.id and chat.is_present else "⚠️"
    return "📢" if chat and chat.type == "channel" else "👥"


@view("item", "links")
async def view_item(ctx: Ctx, item_id: str) -> ViewResult:
    item = item_or_none(ctx, item_id)
    if item is None:
        return await view_home(ctx)
    app, db, t, k = ctx.app, ctx.app.db, now(), item.id
    if item.kind == "url":
        html = (f"🌐 {title_html(item)}\n{'✅ включена' if item.is_active else '⏸ выключена'}\n\n"
                f"Ссылка: {escape(item.url or 'нет')}")
        rows: Rows = [[b("🌐 Изменить ссылку", f"x:iurl:{k}"), b("✏️ Название", f"x:lbl:item:{k}")],
                      [b("⏸ Выключить" if item.is_active else "▶️ Включить", f"x:ion:{k}"),
                       b("❌ Удалить", f"a:idel:{k}", "danger")]]
        rows.append(back_btn("a:items"))
        return html, rows

    issued = await db.fetchval("SELECT COUNT(*) FROM invite_links WHERE item_id = ? AND assigned_at > ?", (k, t - 86400))
    joined = await db.fetchval("SELECT COUNT(*) FROM joins WHERE item_id = ? AND ts > ?", (k, t - 86400))
    if not item.is_active:
        status = "⏸ выключена, люди её не видят"
    elif item.chat_id is None:
        status = "🔌 в цепочке нет чатов - нажми ➕ Добавить чат"
    elif not app.store.item_ready(item):
        status = "⚠️ основной чат сейчас недоступен"
    else:
        status = "✅ работает"
    lines = []
    for pos, c in enumerate(item.chain):
        name = "⭐️ основной" if pos == 0 else f"в меню «{escape(item.reserve_name(pos))}»"
        lines.append(f"{pos + 1}. {_chat_icon(ctx, c)} <b>{escape(plain_title(ctx, c))}</b> · {name}")
    html = (f"🔗 {title_html(item)}\n{status}\n"
            f"{MODES[item.mode]} · срок {minutes_text(item.ttl_minutes)} · сутки: выдано {issued}, вступили {joined}\n\n"
            "<b>Цепочка чатов</b>\n" + ("\n".join(lines) or "пусто") +
            "\n\nСсылки ведут в ⭐️ основной. Снесли его - основным сразу станет следующий.\n"
            "⭐️ основным - сделать резерв основным. Нажми на чат - подвинуть или убрать.\n"
            "➕ Добавить группу/канал - выбери чат в Telegram, и он сам встанет в конец этой цепочки.")
    rows = []
    for pos, c in enumerate(item.chain):
        line = [b(f"{'⭐️' if pos == 0 else pos} {plain_title(ctx, c)}", f"a:chc:{k}:{c}")]
        if pos > 0:
            line.append(b("⭐️ основным", f"x:promote:{k}:{c}:c"))
        rows.append(line)
    # пока открыта карточка, новый чат с генератором встанет именно в эту цепочку - без выбора из списка
    app.start_bind(ctx.user_id, "item", k)
    base = f"https://t.me/{app.gen_username}"
    rows.append([button("➕ Добавить группу", url=f"{base}?startgroup=bind&admin=invite_users+anonymous"),
                 button("➕ Добавить канал", url=f"{base}?startchannel&admin=invite_users")])
    rows.append([b(f"🔁 {MODE_SHORT[item.mode]}", f"x:imode:{k}"),
                 b(f"⏱ Срок: {minutes_text(item.ttl_minutes)}", f"a:ittl:{k}")])
    extra = [b("⚙️ Ещё", f"a:imore:{k}")]
    if item.archived:
        extra.insert(0, b(f"🗄 Архив ({len(item.archived)})", f"a:charch:{k}"))
    rows.append(extra)
    rows.append(back_btn("a:items"))
    return html, rows


@view("chain", "links")
async def view_chain(ctx: Ctx, item_id: str) -> ViewResult:
    return await view_item(ctx, item_id)


@view("imore", "links")
async def view_item_more(ctx: Ctx, item_id: str) -> ViewResult:
    item = item_or_none(ctx, item_id)
    if item is None:
        return await view_home(ctx)
    k = item.id
    rows: Rows = [[b("✏️ Название", f"x:lbl:item:{k}"),
                   b("⏸ Выключить" if item.is_active else "▶️ Включить", f"x:ion:{k}:m")]]
    if item.kind == "invite":
        rows.append([b(f"🧩 Автопривязка: {item.match_key or 'нет'}", f"x:imk:{k}")])
        rows.append([b("📋 Чат, где генератор уже админ", f"a:pick:{k}")])
        rows.append([b("🗑 Отозвать ссылки", f"a:irev:{k}"), b("❌ Удалить кнопку", f"a:idel:{k}", "danger")])
    else:
        rows.append([b("❌ Удалить кнопку", f"a:idel:{k}", "danger")])
    rows.append(back_btn(f"a:item:{k}"))
    html = (f"⚙️ <b>Ещё: {escape(item.label)}</b>\n\n"
            "⏸ <b>Выключить</b>: кнопка пропадёт из меню, настройки сохранятся."
            + ("\n\n🧩 <b>Автопривязка</b>: слово из названия чатов этой цепочки (например <code>cruise</code>). "
               "Добавил генератор админом в чат с таким словом в названии - чат сам встал в конец цепочки.\n\n"
               "🗑 <b>Отозвать ссылки</b>: выданные, но не использованные ссылки перестанут работать.\n\n"
               f"📎 Ссылка для постов: <code>https://t.me/{ctx.app.main_username}?start=i{k}</code>"
               if item.kind == "invite" else ""))
    return html, rows


# ---------- вид кнопки (оформление, только владелец) ----------
@view("dsg", "texts")
async def view_design_list(ctx: Ctx) -> ViewResult:
    rows = _grid_rows(ctx, lambda i: f"a:idsg:{i.id}", marks=False)
    rows.append([b("↕️ Двигать кнопки", "a:lay")])
    rows.append(back_btn("a:texts"))
    return ("🧩 <b>Вид кнопок меню</b>\n\nНажми кнопку: название, премиум-иконка, цвет, подпись её резервов. "
            "Админы проекта этого не видят - у них только чаты и ссылки."), rows


@view("idsg", "texts")
async def view_item_design(ctx: Ctx, item_id: str) -> ViewResult:
    item = item_or_none(ctx, item_id)
    if item is None:
        return await view_design_list(ctx)
    k = item.id
    row = await _row(ctx, k)
    html = f"🎨 <b>Вид кнопки</b> {title_html(item)}\n\n{label_info(row)}"
    rows: Rows = [[b("✏️ Название и иконка", f"x:lbl:item:{k}"),
                   b(f"🎨 {style_name(item.style).capitalize()}", f"a:col:item:{k}", item.style)]]
    if item.icon:
        rows.append([b("✖️ Убрать иконку", f"x:inoico:{k}")])
    if item.kind == "invite":
        html += (f"\nПодпись резервов: <code>{escape(item.reserve_label or item.label + ' резерв {n}')}</code>"
                 f"\nРезервы в меню: {'показываются' if item.show_reserves else 'скрыты'}")
        rows.append([b("🏷 Подпись резервов", f"x:irl:{k}"),
                     b(f"🛟 Резервы в меню: {'да' if item.show_reserves else 'нет'}", f"x:ishr:{k}")])
    rows.append([b("↕️ Двигать в меню", f"a:lay:{k}")])
    rows.append([b("◀️ Все кнопки", "a:dsg")])
    return html, rows


@action("inoico", "texts")
async def act_item_no_icon(ctx: Ctx, item_id: str):
    await ctx.app.db.execute("UPDATE items SET icon = NULL WHERE id = ?", (int(item_id),))
    await ctx.reload()
    return f"a:idsg:{item_id}"


async def _row(ctx: Ctx, item_id: int):
    return await ctx.app.db.fetchone("SELECT * FROM items WHERE id = ?", (item_id,))


# ---------- создание ----------
@action("inew", "links")
async def act_item_new(ctx: Ctx):
    return await ctx.ask("inew", "✏️ Название новой кнопки:", "a:home")


@on_input("inew", "links")
async def in_item_new(ctx: Ctx, message: Message):
    if not message.text:
        raise InputError("Нужен текст.")
    label, icon = parse_label(message)
    if not label:
        raise InputError("Пустое название.")
    if not ctx.app.is_owner(ctx.user_id):
        icon = None  # иконки - в оформлении у владельца
    item_id = await _create(ctx, "invite", label, icon)
    await ctx.log("item.create", label)
    ctx.notice = (await premium_notice(ctx, message)).strip()
    ctx.app.start_bind(ctx.user_id, "item", item_id)
    return f"a:bind:{item_id}"


@action("iunew", "links")
async def act_url_new(ctx: Ctx):
    return await ctx.ask("iunew", "🌐 Пришлите кнопку одной строкой:\n<code>Текст кнопки | https://ссылка</code>\n"
                                  "Можно @username или t.me/... Премиум-эмодзи станет иконкой.", "a:items")


@on_input("iunew", "links")
async def in_url_new(ctx: Ctx, message: Message):
    buttons, errors = parse_contacts(message)
    if errors or len(buttons) != 1:
        raise InputError(errors[0] if errors else "Нужна одна строка Текст | ссылка.")
    label, url, icon = buttons[0]
    item_id = await _create(ctx, "url", label, icon if ctx.app.is_owner(ctx.user_id) else None, url)
    await ctx.log("item.create", label)
    ctx.notice = "✅ Кнопка добавлена в меню"
    return f"a:item:{item_id}"


async def _create(ctx: Ctx, kind: str, label: str, icon: str | None, url: str | None = None) -> int:
    row = await ctx.app.db.fetchval("SELECT COALESCE(MAX(row), -1) + 1 FROM items")
    item_id = await ctx.app.db.execute(
        "INSERT INTO items(kind, label, icon, url, row, position, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
        (kind, label, icon, url, row, now()))
    await ctx.reload()
    return item_id


@action("iurl", "links")
async def act_item_url(ctx: Ctx, item_id: str):
    return await ctx.ask("iurl", "🌐 Пришлите новую ссылку (https://..., t.me/... или @username):", f"a:item:{item_id}",
                         item_id)


@on_input("iurl", "links")
async def in_item_url(ctx: Ctx, message: Message, item_id: str):
    url = normalize_url(message.text or "")
    if url is None:
        raise InputError("Это не похоже на ссылку.")
    await ctx.app.db.execute("UPDATE items SET url = ? WHERE id = ?", (url, int(item_id)))
    await ctx.reload()
    ctx.notice = "✅ Ссылка сохранена"
    return f"a:item:{item_id}"


# ---------- настройки кнопки ----------
async def _set(ctx: Ctx, item_id: str, back: str = "", **fields) -> str:
    cols = ", ".join(f"{c} = ?" for c in fields)
    await ctx.app.db.execute(f"UPDATE items SET {cols} WHERE id = ?", (*fields.values(), int(item_id)))
    await ctx.reload()
    ctx.app.links.wake.set()
    return f"a:imore:{item_id}" if back == "m" else f"a:item:{item_id}"


@action("imode", "links")
async def act_item_mode(ctx: Ctx, item_id: str):
    item = item_or_none(ctx, item_id)
    if item is None:
        return "a:items"
    new = "request" if item.mode == "one_time" else "one_time"
    await ctx.app.links.revoke("item_id = ? AND user_id IS NOT NULL", (item.id,))
    ctx.notice = f"✅ Режим: {MODES[new]}. Старые ссылки отозваны, запас пересоздаётся."
    await ctx.log("item.mode", f"{item.id}: {new}")
    return await _set(ctx, item_id, mode=new)


@view("ittl", "links")
async def view_item_ttl(ctx: Ctx, item_id: str) -> ViewResult:
    item = item_or_none(ctx, item_id)
    if item is None:
        return await view_items(ctx)
    btns = [b(("✅ " if item.ttl_minutes == m else "") + minutes_text(m), f"x:ittl:{item_id}:{m}") for m in TTL_PRESETS]
    rows = [btns[i:i + 3] for i in range(0, len(btns), 3)]
    rows.append([b("✍️ Своё значение", f"x:ittlin:{item_id}")])
    rows.append(back_btn(f"a:item:{item_id}"))
    return ("⏱ <b>Срок жизни ссылки</b>\nСколько живёт выданная ссылка, если по ней не вошли. "
            "Потом бот её отзовёт, а человек при нажатии получит новую."), rows


@action("ittl", "links")
async def act_item_ttl(ctx: Ctx, item_id: str, minutes: str):
    return await _set(ctx, item_id, ttl_minutes=max(0, int(minutes)))


@action("ittlin", "links")
async def act_item_ttl_input(ctx: Ctx, item_id: str):
    return await ctx.ask("ittl", "Сколько минут живёт ссылка? Пришлите число (0 - без срока).", f"a:ittl:{item_id}",
                         item_id)


@on_input("ittl", "links")
async def in_item_ttl(ctx: Ctx, message: Message, item_id: str):
    text = (message.text or "").strip()
    if not text.isdigit() or int(text) > 525600:
        raise InputError("Нужно число минут от 0 до 525600.")
    return await _set(ctx, item_id, ttl_minutes=int(text))


@action("ion", "links")
async def act_item_on(ctx: Ctx, item_id: str, back: str = ""):
    item = item_or_none(ctx, item_id)
    if item is None:
        return "a:items"
    await ctx.log("item.toggle", f"{item.id}")
    return await _set(ctx, item_id, back, is_active=int(not item.is_active))


@view("irev", "links")
async def view_item_revoke(ctx: Ctx, item_id: str) -> ViewResult:
    n = await ctx.app.db.fetchval(
        "SELECT COUNT(*) FROM invite_links WHERE item_id = ? AND user_id IS NOT NULL AND revoked = 0 AND used_at IS NULL",
        (int(item_id),))
    if not n:
        ctx.notice = "Живых выданных ссылок нет."
        return await view_item(ctx, item_id)
    return (f"🗑 Отозвать <b>{n}</b> выданных неиспользованных ссылок?\n"
            "Они сразу перестанут работать. Кто нажмёт кнопку снова - получит новую.\n\n"
            "Telegram не даёт ботам стирать ссылки совсем: отозванные лежат в разделе Отозванные "
            "в настройках чата, их можно удалить оттуда одной кнопкой.",
            [[b("🗑 Отозвать", f"x:irev:{item_id}", "danger"), b("✖️ Отмена", f"a:item:{item_id}")]])


@action("irev", "links")
async def act_item_revoke(ctx: Ctx, item_id: str):
    n = await ctx.app.links.revoke("item_id = ? AND user_id IS NOT NULL", (int(item_id),))
    await ctx.log("item.revoke", f"{item_id}: {n}")
    ctx.notice = f"✅ Отозвано ссылок: {n}"
    return f"a:item:{item_id}"


@view("idel", "links")
async def view_item_delete(ctx: Ctx, item_id: str) -> ViewResult:
    item = item_or_none(ctx, item_id)
    if item is None:
        return await view_items(ctx)
    return (f"❌ Удалить кнопку {escape(item.label)}?\nВсе её неиспользованные ссылки будут отозваны.",
            [[b("🗑 Да, удалить", f"x:idel:{item_id}", "danger"), b("✖️ Отмена", f"a:item:{item_id}")]])


@action("idel", "links")
async def act_item_delete(ctx: Ctx, item_id: str):
    item = item_or_none(ctx, item_id)
    if item is not None:
        await ctx.app.links.revoke("item_id = ?", (item.id,))
        await ctx.app.db.execute("DELETE FROM items WHERE id = ?", (item.id,))
        await ctx.app.db.execute("DELETE FROM item_chats WHERE item_id = ?", (item.id,))
        await ctx.reload()
        await ctx.log("item.delete", item.label)
        ctx.notice = f"🗑 Кнопка {escape(item.label)} удалена"
    return "a:items"


# ---------- чат в цепочке ----------
@view("chc", "links")
async def view_chain_chat(ctx: Ctx, item_id: str, chat_id: str) -> ViewResult:
    item = item_or_none(ctx, item_id)
    c = int(chat_id)
    if item is None or c not in item.chain:
        return await view_chain(ctx, item_id) if item else await view_items(ctx)
    pos = item.chain.index(c)
    state = "✅ работает" if ctx.app.store.chat_ready(c) else "⚠️ генератор там без прав или чат недоступен"
    html = (f"{_chat_icon(ctx, c)} <b>{escape(plain_title(ctx, c))}</b>\n"
            f"Цепочка {escape(item.label)}: {'⭐️ основной' if pos == 0 else f'резерв {pos}'}\n{state}")
    rows: Rows = []
    if pos > 0:
        rows.append([b("⭐️ Сделать основным", f"x:promote:{item.id}:{c}:c", "success")])
    moves = []
    if pos > 0:
        moves.append(b("⬆️ Выше", f"x:chmv:{item.id}:{c}:-1"))
    if pos < len(item.chain) - 1:
        moves.append(b("⬇️ Ниже", f"x:chmv:{item.id}:{c}:1"))
    rows.append(moves)
    rows.append([b("🗑 Убрать из цепочки", f"x:chrm:{item.id}:{c}", "danger")])
    rows.append(back_btn(f"a:chain:{item.id}"))
    return html, rows


@action("promote", "links")
async def act_promote(ctx: Ctx, item_id: str, chat_id: str, back: str = ""):
    item = item_or_none(ctx, item_id)
    if item is None or not await ctx.app.links.promote(item.id, int(chat_id)):
        await ctx.toast("Этого чата уже нет в цепочке.", alert=True)
        return f"a:chain:{item_id}" if item else "a:items"
    await ctx.log("item.promote", f"{item.id}: {plain_title(ctx, int(chat_id))}")
    text = f"⭐️ Основной чат {escape(item.label)}: {escape(plain_title(ctx, int(chat_id)))}"
    if not back:  # нажали в уведомлении: правим его, а не открываем админку
        await ctx.toast(text[:190])
        await safe_edit(ctx.app, ctx.chat_id, ctx.extra["call"].message.message_id, f"✅ {text}")
        return None
    ctx.notice = f"✅ {text}"
    return f"a:chain:{item_id}"


@action("chmv", "links")
async def act_chain_move(ctx: Ctx, item_id: str, chat_id: str, delta: str):
    await ctx.app.links.move_chat(int(item_id), int(chat_id), int(delta))
    return f"a:chc:{item_id}:{chat_id}"


@action("chrm", "links")
async def act_chain_remove(ctx: Ctx, item_id: str, chat_id: str):
    item = item_or_none(ctx, item_id)
    if item is None:
        return "a:items"
    title = plain_title(ctx, int(chat_id))
    await ctx.app.links.remove_chat(item.id, int(chat_id))
    await ctx.log("item.unbind", f"{item.id}: {title}")
    ctx.notice = f"🗑 {escape(title)} убран из цепочки"
    return f"a:chain:{item_id}"


@action("chadd", "links")
async def act_chain_add(ctx: Ctx, item_id: str, chat_id: str):
    item = item_or_none(ctx, item_id)
    chat = ctx.app.store.chats.get(int(chat_id))
    if item is None or chat is None:
        await ctx.toast("Кнопка или чат уже недоступны.", alert=True)
        return None
    pos = await ctx.app.links.add_chat(item.id, chat.id)
    await ctx.log("item.bind", f"{item.id}: {chat.title}")
    ctx.notice = f"✅ {escape(chat.title)} в цепочке {escape(item.label)}: {'основной' if pos == 0 else f'резерв {pos}'}"
    return f"a:chain:{item.id}"


@action("chnew", "links")
async def act_chain_new_item(ctx: Ctx, chat_id: str):
    chat = ctx.app.store.chats.get(int(chat_id))
    if chat is None:
        await ctx.toast("Чат уже недоступен.", alert=True)
        return None
    item_id = await _create(ctx, "invite", chat.title[:64] or "Чат", None)
    await ctx.app.links.add_chat(item_id, chat.id)
    await ctx.log("item.create", chat.title)
    ctx.notice = f"✅ Кнопка {escape(chat.title)} создана, чат - основной в её цепочке"
    return f"a:item:{item_id}"


@view("charch", "links")
async def view_chain_archive(ctx: Ctx, item_id: str) -> ViewResult:
    item = item_or_none(ctx, item_id)
    if item is None:
        return await view_items(ctx)
    rows_db = await ctx.app.db.fetchall(
        "SELECT chat_id, dead_at, dead_reason FROM item_chats WHERE item_id = ? AND dead = 1 ORDER BY dead_at DESC",
        (item.id,))
    tz = int(ctx.app.store.setting("tz_offset", 5))
    lines = [f"• <b>{escape(plain_title(ctx, r['chat_id']))}</b>: {fmt_date(r['dead_at'], tz)}, "
             f"{escape(r['dead_reason'] or '')[:80]}" for r in rows_db]
    rows: Rows = [[b(f"♻️ Вернуть: {plain_title(ctx, r['chat_id'])}", f"x:chadd:{item.id}:{r['chat_id']}")]
                  for r in rows_db if ctx.app.store.chat_ready(r["chat_id"])]
    if rows_db:
        rows.append([b("🧹 Очистить архив", f"x:charc:{item.id}", "danger")])
    rows.append(back_btn(f"a:chain:{item.id}"))
    return (f"🗄 <b>Архив цепочки {escape(item.label)}</b>\n\n" + ("\n".join(lines) or "пусто")
            + "\n\nЕсли снесённый чат оживёт, он сам вернётся в конец цепочки."), rows


@action("charc", "links")
async def act_chain_archive_clear(ctx: Ctx, item_id: str):
    n = await ctx.app.links.clear_archive(int(item_id))
    ctx.notice = f"🧹 Убрано из архива: {n}"
    return f"a:chain:{item_id}"


@view("bind", "links")
async def view_bind(ctx: Ctx, item_id: str) -> ViewResult:
    item = item_or_none(ctx, item_id)
    if item is None:
        return await view_items(ctx)
    ctx.app.start_bind(ctx.user_id, "item", item.id)
    base = f"https://t.me/{ctx.app.gen_username}"
    html = (
        f"➕ <b>Чат в цепочку {escape(item.label)}</b>\n\n"
        "Нажми ➕ В канал или ➕ В группу и выбери чат: туда добавится <b>скрытый генератор</b> "
        "с правом Приглашать пользователей. Чат сам встанет в конец цепочки "
        f"({'основным' if not item.chain else 'резервом ' + str(len(item.chain))}), придёт подтверждение.\n\n"
        "Жду 10 минут. Если генератор уже админ в нужном чате - выбери его из подключённых.\n\n"
        "💡 В группах включи генератору <b>Анонимность</b> в правах админа - так участники не увидят его в списке."
    )
    rows: Rows = [
        [button("➕ В канал", url=f"{base}?startchannel&admin=invite_users"),
         button("➕ В группу", url=f"{base}?startgroup=bind&admin=invite_users+anonymous")],
        [b("📋 Выбрать из подключённых", f"a:pick:{item.id}")],
        [b("✖️ Отмена", f"x:bindno:{item.id}")],
    ]
    return html, rows


@action("bindno", "links")
async def act_bind_cancel(ctx: Ctx, item_id: str):
    ctx.app.pending_binds.pop(ctx.user_id, None)
    return f"a:item:{item_id}"


@view("pick", "links")
async def view_pick(ctx: Ctx, item_id: str) -> ViewResult:
    item = item_or_none(ctx, item_id)
    if item is None:
        return await view_items(ctx)
    chats = [c for c in ctx.app.store.chats.values() if c.can_invite and c.is_present and c.id not in item.chain]
    if not chats:
        ctx.notice = "Свободных чатов нет: генератор пока нигде больше не админ. Добавь его в чат кнопкой выше."
        return await view_bind(ctx, item_id)
    rows: Rows = [[b(f"{'📢' if c.type == 'channel' else '👥'} {c.title}", f"x:chadd:{item.id}:{c.id}")]
                  for c in sorted(chats, key=lambda c: c.title.lower())]
    rows.append(back_btn(f"a:bind:{item.id}"))
    return "📋 <b>Выбери чат</b>: он встанет в конец цепочки", rows


# ---------- подписи резервов, автопривязка ----------
@action("irl", "texts")
async def act_item_reserve_label(ctx: Ctx, item_id: str):
    return await ctx.ask("irl", "🏷 Как подписать резервы этой кнопки в меню? Пример: <code>Резерв {n}</code> или "
                                "<code>🛟 News резерв {n}</code>.\n{n} - номер, считается сам. Отправь <code>-</code>, "
                                "чтобы вернуть стандартную подпись.", f"a:idsg:{item_id}", item_id)


@on_input("irl", "texts")
async def in_item_reserve_label(ctx: Ctx, message: Message, item_id: str):
    text = " ".join((message.text or "").split())[:60]
    if not text:
        raise InputError("Нужен текст.")
    await ctx.app.db.execute("UPDATE items SET reserve_label = ? WHERE id = ?",
                             ("" if text == "-" else text, int(item_id)))
    await ctx.reload()
    ctx.notice = "✅ Подпись сохранена"
    return f"a:idsg:{item_id}"


@action("imk", "links")
async def act_item_match(ctx: Ctx, item_id: str):
    return await ctx.ask("imk", "🧩 Слово для автопривязки (можно несколько через запятую), например <code>cruise</code>.\n"
                                "Генератор стал админом в чате, в названии которого есть это слово, - чат сам встаёт "
                                "в конец этой цепочки (каналы - только к каналам, группы - к группам).\n"
                                "Отправь <code>-</code>, чтобы выключить.", f"a:imore:{item_id}", item_id)


@on_input("imk", "links")
async def in_item_match(ctx: Ctx, message: Message, item_id: str):
    text = (message.text or "").strip()[:100]
    if not text:
        raise InputError("Нужно слово.")
    await ctx.app.db.execute("UPDATE items SET match_key = ? WHERE id = ?", ("" if text == "-" else text, int(item_id)))
    await ctx.reload()
    ctx.notice = "✅ Автопривязка сохранена"
    return f"a:item:{item_id}"


@action("ishr", "texts")
async def act_item_show_reserves(ctx: Ctx, item_id: str):
    item = item_or_none(ctx, item_id)
    if item is None:
        return "a:items"
    await _set(ctx, item_id, show_reserves=int(not item.show_reserves))
    return f"a:idsg:{item_id}"


# ---------- чаты ----------
@view("chats", "links")
async def view_chats(ctx: Ctx) -> ViewResult:
    app = ctx.app
    store, gen, main = app.store, app.gen, app.main
    lines = []
    for c in sorted(store.chats.values(), key=lambda c: (not c.is_present, c.title.lower())):
        if c.can_invite and (c.via == gen.id or not c.via):
            state = "✅ работает"
        elif c.can_invite and c.via == main.id:
            state = "🔁 ссылки пока делает главный бот - добавь сюда генератора"
        elif c.is_present and c.via != gen.id:
            state = "⏳ ждёт генератора - добавь его админом"
        elif c.is_present:
            state = "⚠️ у генератора нет права приглашать"
        else:
            state = "🚪 недоступен"
        used = [i.label + ("" if i.chat_id == c.id else " (резерв)") for i in store.items.values() if c.id in i.chain]
        lines.append(f"{'📢' if c.type == 'channel' else '👥'} <b>{escape(c.title)}</b>: {state}"
                     + (f"\n   кнопки: {escape(', '.join(used))}" if used else ""))
    base = f"https://t.me/{app.gen_username}"
    rows: Rows = [[button("➕ Генератор в канал", url=f"{base}?startchannel&admin=invite_users"),
                   button("➕ В группу", url=f"{base}?startgroup=bind&admin=invite_users+anonymous")],
                  [b("🔄 Проверить сейчас", "x:chcheck")], back_btn("a:home")]
    html = ("🔌 <b>Чаты генератора</b>\n\n" + ("\n".join(lines) or "Генератор пока ни в одном чате.")
            + f"\n\nСкрытый генератор: @{escape(app.gen_username)} (никому его не показывай).\n"
            "Новые чаты появляются сами, когда генератор добавляют админом. Чаты проверяются каждые 15 минут: "
            "снесённые сами уходят в архив цепочек, основным становится следующий резерв.\n\n"
            "Сменил генератора в GEN_TOKEN? Цепочки сохранятся: добавь нового в чаты с ⏳ и 🔁, "
            "главный бот сам выйдет из них.")
    return html, rows


@action("chcheck", "links")
async def act_chats_check(ctx: Ctx):
    await ctx.toast("Проверяю чаты...")
    await ctx.app.links.check_chats()
    ctx.notice = "✅ Проверка закончена"
    return "a:chats"



# ---------- уведомление юзеров об обновлении ссылок ----------
@action("updnow", "links")
async def act_updates_now(ctx: Ctx):
    call = ctx.extra["call"]
    n = await ctx.app.updates.send_now(ctx.user_id)
    text = f"📣 Уведомление отправляется {n} пользователям." if n else "Нечего отправлять: уже ушло или отменено."
    await ctx.toast(text)
    await safe_edit(ctx.app, ctx.chat_id, call.message.message_id, text)
    return None


@action("updno", "links")
async def act_updates_cancel(ctx: Ctx):
    call = ctx.extra["call"]
    text = "✖️ Уведомление не отправлено." if ctx.app.updates.cancel() else "Уже отправлено или отменено."
    await ctx.toast(text)
    await safe_edit(ctx.app, ctx.chat_id, call.message.message_id, text)
    return None
