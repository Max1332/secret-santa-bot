import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from aiogram.exceptions import TelegramForbiddenError, TelegramNetworkError
from aiogram.methods import SendMessage

from delivery import deliver
from game import RuleError, draw, parse_budget
from storage import Store


class Rules(unittest.TestCase):
    def test_budget(self):
        for text, expected in [("без ограничений", "Без ограничений"), ("0", "0 ₽"),
                               ("1 222 ₽", "1222 ₽"), ("от 50 до 9 999", "от 50 до 9999 ₽"),
                               ("500–1000", "от 500 до 1000 ₽"), ("до 50", "до 50 ₽"),
                               ("от 20", "от 20 ₽"), ("400-400", "400 ₽")]:
            self.assertEqual(parse_budget(text), expected)
        for text in ("", "50-2", "-2", "xyz", "до 40-50", "100.25"):
            with self.assertRaises(RuleError):
                parse_budget(text)

    def test_draw(self):
        for count in (3, 4, 5, 6, 11, 30, 101):
            for _ in range(40):
                bans = [(1, 2)] if count > 3 else []
                mapping = draw(range(count), bans)
                self.assertEqual(set(mapping.values()), set(range(count)))
                for a, b in mapping.items():
                    self.assertNotEqual(a, b)
                    self.assertNotEqual(mapping[b], a)
                    self.assertNotIn(tuple(sorted((a, b))), bans)
                u, seen = 0, set()
                while u not in seen:
                    seen.add(u)
                    u = mapping[u]
                self.assertEqual(len(seen), count)

    def test_tight_constraints(self):
        bans = [(a, b) for a in range(12) for b in range(a+1, 12) if b-a not in (1, 11)]
        self.assertEqual(len(draw(range(12), bans)), 12)
        with self.assertRaises(RuleError):
            draw(range(6), [(a, b) for a in range(3) for b in range(3, 6)])
        with self.assertRaises(RuleError):
            draw([1, 2], [])


class Storage(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Store(Path(tmp.name) / "test.db", 7)
        await self.db.open()
        self.addAsyncCleanup(self.db.close)
        self.gid = await self.db.create(1, "Тест", "100 ₽")
        self.code = (await self.view())["invite"]
        for uid in (2, 3, 4):
            await self.join(uid)

    async def view(self):
        return await self.db.view(self.gid, 1)

    async def join(self, uid):
        await self.db.register(self.gid, uid, self.code, f"Игрок {uid}", [], "")

    async def draw(self):
        await self.db.distribute(self.gid, 1, (await self.view())["revision"])

    async def test_race_restart_privacy(self):
        db, gid = self.db, self.gid
        revision = (await self.view())["revision"]
        await self.join(5)
        with self.assertRaises(RuleError):
            await db.distribute(gid, 1, revision)
        outcomes = await asyncio.gather(self.draw(), self.draw(), return_exceptions=True)
        self.assertEqual(sum(isinstance(x, RuleError) for x in outcomes), 1)
        result = await db.result(gid, 2)
        await db.close()
        await db.open()
        self.assertEqual(result, await db.result(gid, 2))
        self.assertIsNotNone(await db.next_job())
        for uid in (1, 7, 9):
            with self.assertRaises(RuleError):
                await db.result(gid, uid)
        with self.assertRaises(RuleError):
            await self.join(9)
        with self.assertRaises(RuleError):
            await db.change(gid, 2, "leave")
        self.assertNotIn("players", await db.view(gid, 2))
        self.assertNotIn("players", await db.view(gid, 7, admin=True))
        self.assertNotIn("wishes", (await self.view())["players"][0])

    async def test_invite_and_names(self):
        db, gid = self.db, self.gid
        await self.join(2)
        self.assertEqual(len((await self.view())["players"]), 3)
        with self.assertRaises(RuleError):
            await db.register(gid, 8, self.code, "иГРОК   2", [], "")
        await db.change(gid, 1, "exclude", (2, 3))
        with self.assertRaises(RuleError):
            await self.draw()
        self.assertIsNone(await db.next_job())
        await db.change(gid, 1, "remove", 2)
        self.assertFalse((await self.view())["bans"])
        with self.assertRaises(RuleError):
            await self.join(2)
        with self.assertRaises(RuleError):
            await db.by_link(self.code)

    async def test_owner(self):
        with self.assertRaises(RuleError):
            await self.db.admin(1, True)
        await self.db.admin(7, True)
        with self.assertRaises(RuleError):
            await self.db.create(1, "Новая", "500 ₽")
        await self.db.admin(7, False)
        await self.db.end(self.gid, 7, (await self.view())["revision"], True, True)
        self.assertEqual((await self.view())["phase"], "cancelled")
        self.assertEqual((await self.db.next_job())["kind"], "cancel")

    async def test_blocked_and_network(self):
        await self.draw()
        job = await self.db.next_job()
        bot = AsyncMock()
        method = SendMessage(chat_id=2, text="test")
        bot.send_message.side_effect = [TelegramForbiddenError(method, "blocked"), True]
        await deliver(bot, self.db, job)
        self.assertEqual(bot.send_message.call_args.args[0], 1)
        self.assertNotIn((await self.db.result(self.gid, job["uid"]))["name"], bot.send_message.call_args.args[1])
        job = await self.db.next_job()
        bot.send_message.side_effect = TelegramNetworkError(method, "offline")
        await deliver(bot, self.db, job)
        self.assertNotEqual((await self.db.next_job())["id"], job["id"])
        self.assertIsNotNone(await self.db.result(self.gid, job["uid"]))

    async def test_attachment_resume(self):
        for uid in (2, 3, 4):
            await self.db.register(self.gid, uid, self.code, f"Игрок {uid}",
                                   [{"type": "text", "text": "Первая часть"},
                                    {"type": "photo", "file": "test", "caption": ""}], "")
        await self.draw()
        bot = AsyncMock()
        job = await self.db.next_job()
        bot.send_photo.side_effect = TelegramNetworkError(SendMessage(chat_id=2, text="x"), "offline")
        await deliver(bot, self.db, job)
        self.assertEqual(bot.send_message.await_count, 2)
        await self.db.close()
        await self.db.open()
        await self.db.db.execute("UPDATE queue SET due=0")
        retry = await self.db.next_job()
        self.assertEqual(retry["progress"], 2)
        bot.send_photo.side_effect = None
        await deliver(bot, self.db, retry)
        self.assertEqual(bot.send_message.await_count, 2)
        self.assertEqual(bot.send_photo.await_count, 2)
        self.assertNotEqual((await self.db.next_job())["id"], job["id"])
