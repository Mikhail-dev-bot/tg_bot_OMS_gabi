"""Тексты кнопок и клавиатуры."""
from aiogram import F
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

import config
import db
import pricing
import utils

BTN_ORDER = "🛒 Заказ"
BTN_PRICE = "💰 Прайс"
BTN_MY = "📦 Мои заказы"
BTN_PROFILE = "👤 Мои данные"
BTN_PROMO = "🎁 Акции"
BTN_ORDERS = "📋 Заказы"
BTN_ARCHIVE = "🗂 Все заказы"
BTN_PRODUCTS = "🛠 Товары и цены"
BTN_PROMO_MANAGE = "⚙️ Управление акциями"
BTN_ADMIN = "🛡 Админ-панель"
BTN_SUPPORT = "🆘 Написать в поддержку"
BTN_SHARE_PHONE = "📱 Отправить мой номер"

MENU_BUTTONS = {
    BTN_ORDER, BTN_PRICE, BTN_MY, BTN_PROFILE, BTN_PROMO, BTN_ORDERS, BTN_ARCHIVE, BTN_PRODUCTS,
    BTN_PROMO_MANAGE, BTN_ADMIN, BTN_SUPPORT,
}
# Обычный текстовый ввод: не кнопка меню и не команда (чтобы кнопки меню работали в любом состоянии)
TEXT_INPUT = F.text & ~F.text.in_(MENU_BUTTONS) & ~F.text.startswith("/")


def _b(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def main_menu(user_id: int) -> ReplyKeyboardMarkup:
    """Меню зависит от роли. Кнопка «Акции» показывается, только если есть действующие акции."""
    row2 = [KeyboardButton(text=BTN_MY), KeyboardButton(text=BTN_PROFILE)]
    if db.active_promos():
        row2.append(KeyboardButton(text=BTN_PROMO))
    rows = [[KeyboardButton(text=BTN_ORDER), KeyboardButton(text=BTN_PRICE)], row2,
            [KeyboardButton(text=BTN_SUPPORT)]]
    if user_id in config.STAFF_IDS:
        rows.append([KeyboardButton(text=BTN_ORDERS), KeyboardButton(text=BTN_ARCHIVE)])
        rows.append([KeyboardButton(text=BTN_PRODUCTS), KeyboardButton(text=BTN_PROMO_MANAGE)])
        if user_id in config.ADMIN_IDS:
            rows.append([KeyboardButton(text=BTN_ADMIN)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def single_reply(text: str) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=text)]], resize_keyboard=True, one_time_keyboard=True)


