"""Админка: главный бот, генератор, банк запасных токенов и вход в веб-админку (логин и пароль)."""
from html import escape

from aiogram.types import Message

from ...store import now
from ...ui import button, markup
from ..mirror import oneclick_url
from .core import Ctx, InputError, Rows, ViewResult, action, b, back_btn, on_input, view


@view("bots", "settings")
async def view_bots(ctx: Ctx) -> ViewResult:
    app = ctx.app
    bank = app.bank
    spares = await bank.spares()
    alive = [s for s in spares if s.ok]
    single = app.gen is app.main
    auto = app.store.setting("bank_auto", 1)
    html = ("🤖 <b>Боты и токены</b>\n━━━━━━━━━━━━━━\n"
            f"⭐️ Главный: <b>@{escape(app.main_username)}</b> ✅\n"
            + ("🔑 Генератор: <i>нет, ссылки делает главный</i>\n" if single
               else f"🔑 Генератор: <b>@{escape(app.gen_username)}</b> (скрыт, сидит в чатах)\n")
            + f"\n🏦 <b>Банк токенов: {len(alive)}</b>"
            + (f" (и {len(spares) - len(alive)} мёртвых)" if len(spares) > len(alive) else "") + "\n")
    for n, sp in enumerate(spares[:20], 1):
        html += f"{n}. {'✅' if sp.ok else '❌'} @{escape(sp.username or str(sp.id))}\n"
    html += (f"\n🔁 Автозамена: <b>{'включена' if auto else 'выключена'}</b>\n"
             "<i>Главного снесли, через пару секунд главным становится первый из банка. Меню, кнопки, ссылки и "
             "реклама остаются, сайт и зеркала сразу ведут на нового.</i>")
    if single:
        html += ("\n\n⚠️ Отдельного генератора нет. Новый главный из банка не будет админом в чатах и не сможет "
                 "выдавать ссылки. Для автозамены нужен скрытый генератор (GEN_TOKEN).")
    rows: Rows = [[b("➕ Добавить токены", "x:bkadd", "success")]]
    if app.hub.can_manage:
        rows[0].append(b("⚡️ Создать в 1 клик", "x:bkone"))
    rows.append([b(f"🔁 Автозамена: {'вкл' if auto else 'выкл'}", "x:bkauto"), b("🩺 Проверить", "x:bkchk")])
    for sp in spares[:10]:
        rows.append([b(f"{'✅' if sp.ok else '❌'} @{sp.username or sp.id}", f"a:bk:{sp.id}")])
    if len(spares) > len(alive):
        rows.append([b("🧹 Убрать мёртвые", "x:bkbad", "danger")])
    rows.append(back_btn("a:home"))
    return html, rows


@view("bk", "settings")
async def view_spare(ctx: Ctx, bot_id: str) -> ViewResult:
    sp = next((s for s in await ctx.app.bank.spares() if str(s.id) == bot_id), None)
    if sp is None:
        return await view_bots(ctx)
    html = (f"🏦 <b>@{escape(sp.username or str(sp.id))}</b>\n{'✅ живой' if sp.ok else '❌ Telegram не принимает токен'}\n\n"
            "⭐️ Сделать главным: он сразу станет главным ботом, а нынешний уйдёт. Обычно это делает автозамена.")
    rows: Rows = [[b("⭐️ Сделать главным", f"a:bkmk:{sp.id}", "primary"), b("🗑 Убрать", f"x:bkrm:{sp.id}", "danger")],
                  back_btn("a:bots")]
    return html, rows


@view("bkmk", "settings")
async def view_spare_promote(ctx: Ctx, bot_id: str) -> ViewResult:
    return (f"⭐️ Точно сделать главным? Нынешний @{escape(ctx.app.main_username)} перестанет отвечать.",
            [[b("✅ Да, сменить", f"x:bkgo:{bot_id}", "danger"), b("✖️ Нет", f"a:bk:{bot_id}")]])


@action("bkgo", "settings")
async def act_spare_promote(ctx: Ctx, bot_id: str):
    if not ctx.app.is_owner(ctx.user_id):
        raise InputError("Только владелец")
    await ctx.toast("⏳ Меняю главного…")
    username = await ctx.app.bank.promote(int(bot_id), reason="вручную")
    await ctx.log("bank.promote", bot_id)
    ctx.notice = f"✅ Главный теперь @{escape(username)}" if username else "❌ Этот токен не работает"
    return "a:bots"


@action("bkrm", "settings")
async def act_spare_remove(ctx: Ctx, bot_id: str):
    await ctx.app.bank.remove(int(bot_id))
    ctx.notice = "🗑 Убрал из банка"
    return "a:bots"


@action("bkbad", "settings")
async def act_spare_bad(ctx: Ctx):
    n = await ctx.app.bank.remove_bad()
    ctx.notice = f"🧹 Убрал мёртвых: {n}"
    return "a:bots"


