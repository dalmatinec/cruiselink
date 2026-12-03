"""Тесты того, чем cruiselink отличается от newlink: цепочки чатов, скрытый генератор, зеркала,
рассылка через все боты, бэкапы в канал, вебхуки."""
import asyncio
import tempfile
import unittest
from pathlib import Path

from bot.jobs import send_backup
from bot.services.mirrors import MirrorError
from bot.store import now

from .test_flow import CHAN, GEN, MAIN, MIRROR_TOKEN, OTHER, OWNER, USER, Harness, join_url

R1, R2, R3 = -1101, -1102, -1103
MIRROR = 3000


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.h = await Harness(Path(self._tmp.name)).start()
        self.app, self.tg = self.h.app, self.h.tg

    async def asyncTearDown(self) -> None:
        await self.h.stop()
        self._tmp.cleanup()

    async def settle(self) -> None:
        """Дождаться фоновых задач (удаление зеркала после 401 и т.п.)."""
        for _ in range(5):
            tasks = [t for t in self.app.hub._tasks if not t.done()]
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.sleep(0)

    async def chain(self, reserves: int = 3) -> int:
        item_id = await self.h.make_item("🔥 CRUISE", CHAN, "CRUISE")
        await self.h.admin(f"x:irl:{item_id}")
        await self.h.send(OWNER, "Резерв {n}")
        for n, chat in enumerate([R1, R2, R3][:reserves], 1):
            await self.h.add_reserve(item_id, chat, f"REZERV {n}")
        return item_id


class Chains(Base):
    def menu(self, uid: int = USER, bot=None):
        return self.h.user_screen(uid, bot).markup.inline_keyboard

    async def test_menu_shows_reserves_two_per_row(self):
        item_id = await self.chain()
        await self.h.send(USER, "/start")
        menu = self.menu()
        self.assertEqual(menu[0][0].callback_data, f"i:{item_id}")
        self.assertIn("Резервные чаты", menu[1][0].text)
        self.assertEqual([[b.text for b in r] for r in menu[2:4]], [["Резерв 1", "Резерв 2"], ["Резерв 3"]])
        self.assertEqual(menu[2][0].callback_data, f"r:{item_id}:{R1}")
        self.assertEqual(menu[-1][0].callback_data, "mir", "внизу кнопка зеркала")

    async def test_reserve_click_gives_link_to_reserve(self):
        item_id = await self.chain()
        await self.h.send(USER, "/start")
        await self.h.click(USER, f"r:{item_id}:{R2}")
        msg = self.h.link_msg(USER)
        self.assertIn(f"L{R2}", join_url(msg))
        self.assertIn("Резерв 2", msg.text)
        self.assertIn("Твоя ссылка: https://t.me/+", msg.text, "ссылка видна прямо в тексте")
        self.assertFalse(msg.preview.is_disabled, "под ссылкой карточка чата")

    async def test_main_dies_next_reserve_takes_over_instantly(self):
        h, app, tg = self.h, self.app, self.tg
        await app.set_setting("pool_size", 0)
        item_id = await self.chain()
        await h.send(USER, "/start")
        tg.dead_chats.add(CHAN)
        await h.click(USER, f"i:{item_id}")
        self.assertIn(f"L{R1}", join_url(h.link_msg(USER)), "человек сразу получил ссылку в новый основной")
        item = app.store.items[item_id]
        self.assertEqual(item.chain, [R1, R2, R3])
        self.assertEqual(item.archived, [CHAN])
        note = tg.last(OWNER)
        self.assertIn("Основным автоматически стал <b>REZERV 1</b>", note.text)
        self.assertEqual([r[0].callback_data for r in note.markup.inline_keyboard[:2]],
                         [f"x:promote:{item_id}:{R2}", f"x:promote:{item_id}:{R3}"])
        # меню само перенумеровалось: резервов стало два
        await h.send(USER, "/start")
        reserves = [b for r in self.menu()[2:] for b in r if (b.callback_data or "").startswith("r:")]
        self.assertEqual([(b.text, b.callback_data) for b in reserves],
                         [("Резерв 1", f"r:{item_id}:{R2}"), ("Резерв 2", f"r:{item_id}:{R3}")])
        self.assertEqual(app.updates.pending, {}, "людям ничего не рассылается")

    async def test_promote_other_reserve_keeps_order(self):
        h, app, tg = self.h, self.app, self.tg
        item_id = await self.chain()
        tg.dead_chats.add(CHAN)
        await app.links.check_chats()
        note = next(m for m in reversed(tg.chat(OWNER)) if m.markup and "x:promote" in str(m.markup))
        await h.click(OWNER, f"x:promote:{item_id}:{R3}", note.id)
        self.assertEqual(app.store.items[item_id].chain, [R3, R1, R2])
        self.assertIn("✅ ⭐️ Основной чат", tg.messages[(OWNER, note.id)].text, "уведомление обновилось")

    async def test_old_reserve_button_after_shift(self):
        h, tg = self.h, self.tg
        item_id = await self.chain(1)
        await h.send(USER, "/start")
        tg.dead_chats.add(CHAN)
        await self.app.links.check_chats()  # R1 стал основным
        await h.click(USER, f"r:{item_id}:{R1}")  # кнопка резерва из старого меню
        self.assertIn(f"L{R1}", join_url(h.link_msg(USER)), "старый резерв стал основным - ссылка всё равно выдана")

    async def test_dead_reserve_popup(self):
        h, tg = self.h, self.tg
        item_id = await self.chain(2)
        await h.send(USER, "/start")
        tg.dead_chats.add(R2)
        await self.app.links.check_chats()
        self.assertIn("резерв <b>REZERV 2</b> недоступен", tg.last(OWNER).text)
        before = len(h.link_msgs(USER))
        await h.click(USER, f"r:{item_id}:{R2}")
        self.assertEqual(len(h.link_msgs(USER)), before)

    async def test_auto_match_by_name_and_type(self):
        h, app, tg = self.h, self.app, self.tg
        cruise = await h.make_item("CRUISE", CHAN, "CRUISE")
        news = await h.make_item("NEWS", -1301, "NEWS Cruise")
        await app.db.execute("UPDATE chats SET type = 'supergroup' WHERE id = ?", (CHAN,))
        await app.db.execute("UPDATE items SET match_key = 'cruise' WHERE id = ?", (cruise,))
        await app.db.execute("UPDATE items SET match_key = 'news' WHERE id = ?", (news,))
        await app.reload()
        await h.bot_status(-1401, type_="supergroup", title="CRUISE REZERV 4", by=99)
        await h.bot_status(-1402, type_="channel", title="Cruise NEWS RZ", by=99)
        self.assertEqual(app.store.items[cruise].chain, [CHAN, -1401])
        self.assertEqual(app.store.items[news].chain, [-1301, -1402], "канал ушёл к каналам, хоть в названии и cruise")
        self.assertIn("сам встал в цепочку", tg.last(OWNER).text)

    async def test_unknown_chat_one_tap(self):
        h, app, tg = self.h, self.app, self.tg
        item_id = await h.make_item()
        await h.bot_status(-1500, title="Что-то новое", by=99)
        note = tg.last(OWNER)
        self.assertIn("В какую цепочку", note.text)
        self.assertEqual(note.markup.inline_keyboard[0][0].callback_data, f"x:chadd:{item_id}:-1500")
        await h.click(OWNER, f"x:chadd:{item_id}:-1500", note.id)
        self.assertEqual(app.store.items[item_id].reserves, [-1500])
        await h.bot_status(-1600, title="Вторая кнопка", by=99)
        await h.click(OWNER, "x:chnew:-1600", tg.last(OWNER).id)
        new = app.store.items[max(app.store.items)]
        self.assertEqual((new.label, new.chain), ("Вторая кнопка", [-1600]))

    async def test_links_are_made_by_generator_only(self):
        h, app, tg = self.h, self.app, self.tg
        item_id = await self.chain(1)
        await app.links.refill()
        await h.send(USER, "/start")
        await h.click(USER, f"i:{item_id}")
        await h.click(USER, f"r:{item_id}:{R1}")
        self.assertTrue(tg.link_creators)
        self.assertEqual(set(tg.link_creators), {GEN})

    async def test_generator_silent_in_private(self):
        h, tg = self.h, self.tg
        await h.send(USER, "/start", bot=h.gen)
        await h.send(OWNER, "/admin", bot=h.gen)
        own = [m for m in tg.messages.values() if m.bot_id == GEN and m.text not in ("/start", "/admin")]
        self.assertEqual(own, [], "генератор ничего не отправил")
        self.assertEqual(len([m for m in tg.messages.values() if m.bot_id == GEN]), 2, "и ничего не удалил")

    async def test_chain_admin_move_and_remove(self):
        h, app = self.h, self.app
        item_id = await self.chain()
        await h.admin(f"x:chmv:{item_id}:{R3}:-1")
        self.assertEqual(app.store.items[item_id].chain, [CHAN, R1, R3, R2])
        await h.admin(f"x:chrm:{item_id}:{R1}")
        self.assertEqual(app.store.items[item_id].chain, [CHAN, R3, R2])
        screen = await h.admin(f"a:chain:{item_id}")
        self.assertIn("⭐️ основной", screen.text)
        self.assertIn("· Резерв 2", screen.text)


