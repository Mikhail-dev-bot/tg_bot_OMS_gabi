"""Настройки бота. Всё секретное берётся из переменных окружения (.env)."""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent

# Токен от @BotFather
BOT_TOKEN = os.getenv("BOT_TOKEN", "")

# Telegram ID поставщиков через запятую, например: 123456789,987654321
# Узнать свой ID можно у бота @userinfobot
def _ids(name: str) -> set[int]:
    return {int(x) for x in os.getenv(name, "").replace(" ", "").split(",") if x.isdigit()}


# Поставщики: получают новые заказы, управляют заказами, товарами и ценами
SUPPLIER_IDS = _ids("SUPPLIER_IDS")
# Администраторы: весь функционал клиента и поставщика + админ-панель (поиск и правка любых заказов).
# Получают новые заказы так же, как поставщики.
ADMIN_IDS = _ids("ADMIN_IDS")
# Все сотрудники: доступ к заказам, товарам, акциям, получение уведомлений
STAFF_IDS = SUPPLIER_IDS | ADMIN_IDS

# Реквизиты для предоплаты (показываются клиенту после заказа)
PAY_PHONE = os.getenv("PAY_PHONE", "+7 000 000-00-00")
PAY_BANK = os.getenv("PAY_BANK", "Банк")
PREPAY_PERCENT = int(os.getenv("PREPAY_PERCENT", "50"))

# Путь к базе SQLite. На Amvera постоянное хранилище смонтировано в /data (см. amvera.yml),
# поэтому база кладётся туда и переживает перезапуски и обновления.
_DEFAULT_DB = "/data/orders.db" if os.path.isdir("/data") else str(BASE_DIR / "data" / "orders.db")
DB_PATH = os.getenv("DB_PATH", _DEFAULT_DB)

# Часовой пояс, по которому считаются даты заказа
TZ = os.getenv("TZ_NAME", "Europe/Moscow")

# Заказ можно оформить не раньше чем через N дней
MIN_DAYS_AHEAD = int(os.getenv("MIN_DAYS_AHEAD", "2"))
# Клиент может сам перенести дату выдачи, только если до неё БОЛЬШЕ стольких дней; новая дата не раньше сегодня + столько дней.
CHANGE_DATE_MIN_DAYS = int(os.getenv("CHANGE_DATE_MIN_DAYS", "5"))
# Сколько ближайших дат показывать кнопками
DATE_BUTTON_DAYS = int(os.getenv("DATE_BUTTON_DAYS", "8"))

MAX_QTY = 100

# Выбор времени кнопками: часы с TIME_FROM по TIME_TO включительно
TIME_FROM = int(os.getenv("TIME_FROM", "8"))
TIME_TO = int(os.getenv("TIME_TO", "21"))

# Чеки предоплаты хранятся столько дней, потом удаляются автоматически
RECEIPT_TTL_DAYS = int(os.getenv("RECEIPT_TTL_DAYS", "30"))
RECEIPTS_DIR = os.getenv("RECEIPTS_DIR", str(Path(DB_PATH).parent / "receipts"))

# Утренняя сводка поставщику: во сколько (по TZ_NAME) и на сколько дней вперёд, кроме сегодняшнего
DIGEST_HOUR = int(os.getenv("DIGEST_HOUR", "8"))
DIGEST_DAYS = int(os.getenv("DIGEST_DAYS", "3"))

# Защита от злоупотреблений
MAX_ACTIVE_ORDERS = int(os.getenv("MAX_ACTIVE_ORDERS", "5"))        # активных заказов на клиента (сотрудники без лимита)
MAX_RECEIPTS_PER_ORDER = int(os.getenv("MAX_RECEIPTS_PER_ORDER", "5"))
RECEIPT_MAX_BYTES = int(os.getenv("RECEIPT_MAX_MB", "5")) * 1024 * 1024

# Резервные копии базы: BACKUP_COUNT штук по кругу, новая раз в BACKUP_EVERY_HOURS часов
BACKUP_COUNT = int(os.getenv("BACKUP_COUNT", "2"))
BACKUP_EVERY_HOURS = int(os.getenv("BACKUP_EVERY_HOURS", "24"))
BACKUP_DIR = os.getenv("BACKUP_DIR", str(Path(DB_PATH).parent / "backups"))

PRICE_IMAGE = BASE_DIR / "assets" / "price.jpg"
FONT_REGULAR = BASE_DIR / "fonts" / "DejaVuSans.ttf"
FONT_BOLD = BASE_DIR / "fonts" / "DejaVuSans-Bold.ttf"
