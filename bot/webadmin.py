"""Веб-админка на сайте (/admin). Вход по логину и паролю с любого устройства или одноразовой ссылкой из бота.

Разделы: обзор и статистика, стартовое сообщение (медиа и текст отдельно), кнопки и цепочки чатов, тексты бота,
боты и банк токенов, зеркала, сайт, настройки. Все изменения сразу видны в главном боте и во всех зеркалах.
Все формы с CSRF-токеном, весь вывод экранируется, перебор пароля режется по IP.
"""
import re
import secrets
import time
from html import escape
from typing import Any

from aiohttp import web

from .layout import grid_of, move, rows_of
from .media import MediaError
from .richtext import html_error, normalize_url
from .store import STYLES, now
from .webauth import Throttle, check_password, hash_password

COOKIE = "cl_session"
SESSION_TTL = 30 * 86400
PASSWORD_USER = 0  # сессия по паролю, а не по аккаунту Telegram

CSS = """
*{box-sizing:border-box}
body{margin:0;font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#0a1220;color:#e8eef8;
-webkit-text-size-adjust:100%}
a{color:#6cb8ff;text-decoration:none}
.top{position:sticky;top:0;z-index:5;background:rgba(10,18,32,.92);backdrop-filter:blur(10px);border-bottom:1px solid #18263d}
.bar{max-width:820px;margin:0 auto;padding:12px 14px 0;display:flex;justify-content:space-between;align-items:center;gap:8px}
.brand{font-weight:800;letter-spacing:.04em}.brand small{color:#7f93b0;font-weight:500;margin-left:6px}
.nav{max-width:820px;margin:0 auto;display:flex;gap:6px;overflow-x:auto;padding:10px 14px 12px;scrollbar-width:none}
.nav::-webkit-scrollbar{display:none}
.nav a{flex:none;padding:8px 12px;border-radius:999px;background:#121e33;color:#b9c7dc;font-size:14px;font-weight:600}
.nav a.on{background:#2b8cff;color:#fff}
.wrap{max-width:820px;margin:0 auto;padding:16px 14px 80px}
h1{font-size:22px;margin:4px 0 14px}h2{font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:#7f93b0;margin:24px 2px 10px}
.box{background:#101b2e;border:1px solid #1a2a44;border-radius:16px;padding:14px;margin-bottom:10px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px;margin-bottom:10px}
.stat{background:#101b2e;border:1px solid #1a2a44;border-radius:14px;padding:12px}
.stat b{display:block;font-size:24px;line-height:1.1}.stat span{color:#7f93b0;font-size:13px}
.stat.warn{border-color:#6b3a2a;background:#20140f}
label{display:block;font-size:13px;color:#8fa3c0;margin:10px 0 5px}
input[type=text],input[type=number],input[type=password],textarea,select{width:100%;background:#0a1220;color:#e8eef8;
border:1px solid #243a5e;border-radius:10px;padding:10px 11px;font:inherit;font-size:15px}
textarea{min-height:90px;resize:vertical;font-family:ui-monospace,Menlo,monospace;font-size:13px;line-height:1.5}
input:focus,textarea:focus,select:focus{outline:none;border-color:#2b8cff}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.grow{flex:1;min-width:140px}
.chk{display:flex;gap:8px;align-items:center;font-size:15px;color:#e8eef8;margin:10px 0}
.chk input{width:18px;height:18px}
button,.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;background:#2b8cff;color:#fff;border:0;
border-radius:10px;padding:10px 16px;font:inherit;font-weight:700;font-size:15px;cursor:pointer}
button.sm,.btn.sm{padding:7px 11px;font-size:13px;border-radius:9px}
.ghost{background:#16243b;color:#c7d4e8}.danger{background:#3a1717;color:#ff9b9b}.ok-btn{background:#17402b;color:#8ff0b6}
.flash{background:#14351f;border:1px solid #1f6a3c;color:#b6f5cd;border-radius:12px;padding:11px 13px;margin-bottom:12px}
.err{background:#3a1717;border-color:#7a2c2c;color:#ffc2c2}
.muted{color:#7f93b0;font-size:13px;line-height:1.5}
.item{border-radius:16px;margin-bottom:10px;background:#101b2e;border:1px solid #1a2a44;overflow:hidden}
.item summary{list-style:none;cursor:pointer;padding:13px 14px;display:flex;align-items:center;gap:10px}
.item summary::-webkit-details-marker{display:none}
.item .body{padding:0 14px 14px}
.pill{display:inline-block;padding:3px 8px;border-radius:999px;font-size:12px;font-weight:700;background:#16243b;color:#a9b9d1}
.dot{width:12px;height:12px;border-radius:50%;flex:none;background:#3a4a63}
.st-primary,.colors span.st-primary{background:#2f6fd1}.st-success,.colors span.st-success{background:#1f9a62}.st-danger,.colors span.st-danger{background:#c2453f}
.name{font-weight:700;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.chain{margin:10px 0 4px;padding:0;list-style:none}
.chain li{display:flex;align-items:center;gap:8px;padding:8px 0;border-top:1px solid #18263d}
.chain li .t{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.inline{display:inline}
.colors{display:flex;gap:6px}.colors label{margin:0}
.colors input{display:none}
.colors span{display:inline-block;width:38px;height:38px;border-radius:10px;border:3px solid transparent;background:#3a4a63;cursor:pointer}
.colors input:checked+span{border-color:#fff}
.bars{display:flex;align-items:flex-end;gap:4px;height:110px;padding-top:6px}
.bars div{flex:1;background:#2b8cff;border-radius:5px 5px 2px 2px;min-height:2px;position:relative}
.bars div i{position:absolute;bottom:-18px;left:50%;transform:translateX(-50%);font-size:10px;color:#7f93b0;font-style:normal}
.bars-wrap{padding-bottom:20px}
table{width:100%;border-collapse:collapse;font-size:14px}
td,th{padding:8px 6px;border-top:1px solid #18263d;text-align:left}th{color:#7f93b0;font-weight:600;font-size:12px}
td.n,th.n{text-align:right;white-space:nowrap}
.preview{background:#17212b;border-radius:14px;padding:12px 14px;white-space:pre-wrap;line-height:1.45;font-size:15px}
.preview blockquote{margin:6px 0;padding-left:10px;border-left:3px solid #2b8cff}
.media img,.media video{max-width:100%;max-height:320px;border-radius:12px;display:block;margin-bottom:8px}
.login{max-width:380px;margin:12vh auto 0;padding:0 16px}
.save{position:sticky;bottom:0;padding:12px 0 4px;background:linear-gradient(transparent,#0a1220 35%)}
code{background:#0a1220;padding:2px 6px;border-radius:5px;font-size:12px}
"""

