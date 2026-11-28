"""Сайт (cruisetop.info) и веб-админка владельца. Живут в том же процессе, что и боты, на том же домене.

Сайт: кнопки чатов берутся из меню бота и ведут в главного бота (t.me/бот?start=i<id>), личную ссылку
выдаёт уже бот. Главного бота сменили - сайт сам показывает нового. Ниже запасные боты (зеркала) и инфо-блоки.

Веб-админка: только владельцы. Вход без паролей - одноразовая ссылка из бота (/admin → 🌐 Сайт), живёт 10 минут,
дальше cookie на 30 дней. Все формы с CSRF-токеном, весь вывод экранируется.
"""
import hashlib
import json
import random
import secrets
import time
from html import escape
from urllib.parse import quote

from aiohttp import web

from .app import App
from .richtext import normalize_url
from .store import now

COOKIE = "cl_session"
SESSION_TTL = 30 * 86400
LOGIN_TTL = 600
MIRRORS_CACHE = 600

DEFAULT_SITE = {
    "title": "CRUISE",
    "tagline": "Закрытые чаты и каналы. Личная ссылка за пару секунд.",
    "cta": "Открыть бота",
    "show_items": True,
    "show_mirrors": True,
    "mirrors_count": 6,
    "hidden_items": [],
    "links": [],
    "blocks": [
        {"title": "Как попасть", "text": "Нажми кнопку нужного чата. Бот пришлёт личную ссылку, она работает только для тебя."},
        {"title": "Бот не открывается", "text": "Возьми любого запасного бота ниже. Там то же меню и те же чаты."},
        {"title": "Резервные чаты", "text": "В боте есть резервы. Вступи заранее и если основной чат закроют ты уже будешь внутри."},
    ],
}

STYLE_COLORS = {"success": "#1f8a5b", "primary": "#2f6fd1", "danger": "#c2453f"}

CSS = """
*{box-sizing:border-box}
body{margin:0;min-height:100vh;font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:#eaf2ff;
background:#07111f radial-gradient(1200px 600px at 50% -200px,#12345c 0%,#07111f 60%) no-repeat}
a{color:inherit;text-decoration:none}
.wrap{max-width:520px;margin:0 auto;padding:28px 16px 40px}
.top{text-align:center;margin-bottom:18px}
.logo{font-family:Unbounded,Inter,sans-serif;font-weight:700;font-size:34px;letter-spacing:.06em}
.tag{color:#9fb3cf;font-size:15px;margin-top:6px;line-height:1.45}
.cta{display:flex;align-items:center;justify-content:center;gap:8px;margin:18px 0 6px;padding:14px;border-radius:14px;
background:#2aa3ff;color:#04121f;font-weight:700;font-size:16px}
.cta:hover{background:#55b6ff}
.sub{text-align:center;color:#6f86a6;font-size:13px}
h2{font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:#7f97b8;margin:24px 2px 10px;font-weight:600}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.btn{display:block;padding:12px 10px;border-radius:12px;background:#13253d;border:1px solid #1d3757;text-align:center;
font-weight:600;font-size:14px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.btn:hover{border-color:#2f5a8c}
.wide{grid-column:1/-1}
.cards{display:grid;gap:8px}
.card{padding:12px 14px;border-radius:12px;background:#0e1d31;border:1px solid #182c46}
.card b{display:block;font-size:14px;margin-bottom:3px}
.card span{color:#a9bbd3;font-size:13px;line-height:1.45}
.foot{text-align:center;color:#4f6787;font-size:12px;margin-top:28px}
"""

ADMIN_CSS = """
body{margin:0;font-family:Inter,system-ui,sans-serif;background:#0b1424;color:#e6eefb}
.wrap{max-width:760px;margin:0 auto;padding:20px 16px 60px}
h1{font-size:20px;margin:0 0 4px}h2{font-size:15px;margin:22px 0 8px;color:#9fb3cf}
.box{background:#111e33;border:1px solid #1c2f4d;border-radius:12px;padding:14px;margin-bottom:10px}
label{display:block;font-size:13px;color:#9fb3cf;margin:8px 0 4px}
input[type=text],input[type=number],textarea{width:100%;box-sizing:border-box;background:#0b1424;color:#e6eefb;
border:1px solid #27406a;border-radius:8px;padding:9px;font:inherit;font-size:14px}
textarea{min-height:70px;resize:vertical}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.chk{display:flex;gap:8px;align-items:center;font-size:14px;margin:6px 0}
button{background:#2aa3ff;color:#04121f;border:0;border-radius:10px;padding:11px 18px;font-weight:700;font-size:15px;cursor:pointer}
.ghost{background:transparent;color:#9fb3cf;border:1px solid #27406a}
.ok{background:#173c2a;border:1px solid #23613f;border-radius:10px;padding:10px;margin-bottom:10px}
.muted{color:#7f97b8;font-size:13px}
.stat{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:8px}
.stat div{background:#0b1424;border-radius:8px;padding:10px}.stat b{display:block;font-size:18px}
.save{position:sticky;bottom:0;padding:12px 0;background:linear-gradient(transparent,#0b1424 40%)}
code{background:#0b1424;padding:2px 5px;border-radius:4px;font-size:12px}
"""

FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
         '<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700&family=Unbounded:wght@700'
         '&display=swap" rel="stylesheet">')


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Site:
    def __init__(self, app: App) -> None:
        self.app = app
        self.logins: dict[str, tuple[int, int]] = {}  # одноразовый токен -> (владелец, до)
        self._mirrors: tuple[float, list[tuple[str, int]]] = (float("-inf"), [])

    # ---------- данные ----------
    def data(self) -> dict:
        d = json.loads(json.dumps(DEFAULT_SITE))
        d.update(self.app.store.setting("site", {}) or {})
        return d

    async def save(self, d: dict) -> None:
        await self.app.set_setting("site", d)

    @property
    def base(self) -> str:
        return self.app.config.webhook_base.rstrip("/")

    def login_link(self, user_id: int) -> str:
        t = now()
        self.logins = {k: v for k, v in self.logins.items() if v[1] > t}
        token = secrets.token_urlsafe(24)
        self.logins[token] = (user_id, t + LOGIN_TTL)
        return f"{self.base}/admin/login?t={token}"

    async def _sessions(self) -> dict:
        t = now()
        return {k: v for k, v in (self.app.store.setting("web_sessions", {}) or {}).items() if v[1] > t}

    async def session_user(self, request: web.Request) -> int | None:
        token = request.cookies.get(COOKIE, "")
        if not token:
            return None
        s = (await self._sessions()).get(_hash(token))
        if s is None or not self.app.is_owner(s[0]):
            return None
        return s[0]

    def csrf(self, request: web.Request) -> str:
        return _hash("csrf:" + request.cookies.get(COOKIE, ""))[:32]

    async def mirrors(self) -> list[tuple[str, int]]:
        """Запасные боты для сайта: самые живые зеркала, раз в 10 минут."""
        ts, cached = self._mirrors
        if time.monotonic() - ts < MIRRORS_CACHE:
            return cached
        await self.app.flush_seen()
        counts = {r["bot_id"]: r["n"] for r in await self.app.db.fetchall(
            "SELECT bot_id, COUNT(*) AS n FROM user_bots GROUP BY bot_id")}
        ms = sorted(((m.username, counts.get(m.id, 0)) for m in self.app.store.mirrors.values() if m.username),
                    key=lambda x: -x[1])
        self._mirrors = (time.monotonic(), ms[:40])
        return self._mirrors[1]

    # ---------- публичная страница ----------
    async def page(self, request: web.Request) -> web.Response:
        app, d = self.app, self.data()
        main = app.main_username
        bot_url = f"https://t.me/{main}" if main else "#"
        parts = [f'<div class="top"><div class="logo">{escape(d["title"])}</div>'
                 f'<div class="tag">{escape(d["tagline"])}</div></div>',
                 f'<a class="cta" href="{bot_url}">{escape(d["cta"])} @{escape(main)}</a>',
                 '<div class="sub">Личная ссылка приходит в боте</div>']
        if d["show_items"]:
            hidden = set(d.get("hidden_items") or [])
            btns = []
            for i in app.store.menu:
                if i.id in hidden:
                    continue
                url = f"https://t.me/{main}?start=i{i.id}" if i.kind == "invite" else (i.url or "#")
                color = STYLE_COLORS.get(i.style or "")
                style = f' style="background:{color};border-color:{color}"' if color else ""
                btns.append(f'<a class="btn" href="{escape(url)}"{style}>{escape(i.label)}</a>')
            if btns:
                if len(btns) % 2:
                    btns[0] = btns[0].replace('class="btn"', 'class="btn wide"', 1)
                parts.append('<h2>Чаты и каналы</h2><div class="grid">' + "".join(btns) + "</div>")
        links = [f'<a class="btn" href="{escape(x["url"])}">{escape(x["label"])}</a>' for x in d.get("links") or []]
        if links:
            parts.append('<h2>Ссылки</h2><div class="grid">' + "".join(links) + "</div>")
        if d["show_mirrors"]:
            ms = await self.mirrors()
            pick = random.sample(ms, min(len(ms), max(0, int(d.get("mirrors_count") or 6))))
            if pick:
                parts.append('<h2>Запасные боты</h2><div class="grid">' + "".join(
                    f'<a class="btn" href="https://t.me/{quote(u)}">@{escape(u)}</a>' for u, _ in pick) + "</div>")
        blocks = [f'<div class="card"><b>{escape(b["title"])}</b><span>{escape(b["text"])}</span></div>'
                  for b in d.get("blocks") or [] if b.get("title") or b.get("text")]
        if blocks:
            parts.append('<h2>Важно знать</h2><div class="cards">' + "".join(blocks) + "</div>")
        parts.append(f'<div class="foot">{escape(d["title"])} · {time.strftime("%Y")}</div>')
        html = (f'<!doctype html><html lang="ru"><head><meta charset="utf-8">'
                f'<meta name="viewport" content="width=device-width,initial-scale=1">'
                f'<title>{escape(d["title"])}</title><meta name="description" content="{escape(d["tagline"])}">'
                f'{FONTS}<style>{CSS}</style></head><body><main class="wrap">{"".join(parts)}</main></body></html>')
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "public, max-age=60"})

    # ---------- веб-админка ----------
    async def login(self, request: web.Request) -> web.Response:
        token = request.query.get("t", "")
        entry = self.logins.pop(token, None)
        if entry is None or entry[1] < now() or not self.app.is_owner(entry[0]):
            return self._plain("Ссылка устарела. Возьми новую в боте: /admin → 🌐 Сайт", 403)
        session = secrets.token_urlsafe(32)
        sessions = await self._sessions()
        sessions[_hash(session)] = [entry[0], now() + SESSION_TTL]
        await self.app.set_setting("web_sessions", sessions)
        resp = web.HTTPFound("/admin")
        https = request.headers.get("X-Forwarded-Proto", request.scheme) == "https"  # за nginx
        resp.set_cookie(COOKIE, session, max_age=SESSION_TTL, httponly=True, samesite="Lax", secure=https, path="/")
        raise resp

    async def logout(self, request: web.Request) -> web.Response:
        user = await self.session_user(request)
        if user is not None and (await request.post()).get("csrf") == self.csrf(request):
            sessions = await self._sessions()
            sessions.pop(_hash(request.cookies.get(COOKIE, "")), None)
            await self.app.set_setting("web_sessions", sessions)
        resp = web.HTTPFound("/")
        resp.del_cookie(COOKIE, path="/")
        raise resp

    def _plain(self, text: str, status: int = 200) -> web.Response:
        html = (f'<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" '
                f'content="width=device-width,initial-scale=1"><title>Вход</title><style>{ADMIN_CSS}</style></head>'
                f'<body><div class="wrap"><div class="box">{escape(text)}</div></div></body></html>')
        return web.Response(text=html, content_type="text/html", status=status)

    async def admin(self, request: web.Request) -> web.Response:
        if await self.session_user(request) is None:
            return self._plain("Веб-админка только для владельца. Вход: в главном боте /admin → 🌐 Сайт, "
                               "бот пришлёт одноразовую ссылку.", 403)
        app, d, store = self.app, self.data(), self.app.store
        csrf = self.csrf(request)
        hidden = set(d.get("hidden_items") or [])
        broken = [i for i in store.items.values() if i.kind == "invite" and i.is_active and not store.item_ready(i)]
        items = "".join(
            f'<label class="chk"><input type="checkbox" name="item_{i.id}" {"" if i.id in hidden else "checked"}> '
            f'{escape(i.label)} <span class="muted">{"чат недоступен" if i in broken else ""}</span></label>'
            for i in store.menu)
        links = "\n".join(f'{x["label"]} | {x["url"]}' for x in d.get("links") or [])
        blocks = list(d.get("blocks") or []) + [{"title": "", "text": ""}]
        blocks_html = "".join(
            f'<div class="box"><label>Заголовок блока {n + 1} (пустой и без текста - блок удалится)</label>'
            f'<input type="text" name="bt_{n}" value="{escape(b.get("title", ""))}" maxlength="60">'
            f'<label>Текст</label><textarea name="bx_{n}" maxlength="400">{escape(b.get("text", ""))}</textarea></div>'
            for n, b in enumerate(blocks))
        ok = '<div class="ok">Сохранено, сайт уже обновился.</div>' if request.query.get("ok") else ""
        html = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Админка сайта</title>