class Mirrors(Base):
    async def test_create_and_use_mirror(self):
        h, app, tg = self.h, self.app, self.tg
        item_id = await h.make_item()
        mirror = await h.make_mirror(USER)
        self.assertEqual(mirror.id, MIRROR)
        self.assertIn("Зеркало готово: @links3000_bot", h.user_screen(USER).text)
        self.assertEqual(app.store.mirror_owners[USER], MIRROR)
        # токен не остался в чате
        self.assertFalse(any(MIRROR_TOKEN in (m.text or "") for m in tg.messages.values()))
        # в зеркале то же меню, ссылку делает генератор
        await h.send(OTHER, "/start", bot=mirror)
        menu = h.user_screen(OTHER, mirror).markup.inline_keyboard
        self.assertEqual(menu[0][0].callback_data, f"i:{item_id}")
        await h.click(OTHER, f"i:{item_id}", bot=mirror)
        self.assertTrue(join_url(h.link_msg(OTHER, mirror)).startswith("https://t.me/+"))
        self.assertEqual(tg.link_creators[-1], GEN)
        # владелец видит "Моё зеркало"
        await h.send(USER, "/start")
        self.assertEqual(h.user_screen(USER).markup.inline_keyboard[-1][0].text, "🪞 Моё зеркало")

    async def test_one_per_user_and_limit(self):
        h, app = self.h, self.app
        await h.make_mirror(USER)
        with self.assertRaises(MirrorError):
            await app.mirrors.create(USER, "3001:" + "B" * 35)
        await app.set_setting("mirror_limit", 1)
        await h.send(OTHER, "/start")
        await h.click(OTHER, "mir")
        self.assertIn("Зеркал уже максимум", h.user_screen(OTHER).text)
        with self.assertRaises(MirrorError):
            await app.mirrors.create(OTHER, "3002:" + "C" * 35)

    async def test_bad_token_rejected(self):
        h, app, tg = self.h, self.app, self.tg
        tg.dead_bots.add(3005)
        await h.send(USER, "/start")
        await h.click(USER, "mir")
        await h.click(USER, "mir:new")
        await h.send(USER, "3005:" + "D" * 35)
        self.assertIn("Токен не подходит", h.user_screen(USER).text)
        await h.send(USER, "привет")
        self.assertIn("не похоже на токен", h.user_screen(USER).text)
        self.assertEqual(app.store.mirrors, {})

    async def test_dead_token_removed_everywhere(self):
        h, app, tg = self.h, self.app, self.tg
        mirror = await h.make_mirror(USER)
        await h.send(OTHER, "/start", bot=mirror)
        await app.flush()
        tg.dead_bots.add(MIRROR)
        removed = await app.mirrors.check_tokens()
        await self.settle()
        self.assertEqual(removed, 1)
        self.assertNotIn(MIRROR, app.store.mirrors)
        self.assertNotIn(MIRROR, app.hub.bots)
        self.assertEqual(await app.db.fetchval("SELECT COUNT(*) FROM user_bots WHERE bot_id = ?", (MIRROR,)), 0)
        self.assertIn("токен больше не работает", tg.chat(USER, MAIN)[-1].text, "владельцу - через главного бота")

    async def test_unauthorized_during_work_removes_mirror(self):
        h, app, tg = self.h, self.app, self.tg
        mirror = await h.make_mirror(USER)
        tg.dead_bots.add(MIRROR)
        try:
            await mirror.send_message(OTHER, "x")
        except Exception:
            pass
        await self.settle()
        self.assertNotIn(MIRROR, app.store.mirrors)

    async def test_idle_warning_then_delete(self):
        h, app, tg = self.h, self.app, self.tg
        await h.make_mirror(USER)
        await app.flush()
        await app.db.execute("UPDATE mirrors SET last_activity = ?", (now() - 13 * 86400,))
        await app.reload()
        await app.mirrors.check_idle()
        self.assertIn("давно никто ничего не нажимал", tg.last(USER).text)
        await app.mirrors.check_idle()
        self.assertEqual(sum("давно никто" in (m.text or "") for m in tg.chat(USER)), 1, "предупреждение один раз")
        await app.db.execute("UPDATE mirrors SET last_activity = ?", (now() - 16 * 86400,))
        await app.reload()
        await app.mirrors.check_idle()
        self.assertEqual(app.store.mirrors, {})
        self.assertIn("больше 15 дней", tg.last(USER).text)

    async def test_activity_resets_warning(self):
        h, app = self.h, self.app
        mirror = await h.make_mirror(USER)
        await app.flush()
        await app.db.execute("UPDATE mirrors SET last_activity = ?, warned_at = 1", (now() - 13 * 86400,))
        await app.reload()
        await h.send(OTHER, "/start", bot=mirror)
        await app.flush()
        m = app.store.mirrors[MIRROR]
        self.assertIsNone(m.warned_at)
        self.assertGreater(m.last_activity, now() - 60)

    async def test_change_token_same_and_other_bot(self):
        h, app = self.h, self.app
        await h.make_mirror(USER)
        await h.click(USER, "mir")
        await h.click(USER, "mir:tok")
        new_token = "3000:" + "Z" * 35
        await h.send(USER, new_token)
        self.assertIn("Токен обновлён", h.user_screen(USER).text)
        self.assertEqual(app.store.mirrors[MIRROR].token, new_token)
        other = await app.mirrors.change_token(USER, "3001:" + "Y" * 35)
        self.assertEqual(other.id, 3001)
        self.assertEqual(list(app.store.mirrors), [3001])
        self.assertNotIn(MIRROR, app.hub.bots)

    async def test_owner_deletes_mirror(self):
        h, app = self.h, self.app
        await h.make_mirror(USER)
        await h.click(USER, "mir")
        await h.click(USER, "mir:del")
        await h.click(USER, "mir:del2")
        self.assertEqual(app.store.mirrors, {})
        self.assertIn("Зеркало удалено", h.user_screen(USER).text)

    async def test_owner_deletes_mirror_from_inside_it(self):
        h, app, tg = self.h, self.app, self.tg
        mirror = await h.make_mirror(USER)
        await h.send(USER, "/start", bot=mirror)
        await h.click(USER, "mir", bot=mirror)
        await h.click(USER, "mir:del", bot=mirror)
        await h.click(USER, "mir:del2", bot=mirror)
        self.assertEqual(app.store.mirrors, {})
        last = [m for m in tg.chat(USER, mirror.id)][-1]
        self.assertIn("Зеркало удалено", last.text, "в самом зеркале видно, что оно удалено")
        self.assertIn(f"t.me/{app.main_username}", last.markup.inline_keyboard[0][0].url, "кнопка в основной бот")

    async def test_no_admin_inside_mirror(self):
        h, tg = self.h, self.tg
        mirror = await h.make_mirror(USER)
        for cmd in ("/admin", "/mirror", "/help"):
            mid = await h.send(OWNER, cmd, bot=mirror)
            self.assertNotIn((OWNER, mid), tg.messages, f"{cmd} удалён")
        self.assertEqual([m for m in tg.chat(OWNER, MIRROR) if m.text not in (None,)], [],
                         "в зеркале нет ни админки, ни других команд - только /start")
        from aiogram.methods import SetMyCommands
        cmds = [c for c in tg.calls if isinstance(c, SetMyCommands)]
        self.assertEqual([x.command for x in cmds[-1].commands], ["start"])

    async def test_admin_deletes_mirror(self):
        h, app, tg = self.h, self.app, self.tg
        await h.make_mirror(USER)
        await h.admin(f"x:mirdel:{MIRROR}")
        self.assertEqual(app.store.mirrors, {})
        self.assertIn("удалил администратор", tg.last(USER).text)


