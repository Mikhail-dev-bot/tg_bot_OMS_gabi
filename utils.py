"""Вспомогательные функции: форматирование и проверка ввода."""
import json
import re
from datetime import date, datetime, timedelta

import config
import db

STATUS_LABELS = {
    "new": "🆕 Новый",
    "confirmed": "✅ Подтверждён",
    "done": "📦 Выполнен",
    "cancelled": "❌ Отменён",
}
# Для таблицы-картинки (в шрифте нет эмодзи)
STATUS_PLAIN = {
    "new": "Новый",
    "confirmed": "Подтверждён",
    "done": "Выполнен",
    "cancelled": "Отменён",
}
# Допустимые переходы статусов
TRANSITIONS = {
    "new": ("confirmed", "cancelled"),
    "confirmed": ("done", "cancelled"),
}

WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


class InputError(Exception):
    """Ошибка пользовательского ввода: текст показывается пользователю."""


# ---------- форматирование ----------

def money(n: int) -> str:
    return f"{n:,}".replace(",", " ") + " ₽"


def prepay_amount(total: int) -> int:
    return (total * config.PREPAY_PERCENT + 99) // 100


def fmt_pickup(pickup: str) -> str:
    d = datetime.strptime(pickup, "%Y-%m-%d %H:%M")
    return d.strftime("%d.%m.%Y %H:%M")


def pickup_dt(pickup: str) -> datetime:
    return datetime.strptime(pickup, "%Y-%m-%d %H:%M")


def fmt_created(created: str) -> str:
    return datetime.strptime(created, "%Y-%m-%d %H:%M:%S").strftime("%d.%m.%Y %H:%M")


def order_items(row) -> list:
    return json.loads(row["items_json"])


def items_lines(items, total: int | None = None) -> str:
    """Строки позиций. Если передан итог и он меньше суммы позиций, добавляется строка со скидкой."""
    out = "\n".join(f"• {n} × {q} = {money(q * p)}" for n, q, p in items)
    plain = sum(q * p for _n, q, p in items)
    if total is not None and plain > total:
        out += f"\n🎁 Скидка по акции: −{money(plain - total)}"
    return out


_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF\uFE0F\u200D\u20E3\U000E0020-\U000E007F]+"
)


def strip_emoji(text: str) -> str:
    """Убирает эмодзи: в шрифте таблицы заказов их нет, вместо них были бы квадраты."""
    lines = (" ".join(_EMOJI_RE.sub(" ", line).split()) for line in (text or "").split("\n"))
    return "\n".join(lines)


def order_text(row, for_supplier: bool = False) -> str:
    items = order_items(row)
    lines = [
        f"📦 Заказ №{row['id']} · {STATUS_LABELS[row['status']]}",
        f"🔖 UID: {row['uid']}",
        items_lines(items, row["total"]),
        f"Итого: {money(row['total'])}",
        f"📅 Получение: {fmt_pickup(row['pickup'])}",
        f"👤 {row['full_name']}",
        f"📞 {row['phone']}",
    ]
    if row["comment"]:
        lines.append(f"💬 Комментарий: {row['comment']}")
    if for_supplier:
        lines.insert(4, f"Предоплата {config.PREPAY_PERCENT}%: {money(prepay_amount(row['total']))}")
        n = db.receipt_count(row["id"])
        lines.append(f"📸 Чек: получен ({n})" if n else "📸 Чек: пока нет")
        if row["username"]:
            lines.append(f"✉️ @{row['username']}")
        lines.append(f"🕒 Создан: {fmt_created(row['created_at'])}")
    return "\n".join(lines)


def order_admin_text(row) -> str:
    """Подробная карточка заказа для администратора: всё, что нужно для разбора проблем."""
    out = order_text(row, for_supplier=True) + f"\n🆔 Telegram ID клиента: {row['user_id']}"
    log = db.list_order_log(row["id"], 5)
    if log:
        out += "\n\n📝 Последние изменения:\n" + "\n".join(
            f"{fmt_created(e['created_at'])}: {e['text']}" for e in reversed(log)
        )
    return out


def prepay_block(total: int) -> str:
    return (
        f"Предоплата {config.PREPAY_PERCENT}% на банковскую карту по номеру телефона:\n"
        f"{config.PAY_PHONE} - {config.PAY_BANK}\n"
        f"Сумма: {money(total)}\n"
        f"Предоплата: {money(prepay_amount(total))}"
    )


# ---------- даты ----------

