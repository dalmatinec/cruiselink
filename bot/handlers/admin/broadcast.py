"""Админка: рассылки. Разовая (кому выбрать) и авторассылка постов по кругу."""
import json
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram.types import Message

from ...richtext import CAPTION_LIMIT, html_to_plain, message_html, parse_contacts
from ...services.autobc import MIN_HOURS
from ...services.broadcast import Content, audience_name, buttons_kb
from ...store import now
from .core import Ctx, InputError, Rows, ViewResult, action, b, back_btn, has_media, on_input, save_media, view

drafts: dict[int, dict] = {}  # admin_id -> {"html", "media_id", "buttons": [...], "aud": key}
INTERVALS = [12, 24, 48, 72, 168]
QUIET = [None, (23, 9), (22, 10), (0, 8)]


def _post_buttons(message: Message) -> list[list]:
    kb = message.reply_markup
    return [[btn.text, btn.url, btn.icon_custom_emoji_id, btn.style]
            for row in (kb.inline_keyboard if kb else []) for btn in row if btn.url]


async def _read_post(ctx: Ctx, message: Message) -> dict:
    if message.media_group_id:
        raise InputError("Альбомы не поддерживаются, пришли одно сообщение.")
    html, plain = message_html(message)
    media_id = await save_media(ctx, message) if has_media(message) else None
    if not plain and media_id is None:
        raise InputError("Нужен текст, фото, GIF или видео.")
    if media_id and len(plain) > CAPTION_LIMIT:
        raise InputError(f"С медиа текст не длиннее {CAPTION_LIMIT} символов.")
    return {"html": html, "media_id": media_id, "buttons": _post_buttons(message), "plain": plain}


def _hours_text(h: int) -> str:
    return f"{h // 24} дн" if h % 24 == 0 and h >= 48 else f"{h} ч"


def _when(ctx: Ctx, ts: int) -> str:
    tz = timezone(timedelta(hours=int(ctx.app.store.setting("tz_offset", 3))))
    d = datetime.fromtimestamp(ts, tz)
    today = datetime.now(tz).date()
    day = "сегодня" if d.date() == today else "завтра" if d.date() == today + timedelta(days=1) else d.strftime("%d.%m")
    return f"{day} {d:%H:%M}"


# ---------- главный экран ----------
@view("bc", "broadcast")
async def view_broadcast(ctx: Ctx) -> ViewResult:
    br, auto = ctx.app.broadcaster, ctx.app.autobc
    cur = br.current
    if br.running and cur is not None:
        html = (f"📣 <b>Рассылка идёт</b>\n━━━━━━━━━━━━━━\n"
                f"✅ Дошло: <b>{cur.sent}</b> из {cur.total}\n🚫 Заблокировали: <b>{cur.blocked}</b>\n"
                f"⏱ Осталось {cur.eta()}")
        return html, [[b("🔄 Обновить", "a:bc"), b("⛔️ Остановить", "x:bcstop", "danger")], back_btn("a:home")]
    html = "📣 <b>Рассылка</b>\n━━━━━━━━━━━━━━\n"
    if cur is not None and cur.finished:
        html += f"Последняя: {_when(ctx, cur.finished)}, дошла до <b>{cur.sent}</b>\n"
    if auto.on:
        nxt = int(ctx.app.store.setting("autobc_next", 0))
        html += f"🔁 Авторассылка: <b>вкл</b>, следующая {_when(ctx, nxt) if nxt > now() else 'скоро'}"
    else:
        html += "🔁 Авторассылка: выкл"
    group = ctx.app.store.setting("bc_group", 0)
    html += f"\n🔗 Группа для рассылок: {escape(ctx.app.store.setting('bc_group_title', '') or 'привязана') if group else 'нет'}"
    return html, [[b("✍️ Разовая рассылка", "x:bcnew", "success")], [b("🔁 Авторассылка", "a:abc", "primary")],
                  [b("🔗 Рассылка из группы", "a:bcg")], back_btn("a:home")]


