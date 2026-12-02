"""Админка: реклама. Переслал пост или собрал в боте → ▶️ Запустить. Остальное по желанию."""
import json
import re
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram.types import Message

from ...richtext import html_to_plain, message_html, parse_contacts
from ...services.ads import freq_text
from ...store import PLACEMENTS, now
from .core import (
    Ctx, InputError, Rows, ViewResult, action, b, back_btn, fmt_date, has_media, on_input, premium_notice, preview,
    save_media, style_name, view,
)

STATUS = {"active": "▶️ идёт", "paused": "⏸ на паузе", "draft": "📝 черновик", "finished": "🏁 завершена"}
LIMITS = [0, 1000, 3000, 5000, 10000, 25000, 50000, 100000]
DAYS = [0, 1, 3, 7, 14, 30]
FREQS = [0, 1, 3, 6, 12, 24, -1]
GAPS = [0, 5, 10, 30, 60, 180]


def limit_text(n: int) -> str:
    return "без лимита" if not n else f"{n:,}".replace(",", " ")


async def _ad(ctx: Ctx, ad_id: str):
    return await ctx.app.db.fetchone("SELECT * FROM ads WHERE id = ?", (int(ad_id),)) if ad_id.isdigit() else None


# ---------- список ----------
DELETES = [0, 1, 5, 10, 30, 60, 1440]


def del_text(m: int) -> str:
    if not m:
        return "не удалять"
    return f"{m // 1440} дн" if m >= 1440 and m % 1440 == 0 else f"{m // 60} ч" if m >= 60 and m % 60 == 0 else f"{m} мин"


@view("ads", "ads")
async def view_ads(ctx: Ctx) -> ViewResult:
    app = ctx.app
    await app.ads.flush()
    rows_db = await app.db.fetchall(
        "SELECT id, title, status, views FROM ads WHERE status != 'finished' OR finished_at > ? "
        "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'paused' THEN 1 WHEN 'draft' THEN 2 ELSE 3 END, id DESC "
        "LIMIT 30", (now() - 30 * 86400,))
    today = await app.db.fetchone("SELECT COALESCE(SUM(views), 0) AS v, COALESCE(SUM(uniques), 0) AS u "
                                  "FROM ad_daily WHERE day = ?", (app.ads.day(),))
    s = app.store.setting
    on, rot, gap = s("ads_enabled", 1), s("ads_rotation", 1), int(s("ad_gap_minutes", 10))
    rows: Rows = [[b(f"{STATUS[r['status']].split()[0]} {r['title']} · {r['views']}", f"a:ad:{r['id']}")]
                  for r in rows_db]
    rows += [
        [b("➕ Новая реклама", "x:adnew", "success")],
        [b(f"🔁 По кругу: {'вкл' if rot else 'выкл'}", "x:adrot"),
         b(f"⏳ Пауза: {f'{gap} мин' if gap else 'нет'}", "a:adset")],
        [b(f"🏠 После /start: {_start_text(s)}", "a:adst")],
        [b(f"{'🟢 Реклама включена' if on else '🔴 Реклама выключена'}", "x:adsw")],
        back_btn("a:home"),
    ]
    html = ("📢 <b>Реклама</b>\n━━━━━━━━━━━━━━\n"
            f"👁 Сегодня: <b>{today['v']}</b> показов · <b>{today['u']}</b> людей")
    if not on:
        html += "\n🔴 Сейчас никому не показывается"
    return html, rows


START_DELAYS = [0, 3, 5, 10, 30, 60]


def _delay_text(sec: int) -> str:
    return "сразу" if not sec else f"{sec // 60} мин" if sec >= 60 else f"{sec} сек"


def _start_text(s) -> str:
    if s("ad_start_pos", "after") == "before":
        return "перед стартовым"
    return f"после, {_delay_text(int(s('ad_start_delay', 0)))}"


