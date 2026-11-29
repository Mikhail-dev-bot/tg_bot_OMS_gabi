"""Общие помощники для работы с Telegram: устойчивые ответы на кнопки и правка сообщений."""
import logging

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramNetworkError
from aiogram.types import CallbackQuery, FSInputFile, InputMediaPhoto, Message

import config
import db

log = logging.getLogger(__name__)


async def safe_answer(cb: CallbackQuery, text: str | None = None, show_alert: bool = False) -> None:
    """Ответ на нажатие кнопки. Если запрос устарел или сеть мигнула, это не должно ломать сценарий."""
    try:
        await cb.answer(text, show_alert=show_alert)
    except (TelegramBadRequest, TelegramNetworkError) as e:
        log.info("cb.answer пропущен: %s", e)


def msg(target: Message | CallbackQuery) -> Message:
    return target.message if isinstance(target, CallbackQuery) else target


async def render(target: Message | CallbackQuery, text: str, kb=None) -> None:
    """Для кнопки правит текущее сообщение (с одним повтором при сетевой ошибке), для текста присылает новое."""
    if not isinstance(target, CallbackQuery):
        await target.answer(text, reply_markup=kb)
        return
    for attempt in (1, 2):
        try:
            await target.message.edit_text(text, reply_markup=kb)
            return
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e):
                await target.message.answer(text, reply_markup=kb)
            return
        except TelegramNetworkError:
            if attempt == 2:
                raise


def price_image_sources() -> list:
    """Исходная картинка из проекта (если не скрыта) и загруженные поставщиком."""
    items: list = []
    if db.get_setting("price_default_hidden") != "1" and config.PRICE_IMAGE.exists():
        items.append(FSInputFile(config.PRICE_IMAGE))
    items += [r["file_id"] for r in db.list_price_images()]
    return items


async def send_price_images(message: Message, caption: str = "Прайс") -> bool:
    """Отправляет картинки прайса: одну фото, несколько альбомом. Возвращает True, если что-то отправлено."""
    items = price_image_sources()
    if not items:
        return False
    try:
        if len(items) == 1:
            await message.answer_photo(items[0], caption=caption)
        else:
            media = [InputMediaPhoto(media=it, caption=caption if n == 0 else None) for n, it in enumerate(items)]
            await message.answer_media_group(media)
        return True
    except TelegramAPIError as e:
        log.warning("Альбом прайса не отправился, шлю по одной: %s", e)
    sent = False
    for it in items:
        try:
            await message.answer_photo(it, caption=caption if not sent else None)
            sent = True
        except TelegramAPIError as e:
            log.warning("Картинка прайса пропущена: %s", e)
    return sent