@view("bcg", "broadcast")
async def view_broadcast_group(ctx: Ctx) -> ViewResult:
    s = ctx.app.store.setting
    group = s("bc_group", 0)
    main = ctx.app.main_username
    html = ("🔗 <b>Рассылка из группы</b>\n━━━━━━━━━━━━━━\n"
            + (f"Привязана: <b>{escape(s('bc_group_title', '') or str(group))}</b>\n\n" if group else "Не привязана\n\n")
            + f"1. Добавь @{escape(main)} в рабочую группу админом\n"
            "2. Напиши там <code>/rassgroup</code>\n"
            "3. Скинь пост в группу и ответь на него <code>/rass</code>\n"
            "4. Нажми 🚀 Отправить\n\n"
            "<i>Другая группа: напиши /rassgroup в ней, старая отвяжется сама и бот из неё выйдет</i>")
    anyone = s("bc_group_anyone", 1)
    rows: Rows = [[b("👥 Рассылать может: любой в группе" if anyone else "👥 Рассылать может: только админы бота",
                     "x:bcgwho")]]
    if group:
        rows.append([b("✖️ Отвязать группу", "x:bcgoff", "danger")])
    rows.append(back_btn("a:bc"))
    return html, rows


@action("bcgwho", "broadcast")
async def act_broadcast_group_who(ctx: Ctx):
    await ctx.app.set_setting("bc_group_anyone", 0 if ctx.app.store.setting("bc_group_anyone", 1) else 1)
    return "a:bcg"


@action("bcgoff", "broadcast")
async def act_broadcast_group_off(ctx: Ctx):
    await ctx.app.set_setting("bc_group", 0)
    ctx.notice = "✖️ Группа отвязана"
    return "a:bcg"


# ---------- разовая ----------
@action("bcnew", "broadcast")
async def act_broadcast_new(ctx: Ctx):
    return await ctx.ask("bcnew", "✍️ Перешли или отправь пост для рассылки: текст, фото, GIF или видео с подписью. "
                                  "Кнопки из пересланного поста подтянутся сами.", "a:bc")


@on_input("bcnew", "broadcast")
async def in_broadcast(ctx: Ctx, message: Message):
    post = await _read_post(ctx, message)
    old = drafts.get(ctx.user_id, {})
    drafts[ctx.user_id] = {**post, "aud": old.get("aud", "all")}
    return "a:bcc"


def _content(draft: dict, preview: bool = False) -> Content:
    return Content(draft["html"], draft["media_id"], buttons_kb(draft["buttons"], preview))


@view("bcc", "broadcast")
async def view_broadcast_confirm(ctx: Ctx) -> ViewResult:
    draft = drafts.get(ctx.user_id)
    if draft is None:
        return await view_broadcast(ctx)
    count = len(await ctx.app.broadcaster.audience(draft["aud"]))
    name = audience_name(ctx.app, draft["aud"])
    html = (f"✍️ <b>Рассылка</b>\n━━━━━━━━━━━━━━\n📝 Пост: <b>готов</b> · 🔘 кнопок {len(draft['buttons'])}\n"
            f"👥 Кому: <b>{escape(name.lower())}</b> · <b>{count}</b>")
    rows: Rows = [
        [b("✏️ Пост", "x:bcnew"), b("🔘 Кнопки", "x:bcbtn"), b("👀 Просмотр", "x:bcprev")],
        [b(f"👥 Кому: {name}", "a:bcwho:bc")],
        [b(f"🚀 Отправить {count}", "x:bcgo", "success")],
        [b("✖️ Отмена", "x:bcno")],
    ]
    return html, rows


@view("bcwho", "broadcast")
async def view_broadcast_who(ctx: Ctx, mode: str = "bc") -> ViewResult:
    """Кому: для разовой рассылки (bc) или для авторассылки (auto)."""
    current = (drafts.get(ctx.user_id, {}).get("aud", "all") if mode == "bc"
               else ctx.app.store.setting("autobc_aud", "active7"))
    rows: Rows = [[b(("✅ " if k == current else "") + f"{name} · {n}", f"x:bcaud:{mode}:{k}",
                     "success" if k == current else None)]
                  for k, name, n in await ctx.app.broadcaster.audience_counts()]
    rows.append([b("◀️ Готово", "a:bcc" if mode == "bc" else "a:abc")])
    return "👥 <b>Кому отправить</b>\nТолько тем, кто запускал бота", rows


@action("bcaud", "broadcast")
async def act_broadcast_audience(ctx: Ctx, mode: str, key: str):
    if mode == "auto":
        await ctx.app.set_setting("autobc_aud", key)
        return "a:abc"
    if ctx.user_id in drafts:
        drafts[ctx.user_id]["aud"] = key
    return "a:bcc"