@view("adst", "ads")
async def view_ad_start(ctx: Ctx) -> ViewResult:
    s = ctx.app.store.setting
    pos, delay = s("ad_start_pos", "after"), int(s("ad_start_delay", 0))
    rows: Rows = [[b(("✅ " if pos == "before" else "") + "⬆️ Перед стартовым", "x:adstp:before",
                     "success" if pos == "before" else None),
                   b(("✅ " if pos == "after" else "") + "⬇️ После стартового", "x:adstp:after",
                     "success" if pos == "after" else None)]]
    if pos == "after":
        btns = [b(("✅ " if delay == d else "") + _delay_text(d).capitalize(), f"x:adstd:{d}",
                  "success" if delay == d else None) for d in START_DELAYS]
        rows += [btns[i:i + 3] for i in range(0, len(btns), 3)]
    rows.append(back_btn("a:ads"))
    html = ("🏠 <b>Реклама после /start</b>\n━━━━━━━━━━━━━━\n"
            "⬆️ Перед: реклама приходит сразу, стартовое сообщение под ней\n"
            "⬇️ После: сначала стартовое, реклама следом, сразу или через паузу")
    return html, rows


@action("adstp", "ads")
async def act_ad_start_pos(ctx: Ctx, pos: str):
    await ctx.app.set_setting("ad_start_pos", "before" if pos == "before" else "after")
    return "a:adst"


@action("adstd", "ads")
async def act_ad_start_delay(ctx: Ctx, sec: str):
    await ctx.app.set_setting("ad_start_delay", int(sec) if int(sec) in START_DELAYS else 0)
    return "a:adst"


@view("adset", "ads")
async def view_ad_settings(ctx: Ctx) -> ViewResult:
    gap = int(ctx.app.store.setting("ad_gap_minutes", 10))
    btns = [b(("✅ " if gap == g else "") + (f"{g} мин" if g else "без паузы"), f"x:adgap:{g}") for g in GAPS]
    rows: Rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    rows.append(back_btn("a:ads"))
    return ("⏳ <b>Пауза между рекламами</b>\nОдин человек увидит не больше одной рекламы за это время, "
            "даже если их много"), rows


@action("adsw", "ads")
async def act_ads_switch(ctx: Ctx):
    await ctx.app.set_setting("ads_enabled", 0 if ctx.app.store.setting("ads_enabled", 1) else 1)
    return "a:ads"


@action("adrot", "ads")
async def act_ads_rotation(ctx: Ctx):
    await ctx.app.set_setting("ads_rotation", 0 if ctx.app.store.setting("ads_rotation", 1) else 1)
    return "a:ads"


@action("adgap", "ads")
async def act_ads_gap(ctx: Ctx, minutes: str):
    await ctx.app.set_setting("ad_gap_minutes", int(minutes))
    return "a:ads"


# ---------- создание ----------
POST_HELP = ("📝 <b>Перешли сюда рекламный пост</b> (из канала или от рекламодателя) или отправь его сам: "
             "текст, фото, GIF или видео с подписью. Форматирование и премиум-эмодзи сохранятся.\n\n"
             "Кнопки-ссылки из пересланного поста подтянутся сами. Добавить или поменять их можно потом.")


@action("adnew", "ads")
async def act_ad_new(ctx: Ctx):
    """Новая реклама: перешли готовый пост сразу сюда или собери в боте."""
    html, rows = await ctx.ask("adpost", "➕ <b>Новая реклама</b>\n\n↪️ Перешли сюда готовый пост, кнопки и "
                                         "премиум-эмодзи сохранятся\nили собери пост в боте 👇", "a:ads", "new")
    return html, [[b("🛠 Собрать в боте", "x:adbuild", "primary")]] + rows


@action("adbuild", "ads")
async def act_ad_build(ctx: Ctx):
    new_id = await ctx.app.db.execute("INSERT INTO ads(title, created_at) VALUES ('Новая реклама', ?)", (now(),))
    await ctx.reload()
    return f"a:adb:{new_id}"


@action("adpost", "ads")
async def act_ad_post(ctx: Ctx, ad_id: str):
    return await ctx.ask("adpost", POST_HELP, f"a:adb:{ad_id}", ad_id)


def _post_buttons(message: Message) -> list[list]:
    kb = message.reply_markup
    out = []
    for row in (kb.inline_keyboard if kb else []):
        for btn in row:
            if btn.url:
                out.append([btn.text, btn.url, btn.icon_custom_emoji_id, btn.style])
    return out