def phone_reply(saved_phone: str | None) -> ReplyKeyboardMarkup:
    rows = [[KeyboardButton(text=BTN_SHARE_PHONE, request_contact=True)]]
    if saved_phone:
        rows.append([KeyboardButton(text=saved_phone)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, one_time_keyboard=True)


# ---------- корзина ----------

def cart_text(cart: dict, head: str = "Выберите товар из меню 👇") -> str:
    lines, items = [], []
    for key, qty in cart.items():
        p = db.get_product(int(key))
        if not p:
            continue
        lines.append(f"• {p['name']} × {qty} = {utils.money(qty * p['price'])}")
        items.append([p["name"], qty, p["price"]])
    if not lines:
        return head + "\n\n🛒 Корзина пуста"
    res = pricing.calc(items)
    lines += pricing.lines(res)
    return f"{head}\n\n🛒 Корзина:\n" + "\n".join(lines) + f"\n\nИтого: {utils.money(res.total)}"


def current_section(section) -> tuple[list[tuple[int, str]], int | None]:
    """Разделы витрины и выбранный раздел. Если разделов меньше двух, выбор раздела не нужен."""
    sections = db.client_sections()
    if len(sections) < 2:
        return sections, None
    return sections, (section if section in {sid for sid, _n in sections} else None)


def cart_kb(cart: dict, editing: bool = False, section=None) -> InlineKeyboardMarkup:
    rows, pair = [], []
    sections, section = current_section(section)
    if len(sections) >= 2 and section is None:
        rows = [[_b(name, f"sec:{sid}")] for sid, name in sections]
        products = []
    elif len(sections) >= 2:
        products = db.products_in_section(section)
    else:
        products = db.list_products(True)
    for p in products:
        pair.append(_b(f"{p['btn']} · {p['price']} ₽", f"item:{p['id']}"))
        if len(pair) == 2:
            rows.append(pair)
            pair = []
    if pair:
        rows.append(pair)
    if len(sections) >= 2 and section is not None:
        rows.append([_b("⬅️ К разделам", "sec:all")])
    for key, qty in cart.items():
        p = db.get_product(int(key))
        if p:
            rows.append([_b(f"❌ Убрать: {p['btn']} × {qty}", f"cartdel:{key}")])
    if cart:
        rows.append([_b("✅ К заказу" if editing else "✅ Далее", "cart:next")])
        rows.append([_b("🗑 Очистить корзину", "cart:clear")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def qty_text(p, qty: int) -> str:
    descr = f"{p['descr']}\n" if p["descr"] else ""
    return (
        f"{p['name']}\n{descr}Цена: {utils.money(p['price'])} за штуку\n\n"
        f"Количество: {qty}\nСумма: {utils.money(qty * p['price'])}"
    )


def qty_kb(qty: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_b("−", "qty:dec"), _b(str(qty), "qty:noop"), _b("+", "qty:inc")],
            [_b("✏️ Ввести число", "qty:input")],
            [_b("➕ Добавить в заказ", "qty:add")],
            [_b("⬅️ Назад к меню", "qty:back")],
        ]
    )


def qty_input_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_b("⬅️ Отмена", "qty:back")]])


# ---------- дата и время ----------

def date_kb(start=None, prefix: str = "date", cancel: str | None = None) -> InlineKeyboardMarkup:
    from datetime import timedelta

    start = start or utils.min_date()
    rows, pair = [], []
    for i in range(config.DATE_BUTTON_DAYS):
        d = start + timedelta(days=i)
        pair.append(_b(utils.date_label(d), f"{prefix}:{d.isoformat()}"))
        if len(pair) == 2:
            rows.append(pair)
            pair = []
    if pair:
        rows.append(pair)
    if cancel:
        rows.append([_b("⬅️ Отмена", cancel)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def change_date_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[_b("✅ Перенести", "cd:ok"), _b("⬅️ Отмена", "cd:cancel")]]
    )


def hours_kb(prefix: str = "th") -> InlineKeyboardMarkup:
    rows, row = [], []
    for h in range(config.TIME_FROM, config.TIME_TO + 1):
        row.append(_b(f"{h:02d}:00", f"{prefix}:{h}"))
        if len(row) == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def minutes_kb(hour: int, hours_prefix: str = "th", minutes_prefix: str = "tm") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_b(f"{hour:02d}:{m:02d}", f"{minutes_prefix}:{hour:02d}:{m:02d}") for m in (0, 15, 30, 45)],
            [_b("⬅️ Другой час", f"{hours_prefix}:back")],
        ]
    )


def change_date_kb(start, current_date) -> InlineKeyboardMarkup:
    """Новая дата кнопкой; первой строкой можно оставить текущую дату и поменять только время."""
    kb = date_kb(start, "cd", "cd:cancel")
    keep = [_b(f"📅 Оставить {current_date:%d.%m.%Y}", "cd:keep")]
    return InlineKeyboardMarkup(inline_keyboard=[keep] + kb.inline_keyboard)


def change_hours_kb(current_time: str) -> InlineKeyboardMarkup:
    kb = hours_kb("cth")
    return InlineKeyboardMarkup(
        inline_keyboard=[[_b(f"🕒 Оставить {current_time}", "ctm:keep")]]
        + kb.inline_keyboard
        + [[_b("⬅️ Отмена", "cd:cancel")]]
    )


