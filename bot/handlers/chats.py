"""События чатов (их получает скрытый генератор): его добавили/выкинули/дали права, вступления, заявки.

Новый чат, где генератор стал админом с правом приглашать, встаёт в цепочку сам:
1) админ только что нажал "Добавить чат" у кнопки - в эту цепочку;
2) название чата содержит слово автопривязки кнопки (например "cruise") - в её цепочку резервом;
3) иначе админам приходит сообщение с кнопками "в какую цепочку добавить" - одно нажатие.
"""
from html import escape

from aiogram import F, Router
from aiogram.enums import ChatMemberStatus
from aiogram.types import Chat, ChatJoinRequest, ChatMemberAdministrator, ChatMemberUpdated

from ..app import App
from ..store import Item, Store, now
from ..ui import button, markup

router = Router(name="chats")

GROUPS = {"group", "supergroup", "channel"}
GONE = {ChatMemberStatus.LEFT, ChatMemberStatus.KICKED}


def _in_chat(member) -> bool:
    if member.status == ChatMemberStatus.RESTRICTED:
        return bool(getattr(member, "is_member", False))
    return member.status not in GONE


def _kind(chat_type: str) -> str:
    return "channel" if chat_type == "channel" else "group"


def place_name(pos: int) -> str:
    return "основной" if pos == 0 else f"резерв {pos}"


def match_item(store: Store, chat: Chat) -> Item | None:
    """Кнопка, в чью цепочку чат встаёт по названию. Учитывается тип: каналы - к каналам, группы - к группам.
    Из нескольких подходящих - с самым длинным словом (cruise news сильнее, чем cruise)."""
    title = (chat.title or "").lower()
    best: tuple[int, Item] | None = None
    for item in store.items.values():
        if item.kind != "invite" or not item.match_key.strip():
            continue
        types = {_kind(store.chats[c].type) for c in item.chain + item.archived if c in store.chats}
        if types and _kind(chat.type) not in types:
            continue
        for key in (k.strip().lower() for k in item.match_key.split(",")):
            if key and key in title and (best is None or len(key) > best[0]):
                best = (len(key), item)
    return best[1] if best else None


@router.my_chat_member(F.chat.type == "private")
async def private_status(event: ChatMemberUpdated, app: App) -> None:
    await app.mark_blocked(event.chat.id, event.new_chat_member.status == ChatMemberStatus.KICKED)