@on_input("adpost", "ads")
async def in_ad_post(ctx: Ctx, message: Message, ad_id: str):
    html, plain = message_html(message)
    media_id = await save_media(ctx, message) if has_media(message) else None
    if not plain and media_id is None:
        raise InputError("Пришли текст или картинку/видео с подписью.")
    if media_id and len(plain) > 1024:
        raise InputError("С картинкой текст не длиннее 1024 символов.")
    buttons = _post_buttons(message)
    db = ctx.app.db
    if ad_id == "new":
        title = (plain.strip().splitlines() or ["Реклама"])[0][:40] or "Реклама"
        new_id = await db.execute(
            "INSERT INTO ads(title, html, media_id, buttons, created_at) VALUES (?, ?, ?, ?, ?)",
            (title, html, media_id, json.dumps(buttons, ensure_ascii=False), now()))
        await ctx.reload()
        await ctx.log("ad.create", title)
        ctx.notice = "✅ Реклама создана. Проверь 👀 Предпросмотр и жми ▶️ Запустить" + await premium_notice(ctx, message)
        return f"a:ad:{new_id}"
    fields = {"html": html, "media_id": media_id}
    if buttons:
        fields["buttons"] = json.dumps(buttons, ensure_ascii=False)
    cols = ", ".join(f"{k} = ?" for k in fields)
    await db.execute(f"UPDATE ads SET {cols} WHERE id = ?", (*fields.values(), int(ad_id)))
    await ctx.reload()
    ctx.notice = "✅ Пост обновлён" + await premium_notice(ctx, message)
    return f"a:adb:{ad_id}"


# ---------- карточка ----------
@view("ad", "ads")
async def view_ad(ctx: Ctx, ad_id: str) -> ViewResult:
    await ctx.app.ads.flush()
    ad = await _ad(ctx, ad_id)
    if ad is None:
        return await view_ads(ctx)
    tz = int(ctx.app.store.setting("tz_offset", 3))
    places = [PLACEMENTS[p].lower() for p in PLACEMENTS if p in set(filter(None, ad["placements"].split(",")))]
    k = ad["id"]
    html = (f"📢 <b>{escape(ad['title'])}</b> · {STATUS[ad['status']]}\n━━━━━━━━━━━━━━\n"
            f"👁 <b>{ad['views']}</b> из {limit_text(ad['max_views'])} · людей <b>{ad['uniques']}</b>\n"
            f"📍 {', '.join(places).capitalize() if places else '⚠️ нигде'}\n"
            f"📅 До {fmt_date(ad['ends_at'], tz)[:5] if ad['ends_at'] else '∞'} · 🔁 {freq_text(ad['freq_hours'])} "
            f"· 🗑 {del_text(ad['delete_after'])}")
    if ad["status"] == "finished" and ad["finish_reason"]:
        html += f"\n🏁 {escape(ad['finish_reason'])}"
    if ad["status"] == "active":
        run = b("⏸ Остановить", f"x:adrun:{k}:pause", "danger")
    elif ad["status"] == "finished":
        run = b("🔄 Запустить снова", f"x:adrun:{k}:start", "success")
    else:
        run = b("▶️ Запустить", f"x:adrun:{k}:start", "success")
    rows: Rows = [
        [b("📍 Где показывать", f"a:adwh:{k}"), b(f"🗑 Удалять: {del_text(ad['delete_after'])}", f"a:addl:{k}")],
        [b(f"🔁 {freq_text(ad['freq_hours']).capitalize()}", f"a:adfreq:{k}"), b("👁 Лимит", f"a:adlim:{k}")],
        [b("📅 Срок", f"a:adend:{k}"), b("📊 Отчёт", f"a:adrep:{k}")],
        [b("✏️ Пост", f"a:adb:{k}"), b("👀 Предпросмотр", f"x:adprev:{k}")],
        [run],
        back_btn("a:ads"),
    ]
    return html, rows


@view("adwh", "ads")
async def view_ad_where(ctx: Ctx, ad_id: str) -> ViewResult:
    ad = await _ad(ctx, ad_id)
    if ad is None:
        return await view_ads(ctx)
    places = set(filter(None, ad["placements"].split(",")))
    rows: Rows = [[b(("✅ " if p in places else "▫️ ") + name, f"x:adpl:{ad['id']}:{p}", "success" if p in places else None)]
                  for p, name in PLACEMENTS.items()]
    rows.append([b("◀️ Готово", f"a:ad:{ad['id']}")])
    return "📍 <b>Где показывать</b>\nНажми, чтобы включить или выключить", rows


