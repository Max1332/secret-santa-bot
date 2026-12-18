import unittest
from unittest.mock import AsyncMock

from aiogram import Bot
from aiogram.methods import SendMessage, SendPhoto
from aiogram.types import Update

from bot import profile
from delivery import deliver
from handlers import dispatcher
from storage import Store


class Journey(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Store(":memory:", 99)
        await self.db.open()
        self.addAsyncCleanup(self.db.close)
        self.bot = Bot("100000:fake", session=AsyncMock(return_value=True))
        self.dp = dispatcher(self.db, "test_santa_bot")
        self.addAsyncCleanup(self.dp.fsm.close)
        self.i = 0

    def sent(self):
        return [c.args[1] for c in self.bot.session.call_args_list if isinstance(c.args[1], SendMessage)]

    def button(self, prefix):
        for row in self.sent()[-1].reply_markup.inline_keyboard:
            for b in row:
                if b.callback_data and b.callback_data.split(":")[0] == prefix:
                    self.assertLessEqual(len(b.callback_data.encode()), 64)
                    return b.callback_data
        self.fail(f"Нет кнопки {prefix} под {self.sent()[-1].text}")

    async def event(self, uid, text=None, click=None, photo=False, group=False):
        self.i += 1
        user = {"id": uid, "is_bot": False, "first_name": "Test"}
        msg = {"message_id": self.i, "date": 1750000000, "from": user,
               "chat": {"id": -1 if group else uid, "type": "group" if group else "private"}}
        if click:
            msg["from"] = {"id": self.bot.id, "is_bot": True, "first_name": "Bot"}
            msg["text"] = "menu"
            obj = {"callback_query": {"id": str(self.i), "from": user, "message": msg,
                                      "data": click, "chat_instance": "abc"}}
        else:
            if photo:
                msg["photo"] = [{"file_id": f"photo-{uid}", "file_unique_id": "uniq", "width": 20, "height": 20}]
                msg["caption"] = "🎁"
            else:
                msg["text"] = text
            obj = {"message": msg}
        await self.dp.feed_update(self.bot, Update.model_validate({"update_id": self.i, **obj}))

    async def press(self, uid, name):
        await self.event(uid, click=self.button(name))

    async def signup(self, uid):
        await self.event(uid, f"Имя {uid}")
        await self.event(uid, f"https://example.org/{uid}")
        await self.event(uid, photo=True)
        await self.press(uid, "next")
        await self.event(uid, "Без сладкого")
        await self.press(uid, "save")
        self.assertIn("Ваша анкета", self.sent()[-1].text)

    async def test_full_journey(self):
        await self.event(1, "/start")
        await self.press(1, "new")
        await self.event(1, "Друзья")
        await self.event(1, "от 250 до 750")
        await self.press(1, "create")
        await self.signup(1)
        await self.press(1, "link")
        invite = self.sent()[-1].text.split("?start=")[1]
        for uid in (2, 3, 4):
            await self.event(uid, "/start " + invite)
            await self.press(uid, "join")
            await self.signup(uid)
        await self.event(1, "/games")
        await self.press(1, "game")
        await self.press(1, "bans")
        await self.press(1, "first")
        await self.press(1, "second")
        await self.press(1, "exclude")
        await self.press(1, "game")
        await self.press(1, "check")
        await self.press(1, "draw")
        self.assertIn("рассылает", self.sent()[-1].text)
        self.bot.session.reset_mock()
        for _ in range(4):
            job = await self.db.next_job()
            await deliver(self.bot, self.db, job)
        self.assertIsNone(await self.db.next_job())
        self.assertEqual(len(self.sent()), 8)
        files = [c.args[1] for c in self.bot.session.call_args_list if isinstance(c.args[1], SendPhoto)]
        self.assertEqual(len(files), 4)
        for uid in (1, 2, 3, 4):
            messages = [m for m in self.sent() if m.chat_id == uid]
            self.assertTrue(all(m.protect_content for m in messages))
            recipient = (await self.db.result(1, uid))["name"]
            self.assertIn(recipient, messages[0].text)
            self.assertIn("Без сладкого", messages[0].text)
            self.assertTrue(messages[1].text.endswith(recipient[-1]))
            self.assertEqual(next(p.photo for p in files if p.chat_id == uid), "photo-" + recipient[-1])
        await self.event(2, click="buy:1")
        await self.event(1, click="list:1")
        self.assertIn("✅ Имя 2", self.sent()[-2].text)
        await self.event(1, click="finish:1")
        await self.press(1, "end")
        self.assertIn("Игра завершена", self.sent()[-1].text)

    async def test_permissions(self):
        await self.event(2, "/start", group=True)
        self.assertFalse(self.sent())
        await self.event(2, "/admin")
        self.assertIn("недоступна", self.sent()[-1].text)
        await self.event(99, "/admin")
        await self.press(99, "pause")
        self.assertTrue(await self.db.admin(99))
        await self.press(99, "resume")
        await self.event(2, "/start")
        await self.press(2, "new")
        await self.event(2, "Коллеги")
        await self.press(2, "free")
        no = self.button("create").replace(":yes", ":no")
        await self.event(2, click=no)
        self.assertIn("Вы не участвуете", self.sent()[-1].text)
        await self.event(3, click="list:1")
        self.assertIn("ссылка устарела", self.sent()[-1].text)

    async def test_profile(self):
        await profile(self.bot)
        self.assertEqual(self.bot.session.call_args.args[1].__api_method__, "setMyProfilePhoto")