class Broadcast(Base):
    async def test_each_user_once_through_last_used_bot(self):
        h, app, tg = self.h, self.app, self.tg
        mirror = await h.make_mirror(USER)          # USER: главный, потом зеркало (создавал в главном)
        await h.send(USER, "/start", bot=mirror)
        await h.send(OTHER, "/start", bot=mirror)    # OTHER: только зеркало
        await h.send(77, "/start")                   # 77: только главный
        await app.flush()
        await app.db.execute("UPDATE user_bots SET last_seen = last_seen + 100 WHERE user_id = ? AND bot_id = ?",
                             (USER, MIRROR))
        await h.admin("x:bcnew")
        await h.send(OWNER, "Всем привет")
        await h.admin("x:bcgo")
        await app.broadcaster.task
        cur = app.broadcaster.current
        self.assertEqual((cur.sent, cur.bots), (4, 2))  # USER, OTHER, 77, OWNER
        got = {(m.chat_id, m.bot_id) for m in tg.messages.values() if m.text == "Всем привет"}
        self.assertEqual(got, {(USER, MIRROR), (OTHER, MIRROR), (77, MAIN), (OWNER, MAIN)})

    async def test_blocked_in_one_bot_falls_out(self):
        h, app, tg = self.h, self.app, self.tg
        await h.send(USER, "/start")
        tg.not_started.add((MAIN, USER))
        app.broadcaster.start_text(OWNER, "Привет", await app.broadcaster.audience("all"))
        await app.broadcaster.task
        self.assertEqual(app.broadcaster.current.blocked, 1)
        self.assertEqual(await app.db.fetchval("SELECT is_blocked FROM users WHERE id = ?", (USER,)), 1)
        self.assertNotIn(USER, [u for u, _ in await app.broadcaster.audience("all")])


class Backups(Base):
    async def test_backup_goes_to_channel_old_one_deleted(self):
        app, tg = self.app, self.tg
        await app.set_setting("backup_chat_id", -9000)
        await send_backup(app, "💾 Бэкап")
        first = tg.chat(-9000)
        self.assertEqual(len(first), 1)
        await asyncio.sleep(1.1)  # другое имя файла
        result = await send_backup(app, "💾 Бэкап")
        chan = tg.chat(-9000)
        self.assertEqual(len(chan), 1, "в канале только свежий бэкап")
        self.assertNotEqual(chan[0].id, first[0].id)
        self.assertIn("прошлый оттуда удалён", result)
        self.assertEqual(len(list(app.config.backup_dir.glob("backup_*.zip"))), 1, "на сервере только свежий")
        self.assertFalse(any(m.kind == "document" for m in tg.chat(OWNER)), "в личку бэкапы не идут")

    async def test_no_channel_stays_on_server(self):
        result = await send_backup(self.app, "💾 Бэкап")
        self.assertIn("только на сервере", result)
        self.assertFalse(any(m.kind == "document" for m in self.tg.messages.values()))

    async def test_restore_brings_mirrors_back(self):
        from bot.backup import make_backup, restore_backup
        h, app = self.h, self.app
        await h.make_mirror(USER)
        path = await make_backup(app)
        await app.mirrors.delete(MIRROR, "owner")
        self.assertNotIn(MIRROR, app.hub.bots)
        await restore_backup(app, path)
        self.assertIn(MIRROR, app.store.mirrors)
        self.assertIn(MIRROR, app.hub.bots)


class Webhook(Base):
    class Req:
        def __init__(self, bot_id, secret, body):
            self.match_info = {"bot_id": str(bot_id)}
            self.headers = {"X-Telegram-Bot-Api-Secret-Token": secret}
            self._body = body

        async def json(self):
            return self._body

    async def test_secret_checked_and_update_processed(self):
        app, hub, tg = self.app, self.app.hub, self.tg
        body = {"update_id": 1, "message": {"message_id": 5, "date": 0, "chat": {"id": USER, "type": "private"},
                                            "from": Harness.user(USER), "text": "/start",
                                            "entities": [{"type": "bot_command", "offset": 0, "length": 6}]}}
        bad = await hub.handle_webhook(self.Req(MAIN, "wrong", body))
        self.assertEqual(bad.status, 403)
        ok = await hub.handle_webhook(self.Req(MAIN, app.config.hook_secret(MAIN), body))
        self.assertEqual(ok.status, 200)
        await self.settle()
        self.assertIn("Привет", self.h.user_screen(USER).text)
        unknown = await hub.handle_webhook(self.Req(999, "x", body))
        self.assertEqual(unknown.status, 200, "удалённое зеркало: принимаем молча")


if __name__ == "__main__":
    unittest.main()