@view("addl", "ads")
async def view_ad_autodelete(ctx: Ctx, ad_id: str) -> ViewResult:
    ad = await _ad(ctx, ad_id)
    if ad is None:
        return await view_ads(ctx)
    btns = [b(("✅ " if ad["delete_after"] == m else "") + del_text(m).capitalize(), f"x:adset1:{ad_id}:delete_after:{m}",
              "success" if ad["delete_after"] == m else None) for m in DELETES]
    rows: Rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    rows.append([b("✍️ Своё", f"x:adin:{ad_id}:delete_after")])
    rows.append(back_btn(f"a:ad:{ad_id}"))
    return "🗑 <b>Через сколько удалять рекламу</b>\nУ человека в чате она сама исчезнет", rows


# ---------- пост: собрать в боте или переслать ----------
@view("adb", "ads")
async def view_ad_builder(ctx: Ctx, ad_id: str) -> ViewResult:
    ad = await _ad(ctx, ad_id)
    if ad is None:
        return await view_ads(ctx)
    k = ad["id"]
    buttons = json.loads(ad["buttons"])
    m = ctx.app.media.get(ad["media_id"])
    kinds = {"photo": "фото", "animation": "GIF", "video": "видео"}
    color = buttons[0][3] if buttons and len(buttons[0]) > 3 else None
    html = (f"🛠 <b>Пост рекламы</b> · {escape(ad['title'])}\n━━━━━━━━━━━━━━\n"
            f"🖼 Медиа: <b>{kinds.get(m.kind, m.kind) if m else 'нет'}</b>\n"
            f"📝 Текст: <i>{preview(ad['html'], 80) if ad['html'] else 'нет'}</i>\n"
            f"🔘 Кнопки: <b>{len(buttons)}</b>" + (f" · {escape(buttons[0][0])}" if buttons else ""))
    rows: Rows = [
        [b("🖼 Медиа", f"x:admed:{k}"), b("📝 Текст", f"x:adtxt:{k}")],
        [b("🔘 Кнопки", f"x:adbtn:{k}"), b("👀 Предпросмотр", f"x:adprev:{k}")],
        [b("↪️ Переслать пост", f"x:adpost:{k}"), b(f"🎨 Цвет: {style_name(color)}", f"x:adcol:{k}:m", color)],
        [b("✏️ Название", f"x:adttl:{k}"), b("📑 Копия", f"x:adcopy:{k}")],
        [b("🗑 Удалить", f"a:addel:{k}", "danger"), b("✅ Готово", f"a:ad:{k}", "success")],
    ]
    return html, rows


@view("admore", "ads")
async def view_ad_more(ctx: Ctx, ad_id: str) -> ViewResult:
    return await view_ad_builder(ctx, ad_id)


@action("adtxt", "ads")
async def act_ad_text(ctx: Ctx, ad_id: str):
    return await ctx.ask("adtxt", "📝 Пришли текст рекламы. Жирный, ссылки и премиум-эмодзи сохранятся. "
                                  "Отправь <code>-</code>, чтобы убрать текст.", f"a:adb:{ad_id}", ad_id)


@on_input("adtxt", "ads")
async def in_ad_text(ctx: Ctx, message: Message, ad_id: str):
    ad = await _ad(ctx, ad_id)
    if ad is None:
        return "a:ads"
    if (message.text or "").strip() == "-":
        html = ""
    else:
        html, plain = message_html(message)
        if not plain:
            raise InputError("Нужен текст.")
        if ad["media_id"] and len(plain) > 1024:
            raise InputError("С медиа текст не длиннее 1024 символов.")
    title = ad["title"]
    if title == "Новая реклама" and html:
        title = (html_to_plain(html).strip().splitlines() or [title])[0][:40] or title
    await ctx.app.db.execute("UPDATE ads SET html = ?, title = ? WHERE id = ?", (html, title, ad["id"]))
    await ctx.reload()
    ctx.notice = "✅ Текст сохранён" + await premium_notice(ctx, message)
    return f"a:adb:{ad_id}"


@action("admed", "ads")
async def act_ad_media(ctx: Ctx, ad_id: str):
    return await ctx.ask("admed", "🖼 Пришли фото, GIF или видео. Отправь <code>-</code>, чтобы убрать медиа.",
                         f"a:adb:{ad_id}", ad_id)


