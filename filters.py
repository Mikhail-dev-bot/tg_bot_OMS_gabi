from aiogram.filters import BaseFilter
from aiogram.types import CallbackQuery, Message

import config


class IsSupplier(BaseFilter):
    """Поставщики (SUPPLIER_IDS)."""

    async def __call__(self, event: Message | CallbackQuery) -> bool:
        return event.from_user is not None and event.from_user.id in config.STAFF_IDS


class IsAdmin(BaseFilter):
    """Администраторы (ADMIN_IDS). Пока нигде не используется: роль зарезервирована."""

    async def __call__(self, event: Message | CallbackQuery) -> bool:
        return event.from_user is not None and event.from_user.id in config.ADMIN_IDS
