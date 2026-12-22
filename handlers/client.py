"""Сценарий клиента: прайс, акции, оформление заказа, чек предоплаты, мои заказы."""
import os
import re
import time
from datetime import date

from aiogram import F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

import config
import db
import notify
import pricing
import ui
import utils
from tgutil import msg, render, safe_answer, send_price_images

router = Router()


class OrderFSM(StatesGroup):
    browsing = State()
    qty_input = State()
    date = State()
    time = State()
    name = State()
    phone = State()
    comment = State()
    confirm = State()


class ChangeDateFSM(StatesGroup):
    date = State()
    time = State()
    confirm = State()


class ReceiptFSM(StatesGroup):
    waiting = State()


class SupportFSM(StatesGroup):
    text = State()


_support_last: dict[int, float] = {}  # анти-спам: не чаще раза в 20 секунд
SUPPORT_MAX = 1000


class ProfileFSM(StatesGroup):
    name = State()
    phone = State()


# ---------- общие помощники ----------

def _promos_block() -> str:
    promos = db.active_promos()
    if not promos:
        return ""
    return "\n\n" + "\n\n".join(utils.promo_text(p) for p in promos)


async def _error(message: Message, text: str) -> None:
    await message.answer("⚠️ " + text)


def _clean_cart(cart: dict) -> tuple[dict, int]:
    """Убирает из корзины товары, которых больше нет или которые скрыты."""
    clean = {}
    for key, qty in cart.items():
        p = db.get_product(int(key))
        if p and p["active"]:
            clean[key] = qty
    return clean, len(cart) - len(clean)


def _cart_items(cart: dict) -> list[list]:
    items = []
    for key, qty in cart.items():
        p = db.get_product(int(key))
        if p and p["active"]:
            items.append([p["name"], qty, p["price"]])
    return items


# ---------- меню, прайс, акции ----------

@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    uid = message.from_user.id
    db.touch_user(uid)
    text = (
        "Здравствуйте! 👋\n"
        "Здесь можно посмотреть прайс и оформить заказ.\n\n"
        f"{ui.BTN_ORDER}: собрать заказ\n"
        f"{ui.BTN_PRICE}: посмотреть цены\n"
        f"{ui.BTN_MY}: ваши заказы"
    )
    if uid in config.STAFF_IDS:
        text += f"\n\nВы вошли как {'администратор' if uid in config.ADMIN_IDS else 'поставщик'}."
    text += _promos_block()
    await message.answer(text, reply_markup=ui.main_menu(uid))


@router.message(F.text == ui.BTN_PRICE)
async def show_price(message: Message, state: FSMContext) -> None:
    await state.clear()
    # картинки прайса (одна или альбом)
    await send_price_images(message)
    # текст всегда: актуальные цены из базы + действующие акции
    await message.answer(
        utils.price_list_text() + _promos_block(), reply_markup=ui.main_menu(message.from_user.id)
    )


@router.message(F.text == ui.BTN_PROMO)
async def show_promos(message: Message, state: FSMContext) -> None:
    await state.clear()
    promos = db.active_promos()
    text = "\n\n".join(utils.promo_text(p) for p in promos) if promos else "Сейчас акций нет."
    await message.answer(text, reply_markup=ui.main_menu(message.from_user.id))


@router.message(F.text == ui.BTN_MY)
async def my_orders(message: Message, state: FSMContext) -> None:
    await state.clear()
    await show_my_orders(message, message.from_user.id)


# ---------- корзина ----------

