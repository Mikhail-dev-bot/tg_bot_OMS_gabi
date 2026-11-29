"""Поставщик: редактор товаров и цен, картинка прайса."""
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

import db
import ui
import utils
from filters import IsSupplier
from tgutil import render, safe_answer

router = Router()
router.message.filter(IsSupplier())
router.callback_query.filter(IsSupplier())


class ProductFSM(StatesGroup):
    add_name = State()
    add_price = State()
    edit_price = State()
    edit_name = State()
    photo = State()


def _list_text() -> str:
    products = db.list_products(active_only=False)
    head = "🛠 Товары и цены\nНажмите на товар, чтобы изменить цену, название, скрыть или удалить.\n🙈 значит скрыт от клиентов."
    if not products:
        head += "\n\nТоваров пока нет."
    return head


def _card_text(p) -> str:
    status = "показывается клиентам" if p["active"] else "🙈 скрыт от клиентов"
    return f"{p['name']}\nЦена: {utils.money(p['price'])}\nСтатус: {status}"


async def show_list(target: Message | CallbackQuery) -> None:
    await render(target, _list_text(), ui.products_kb(db.list_products(active_only=False)))


async def show_card(target: Message | CallbackQuery, pid: int) -> None:
    p = db.get_product(pid)
    if not p:
        await show_list(target)
        return
    await render(target, _card_text(p), ui.product_card_kb(p))


def _valid_name(text: str) -> str:
    name = " ".join((text or "").split())
    if not (1 <= len(name) <= 60):
        raise utils.InputError("Название: от 1 до 60 символов.")
    return name


@router.message(F.text == ui.BTN_PRODUCTS)
async def open_products(message: Message, state: FSMContext) -> None:
    await state.clear()
    await show_list(message)


@router.callback_query(F.data.startswith("pr:"))
async def products_cb(cb: CallbackQuery, state: FSMContext) -> None:
    parts = cb.data.split(":")
    action = parts[1]
    await safe_answer(cb)

    if action == "list":
        await state.clear()
        await show_list(cb)
    elif action.isdigit():
        await state.clear()
        await show_card(cb, int(action))
    elif action == "add":
        await state.clear()
        await state.set_state(ProductFSM.add_name)
        await render(cb, "➕ Новый товар\n\nНапишите название (например: Пончики):", ui.cancel_kb("pr:list"))
    elif action in ("price", "name"):
        pid = int(parts[2])
        p = db.get_product(pid)
        if not p:
            await show_list(cb)
            return
        await state.clear()
        await state.update_data(pid=pid)
        if action == "price":
            await state.set_state(ProductFSM.edit_price)
            await render(
                cb,
                f"{p['name']}\nСейчас: {utils.money(p['price'])}\n\nНапишите новую цену в рублях (число):",
                ui.cancel_kb(f"pr:{pid}"),
            )
        else:
            await state.set_state(ProductFSM.edit_name)
            await render(cb, f"Сейчас: {p['name']}\n\nНапишите новое название:", ui.cancel_kb(f"pr:{pid}"))
    elif action == "tog":
        pid = int(parts[2])
        p = db.get_product(pid)
        if p:
            db.set_product_active(pid, not p["active"])
        await show_card(cb, pid)
    elif action == "del":
        pid = int(parts[2])
        p = db.get_product(pid)
        if not p:
            await show_list(cb)
            return
        await render(
            cb,
            f"Удалить «{p['name']}»?\nСтарые заказы с этим товаром не изменятся. "
            "Если не уверены, лучше скрыть товар.",
            ui.confirm_delete_kb(f"pr:delyes:{pid}", f"pr:{pid}"),
        )
    elif action == "delyes":
        db.delete_product(int(parts[2]))
        await show_list(cb)
    elif action == "photo":
        await state.clear()
        await state.set_state(ProductFSM.photo)
        await render(
            cb,
            "🖼 Пришлите новую картинку прайса (как фото). Она будет показываться клиентам "
            "вместе с текстом актуальных цен.",
            ui.price_photo_kb(),
        )
    elif action == "photoreset":
        db.set_setting("price_photo", "")
        await state.clear()
        await render(cb, "Вернул исходную картинку прайса ✅", ui.cancel_kb("pr:list"))


@router.message(ProductFSM.add_name, ui.TEXT_INPUT)
async def add_name(message: Message, state: FSMContext) -> None:
    try:
        name = _valid_name(message.text)
    except utils.InputError as e:
        await message.answer("⚠️ " + str(e))
        return
    await state.update_data(new_name=name)
    await state.set_state(ProductFSM.add_price)
    await message.answer(f"{name}\n\nТеперь цена за штуку в рублях (число):", reply_markup=ui.cancel_kb("pr:list"))


@router.message(ProductFSM.add_price, ui.TEXT_INPUT)
async def add_price(message: Message, state: FSMContext) -> None:
    try:
        price = utils.parse_price(message.text)
    except utils.InputError as e:
        await message.answer("⚠️ " + str(e))
        return
    name = (await state.get_data())["new_name"]
    pid = db.add_product(name, price)
    await state.clear()
    await message.answer(f"✅ Добавлено: {name} · {utils.money(price)}")
    await show_card(message, pid)


@router.message(ProductFSM.edit_price, ui.TEXT_INPUT)
async def edit_price(message: Message, state: FSMContext) -> None:
    try:
        price = utils.parse_price(message.text)
    except utils.InputError as e:
        await message.answer("⚠️ " + str(e))
        return
    pid = (await state.get_data())["pid"]
    db.set_product_price(pid, price)
    await state.clear()
    await message.answer("✅ Цена обновлена. Новые заказы считаются по ней, старые не меняются.")
    await show_card(message, pid)


@router.message(ProductFSM.edit_name, ui.TEXT_INPUT)
async def edit_name(message: Message, state: FSMContext) -> None:
    try:
        name = _valid_name(message.text)
    except utils.InputError as e:
        await message.answer("⚠️ " + str(e))
        return
    pid = (await state.get_data())["pid"]
    db.set_product_name(pid, name)
    await state.clear()
    await message.answer("✅ Название обновлено.")
    await show_card(message, pid)


@router.message(ProductFSM.photo, F.photo)
async def set_price_photo(message: Message, state: FSMContext) -> None:
    db.set_setting("price_photo", message.photo[-1].file_id)
    await state.clear()
    await message.answer("✅ Картинка прайса обновлена.")
    await show_list(message)
