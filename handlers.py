import logging

from aiogram import Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import CallbackQuery, Message

import forms
import screens as ui
from delivery import send_result
from game import RuleError, require
from screens import HOME, back, card, show


async def admin_panel(m, db, uid):
    paused = await db.admin(uid)
    await show(m, "👑 Панель владельца\n\nСоздание игр " + ("приостановлено." if paused else "разрешено.")
               + "\nАнкеты и результаты здесь скрыты.",
               ("Все игры", "all"),
               ("Разрешить создание игр", "resume") if paused else ("Приостановить создание игр", "pause"),
               HOME)


async def admin_click(m, db, uid, action, args):
    require(uid == db.owner)
    if action in ("admin", "pause", "resume"):
        if action != "admin":
            await db.admin(uid, action == "pause")
        return await admin_panel(m, db, uid)
    if action == "all":
        return await ui.listing(m, db, uid, True, int(args[0]) if args else 0)
    gid = int(args[0])
    g = await db.view(gid, uid, admin=True)
    if action == "manage":
        await show(m, f"Игра №{gid} · {g['title']}\n{ui.PHASE[g['phase']]}",
                   ("Остановить игру", f"stop:{gid}") if g["phase"] in ("open", "closed", "drawn") else None,
                   ("‹ Все игры", "all"))
    elif action == "stop":
        await show(m, f"Отменить игру «{g['title']}»? Участники получат уведомление. Это необратимо.",
                   ("Да, отменить игру", f"halt:{gid}:{g['revision']}"), ("Назад", "all"))
    else:
        await db.end(gid, uid, int(args[1]), cancel=True, admin=True)
        await admin_panel(m, db, uid)


async def host_click(m, db, uid, username, state, action, gid, args):
    g = await db.view(gid, uid)
    require(g["is_host"])
    if action in ("list", "check"):
        return await ui.roster(m, g, action == "check")
    if action == "draw":
        await db.distribute(gid, uid, int(args[0]))
        await show(m, "🎁 Жеребьёвка прошла. Бот рассылает результаты участникам.", back(gid))
        return
    if action in ("cancel", "finish"):
        title = "Отменить игру и уведомить всех участников?" if action == "cancel" else "Завершить игру?"
        await show(m, f"{g['title']}\n\n{title} Пары и пожелания будут удалены из базы. "
                   "Уже отправленные сообщения останутся у участников.",
                   ("Подтверждаю", f"end:{gid}:{action}:{g['revision']}"), back(gid))
        return
    if action == "end":
        await db.end(gid, uid, int(args[1]), cancel=args[0] == "cancel")
        await card(m, db, uid, gid)
        return
    require(g["phase"] in ("open", "closed"))
    if action == "link":
        await ui.invite(m, g, username)
    elif action == "settings":
        await show(m, f"⚙️ {g['title']}\n💰 {g['budget']}",
                   ("Название", f"title:{gid}"), ("Бюджет", f"budget:{gid}"),
                   ("Сменить ссылку", f"renew:{gid}"), back(gid))
    elif action in ("title", "budget"):
        await forms.begin(m, state, forms.Form.title if action == "title" else forms.Form.budget, gid)
    elif action == "renew":
        await show(m, "Старая ссылка перестанет работать. Заменить её?",
                   ("Сменить ссылку", f"rotate:{gid}"), back(gid))
    elif action in ("open", "closed", "rotate"):
        await db.change(gid, uid, action)
        await card(m, db, uid, gid)
    elif action in ("remove", "first", "second"):
        first = int(args.pop(0)) if action == "second" else None
        await ui.picker(m, g, action, first, int(args[0]) if args else 0)
    elif action in ("kick", "drop"):
        target = int(args[0])
        names = {p["uid"]: p["name"] for p in g["players"]}
        require(target in names)
        if action == "kick":
            await show(m, f"Убрать {names[target]}? Ссылка сменится, чтобы по ней нельзя было вернуться.",
                       ("Убрать", f"drop:{gid}:{target}"), back(gid))
        else:
            await db.change(gid, uid, "remove", target)
            await card(m, db, uid, gid)
    elif action == "bans":
        await ui.exclusions(m, g, int(args[0]) if args else 0)
    elif action in ("exclude", "allow"):
        await db.change(gid, uid, action, (int(args[0]), int(args[1])))
        await ui.exclusions(m, await db.view(gid, uid))
    else:
        require(False)


