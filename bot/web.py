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
from pathlib import Path
from urllib.parse import quote

from aiohttp import web

from .app import App
from .richtext import normalize_url
from .store import now

STATIC = Path(__file__).with_name("static")
VIDEO_LIMIT = 25 * 1024 * 1024
COOKIE = "cl_session"
SESSION_TTL = 30 * 86400
LOGIN_TTL = 600
MIRRORS_CACHE = 600

DEFAULT_SITE = {
    "title": "CRUISE",
    "badge": "Онлайн 24/7",
    "video": True,
    "tagline": "Закрытые чаты и каналы. Личная ссылка за пару секунд.",
    "cta": "Открыть бота",
    "show_items": True,
    "show_mirrors": True,
    "mirrors_count": 6,
    "show_mirror_info": True,
    "mirror_title": "🪞 Своё зеркало бота",
    "mirror_text": "Зеркало это твоя копия нашего бота: то же меню, те же чаты, те же ссылки. "
                   "Если основного бота заблокируют, зеркала продолжат работать и ты не потеряешься.",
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
html{background:#080d1a}
body{margin:0;min-height:100vh;font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:#f3f6fb}
.bg{position:fixed;inset:-40px;z-index:-1;background:#080d1a url(/static/poster.jpg) center/cover;filter:blur(40px) brightness(.5)}
a{color:inherit;text-decoration:none}
.wrap{max-width:480px;margin:0 auto;padding:14px 14px 36px}
.hero{position:relative;height:min(78vh,640px);border-radius:24px;overflow:hidden;background:#0d1426;
box-shadow:0 20px 60px rgba(0,0,0,.45)}
.hero video,.hero img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.shade{position:absolute;inset:0;background:linear-gradient(180deg,rgba(8,13,26,0) 0%,rgba(8,13,26,0) 50%,rgba(8,13,26,.85) 100%)}
.hero-in{position:absolute;left:0;right:0;bottom:0;padding:22px 20px 20px}
.badge{display:inline-flex;align-items:center;gap:7px;font-size:12px;font-weight:600;letter-spacing:.04em;
padding:6px 10px;border-radius:999px;background:rgba(255,255,255,.12);backdrop-filter:blur(8px)}
.dot{width:7px;height:7px;border-radius:50%;background:#4ade80;box-shadow:0 0 0 4px rgba(74,222,128,.18)}
.logo{font-family:Unbounded,Inter,sans-serif;font-weight:700;font-size:44px;line-height:1;margin:12px 0 8px;letter-spacing:.03em}
.tag{color:#d6deea;font-size:15px;line-height:1.45;margin:0 0 16px;max-width:380px}
.cta{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:15px 18px;border-radius:16px;
background:#ffb37a;color:#1a1007;font-weight:700;font-size:16px}
.cta:hover{background:#ffc596}
.cta small{font-weight:600;opacity:.7}
h2{font-size:12px;letter-spacing:.12em;text-transform:uppercase;color:#93a3bd;margin:26px 4px 10px;font-weight:600}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.btn{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:14px;border-radius:14px;
background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.09);backdrop-filter:blur(10px);
font-weight:600;font-size:14px;min-width:0}
.btn span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.btn i{font-style:normal;color:#93a3bd;flex:none}
.btn:hover{background:rgba(255,255,255,.1)}
.btn.go{background:rgba(74,222,128,.14);border-color:rgba(74,222,128,.3)}
.btn.blue{background:rgba(96,165,250,.16);border-color:rgba(96,165,250,.32)}
.btn.red{background:rgba(248,113,113,.15);border-color:rgba(248,113,113,.3)}
.wide{grid-column:1/-1}
.cards{display:grid;gap:8px}
.card{display:flex;gap:12px;padding:13px 14px;border-radius:14px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.08)}
.num{flex:none;width:26px;height:26px;border-radius:8px;background:rgba(255,179,122,.16);color:#ffb37a;
display:flex;align-items:center;justify-content:center;font-weight:700;font-size:13px}
.card b{display:block;font-size:14px;margin-bottom:3px}
.card span{color:#b6c2d4;font-size:13px;line-height:1.45}
.foot{text-align:center;color:#5d6d87;font-size:12px;margin-top:28px}
.mirror{padding:16px;border-radius:18px;background:rgba(96,165,250,.1);border:1px solid rgba(96,165,250,.25)}
.mirror b{display:block;font-size:16px;margin-bottom:6px}
.mirror p{margin:0 0 6px;color:#c9d5e6;font-size:13px;line-height:1.5}
.mirror ul{margin:8px 0 12px;padding-left:18px;color:#c9d5e6;font-size:13px;line-height:1.6}
.mbtn{display:flex;justify-content:center;padding:13px;border-radius:14px;background:#60a5fa;color:#06121f;font-weight:700;font-size:15px}
@media (prefers-reduced-motion:reduce){.hero video{display:none}}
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
        self._clicks: dict[str, int] = {}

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
    def video_path(self) -> Path | None:
        """Своё видео из веб-админки (data/site/hero.mp4), иначе стандартное."""
        own = self.app.config.data_dir / "site" / "hero.mp4"
        return own if own.exists() else (STATIC / "hero.mp4" if (STATIC / "hero.mp4").exists() else None)

    async def static(self, request: web.Request) -> web.StreamResponse:
        name = request.match_info["name"]
        if name == "hero.mp4":
            path = self.video_path()
        elif name == "poster.jpg":
            own = self.app.config.data_dir / "site" / "poster.jpg"
            path = own if own.exists() else STATIC / "poster.jpg"
        else:
            path = None
        if path is None or not path.exists():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "public, max-age=86400"})

    def count(self, key: str) -> None:
        self._clicks[key] = self._clicks.get(key, 0) + 1

    async def flush(self) -> None:
        """Клики с сайта пишутся пачкой вместе с остальными буферами."""
        clicks, self._clicks = self._clicks, {}
        if not clicks:
            return
        day = time.strftime("%Y-%m-%d")
        stats = self.app.store.setting("site_clicks", {}) or {}
        total, today = stats.get("total", {}), stats.get("days", {}).get(day, {})
        for k, n in clicks.items():
            total[k] = total.get(k, 0) + n
            today[k] = today.get(k, 0) + n
        days = {d: v for d, v in stats.get("days", {}).items() if d >= time.strftime(
            "%Y-%m-%d", time.localtime(time.time() - 30 * 86400))}
        days[day] = today
        await self.app.set_setting("site_clicks", {"total": total, "days": days})

    async def go(self, request: web.Request) -> web.Response:
        """Переход с сайта: считаем клик и отправляем дальше. Кнопки бота - в актуального главного бота."""
        key = request.match_info["key"]
        main = self.app.main_username
        url = None
        if key == "bot":
            url = f"https://t.me/{main}"
        elif key == "mirror":
            url = f"https://t.me/{main}?start=mirror"
        elif key.startswith("i") and key[1:].isdigit():
            item = self.app.store.items.get(int(key[1:]))
            if item is not None and item.is_active:
                url = f"https://t.me/{main}?start=i{item.id}" if item.kind == "invite" else item.url
        elif key.startswith("l") and key[1:].isdigit():
            links = self.data().get("links") or []
            n = int(key[1:])
            url = links[n]["url"] if n < len(links) else None
        elif key.startswith("m"):
            name = key[1:]
            if any(m.username == name for m in self.app.store.mirrors.values()):
                url = f"https://t.me/{quote(name)}"
        if not url:
            raise web.HTTPFound("/")
        self.count(key)
        raise web.HTTPFound(url)

    async def page(self, request: web.Request) -> web.Response:
        app, d = self.app, self.data()
        main = app.main_username
        video = '<video autoplay muted loop playsinline preload="auto" poster="/static/poster.jpg">' \
                '<source src="/static/hero.mp4" type="video/mp4"></video>' if d.get("video", True) and \
            self.video_path() else '<img src="/static/poster.jpg" alt="">'
        parts = [
            f'<section class="hero">{video}<div class="shade"></div><div class="hero-in">'
            f'<span class="badge"><span class="dot"></span>{escape(d.get("badge") or "Онлайн 24/7")}</span>'
            f'<h1 class="logo">{escape(d["title"])}</h1><p class="tag">{escape(d["tagline"])}</p>'
            f'<a class="cta" href="/go/bot"><span>{escape(d["cta"])}</span><small>@{escape(main)} →</small></a>'
            f'</div></section>']
        tone = {"success": " go", "primary": " blue", "danger": " red"}
        if d["show_items"]:
            hidden = set(d.get("hidden_items") or [])
            btns = [f'<a class="btn{tone.get(i.style or "", "")}" href="/go/i{i.id}"><span>{escape(i.label)}</span>'
                    f'<i>→</i></a>' for i in app.store.menu if i.id not in hidden]
            if btns:
                if len(btns) % 2:
                    btns[0] = btns[0].replace('class="btn', 'class="btn wide', 1)
                parts.append('<h2>Чаты и каналы</h2><div class="grid">' + "".join(btns) + "</div>")
        links = [f'<a class="btn" href="/go/l{n}"><span>{escape(x["label"])}</span><i>↗</i></a>'
                 for n, x in enumerate(d.get("links") or [])]
        if links:
            if len(links) % 2:
                links[-1] = links[-1].replace('class="btn"', 'class="btn wide"', 1)
            parts.append('<h2>Ссылки</h2><div class="grid">' + "".join(links) + "</div>")
        if d["show_mirrors"]:
            ms = await self.mirrors()
            pick = random.sample(ms, min(len(ms), max(0, int(d.get("mirrors_count") or 6))))
            if pick:
                parts.append('<h2>Запасные боты</h2><div class="grid">' + "".join(
                    f'<a class="btn" href="/go/m{quote(u)}"><span>@{escape(u)}</span><i>→</i></a>'
                    for u, _ in pick) + "</div>")
        if d.get("show_mirror_info", True) and app.store.setting("mirrors_enabled", 1):
            parts.append(
                f'<h2>Зеркала</h2><div class="mirror"><b>{escape(d.get("mirror_title") or "")}</b>'
                f'<p>{escape(d.get("mirror_text") or "")}</p>'
                '<ul><li>создаётся в боте за минуту, можно в один клик</li>'
                '<li>одно зеркало на человека, делись им с друзьями</li>'
                '<li>реклама и новости приходят во все зеркала сразу</li></ul>'
                '<a class="mbtn" href="/go/mirror">Создать зеркало в боте</a></div>')
        blocks = [f'<div class="card"><div class="num">{n}</div><div><b>{escape(b["title"])}</b>'
                  f'<span>{escape(b["text"])}</span></div></div>'
                  for n, b in enumerate([b for b in d.get("blocks") or [] if b.get("title") or b.get("text")], 1)]
        if blocks:
            parts.append('<h2>Важно знать</h2><div class="cards">' + "".join(blocks) + "</div>")
        parts.append(f'<div class="foot">{escape(d["title"])} · {time.strftime("%Y")}</div>')
        html = (f'<!doctype html><html lang="ru"><head><meta charset="utf-8">'
                f'<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
                f'<meta name="theme-color" content="#080d1a">'
                f'<title>{escape(d["title"])}</title><meta name="description" content="{escape(d["tagline"])}">'
                f'<meta property="og:title" content="{escape(d["title"])}">'
                f'<meta property="og:description" content="{escape(d["tagline"])}">'
                f'<meta property="og:image" content="{escape(self.base)}/static/poster.jpg">'
                f'{FONTS}<style>{CSS}</style></head><body><div class="bg"></div>'
                f'<main class="wrap">{"".join(parts)}</main></body></html>')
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
        await self.flush()
        clicks = store.setting("site_clicks", {}) or {}
        total, today = clicks.get("total", {}), clicks.get("days", {}).get(time.strftime("%Y-%m-%d"), {})

        def cnt(key: str) -> str:
            return f'<span class="muted">👆 {total.get(key, 0)} · сегодня {today.get(key, 0)}</span>'

        items = "".join(
            f'<label class="chk"><input type="checkbox" name="item_{i.id}" {"" if i.id in hidden else "checked"}> '
            f'{escape(i.label)} {cnt(f"i{i.id}")} <span class="muted">{"⚠️ чат недоступен" if i in broken else ""}'
            f'</span></label>' for i in store.menu)
        mirror_clicks = sum(v for k, v in total.items() if k.startswith("m"))
        link_clicks = "".join(f'<div class="muted">{escape(x["label"])}: 👆 {total.get(f"l{n}", 0)} · сегодня '
                              f'{today.get(f"l{n}", 0)}</div>' for n, x in enumerate(d.get("links") or []))
        own_video = (self.app.config.data_dir / "site" / "hero.mp4").exists()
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
<div><b>{total.get("bot", 0)}</b><span class="muted">переходов в бота с сайта</span></div>
<div><b>{sum(today.values())}</b><span class="muted">кликов на сайте сегодня</span></div>
</div>
<h2>Видео в шапке</h2><div class="box">
<div class="muted">Сейчас: {"своё видео" if own_video else "стандартное видео с лайнером"}. Лучше вертикальное, без звука,
до 25 МБ (mp4). Звук на сайте всё равно выключен.</div>
<form method="post" action="/admin/video" enctype="multipart/form-data" class="row" style="margin-top:8px">
<input type="hidden" name="csrf" value="{csrf}"><input type="file" name="video" accept="video/mp4">
<button>Загрузить</button></form>
{'<form method="post" action="/admin/video"><input type="hidden" name="csrf" value="' + csrf + '"><input type="hidden" name="reset" value="1"><button class="ghost" style="margin-top:8px">Вернуть стандартное</button></form>' if own_video else ''}
</div>
<form method="post" action="/admin/save"><input type="hidden" name="csrf" value="{csrf}">
<h2>Шапка</h2><div class="box">
<label>Название</label><input type="text" name="title" value="{escape(d["title"])}" maxlength="40">
<label>Плашка над названием</label><input type="text" name="badge" value="{escape(d.get("badge") or "")}" maxlength="30">
<label>Подзаголовок</label><input type="text" name="tagline" value="{escape(d["tagline"])}" maxlength="140">
<label class="chk"><input type="checkbox" name="video" {"checked" if d.get("video", True) else ""}> Видео в шапке</label>
<label>Текст главной кнопки (дальше подставится @бот)</label>
<input type="text" name="cta" value="{escape(d["cta"])}" maxlength="40"></div>
<h2>Кнопки чатов (из бота)</h2><div class="box">
<label class="chk"><input type="checkbox" name="show_items" {"checked" if d["show_items"] else ""}> Показывать блок</label>
<div class="muted">Кнопки ведут в главного бота, ссылку выдаёт бот. Сами кнопки и чаты меняются в боте: /admin → Кнопки и чаты. Здесь можно спрятать лишние с сайта.</div>
{items or '<div class="muted">В боте пока нет кнопок</div>'}</div>
<h2>Свои кнопки-ссылки</h2><div class="box">
<div class="muted">Каждая с новой строки: <code>Текст | https://ссылка</code> (можно @username)</div>
<textarea name="links" style="min-height:100px">{escape(links)}</textarea>{link_clicks}</div>
<h2>Запасные боты</h2><div class="box">
<label class="chk"><input type="checkbox" name="show_mirrors" {"checked" if d["show_mirrors"] else ""}> Показывать зеркала</label>
<label>Сколько показывать (каждый раз случайные из самых живых)</label>
<input type="number" name="mirrors_count" min="0" max="20" value="{int(d.get("mirrors_count") or 6)}">
<div class="muted">Переходов в зеркала с сайта: {mirror_clicks} · в создание зеркала: {total.get("mirror", 0)}</div>
<label class="chk"><input type="checkbox" name="show_mirror_info" {"checked" if d.get("show_mirror_info", True) else ""}> Блок «Своё зеркало» с кнопкой создания</label>
<label>Заголовок блока</label><input type="text" name="mirror_title" value="{escape(d.get("mirror_title") or "")}" maxlength="60">
<label>Текст блока</label><textarea name="mirror_text" maxlength="400">{escape(d.get("mirror_text") or "")}</textarea></div>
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
        d["badge"] = (form.get("badge") or "").strip()[:30]
        d["video"] = "video" in form
        d["cta"] = (form.get("cta") or "").strip()[:40] or DEFAULT_SITE["cta"]
        d["show_items"] = "show_items" in form
        d["show_mirrors"] = "show_mirrors" in form
        d["show_mirror_info"] = "show_mirror_info" in form
        d["mirror_title"] = (form.get("mirror_title") or "").strip()[:60]
        d["mirror_text"] = (form.get("mirror_text") or "").strip()[:400]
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

    async def upload_video(self, request: web.Request) -> web.Response:
        if await self.session_user(request) is None:
            raise web.HTTPForbidden()
        form = await request.post()
        if form.get("csrf") != self.csrf(request):
            raise web.HTTPForbidden()
        target = self.app.config.data_dir / "site" / "hero.mp4"
        if form.get("reset"):
            target.unlink(missing_ok=True)
            raise web.HTTPFound("/admin?ok=1")
        f = form.get("video")
        data = f.file.read(VIDEO_LIMIT + 1) if hasattr(f, "file") else b""
        if not data or len(data) > VIDEO_LIMIT or data[4:8] != b"ftyp":
            return self._plain("Нужен mp4-файл до 25 МБ.", 400)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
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
        webapp.router.add_get("/go/{key}", self.go)
        webapp.router.add_get("/static/{name}", self.static)
        webapp.router.add_post("/admin/video", self.upload_video)
        webapp.router.add_get("/admin", self.admin)
        webapp.router.add_get("/admin/login", self.login)
        webapp.router.add_post("/admin/save", self.save_form)
        webapp.router.add_post("/admin/logout", self.logout)