<style>{ADMIN_CSS}</style></head><body><div class="wrap">
<div class="row" style="justify-content:space-between"><div><h1>Админка сайта</h1>
<div class="muted"><a href="/" style="color:#55b6ff">{escape(self.base)}</a></div></div>
<form method="post" action="/admin/logout"><input type="hidden" name="csrf" value="{csrf}">
<button class="ghost">Выйти</button></form></div>
{ok}
<div class="box stat">
<div><b>@{escape(app.main_username)}</b><span class="muted">главный бот</span></div>
<div><b>{len(store.mirrors)}</b><span class="muted">зеркал</span></div>
<div><b>{len(app.known_users)}</b><span class="muted">пользователей</span></div>
<div><b>{len(broken)}</b><span class="muted">кнопок с проблемой</span></div>
</div>
<form method="post" action="/admin/save"><input type="hidden" name="csrf" value="{csrf}">
<h2>Шапка</h2><div class="box">
<label>Название</label><input type="text" name="title" value="{escape(d["title"])}" maxlength="40">
<label>Подзаголовок</label><input type="text" name="tagline" value="{escape(d["tagline"])}" maxlength="140">
<label>Текст главной кнопки (дальше подставится @бот)</label>
<input type="text" name="cta" value="{escape(d["cta"])}" maxlength="40"></div>
<h2>Кнопки чатов (из бота)</h2><div class="box">
<label class="chk"><input type="checkbox" name="show_items" {"checked" if d["show_items"] else ""}> Показывать блок</label>
<div class="muted">Кнопки ведут в главного бота, ссылку выдаёт бот. Сами кнопки и чаты меняются в боте: /admin → Кнопки и чаты. Здесь можно спрятать лишние с сайта.</div>
{items or '<div class="muted">В боте пока нет кнопок</div>'}</div>
<h2>Свои кнопки-ссылки</h2><div class="box">
<div class="muted">Каждая с новой строки: <code>Текст | https://ссылка</code> (можно @username)</div>
<textarea name="links" style="min-height:100px">{escape(links)}</textarea></div>
<h2>Запасные боты</h2><div class="box">
<label class="chk"><input type="checkbox" name="show_mirrors" {"checked" if d["show_mirrors"] else ""}> Показывать зеркала</label>
<label>Сколько показывать (каждый раз случайные из самых живых)</label>
<input type="number" name="mirrors_count" min="0" max="20" value="{int(d.get("mirrors_count") or 6)}"></div>
<h2>Блоки с информацией</h2>{blocks_html}
<div class="save"><button>Сохранить</button></div></form></div></body></html>"""
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})

    async def save_form(self, request: web.Request) -> web.Response:
        if await self.session_user(request) is None:
            raise web.HTTPForbidden()
        form = await request.post()
        if form.get("csrf") != self.csrf(request):
            raise web.HTTPForbidden()
        d = self.data()
        d["title"] = (form.get("title") or "").strip()[:40] or DEFAULT_SITE["title"]
        d["tagline"] = (form.get("tagline") or "").strip()[:140]
        d["cta"] = (form.get("cta") or "").strip()[:40] or DEFAULT_SITE["cta"]
        d["show_items"] = "show_items" in form
        d["show_mirrors"] = "show_mirrors" in form
        try:
            d["mirrors_count"] = max(0, min(20, int(form.get("mirrors_count") or 6)))
        except ValueError:
            d["mirrors_count"] = 6
        d["hidden_items"] = [i.id for i in self.app.store.menu if f"item_{i.id}" not in form]
        links = []
        for line in (form.get("links") or "").splitlines():
            if "|" not in line:
                continue
            label, url = line.rsplit("|", 1)
            url = normalize_url(url)
            if label.strip() and url and url.startswith(("https://", "http://", "tg://")):
                links.append({"label": label.strip()[:40], "url": url})
        d["links"] = links[:20]
        blocks = []
        for n in range(30):
            t, x = (form.get(f"bt_{n}") or "").strip()[:60], (form.get(f"bx_{n}") or "").strip()[:400]
            if t or x:
                blocks.append({"title": t, "text": x})
        d["blocks"] = blocks
        await self.save(d)
        raise web.HTTPFound("/admin?ok=1")

    def routes(self, webapp: web.Application) -> None:
        @web.middleware
        async def headers(request, handler):
            resp = await handler(request)
            resp.headers.setdefault("X-Frame-Options", "DENY")
            resp.headers.setdefault("X-Content-Type-Options", "nosniff")
            resp.headers.setdefault("Referrer-Policy", "same-origin")
            return resp

        webapp.middlewares.append(headers)
        webapp.router.add_get("/", self.page)
        webapp.router.add_get("/admin", self.admin)
        webapp.router.add_get("/admin/login", self.login)
        webapp.router.add_post("/admin/save", self.save_form)
        webapp.router.add_post("/admin/logout", self.logout)
