"""Private Telegram screens. All callback data is short ASCII."""
import json
from urllib.parse import quote

from aiogram.types import InlineKeyboardButton

from delivery import NO_PREVIEW, bought_button, keyboard, send_items
from game import require

TITLE = "Тайный санта"
PHASE = {"open": "🟢 Набор открыт", "closed": "🔒 Набор закрыт", "drawn": "🎁 Подарки распределены",
         "finished": "Игра завершена", "cancelled": "Игра отменена"}
HOME = ("🏠 Главное меню", "home")
CANCEL = ("Отмена", "home")
BUDGET = ("💰 Укажите бюджет в рублях одним сообщением.\n\n"
          "• 1000 — точная сумма\n• от 500 — только минимум\n• до 2000 — только максимум\n"
          "• 500–2000 — диапазон\n\nМожно ввести свои суммы или снять ограничения.")


def back(gid):
    return ("‹ К игре", f"game:{gid}")


async def show(m, text, *rows, private=False):
    return await m.answer(text, reply_markup=keyboard(*rows) if rows else None,
                          protect_content=private, link_preview_options=NO_PREVIEW)


async def home(m, owner=False):
    await show(m, f"🎅 {TITLE}\n\nСоздайте игру для своей компании или перейдите по ссылке организатора."
               "\n\nКому вы дарите подарок, узнаете в этом чате после жеребьёвки.",
               ("🎄 Создать игру", "new"), ("🎁 Мои игры", "mine"), ("Как играть?", "help"),
               ("👑 Панель владельца", "admin") if owner else None)


