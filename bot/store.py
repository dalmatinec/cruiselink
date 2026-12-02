"""Кэш всего, что читают пользователи: настройки, тексты, кнопки, чаты, реклама.
Пользовательские экраны строятся только из памяти. После правки в админке - `reload()` (миллисекунды)."""
import json
import time
from dataclasses import dataclass, field
from typing import Any

from .db import Database

STYLES = (None, "primary", "success", "danger")
STYLE_NAMES = {None: "обычная", "primary": "синяя", "success": "зелёная", "danger": "красная"}
PLACEMENTS = {"start": "После /start", "link": "После выдачи ссылки", "join": "После вступления в чат",
              "reserve": "При нажатии на резерв", "mirror": "На экране зеркала"}


def now() -> int:
    return int(time.time())


@dataclass(slots=True)
class Button:
    key: str
    label: str
    icon: str | None
    style: str | None


@dataclass(slots=True)
class Text:
    key: str
    html: str
    media_id: int | None


@dataclass(slots=True)
class Chat:
    id: int
    title: str
    type: str
    username: str | None
    can_invite: bool
    is_present: bool
    via: int = 0          # id бота, который может приглашать (0 - ещё не проверяли)

    @property
    def kind_name(self) -> str:
        return "канал" if self.type == "channel" else "группа"


@dataclass(slots=True)
class Item:
    id: int
    kind: str           # invite | url
    label: str
    icon: str | None
    style: str | None
    mode: str           # one_time | request
    ttl_minutes: int
    url: str | None
    is_active: bool
    broken: bool
    row: int
    position: int
    reserve_label: str = ""          # шаблон подписи резервов, {n} - номер
    match_key: str = ""              # автопривязка: чат с этим словом в названии встаёт в цепочку сам
    show_reserves: bool = True
    chain: list[int] = field(default_factory=list)     # живые чаты: [основной, резерв 1, резерв 2, ...]
    archived: list[int] = field(default_factory=list)  # снесённые чаты цепочки

    @property
    def chat_id(self) -> int | None:
        """Основной чат: первый живой в цепочке."""
        return self.chain[0] if self.chain else None

    @property
    def reserves(self) -> list[int]:
        return self.chain[1:]

    def reserve_name(self, n: int) -> str:
        """Подпись n-го резерва (с 1). Номер пересчитывается сам, когда цепочка сдвигается."""
        tpl = self.reserve_label or f"{self.label} резерв {{n}}"
        if "{n}" not in tpl:
            tpl += " {n}"
        if len(self.reserves) == 1:
            tpl = tpl.replace("{n}", "")
        return " ".join(tpl.replace("{n}", str(n)).split())


@dataclass(slots=True)
class Ad:
    id: int
    title: str
    html: str
    media_id: int | None
    buttons: list[list[Any]]
    status: str
    placements: set[str]
    max_views: int
    freq_hours: int
    ends_at: int | None
    views: int
    uniques: int
    started_at: int | None
    delete_after: int = 0


@dataclass(slots=True)
class Mirror:
    id: int
    token: str
    username: str
    owner_id: int
    created_at: int
    last_activity: int
    warned_at: int | None
    hook: str


