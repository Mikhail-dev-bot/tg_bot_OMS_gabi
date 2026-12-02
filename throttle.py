"""Ограничение частоты действий: защита от флуда нажатиями и сообщениями. Сотрудники без ограничений."""
import time

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery

import config


class Throttle(BaseMiddleware):
    def __init__(self, interval: float) -> None:
        self.interval = interval
        self._last: dict[int, float] = {}

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user is None or user.id in config.STAFF_IDS:
            return await handler(event, data)
        now = time.monotonic()
        if now - self._last.get(user.id, -999.0) < self.interval:
            if isinstance(event, CallbackQuery):
                try:
                    await event.answer()  # чтобы кнопка не «крутилась»
                except Exception:  # noqa: BLE001
                    pass
            return None
        self._last[user.id] = now
        if len(self._last) > 5000:  # не копим память
            self._last = {k: v for k, v in self._last.items() if now - v < 60}
        return await handler(event, data)