def change_minutes_kb(hour: int) -> InlineKeyboardMarkup:
    kb = minutes_kb(hour, "cth", "ctm")
    return InlineKeyboardMarkup(inline_keyboard=kb.inline_keyboard + [[_b("⬅️ Отмена", "cd:cancel")]])


# ---------- подтверждение ----------

def confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[_b("✏️ Редактировать", "ord:edit"), _b("✅ Готово", "ord:done")]]
    )


def edit_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_b("🛒 Товары", "edit:items")],
            [_b("📅 Дата и время", "edit:dt")],
            [_b("👤 ФИО", "edit:name"), _b("📞 Телефон", "edit:phone")],
            [_b("💬 Комментарий", "edit:comment")],
            [_b("⬅️ Назад", "edit:back")],
        ]
    )


def comment_kb(has_comment: bool) -> InlineKeyboardMarkup:
    label = "🗑 Убрать комментарий" if has_comment else "➡️ Без комментария"
    return InlineKeyboardMarkup(inline_keyboard=[[_b(label, "cm:skip")]])


def profile_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_b("✏️ Изменить ФИО", "pf:name")],
            [_b("✏️ Изменить телефон", "pf:phone")],
            [_b("🗑 Удалить мои данные", "pf:del")],
        ]
    )


# ---------- заказы и чеки ----------

def receipt_kb(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[_b("📸 Отправить чек об оплате", f"rcpt:{order_id}")]]
    )


def receipt_cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_b("⬅️ Отмена", "rcpt:cancel")]])


def supplier_status_kb(row) -> InlineKeyboardMarkup | None:
    oid, st = row["id"], row["status"]
    if st == "new":
        top = [_b("✅ Подтвердить", f"st:{oid}:confirmed"), _b("❌ Отклонить", f"st:{oid}:cancelled")]
    elif st == "confirmed":
        top = [_b("📦 Выполнен", f"st:{oid}:done"), _b("❌ Отменить", f"st:{oid}:cancelled")]
    else:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[top, [_b("📸 Показать чек", f"rc:{oid}")]])