def min_date() -> date:
    return db.now_local().date() + timedelta(days=config.MIN_DAYS_AHEAD)


def date_label(d: date) -> str:
    return f"{d:%d.%m} ({WEEKDAYS[d.weekday()]})"


def change_date_min() -> date:
    """Самая ранняя дата, на которую клиент может перенести выдачу: сегодня + CHANGE_DATE_MIN_DAYS."""
    return db.now_local().date() + timedelta(days=config.CHANGE_DATE_MIN_DAYS)


def can_change_date(row) -> bool:
    """Клиент может сам изменить дату выдачи: заказ новый или подтверждён, и до выдачи больше N дней."""
    if row is None or row["status"] not in ("new", "confirmed"):
        return False
    try:
        pickup = datetime.strptime(row["pickup"], "%Y-%m-%d %H:%M").date()
    except ValueError:
        return False
    return (pickup - db.now_local().date()).days > config.CHANGE_DATE_MIN_DAYS


def parse_date(text: str, low: date | None = None) -> date:
    m = re.fullmatch(r"\s*(\d{1,2})[./\-](\d{1,2})(?:[./\-](\d{2}|\d{4}))?\s*", text or "")
    if not m:
        raise InputError("Не понял дату. Напишите в формате ДД.ММ или ДД.ММ.ГГГГ, например 25.11")
    day, month = int(m.group(1)), int(m.group(2))
    today = db.now_local().date()
    year_s = m.group(3)
    try:
        if year_s:
            year = int(year_s) + (2000 if len(year_s) == 2 else 0)
            d = date(year, month, day)
        else:
            d = date(today.year, month, day)
            if d < today:
                d = date(today.year + 1, month, day)
    except ValueError:
        raise InputError("Такой даты не существует. Проверьте и напишите ещё раз.")
    if low is not None:
        if d < low:
            raise InputError(f"Новую дату можно выбрать не раньше {low:%d.%m.%Y}.")
        return d
    low = min_date()
    if d < low:
        raise InputError(
            f"Заказ можно оформить не раньше чем через {config.MIN_DAYS_AHEAD} дня. "
            f"Самая ранняя дата: {low:%d.%m.%Y}."
        )
    return d


def parse_time(text: str) -> str:
    m = re.fullmatch(r"\s*(\d{1,2})\s*[:.\-]?\s*(\d{2})\s*", text or "")
    if not m:
        raise InputError("Не понял время. Напишите в формате ЧЧ:ММ, например 14:30")
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        raise InputError("Такого времени не бывает. Напишите в формате ЧЧ:ММ, например 14:30")
    return f"{h:02d}:{mi:02d}"


# ---------- контакты ----------

_NAME_RE = re.compile(r"[A-Za-zА-Яа-яЁё\-\.' ]+")


def parse_name(text: str) -> str:
    name = " ".join((text or "").split())
    if len(name) > 60 or not _NAME_RE.fullmatch(name):
        raise InputError("Напишите фамилию и имя буквами, например: Иванов Иван")
    if len(name.split()) < 2:
        raise InputError("Нужны фамилия и имя, например: Иванов Иван")
    return name


def parse_phone(text: str) -> str:
    digits = re.sub(r"\D", "", text or "")
    if len(digits) == 11 and digits[0] in "78":
        digits = digits[1:]
    elif len(digits) != 10:
        raise InputError("Не понял номер. Напишите в формате +7 999 123-45-67")
    return f"+7 ({digits[:3]}) {digits[3:6]}-{digits[6:8]}-{digits[8:]}"


def parse_qty(text: str) -> int:
    t = (text or "").strip()
    if not t.isdigit() or not (1 <= int(t) <= config.MAX_QTY):
        raise InputError(f"Нужно целое число от 1 до {config.MAX_QTY}.")
    return int(t)


def parse_price(text: str) -> int:
    t = (text or "").strip().replace(" ", "").replace("₽", "").replace("р", "").replace("руб", "")
    if not t.isdigit() or not (1 <= int(t) <= 1_000_000):
        raise InputError("Цена: целое число рублей, например 250")
    return int(t)


_BULK_LINE = re.compile(r"^(.+?)\s*[-–—:=]?\s*(\d+)\s*(?:₽|руб\.?|р\.?)?$", re.I)
_BULK_ALL = re.compile(r"^(?:все|всё|всем|all)\s*([+-])\s*(\d+)\s*(%?)$", re.I)


