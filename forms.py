"""Step-by-step creation, settings and registration."""
import secrets

from aiogram.fsm.state import State, StatesGroup

from delivery import attachment
from game import parse_budget, require
from screens import BUDGET, CANCEL, back, card, show


class Form(StatesGroup):
    title = State()
    budget = State()
    participate = State()
    name = State()
    wishes = State()
    avoid = State()
    confirm = State()


async def begin(m, state, step, gid=None):
    await state.clear()
    await state.set_state(step)
    nonce = secrets.token_hex(4)
    await state.set_data(dict(gid=gid, nonce=nonce))
    if step == Form.title:
        await show(m, "🎄 Как назовём игру? Введите название до 48 символов.", back(gid) if gid else CANCEL)
    else:
        await budget_prompt(m, nonce, gid)


async def budget_prompt(m, nonce, gid):
    await show(m, BUDGET, ("Без ограничений", f"free:{nonce}"), back(gid) if gid else CANCEL)


async def join(m, db, state, uid, gid, code):
    g = await db.view(gid, uid, code)
    require(g["phase"] == "open", "Набор закрыт.")
    await state.clear()
    await state.set_state(Form.name)
    await state.set_data(dict(gid=gid, code=code, nonce=secrets.token_hex(4), wishes=[]))
    await show(m, f"🎄 {g['title']} · {g['budget']}\n\nНапишите имя и фамилию или узнаваемый ник. "
               "Имя будет видно организатору и вашему Санте.", CANCEL)


async def set_budget(m, db, state, uid, data, text):
    budget = parse_budget(text)
    gid = data["gid"]
    if gid:
        await db.change(gid, uid, "budget", budget)
        await state.clear()
        await card(m, db, uid, gid)
    else:
        await state.update_data(budget=budget)
        await state.set_state(Form.participate)
        await show(m, f"🎄 {data['title']}\n💰 {budget}\n\nБудете участвовать в обмене? "
                   "Если да, после создания заполните свою анкету.",
                   ("🎁 Да, участвую", f"create:{data['nonce']}:yes"),
                   ("Только организую", f"create:{data['nonce']}:no"), CANCEL)


async def confirm(m, state, data, avoid):
    require(len(avoid) <= 1000, "Сократите ответ до 1000 символов.")
    await state.update_data(avoid=avoid)
    await state.set_state(Form.confirm)
    await show(m, f"📋 {data['name']}\nПожеланий и вложений — {len(data['wishes'])}\n"
               f"Что не дарить — {avoid or 'ограничений нет'}\n\n"
               "После жеребьёвки это получит только ваш Санта. Сохранить анкету?",
               ("✅ Сохранить и участвовать", f"save:{data['nonce']}"),
               ("Заполнить заново", f"again:{data['nonce']}"), CANCEL, private=True)


async def form_click(m, db, state, uid, action, args):
    data = await state.get_data()
    step = await state.get_state()
    expected = {"free": Form.budget, "create": Form.participate, "next": Form.wishes,
                "skip": Form.avoid, "save": Form.confirm, "again": Form.confirm}
    require(data.get("nonce") == args[0] and step == expected[action].state,
            "Этот шаг уже завершён. Используйте последние кнопки.")
    gid = data["gid"]
    if action == "free":
        await set_budget(m, db, state, uid, data, "любой")
    elif action == "create":
        gid = await db.create(uid, data["title"], data["budget"])
        await state.clear()
        if args[1] == "yes":
            g = await db.view(gid, uid)
            await join(m, db, state, uid, gid, g["invite"])
        else:
            await card(m, db, uid, gid)
    elif action == "next":
        await state.set_state(Form.avoid)
        await show(m, "🚫 Чего лучше не дарить? Напишите одним сообщением.",
                   ("Пропустить", f"skip:{args[0]}"), CANCEL)
    elif action == "skip":
        await confirm(m, state, data, "")
    elif action == "again":
        await join(m, db, state, uid, gid, data["code"])
    elif action == "save":
        await db.register(gid, uid, data["code"], data["name"], data["wishes"], data["avoid"])
        await state.clear()
        await show(m, "✅ Анкета сохранена. Когда организатор запустит жеребьёвку, результат придёт сюда.")
        await card(m, db, uid, gid)


async def form_message(m, db, state):
    uid = m.from_user.id
    step = await state.get_state()
    data = await state.get_data()
    text = (m.text or "").strip()
    if step == Form.wishes.state:
        item = attachment(m)
        items = [*data["wishes"], item]
        await state.update_data(wishes=items)
        if not m.media_group_id or data.get("album") != m.media_group_id:
            await state.update_data(album=m.media_group_id)
            await show(m, "💌 Принято. Можно отправить ещё или перейти дальше.",
                       ("Дальше", f"next:{data['nonce']}"), CANCEL)
        return
    require(text, "Здесь нужен текст.")
    if step in (Form.name.state, Form.title.state):
        text = " ".join(text.split())
        require(len(text) <= 48, "Нужно не больше 48 символов.")
    if step == Form.title.state:
        gid = data["gid"]
        if gid:
            await db.change(gid, uid, "title", text)
            await state.clear()
            await card(m, db, uid, gid)
        else:
            await state.update_data(title=text)
            await state.set_state(Form.budget)
            await budget_prompt(m, data["nonce"], gid)
    elif step == Form.budget.state:
        await set_budget(m, db, state, uid, data, text)
    elif step == Form.name.state:
        await state.update_data(name=text)
        await state.set_state(Form.wishes)
        await show(m, "🎁 Что вам подарить?\n\nОтправьте одно или несколько сообщений. Подойдут текст, "
                   "ссылки, фотографии, видео и файлы. Не указывайте пароли, адрес и лишние личные данные."
                   "\n\nКогда закончите, нажмите «Дальше».",
                   ("Дальше · без пожеланий", f"next:{data['nonce']}"), CANCEL)
    elif step == Form.avoid.state:
        await confirm(m, state, data, text)
    else:
        await show(m, "Используйте кнопки под предыдущим сообщением или /start.")
