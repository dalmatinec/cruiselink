"""Админка владельца: зеркала. Список, поиск, удаление, лимиты, проверка токенов."""
from html import escape

from aiogram.types import Message

from ...ui import button, paginate
from .core import Ctx, InputError, Rows, ViewResult, action, b, back_btn, fmt_date, on_input, view

PAGE = 20
NUMBERS = {
    "mirror_limit": ("📏 Лимит зеркал", 0, 5000),
    "mirror_idle_days": ("💤 Удалять после тишины, дней (0 - никогда)", 0, 365),
    "mirror_warn_days": ("⏳ Предупреждать за, дней", 0, 30),
}


@view("mirrors", "mirrors")
async def view_mirrors(ctx: Ctx, page: str = "0") -> ViewResult:
    app = ctx.app
    await app.flush_seen()
    try:  # включили управление ботами в @BotFather - подхватываем сразу
        app.hub.can_manage = bool(getattr(await app.main.get_me(), "can_manage_bots", False))
    except Exception:
        pass
    s = app.store.setting
    counts = {r["bot_id"]: r["n"] for r in await app.db.fetchall(
        "SELECT bot_id, COUNT(*) AS n FROM user_bots GROUP BY bot_id")}
    mirrors = sorted(app.store.mirrors.values(), key=lambda m: -m.last_activity)
    chunk, p, pages = paginate(mirrors, int(page) if page.isdigit() else 0, PAGE)
    rows: Rows = [[b(f"@{m.username} · 👥 {counts.get(m.id, 0)}" + (" ⏳" if m.warned_at else ""), f"a:mir:{m.id}")]
                  for m in chunk]
    nav = []
    if p > 0:
        nav.append(b("◀️", f"a:mirrors:{p - 1}"))
    if pages > 1:
        nav.append(button(f"{p + 1}/{pages}", cb="noop"))
    if p < pages - 1:
        nav.append(b("▶️", f"a:mirrors:{p + 1}"))
    rows.append(nav)
    rows.append([b("🔍 Найти", "x:mirfind"), b("🩺 Проверить токены", "x:mircheck")])
    rows.append([b(f"{'🟢 Создание включено' if s('mirrors_enabled', 1) else '🔴 Создание выключено'}", "x:mirsw")])
    one = "🟢" if app.hub.can_manage and s("mirror_oneclick", 1) else "🔴"
    rows.append([b(f"{one} В один клик", "x:mir1"), b(f"🔤 Начало имени: {s('mirror_prefix', 'cruise')}", "x:mirpfx")])
    rows.append([b(f"{NUMBERS[k][0].split(' (')[0]}: {s(k)}", f"x:mirset:{k}") for k in ("mirror_limit",)])
    rows.append([b(f"💤 Тишина: {s('mirror_idle_days')} дн", "x:mirset:mirror_idle_days"),
                 b(f"⏳ Предупр.: {s('mirror_warn_days')} дн", "x:mirset:mirror_warn_days")])
    rows.append(back_btn("a:home"))
    main_users = counts.get(app.main.id, 0)
    html = (f"🪞 <b>Зеркала</b>: {len(mirrors)} из {s('mirror_limit')}\n\n"
            f"Главный бот @{escape(app.main_username)}: 👥 {main_users}\n"
            f"Во всех зеркалах: 👥 {sum(counts.get(m.id, 0) for m in mirrors)}\n\n"
            "Любой пользователь может создать одно зеркало кнопкой в меню. Меню, тексты, реклама и рассылки - "
            "общие для всех зеркал. Ссылки делает скрытый генератор, у зеркал нет прав в чатах.\n"
            f"Токен перестал работать - зеркало удаляется само. Тишина {s('mirror_idle_days')} дн - удаляется, "
            f"предупреждение владельцу за {s('mirror_warn_days')} дн.\n\n⏳ - владельцу уже ушло предупреждение.")
    if not app.hub.can_manage:
        html += ("\n\n⚡ <b>В один клик выключено</b>: Telegram пока не разрешает главному боту создавать ботов. "
                 f"Включи в @BotFather: /mybots → @{escape(app.main_username)} → Bot Settings → Bot Management "
                 "(управление ботами), потом открой этот экран ещё раз.")
    return html, rows


