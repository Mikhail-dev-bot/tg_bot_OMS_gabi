"""Общие помощники для работы с Telegram: устойчивые ответы на кнопки и правка сообщений."""
import logging

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.types import CallbackQuery, Message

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