def parse_bulk_prices(text: str, products) -> tuple[list[tuple], list[str]]:
    """Групповое обновление цен.

    Строки: «Малина 400», «Малина - 400», «Малина: 400 ₽» или «все +10%» / «все -5%» / «все +20».
    Возвращает (изменения [(товар, новая_цена)], непонятые строки).
    """
    changes: dict[int, tuple] = {}
    bad: list[str] = []
    by_name = {p["name"].casefold(): p for p in products}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _BULK_ALL.match(line)
        if m:
            sign, val, pct = (1 if m.group(1) == "+" else -1), int(m.group(2)), m.group(3)
            for p in products:
                cur = changes.get(p["id"], (p, p["price"]))[1]
                new = round(cur * (1 + sign * val / 100)) if pct else cur + sign * val
                new = max(1, min(new, 1_000_000))
                changes[p["id"]] = (p, new)
            continue
        m = _BULK_LINE.match(line)
        if not m:
            bad.append(line)
            continue
        key, price = m.group(1).strip().casefold(), int(m.group(2))
        p = by_name.get(key)
        if p is None:  # допускаем неполное название, если оно однозначное
            cand = [x for k, x in by_name.items() if key in k]
            p = cand[0] if len(cand) == 1 else None
        if p is None or not (1 <= price <= 1_000_000):
            bad.append(line)
            continue
        changes[p["id"]] = (p, price)
    return [(p, new) for p, new in changes.values() if new != p["price"]], bad


def parse_any_date(text: str) -> date:
    """Дата окончания акции: сегодня или позже (без ограничения в 2 дня)."""
    m = re.fullmatch(r"\s*(\d{1,2})[./\-](\d{1,2})(?:[./\-](\d{2}|\d{4}))?\s*", text or "")
    if not m:
        raise InputError("Не понял дату. Напишите ДД.ММ или ДД.ММ.ГГГГ, например 31.12")
    day, month = int(m.group(1)), int(m.group(2))
    today = db.now_local().date()
    try:
        if m.group(3):
            y = int(m.group(3)) + (2000 if len(m.group(3)) == 2 else 0)
            d = date(y, month, day)
        else:
            d = date(today.year, month, day)
            if d < today:
                d = date(today.year + 1, month, day)
    except ValueError:
        raise InputError("Такой даты не существует.")
    if d < today:
        raise InputError("Эта дата уже прошла.")
    return d


def promo_text(p) -> str:
    out = f"🎁 {p['title']}\n{p['text']}"
    if p["ends_on"]:
        out += f"\nДействует до {datetime.strptime(p['ends_on'], '%Y-%m-%d'):%d.%m.%Y}"
    return out


def price_list_text() -> str:
    def line(p) -> str:
        out = f"• {p['name']}: {money(p['price'])}"
        if p["descr"]:
            out += f"\n   {p['descr']}"
        return out

    if not db.list_products(True):
        return "Прайс пока пуст."
    sections = db.client_sections()
    if len(sections) < 2:
        return "Цены за штуку:\n" + "\n".join(line(p) for p in db.list_products(True))
    blocks = [f"▫️ {name}\n" + "\n".join(line(p) for p in db.products_in_section(sid)) for sid, name in sections]
    return "Цены за штуку:\n\n" + "\n\n".join(blocks)


def parse_comment(text: str) -> str:
    t = (text or "").strip()
    if not (1 <= len(t) <= 300):
        raise InputError("Комментарий: до 300 символов.")
    return t


def parse_pickup_any(text: str) -> str:
    """Дата и время получения для администратора, без ограничений по сроку: 'ДД.ММ.ГГГГ ЧЧ:ММ' или 'ДД.ММ ЧЧ:ММ'."""
    m = re.fullmatch(
        r"\s*(\d{1,2})[./\-](\d{1,2})(?:[./\-](\d{2}|\d{4}))?\s+(\d{1,2})[:.](\d{2})\s*", text or ""
    )
    if not m:
        raise InputError("Формат: ДД.ММ.ГГГГ ЧЧ:ММ, например 05.12.2026 14:30")
    day, month, h, mi = int(m.group(1)), int(m.group(2)), int(m.group(4)), int(m.group(5))
    year = db.now_local().year
    if m.group(3):
        year = int(m.group(3)) + (2000 if len(m.group(3)) == 2 else 0)
    try:
        d = datetime(year, month, day, h, mi)
    except ValueError:
        raise InputError("Такой даты или времени не существует.")
    return d.strftime("%Y-%m-%d %H:%M")