async def click(q, state, db, username):
    m, uid = q.message, q.from_user.id
    action, *args = q.data.split(":")
    if action in ("free", "create", "next", "skip", "save", "again"):
        return await forms.form_click(m, db, state, uid, action, args)
    if action in ("home", "new", "mine", "game", "admin"):
        await state.clear()
    if action == "home":
        return await ui.home(m, uid == db.owner)
    if action == "help":
        return await show(m, "🎅 Как играть\n\n1. Создайте игру или откройте приглашение.\n"
            "2. Заполните анкету и добавьте пожелания.\n3. Организатор проверит список и запустит жеребьёвку.\n"
            "4. Вы получите в личке имя и пожелания одного человека.\n5. Купив подарок, отметьте его галочкой."
            "\n\nНе пересылайте результат. В маленькой компании или при строгих исключениях "
            "другого Санту иногда можно вычислить.", HOME)
    if action == "new":
        return await forms.begin(m, state, forms.Form.title)
    if action == "mine":
        return await ui.listing(m, db, uid, False, int(args[0]) if args else 0)
    if action in ("admin", "pause", "resume", "all", "manage", "stop", "halt"):
        return await admin_click(m, db, uid, action, args)
    gid = int(args.pop(0))
    if action == "game":
        await card(m, db, uid, gid)
    elif action == "join":
        await forms.join(m, db, state, uid, gid, args[0])
    elif action == "profile":
        await ui.profile(m, uid, await db.view(gid, uid))
    elif action == "leave":
        await show(m, "Выйти из обмена? Анкета будет удалена.", ("Да, выйти", f"exit:{gid}"), back(gid))
    elif action == "exit":
        await db.change(gid, uid, "leave")
        await show(m, "Вы вышли из обмена.", ("Мои игры", "mine"))
    elif action == "result":
        await send_result(m.bot, db, gid, uid)
    elif action in ("buy", "undo"):
        await db.purchase(gid, uid, action == "buy")
        await card(m, db, uid, gid)
    else:
        await host_click(m, db, uid, username, state, action, gid, args)


def dispatcher(db, username):
    dp = Dispatcher(events_isolation=SimpleEventIsolation())
    router = Router()
    router.message.filter(F.chat.type == "private")
    router.callback_query.filter(F.message.chat.type == "private", F.data)

    @router.message(CommandStart())
    async def start(m: Message, state):
        await state.clear()
        args = m.text.split(maxsplit=1)
        if len(args) == 1:
            return await ui.home(m, m.from_user.id == db.owner)
        code = args[1]
        gid = await db.by_link(code)
        await card(m, db, m.from_user.id, gid, code)

    @router.message(Command("id"))
    async def identity(m: Message):
        await show(m, f"Ваш Telegram ID — {m.from_user.id}")

    @router.message(Command("admin"))
    async def admin(m: Message):
        await admin_panel(m, db, m.from_user.id)

    @router.message(Command("games", "cancel"))
    async def games(m: Message, state):
        await state.clear()
        await ui.listing(m, db, m.from_user.id, False)

    @router.message()
    async def form(m: Message, state):
        if not await state.get_state():
            return await ui.home(m, m.from_user.id == db.owner)
        await forms.form_message(m, db, state)

    @router.callback_query()
    async def callback(q: CallbackQuery, state):
        require(isinstance(q.message, Message) and q.message.chat.id == q.from_user.id)
        try:
            await q.answer()
        except TelegramBadRequest:
            pass
        await click(q, state, db, username)

    @dp.error()
    async def error(event):
        exc = event.exception
        if isinstance(exc, TelegramAPIError):
            logging.warning("Ошибка Telegram (%s)", type(exc).__name__)
            return True
        if not isinstance(exc, RuleError):
            logging.error("Ошибка обработки (%s)", type(exc).__name__)
        update = event.update
        m = update.callback_query.message if update.callback_query else update.message
        if isinstance(m, Message) and m.chat.type == "private":
            try:
                await show(m, str(exc) if isinstance(exc, RuleError) else "Не удалось выполнить действие. Попробуйте ещё раз.",
                           ("🎁 Мои игры", "mine"), HOME)
            except TelegramAPIError:
                pass
        return True

    dp.include_router(router)
    return dp