@on_input("admed", "ads")
async def in_ad_media(ctx: Ctx, message: Message, ad_id: str):
    if (message.text or "").strip() == "-":
        media_id = None
    elif has_media(message):
        media_id = await save_media(ctx, message)
    else:
        raise InputError("Нужно фото, GIF или видео.")
    await ctx.app.db.execute("UPDATE ads SET media_id = ? WHERE id = ?", (media_id, int(ad_id)))
    await ctx.reload()
    ctx.notice = "✅ Медиа сохранено" if media_id else "✅ Медиа убрано"
    return f"a:adb:{ad_id}"


@action("adrun", "ads")
async def act_ad_run(ctx: Ctx, ad_id: str, what: str):
    ad = await _ad(ctx, ad_id)
    if ad is None:
        return "a:ads"
    if what == "pause":
        await ctx.app.db.execute("UPDATE ads SET status = 'paused' WHERE id = ?", (ad["id"],))
        await ctx.reload()
        await ctx.log("ad.pause", ad["title"])
        return f"a:ad:{ad_id}"
    if not ad["html"] and not ad["media_id"]:
        await ctx.toast("Пост пустой. Нажми ✏️ Пост и добавь текст или медиа", alert=True)
        return f"a:ad:{ad_id}"
    if not ad["placements"]:
        await ctx.toast("Сначала отметь 📍 где показывать", alert=True)
        return f"a:ad:{ad_id}"
    if ad["max_views"] and ad["views"] >= ad["max_views"]:
        await ctx.toast("Лимит показов уже набран. Увеличь лимит или сделай копию", alert=True)
        return f"a:ad:{ad_id}"
    if ad["ends_at"] and ad["ends_at"] <= now():
        await ctx.toast("Срок уже прошёл, поменяй срок", alert=True)
        return f"a:ad:{ad_id}"
    await ctx.app.ads.start(ad["id"])
    await ctx.log("ad.start", ad["title"])
    if not ctx.app.store.setting("ads_enabled", 1):
        ctx.notice = "▶️ Запущена, но реклама выключена в настройках. Включи её там"
    else:
        ctx.notice = "▶️ Реклама запущена"
    return f"a:ad:{ad_id}"


@action("adprev", "ads")
async def act_ad_preview(ctx: Ctx, ad_id: str):
    ad = ctx.app.store.ads.get(int(ad_id))
    if ad is None:
        return "a:ads"
    await ctx.app.ads.send(ad, ctx.chat_id, preview=True)
    await ctx.toast("👇 Так её увидят люди")
    return None


@action("adpl", "ads")
async def act_ad_place(ctx: Ctx, ad_id: str, place: str):
    ad = await _ad(ctx, ad_id)
    if ad is None or place not in PLACEMENTS:
        return "a:ads"
    places = set(filter(None, ad["placements"].split(",")))
    places.symmetric_difference_update({place})
    await ctx.app.db.execute("UPDATE ads SET placements = ? WHERE id = ?", (",".join(sorted(places)), ad["id"]))
    await ctx.reload()
    return f"a:adwh:{ad_id}"


def _presets(values: list[int], current: int, cb: str, label) -> Rows:
    btns = [b(("✅ " if current == v else "") + label(v), f"{cb}:{v}", "success" if current == v else None)
            for v in values]
    return [btns[i:i + 2] for i in range(0, len(btns), 2)]


@view("adlim", "ads")
async def view_ad_limit(ctx: Ctx, ad_id: str) -> ViewResult:
    ad = await _ad(ctx, ad_id)
    rows = _presets(LIMITS, ad["max_views"], f"x:adset1:{ad_id}:max_views", limit_text)
    rows.append([b("✍️ Своё число", f"x:adin:{ad_id}:max_views")])
    rows.append(back_btn(f"a:ad:{ad_id}"))
    return "👁 <b>Лимит показов</b>\nНаберётся, и реклама остановится сама и пришлёт отчёт", rows


@view("adfreq", "ads")
async def view_ad_freq(ctx: Ctx, ad_id: str) -> ViewResult:
    ad = await _ad(ctx, ad_id)
    rows = _presets(FREQS, ad["freq_hours"], f"x:adset1:{ad_id}:freq_hours", lambda v: freq_text(v).capitalize())
    rows.append(back_btn(f"a:ad:{ad_id}"))
    return ("🔁 <b>Как часто показывать одному человеку</b>\n"
            "Один раз: каждый увидит рекламу только однажды"), rows