PAGES = [("", "📊 Обзор"), ("start", "📝 Старт"), ("buttons", "🔗 Кнопки"), ("texts", "🎨 Тексты"),
         ("bots", "🤖 Боты"), ("mirrors", "🪞 Зеркала"), ("site", "🌐 Сайт"), ("settings", "⚙️ Настройки")]
COLOR_NAMES = {None: "обычная", "primary": "синяя", "success": "зелёная", "danger": "красная"}
MEDIA_TYPES = {"image/jpeg": ("photo", "jpg"), "image/png": ("photo", "png"), "image/webp": ("photo", "webp"),
               "image/gif": ("animation", "gif"), "video/mp4": ("video", "mp4"), "video/quicktime": ("video", "mov")}
SAFE_TAGS = re.compile(r"&lt;(/?)(b|strong|i|em|u|ins|s|strike|del|code|pre|blockquote|tg-spoiler)&gt;")
TG_EMOJI = re.compile(r"&lt;tg-emoji emoji-id=&quot;\d+&quot;&gt;(.*?)&lt;/tg-emoji&gt;")
LINK = re.compile(r"&lt;a href=&quot;[^&]*&quot;&gt;(.*?)&lt;/a&gt;")


def preview_html(html: str) -> str:
    """Безопасный предпросмотр Telegram-HTML: всё экранируется, назад возвращаются только простые теги."""
    s = escape(html or "")
    s = TG_EMOJI.sub(r"\1", s)
    s = LINK.sub(r'<u>\1</u>', s)
    return SAFE_TAGS.sub(r"<\1\2>", s).replace("&lt;/a&gt;", "")


def num(n: int) -> str:
    return f"{n:,}".replace(",", " ")