@router.my_chat_member(F.chat.type.in_(GROUPS))
async def bot_status(event: ChatMemberUpdated, app: App) -> None:
    chat, new = event.chat, event.new_chat_member
    present = new.status not in GONE
    can_invite = isinstance(new, ChatMemberAdministrator) and bool(new.can_invite_users)
    title = chat.title or str(chat.id)
    old = app.store.chats.get(chat.id)
    gen_id = app.gen.id
    if not can_invite and old is not None and old.via and old.via != gen_id and old.can_invite:
        # генератор тут не главный (ссылки делает главный бот, пока генератора меняют) - его уход ничего не ломает
        await app.db.execute("UPDATE chats SET title = ?, updated_at = ? WHERE id = ?", (title, now(), chat.id))
        await app.reload()
        return
    waited = old is not None and old.via != gen_id and (not old.can_invite or old.via == app.main.id)
    via = gen_id if can_invite else (old.via if old else 0)
    await app.db.execute(
        "INSERT INTO chats(id, title, type, username, can_invite, is_present, updated_at, via) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET title = excluded.title, type = excluded.type, username = excluded.username, "
        "can_invite = excluded.can_invite, is_present = excluded.is_present, updated_at = excluded.updated_at, "
        "via = excluded.via",
        (chat.id, title, chat.type, chat.username, int(can_invite), int(present), now(), via),
    )
    await app.reload()
    if can_invite and old is not None and old.via != gen_id:
        await app.links.leave_main(chat.id)  # бывший генератор (теперь главный бот) больше тут не нужен
        app.links.wake.set()

    actor = event.from_user
    is_admin = app.perms(actor.id) is not None
    pending = app.pending_bind(actor.id) if is_admin else None
    t = escape(title)

    if not can_invite:
        if not present or new.status == ChatMemberStatus.ADMINISTRATOR:  # выкинули или забрали право приглашать
            reason = "генератора убрали из чата" if not present else "у генератора нет права Приглашать пользователей"
            await app.links.chat_failed(chat.id, reason)
        if not present:
            await app.links.forget_if_dead(chat.id)
        elif pending and new.status != ChatMemberStatus.MEMBER:
            await app.notify_admins(f"Генератор в {t}, но без права Приглашать пользователей. Выдай его - и чат "
                                    "встанет в цепочку.", perm="links")
        return  # статус member: права обычно приходят следующим событием

    await app.links.chat_restored(chat.id)
    store = app.store
    if waited and any(chat.id in i.chain for i in store.items.values()):
        left = app.links.needs_gen()
        await app.notify_admins(f"✅ Генератор добавлен в <b>{t}</b>, ссылки туда снова работают."
                                + (f"\nОсталось добавить: {len(left)} ({', '.join(escape(c.title) for c in left[:10])})"
                                   if left else "\nВсе чаты на месте 👌"), perm="links")

    if pending is not None and pending.kind == "item" and pending.ref in store.items:
        app.pending_binds.pop(actor.id, None)
        item = store.items[pending.ref]
        pos = await app.links.add_chat(item.id, chat.id)
        await app.log_action(actor.id, "item.bind", f"{item.id}: {title}",
                             f"{escape(actor.first_name or str(actor.id))}: {t} → цепочка {escape(item.label)}")
        await _added(app, item.id, chat.id, f"✅ <b>{t}</b> добавлен в цепочку <b>{escape(item.label)}</b>: "
                                            f"{place_name(pos)}.", only=actor.id)
        return

    if any(chat.id in i.chain for i in store.items.values()):
        return  # уже стоит в цепочке (например, генератору просто обновили права)

    item = match_item(store, chat)
    if item is not None:
        pos = await app.links.add_chat(item.id, chat.id)
        await app.log_action(0, "item.bind", f"{item.id}: {title}", f"🤖 {t} сам встал в цепочку {escape(item.label)}")
        await _added(app, item.id, chat.id, f"🧩 <b>{t}</b> сам встал в цепочку <b>{escape(item.label)}</b> "
                                            f"по названию: {place_name(pos)}.")
        return

    # одна кнопка осталась без чатов (её чат снесли, резервов не было) - новый чат встаёт в неё сам
    empty = [i for i in store.items.values() if i.kind == "invite" and i.is_active and not i.chain]
    if len(empty) == 1:
        item = empty[0]
        await app.links.add_chat(item.id, chat.id)
        await app.log_action(0, "item.bind", f"{item.id}: {title}", f"🤖 {t} заменил снесённый чат в {escape(item.label)}")
        await _added(app, item.id, chat.id, f"✅ <b>{t}</b> стал основным у <b>{escape(item.label)}</b> "
                                            "вместо снесённого чата. Ссылки уже ведут сюда.")
        return

    invites = sorted((i for i in store.items.values() if i.kind == "invite"), key=lambda i: bool(i.chain))
    rows = [[button(f"{'⚠️ ' if not i.chain else '➕ '}{i.label}", i.icon, i.style,
                    cb=f"x:chadd:{i.id}:{chat.id}")] for i in invites]
    rows.append([button("🆕 Новая кнопка с этим чатом", style="success", cb=f"x:chnew:{chat.id}")])
    await app.notify_admins(f"✅ Генератор стал админом в <b>{t}</b> ({'канал' if chat.type == 'channel' else 'группа'}).\n"
                            "В какую цепочку его добавить? Он встанет в конец, резервом.",
                            perm="links", reply_markup=markup(rows))


async def _added(app: App, item_id: int, chat_id: int, text: str, only: int | None = None) -> None:
    item = app.store.items[item_id]
    rows = []
    if item.chain and item.chain[0] != chat_id:
        rows.append([button("⭐️ Сделать основным", cb=f"x:promote:{item_id}:{chat_id}")])
    rows.append([button("✖️ Убрать из цепочки", cb=f"x:chrm:{item_id}:{chat_id}"),
                 button("⚙️ Цепочка", cb=f"a:chain:{item_id}")])
    if only is not None:
        try:
            await app.main.send_message(only, text, reply_markup=markup(rows))
        except Exception:
            pass
        return
    await app.alert(text, perm="links", reply_markup=markup(rows))


@router.chat_member()
async def member_changed(event: ChatMemberUpdated, app: App) -> None:
    if event.invite_link is None:
        return
    if _in_chat(event.new_chat_member) and not _in_chat(event.old_chat_member):
        link, user_id = event.invite_link.invite_link, event.new_chat_member.user.id
        await app.links.register_join(event.chat.id, link, user_id)


@router.chat_join_request()
async def join_request(req: ChatJoinRequest, app: App) -> None:
    if req.invite_link is None:
        return
    if not app.store.setting("auto_approve", 0):
        return  # заявки принимают админы канала вручную
    link = req.invite_link.invite_link
    owner = await app.links.owner_of(link)
    if owner is None:
        return  # не наша ссылка: решают админы чата
    try:
        if owner and owner != req.from_user.id:
            await req.decline()  # ссылку переслали другому
        else:
            await req.approve()
    except Exception:
        pass
