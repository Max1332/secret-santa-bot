import argparse
import asyncio
import logging
import os
from contextlib import suppress
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.methods import GetUpdates
from aiogram.types import BotCommand, FSInputFile, InputProfilePhotoStatic
from aiogram.utils.token import TokenValidationError
from dotenv import load_dotenv

from delivery import worker
from handlers import dispatcher
from screens import TITLE
from storage import Store

ROOT = Path(__file__).resolve().parent


async def confirm_polling(make_request, bot, method):
    result = await make_request(bot, method)
    if isinstance(method, GetUpdates):
        print("Telegram подтвердил получение обновлений (getUpdates).", flush=True)
        bot.session.middleware.unregister(confirm_polling)
    return result


async def profile(bot):
    await bot.set_my_name(name=TITLE)
    await bot.set_my_name(name=TITLE, language_code="ru")
    await bot.set_my_short_description(short_description="Соберите друзей, поделитесь желаниями и узнайте, кому дарите подарок 🎁")
    await bot.set_my_description(description="🎅 Играйте в Тайного Санту с друзьями!\n\n"
        "Создайте игру, выберите бюджет и отправьте ссылку друзьям. "
        "Когда все заполнят анкеты, запустите жеребьёвку. Каждый получит свой результат в личном чате.")
    await bot.set_my_commands(commands=[
        BotCommand(command="start", description="Главное меню"),
        BotCommand(command="games", description="Мои игры"),
        BotCommand(command="cancel", description="Прервать заполнение"),
        BotCommand(command="id", description="Узнать свой Telegram ID"),
    ])
    await bot.set_my_profile_photo(photo=InputProfilePhotoStatic(photo=FSInputFile(ROOT / "assets/avatar.jpg")))
    print("Имя, аватарка, описание и команды обновлены.")


async def main(set_profile=False):
    load_dotenv(ROOT / ".env", encoding="utf-8-sig")
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("В файле .env заполните BOT_TOKEN из @BotFather.")
    owner = os.getenv("OWNER_ID", "").strip() or "0"
    if not owner.isdecimal() or len(owner) > 18:
        raise SystemExit("OWNER_ID должен содержать только цифры Telegram ID.")
    try:
        bot = Bot(token)
    except TokenValidationError:
        raise SystemExit("Проверьте формат BOT_TOKEN в .env.") from None
    async with bot:
        me = await bot.get_me()
        if set_profile:
            return await profile(bot)
        if not int(owner):
            print("Панель владельца выключена. Получите свой ID через /id и укажите OWNER_ID в .env.")
        if (await bot.get_webhook_info()).url:
            raise SystemExit("У бота активен webhook. Перед запуском polling отключите его на прежнем сервере.")
        db_path = Path(os.getenv("SANTA_DB_PATH") or ROOT / "data" / "santa.db")
        db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        store = Store(db_path, int(owner))
        bot.session.middleware.register(confirm_polling)
        dp = dispatcher(store, me.username)
        await store.open()
        task = asyncio.create_task(worker(bot, store))
        try:
            print(f"{TITLE} запущен · @{me.username}", flush=True)
            await dp.start_polling(bot, close_bot_session=False, tasks_shutdown_timeout=15)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument("--profile", action="store_true", help="Установить имя, аватарку, описание и команды")
    logging.basicConfig(level=logging.WARNING)
    try:
        asyncio.run(main(parser.parse_args().profile))
    except TelegramAPIError as ex:
        raise SystemExit(f"Telegram недоступен ({type(ex).__name__}). Проверьте токен и соединение.") from None
    except KeyboardInterrupt:
        pass