def my_orders_kb(rows) -> InlineKeyboardMarkup | None:
    buttons = []
    for r in rows:
        if r["status"] in ("new", "confirmed"):
            buttons.append([_b(f"📸 Чек к заказу №{r['id']}", f"rcpt:{r['id']}")])
        if utils.can_change_date(r):
            buttons.append([_b(f"📅 Изменить дату/время заказа №{r['id']}", f"my:date:{r['id']}")])
        if r["status"] == "new":
            buttons.append([_b(f"❌ Отменить заказ №{r['id']}", f"my:cancel:{r['id']}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None


# ---------- товары (для поставщика) ----------

def products_kb(products) -> InlineKeyboardMarkup:
    def prow(p):
        return [_b(("" if p["active"] else "🙈 ") + f"{p['btn']} · {p['price']} ₽", f"pr:{p['id']}")]

    cats = db.list_categories()
    valid = {c["id"] for c in cats}
    rows = []
    if cats and any(p["category_id"] in valid for p in products):
        for c in cats:
            items = [p for p in products if p["category_id"] == c["id"]]
            if items:
                rows.append([_b(f"▫️ {c['name']}", "pr:noop")])
                rows += [prow(p) for p in items]
        rest = [p for p in products if p["category_id"] not in valid]
        if rest:
            rows.append([_b("▫️ Без раздела", "pr:noop")])
            rows += [prow(p) for p in rest]
    else:
        rows = [prow(p) for p in products]
    rows.append([_b("➕ Добавить товар", "pr:add")])
    if cats and any(p["category_id"] not in valid for p in products):
        n = sum(1 for p in products if p["category_id"] not in valid)
        rows.append([_b(f"🧺 Разложить по разделам ({n})", "pr:sortall")])
    rows.append([_b("📂 Разделы", "pr:secs")])
    rows.append([_b("📝 Обновить цены списком", "pr:bulk")])
    rows.append([_b("🖼 Картинки прайса", "pr:photo")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def product_card_kb(p) -> InlineKeyboardMarkup:
    pid = p["id"]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_b("💰 Изменить цену", f"pr:price:{pid}"), _b("✏️ Название", f"pr:name:{pid}")],
            [_b("📂 Раздел", f"pr:cat:{pid}"), _b("📝 Описание", f"pr:descr:{pid}")],
            [_b("🏷 Группа для акций", f"pr:grp:{pid}")],
            [_b("🙈 Скрыть от клиентов" if p["active"] else "👁 Показать клиентам", f"pr:tog:{pid}")],
            [_b("🗑 Удалить", f"pr:del:{pid}")],
            [_b("⬅️ К списку", "pr:list")],
        ]
    )


def category_pick_kb(pid: int, cats, prefix: str = "pr:setcat") -> InlineKeyboardMarkup:
    rows = [[_b(c["name"], f"{prefix}:{pid}:{c['id']}")] for c in cats]
    rows.append([_b("🚫 Без раздела", f"{prefix}:{pid}:0")])
    rows.append([_b("⬅️ Отмена", f"pr:{pid}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def sort_kb(pid: int, cats) -> InlineKeyboardMarkup:
    rows = [[_b(c["name"], f"pr:sortset:{pid}:{c['id']}")] for c in cats]
    rows.append([_b("⏭ Пропустить", f"pr:sortskip:{pid}")])
    rows.append([_b("✅ Закончить", "pr:list")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def categories_kb(cats) -> InlineKeyboardMarkup:
    rows = [[_b(f"{i}. {c['name']}", f"pr:sec:{c['id']}")] for i, c in enumerate(cats, 1)]
    rows.append([_b("➕ Новый раздел", "pr:secadd")])
    rows.append([_b("⬅️ К товарам", "pr:list")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def category_card_kb(cid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_b("⬆️ Выше", f"pr:secup:{cid}"), _b("⬇️ Ниже", f"pr:secdn:{cid}")],
            [_b("✏️ Переименовать", f"pr:secren:{cid}"), _b("🗑 Удалить", f"pr:secdel:{cid}")],
            [_b("⬅️ К разделам", "pr:secs")],
        ]
    )


def group_pick_kb(pid: int, groups: list[str]) -> InlineKeyboardMarkup:
    rows = [[_b(g, f"pr:grpset:{pid}:{g}")] for g in groups]
    rows.append([_b("🚫 Без группы", f"pr:grpset:{pid}:")])
    rows.append([_b("⬅️ Отмена", f"pr:{pid}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_delete_kb(yes: str, back: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_b("🗑 Да, удалить", yes), _b("⬅️ Нет", back)]])


def cancel_kb(data: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_b("⬅️ Отмена", data)]])


def price_images_kb(images, default_exists: bool, default_visible: bool) -> InlineKeyboardMarkup:
    rows = []
    if default_exists:
        rows.append([_b("🙈 Скрыть исходную" if default_visible else "👁 Показать исходную", "pr:imgdef")])
    if default_visible or images:
        rows.append([_b("🗑 Удалить картинки (выбрать)", "pr:imgmgr")])
    rows.append([_b("➕ Добавить картинку", "pr:imgadd")])
    rows.append([_b("👁 Как видит клиент", "pr:imgview")])
    rows.append([_b("⬅️ К товарам", "pr:list")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def bulk_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_b("✅ Применить", "pr:bulkyes")],
            [_b("✏️ Ввести заново", "pr:bulk"), _b("⬅️ Отмена", "pr:list")],
        ]
    )


def image_delete_kb(data: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_b("🗑 Удалить эту картинку", data)]])


def support_reply_kb(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_b("✉️ Ответить клиенту", f"sp:r:{user_id}")]])


# ---------- акции (для поставщика) ----------

def promos_kb(promos) -> InlineKeyboardMarkup:
    rows = []
    for p in promos:
        mark = "🟢" if p["active"] else "⚪️"
        rows.append([_b(f"{mark} {p['title']}", f"ap:{p['id']}")])
    rows.append([_b("🧮 Новая автоскидка (комплект)", "ap:addb")])
    rows.append([_b("➕ Новая акция (только текст)", "ap:add")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def bundle_group_kb(groups: list[str]) -> InlineKeyboardMarkup:
    rows = [[_b(g, f"ap:bg:{g}")] for g in groups]
    rows.append([_b("⬅️ Отмена", "ap:list")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def bundle_kind_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_b("🔢 Любые N штук из группы", "ap:bk:pack")],
            [_b("🍰 По одному каждого из группы", "ap:bk:set")],
            [_b("⬅️ Отмена", "ap:list")],
        ]
    )


def promo_card_kb(p) -> InlineKeyboardMarkup:
    pid = p["id"]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_b("⏸ Выключить" if p["active"] else "▶️ Включить", f"ap:tog:{pid}")],
            [_b("📣 Разослать клиентам", f"ap:send:{pid}")],
            [_b("🗑 Удалить", f"ap:del:{pid}")],
            [_b("⬅️ К списку", "ap:list")],
        ]
    )


def promo_noend_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[_b("♾ Без срока", "ap:noend")], [_b("⬅️ Отмена", "ap:list")]]
    )