@dataclass
class Store:
    db: Database
    settings: dict[str, Any] = field(default_factory=dict)
    texts: dict[str, Text] = field(default_factory=dict)
    buttons: dict[str, Button] = field(default_factory=dict)
    chats: dict[int, Chat] = field(default_factory=dict)
    items: dict[int, Item] = field(default_factory=dict)
    ads: dict[int, Ad] = field(default_factory=dict)
    admins: dict[int, set[str]] = field(default_factory=dict)
    mirrors: dict[int, Mirror] = field(default_factory=dict)
    mirror_owners: dict[int, int] = field(default_factory=dict)  # owner_id -> bot_id
    # готовые выборки
    menu: list[Item] = field(default_factory=list)
    active_ads: list[Ad] = field(default_factory=list)

    async def reload(self) -> None:
        db = self.db
        self.settings = {r["key"]: json.loads(r["value"]) for r in await db.fetchall("SELECT key, value FROM settings")}
        self.texts = {r["key"]: Text(r["key"], r["html"], r["media_id"]) for r in await db.fetchall("SELECT * FROM texts")}
        self.buttons = {r["key"]: Button(r["key"], r["label"], r["icon"], r["style"])
                        for r in await db.fetchall("SELECT * FROM buttons")}
        self.chats = {
            r["id"]: Chat(r["id"], r["title"], r["type"], r["username"], bool(r["can_invite"]), bool(r["is_present"]),
                          r["via"])
            for r in await db.fetchall("SELECT * FROM chats")
        }
        self.items = {
            r["id"]: Item(r["id"], r["kind"], r["label"], r["icon"], r["style"], r["mode"],
                          r["ttl_minutes"], r["url"], bool(r["is_active"]), bool(r["broken"]), r["row"], r["position"],
                          r["reserve_label"], r["match_key"], bool(r["show_reserves"]))
            for r in await db.fetchall("SELECT * FROM items ORDER BY row, position, id")
        }
        for r in await db.fetchall("SELECT item_id, chat_id, dead FROM item_chats ORDER BY item_id, position, chat_id"):
            item = self.items.get(r["item_id"])
            if item is not None:
                (item.archived if r["dead"] else item.chain).append(r["chat_id"])
        self.mirrors = {r["id"]: Mirror(r["id"], r["token"], r["username"], r["owner_id"], r["created_at"],
                                        r["last_activity"], r["warned_at"], r["hook"])
                        for r in await db.fetchall("SELECT * FROM mirrors")}
        self.mirror_owners = {m.owner_id: m.id for m in self.mirrors.values()}
        self.ads = {
            r["id"]: Ad(r["id"], r["title"], r["html"], r["media_id"], json.loads(r["buttons"]), r["status"],
                        set(filter(None, r["placements"].split(","))), r["max_views"], r["freq_hours"],
                        r["ends_at"], r["views"], r["uniques"], r["started_at"], r["delete_after"])
            for r in await db.fetchall("SELECT * FROM ads WHERE status != 'finished' OR finished_at > ? ORDER BY id",
                                       (now() - 90 * 86400,))
        }
        self.admins = {r["user_id"]: set(filter(None, r["perms"].split(",")))
                       for r in await db.fetchall("SELECT user_id, perms FROM admins")}
        self._build()

    def _build(self) -> None:
        self.menu = [i for i in self.items.values() if i.is_active]
        self.active_ads = [a for a in self.ads.values() if a.status == "active"]

    # ---------- доступ ----------
    def setting(self, key: str, default: Any = 0) -> Any:
        return self.settings.get(key, default)

    def text(self, key: str) -> Text:
        return self.texts.get(key) or Text(key, "", None)

    def button(self, key: str) -> Button:
        return self.buttons.get(key) or Button(key, key, None, None)

    def chat_ready(self, chat_id: int | None) -> bool:
        chat = self.chats.get(chat_id or 0)
        return bool(chat and chat.can_invite and chat.is_present)

    def item_ready(self, item: Item, chat_id: int | None = None) -> bool:
        """Кнопка может выдавать ссылки прямо сейчас (в основной чат или в указанный резерв)."""
        if item.kind != "invite":
            return bool(item.url)
        return self.chat_ready(chat_id if chat_id is not None else item.chat_id)

    def items_of_chat(self, chat_id: int) -> list[Item]:
        return [i for i in self.items.values() if chat_id in i.chain or chat_id in i.archived]

    def perms_of(self, user_id: int, owners: frozenset[int]) -> set[str] | None:
        """None - не админ. Владельцы из .env имеют все права."""
        if user_id in owners:
            return {"*"}
        return self.admins.get(user_id)
