import asyncio
import json
import logging

from aiogram.exceptions import (
    TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter,
)
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions

from game import RuleError

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
FILES = ("photo", "animation", "video", "audio", "voice", "video_note", "sticker", "document")


def keyboard(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=name, callback_data=data) for name, data in
         ([row] if isinstance(row, tuple) else row)] for row in rows if row
    ])


def bought_button(gid, bought):
    return ("✅ Подарок куплен · отменить отметку", f"undo:{gid}") if bought else (
        "☐ Подарок куплен", f"buy:{gid}")


def text_with_links(text, entities):
    for ent in entities or []:
        if ent.url and ent.url.startswith(("https://", "http://")):
            text += "\n" + ent.url
    return text


def attachment(m):
    if m.text:
        return {"type": "text", "text": text_with_links(m.text, m.entities)}
    for kind in FILES:
        media = getattr(m, kind)
        if media:
            if kind == "photo":
                media = media[-1]
            return {"type": kind, "file": media.file_id,
                    "caption": text_with_links(m.caption or "", m.caption_entities)}
    raise RuleError("Пришлите текст, ссылку, фото, видео, файл, аудио или стикер.")


def parts(items):
    for item in items:
        if item["type"] == "text":
            text = item["text"]
        elif len(item["caption"]) > 1024:
            yield dict(item, caption="")
            text = item["caption"]
        else:
            yield item
            continue
        for i in range(0, len(text), 4000):
            if text[i:i+4000].strip():
                yield {"type": "text", "text": text[i:i+4000]}


async def send_items(bot, uid, items, store=None, job=None):
    for index, item in enumerate(parts(items), start=2):
        if job and index <= job["progress"]:
            continue
        kind = item["type"]
        if kind == "text":
            await bot.send_message(uid, item["text"], protect_content=True, link_preview_options=NO_PREVIEW)
        elif kind in FILES:
            kwargs = {kind: item["file"]}
            if item["caption"] and kind not in ("sticker", "video_note"):
                kwargs["caption"] = item["caption"]
            try:
                await getattr(bot, f"send_{kind}")(chat_id=uid, protect_content=True, **kwargs)
            except TelegramBadRequest:
                await bot.send_message(uid, "Одно вложение недоступно.", protect_content=True)
        if job:
            await store.record_sent(job, index)


async def send_result(bot, store, gid, uid, job=None):
    r = await store.result(gid, uid)
    wishes = json.loads(r["wishes"])
    text = (f"🎄 {r['title']}\n\n🎁 Ваш получатель — {r['name']}\n"
            f"Бюджет — {r['budget']}\n\n"
            f"🚫 Что не дарить\n{r['avoid'] or 'Ограничений нет'}\n\n"
            + ("💌 Пожелания ниже ↓" if wishes else "✨ Получатель будет рад сюрпризу!"))
    if not job or not job["progress"]:
        await bot.send_message(uid, text, protect_content=True, link_preview_options=NO_PREVIEW,
                               reply_markup=keyboard(bought_button(gid, r["bought"]), ("К игре", f"game:{gid}")))
        if job:
            await store.record_sent(job, 1)
    await send_items(bot, uid, wishes, store, job)


async def deliver(bot, store, job):
    gid, uid = job["game"], job["uid"]
    try:
        if job["kind"] == "result":
            await send_result(bot, store, gid, uid, job)
        else:
            await bot.send_message(uid, f"Игра «{job['title']}» отменена. Её результаты больше не действуют.")
    except RuleError:
        pass  # Game cancelled while a job was waiting.
    except TelegramRetryAfter as exc:
        await store.finish_job(job, exc.retry_after + 1)
        await asyncio.sleep(exc.retry_after)
        return
    except TelegramAPIError as exc:
        if not isinstance(exc, (TelegramBadRequest, TelegramForbiddenError)) and job["attempts"] < 5:
            await store.finish_job(job, 2 ** (job["attempts"] + 1))
            return
        if job["kind"] == "result":
            try:
                await bot.send_message(job["host"], f"«{job['title']}»\nНе удалось доставить результат "
                    f"участнику {job['name']}. Попросите открыть бота → «Мои игры» → «Мой результат».")
            except TelegramAPIError:
                logging.warning("Не удалось уведомить организатора.")
    await store.finish_job(job)


async def worker(bot, store):
    while True:
        try:
            job = await store.next_job()
            if job:
                await deliver(bot, store, job)
            await asyncio.sleep(0.1 if job else 0.8)
        except Exception as exc:
            logging.error("Сбой очереди (%s)", type(exc).__name__)
            await asyncio.sleep(5)