def page_rows(items, page, prefix):
    pages = max(1, (len(items) + 9) // 10)
    p = max(0, min(page, pages - 1))
    rows = items[10*p:10*p+10]
    nav = []
    if p:
        nav.append(("‹ Назад", f"{prefix}:{p-1}"))
    if p+1 < pages:
        nav.append(("Дальше ›", f"{prefix}:{p+1}"))
    return rows + ([nav] if nav else [])


async def listing(m, db, uid, admin, page=0):
    games = await db.games(uid, admin)
    prefix = "all" if admin else "mine"
    action = "manage" if admin else "game"
    buttons = [(f"{g['title']} · {PHASE[g['phase']]}", f"{action}:{g['id']}") for g in games]
    await show(m, ("Все игры" if admin else "🎁 Мои игры") if games else "Здесь пока нет игр.",
               *page_rows(buttons, page, prefix), ("‹ Панель владельца", "admin") if admin else HOME)


async def card(m, db, uid, gid, code=None):
    g = await db.view(gid, uid, code)
    p, host, phase = g["member"], g["is_host"], g["phase"]
    text = f"🎄 {g['title']}\n💰 {g['budget']}\n{PHASE[phase]}"
    if host:
        text += "\n\nВы организатор" + (" и участник." if p else ". Вы не участвуете в обмене.")
    if p:
        text += f"\nВаша анкета · {p['name']}"
    buttons = []
    if phase == "open":
        if host:
            buttons.append(("🔗 Пригласить друзей", f"link:{gid}"))
        if not p:
            buttons.append(("🎁 Участвовать", f"join:{gid}:{g['invite']}"))
    if phase == "drawn" and p:
        buttons.extend([("✉️ Мой результат", f"result:{gid}"), bought_button(gid, p["bought"])])
    if host:
        buttons.append(("👥 Участники", f"list:{gid}"))
    if phase in ("open", "closed"):
        if p:
            buttons.append(("📋 Моя анкета", f"profile:{gid}"))
        if host:
            buttons.extend([("🎲 Провести жеребьёвку", f"check:{gid}"),
                            ("Исключения", f"bans:{gid}"), ("⚙️ Настройки игры", f"settings:{gid}"),
                            ("🔒 Закрыть набор", f"closed:{gid}") if phase == "open" else
                            ("Открыть набор", f"open:{gid}")])
        if p:
            buttons.append(("Выйти из обмена", f"leave:{gid}"))
    if phase == "drawn" and host:
        buttons.append(("Завершить игру", f"finish:{gid}"))
    if host and phase in ("open", "closed", "drawn"):
        buttons.append(("Отменить игру", f"cancel:{gid}"))
    await show(m, text, *buttons, HOME)


async def invite(m, g, username):
    require(g["is_host"] and g["phase"] == "open")
    link = f"https://t.me/{username}?start={g['invite']}"
    text = f"🎅 {TITLE} · {g['title']}\n🎁 Бюджет — {g['budget']}\n\nДля участия откройте ссылку и нажмите «Старт»."
    kb = keyboard(back(g["id"]))
    kb.inline_keyboard.insert(0, [InlineKeyboardButton(text="Поделиться приглашением",
        url=f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(text, safe='')}")])
    await m.answer(f"{text}\n{link}", reply_markup=kb, link_preview_options=NO_PREVIEW)


async def roster(m, g, check=False):
    require(g["is_host"])
    gid = g["id"]
    members = g["players"]
    if check:
        require(g["phase"] in ("open", "closed"))
        require(len(members) >= 3, "Для жеребьёвки нужно хотя бы три участника.")
    lines = [f"👥 {g['title']} · участники"]
    for i, p in enumerate(members, 1):
        mark = ("✅ " if p["bought"] else "⬜ ") if g["phase"] in ("drawn", "finished") else ""
        lines.append(f"{i}. {mark}{p['name']}")
    if not members:
        lines.append("Пока никто не зарегистрировался.")
    if g["phase"] in ("drawn", "finished"):
        lines.append("\n✅ — подарок куплен.")
    for i in range(0, len(lines), 32):
        await show(m, "\n".join(lines[i:i+32]), private=True)
    if check:
        warning = "\nПри трёх участниках легко догадаться, кто ваш Санта." if len(members) == 3 else ""
        await show(m, f"Бюджет — {g['budget']}. Исключений — {len(g['bans'])}.\n"
                   "Все в списке? Бот закроет набор и сразу разошлёт результаты в личку. "
                   "Повторить жеребьёвку в этой игре нельзя." + warning,
                   ("🎲 Распределить и разослать", f"draw:{gid}:{g['revision']}"), back(gid))
    else:
        await show(m, "Список обновляется при нажатии кнопки.",
                   ("Обновить список", f"list:{gid}"),
                   ("Убрать участника", f"remove:{gid}") if members and g["phase"] in ("open", "closed") else None,
                   back(gid))


async def exclusions(m, g, page=0):
    gid = g["id"]
    names = {p["uid"]: p["name"] for p in g["players"]}
    rows = [(f"✕ {names[a]} ↔ {names[b]}", f"allow:{gid}:{a}:{b}") for a, b in g["bans"]]
    await show(m, "Эти участники не выпадут друг другу. Нажмите на пару, чтобы снять запрет."
               "\n\nЧем больше ограничений, тем проще угадать своего Санту.",
               *page_rows(rows, page, f"bans:{gid}"), ("＋ Добавить исключение", f"first:{gid}"), back(gid))


async def picker(m, g, action, first=None, page=0):
    gid = g["id"]
    prefix = f"{action}:{gid}" + (f":{first}" if first is not None else "")
    target = {"remove": "kick", "first": "second", "second": "exclude"}[action]
    members = {p["uid"]: p["name"] for p in g["players"]}
    if first is not None:
        require(first in members)
    text = {"remove": "Кого убрать?", "first": "Выберите первого участника.",
            "second": f"С кем нельзя объединять {members.get(first)}?"}[action]
    buttons = [(name, f"{target}:{gid}:" + (f"{first}:" if first else "") + str(u))
               for u, name in members.items() if u != first]
    require(buttons, "Недостаточно участников.")
    await show(m, text, *page_rows(buttons, page, prefix), back(gid))


async def profile(m, uid, g):
    p, gid = g["member"], g["id"]
    require(p and g["phase"] in ("open", "closed"))
    await show(m, f"📋 {p['name']}\nЧто не дарить — {p['avoid'] or 'ограничений нет'}\n\nПожелания",
               private=True)
    items = json.loads(p["wishes"])
    if items:
        await send_items(m.bot, uid, items)
    else:
        await show(m, "Буду рад сюрпризу!")
    await show(m, "Изменения доступны, пока открыт набор.",
               ("Заполнить заново", f"join:{gid}:{g['invite']}") if g["phase"] == "open" else None, back(gid))