@action("bcbtn", "broadcast")
async def act_broadcast_buttons(ctx: Ctx):
    return await ctx.ask("bcbtn", "🔘 Кнопки, каждая с новой строки:\n<code>Текст | https://ссылка</code>\n"
                                  "Отправь <code>-</code>, чтобы убрать кнопки.", "a:bcc")


def _parse_buttons(message: Message) -> list[list]:
    if (message.text or "").strip() == "-":
        return []
    parsed, errors = parse_contacts(message)
    if errors or not parsed:
        raise InputError("; ".join(errors[:3]) or "Нет ни одной кнопки.")
    return [[label, url, icon, None] for label, url, icon in parsed]


@on_input("bcbtn", "broadcast")
async def in_broadcast_buttons(ctx: Ctx, message: Message):
    draft = drafts.get(ctx.user_id)
    if draft is None:
        return "a:bc"
    draft["buttons"] = _parse_buttons(message)
    return "a:bcc"


@action("bcprev", "broadcast")
async def act_broadcast_preview(ctx: Ctx):
    draft = drafts.get(ctx.user_id)
    if draft is None:
        return "a:bc"
    await ctx.app.broadcaster.send(ctx.app.bot, ctx.chat_id, _content(draft, preview=True))
    await ctx.toast("👇 Так увидят люди")
    return None


@action("bcno", "broadcast")
async def act_broadcast_cancel(ctx: Ctx):
    drafts.pop(ctx.user_id, None)
    return "a:bc"


@action("bcgo", "broadcast")
async def act_broadcast_go(ctx: Ctx):
    br = ctx.app.broadcaster
    draft = drafts.get(ctx.user_id)
    if draft is None:
        return "a:bc"
    if br.running:
        await ctx.toast("Сейчас уже идёт рассылка, дождись её конца", alert=True)
        return "a:bc"
    drafts.pop(ctx.user_id, None)
    targets = await br.audience(draft["aud"])
    br.start(ctx.user_id, _content(draft), targets)
    await ctx.log("broadcast.start", f"{len(targets)} получателей")
    ctx.notice = "🚀 Рассылка запущена. Пришлю отчёт, когда закончится"
    return "a:bc"


@action("bcstop", "broadcast")
async def act_broadcast_stop(ctx: Ctx):
    if ctx.app.broadcaster.current is not None:
        ctx.app.broadcaster.current.cancelled = True
    ctx.notice = "⛔️ Останавливаю…"
    return "a:bc"


# ---------- авторассылка ----------
@view("abc", "broadcast")
async def view_autobc(ctx: Ctx) -> ViewResult:
    app, auto = ctx.app, ctx.app.autobc
    s = app.store.setting
    posts = await auto.posts()
    nxt_idx = int(s("autobc_idx", 0)) % len(posts) if posts else -1
    nxt = int(s("autobc_next", 0))
    q = s("autobc_quiet", None)
    aud = s("autobc_aud", "active7")
    html = (f"🔁 <b>Авторассылка</b> · {'▶️ идёт' if auto.on else '⏸ на паузе'}\n━━━━━━━━━━━━━━\n"
            f"⏱ Каждые: <b>{_hours_text(auto.hours)}</b>"
            + (f" · следующая {_when(ctx, nxt) if nxt > now() else 'скоро'}" if auto.on else "") + "\n"
            f"👥 Кому: <b>{escape(audience_name(app, aud).lower())}</b> · {len(await app.broadcaster.audience(aud))}\n"
            f"🌙 Тихие часы: {f'{q[0]:02d}:00 - {q[1]:02d}:00' if q else 'нет'}\n\n<b>Посты по кругу</b>\n")
    if posts:
        for n, p in enumerate(posts):
            mark = " 👉 следующий" if n == nxt_idx else (f" · {p.sent_count} раз" if p.sent_count else "")
            html += f"{n + 1}. {escape(p.title)}{mark}\n"
    else:
        html += "пусто, добавь пост ➕\n"
    rows: Rows = [[b(f"{n + 1}. {p.title}", f"a:abp:{p.id}")] for n, p in enumerate(posts)]
    rows += [
        [b("➕ Пост", "x:abadd", "success")],
        [b(f"⏱ Каждые: {_hours_text(auto.hours)}", "a:abint"), b("👥 Кому", "a:bcwho:auto")],
        [b("🌙 Тихие часы", "a:abq"), b("🚀 Отправить сейчас", "x:abgo")],
        [b("⏸ Пауза", "x:abrun", "danger") if auto.on else b("▶️ Запустить", "x:abrun", "success")],
        back_btn("a:bc"),
    ]
    return html, rows