class WebhookMode(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from dataclasses import replace
        self._tmp = tempfile.TemporaryDirectory()
        self.h = Harness(Path(self._tmp.name))
        self.h.config = replace(self.h.config, webhook_base="https://cruise.example")
        await self.h.start()
        self.app, self.tg = self.h.app, self.h.tg

    async def asyncTearDown(self) -> None:
        await self.h.stop()
        self._tmp.cleanup()

    async def test_mirror_gets_webhook_and_it_heals(self):
        h, app, tg = self.h, self.app, self.tg
        await h.make_mirror(USER)
        self.assertEqual(tg.webhooks[MIRROR], "https://cruise.example/tg/3000")
        self.assertEqual(app.store.mirrors[MIRROR].hook, "https://cruise.example/tg/3000")
        self.assertEqual(app.hub.pollers, {}, "в режиме вебхуков нет polling")
        tg.webhooks.pop(MIRROR)  # владелец сбросил вебхук
        await app.mirrors.check_tokens()
        self.assertEqual(tg.webhooks[MIRROR], "https://cruise.example/tg/3000")
        # перезапуск: вебхук уже стоит - лишних запросов нет
        from aiogram.methods import SetWebhook
        before = sum(isinstance(c, SetWebhook) for c in tg.calls)
        await app.mirrors.start_all()
        self.assertEqual(sum(isinstance(c, SetWebhook) for c in tg.calls), before)


class GeneratorSwap(Base):
    """Главный бот снесли: бывший генератор становится главным (BOT_TOKEN), в GEN_TOKEN - новый генератор."""
    NEW_GEN = 4000

    async def restart(self, main_id: int, gen_id: int) -> None:
        await self.h.stop()
        self.h = await Harness(Path(self._tmp.name), main_id, gen_id, tg=self.tg).start()
        self.app = self.h.app

    async def test_old_generator_becomes_main_no_downtime(self):
        h, tg = self.h, self.tg
        await self.app.set_setting("pool_size", 0)
        item_id = await self.chain(1)                  # CRUISE + REZERV 1, генератор 2000
        await self.restart(GEN, self.NEW_GEN)           # 2000 теперь главный, 4000 - новый генератор
        h, app = self.h, self.app
        await app.links.check_chats()
        item = app.store.items[item_id]
        self.assertEqual((item.chain, item.archived), ([CHAN, R1], []), "цепочка цела, ничего не в архиве")
        self.assertTrue(app.store.item_ready(item), "ссылки пока делает главный - бывший генератор")
        self.assertIn("Генератор сменился", tg.last(OWNER).text)
        await h.send(USER, "/start")
        await h.click(USER, f"i:{item_id}")
        self.assertEqual(tg.link_creators[-1], GEN, "ссылку сделал бывший генератор, теперь главный")
        # добавили нового генератора в основной чат
        tg.chat_bots.add(self.NEW_GEN)
        await h.bot_status(CHAN, title="CRUISE")
        self.assertIn((GEN, CHAN), tg.left, "главный вышел из чата, где уже есть новый генератор")
        self.assertIn("Генератор добавлен в <b>CRUISE</b>", tg.last(OWNER).text)
        await h.click(USER, f"r:{item_id}:{R1}")
        self.assertEqual(tg.link_creators[-1], GEN, "в резерв - всё ещё главный")
        await app.links.check_chats()
        self.assertEqual(app.store.chats[CHAN].via, self.NEW_GEN)
        await h.send(OTHER, "/start")
        await h.click(OTHER, f"i:{item_id}")
        self.assertEqual(tg.link_creators[-1], self.NEW_GEN, "в основной - уже новый генератор")
        self.assertEqual(app.store.items[item_id].archived, [])

    async def test_only_generator_replaced_chats_wait(self):
        tg = self.tg
        item_id = await self.chain(1)
        tg.chat_bots = {9999}                           # старого генератора снесли, новый ещё нигде
        await self.restart(MAIN, self.NEW_GEN)
        h, app = self.h, self.app
        await app.links.check_chats()
        item = app.store.items[item_id]
        self.assertEqual((item.chain, item.archived), ([CHAN, R1], []), "чаты не ушли в архив")
        self.assertFalse(app.store.item_ready(item))
        self.assertEqual({c.id for c in app.links.waiting()}, {CHAN, R1})
        tg.chat_bots = {self.NEW_GEN}
        await h.bot_status(CHAN, title="CRUISE")
        await h.bot_status(R1, title="REZERV 1")
        self.assertTrue(app.store.item_ready(app.store.items[item_id]))
        self.assertIn("Все чаты на месте", tg.last(OWNER).text)


class AdminPanel(Base):
    async def test_buttons_section_is_the_menu(self):
        h = self.h
        item_id = await self.chain(2)
        home = await h.admin("a:home")
        self.assertEqual(home.markup.inline_keyboard[0][0].callback_data, "a:items", "админка - обычная админка")
        self.assertNotIn("Оформление", str(home.markup), "оформления в /admin нет")
        kb = (await h.admin("a:items")).markup.inline_keyboard
        self.assertEqual(kb[0][0].callback_data, f"a:item:{item_id}", "сразу кнопки, как в меню")
        self.assertIn("Резервные чаты", kb[1][0].text)
        self.assertEqual([(x.text, x.callback_data) for x in kb[2]],
                         [("Резерв 1", f"a:chc:{item_id}:{R1}"), ("Резерв 2", f"a:chc:{item_id}:{R2}")])
        card = await h.admin(f"a:item:{item_id}")
        self.assertIn("<b>Чаты</b>", card.text)
        self.assertIn(f"x:promote:{item_id}:{R2}:c", str(card.markup), "сделать резерв основным - одно нажатие")
        self.assertIn("startgroup", str(card.markup), "добавить чат - сразу кнопка Telegram, без выбора из списка")
        self.assertNotIn("Вид кнопки", str(card.markup))
        await h.admin(f"x:promote:{item_id}:{R2}:c")
        self.assertEqual(self.app.store.items[item_id].chain, [R2, CHAN, R1])

    async def test_admin_changes_chats_but_not_design(self):
        h, app = self.h, self.app
        item_id = await self.chain(1)
        await h.admin("x:adnew2")
        await h.send(OWNER, "77")
        await h.send(77, "/admin")
        from bot.handlers.admin.core import admin_screens
        screen = lambda: h.tg.messages[(77, admin_screens[77])]  # noqa: E731
        self.assertEqual(screen().markup.inline_keyboard[0][0].callback_data, "a:items")
        await h.click(77, "a:items", admin_screens[77])
        self.assertEqual(screen().markup.inline_keyboard[0][0].callback_data, f"a:item:{item_id}")
        await h.click(77, f"a:item:{item_id}", admin_screens[77])
        self.assertNotIn("Вид кнопки", str(screen().markup))
        await h.click(77, f"x:promote:{item_id}:{R1}:c", admin_screens[77])
        self.assertEqual(app.store.items[item_id].chat_id, R1, "чаты админ меняет")
        self.assertNotIn("x:setsty", str(screen().markup), "цвета видит только владелец")
        await h.click(77, f"a:lay:{item_id}", admin_screens[77])
        self.assertIn("x:laymv", str(screen().markup), "двигать кнопки админ может")
        for cb in (f"a:idsg:{item_id}", "a:dsg", f"a:col:item:{item_id}", f"x:setsty:item:{item_id}:danger"):
            await h.click(77, cb, admin_screens[77])
            self.assertTrue(any(w in screen().text for w in ("Нет доступа", "только владелец")), cb)
        await h.click(77, f"x:lbl:item:{item_id}", admin_screens[77])
        await h.send(77, "⭐ Новое имя", entities=[{"type": "custom_emoji", "offset": 0, "length": 1,
                                                  "custom_emoji_id": "555"}])
        item = app.store.items[item_id]
        self.assertEqual((item.label, item.icon), ("Новое имя", None), "название можно, иконку - нет")


    async def test_add_chat_from_card_goes_to_this_chain(self):
        h, app = self.h, self.app
        item_id = await self.chain(1)
        other = await h.make_item("NEWS", -1301, "NEWS")
        await h.admin(f"a:item:{item_id}")              # открыли карточку CRUISE
        await h.bot_status(-1777, title="Что угодно")    # добавили генератора в чат прямо из Telegram
        self.assertEqual(app.store.items[item_id].chain[-1], -1777)
        self.assertNotIn(-1777, app.store.items[other].chain)

    async def test_secret_design_command(self):
        h, tg = self.h, self.tg
        await h.send(OWNER, "/oform")
        from bot.handlers.admin.core import admin_screens
        self.assertIn("Оформление", tg.messages[(OWNER, admin_screens[OWNER])].text)
        await h.admin("x:adnew2")
        await h.send(OWNER, "77")
        mid = await h.send(77, "/oform")
        self.assertNotIn((77, mid), tg.messages, "у админа такой команды нет - сообщение просто удалено")
        self.assertNotIn(77, admin_screens)
        mirror = await h.make_mirror(USER)
        mid = await h.send(OWNER, "/oform", bot=mirror)
        self.assertEqual([m for m in tg.chat(OWNER, MIRROR)], [], "и в зеркалах её нет")


class Website(Base):
    async def client(self):
        from aiohttp.test_utils import TestClient, TestServer
        from dataclasses import replace
        self.app.config = replace(self.app.config, webhook_base="https://cruisetop.info")
        c = TestClient(TestServer(self.app.hub.web_app(self.app.site.routes)))
        await c.start_server()
        self.addAsyncCleanup(c.close)
        return c

    async def test_public_page(self):
        h, app = self.h, self.app
        item_id = await self.chain(1)
        await h.make_mirror(OTHER)
        c = await self.client()
        r = await c.get("/")
        text = await r.text()
        self.assertEqual(r.status, 200)
        self.assertIn(f'href="/go/i{item_id}"', text)
        self.assertIn("@links3000_bot", text, "запасные боты")
        self.assertIn("Как попасть", text)
        self.assertIn("<video autoplay muted loop playsinline", text, "видео в шапке без звука")
        self.assertIn('href="/go/mirror"', text, "блок про зеркала с кнопкой создания")
        r = await c.get("/go/mirror", allow_redirects=False)
        self.assertEqual(r.headers["Location"], f"https://t.me/links{MAIN}_bot?start=mirror")
        await h.send(USER, "/start mirror")
        self.assertIn("Своё зеркало", h.user_screen(USER).text, "из сайта сразу экран создания зеркала")
        self.assertNotIn("<script", text)
        r = await c.get(f"/go/i{item_id}", allow_redirects=False)
        self.assertEqual(r.headers["Location"], f"https://t.me/links{MAIN}_bot?start=i{item_id}",
                         "клик ведёт в актуального главного бота")
        await app.flush()
        self.assertEqual(app.store.setting("site_clicks")["total"][f"i{item_id}"], 1, "клик посчитан")
        v = await c.get("/static/hero.mp4", headers={"Range": "bytes=0-99"})
        self.assertEqual(v.status, 206, "видео отдаётся кусками - нужно для iPhone")
        self.assertEqual((await c.get("/go/mnobody_bot", allow_redirects=False)).headers["Location"], "/",
                         "чужие адреса через /go не пропускаем")

    async def test_admin_login_save_and_security(self):
        h, app = self.h, self.app
        item_id = await self.chain(1)
        c = await self.client()
        r = await c.get("/admin", allow_redirects=False)
        self.assertEqual((r.status, r.headers["Location"]), (302, "/admin/login"), "без входа на форму логина")
        home = await h.admin("a:home")
        self.assertNotIn("x:weblogin", str(home.markup), "в главном меню админки сайта нет")
        await h.admin("x:weblogin")
        msg = h.tg.last(OWNER)
        link = msg.markup.inline_keyboard[0][0].url
        self.assertTrue(link.startswith("https://cruisetop.info/admin/login?t="))
        path = link.replace("https://cruisetop.info", "")
        r = await c.get(path, allow_redirects=False)
        self.assertEqual(r.status, 302)
        c2 = await self.client()
        self.assertIn("устарела", await (await c2.get(path)).text(), "ссылка одноразовая")
        page = await c.get("/admin/site")
        self.assertEqual(page.status, 200)
        html = await page.text()
        import re
        csrf = re.search(r'name="csrf" value="([0-9a-f]+)"', html)[1]
        bad = await c.post("/admin/do", data={"csrf": "x", "op": "site_save", "title": "HACK"}, allow_redirects=False)
        self.assertEqual(bad.status, 403)
        ok = await c.post("/admin/do", allow_redirects=False, data={
            "csrf": csrf, "op": "site_save", "back": "site", "title": "CRUISE TOP", "tagline": "<b>x</b>", "cta": "Войти",
            "show_items": "on", "links": "Поддержка | @cruise_help\nкривая строка", "bt_0": "Правила", "bx_0": "Без спама",
            "mirrors_count": "3"})
        self.assertEqual(ok.status, 302)
        self.assertTrue(ok.headers["Location"].startswith("/admin/site?ok="))
        d = app.site.data()
        self.assertEqual((d["title"], d["links"]), ("CRUISE TOP", [{"label": "Поддержка",
                                                                    "url": "https://t.me/cruise_help"}]))
        self.assertEqual(d["hidden_items"], [item_id], "галочку сняли - кнопка спрятана")
        pub = await (await c.get("/")).text()
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", pub, "всё экранируется")
        self.assertNotIn(f"/go/i{item_id}", pub)
        self.assertIn("Правила", pub)
        from aiohttp import FormData
        form = FormData()
        for k, v in (("csrf", csrf), ("op", "site_video"), ("back", "site")):
            form.add_field(k, v)
        form.add_field("video", b"\x00\x00\x00\x18ftypmp42" + b"0" * 100, filename="v.mp4", content_type="video/mp4")
        up = await c.post("/admin/do", data=form, allow_redirects=False)
        self.assertIn("ok=", up.headers["Location"])
        self.assertTrue((app.config.data_dir / "site" / "hero.mp4").exists(), "своё видео сохранено")
        form = FormData()
        for k, v in (("csrf", csrf), ("op", "site_video"), ("back", "site")):
            form.add_field(k, v)
        form.add_field("video", b"not a video", filename="v.mp4", content_type="video/mp4")
        self.assertIn("err=", (await c.post("/admin/do", data=form, allow_redirects=False)).headers["Location"])
        for name in ("", "start", "buttons", "texts", "bots", "mirrors", "site", "settings"):
            self.assertEqual((await c.get(f"/admin/{name}".rstrip("/"))).status, 200, name)

    async def test_admin_cannot_get_web_login(self):
        h = self.h
        await h.admin("x:adnew2")
        await h.send(OWNER, "77")
        await h.send(77, "/admin")
        from bot.handlers.admin.core import admin_screens
        await h.click(77, "x:weblogin", admin_screens[77])
        self.assertFalse(any("admin/login" in str(m.markup) for m in h.tg.chat(77)))


class OneClickMirror(Base):
    async def test_two_ways_and_managed_bot_creation(self):
        h, app, tg = self.h, self.app, self.tg
        await h.send(USER, "/start")
        await h.click(USER, "mir")
        kb = h.user_screen(USER).markup.inline_keyboard
        self.assertEqual(kb[0][0].callback_data, "mir:man", "без Bot Management - только вручную")
        app.hub.can_manage = True
        await h.click(USER, "mir")
        kb = h.user_screen(USER).markup.inline_keyboard
        self.assertTrue(kb[0][0].url.startswith(f"https://t.me/newbot/links{MAIN}_bot/cruise_"), kb[0][0].url)
        await h.click(USER, "mir:man")
        man = h.user_screen(USER)
        self.assertIn("BotFather", man.text)
        self.assertTrue(man.markup.inline_keyboard[1][0].copy_text.text.startswith("cruise_"))
        # Telegram прислал: человек создал бота по ссылке
        await h.feed(managed_bot={"user": h.user(USER),
                                  "bot_user": {"id": 3500, "is_bot": True, "first_name": "Cruise",
                                               "username": "cruise_ab12c_bot"}})
        self.assertIn(3500, app.store.mirrors)
        self.assertEqual(app.store.mirror_owners[USER], 3500)
        self.assertIn("Зеркало готово", tg.last(USER).text)
        # второй бот тому же человеку - не подключаем
        await h.feed(managed_bot={"user": h.user(USER),
                                  "bot_user": {"id": 3501, "is_bot": True, "first_name": "C", "username": "c2_bot"}})
        self.assertNotIn(3501, app.store.mirrors)
        self.assertIn("уже есть зеркало", tg.last(USER).text)


class NoReserves(Base):
    async def test_main_dies_without_reserves_one_action_replace(self):
        h, app, tg = self.h, self.app, self.tg
        await app.set_setting("pool_size", 0)
        item_id = await h.make_item("🛳 CRUISE", CHAN, "CRUISE")
        tg.dead_chats.add(CHAN)
        await app.links.check_chats()
        note = tg.last(OWNER)
        self.assertIn("резервов нет", note.text)
        self.assertIn("startgroup", str(note.markup), "добавить новый чат прямо из уведомления")
        await h.bot_status(-1900, title="CRUISE NEW")   # добавили бота в новый чат, больше ничего
        self.assertEqual(app.store.items[item_id].chain, [-1900])
        await h.send(USER, "/start")
        await h.click(USER, f"i:{item_id}")
        self.assertIn("L-1900", join_url(h.link_msg(USER)))

    async def test_single_empty_button_takes_new_chat_even_later(self):
        h, app, tg = self.h, self.app, self.tg
        item_id = await h.make_item("🛳 CRUISE", CHAN, "CRUISE")
        await h.make_item("NEWS", -1301, "NEWS")
        tg.dead_chats.add(CHAN)
        await app.links.check_chats()
        app.pending_binds.clear()                      # прошло больше часа
        await h.bot_status(-1901, title="Новый", by=99)
        self.assertEqual(app.store.items[item_id].chain, [-1901], "единственная пустая кнопка забрала чат сама")
        self.assertIn("вместо снесённого", tg.last(OWNER).text)


SPARE1, SPARE2 = "5000:" + "S" * 35, "5001:" + "T" * 35


class TokenBank(Base):
    async def test_add_tokens_auto_replace_and_restart(self):
        h, app, tg = self.h, self.app, self.tg
        item_id = await self.chain(1)
        home = await h.admin("a:home")
        self.assertIn("в банке <b>0</b>", home.text)
        await h.admin("a:bots")
        await h.admin("x:bkadd")
        await h.send(OWNER, f"{SPARE1}\nмусор\n{SPARE2}\n{SPARE1}")
        screen = h.tg.messages[(OWNER, __import__("bot.handlers.admin.core", fromlist=["x"]).admin_screens[OWNER])]
        self.assertIn("links5000_bot", screen.text)
        self.assertEqual([s.id for s in await app.bank.spares()], [5000, 5001], "дубли не добавляются")
        # главного снесли
        tg.dead_bots.add(MAIN)
        app.hub.report_unauthorized(MAIN)
        await self.settle()
        self.assertEqual(app.main.id, 5000, "главным стал первый из банка")
        self.assertEqual(app.store.setting("main_token"), SPARE1)
        self.assertEqual([s.id for s in await app.bank.spares()], [5001])
        self.assertTrue(any("Главный бот сменился" in (m.text or "") for m in tg.chat(OWNER, 5000)))
        self.assertEqual(app.gen.id, GEN, "генератор остался прежним, чаты не трогаем")
        h.bot = app.main
        await h.send(USER, "/start")
        await h.click(USER, f"i:{item_id}")
        self.assertEqual(tg.link_creators[-1], GEN, "ссылки выдаются сразу")
        self.assertTrue(h.link_msgs(USER), "человек получил ссылку от нового главного")
        # перезапуск: в .env старый токен, но берётся сохранённый
        await h.stop()
        self.h = await Harness(Path(self._tmp.name), MAIN, GEN, tg=tg).start()
        self.app = self.h.app
        self.assertEqual(self.app.main.id, 5000)

    async def test_bank_empty_alerts(self):
        app, tg = self.app, self.tg
        tg.dead_bots.add(MAIN)
        app.hub.report_unauthorized(MAIN)
        await self.settle()
        self.assertEqual(app.main.id, MAIN)
        self.assertTrue(any("в банке нет живых токенов" in (m.text or "") for m in tg.chat(OWNER, GEN)),
                        "предупреждение дошло другим ботом")

    async def test_start_message_screen(self):
        h, app = self.h, self.app
        cfg = await h.admin("a:cfg")
        self.assertEqual(cfg.markup.inline_keyboard[0][0].callback_data, "a:start", "стартовое в настройках сверху")
        scr = await h.admin("a:start")
        self.assertIn("x:htm:text:start", str(scr.markup))
        self.assertIn("x:med:text:start", str(scr.markup))
        await h.admin("x:htm:text:start")
        await h.send(OWNER, "Привет новый текст")
        scr = h.tg.messages[(OWNER, __import__("bot.handlers.admin.core", fromlist=["x"]).admin_screens[OWNER])]
        self.assertIn("Привет новый текст", scr.text)
        self.assertIn("x:strev", str(scr.markup), "можно вернуть прошлое")
        await h.admin("x:strev")
        self.assertNotIn("Привет новый текст", (await app.db.fetchone("SELECT html FROM texts WHERE key = 'start'"))["html"])

    async def test_item_card_color_and_move(self):
        h, app = self.h, self.app
        item_id = await self.chain(1)
        card = await h.admin(f"a:item:{item_id}")
        self.assertNotIn("x:setsty", str(card.markup), "в админке только чаты, оформление отдельно")
        self.assertIn(f"a:lay:{item_id}", str(card.markup))
        home = await h.admin("a:home")
        self.assertNotIn("a:dsg", str(home.markup), "оформления в админке нет")
        await h.send(OWNER, "/oform")
        dsg = await h.admin(f"a:idsg:{item_id}")
        self.assertIn(f"x:setsty:item:{item_id}:danger", str(dsg.markup), "цвет в одно нажатие")
        await h.admin(f"x:setsty:item:{item_id}:danger")
        self.assertEqual(app.store.items[item_id].style, "danger")


class WebAdminFull(Website):
    async def login(self, c):
        from bot.webauth import hash_password
        await self.app.set_setting("web_login", "boss")
        await self.app.set_setting("web_hash", hash_password("secret123"))
        r = await c.post("/admin/login", data={"login": "boss", "password": "secret123"}, allow_redirects=False)
        self.assertEqual(r.status, 302)
        import re
        return re.search(r'name="csrf" value="([0-9a-f]+)"', await (await c.get("/admin")).text())[1]

    async def test_password_login_and_throttle(self):
        c = await self.client()
        csrf = await self.login(c)
        self.assertTrue(csrf)
        c2 = await self.client()
        for _ in range(5):
            r = await c2.post("/admin/login", data={"login": "boss", "password": "wrong"})
            self.assertEqual(r.status, 403)
        r = await c2.post("/admin/login", data={"login": "boss", "password": "secret123"})
        self.assertEqual(r.status, 429, "после 5 ошибок пауза даже с верным паролем")

    async def test_edit_everything(self):
        h, app = self.h, self.app
        item_id = await self.chain(1)
        c = await self.client()
        csrf = await self.login(c)

        async def do(op, **data):
            r = await c.post("/admin/do", data={"csrf": csrf, "op": op, **data}, allow_redirects=False)
            self.assertEqual(r.status, 302)
            return r.headers["Location"]

        self.assertIn("ok=", await do("start_text", html="<b>Йо</b> {имя}"))
        self.assertIn("err=", await do("start_text", html="<script>x</script>"))
        row = await app.db.fetchone("SELECT html FROM texts WHERE key = 'start'")
        self.assertEqual(row["html"], "<b>Йо</b> {имя}")
        from aiohttp import FormData
        form = FormData()
        for k, v in (("csrf", csrf), ("op", "start_media"), ("back", "start")):
            form.add_field(k, v)
        form.add_field("file", b"\xff\xd8\xff" + b"0" * 200, filename="a.jpg", content_type="image/jpeg")
        r = await c.post("/admin/do", data=form, allow_redirects=False)
        self.assertIn("ok=", r.headers["Location"])
        row = await app.db.fetchone("SELECT media_id FROM texts WHERE key = 'start'")
        self.assertEqual(app.media.get(row["media_id"]).kind, "photo")
        page = await (await c.get("/admin/start")).text()
        self.assertIn(f"/admin/media/{row['media_id']}", page)
        self.assertEqual((await c.get(f"/admin/media/{row['media_id']}")).status, 200)
        await h.send(USER, "/start")
        self.assertEqual(h.tg.last(USER).kind, "photo", "люди видят новое медиа")
        await do("start_nomedia")
        self.assertIsNone((await app.db.fetchone("SELECT media_id FROM texts WHERE key = 'start'"))["media_id"])
        # кнопки
        await do("item_save", id=item_id, label="CRUISE NEW", style="success", mode="request", active="on")
        it = app.store.items[item_id]
        self.assertEqual((it.label, it.style, it.mode, it.show_reserves), ("CRUISE NEW", "success", "request", False))
        await do("chain_promote", item=item_id, chat=R1)
        self.assertEqual(app.store.items[item_id].chat_id, R1)
        await do("item_new", label="Поддержка", url="@cruise_help")
        self.assertTrue(any(i.label == "Поддержка" and i.kind == "url" for i in app.store.items.values()))
        await do("item_move", id=item_id, dir="down")
        await do("text_save", key="flood", html="Тише")
        self.assertIn("err=", await do("text_save", key="nope", html="x"))
        # токены
        loc = await do("bank_add", tokens=SPARE1)
        self.assertIn("ok=", loc)
        self.assertEqual([s.id for s in await app.bank.spares()], [5000])
        await do("settings", ttl="30")
        self.assertEqual(app.store.setting("link_ttl_minutes"), 30)
        await do("mirror_settings", limit="100", idle="10", prefix="Cr-uise!", enabled="on")
        self.assertEqual((app.store.setting("mirror_limit"), app.store.setting("mirror_prefix")), (100, "cruise"))
        for name in ("", "start", "buttons", "texts", "bots", "mirrors", "site", "settings"):
            self.assertEqual((await c.get(f"/admin/{name}".rstrip("/"))).status, 200, name)
        # смена пароля сбрасывает входы
        await do("web_auth", login="boss2", password="newpass99", password2="newpass99")
        r = await c.get("/admin", allow_redirects=False)
        self.assertEqual(r.headers.get("Location"), "/admin/login")


class SimpleTexts(Base):
    async def test_old_default_texts_are_replaced_custom_kept(self):
        from bot.seed import apply_seed
        db = self.app.db
        old = "✨ <b>Добро пожаловать, {имя}!</b>\n\nВыберите чат или канал ниже - бот выдаст персональную ссылку для входа."
        await db.execute("UPDATE texts SET html = ? WHERE key = 'start'", (old,))
        await db.execute("UPDATE texts SET html = 'Мой текст' WHERE key = 'flood'")
        await db.execute("UPDATE buttons SET label = '🛟 Резервные чаты · вступите заранее' WHERE key = 'reserves_title'")
        await apply_seed(db)
        self.assertIn("Привет, {имя}", await db.fetchval("SELECT html FROM texts WHERE key = 'start'"))
        self.assertEqual(await db.fetchval("SELECT html FROM texts WHERE key = 'flood'"), "Мой текст")
        self.assertEqual(await db.fetchval("SELECT label FROM buttons WHERE key = 'reserves_title'"),
                         "🛟 Резервные чаты · вступи заранее")
        for path in ("bot/seed.json",):
            text = open(path, encoding="utf-8").read()
            self.assertFalse(any(ch in text for ch in "«»—"), "без ёлочек и длинных тире")
            self.assertNotIn(" - ", text)


class AdsV2(Base):
    async def make_ad(self, text="Казино X\nБонус 200%") -> int:
        await self.h.admin("x:adnew")
        await self.h.send(OWNER, text, reply_markup={"inline_keyboard": [[{"text": "Забрать", "url": "https://t.me/x"}]]})
        return max(self.app.store.ads)

    async def test_build_in_bot_where_preview_and_autodelete(self):
        h, app, tg = self.h, self.app, self.tg
        await h.admin("x:adnew")
        await h.admin("x:adbuild")
        ad_id = max(app.store.ads)
        scr = await h.admin(f"a:adb:{ad_id}")
        self.assertIn("Пост рекламы", scr.text)
        await h.admin(f"x:adrun:{ad_id}:start")
        self.assertEqual(app.store.ads[ad_id].status, "draft", "пустой пост не запускается")
        await h.admin(f"x:adtxt:{ad_id}")
        await h.send(OWNER, "Супер канал")
        self.assertEqual(app.store.ads[ad_id].title, "Супер канал", "название из текста")
        await h.admin(f"x:adbtn:{ad_id}")
        await h.send(OWNER, "Вступить | https://t.me/super")
        # где показывать: отдельный экран
        where = await h.admin(f"a:adwh:{ad_id}")
        self.assertEqual(len([r for r in where.markup.inline_keyboard if r[0].callback_data.startswith("x:adpl")]), 5)
        await h.admin(f"x:adpl:{ad_id}:mirror")
        self.assertIn("mirror", app.store.ads[ad_id].placements)
        # предпросмотр с закрытием
        await h.admin(f"x:adprev:{ad_id}")
        prev = tg.last(OWNER)
        self.assertEqual(prev.markup.inline_keyboard[-1][0].callback_data, "pvx")
        await h.click(OWNER, "pvx", prev.id)
        self.assertNotIn((OWNER, prev.id), tg.messages, "предпросмотр закрылся")
        # автоудаление
        await h.admin(f"x:adset1:{ad_id}:delete_after:10")
        await h.admin(f"x:adrun:{ad_id}:start")
        await h.send(USER, "/start")
        ad_msg = tg.last(USER)
        self.assertIn("Супер канал", ad_msg.text)
        self.assertIsNone(next((r for r in ad_msg.markup.inline_keyboard if r[0].callback_data == "pvx"), None),
                          "у людей нет кнопки закрыть")
        await app.ads.delete_due()
        self.assertIn((USER, ad_msg.id), tg.messages, "ещё рано")
        await app.db.execute("UPDATE ad_deletes SET at = 0")
        self.assertEqual(await app.ads.delete_due(), 1)
        self.assertNotIn((USER, ad_msg.id), tg.messages, "реклама удалилась сама")

    async def test_rotation_and_new_placements(self):
        h, app, tg = self.h, self.app, self.tg
        await app.set_setting("ad_gap_minutes", 0)
        a1 = await self.make_ad("Первая")
        a2 = await self.make_ad("Вторая")
        for a in (a1, a2):
            await h.admin(f"x:adrun:{a}:start")
        seen = []
        for _ in range(4):
            await h.send(USER, "/start")
            seen.append(tg.last(USER).text.split("\n")[0])
        self.assertEqual(seen, ["Первая", "Вторая", "Первая", "Вторая"], "по кругу")
        # резерв и вступление
        item_id = await self.chain(1)
        for a in (a1, a2):
            await h.admin(f"x:adpl:{a}:start")
        await h.admin(f"x:adpl:{a2}:link")      # вторая только при вступлении
        await h.admin(f"x:adpl:{a2}:join")
        await h.admin(f"x:adpl:{a1}:link")      # первая только на резерве
        await h.admin(f"x:adpl:{a1}:reserve")
        before = app.store.ads[a1].views
        await h.click(USER, f"r:{item_id}:{R1}", h.app.screens[(MAIN, USER)].message_id)
        self.assertEqual(app.store.ads[a1].views, before + 1, "реклама на резерве")
        link = join_url(h.link_msg(USER))
        await h.joined(R1, USER, link)
        await self.settle()
        self.assertIn("Вторая", tg.last(USER).text, "реклама после вступления")


class BroadcastV2(Base):
    async def test_audiences_and_autobroadcast(self):
        h, app, tg = self.h, self.app, self.tg
        item_id = await self.chain(1)
        await h.send(USER, "/start")
        await h.click(USER, f"i:{item_id}")
        await h.send(OTHER, "/start")
        await h.make_mirror(OTHER)
        counts = {k: n for k, _, n in await app.broadcaster.audience_counts()}
        self.assertEqual(counts["all"], 3)              # владелец, USER, OTHER
        self.assertEqual(counts[f"i{item_id}"], 1, "брал ссылку только USER")
        self.assertEqual(counts["mirrors"], 0)
        who = await h.admin("a:bcwho:auto")
        self.assertTrue(any("Брали ссылку" in r[0].text for r in who.markup.inline_keyboard))
        await h.admin(f"x:bcaud:auto:i{item_id}")
        # авторассылка
        await h.admin("x:abrun")
        self.assertFalse(app.autobc.on, "без постов не запускается")
        await h.admin("x:abadd")
        await h.send(OWNER, "Новости недели")
        await h.admin("x:abadd")
        await h.send(OWNER, "Конкурс")
        await h.admin("x:abrun")
        self.assertTrue(app.autobc.on)
        await app.autobc.tick()
        self.assertFalse(app.broadcaster.running, "первая через минуту, не сразу")
        await app.set_setting("autobc_next", 1)
        await app.autobc.tick()
        await app.broadcaster.task
        self.assertIn("Новости недели", tg.last(USER).text)
        self.assertNotIn("Новости недели", tg.last(OTHER).text or "", "OTHER не брал ссылку")
        await app.set_setting("autobc_next", 1)
        await app.autobc.tick()
        await app.broadcaster.task
        self.assertIn("Конкурс", tg.last(USER).text, "следующий по кругу")
        scr = await h.admin("a:abc")
        self.assertIn("👉 следующий", scr.text)

    async def test_quiet_hours_wait(self):
        app = self.app
        from bot.handlers.admin.broadcast import _parse_quiet
        self.assertEqual(_parse_quiet("23-9"), [23, 9])
        self.assertIsNone(_parse_quiet("25-9"))
        await app.set_setting("tz_offset", 0)
        await app.set_setting("autobc_quiet", [23, 9])
        night, day = 2 * 3600, 12 * 3600  # 02:00 и 12:00 по UTC
        self.assertTrue(app.autobc.quiet_now(night))
        self.assertFalse(app.autobc.quiet_now(day))

    async def test_one_time_compose_and_progress(self):
        h, app = self.h, self.app
        await h.send(USER, "/start")
        await h.admin("x:bcnew")
        await h.send(OWNER, "Всем привет")
        scr = await h.admin("a:bcc")
        self.assertIn("🚀 Отправить", str(scr.markup))
        await h.admin("x:bcprev")
        self.assertEqual(h.tg.last(OWNER).markup.inline_keyboard[-1][0].callback_data, "pvx")
        await h.admin("x:bcgo")
        await app.broadcaster.task
        self.assertIn("Всем привет", h.tg.last(USER).text)


class Robustness(unittest.IsolatedAsyncioTestCase):
    async def test_supervised_task_crash_triggers_restart(self):
        from bot.watchdog import Watchdog
        dog = Watchdog()
        stop = asyncio.Event()
        dog.stop_event = stop

        async def boom():
            raise RuntimeError("x")
        dog.supervise("boom", boom)
        await asyncio.wait_for(stop.wait(), 2)
        self.assertEqual(dog.exit_code, 1)

    async def test_cancel_is_not_a_crash(self):
        from bot.watchdog import Watchdog
        dog = Watchdog()
        stop = asyncio.Event()
        dog.stop_event = stop
        t = dog.supervise("sleep", lambda: asyncio.sleep(100))
        await asyncio.sleep(0)
        t.cancel()
        await asyncio.sleep(0.01)
        self.assertFalse(stop.is_set())


class ModeForAll(Base):
    async def test_set_mode_for_all_buttons(self):
        h, app = self.h, self.app
        a = await self.chain(1)
        b_id = await h.make_item("💬 CHAT", -1200, "CHAT")
        cfg = await h.admin("a:cfg")
        self.assertIn("a:modeall", str(cfg.markup))
        await h.send(USER, "/start")
        await h.click(USER, f"i:{a}")
        await h.admin("x:modeall:request")
        self.assertEqual({app.store.items[i].mode for i in (a, b_id)}, {"request"})
        open_links = await app.db.fetchval("SELECT COUNT(*) FROM invite_links WHERE user_id IS NOT NULL AND revoked = 0")
        self.assertEqual(open_links, 0, "выданные ссылки отозваны")
        new_id = await h.make_item("🆕 NEW", -1300, "NEW")
        self.assertEqual(app.store.items[new_id].mode, "request", "новые кнопки сразу по заявке")


class AdStartPosition(Base):
    async def make_ad(self):
        await self.h.admin("x:adnew")
        await self.h.send(OWNER, "Реклама Y")
        ad = max(self.app.store.ads)
        await self.h.admin(f"x:adrun:{ad}:start")
        await self.app.set_setting("ad_gap_minutes", 0)
        return ad

    async def test_before_and_delayed_after(self):
        h, app, tg = self.h, self.app, self.tg
        await self.make_ad()
        scr = await h.admin("a:adst")
        self.assertIn("x:adstp:before", str(scr.markup))
        # перед стартовым: реклама выше меню
        await h.admin("x:adstp:before")
        await h.send(USER, "/start")
        chat = [m for m in tg.chat(USER, MAIN) if m.text]
        self.assertIn("Реклама Y", chat[-2].text)
        self.assertIn("Привет", chat[-1].text)
        # после, с паузой: реклама приходит позже, ответ на /start не ждёт
        await h.admin("x:adstp:after")
        await h.admin("x:adstd:3")
        import bot.handlers.user as user_mod
        real_sleep = asyncio.sleep

        async def fast(sec, *a, **k):
            await real_sleep(0)
        user_mod.asyncio.sleep = fast
        try:
            await h.send(USER, "/start")
            self.assertIn("Привет", tg.last(USER).text, "сначала стартовое")
            await self.settle()
        finally:
            user_mod.asyncio.sleep = real_sleep
        self.assertIn("Реклама Y", tg.last(USER).text, "реклама пришла следом")


class GroupBroadcast(Base):
    GROUP = -5000

    def msg(self, uid, text, mid, reply=None):
        m = {"message_id": mid, "date": 0, "chat": {"id": self.GROUP, "type": "supergroup", "title": "Работа"},
             "from": Harness.user(uid), "text": text}
        if text.startswith("/"):
            m["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
        if reply:
            m["reply_to_message"] = reply
        return m

    async def test_post_and_rass_command(self):
        h, app, tg = self.h, self.app, self.tg
        await h.send(USER, "/start")
        post = self.msg(OWNER, "Большие новости", 10)
        post["reply_markup"] = {"inline_keyboard": [[{"text": "Читать", "url": "https://t.me/news"}]]}
        # чужая группа без привязки: молчим
        await h.feed(h.bot, message=self.msg(OWNER, "/rass", 11, reply=post))
        self.assertFalse(any(m.chat_id == self.GROUP for m in tg.messages.values()))
        # посторонний не может привязать
        await h.feed(h.bot, message=self.msg(USER, "/rassgroup", 12))
        self.assertEqual(app.store.setting("bc_group", 0), 0)
        await h.feed(h.bot, message=self.msg(OWNER, "/rassgroup", 13))
        self.assertEqual(app.store.setting("bc_group"), self.GROUP)
        await h.feed(h.bot, message=self.msg(OWNER, "/rass", 14, reply=post))
        confirm = [m for m in tg.messages.values() if m.chat_id == self.GROUP][-1]
        self.assertIn("Что сделать с постом", confirm.text)
        cb = {"id": "1", "from": Harness.user(OWNER), "chat_instance": "c", "data": "bg:go",
              "message": {"message_id": confirm.id, "date": 0, "text": confirm.text,
                          "chat": {"id": self.GROUP, "type": "supergroup", "title": "Работа"}}}
        await app.set_setting("bc_group_anyone", 0)
        await h.feed(h.bot, callback_query={**cb, "from": Harness.user(USER)})
        self.assertFalse(app.broadcaster.running, "когда только админы: посторонний нажать не может")
        await app.set_setting("bc_group_anyone", 1)
        await h.feed(h.bot, callback_query=cb)
        await app.broadcaster.task
        last = tg.last(USER)
        self.assertIn("Большие новости", last.text)
        self.assertEqual(last.markup.inline_keyboard[0][0].url, "https://t.me/news", "кнопки поста сохранились")
        scr = await h.admin("a:bcg")
        self.assertIn("Работа", scr.text)
        # тот же пост: показывать после /start
        await h.feed(h.bot, message=self.msg(OWNER, "/rass", 15, reply=post))
        confirm = [m for m in tg.messages.values() if m.chat_id == self.GROUP][-1]
        await h.feed(h.bot, callback_query={**cb, "data": "bg:start", "message": {**cb["message"], "message_id": confirm.id}})
        ad = max(app.store.ads)
        self.assertEqual((app.store.ads[ad].status, app.store.ads[ad].placements), ("active", {"start"}))
        await app.set_setting("ad_gap_minutes", 0)
        await h.send(USER, "/start")
        self.assertIn("Большие новости", tg.last(USER).text, "после /start")
        await h.feed(h.bot, callback_query={**cb, "data": f"bg:stop:{ad}", "message": {**cb["message"], "message_id": confirm.id}})
        self.assertEqual(app.store.ads[ad].status, "finished")
        # любой участник группы может рассылать (по умолчанию)
        await h.feed(h.bot, message=self.msg(USER, "/rass", 16, reply=post))
        self.assertIn("Что сделать с постом", [m for m in tg.messages.values() if m.chat_id == self.GROUP][-1].text)
        # другая группа: старая отвязывается
        await h.feed(h.bot, message={**self.msg(OWNER, "/rassgroup", 17), "chat": {"id": -6000, "type": "supergroup", "title": "Новая"}})
        self.assertEqual(app.store.setting("bc_group"), -6000)
        await h.feed(h.bot, message=self.msg(OWNER, "/rass", 18, reply=post))
        self.assertNotIn("Что сделать", [m for m in tg.messages.values() if m.chat_id == self.GROUP][-1].text,
                         "в старой группе /rass больше не работает")