@view("adend", "ads")
async def view_ad_end(ctx: Ctx, ad_id: str) -> ViewResult:
    rows = _presets(DAYS, -99, f"x:adend:{ad_id}", lambda d: f"{d} дн" if d else "без срока")
    rows.append([b("✍️ Своя дата", f"x:adin:{ad_id}:ends_at")])
    rows.append(back_btn(f"a:ad:{ad_id}"))
    return "📅 <b>До какого момента показывать</b>\nСрок считается от текущего момента.", rows


FIELDS = {"max_views", "freq_hours", "ends_at", "delete_after"}


@action("adset1", "ads")
async def act_ad_set(ctx: Ctx, ad_id: str, field: str, value: str):
    if field not in FIELDS:
        return f"a:ad:{ad_id}"
    await ctx.app.db.execute(f"UPDATE ads SET {field} = ? WHERE id = ?", (int(value), int(ad_id)))
    await ctx.reload()
    return f"a:ad:{ad_id}"


@action("adend", "ads")
async def act_ad_end(ctx: Ctx, ad_id: str, days: str):
    ends = now() + int(days) * 86400 if int(days) else None
    await ctx.app.db.execute("UPDATE ads SET ends_at = ? WHERE id = ?", (ends, int(ad_id)))
    await ctx.reload()
    return f"a:ad:{ad_id}"


@action("adin", "ads")
async def act_ad_input(ctx: Ctx, ad_id: str, field: str):
    prompt = {
        "max_views": "Сколько показов? Пришли число (0 это без лимита)",
        "ends_at": "До какой даты показывать? Пришли дату <code>31.12</code> или <code>31.12.2026 18:00</code>, "
                   "либо число дней от сегодня.",
        "delete_after": "Через сколько минут удалять? Пришли число (0 это не удалять, максимум 2880)",
    }[field]
    return await ctx.ask("adin", prompt, f"a:ad:{ad_id}", ad_id, field)


@on_input("adin", "ads")
async def in_ad_input(ctx: Ctx, message: Message, ad_id: str, field: str):
    text = (message.text or "").strip()
    if field in ("max_views", "delete_after"):
        if not text.isdigit() or (field == "delete_after" and int(text) > 2880):
            raise InputError("Нужно целое число" + (" до 2880" if field == "delete_after" else "") + ".")
        value: int | None = int(text)
    else:
        value = parse_when(text, int(ctx.app.store.setting("tz_offset", 3)))
        if value is None or value <= now():
            raise InputError("Не понял дату или она уже прошла. Пример: 31.12 18:00")
    await ctx.app.db.execute(f"UPDATE ads SET {field} = ? WHERE id = ?", (value, int(ad_id)))
    await ctx.reload()
    ctx.notice = "✅ Сохранено"
    return f"a:ad:{ad_id}"


def parse_when(text: str, tz: int) -> int | None:
    if text.isdigit():
        return now() + int(text) * 86400
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?(?:\s+(\d{1,2}):(\d{2}))?", text)
    if not m:
        return None
    zone = timezone(timedelta(hours=tz))
    today = datetime.now(zone)
    year = int(m[3]) if m[3] else today.year
    if year < 100:
        year += 2000
    try:
        dt = datetime(year, int(m[2]), int(m[1]), int(m[4] or 23), int(m[5] or 59), tzinfo=zone)
    except ValueError:
        return None
    if not m[3] and dt < today:
        dt = dt.replace(year=year + 1)
    return int(dt.timestamp())


@action("adbtn", "ads")
async def act_ad_buttons(ctx: Ctx, ad_id: str):
    return await ctx.ask(
        "adbtn",
        "🔘 <b>Кнопки рекламы</b>\nКаждая кнопка с новой строки:\n"
        "<code>Перейти в канал | https://t.me/channel</code>\n<code>Сайт | https://site.com</code>\n\n"
        "Премиум-эмодзи в строке станет иконкой кнопки. Отправь <code>-</code>, чтобы убрать все кнопки.",
        f"a:adb:{ad_id}", ad_id)