@view("mir", "mirrors")
async def view_mirror(ctx: Ctx, bot_id: str) -> ViewResult:
    app = ctx.app
    m = app.store.mirrors.get(int(bot_id)) if bot_id.lstrip("-").isdigit() else None
    if m is None:
        ctx.notice = "Зеркало уже удалено."
        return await view_mirrors(ctx)
    tz = int(app.store.setting("tz_offset", 5))
    owner = await app.db.fetchone("SELECT first_name, username FROM users WHERE id = ?", (m.owner_id,))
    who = escape(owner["first_name"] or "") + (f" @{escape(owner['username'])}" if owner and owner["username"] else "") \
        if owner else ""
    html = (f"🪞 <b>@{escape(m.username)}</b>\nID бота: <code>{m.id}</code>\n"
            f"Владелец: {who} <code>{m.owner_id}</code>\n"
            f"Создано: {fmt_date(m.created_at, tz)}\n"
            f"Последняя активность: {fmt_date(m.last_activity, tz)}\n"
            f"Пользователей: <b>{await app.mirrors.users_of(m.id)}</b>\n"
            f"Предупреждение о тишине: {fmt_date(m.warned_at, tz) if m.warned_at else 'нет'}")
    rows: Rows = [[button(f"↗️ Открыть @{m.username}", url=f"https://t.me/{m.username}")],
                  [b("👤 Владелец", f"a:user:{m.owner_id}"), b("🗑 Удалить", f"a:mirdel:{m.id}", "danger")],
                  back_btn("a:mirrors:0")]
    return html, rows


@view("mirdel", "mirrors")
async def view_mirror_delete(ctx: Ctx, bot_id: str) -> ViewResult:
    m = ctx.app.store.mirrors.get(int(bot_id))
    if m is None:
        return await view_mirrors(ctx)
    return (f"🗑 Удалить зеркало @{escape(m.username)}? Владельцу придёт уведомление.",
            [[b("🗑 Удалить", f"x:mirdel:{m.id}", "danger"), b("✖️ Отмена", f"a:mir:{m.id}")]])


@action("mirdel", "mirrors")
async def act_mirror_delete(ctx: Ctx, bot_id: str):
    m = ctx.app.store.mirrors.get(int(bot_id))
    if m is not None:
        await ctx.app.mirrors.delete(m.id, "admin", by=ctx.user_id)
        await ctx.log("mirror.delete", f"@{m.username}")
        ctx.notice = f"🗑 Зеркало @{escape(m.username)} удалено"
    return "a:mirrors:0"


@action("mirsw", "mirrors")
async def act_mirrors_switch(ctx: Ctx):
    await ctx.app.set_setting("mirrors_enabled", 0 if ctx.app.store.setting("mirrors_enabled", 1) else 1)
    return "a:mirrors:0"


@action("mircheck", "mirrors")
async def act_mirrors_check(ctx: Ctx):
    await ctx.toast("Проверяю токены всех зеркал...")
    removed = await ctx.app.mirrors.check_tokens()
    ctx.notice = f"🩺 Проверено. Удалено с мёртвыми токенами: {removed}"
    return "a:mirrors:0"


@action("mirset", "mirrors")
async def act_mirror_setting(ctx: Ctx, key: str):
    title, lo, hi = NUMBERS[key]
    return await ctx.ask("mirset", f"<b>{title}</b>\nОтправь число от {lo} до {hi}.", "a:mirrors:0", key)


@on_input("mirset", "mirrors")
async def in_mirror_setting(ctx: Ctx, message: Message, key: str):
    title, lo, hi = NUMBERS[key]
    text = (message.text or "").strip()
    if not text.isdigit() or not lo <= int(text) <= hi:
        raise InputError(f"Нужно число от {lo} до {hi}.")
    await ctx.app.set_setting(key, int(text))
    await ctx.log("settings", f"{key}={text}")
    ctx.notice = "✅ Сохранено"
    return "a:mirrors:0"


@action("mirfind", "mirrors")
async def act_mirror_find(ctx: Ctx):
    return await ctx.ask("mirfind", "Отправь @username зеркала, ID бота или ID владельца.", "a:mirrors:0")


@on_input("mirfind", "mirrors")
async def in_mirror_find(ctx: Ctx, message: Message):
    text = (message.text or "").strip().lstrip("@").lower()
    store = ctx.app.store
    for m in store.mirrors.values():
        if text in (m.username.lower(), str(m.id), str(m.owner_id)):
            return f"a:mir:{m.id}"
    raise InputError("Такого зеркала нет.")


@action("mir1", "mirrors")
async def act_mirror_oneclick(ctx: Ctx):
    if not ctx.app.hub.can_manage:
        await ctx.toast("Сначала включи Bot Management у главного бота в @BotFather.", alert=True)
        return "a:mirrors:0"
    await ctx.app.set_setting("mirror_oneclick", 0 if ctx.app.store.setting("mirror_oneclick", 1) else 1)
    return "a:mirrors:0"


@action("mirpfx", "mirrors")
async def act_mirror_prefix(ctx: Ctx):
    return await ctx.ask("mirpfx", "🔤 С чего начинать имена новых зеркал (латиница и цифры), например <code>cruise</code>.\n"
                                   "Получится вида <code>cruise_k7f3q_bot</code>.", "a:mirrors:0")


@on_input("mirpfx", "mirrors")
async def in_mirror_prefix(ctx: Ctx, message: Message):
    import re
    text = (message.text or "").strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9]{2,15}", text):
        raise InputError("Латиница и цифры, 3-16 символов, начинается с буквы.")
    await ctx.app.set_setting("mirror_prefix", text)
    ctx.notice = "✅ Сохранено"
    return "a:mirrors:0"