@action("bkchk", "settings")
async def act_spare_check(ctx: Ctx):
    await ctx.toast("🩺 Проверяю…")
    await ctx.app.bank.check()
    ctx.notice = "✅ Проверил"
    return "a:bots"


@action("bkauto", "settings")
async def act_spare_auto(ctx: Ctx):
    await ctx.app.set_setting("bank_auto", 0 if ctx.app.store.setting("bank_auto", 1) else 1)
    return "a:bots"


@action("bkone", "settings")
async def act_spare_oneclick(ctx: Ctx):
    """Запасной главный в один клик: Telegram создаёт бота, токен сам ложится в банк."""
    app = ctx.app
    app.bank.pending_spare[ctx.user_id] = now() + 900
    await app.bot.send_message(
        ctx.chat_id, "⚡️ Жми кнопку, Telegram откроет окно создания бота. Имя и юзернейм уже подставлены, "
                     "просто подтверди. Токен сам ляжет в банк.",
        reply_markup=markup([[button("⚡️ Создать запасного", url=oneclick_url(app))]]))
    await ctx.toast("👇")
    return None


@action("bkadd", "settings")
async def act_spare_add(ctx: Ctx):
    return await ctx.ask("bkadd", "🏦 Пришли токены запасных ботов, каждый с новой строки.\n\n"
                                  "Создаёшь в @BotFather → /newbot, копируешь токен. Можно сразу пачкой 5-20 штук. "
                                  "В чаты их добавлять не надо.", "a:bots")


@on_input("bkadd", "settings")
async def in_spare_add(ctx: Ctx, message: Message):
    report = await ctx.app.bank.add_tokens(message.text or "")
    try:
        await message.delete()  # токены в переписке не оставляем
    except Exception:
        pass
    ctx.notice = "\n".join(report)
    return "a:bots"


# ---------- вход в веб-админку ----------
@view("web", "settings")
async def view_web(ctx: Ctx) -> ViewResult:
    app = ctx.app
    login = app.store.setting("web_login", "")
    site = app.config.webhook_base
    html = ("🌐 <b>Веб-админка</b>\n━━━━━━━━━━━━━━\n"
            + (f"Адрес: {escape(site)}/admin\n" if site else "⚠️ Домен не подключён, сайт не работает\n")
            + f"Логин: <b>{escape(login) if login else 'не задан'}</b>\n"
            f"Пароль: <b>{'задан' if app.store.setting('web_hash', '') else 'не задан'}</b>\n\n"
            "<i>С логином и паролем зайдёшь с любого телефона или компа, даже если аккаунт Telegram заблокируют. "
            "Там всё: токены, тексты, кнопки, стартовое сообщение, статистика.</i>")
    rows: Rows = [[b("👤 Логин", "x:wblogin"), b("🔑 Пароль", "x:wbpass")]]
    if site:
        rows.append([b("🔐 Войти через Telegram", "x:weblogin", "primary")])
    rows.append(back_btn("a:cfg"))
    return html, rows


@action("wblogin", "settings")
async def act_web_login_name(ctx: Ctx):
    if not ctx.app.is_owner(ctx.user_id):
        raise InputError("Только владелец")
    return await ctx.ask("wblogin", "👤 Пришли логин для веб-админки (латиница и цифры, от 3 символов).", "a:web")


@on_input("wblogin", "settings")
async def in_web_login_name(ctx: Ctx, message: Message):
    text = (message.text or "").strip()
    if not (3 <= len(text) <= 32) or not text.replace("_", "").replace(".", "").isalnum() or not text.isascii():
        raise InputError("Логин: латиница, цифры, точка или _, от 3 до 32 символов")
    await ctx.app.set_setting("web_login", text)
    ctx.notice = "✅ Логин сохранён"
    return "a:web"


@action("wbpass", "settings")
async def act_web_password(ctx: Ctx):
    if not ctx.app.is_owner(ctx.user_id):
        raise InputError("Только владелец")
    return await ctx.ask("wbpass", "🔑 Пришли пароль (от 8 символов). Сообщение с ним я сразу удалю.", "a:web")


@on_input("wbpass", "settings")
async def in_web_password(ctx: Ctx, message: Message):
    from ...webauth import hash_password
    text = (message.text or "").strip()
    try:
        await message.delete()
    except Exception:
        pass
    if len(text) < 8:
        raise InputError("Пароль минимум 8 символов")
    await ctx.app.set_setting("web_hash", hash_password(text))
    await ctx.app.set_setting("web_sessions", {})  # старые входы больше не действуют
    await ctx.log("web.password", "")
    ctx.notice = "✅ Пароль сохранён, сообщение удалил"
    return "a:web"
