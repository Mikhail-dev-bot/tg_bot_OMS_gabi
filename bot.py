"""Точка входа: запускает бота (long polling)."""
import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, ErrorEvent
from aiohttp import web

import config
import db
from handlers import admin, client, products, promos, supplier

log = logging.getLogger("bot")


async def start_health_server() -> web.AppRunner | None:
    """Если задан PORT (платформа ждёт открытый порт), отвечаем «ok» на GET /. На Amvera не нужен.."""
    port = os.getenv("PORT")
    if not port:
        return None

    async def ok(_request):
        return web.Response(text="ok")

    app = web.Application()
    app.router.add_get("/", ok)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(port)).start()
    log.info("Health-сервер запущен на порту %s", port)
    return runner


async def on_error(event: ErrorEvent) -> bool:
    """Сетевые сбои Telegram и устаревшие нажатия не должны засорять лог страшными трейсбеками."""
    exc = event.exception
    if isinstance(exc, (TelegramNetworkError, TelegramRetryAfter)):
        log.warning("Сетевая ошибка Telegram, действие можно повторить: %s", exc)
    elif isinstance(exc, TelegramBadRequest) and "query is too old" in str(exc):
        log.info("Устаревшее нажатие кнопки пропущено")
    else:
        log.error("Ошибка в обработчике", exc_info=exc)
    return True


async def receipts_cleanup_loop() -> None:
    """Раз в 6 часов удаляет чеки старше RECEIPT_TTL_DAYS дней (файлы и записи)."""
    while True:
        try:
            n = await asyncio.to_thread(db.cleanup_receipts)
            if n:
                log.info("Удалено просроченных чеков: %s", n)
        except Exception:  # noqa: BLE001
            log.exception("Ошибка очистки чеков")
        await asyncio.sleep(6 * 3600)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not config.BOT_TOKEN:
        raise SystemExit("Не задан BOT_TOKEN. Укажите его в .env или в переменных окружения.")
    if not config.SUPPLIER_IDS:
        log.warning("SUPPLIER_IDS пуст: никто не получит заказы. Укажите Telegram ID поставщиков.")

    db.init()
    # таймаут короче стандартного: при сбое сети бот быстрее повторяет запрос, а не висит 60 секунд
    bot = Bot(config.BOT_TOKEN, session=AiohttpSession(timeout=30))
    dp = Dispatcher(storage=MemoryStorage())
    dp.errors.register(on_error)
    # Сначала роли сотрудников (их кнопки и состояния), клиентский сценарий последним
    dp.include_routers(admin.router, promos.router, products.router, supplier.router, client.router)

    await bot.set_my_commands([BotCommand(command="start", description="Главное меню")])
    runner = await start_health_server()
    cleanup = asyncio.create_task(receipts_cleanup_loop())
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot)
    finally:
        cleanup.cancel()
        if runner:
            await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
