"""Точка входа: запускает бота (long polling)."""
import asyncio
import logging
import os

from collections import deque
from time import monotonic

from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, ErrorEvent
from aiohttp import web

import config
import db
import digest
import notify
from handlers import admin, client, products, promos, supplier
from throttle import Throttle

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


_recent_errors: deque = deque(maxlen=20)
_last_alert = float("-inf")


async def on_error(event: ErrorEvent, bot: Bot) -> bool:
    """Сетевые сбои Telegram и устаревшие нажатия не должны засорять лог страшными трейсбеками."""
    exc = event.exception
    if isinstance(exc, (TelegramNetworkError, TelegramRetryAfter)):
        log.warning("Сетевая ошибка Telegram, действие можно повторить: %s", exc)
    elif isinstance(exc, TelegramBadRequest) and "query is too old" in str(exc):
        log.info("Устаревшее нажатие кнопки пропущено")
    else:
        log.error("Ошибка в обработчике", exc_info=exc)
        await _tell_user(event)
        await _alert_admins(bot, exc)
    return True


async def _tell_user(event: ErrorEvent) -> None:
    """Клиент не должен остаться в тишине, если что-то сломалось."""
    upd = event.update
    try:
        if upd.callback_query:
            await upd.callback_query.answer()
            await upd.callback_query.message.answer("⚠️ Что-то пошло не так. Попробуйте ещё раз или нажмите /start.")
        elif upd.message:
            await upd.message.answer("⚠️ Что-то пошло не так. Попробуйте ещё раз или нажмите /start.")
    except Exception:  # noqa: BLE001
        pass


async def _alert_admins(bot: Bot, exc: BaseException) -> None:
    """3 ошибки за 10 минут: одно сообщение админу, дальше не чаще раза в 30 минут."""
    global _last_alert
    now = monotonic()
    _recent_errors.append(now)
    recent = [t for t in _recent_errors if now - t < 600]
    if len(recent) >= 3 and now - _last_alert > 1800:
        _last_alert = now
        await notify.to_admins(bot, f"⚠️ В боте повторяются ошибки ({len(recent)} за 10 минут). Последняя: "
                                    f"{type(exc).__name__}: {str(exc)[:150]}. Подробности в логах Amvera.")


async def digest_loop(bot: Bot) -> None:
    """Раз в сутки после DIGEST_HOUR шлёт поставщикам сводку. Отметка в базе защищает от дублей при перезапуске."""
    while True:
        try:
            now = db.now_local()
            today = now.date().isoformat()
            if now.hour >= config.DIGEST_HOUR and db.get_setting("digest_last") != today:
                for text in await asyncio.to_thread(digest.build):
                    await notify.to_suppliers(bot, text)
                db.set_setting("digest_last", today)
        except Exception:  # noqa: BLE001
            log.exception("Ошибка утренней сводки")
        await asyncio.sleep(300)


async def backup_loop() -> None:
    """Раз в час проверяет, не пора ли обновить резервную копию базы."""
    while True:
        try:
            path = await asyncio.to_thread(db.backup_if_due)
            if path:
                log.info("Резервная копия базы обновлена: %s", path)
        except Exception:  # noqa: BLE001
            log.exception("Ошибка резервного копирования")
        await asyncio.sleep(3600)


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
    dp.message.outer_middleware(Throttle(0.6))
    dp.callback_query.outer_middleware(Throttle(0.3))
    # Сначала роли сотрудников (их кнопки и состояния), клиентский сценарий последним
    dp.include_routers(admin.router, promos.router, products.router, supplier.router, client.router)

    await bot.set_my_commands([BotCommand(command="start", description="Главное меню")])
    runner = await start_health_server()
    cleanup = asyncio.create_task(receipts_cleanup_loop())
    backups = asyncio.create_task(backup_loop())
    digests = asyncio.create_task(digest_loop(bot))
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot)
    finally:
        cleanup.cancel()
        backups.cancel()
        digests.cancel()
        if runner:
            await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
