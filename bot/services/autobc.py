"""Авторассылка: посты по кругу раз в N часов. Только тем, кто запускал бота, с тихими часами.

Частая рассылка без запроса = жалобы = бан бота, поэтому интервал не меньше 12 часов.
Пока идёт ручная рассылка, авторассылка ждёт. В тихие часы ждёт до утра, а не пропускает пост.
"""
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from ..app import App
from ..store import now
from .broadcast import Content, buttons_kb

log = logging.getLogger(__name__)

MIN_HOURS = 12


@dataclass(slots=True)
class AutoPost:
    id: int
    title: str
    html: str
    media_id: int | None
    buttons: list
    sent_count: int
    last_sent_at: int | None

    def content(self, preview: bool = False) -> Content:
        return Content(self.html, self.media_id, buttons_kb(self.buttons, preview))


class AutoBroadcast:
    def __init__(self, app: App) -> None:
        self.app = app

    def s(self, key: str, default):
        return self.app.store.setting(key, default)

    @property
    def on(self) -> bool:
        return bool(self.s("autobc_on", 0))

    @property
    def hours(self) -> int:
        return max(MIN_HOURS, int(self.s("autobc_hours", 24)))

    async def posts(self) -> list[AutoPost]:
        rows = await self.app.db.fetchall("SELECT * FROM autoposts ORDER BY position, id")
        return [AutoPost(r["id"], r["title"], r["html"], r["media_id"], json.loads(r["buttons"]), r["sent_count"],
                         r["last_sent_at"]) for r in rows]

    async def next_post(self) -> AutoPost | None:
        posts = await self.posts()
        return posts[int(self.s("autobc_idx", 0)) % len(posts)] if posts else None

    def quiet_now(self, t: int | None = None) -> bool:
        q = self.s("autobc_quiet", None)
        if not q or len(q) != 2:
            return False
        tz = timezone(timedelta(hours=int(self.s("tz_offset", 3))))
        hour = datetime.fromtimestamp(t or now(), tz).hour
        start, end = int(q[0]), int(q[1])
        return (start <= hour or hour < end) if start > end else (start <= hour < end)

    async def tick(self) -> None:
        """Раз в 30 секунд из фоновых задач. Ошибка здесь не роняет остальное."""
        try:
            if not self.on or self.app.broadcaster.running:
                return
            nxt = int(self.s("autobc_next", 0))
            if nxt and now() < nxt or self.quiet_now():
                return
            await self.send_now()
        except Exception:
            log.exception("Авторассылка: ошибка")

    async def send_now(self, admin_id: int | None = None) -> int:
        """Отправить следующий пост по кругу. -> скольким уйдёт (0 - нечего или занято)."""
        app = self.app
        post = await self.next_post()
        if post is None or app.broadcaster.running:
            return 0
        targets = await app.broadcaster.audience(self.s("autobc_aud", "active7"))
        owner = admin_id or min(app.config.owner_ids)
        app.broadcaster.start(owner, post.content(), targets, title=f"Авторассылка: {post.title}",
                              notify=admin_id is not None)
        t = now()
        await app.db.execute("UPDATE autoposts SET sent_count = sent_count + 1, last_sent_at = ? WHERE id = ?",
                             (t, post.id))
        await app.set_setting("autobc_idx", int(self.s("autobc_idx", 0)) + 1)
        await app.set_setting("autobc_next", t + self.hours * 3600)
        return len(targets)