async def show_cart(target: Message | CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    cart, removed = _clean_cart(data.get("cart", {}))
    if removed:
        await state.update_data(cart=cart)
    await state.set_state(OrderFSM.browsing)
    sections, section = ui.current_section(data.get("section"))
    if len(sections) < 2:
        head = "Выберите товар из меню 👇"
    elif section is None:
        head = "Выберите раздел 👇"
    else:
        head = f"{dict(sections)[section]}: выберите товар 👇"
    text = ui.cart_text(cart, head)
    if removed:
        text = "⚠️ Некоторые товары больше недоступны и убраны из корзины.\n\n" + text
    await render(target, text, ui.cart_kb(cart, data.get("editing", False), section))


@router.message(F.text == ui.BTN_ORDER)
async def start_order(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.update_data(cart={}, editing=False, section=None)
    await show_cart(message, state)


@router.callback_query(F.data.startswith("sec:"))
async def pick_section(cb: CallbackQuery, state: FSMContext) -> None:
    arg = cb.data.split(":")[1]
    await state.update_data(section=int(arg) if arg.isdigit() else None)
    await safe_answer(cb)
    await show_cart(cb, state)


@router.callback_query(F.data.startswith("item:"))
async def pick_item(cb: CallbackQuery, state: FSMContext) -> None:
    pid = int(cb.data.split(":")[1])
    p = db.get_product(pid)
    if not p or not p["active"]:
        await safe_answer(cb, "Этот товар больше недоступен", show_alert=True)
        await show_cart(cb, state)
        return
    cart = (await state.get_data()).get("cart", {})
    qty = cart.get(str(pid), 1)
    await state.update_data(cur_item=pid, cur_qty=qty)
    await state.set_state(OrderFSM.browsing)
    await safe_answer(cb)
    await render(cb, ui.qty_text(p, qty), ui.qty_kb(qty))


@router.callback_query(F.data.in_({"qty:inc", "qty:dec"}))
async def change_qty(cb: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    p = db.get_product(data["cur_item"]) if data.get("cur_item") is not None else None
    if not p:
        await safe_answer(cb, "Откройте меню заказа заново", show_alert=True)
        return
    qty = data.get("cur_qty", 1)
    qty = min(qty + 1, config.MAX_QTY) if cb.data == "qty:inc" else max(qty - 1, 1)
    await state.update_data(cur_qty=qty)
    await safe_answer(cb)
    await render(cb, ui.qty_text(p, qty), ui.qty_kb(qty))


@router.callback_query(F.data == "qty:noop")
async def qty_noop(cb: CallbackQuery) -> None:
    await safe_answer(cb)


@router.callback_query(F.data == "qty:input")
async def qty_input_start(cb: CallbackQuery, state: FSMContext) -> None:
    p = None
    pid = (await state.get_data()).get("cur_item")
    if pid is not None:
        p = db.get_product(pid)
    if not p:
        await safe_answer(cb, "Откройте меню заказа заново", show_alert=True)
        return
    await state.set_state(OrderFSM.qty_input)
    await safe_answer(cb)
    await render(cb, f"{p['name']}\n\nНапишите количество числом (от 1 до {config.MAX_QTY}):", ui.qty_input_kb())


@router.message(OrderFSM.qty_input, ui.TEXT_INPUT)
async def qty_input_done(message: Message, state: FSMContext) -> None:
    try:
        qty = utils.parse_qty(message.text)
    except utils.InputError as e:
        await _error(message, str(e))
        return
    data = await state.get_data()
    cart = dict(data.get("cart", {}))
    cart[str(data["cur_item"])] = qty
    await state.update_data(cart=cart)
    await show_cart(message, state)


@router.callback_query(F.data == "qty:add")
async def qty_add(cb: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    pid = data.get("cur_item")
    if pid is None:
        await safe_answer(cb, "Откройте меню заказа заново", show_alert=True)
        return
    cart = dict(data.get("cart", {}))
    cart[str(pid)] = data.get("cur_qty", 1)
    await state.update_data(cart=cart)
    await safe_answer(cb, "Добавлено ✅")
    await show_cart(cb, state)


@router.callback_query(F.data == "qty:back")
async def qty_back(cb: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(cb)
    await show_cart(cb, state)


@router.callback_query(F.data.startswith("cartdel:"))
async def cart_del(cb: CallbackQuery, state: FSMContext) -> None:
    key = cb.data.split(":")[1]
    cart = dict((await state.get_data()).get("cart", {}))
    cart.pop(key, None)
    await state.update_data(cart=cart)
    await safe_answer(cb)
    await show_cart(cb, state)


@router.callback_query(F.data == "cart:clear")
async def cart_clear(cb: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(cart={})
    await safe_answer(cb, "Корзина очищена")
    await show_cart(cb, state)


@router.callback_query(F.data == "cart:next")
async def cart_next(cb: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    cart, removed = _clean_cart(data.get("cart", {}))
    if not cart:
        await state.update_data(cart=cart)
        await safe_answer(cb, "Корзина пуста", show_alert=True)
        if removed:
            await show_cart(cb, state)
        return
    await state.update_data(cart=cart)
    await safe_answer(cb)
    if data.get("editing"):
        await show_confirm(cb, state)
    else:
        await ask_date(cb, state)


# ---------- дата ----------

async def ask_date(target: Message | CallbackQuery, state: FSMContext) -> None:
    await state.set_state(OrderFSM.date)
    low = utils.min_date()
    await render(
        target,
        f"📅 Выберите дату получения кнопкой или напишите её (ДД.ММ).\n"
        f"Самая ранняя дата: {low:%d.%m.%Y}",
        ui.date_kb(),
    )


@router.callback_query(F.data.startswith("date:"))
async def pick_date(cb: CallbackQuery, state: FSMContext) -> None:
    try:
        d = date.fromisoformat(cb.data.split(":", 1)[1])
    except ValueError:
        await safe_answer(cb)
        return
    if d < utils.min_date():
        await safe_answer(cb, "Эта дата уже недоступна, выберите другую", show_alert=True)
        await ask_date(cb, state)
        return
    await safe_answer(cb)
    await state.update_data(date=d.isoformat())
    await ask_time(cb, state)


@router.message(OrderFSM.date, ui.TEXT_INPUT)
async def type_date(message: Message, state: FSMContext) -> None:
    try:
        d = utils.parse_date(message.text)
    except utils.InputError as e:
        await _error(message, str(e))
        return
    await state.update_data(date=d.isoformat())
    await ask_time(message, state)


# ---------- время: часы и минуты кнопками, можно и написать ЧЧ:ММ ----------

async def ask_time(target: Message | CallbackQuery, state: FSMContext) -> None:
    await state.set_state(OrderFSM.time)
    d = date.fromisoformat((await state.get_data())["date"])
    await render(
        target,
        f"Дата: {d:%d.%m.%Y}\n\n🕒 Выберите час получения кнопкой или напишите время (ЧЧ:ММ), например 14:30",
        ui.hours_kb(),
    )


@router.callback_query(F.data.startswith("th:"))
async def pick_hour(cb: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(cb)
    val = cb.data.split(":", 1)[1]
    if val == "back":
        await ask_time(cb, state)
        return
    hour = int(val)
    await render(cb, f"🕒 Выбран час {hour:02d}. Теперь минуты:", ui.minutes_kb(hour))


@router.callback_query(F.data.startswith("tm:"))
async def pick_minutes(cb: CallbackQuery, state: FSMContext) -> None:
    try:
        t = utils.parse_time(cb.data[3:])
    except utils.InputError:
        await safe_answer(cb)
        return
    await safe_answer(cb)
    await _set_time(cb, state, t)


@router.message(OrderFSM.time, ui.TEXT_INPUT)
async def type_time(message: Message, state: FSMContext) -> None:
    try:
        t = utils.parse_time(message.text)
    except utils.InputError as e:
        await _error(message, str(e))
        return
    await _set_time(message, state, t)


async def _set_time(target: Message | CallbackQuery, state: FSMContext, t: str) -> None:
    await state.update_data(time=t)
    if (await state.get_data()).get("editing"):
        await show_confirm(target, state)
        return
    if isinstance(target, CallbackQuery):
        await render(target, f"🕒 Время получения: {t} ✅")
    await ask_name(target, state)


# ---------- ФИО и телефон ----------

async def ask_name(target: Message | CallbackQuery, state: FSMContext) -> None:
    await state.set_state(OrderFSM.name)
    saved = db.get_user(target.from_user.id)
    saved_name = saved["full_name"] if saved and saved["full_name"] else None
    await msg(target).answer(
        "👤 Напишите фамилию и имя, например: Иванов Иван",
        reply_markup=ui.single_reply(saved_name) if saved_name else None,
    )


@router.message(OrderFSM.name, ui.TEXT_INPUT)
async def type_name(message: Message, state: FSMContext) -> None:
    try:
        name = utils.parse_name(message.text)
    except utils.InputError as e:
        await _error(message, str(e))
        return
    await state.update_data(name=name)
    if (await state.get_data()).get("editing"):
        await message.answer("Принято ✅", reply_markup=ui.main_menu(message.from_user.id))
        await show_confirm(message, state)
    else:
        await ask_phone(message, state)


async def ask_phone(target: Message | CallbackQuery, state: FSMContext) -> None:
    await state.set_state(OrderFSM.phone)
    saved = db.get_user(target.from_user.id)
    saved_phone = saved["phone"] if saved and saved["phone"] else None
    await msg(target).answer(
        "📞 Отправьте номер телефона кнопкой ниже или напишите его, например +7 999 123-45-67",
        reply_markup=ui.phone_reply(saved_phone),
    )


async def _phone_done(message: Message, state: FSMContext, raw: str) -> None:
    try:
        phone = utils.parse_phone(raw)
    except utils.InputError as e:
        await _error(message, str(e))
        return
    await state.update_data(phone=phone)
    await message.answer("Принято ✅", reply_markup=ui.main_menu(message.from_user.id))
    if (await state.get_data()).get("editing"):
        await show_confirm(message, state)
    else:
        await ask_comment(message, state)


@router.message(OrderFSM.phone, F.contact)
async def phone_contact(message: Message, state: FSMContext) -> None:
    await _phone_done(message, state, message.contact.phone_number)


@router.message(OrderFSM.phone, ui.TEXT_INPUT)
async def phone_text(message: Message, state: FSMContext) -> None:
    await _phone_done(message, state, message.text)


# ---------- комментарий к заказу (последний шаг перед подтверждением) ----------

async def ask_comment(target: Message | CallbackQuery, state: FSMContext) -> None:
    await state.set_state(OrderFSM.comment)
    has = bool((await state.get_data()).get("comment"))
    await msg(target).answer(
        "💬 Добавьте комментарий к заказу (пожелания, надпись, время звонка и т.д.) "
        "или нажмите кнопку ниже.",
        reply_markup=ui.comment_kb(has),
    )


@router.message(OrderFSM.comment, ui.TEXT_INPUT)
async def type_comment(message: Message, state: FSMContext) -> None:
    try:
        comment = utils.parse_comment(message.text)
    except utils.InputError as e:
        await _error(message, str(e))
        return
    await state.update_data(comment=comment)
    await show_confirm(message, state)


@router.callback_query(F.data == "cm:skip")
async def comment_skip(cb: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(cb)
    await state.update_data(comment="")
    await show_confirm(cb, state)


# ---------- подтверждение ----------

def _summary(data: dict) -> str:
    items = _cart_items(data["cart"])
    total = pricing.calc(items).total
    d = date.fromisoformat(data["date"])
    return (
        "📝 Проверьте заказ\n\n"
        f"{utils.items_lines(items, total)}\n"
        f"Итого: {utils.money(total)}\n\n"
        f"📅 Получение: {d:%d.%m.%Y} в {data['time']}\n"
        f"👤 {data['name']}\n"
        f"📞 {data['phone']}"
        + (f"\n💬 Комментарий: {data['comment']}" if data.get("comment") else "")
    )


async def show_confirm(target: Message | CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    cart, _ = _clean_cart(data.get("cart", {}))
    data["cart"] = cart
    await state.update_data(cart=cart)
    missing = [k for k in ("cart", "date", "time", "name", "phone") if not data.get(k)]
    if missing:
        # не хватает данных: продолжаем с первого незаполненного шага
        await state.update_data(editing=False)
        if missing[0] == "cart":
            await show_cart(target, state)
        elif missing[0] in ("date", "time"):
            await ask_date(target, state)
        elif missing[0] == "name":
            await ask_name(target, state)
        else:
            await ask_phone(target, state)
        return
    await state.update_data(editing=False)
    await state.set_state(OrderFSM.confirm)
    await render(target, _summary(data), ui.confirm_kb())


@router.callback_query(F.data == "ord:edit")
async def order_edit(cb: CallbackQuery) -> None:
    await safe_answer(cb)
    await render(cb, "Что изменить?", ui.edit_kb())


@router.callback_query(F.data.startswith("edit:"))
async def edit_choice(cb: CallbackQuery, state: FSMContext) -> None:
    what = cb.data.split(":")[1]
    await safe_answer(cb)
    if what == "back":
        await show_confirm(cb, state)
        return
    await state.update_data(editing=True)
    if what == "items":
        await show_cart(cb, state)
    elif what == "dt":
        await ask_date(cb, state)
    elif what == "name":
        await ask_name(cb, state)
    elif what == "phone":
        await ask_phone(cb, state)
    elif what == "comment":
        await ask_comment(cb, state)


@router.callback_query(F.data == "ord:done")
async def order_done(cb: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    if not all(data.get(k) for k in ("cart", "date", "time", "name", "phone")):
        await safe_answer(cb, "Заказ не найден. Нажмите «🛒 Заказ» и оформите заново.", show_alert=True)
        return
    d = date.fromisoformat(data["date"])
    if d < utils.min_date():
        await safe_answer(cb, "Выбранная дата уже недоступна, выберите новую.", show_alert=True)
        await state.update_data(editing=True)
        await ask_date(cb, state)
        return
    items = _cart_items(data["cart"])
    if not items:
        await safe_answer(cb, "Товары из корзины больше недоступны, соберите заказ заново.", show_alert=True)
        await show_cart(cb, state)
        return

    if cb.from_user.id not in config.STAFF_IDS and db.count_active_orders(cb.from_user.id) >= config.MAX_ACTIVE_ORDERS:
        await safe_answer(
            cb,
            f"У вас уже {config.MAX_ACTIVE_ORDERS} активных заказов. Дождитесь выполнения или отмените лишний "
            "в «📦 Мои заказы».",
            show_alert=True,
        )
        return

    total = pricing.calc(items).total
    user = cb.from_user
    order_id = db.create_order(
        user.id, user.username, items, total, f"{d.isoformat()} {data['time']}", data["name"], data["phone"],
        data.get("comment", ""),
    )
    db.save_user(user.id, data["name"], data["phone"])
    await state.clear()

    row = db.get_order(order_id)
    await safe_answer(cb, "Заказ оформлен ✅")
    await render(
        cb,
        utils.order_text(row)
        + "\n\n"
        + utils.prepay_block(total)
        + "\n\nПосле оплаты отправьте фото или скриншот чека кнопкой ниже 👇",
        ui.receipt_kb(order_id),
    )
    await notify.to_suppliers(
        cb.bot, "🆕 Новый заказ!\n\n" + utils.order_text(row, for_supplier=True), ui.supplier_status_kb(row)
    )


# ---------- чек предоплаты ----------

@router.callback_query(F.data.startswith("rcpt:"))
async def receipt_start(cb: CallbackQuery, state: FSMContext) -> None:
    part = cb.data.split(":")[1]
    if part == "cancel":
        await state.clear()
        await safe_answer(cb)
        await render(cb, "Отправка чека отменена. Её можно повторить в «📦 Мои заказы».")
        return
    oid = int(part)
    row = db.get_order(oid)
    if not row or row["user_id"] != cb.from_user.id:
        await safe_answer(cb, "Заказ не найден", show_alert=True)
        return
    if row["status"] not in ("new", "confirmed"):
        await safe_answer(cb, "По этому заказу чек уже не нужен", show_alert=True)
        return
    if db.count_order_receipts(oid) >= config.MAX_RECEIPTS_PER_ORDER:
        await safe_answer(cb, "По этому заказу уже загружено максимальное число чеков.", show_alert=True)
        return
    await state.clear()
    await state.set_state(ReceiptFSM.waiting)
    await state.update_data(receipt_order=oid)
    await safe_answer(cb)
    await msg(cb).answer(
        f"📸 Заказ №{oid}: отправьте фото или скриншот чека об оплате (одним сообщением).",
        reply_markup=ui.receipt_cancel_kb(),
    )


async def _save_receipt(message: Message, state: FSMContext, file_id: str, ext: str, is_document: bool) -> None:
    oid = (await state.get_data()).get("receipt_order")
    row = db.get_order(oid) if oid else None
    if not row:
        await state.clear()
        await message.answer("Заказ не найден. Откройте «📦 Мои заказы» и попробуйте ещё раз.")
        return
    if row["user_id"] != message.from_user.id or db.count_order_receipts(oid) >= config.MAX_RECEIPTS_PER_ORDER:
        await state.clear()
        await message.answer("Чек не принят: достигнут лимит чеков по этому заказу.", reply_markup=ui.main_menu(message.from_user.id))
        return
    # копия файла на постоянном диске (удаляется через RECEIPT_TTL_DAYS дней вместе с записью в базе)
    path = None
    try:
        os.makedirs(config.RECEIPTS_DIR, exist_ok=True)
        path = os.path.join(config.RECEIPTS_DIR, f"{oid}_{int(time.time())}{ext}")
        await message.bot.download(file_id, destination=path)
    except Exception:  # noqa: BLE001 - чек всё равно сохранён по file_id в Telegram
        path = None
    db.add_receipt(oid, message.from_user.id, file_id, path)
    await state.clear()
    await message.answer(
        f"✅ Чек по заказу №{oid} получен, спасибо! Поставщик его увидит.",
        reply_markup=ui.main_menu(message.from_user.id),
    )
    caption = (
        f"📸 Чек по заказу №{oid}\n👤 {row['full_name']}\n📞 {row['phone']}\n"
        f"Сумма: {utils.money(row['total'])}, предоплата: {utils.money(utils.prepay_amount(row['total']))}"
    )
    await notify.file_to_suppliers(message.bot, file_id, caption, is_document)


@router.message(ReceiptFSM.waiting, F.photo)
async def receipt_photo(message: Message, state: FSMContext) -> None:
    photo = message.photo[-1]
    if (photo.file_size or 0) > config.RECEIPT_MAX_BYTES:
        await _error(message, f"Файл слишком большой (максимум {config.RECEIPT_MAX_BYTES // 1024 // 1024} МБ).")
        return
    await _save_receipt(message, state, photo.file_id, ".jpg", False)


@router.message(ReceiptFSM.waiting, F.document)
async def receipt_document(message: Message, state: FSMContext) -> None:
    doc = message.document
    ext = {"image/jpeg": ".jpg", "image/png": ".png"}.get(doc.mime_type or "")
    if not ext:
        await _error(message, "Пришлите фото или скриншот (JPG или PNG).")
        return
    if (doc.file_size or 0) > config.RECEIPT_MAX_BYTES:
        await _error(message, f"Файл слишком большой (максимум {config.RECEIPT_MAX_BYTES // 1024 // 1024} МБ).")
        return
    await _save_receipt(message, state, doc.file_id, ext, True)


@router.message(ReceiptFSM.waiting, ui.TEXT_INPUT)
async def receipt_wrong(message: Message) -> None:
    await _error(message, "Нужно фото или скриншот чека. Или нажмите «Отмена» под предыдущим сообщением.")


# ---------- мои заказы ----------

async def show_my_orders(target: Message | CallbackQuery, user_id: int) -> None:
    rows = db.list_orders(user_id=user_id, limit=8, newest_first=True)
    if not rows:
        await render(target, "У вас пока нет заказов.")
        return
    text = "📦 Ваши заказы (последние):\n\n" + "\n\n———\n\n".join(utils.order_text(r) for r in rows)
    await render(target, text, ui.my_orders_kb(rows))


@router.callback_query(F.data.startswith("my:cancel:"))
async def my_cancel(cb: CallbackQuery) -> None:
    oid = int(cb.data.split(":")[2])
    row = db.get_order(oid)
    if not row or row["user_id"] != cb.from_user.id:
        await safe_answer(cb, "Заказ не найден", show_alert=True)
        return
    if row["status"] != "new":
        await safe_answer(cb, "Этот заказ уже нельзя отменить. Свяжитесь с поставщиком.", show_alert=True)
        await show_my_orders(cb, cb.from_user.id)
        return
    db.set_status(oid, "cancelled")
    db.log_order_event(oid, cb.from_user.id, "отменён клиентом")
    await safe_answer(cb, "Заказ отменён")
    await show_my_orders(cb, cb.from_user.id)
    await notify.to_suppliers(cb.bot, f"❌ Клиент отменил заказ №{oid}\n\n" + utils.order_text(db.get_order(oid), True))


# ---------- перенос даты и времени выдачи ----------
# Клиент сам меняет дату и/или время, только если до выдачи больше CHANGE_DATE_MIN_DAYS дней;
# новая дата не раньше «сегодня + CHANGE_DATE_MIN_DAYS». Можно оставить дату и поменять только время (и наоборот).
# Перед переносом клиент подтверждает, поставщики получают предупреждение «было / стало».

async def _own_changeable_order(cb: CallbackQuery, oid: int):
    row = db.get_order(oid)
    if not row or row["user_id"] != cb.from_user.id:
        await safe_answer(cb, "Заказ не найден", show_alert=True)
        return None
    if not utils.can_change_date(row):
        await safe_answer(
            cb,
            f"Дату и время уже нельзя изменить самостоятельно (до выдачи осталось не больше "
            f"{config.CHANGE_DATE_MIN_DAYS} дней или статус заказа изменился). Свяжитесь с поставщиком.",
            show_alert=True,
        )
        await show_my_orders(cb, cb.from_user.id)
        return None
    return row


def _pickup_parts(pickup: str) -> tuple[date, str]:
    d, t = pickup.split(" ")
    return date.fromisoformat(d), t


@router.callback_query(F.data.startswith("my:date:"))
async def change_date_start(cb: CallbackQuery, state: FSMContext) -> None:
    oid = int(cb.data.split(":")[2])
    row = await _own_changeable_order(cb, oid)
    if not row:
        return
    await safe_answer(cb)
    await state.clear()
    await state.update_data(oid=oid)
    await state.set_state(ChangeDateFSM.date)
    low = utils.change_date_min()
    cur_date, _t = _pickup_parts(row["pickup"])
    await render(
        cb,
        f"📅 Изменение даты и времени заказа №{oid}\n"
        f"Сейчас: {utils.fmt_pickup(row['pickup'])}\n\n"
        f"Выберите новую дату кнопкой или напишите её (ДД.ММ). Самая ранняя дата: {low:%d.%m.%Y}. "
        "Чтобы поменять только время, нажмите «Оставить дату».\n"
        "Поставщик получит уведомление об изменении.",
        ui.change_date_kb(low, cur_date),
    )


@router.callback_query(F.data == "cd:cancel")
async def change_date_cancel(cb: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(cb)
    await state.clear()
    await show_my_orders(cb, cb.from_user.id)


async def _ask_change_time(target: Message | CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    row = db.get_order(data["oid"])
    _d, cur_time = _pickup_parts(row["pickup"])
    new_date = date.fromisoformat(data["new_date"])
    await state.set_state(ChangeDateFSM.time)
    await render(
        target,
        f"Дата: {new_date:%d.%m.%Y}\n\n🕒 Выберите час получения кнопкой или напишите время (ЧЧ:ММ), "
        f"например 14:30. Сейчас: {cur_time}.",
        ui.change_hours_kb(cur_time),
    )


@router.callback_query(ChangeDateFSM.date, F.data.regexp(r"^cd:\d{4}-\d{2}-\d{2}$"))
async def change_date_pick(cb: CallbackQuery, state: FSMContext) -> None:
    try:
        d = date.fromisoformat(cb.data.split(":", 1)[1])
    except ValueError:
        await safe_answer(cb)
        return
    if d < utils.change_date_min():
        await safe_answer(cb, "Эта дата недоступна, выберите другую", show_alert=True)
        return
    await safe_answer(cb)
    await state.update_data(new_date=d.isoformat())
    await _ask_change_time(cb, state)


@router.callback_query(ChangeDateFSM.date, F.data == "cd:keep")
async def change_date_keep(cb: CallbackQuery, state: FSMContext) -> None:
    row = await _own_changeable_order(cb, (await state.get_data())["oid"])
    if not row:
        await state.clear()
        return
    await safe_answer(cb)
    await state.update_data(new_date=_pickup_parts(row["pickup"])[0].isoformat())
    await _ask_change_time(cb, state)


@router.message(ChangeDateFSM.date, ui.TEXT_INPUT)
async def change_date_type(message: Message, state: FSMContext) -> None:
    try:
        d = utils.parse_date(message.text, low=utils.change_date_min())
    except utils.InputError as e:
        await _error(message, str(e))
        return
    await state.update_data(new_date=d.isoformat())
    await _ask_change_time(message, state)


@router.callback_query(ChangeDateFSM.time, F.data.startswith("cth:"))
async def change_pick_hour(cb: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(cb)
    val = cb.data.split(":", 1)[1]
    if val == "back":
        await _ask_change_time(cb, state)
        return
    hour = int(val)
    await render(cb, f"🕒 Выбран час {hour:02d}. Теперь минуты:", ui.change_minutes_kb(hour))


@router.callback_query(ChangeDateFSM.time, F.data.startswith("ctm:"))
async def change_pick_minutes(cb: CallbackQuery, state: FSMContext) -> None:
    arg = cb.data[4:]
    if arg == "keep":
        row = await _own_changeable_order(cb, (await state.get_data())["oid"])
        if not row:
            await state.clear()
            return
        t = _pickup_parts(row["pickup"])[1]
    else:
        try:
            t = utils.parse_time(arg)
        except utils.InputError:
            await safe_answer(cb)
            return
    await safe_answer(cb)
    await _ask_change_confirm(cb, state, t)


@router.message(ChangeDateFSM.time, ui.TEXT_INPUT)
async def change_time_type(message: Message, state: FSMContext) -> None:
    try:
        t = utils.parse_time(message.text)
    except utils.InputError as e:
        await _error(message, str(e))
        return
    await _ask_change_confirm(message, state, t)


async def _ask_change_confirm(target: Message | CallbackQuery, state: FSMContext, new_time: str) -> None:
    data = await state.get_data()
    row = db.get_order(data["oid"])
    new_date = date.fromisoformat(data["new_date"])
    await state.update_data(new_time=new_time)
    await state.set_state(ChangeDateFSM.confirm)
    await render(
        target,
        f"Перенести заказ №{row['id']}?\n\n"
        f"Было: {utils.fmt_pickup(row['pickup'])}\n"
        f"Станет: {new_date:%d.%m.%Y} {new_time}",
        ui.change_date_confirm_kb(),
    )


@router.callback_query(ChangeDateFSM.confirm, F.data == "cd:ok")
async def change_date_apply(cb: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    row = await _own_changeable_order(cb, data["oid"])
    if not row:
        await state.clear()
        return
    new_date = date.fromisoformat(data["new_date"])
    if new_date < utils.change_date_min():  # дата могла устареть, пока клиент думал
        await safe_answer(cb, "Эта дата уже недоступна, выберите другую", show_alert=True)
        await state.set_state(ChangeDateFSM.date)
        low = utils.change_date_min()
        await render(cb, f"Выберите новую дату (не раньше {low:%d.%m.%Y}):",
                     ui.change_date_kb(low, _pickup_parts(row["pickup"])[0]))
        return
    old_pickup = row["pickup"]
    new_pickup = f"{new_date.isoformat()} {data['new_time']}"
    if new_pickup == old_pickup:
        await state.clear()
        await safe_answer(cb, "Дата и время остались прежними, ничего не изменилось", show_alert=True)
        await show_my_orders(cb, cb.from_user.id)
        return
    old_d, old_t = _pickup_parts(old_pickup)
    what = {(True, False): "ДАТУ", (False, True): "ВРЕМЯ"}.get((new_date != old_d, data["new_time"] != old_t),
                                                              "ДАТУ И ВРЕМЯ")
    db.update_order(row["id"], pickup=new_pickup)
    db.log_order_event(
        row["id"], cb.from_user.id,
        f"клиент изменил {what.lower()} выдачи: {utils.fmt_pickup(old_pickup)} → {utils.fmt_pickup(new_pickup)}",
    )
    await state.clear()
    await safe_answer(cb, "Заказ перенесён")
    await show_my_orders(cb, cb.from_user.id)
    await notify.to_suppliers(
        cb.bot,
        f"⚠️ КЛИЕНТ ИЗМЕНИЛ {what} ВЫДАЧИ по заказу №{row['id']}\n"
        f"Было: {utils.fmt_pickup(old_pickup)}\n"
        f"Стало: {utils.fmt_pickup(new_pickup)}\n\n" + utils.order_text(db.get_order(row["id"]), True),
    )


# ---------- мои данные (профиль) ----------
# Профиль это одна запись на Telegram ID: ФИО и телефон меняются, а не дублируются.
# В уже оформленных заказах данные остаются такими, как были при оформлении.

def _profile_text(user_id: int) -> str:
    u = db.get_user(user_id)
    name = u["full_name"] if u and u["full_name"] else "не указано"
    phone = u["phone"] if u and u["phone"] else "не указан"
    return (
        "👤 Мои данные\n\n"
        f"ФИО: {name}\n"
        f"Телефон: {phone}\n\n"
        "Эти данные подставляются в новые заказы. В уже оформленных заказах они не меняются."
    )


@router.message(F.text == ui.BTN_SUPPORT)
async def support_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(SupportFSM.text)
    await message.answer(
        "🆘 Опишите вопрос или проблему одним сообщением, оно сразу уйдёт администратору. "
        "Ответ придёт сюда, в бот.",
        reply_markup=ui.cancel_kb("sup:cancel"),
    )


@router.callback_query(F.data == "sup:cancel")
async def support_cancel(cb: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(cb)
    await state.clear()
    await msg(cb).answer("Отменено.", reply_markup=ui.main_menu(cb.from_user.id))


@router.message(SupportFSM.text, ui.TEXT_INPUT)
async def support_send(message: Message, state: FSMContext) -> None:
    text = message.text.strip()
    if len(text) > SUPPORT_MAX:
        await message.answer(f"⚠️ Слишком длинно ({len(text)}). Сократите до {SUPPORT_MAX} символов.")
        return
    uid = message.from_user.id
    now = time.monotonic()
    if now - _support_last.get(uid, -999) < 20:
        await message.answer("⏳ Подождите несколько секунд перед следующим сообщением.")
        return
    u = db.get_user(uid)
    name = (u["full_name"] if u and u["full_name"] else message.from_user.full_name) or "без имени"
    phone = u["phone"] if u and u["phone"] else "не указан"
    tag = f"@{message.from_user.username}" if message.from_user.username else "без @username"
    sent = await notify.to_admins(
        message.bot,
        f"🆘 Обращение в поддержку\n\nОт: {name} ({tag})\nTelegram ID: {uid}\nТелефон: {phone}\n\n{text}",
        ui.support_reply_kb(uid),
    )
    await state.clear()
    if sent:
        _support_last[uid] = now
        await message.answer("✅ Сообщение отправлено администратору. Ответ придёт сюда.",
                             reply_markup=ui.main_menu(uid))
    else:
        await message.answer("⚠️ Не получилось отправить, попробуйте чуть позже.", reply_markup=ui.main_menu(uid))


@router.message(F.text == ui.BTN_PROFILE)
async def show_profile(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(_profile_text(message.from_user.id), reply_markup=ui.profile_kb())


@router.callback_query(F.data == "pf:del")
async def profile_delete_ask(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    active = db.count_active_orders(cb.from_user.id)
    if active:
        await safe_answer(
            cb,
            f"У вас есть активные заказы ({active}). Данные можно удалить после их выполнения или отмены.",
            show_alert=True,
        )
        return
    await safe_answer(cb)
    await render(
        cb,
        "🗑 Удалить ваши данные?\n\n"
        "Будут удалены ФИО и телефон из профиля и ваши чеки. В прошлых заказах имя, телефон, @username и "
        "комментарии будут стёрты, а сами заказы (состав и суммы) останутся в учёте без привязки к вам.\n\n"
        "Сообщения, которые уже пришли поставщику в Telegram, бот удалить не может. "
        "Отменить удаление нельзя.",
        ui.confirm_delete_kb("pf:delyes", "pf:back"),
    )


@router.callback_query(F.data == "pf:back")
async def profile_back(cb: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(cb)
    await state.clear()
    await render(cb, _profile_text(cb.from_user.id), ui.profile_kb())


@router.callback_query(F.data == "pf:delyes")
async def profile_delete_do(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    paths = db.erase_user(cb.from_user.id)
    if paths is None:
        await safe_answer(cb, "Есть активные заказы: сначала дождитесь их выполнения или отмените.", show_alert=True)
        return
    for path in paths:
        try:
            os.remove(path)
        except OSError:
            pass
    await safe_answer(cb)
    await render(cb, "✅ Ваши данные удалены.")
    await msg(cb).answer(
        "Если захотите заказать снова, нажмите «🛒 Заказ»: бот попросит ФИО и телефон заново.",
        reply_markup=ui.main_menu(cb.from_user.id),
    )


@router.callback_query(F.data.in_({"pf:name", "pf:phone"}))
async def profile_edit(cb: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(cb)
    await state.clear()
    if cb.data == "pf:name":
        await state.set_state(ProfileFSM.name)
        await msg(cb).answer("👤 Напишите новые фамилию и имя, например: Иванов Иван")
    else:
        await state.set_state(ProfileFSM.phone)
        u = db.get_user(cb.from_user.id)
        await msg(cb).answer(
            "📞 Отправьте новый номер кнопкой ниже или напишите его, например +7 999 123-45-67",
            reply_markup=ui.phone_reply(u["phone"] if u and u["phone"] else None),
        )


@router.message(ProfileFSM.name, ui.TEXT_INPUT)
async def profile_name(message: Message, state: FSMContext) -> None:
    try:
        name = utils.parse_name(message.text)
    except utils.InputError as e:
        await _error(message, str(e))
        return
    db.set_user_name(message.from_user.id, name)
    await state.clear()
    await message.answer("✅ ФИО обновлено.", reply_markup=ui.main_menu(message.from_user.id))
    await message.answer(_profile_text(message.from_user.id), reply_markup=ui.profile_kb())


async def _profile_phone_done(message: Message, state: FSMContext, raw: str) -> None:
    try:
        phone = utils.parse_phone(raw)
    except utils.InputError as e:
        await _error(message, str(e))
        return
    db.set_user_phone(message.from_user.id, phone)
    await state.clear()
    await message.answer("✅ Телефон обновлён.", reply_markup=ui.main_menu(message.from_user.id))
    await message.answer(_profile_text(message.from_user.id), reply_markup=ui.profile_kb())


@router.message(ProfileFSM.phone, F.contact)
async def profile_phone_contact(message: Message, state: FSMContext) -> None:
    await _profile_phone_done(message, state, message.contact.phone_number)


@router.message(ProfileFSM.phone, ui.TEXT_INPUT)
async def profile_phone_text(message: Message, state: FSMContext) -> None:
    await _profile_phone_done(message, state, message.text)
