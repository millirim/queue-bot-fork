import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

import admin
import bottom
from commute import telegram as commute
import config
import handlers
import logsink
import metrics
import replication
import updater
import web
from common import ActivityMiddleware, sync_menus
from db import Database

log = logging.getLogger("queue-bot")


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    metrics.install_log_feed()  # строки логов — ещё и в ленту «Live»
    logsink.install()  # те же логи — ещё и в базу, для панели админа
    if not config.BOT_TOKEN:
        raise SystemExit("Переменная окружения BOT_TOKEN не задана (токен от @BotFather).")
    if not config.CREATOR_IDS:
        log.warning("CREATOR_IDS не задан: заявки на регистрацию принимаются автоматически, панели админа нет")

    db = Database(config.DB_PATH)
    await db.connect()
    flusher = asyncio.create_task(logsink.flusher(db))
    update_watcher = None
    replicator = asyncio.create_task(replication.runner(db))  # копии базы на другие серверы (если настроены)
    collector = asyncio.create_task(metrics.collector(db))  # посекундные точки, нагрузка, сводка раз в минуту
    site = None

    bot = Bot(
        token=config.BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    dp["db"] = db
    dp.update.outer_middleware(ActivityMiddleware(db))  # «был в сети» в боте
    dp.update.outer_middleware(metrics.BotMetricsMiddleware(db))  # время обработки обновлений — в «Live»
    db.on_swap_ended = lambda kind, swap, who: handlers.swap_ended(bot, db, kind, swap, who)
    # Панель админа первой: в handlers последними стоят запасные обработчики, которые ловят всё подряд.
    dp.include_router(bottom.router)  # самым первым: нажатие нижней кнопки не должно попасть в ввод текста
    dp.include_router(admin.router)
    dp.include_router(commute.router)
    dp.include_router(handlers.router)

    await sync_menus(bot, db)  # команды и кнопка «Панель» — по ролям и по тому, кому открыта веб-панель

    reminders = asyncio.create_task(commute.reminders(bot, db))
    try:
        update_watcher = asyncio.create_task(updater.deliver_results(bot))  # итог обновления по кнопке — админу в чат
        site = await web.start(db, bot)  # веб-панель в том же процессе: та же база и те же уведомления
        me = await bot.get_me()
        log.info("Бот запущен: @%s, база: %s", me.username, config.DB_PATH)
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot)
    finally:
        log.info("Бот остановлен")
        reminders.cancel()
        await asyncio.gather(reminders, return_exceptions=True)
        flusher.cancel()
        collector.cancel()
        replicator.cancel()
        if update_watcher:
            update_watcher.cancel()
        if site:
            await site.cleanup()
        await logsink.flush(db)  # дописать последние строки
        await bot.session.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