class WebAdmin:
    def __init__(self, site) -> None:
        self.site = site
        self.app = site.app
        self.throttle = Throttle()

    # ---------- вход ----------
    def _ip(self, request: web.Request) -> str:
        # последний адрес в X-Forwarded-For дописал наш прокси (Caddy или nginx), подделать его клиент не может
        fwd = [x.strip() for x in (request.headers.get("X-Forwarded-For") or "").split(",") if x.strip()]
        return fwd[-1] if fwd else (request.remote or "?")

    async def _new_session(self, request: web.Request, user_id: int, to: str = "/admin") -> web.HTTPFound:
        session = secrets.token_urlsafe(32)
        sessions = await self.site._sessions()
        sessions[self.site.hash(session)] = [user_id, now() + SESSION_TTL]
        await self.app.set_setting("web_sessions", sessions)
        resp = web.HTTPFound(to)
        https = request.headers.get("X-Forwarded-Proto", request.scheme) == "https"
        resp.set_cookie(COOKIE, session, max_age=SESSION_TTL, httponly=True, samesite="Lax", secure=https, path="/")
        return resp

    async def login_page(self, request: web.Request) -> web.Response:
        token = request.query.get("t", "")
        if token:  # одноразовая ссылка из бота
            entry = self.site.logins.pop(token, None)
            if entry is None or entry[1] < now() or not self.app.is_owner(entry[0]):
                return self._login_form("Ссылка устарела. Войди по логину или возьми новую в боте.")
            raise await self._new_session(request, entry[0])
        if await self.site.session_user(request) is not None:
            raise web.HTTPFound("/admin")
        return self._login_form()

    async def login_post(self, request: web.Request) -> web.Response:
        ip = self._ip(request)
        if self.throttle.blocked(ip):
            return self._login_form("Слишком много попыток. Подожди 15 минут.", 429)
        form = await request.post()
        login, password = (form.get("login") or "").strip(), form.get("password") or ""
        store = self.app.store
        real, stored = store.setting("web_login", ""), store.setting("web_hash", "")
        if real and stored and secrets.compare_digest(login.lower(), real.lower()) and check_password(password, stored):
            self.throttle.ok(ip)
            await self.app.log_event(f"🌐 Вход в веб-админку по паролю (IP {escape(ip)})")
            raise await self._new_session(request, PASSWORD_USER)
        self.throttle.fail(ip)
        hint = "" if real and stored else " Логин и пароль задаются в боте: /admin → ⚙️ Настройки → 🌐 Веб-админка."
        return self._login_form("Неверный логин или пароль." + hint, 403)

    def _login_form(self, error: str = "", status: int = 200) -> web.Response:
        err = f'<div class="flash err">{escape(error)}</div>' if error else ""
        html = (f'<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" '
                f'content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'
                f'<title>Вход</title><style>{CSS}</style></head><body><div class="login">'
                f'<h1>🔐 Вход в админку</h1>{err}<form method="post" action="/admin/login" class="box">'
                '<label>Логин</label><input type="text" name="login" autocomplete="username" autocapitalize="off" required>'
                '<label>Пароль</label><input type="password" name="password" autocomplete="current-password" required>'
                '<div style="margin-top:14px"><button style="width:100%">Войти</button></div></form>'
                '<p class="muted">Можно и без пароля: в боте /admin → ⚙️ Настройки → 🌐 Веб-админка → '
                'Войти через Telegram.</p></div></body></html>')
        return web.Response(text=html, content_type="text/html", status=status, headers={"Cache-Control": "no-store"})

    async def logout(self, request: web.Request) -> web.Response:
        if await self.site.session_user(request) is not None and (await request.post()).get("csrf") == self.site.csrf(request):
            sessions = await self.site._sessions()
            sessions.pop(self.site.hash(request.cookies.get(COOKIE, "")), None)
            await self.app.set_setting("web_sessions", sessions)
        resp = web.HTTPFound("/admin/login")
        resp.del_cookie(COOKIE, path="/")
        raise resp

    # ---------- каркас ----------
    def _page(self, request: web.Request, page: str, title: str, body: str) -> web.Response:
        csrf = self.site.csrf(request)
        nav = "".join(f'<a href="/admin{"/" + k if k else ""}" class="{"on" if k == page else ""}">{t}</a>'
                      for k, t in PAGES)
        flash = ""
        if request.query.get("ok"):
            flash = f'<div class="flash">{escape(request.query["ok"][:300])}</div>'
        if request.query.get("err"):
            flash = f'<div class="flash err">{escape(request.query["err"][:300])}</div>'
        html = (f'<!doctype html><html lang="ru"><head><meta charset="utf-8">'
                f'<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'
                f'<title>{escape(title)} · админка</title><style>{CSS}</style></head><body>'
                f'<div class="top"><div class="bar"><div class="brand">CRUISE<small>админка</small></div>'
                f'<div class="row"><a href="/" class="btn sm ghost">Сайт ↗</a>'
                f'<form method="post" action="/admin/logout" class="inline"><input type="hidden" name="csrf" value="{csrf}">'
                f'<button class="sm ghost">Выйти</button></form></div></div><nav class="nav">{nav}</nav></div>'
                f'<main class="wrap"><h1>{escape(title)}</h1>{flash}{body}</main></body></html>')
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})

    def _form(self, request: web.Request, op: str, inner: str, back: str, cls: str = "", multipart: bool = False,
              **hidden: Any) -> str:
        extra = "".join(f'<input type="hidden" name="{k}" value="{escape(str(v))}">' for k, v in hidden.items())
        enc = ' enctype="multipart/form-data"' if multipart else ""
        return (f'<form method="post" action="/admin/do"{enc} class="{cls}">'
                f'<input type="hidden" name="csrf" value="{self.site.csrf(request)}">'
                f'<input type="hidden" name="op" value="{op}"><input type="hidden" name="back" value="{back}">{extra}'
                f'{inner}</form>')

    def _btn(self, request: web.Request, op: str, label: str, back: str, cls: str = "sm ghost", confirm: str = "",
             **hidden: Any) -> str:
        onclick = f' onclick="return confirm(\'{escape(confirm)}\')"' if confirm else ""
        return self._form(request, op, f'<button class="{cls}"{onclick}>{label}</button>', back, "inline", **hidden)

    async def guard(self, request: web.Request) -> None:
        if await self.site.session_user(request) is None:
            raise web.HTTPFound("/admin/login")

    # ---------- страницы ----------
    async def page(self, request: web.Request) -> web.Response:
        await self.guard(request)
        name = request.match_info.get("page", "")
        render = {"": self.p_overview, "start": self.p_start, "buttons": self.p_buttons, "texts": self.p_texts,
                  "bots": self.p_bots, "mirrors": self.p_mirrors, "site": self.p_site,
                  "settings": self.p_settings}.get(name)
        if render is None:
            raise web.HTTPNotFound()
        title, body = await render(request)
        return self._page(request, name, title, body)

    async def p_overview(self, request: web.Request) -> tuple[str, str]:
        app, db, store, t = self.app, self.app.db, self.app.store, now()
        await app.flush()
        q = db.fetchval
        users = len(app.known_users)
        new1 = await q("SELECT COUNT(*) FROM users WHERE created_at > ?", (t - 86400,))
        act1 = await q("SELECT COUNT(*) FROM users WHERE last_seen > ?", (t - 86400,))
        act7 = await q("SELECT COUNT(*) FROM users WHERE last_seen > ?", (t - 7 * 86400,))
        blocked = await q("SELECT COUNT(*) FROM users WHERE is_blocked = 1")
        iss1 = await q("SELECT COUNT(*) FROM invite_links WHERE assigned_at > ?", (t - 86400,))
        iss7 = await q("SELECT COUNT(*) FROM invite_links WHERE assigned_at > ?", (t - 7 * 86400,))
        j1 = await q("SELECT COUNT(*) FROM joins WHERE ts > ?", (t - 86400,))
        j7 = await q("SELECT COUNT(*) FROM joins WHERE ts > ?", (t - 7 * 86400,))
        spares = await q("SELECT COUNT(*) FROM bank WHERE ok = 1")
        broken = [i for i in store.items.values() if i.kind == "invite" and i.is_active and not store.item_ready(i)]

        def stat(v: Any, label: str, warn: bool = False) -> str:
            return f'<div class="stat{" warn" if warn else ""}"><b>{v}</b><span>{label}</span></div>'

        body = '<div class="stats">' + "".join([
            stat(num(users), f"людей · +{num(new1)} за сутки"),
            stat(num(act1), f"активны за сутки · {num(act7)} за неделю"),
            stat(num(iss1), f"ссылок за сутки · {num(iss7)} за неделю"),
            stat(num(j1), f"вступили за сутки · {num(j7)} за неделю"),
            stat(f"{len(store.mirrors)}", f"зеркал из {store.setting('mirror_limit', 500)}"),
            stat(spares, "токенов в банке", warn=not spares),
            stat(num(blocked), "заблокировали бота"),
            stat(len(broken), "кнопок с проблемой", warn=bool(broken)),
        ]) + "</div>"
        body += (f'<div class="box row"><span class="grow">⭐️ Главный бот: <b>@{escape(app.main_username)}</b></span>'
                 f'<a class="btn sm ghost" href="/admin/bots">Боты и токены →</a></div>')
        # вступления по дням
        days = 14
        start = t - t % 86400 - (days - 1) * 86400
        per = {r["d"]: r["n"] for r in await db.fetchall(
            "SELECT (ts - ?) / 86400 AS d, COUNT(*) AS n FROM joins WHERE ts >= ? GROUP BY d", (start, start))}
        vals = [per.get(d, 0) for d in range(days)]
        top = max(vals) or 1
        bars = "".join(f'<div style="height:{max(2, v * 100 // top)}%" title="{v}">'
                       f'<i>{time.strftime("%d", time.gmtime(start + d * 86400))}</i></div>' for d, v in enumerate(vals))
        body += f'<h2>Вступления за 14 дней</h2><div class="box bars-wrap"><div class="bars">{bars}</div></div>'
        # по кнопкам
        issued = {r["item_id"]: r["n"] for r in await db.fetchall(
            "SELECT item_id, COUNT(*) AS n FROM invite_links WHERE assigned_at > ? GROUP BY item_id", (t - 86400,))}
        joined = {r["item_id"]: r["n"] for r in await db.fetchall(
            "SELECT item_id, COUNT(*) AS n FROM joins WHERE ts > ? GROUP BY item_id", (t - 86400,))}
        joined7 = {r["item_id"]: r["n"] for r in await db.fetchall(
            "SELECT item_id, COUNT(*) AS n FROM joins WHERE ts > ? GROUP BY item_id", (t - 7 * 86400,))}
        clicks = (store.setting("site_clicks", {}) or {}).get("total", {})
        rows = "".join(
            f'<tr><td>{"⚠️ " if i in broken else ""}{escape(i.label)}</td><td class="n">{issued.get(i.id, 0)}</td>'
            f'<td class="n">{joined.get(i.id, 0)}</td><td class="n">{joined7.get(i.id, 0)}</td>'
            f'<td class="n">{clicks.get(f"i{i.id}", 0)}</td></tr>'
            for i in store.items.values() if i.kind == "invite")
        body += ('<h2>По кнопкам</h2><div class="box" style="overflow-x:auto"><table><tr><th>Кнопка</th>'
                 '<th class="n">ссылок 24ч</th><th class="n">вступ. 24ч</th><th class="n">вступ. 7д</th>'
                 f'<th class="n">с сайта</th></tr>{rows or "<tr><td colspan=5>Кнопок пока нет</td></tr>"}</table></div>')
        # зеркала
        top_m = await db.fetchall("SELECT bot_id, COUNT(*) AS n FROM user_bots GROUP BY bot_id ORDER BY n DESC LIMIT 5")
        lines = "".join(f'<tr><td>@{escape(store.mirrors[r["bot_id"]].username)}</td><td class="n">{num(r["n"])}</td></tr>'
                        for r in top_m if r["bot_id"] in store.mirrors)
        if lines:
            body += f'<h2>Самые живые зеркала</h2><div class="box"><table>{lines}</table></div>'
        return "Обзор", body

    async def p_start(self, request: web.Request) -> tuple[str, str]:
        app = self.app
        row = await app.db.fetchone("SELECT html, media_id FROM texts WHERE key = 'start'")
        html = row["html"] if row else ""
        m = app.media.get(row["media_id"]) if row else None
        back = "start"
        if m is None:
            media = '<div class="muted">Медиа нет, будет только текст.</div>'
        elif m.kind == "photo":
            media = f'<img src="/admin/media/{m.id}" alt="">'
        else:
            media = f'<video src="/admin/media/{m.id}" muted loop autoplay playsinline></video>'
        kinds = {"photo": "фото", "animation": "GIF", "video": "видео"}
        body = (f'<div class="muted">Это первое, что человек видит после /start, над кнопками меню. '
                f'Медиа и текст меняются отдельно.</div>'
                f'<h2>🖼 Медиа{f" · {kinds.get(m.kind, m.kind)}" if m else ""}</h2><div class="box media">{media}'
                + self._form(request, "start_media",
                             '<div class="row"><input class="grow" type="file" name="file" '
                             'accept="image/jpeg,image/png,image/webp,image/gif,video/mp4" required>'
                             '<button class="sm">Загрузить</button></div>'
                             '<label class="chk"><input type="checkbox" name="gif"> mp4 без звука показывать как GIF</label>'
                             '<div class="muted">Фото, GIF или видео до 20 МБ.</div>', back, multipart=True)
                + (self._btn(request, "start_nomedia", "✖️ Убрать медиа", back, "sm danger") if m else "")
                + "</div>")
        body += (f'<h2>📝 Текст</h2><div class="box"><div class="preview">{preview_html(html) or "<i>пусто</i>"}</div>'
                 + self._form(request, "start_text",
                              f'<label>Текст (Telegram HTML: &lt;b&gt;, &lt;i&gt;, &lt;u&gt;, &lt;blockquote&gt;, '
                              f'&lt;a href&gt;, &lt;tg-emoji&gt;). <code>{{имя}}</code> подставит имя человека.</label>'
                              f'<textarea name="html" style="min-height:180px">{escape(html)}</textarea>'
                              '<div class="row" style="margin-top:10px"><button>Сохранить текст</button></div>', back)
                 + '<div class="muted" style="margin-top:8px">Премиум-эмодзи проще вставлять в боте: '
                   'отправь текст с ними, и они сохранятся как есть.</div></div>')
        if app.store.setting("prev_text:start", None):
            body += self._btn(request, "start_revert", "↩️ Вернуть прошлое сообщение", back, "ghost")
        return "Стартовое сообщение", body

    async def p_buttons(self, request: web.Request) -> tuple[str, str]:
        store, back = self.app.store, "buttons"
        order = [i for row in grid_of(store.items.values()) for i in row]
        cards = []
        for item_id in order:
            i = store.items[item_id]
            status = ("⏸ выключена" if not i.is_active else "🌐 ссылка" if i.kind == "url"
                      else "🔌 нет чатов" if i.chat_id is None else "✅" if store.item_ready(i) else "⚠️ чат недоступен")
            colors = "".join(
                f'<label title="{COLOR_NAMES[st]}"><input type="radio" name="style" value="{st or "none"}"'
                f'{" checked" if i.style == st else ""}><span class="{"st-" + st if st else ""}"></span></label>'
                for st in STYLES)
            fields = (f'<label>Название</label><input type="text" name="label" value="{escape(i.label)}" maxlength="64">'
                      f'<label>Цвет</label><div class="colors">{colors}</div>')
            if i.kind == "url":
                fields += f'<label>Ссылка</label><input type="text" name="url" value="{escape(i.url or "")}">'
            else:
                fields += ('<label>Тип ссылки</label><select name="mode">'
                           + "".join(f'<option value="{k}"{" selected" if i.mode == k else ""}>{v}</option>'
                                     for k, v in (("one_time", "🔂 Одноразовая"), ("request", "📨 По заявке")))
                           + '</select>'
                           f'<label class="chk"><input type="checkbox" name="show_reserves"'
                           f'{" checked" if i.show_reserves else ""}> Резервы этой кнопки в меню</label>')
            fields += (f'<label class="chk"><input type="checkbox" name="active"{" checked" if i.is_active else ""}> '
                       'Показывать в меню</label><div class="row" style="margin-top:6px"><button class="sm">Сохранить</button></div>')
            moves = "".join(self._btn(request, "item_move", a, back, id=i.id, dir=d)
                            for a, d in (("⬅️", "left"), ("⬆️", "up"), ("⬇️", "down"), ("➡️", "right")))
            chain = ""
            if i.kind == "invite":
                lis = []
                for pos, c in enumerate(i.chain):
                    chat = store.chats.get(c)
                    title = escape(chat.title if chat else str(c))
                    ok = "" if store.chat_ready(c) else " ⚠️"
                    acts = ""
                    if pos > 0:
                        acts += self._btn(request, "chain_promote", "⭐️ основным", back, "sm ok-btn", item=i.id, chat=c)
                        acts += self._btn(request, "chain_move", "↑", back, item=i.id, chat=c, delta=-1)
                    if pos < len(i.chain) - 1:
                        acts += self._btn(request, "chain_move", "↓", back, item=i.id, chat=c, delta=1)
                    acts += self._btn(request, "chain_remove", "✕", back, "sm danger", confirm="Убрать чат из цепочки?",
                                      item=i.id, chat=c)
                    lis.append(f'<li><span class="pill">{"⭐️" if pos == 0 else pos}</span>'
                               f'<span class="t">{title}{ok}</span>{acts}</li>')
                chain = ('<h2 style="margin-top:16px">Цепочка чатов</h2><ul class="chain">'
                         + ("".join(lis) or '<li class="muted">Чатов нет. Добавляются в боте: карточка кнопки → ➕ Группа/Канал.</li>')
                         + '</ul><div class="muted">Ссылки ведут в ⭐️ основной. Снесли его, основным станет следующий.</div>')
            cards.append(
                f'<details class="item"><summary><span class="dot {"st-" + i.style if i.style else ""}"></span>'
                f'<span class="name">{escape(i.label)}</span><span class="pill">{status}</span></summary>'
                f'<div class="body">{self._form(request, "item_save", fields, back, id=i.id)}'
                f'<label>Место в меню</label><div class="row">{moves}</div>{chain}'
                f'<div style="margin-top:14px">{self._btn(request, "item_del", "🗑 Удалить кнопку", back, "sm danger", confirm="Удалить кнопку совсем?", id=i.id)}</div>'
                f'</div></details>')
        body = ('<div class="muted" style="margin-bottom:10px">Порядок как в меню у людей. Нажми на кнопку, чтобы '
                'изменить. Стрелки двигают сразу.</div>' + "".join(cards))
        body += ('<h2>Новая кнопка</h2><div class="box">' + self._form(
            request, "item_new",
            '<label>Название</label><input type="text" name="label" maxlength="64" required>'
            '<label>Ссылка (только для кнопки-ссылки, иначе пусто)</label><input type="text" name="url" placeholder="https://...">'
            '<div class="row" style="margin-top:10px"><button>Добавить</button></div>', back) + '</div>')
        return "Кнопки и чаты", body

    async def p_texts(self, request: web.Request) -> tuple[str, str]:
        from .handlers.admin.content import GROUPS, TEXTS
        rows = {r["key"]: r["html"] for r in await self.app.db.fetchall("SELECT key, html FROM texts")}
        body = '<div class="muted" style="margin-bottom:10px">Все тексты главного бота и зеркал. Стартовое сообщение в разделе 📝 Старт.</div>'
        for g, (title, keys) in GROUPS.items():
            items = []
            for k in keys:
                if k == "start" or k not in TEXTS:
                    continue
                name, desc, vars_, _ = TEXTS[k]
                hint = " ".join(f"<code>{{{v}}}</code> {escape(d)}" for v, d in vars_.items())
                items.append(f'<details class="item"><summary><span class="name">{escape(name)}</span></summary>'
                             f'<div class="body"><div class="muted">{escape(desc)} {hint}</div>'
                             + self._form(request, "text_save",
                                          f'<textarea name="html">{escape(rows.get(k, ""))}</textarea>'
                                          '<div class="row" style="margin-top:8px"><button class="sm">Сохранить</button></div>',
                                          "texts", key=k) + '</div></details>')
            if items:
                body += f"<h2>{escape(title)}</h2>" + "".join(items)
        return "Тексты бота", body

    async def p_bots(self, request: web.Request) -> tuple[str, str]:
        app, back = self.app, "bots"
        spares = await app.bank.spares()
        single = app.gen is app.main
        auto = app.store.setting("bank_auto", 1)
        body = (f'<div class="box"><div>⭐️ Главный: <b>@{escape(app.main_username)}</b> ✅</div>'
                f'<div class="muted" style="margin-top:4px">'
                + ("Генератора нет, ссылки делает главный." if single
                   else f"🔑 Генератор: @{escape(app.gen_username)} (скрыт, сидит в чатах)") + '</div></div>')
        if single:
            body += ('<div class="flash err">Отдельного генератора нет. Новый главный из банка не будет админом в чатах '
                     'и не сможет выдавать ссылки. Для автозамены нужен скрытый генератор (GEN_TOKEN).</div>')
        lis = "".join(
            f'<li><span class="pill">{n}</span><span class="t">{"✅" if s.ok else "❌"} @{escape(s.username or str(s.id))}</span>'
            + self._btn(request, "bank_promote", "⭐️ Главным", back, "sm ok-btn",
                        confirm=f"Сделать @{s.username} главным? Нынешний перестанет отвечать.", id=s.id)
            + self._btn(request, "bank_remove", "✕", back, "sm danger", confirm="Убрать из банка?", id=s.id) + "</li>"
            for n, s in enumerate(spares, 1))
        body += (f'<h2>🏦 Банк токенов · {len([s for s in spares if s.ok])} живых</h2><div class="box">'
                 '<div class="muted">Главного снесли, через пару секунд главным становится первый живой из банка. '
                 'Меню, кнопки, ссылки и реклама те же, сайт и зеркала сразу ведут на нового.</div>'
                 f'<ul class="chain">{lis or "<li class=muted>Пусто. Добавь токены ниже.</li>"}</ul>'
                 '<div class="row" style="margin-top:8px">'
                 + self._btn(request, "bank_auto", f"🔁 Автозамена: {'включена' if auto else 'выключена'}", back,
                             "sm ok-btn" if auto else "sm danger")
                 + self._btn(request, "bank_check", "🩺 Проверить все", back) + '</div></div>')
        body += ('<h2>➕ Добавить токены</h2><div class="box">' + self._form(
            request, "bank_add",
            '<label>Каждый токен с новой строки. Создаёшь в @BotFather → /newbot. В чаты добавлять не надо.</label>'
            '<textarea name="tokens" autocomplete="off" spellcheck="false" placeholder="123456:AAH..."></textarea>'
            '<div class="row" style="margin-top:8px"><button>Добавить</button></div>', back) + '</div>')
        return "Боты и токены", body

    async def p_mirrors(self, request: web.Request) -> tuple[str, str]:
        app, store, back = self.app, self.app.store, "mirrors"
        s = store.setting
        counts = {r["bot_id"]: r["n"] for r in await app.db.fetchall(
            "SELECT bot_id, COUNT(*) AS n FROM user_bots GROUP BY bot_id")}
        ms = sorted(store.mirrors.values(), key=lambda m: -counts.get(m.id, 0))
        q = (request.query.get("q") or "").strip().lstrip("@").lower()
        if q:
            ms = [m for m in ms if q in (m.username or "").lower() or q == str(m.id) or q == str(m.owner_id)]
        lis = "".join(
            f'<li><span class="t">@{escape(m.username or str(m.id))} <span class="muted">· {num(counts.get(m.id, 0))} чел.</span></span>'
            + self._btn(request, "mirror_del", "🗑", back, "sm danger", confirm=f"Удалить @{m.username}?", id=m.id) + "</li>"
            for m in ms[:100])
        body = (f'<div class="stats"><div class="stat"><b>{len(store.mirrors)}</b><span>зеркал из {s("mirror_limit", 500)}</span></div>'
                f'<div class="stat"><b>{num(sum(counts.get(m, 0) for m in store.mirrors))}</b><span>людей в зеркалах</span></div></div>')
        body += ('<h2>Настройки</h2><div class="box">' + self._form(
            request, "mirror_settings",
            f'<label class="chk"><input type="checkbox" name="enabled"{" checked" if s("mirrors_enabled", 1) else ""}> Люди могут создавать зеркала</label>'
            f'<label class="chk"><input type="checkbox" name="oneclick"{" checked" if s("mirror_oneclick", 1) else ""}> Создание в один клик</label>'
            f'<div class="row"><div class="grow"><label>Лимит зеркал</label><input type="number" name="limit" min="0" max="5000" value="{int(s("mirror_limit", 500))}"></div>'
            f'<div class="grow"><label>Удалять после тишины, дней</label><input type="number" name="idle" min="0" max="365" value="{int(s("mirror_idle_days", 15))}"></div></div>'
            f'<label>Начало имени новых зеркал</label><input type="text" name="prefix" value="{escape(s("mirror_prefix", "cruise"))}" maxlength="16">'
            '<div class="row" style="margin-top:10px"><button>Сохранить</button></div>', back) + '</div>')
        body += (f'<h2>Список</h2><form method="get" class="row" style="margin-bottom:10px">'
                 f'<input class="grow" type="text" name="q" value="{escape(q)}" placeholder="@username, ID бота или владельца">'
                 f'<button class="sm ghost">Найти</button></form>'
                 f'<div class="box"><ul class="chain">{lis or "<li class=muted>Зеркал нет</li>"}</ul></div>')
        return "Зеркала", body

    async def p_site(self, request: web.Request) -> tuple[str, str]:
        return "Сайт", await self.site.admin_body(request)

    async def p_settings(self, request: web.Request) -> tuple[str, str]:
        s, back = self.app.store.setting, "settings"
        body = ('<h2>Ссылки</h2><div class="box">' + self._form(
            request, "settings",
            f'<label>Сколько живёт личная ссылка, минут (для всех кнопок, 0 это без срока)</label>'
            f'<input type="number" name="ttl" min="0" max="43200" value="{int(s("link_ttl_minutes", 60))}">'
            '<label>Тип ссылок для всех кнопок</label><select name="mode_all"><option value="">не менять</option>'
            '<option value="one_time">🔂 Одноразовая для всех</option><option value="request">📨 По заявке для всех</option>'
            '</select>'
            '<div class="row" style="margin-top:10px"><button>Сохранить</button></div>', back) + '</div>')
        body += ('<h2>🔐 Вход в админку</h2><div class="box">' + self._form(
            request, "web_auth",
            f'<label>Логин</label><input type="text" name="login" value="{escape(s("web_login", ""))}" autocapitalize="off" maxlength="32">'
            '<label>Новый пароль (пусто, чтобы оставить старый)</label><input type="password" name="password" autocomplete="new-password">'
            '<label>Повтори пароль</label><input type="password" name="password2" autocomplete="new-password">'
            '<div class="row" style="margin-top:10px"><button>Сохранить</button></div>'
            '<div class="muted" style="margin-top:8px">После смены пароля все входы на других устройствах сбросятся.</div>',
            back) + '</div>')
        return "Настройки", body

    # ---------- медиа для предпросмотра ----------
    async def media(self, request: web.Request) -> web.StreamResponse:
        await self.guard(request)
        mid = request.match_info["id"]
        m = self.app.media.get(int(mid)) if mid.isdigit() else None
        if m is None or not m.path.exists():
            raise web.HTTPNotFound()
        return web.FileResponse(m.path, headers={"Cache-Control": "private, max-age=3600"})

    # ---------- действия ----------
    async def do(self, request: web.Request) -> web.Response:
        if await self.site.session_user(request) is None:
            raise web.HTTPForbidden()
        form = await request.post()
        if form.get("csrf") != self.site.csrf(request):
            raise web.HTTPForbidden()
        op = str(form.get("op") or "")
        back = str(form.get("back") or "")
        if back not in {k for k, _ in PAGES}:
            back = ""
        url = "/admin" + (f"/{back}" if back else "")
        handler = getattr(self, f"op_{op}", None)
        if handler is None:
            raise web.HTTPBadRequest()
        try:
            msg = await handler(form) or "✅ Сохранено"
            key = "ok"
        except (ValueError, MediaError) as e:
            msg, key = str(e), "err"
        from urllib.parse import quote
        raise web.HTTPFound(f"{url}?{key}={quote(msg)}")

    async def _log(self, what: str) -> None:
        await self.app.log_event(f"🌐 Веб-админка: {escape(what)}")

    def _int(self, form, key: str) -> int:
        try:
            return int(form.get(key) or 0)
        except ValueError:
            raise ValueError("Неверное число")

    async def _set_text(self, key: str, **fields: Any) -> None:
        db = self.app.db
        old = await db.fetchone("SELECT html, media_id FROM texts WHERE key = ?", (key,))
        if old is not None:
            await self.app.set_setting(f"prev_text:{key}", {"html": old["html"], "media_id": old["media_id"]})
        else:
            await db.execute("INSERT INTO texts(key, html) VALUES (?, '')", (key,))
        cols = ", ".join(f"{c} = ?" for c in fields)
        await db.execute(f"UPDATE texts SET {cols} WHERE key = ?", (*fields.values(), key))
        await self.app.reload()

    async def op_start_text(self, form) -> str:
        html = (form.get("html") or "").strip()
        err = html_error(html)
        if err:
            raise ValueError(f"Текст не сохранён: {err}")
        if len(html) > 4000:
            raise ValueError("Слишком длинно, максимум около 1000 символов с медиа или 4000 без")
        await self._set_text("start", html=html)
        await self._log("стартовый текст")
        return "✅ Текст сохранён"

    async def op_start_media(self, form) -> str:
        f = form.get("file")
        if not hasattr(f, "file"):
            raise ValueError("Выбери файл")
        ctype = (getattr(f, "content_type", "") or "").lower()
        if ctype not in MEDIA_TYPES:
            raise ValueError("Нужно фото (jpg, png), GIF или видео mp4")
        kind, ext = MEDIA_TYPES[ctype]
        if kind == "video" and form.get("gif"):
            kind = "animation"
        data = f.file.read(20 * 1024 * 1024 + 1)
        media_id = await self.app.media.save_bytes(data, kind, ext)
        await self._set_text("start", media_id=media_id)
        await self._log("медиа стартового сообщения")
        return "✅ Медиа сохранено"

    async def op_start_nomedia(self, form) -> str:
        await self._set_text("start", media_id=None)
        return "✅ Медиа убрано"

    async def op_start_revert(self, form) -> str:
        prev = self.app.store.setting("prev_text:start", None)
        if not prev:
            raise ValueError("Нечего возвращать")
        media_id = prev.get("media_id") if self.app.media.get(prev.get("media_id")) else None
        await self._set_text("start", html=prev.get("html") or "", media_id=media_id)
        return "↩️ Вернул прошлое сообщение"

    async def op_text_save(self, form) -> str:
        from .handlers.admin.content import TEXTS
        key = str(form.get("key") or "")
        if key not in TEXTS:
            raise ValueError("Нет такого текста")
        html = (form.get("html") or "").strip()
        err = html_error(html)
        if err:
            raise ValueError(f"Не сохранено: {err}")
        await self._set_text(key, html=html)
        await self._log(f"текст {key}")
        return f"✅ {TEXTS[key][0]}: сохранено"

    def _item(self, form):
        item = self.app.store.items.get(self._int(form, "id"))
        if item is None:
            raise ValueError("Кнопка не найдена, обнови страницу")
        return item

    async def op_item_save(self, form) -> str:
        item = self._item(form)
        label = (form.get("label") or "").strip()[:64]
        if not label:
            raise ValueError("Название не может быть пустым")
        style = form.get("style") or "none"
        style = None if style == "none" or style not in STYLES else style
        fields: dict[str, Any] = {"label": label, "style": style, "is_active": int("active" in form)}
        if item.kind == "url":
            url = normalize_url(form.get("url") or "")
            if not url:
                raise ValueError("Неверная ссылка")
            fields["url"] = url
        else:
            mode = form.get("mode")
            fields["mode"] = mode if mode in ("one_time", "request") else item.mode
            fields["show_reserves"] = int("show_reserves" in form)
        cols = ", ".join(f"{c} = ?" for c in fields)
        await self.app.db.execute(f"UPDATE items SET {cols} WHERE id = ?", (*fields.values(), item.id))
        await self.app.reload()
        await self._log(f"кнопка {label}")
        return f"✅ {label} сохранена"

    async def op_item_move(self, form) -> str:
        item = self._item(form)
        d = form.get("dir")
        if d not in ("left", "right", "up", "down"):
            raise ValueError("Неверное направление")
        grid = move(grid_of(self.app.store.items.values()), item.id, d)
        await self.app.db.executemany("UPDATE items SET row = ?, position = ? WHERE id = ?", rows_of(grid))
        await self.app.reload()
        return f"↕️ {item.label} подвинута"

    async def op_item_new(self, form) -> str:
        label = (form.get("label") or "").strip()[:64]
        if not label:
            raise ValueError("Нужно название")
        raw = (form.get("url") or "").strip()
        url = normalize_url(raw) if raw else None
        if raw and not url:
            raise ValueError("Неверная ссылка")
        row = await self.app.db.fetchval("SELECT COALESCE(MAX(row), -1) + 1 FROM items")
        mode = self.app.store.setting("default_mode", "one_time")
        await self.app.db.execute(
            "INSERT INTO items(kind, label, url, row, position, mode, created_at) VALUES (?, ?, ?, ?, 0, ?, ?)",
            ("url" if url else "invite", label, url, row, mode if mode in ("one_time", "request") else "one_time",
             now()))
        await self.app.reload()
        await self._log(f"новая кнопка {label}")
        return f"✅ Кнопка {label} добавлена" + ("" if url else ". Чаты к ней добавь в боте: карточка кнопки → ➕ Группа")

    async def op_item_del(self, form) -> str:
        item = self._item(form)
        await self.app.links.revoke("item_id = ?", (item.id,))
        await self.app.db.execute("DELETE FROM items WHERE id = ?", (item.id,))
        await self.app.db.execute("DELETE FROM item_chats WHERE item_id = ?", (item.id,))
        await self.app.reload()
        await self._log(f"удалена кнопка {item.label}")
        return f"🗑 {item.label} удалена"

    async def op_chain_promote(self, form) -> str:
        item = self._item({"id": form.get("item")})
        await self.app.links.promote(item.id, self._int(form, "chat"))
        await self._log(f"новый основной чат у {item.label}")
        return "⭐️ Теперь это основной чат"

    async def op_chain_move(self, form) -> str:
        item = self._item({"id": form.get("item")})
        await self.app.links.move_chat(item.id, self._int(form, "chat"), 1 if self._int(form, "delta") > 0 else -1)
        return "↕️ Подвинул"

    async def op_chain_remove(self, form) -> str:
        item = self._item({"id": form.get("item")})
        await self.app.links.remove_chat(item.id, self._int(form, "chat"))
        await self._log(f"убран чат из {item.label}")
        return "✕ Чат убран из цепочки"

    async def op_bank_add(self, form) -> str:
        report = await self.app.bank.add_tokens(form.get("tokens") or "")
        return re.sub(r"<[^>]+>", "", " · ".join(report))

    async def op_bank_promote(self, form) -> str:
        username = await self.app.bank.promote(self._int(form, "id"), reason="из веб-админки")
        if username is None:
            raise ValueError("Этот токен не работает")
        return f"⭐️ Главный теперь @{username}"

    async def op_bank_remove(self, form) -> str:
        await self.app.bank.remove(self._int(form, "id"))
        return "✕ Убрал из банка"

    async def op_bank_auto(self, form) -> str:
        on = 0 if self.app.store.setting("bank_auto", 1) else 1
        await self.app.set_setting("bank_auto", on)
        return "🔁 Автозамена включена" if on else "⏸ Автозамена выключена"

    async def op_bank_check(self, form) -> str:
        await self.app.bank.check()
        return "🩺 Проверил"

    async def op_mirror_del(self, form) -> str:
        bot_id = self._int(form, "id")
        if bot_id not in self.app.store.mirrors:
            raise ValueError("Зеркало уже удалено")
        await self.app.mirrors.delete(bot_id, "удалено в веб-админке")
        return "🗑 Зеркало удалено"

    async def op_mirror_settings(self, form) -> str:
        app = self.app
        limit, idle = self._int(form, "limit"), self._int(form, "idle")
        if not (0 <= limit <= 5000 and 0 <= idle <= 365):
            raise ValueError("Лимит 0-5000, тишина 0-365 дней")
        prefix = re.sub(r"[^a-z0-9]", "", (form.get("prefix") or "cruise").lower())[:16] or "cruise"
        for k, v in (("mirrors_enabled", int("enabled" in form)), ("mirror_oneclick", int("oneclick" in form)),
                     ("mirror_limit", limit), ("mirror_idle_days", idle), ("mirror_prefix", prefix)):
            await app.set_setting(k, v)
        return "✅ Настройки зеркал сохранены"

    async def op_settings(self, form) -> str:
        ttl = self._int(form, "ttl")
        if not 0 <= ttl <= 43200:
            raise ValueError("Срок от 0 до 43200 минут")
        await self.app.set_setting("link_ttl_minutes", ttl)
        mode = form.get("mode_all") or ""
        if mode in ("one_time", "request"):
            changed = [i for i in self.app.store.items.values() if i.kind == "invite" and i.mode != mode]
            for item in changed:
                await self.app.links.revoke("item_id = ? AND user_id IS NOT NULL", (item.id,))
            if changed:
                await self.app.db.executemany("UPDATE items SET mode = ? WHERE id = ?", [(mode, i.id) for i in changed])
            await self.app.set_setting("default_mode", mode)
            await self.app.reload()
            self.app.links.wake.set()
            return f"✅ Сохранено, тип ссылок поменял у {len(changed)} кнопок"
        return "✅ Сохранено"

    async def op_web_auth(self, form) -> str:
        login = (form.get("login") or "").strip()
        if not (3 <= len(login) <= 32) or not re.fullmatch(r"[A-Za-z0-9_.]+", login):
            raise ValueError("Логин: латиница, цифры, точка или _, от 3 до 32 символов")
        await self.app.set_setting("web_login", login)
        pw, pw2 = form.get("password") or "", form.get("password2") or ""
        if pw:
            if len(pw) < 8:
                raise ValueError("Пароль минимум 8 символов")
            if pw != pw2:
                raise ValueError("Пароли не совпадают")
            await self.app.set_setting("web_hash", hash_password(pw))
            await self.app.set_setting("web_sessions", {})
            await self._log("сменён пароль")
            return "✅ Пароль сменён. Войди заново"
        return "✅ Логин сохранён"

    async def op_site_save(self, form) -> str:
        await self.site.save_form_data(form)
        return "✅ Сайт обновлён"

    async def op_site_video(self, form) -> str:
        return await self.site.video_from_form(form)

    def routes(self, webapp: web.Application) -> None:
        webapp.router.add_get("/admin/login", self.login_page)
        webapp.router.add_post("/admin/login", self.login_post)
        webapp.router.add_post("/admin/logout", self.logout)
        webapp.router.add_post("/admin/do", self.do)
        webapp.router.add_get("/admin/media/{id}", self.media)
        webapp.router.add_get("/admin", self.page)
        webapp.router.add_get("/admin/{page}", self.page)
