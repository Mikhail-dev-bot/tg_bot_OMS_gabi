"""Отправка сообщений поставщикам и клиентам (ошибки доставки не роняют бота)."""
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

import config

log = logging.getLogger(__name__)


async def to_suppliers(bot: Bot, text: str, reply_markup=None) -> None:
    for sid in config.STAFF_IDS:
        try:
            await bot.send_message(sid, text, reply_markup=reply_markup)
        except TelegramAPIError as e:
            # например, поставщик ещё не нажал /start у бота
            log.warning("Не удалось отправить сообщение поставщику %s: %s", sid, e)


async def to_admins(bot: Bot, text: str, reply_markup=None) -> int:
    """Сообщение администраторам (если админы не заданы, то поставщикам). Возвращает, скольким дошло."""
    sent = 0
    for aid in (config.ADMIN_IDS or config.STAFF_IDS):
        try:
            await bot.send_message(aid, text, reply_markup=reply_markup)
            sent += 1
        except TelegramAPIError as e:
            log.warning("Не удалось отправить сообщение админу %s: %s", aid, e)
    return sent


async def to_user(bot: Bot, user_id: int, text: str) -> None:
    try:
        await bot.send_message(user_id, text)
    except TelegramAPIError as e:
        log.warning("Не удалось отправить сообщение пользователю %s: %s", user_id, e)


async def file_to_suppliers(bot: Bot, file_id: str, caption: str, is_document: bool = False) -> None:
    """Пересылает поставщикам фото (или файл-картинку) чека."""
    for sid in config.STAFF_IDS:
        try:
            if is_document:
                await bot.send_document(sid, file_id, caption=caption)
            else:
                await bot.send_photo(sid, file_id, caption=caption)
        except TelegramAPIError as e:
            log.warning("Не удалось отправить чек поставщику %s: %s", sid, e)