@on_input("adbtn", "ads")
async def in_ad_buttons(ctx: Ctx, message: Message, ad_id: str):
    if (message.text or "").strip() == "-":
        buttons: list[list] = []
    else:
        parsed, errors = parse_contacts(message)
        if errors:
            raise InputError("; ".join(errors[:3]))
        if not parsed:
            raise InputError("Нет ни одной кнопки.")
        buttons = [[label, url, icon, None] for label, url, icon in parsed]
    await ctx.app.db.execute("UPDATE ads SET buttons = ? WHERE id = ?",
                             (json.dumps(buttons, ensure_ascii=False), int(ad_id)))
    await ctx.reload()
    ctx.notice = f"✅ Кнопок: {len(buttons)}"
    return f"a:adb:{ad_id}"


@action("adcol", "ads")
async def act_ad_color(ctx: Ctx, ad_id: str, back: str = ""):
    """Цвет всех кнопок рекламы: обычная → синяя → зелёная → красная."""
    from ...store import STYLES
    ad = await _ad(ctx, ad_id)
    if ad is None:
        return "a:ads"
    buttons = json.loads(ad["buttons"])
    if not buttons:
        await ctx.toast("Сначала добавь кнопки.", alert=True)
        return f"a:adb:{ad_id}"
    cur = buttons[0][3] if len(buttons[0]) > 3 else None
    new = STYLES[(STYLES.index(cur) + 1) % len(STYLES)] if cur in STYLES else STYLES[1]
    for btn in buttons:
        btn[2:] = [btn[2] if len(btn) > 2 else None, new]
    await ctx.app.db.execute("UPDATE ads SET buttons = ? WHERE id = ?",
                             (json.dumps(buttons, ensure_ascii=False), int(ad_id)))
    await ctx.reload()
    return f"a:adb:{ad_id}"


@action("adttl", "ads")
async def act_ad_title(ctx: Ctx, ad_id: str):
    return await ctx.ask("adttl", "✏️ Название рекламы, его видишь только ты и рекламодатель в отчёте", f"a:adb:{ad_id}", ad_id)


@on_input("adttl", "ads")
async def in_ad_title(ctx: Ctx, message: Message, ad_id: str):
    title = html_to_plain(message.text or "").strip()[:60]
    if not title:
        raise InputError("Пустое название.")
    await ctx.app.db.execute("UPDATE ads SET title = ? WHERE id = ?", (title, int(ad_id)))
    await ctx.reload()
    return f"a:adb:{ad_id}"


@action("adcopy", "ads")
async def act_ad_copy(ctx: Ctx, ad_id: str):
    new_id = await ctx.app.db.execute(
        "INSERT INTO ads(title, html, media_id, buttons, placements, max_views, freq_hours, created_at) "
        "SELECT title || ' (копия)', html, media_id, buttons, placements, max_views, freq_hours, ? FROM ads WHERE id = ?",
        (now(), int(ad_id)))
    await ctx.reload()
    ctx.notice = "📑 Копия создана со счётчиками с нуля. Настрой и запускай"
    return f"a:ad:{new_id}"


@view("adrep", "ads")
async def view_ad_report(ctx: Ctx, ad_id: str) -> ViewResult:
    html = await ctx.app.ads.report(int(ad_id))
    return html, [[b("📤 Прислать отдельным сообщением", f"x:adrepsend:{ad_id}")], back_btn(f"a:ad:{ad_id}")]


@action("adrepsend", "ads")
async def act_ad_report_send(ctx: Ctx, ad_id: str):
    await ctx.app.bot.send_message(ctx.chat_id, await ctx.app.ads.report(int(ad_id)))
    await ctx.toast("👇 Отчёт ниже, его можно переслать рекламодателю")
    return None


@view("addel", "ads")
async def view_ad_delete(ctx: Ctx, ad_id: str) -> ViewResult:
    return ("🗑 Удалить рекламу вместе со статистикой?",
            [[b("🗑 Удалить", f"x:addel:{ad_id}", "danger"), b("✖️ Отмена", f"a:adb:{ad_id}")]])


@action("addel", "ads")
async def act_ad_delete(ctx: Ctx, ad_id: str):
    k = int(ad_id)
    await ctx.app.ads.flush()
    for sql in ("DELETE FROM ads WHERE id = ?", "DELETE FROM ad_users WHERE ad_id = ?",
                "DELETE FROM ad_daily WHERE ad_id = ?"):
        await ctx.app.db.execute(sql, (k,))
    await ctx.reload()
    await ctx.log("ad.delete", ad_id)
    ctx.notice = "🗑 Реклама удалена"
    return "a:ads"