@action("abadd", "broadcast")
async def act_autobc_add(ctx: Ctx):
    return await ctx.ask("abadd", "➕ Перешли или отправь пост для авторассылки. Кнопки из пересланного поста "
                                  "подтянутся сами.", "a:abc")


@on_input("abadd", "broadcast")
async def in_autobc_add(ctx: Ctx, message: Message):
    post = await _read_post(ctx, message)
    title = (post["plain"].strip().splitlines() or ["Пост"])[0][:40] or "Пост"
    pos = await ctx.app.db.fetchval("SELECT COALESCE(MAX(position), 0) + 1 FROM autoposts") or 1
    await ctx.app.db.execute(
        "INSERT INTO autoposts(title, html, media_id, buttons, position, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (title, post["html"], post["media_id"], json.dumps(post["buttons"], ensure_ascii=False), pos, now()))
    ctx.notice = f"✅ Пост добавлен: {escape(title)}"
    return "a:abc"


async def _autopost(ctx: Ctx, post_id: str):
    return next((p for p in await ctx.app.autobc.posts() if str(p.id) == post_id), None)


@view("abp", "broadcast")
async def view_autopost(ctx: Ctx, post_id: str) -> ViewResult:
    p = await _autopost(ctx, post_id)
    if p is None:
        return await view_autobc(ctx)
    html = (f"📝 <b>{escape(p.title)}</b>\n━━━━━━━━━━━━━━\nОтправлен: <b>{p.sent_count}</b> раз"
            + (f", последний {_when(ctx, p.last_sent_at)}" if p.last_sent_at else "")
            + f"\n<i>{escape(html_to_plain(p.html)[:120])}</i>")
    rows: Rows = [
        [b("👀 Предпросмотр", f"x:abprev:{p.id}"), b("↪️ Заменить", f"x:abrep:{p.id}")],
        [b("⬆️ Выше", f"x:abmv:{p.id}:-1"), b("⬇️ Ниже", f"x:abmv:{p.id}:1")],
        [b("🗑 Удалить", f"x:abdel:{p.id}", "danger")],
        back_btn("a:abc"),
    ]
    return html, rows


@action("abprev", "broadcast")
async def act_autopost_preview(ctx: Ctx, post_id: str):
    p = await _autopost(ctx, post_id)
    if p is not None:
        await ctx.app.broadcaster.send(ctx.app.bot, ctx.chat_id, p.content(preview=True))
        await ctx.toast("👇 Так увидят люди")
    return None


@action("abrep", "broadcast")
async def act_autopost_replace(ctx: Ctx, post_id: str):
    return await ctx.ask("abrep", "↪️ Перешли или отправь новый вариант поста.", f"a:abp:{post_id}", post_id)


@on_input("abrep", "broadcast")
async def in_autopost_replace(ctx: Ctx, message: Message, post_id: str):
    post = await _read_post(ctx, message)
    await ctx.app.db.execute("UPDATE autoposts SET html = ?, media_id = ?, buttons = ? WHERE id = ?",
                             (post["html"], post["media_id"], json.dumps(post["buttons"], ensure_ascii=False),
                              int(post_id)))
    ctx.notice = "✅ Пост заменён"
    return f"a:abp:{post_id}"


@action("abmv", "broadcast")
async def act_autopost_move(ctx: Ctx, post_id: str, delta: str):
    posts = await ctx.app.autobc.posts()
    ids = [p.id for p in posts]
    if int(post_id) in ids:
        i = ids.index(int(post_id))
        j = min(max(i + int(delta), 0), len(ids) - 1)
        ids.insert(j, ids.pop(i))
        await ctx.app.db.executemany("UPDATE autoposts SET position = ? WHERE id = ?",
                                     [(n, pid) for n, pid in enumerate(ids)])
    return f"a:abp:{post_id}"


@action("abdel", "broadcast")
async def act_autopost_delete(ctx: Ctx, post_id: str):
    await ctx.app.db.execute("DELETE FROM autoposts WHERE id = ?", (int(post_id),))
    ctx.notice = "🗑 Пост удалён"
    return "a:abc"


@view("abint", "broadcast")
async def view_autobc_interval(ctx: Ctx) -> ViewResult:
    cur = ctx.app.autobc.hours
    btns = [b(("✅ " if cur == h else "") + _hours_text(h), f"x:abint:{h}", "success" if cur == h else None)
            for h in INTERVALS]
    rows: Rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    rows.append([b("✍️ Своё", "x:abintin")])
    rows.append(back_btn("a:abc"))
    return "⏱ <b>Как часто</b>\nЧаще раза в сутки опасно: люди жалуются, бота банят", rows


@action("abint", "broadcast")
async def act_autobc_interval(ctx: Ctx, hours: str):
    await ctx.app.set_setting("autobc_hours", max(MIN_HOURS, int(hours)))
    return "a:abc"


@action("abintin", "broadcast")
async def act_autobc_interval_input(ctx: Ctx):
    return await ctx.ask("abintin", f"⏱ Раз в сколько часов? От {MIN_HOURS} до 720.", "a:abint")


@on_input("abintin", "broadcast")
async def in_autobc_interval(ctx: Ctx, message: Message):
    text = (message.text or "").strip()
    if not text.isdigit() or not MIN_HOURS <= int(text) <= 720:
        raise InputError(f"Нужно число от {MIN_HOURS} до 720.")
    await ctx.app.set_setting("autobc_hours", int(text))
    return "a:abc"


@view("abq", "broadcast")
async def view_autobc_quiet(ctx: Ctx) -> ViewResult:
    cur = ctx.app.store.setting("autobc_quiet", None)
    cur = tuple(cur) if cur else None
    rows: Rows = []
    for q in QUIET:
        label = "Нет тихих часов" if q is None else f"{q[0]:02d}:00 - {q[1]:02d}:00"
        rows.append([b(("✅ " if cur == q else "") + label, f"x:abq:{'off' if q is None else f'{q[0]}-{q[1]}'}",
                       "success" if cur == q else None)])
    rows.append([b("✍️ Своё", "x:abqin")])
    rows.append(back_btn("a:abc"))
    return "🌙 <b>Тихие часы</b>\nВ это время рассылка не уходит, ждёт до утра", rows


def _parse_quiet(text: str):
    parts = text.replace(":00", "").replace(" ", "").split("-")
    if len(parts) != 2 or not all(x.isdigit() and 0 <= int(x) <= 23 for x in parts) or parts[0] == parts[1]:
        return None
    return [int(parts[0]), int(parts[1])]


@action("abq", "broadcast")
async def act_autobc_quiet(ctx: Ctx, value: str):
    await ctx.app.set_setting("autobc_quiet", None if value == "off" else _parse_quiet(value))
    return "a:abc"


@action("abqin", "broadcast")
async def act_autobc_quiet_input(ctx: Ctx):
    return await ctx.ask("abqin", "🌙 Пришли часы через тире, например <code>23-9</code>", "a:abq")


@on_input("abqin", "broadcast")
async def in_autobc_quiet(ctx: Ctx, message: Message):
    q = _parse_quiet(message.text or "")
    if q is None:
        raise InputError("Пример: 23-9")
    await ctx.app.set_setting("autobc_quiet", q)
    return "a:abc"


@action("abrun", "broadcast")
async def act_autobc_run(ctx: Ctx):
    auto = ctx.app.autobc
    if not auto.on and not await auto.posts():
        await ctx.toast("Сначала добавь хотя бы один пост", alert=True)
        return "a:abc"
    on = 0 if auto.on else 1
    await ctx.app.set_setting("autobc_on", on)
    if on and int(ctx.app.store.setting("autobc_next", 0)) < now():
        await ctx.app.set_setting("autobc_next", now() + 60)  # первая уйдёт через минуту
    await ctx.log("autobc." + ("on" if on else "off"), "")
    ctx.notice = "▶️ Авторассылка запущена, первая уйдёт через минуту" if on else "⏸ Авторассылка на паузе"
    return "a:abc"


@action("abgo", "broadcast")
async def act_autobc_now(ctx: Ctx):
    if ctx.app.broadcaster.running:
        await ctx.toast("Сейчас уже идёт рассылка, дождись её конца", alert=True)
        return "a:abc"
    n = await ctx.app.autobc.send_now(ctx.user_id)
    ctx.notice = f"🚀 Отправляю {n} людям" if n else "Нечего отправлять, добавь пост"
    return "a:bc" if n else "a:abc"