def promo_send_kb(pid: int, n: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[_b(f"📣 Да, отправить ({n})", f"ap:sendyes:{pid}"), _b("⬅️ Нет", f"ap:{pid}")]]
    )


# ---------- админ-панель ----------

def admin_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_b("🔍 Найти заказ", "ad:find")],
            [_b("🕘 Последние 10 заказов", "ad:recent")],
            [_b("📊 Сводка", "ad:stats")],
            [_b("💾 Выгрузить базу", "ad:backup")],
        ]
    )


def admin_results_kb(rows) -> InlineKeyboardMarkup:
    buttons = [
        [_b(f"№{r['id']} · {r['uid']} · {r['full_name'][:18]} · {utils.STATUS_PLAIN[r['status']]}", f"ao:{r['id']}")]
        for r in rows
    ]
    buttons.append([_b("⬅️ В админ-панель", "ad:menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_order_kb(oid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_b("🔄 Статус", f"ao:{oid}:st"), _b("👤 ФИО", f"ao:{oid}:ed:name"), _b("📞 Телефон", f"ao:{oid}:ed:phone")],
            [_b("📅 Дата и время", f"ao:{oid}:ed:dt"), _b("💬 Комментарий", f"ao:{oid}:ed:cm")],
            [_b("🧾 Состав", f"ao:{oid}:items"), _b("📸 Чеки", f"ao:{oid}:rc")],
            [_b("🗑 Удалить заказ", f"ao:{oid}:del")],
            [_b("⬅️ В админ-панель", "ad:menu")],
        ]
    )


def admin_status_kb(oid: int, current: str) -> InlineKeyboardMarkup:
    rows = [
        [_b(("• " if k == current else "") + label, f"ao:{oid}:setst:{k}")]
        for k, label in utils.STATUS_LABELS.items()
    ]
    rows.append([_b("⬅️ К заказу", f"ao:{oid}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_items_kb(oid: int, items) -> InlineKeyboardMarkup:
    rows = []
    for i, (name, qty, _price) in enumerate(items):
        rows.append(
            [
                _b("−", f"ao:{oid}:q:{i}:-1"),
                _b(f"{name[:16]} × {qty}", "ao:noop"),
                _b("+", f"ao:{oid}:q:{i}:1"),
                _b("❌", f"ao:{oid}:rm:{i}"),
            ]
        )
    rows.append([_b("➕ Добавить товар", f"ao:{oid}:addm")])
    rows.append([_b("⬅️ К заказу", f"ao:{oid}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_products_kb(oid: int) -> InlineKeyboardMarkup:
    rows = [[_b(f"{p['btn']} · {p['price']} ₽", f"ao:{oid}:addp:{p['id']}")] for p in db.list_products(True)]
    rows.append([_b("⬅️ Назад к составу", f"ao:{oid}:items")])
    return InlineKeyboardMarkup(inline_keyboard=rows)
