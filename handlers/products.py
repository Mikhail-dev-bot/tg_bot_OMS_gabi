"""Поставщик: редактор товаров и цен, картинка прайса."""
import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, FSInputFile, Message

import config
import db
import ui
import utils
from filters import IsSupplier
from tgutil import msg, render, safe_answer, send_price_images

router = Router()
router.message.filter(IsSupplier())
router.callback_query.filter(IsSupplier())


class ProductFSM(StatesGroup):
    add_name = State()
    add_price = State()
    edit_price = State()
    edit_name = State()
    group = State()
    descr = State()
    sec_add = State()
    sec_ren = State()
    photo = State()
    bulk = State()


def _list_text() -> str:
    products = db.list_products(active_only=False)
    head = "🛠 Товары и цены\nНажмите на товар, чтобы изменить цену, название, скрыть или удалить.\n🙈 значит скрыт от клиентов."
    if not products:
        head += "\n\nТоваров пока нет."
    return head


def _card_text(p) -> str:
    status = "показывается клиентам" if p["active"] else "🙈 скрыт от клиентов"
    out = f"{p['name']}\nЦена: {utils.money(p['price'])}\nСтатус: {status}"
    cat = db.get_category(p["category_id"]) if p["category_id"] else None
    out += f"\nРаздел: {cat['name'] if cat else 'нет'}"
    out += f"\nГруппа для акций: {p['promo_group'] or 'нет'}"
    if p["descr"]:
        out += f"\nОписание: {p['descr']}"
    return out


def _valid_section_name(text: str, skip_id: int | None = None) -> str:
    name = " ".join((text or "").split())
    if not (1 <= len(name) <= 30):
        raise utils.InputError("Название раздела: от 1 до 30 символов.")
    if any(c["name"].casefold() == name.casefold() and c["id"] != skip_id for c in db.list_categories()):
        raise utils.InputError("Раздел с таким названием уже есть.")
    return name


async def show_sections(target: Message | CallbackQuery, note: str = "") -> None:
    cats = db.list_categories()
    text = (note + "\n\n" if note else "") + (
        "📂 Разделы витрины\nКлиент сначала выбирает раздел, потом товар. Пустые разделы клиенту не видны. "
        "Порядок можно менять в карточке раздела."
    )
    if not cats:
        text += "\n\nРазделов пока нет."
    await render(target, text, ui.categories_kb(cats))


async def show_sort_next(target: Message | CallbackQuery, state: FSMContext) -> None:
    """Мастер раскладки: по одному товару без раздела, кнопками выбираем раздел."""
    skip = set((await state.get_data()).get("sort_skip") or [])
    todo = [p for p in db.uncategorized_products(False) if p["id"] not in skip]
    if not todo or not db.list_categories():
        await state.update_data(sort_skip=[])
        await render(target, "✅ Раскладка закончена.\n\n" + _list_text(),
                     ui.products_kb(db.list_products(active_only=False)))
        return
    p = todo[0]
    await render(
        target,
        f"🧺 Раскладка по разделам (осталось {len(todo)})\n\n{p['name']} · {utils.money(p['price'])}\n\n"
        "В какой раздел отнести?",
        ui.sort_kb(p["id"], db.list_categories()),
    )


def _valid_group(text: str) -> str:
    name = " ".join((text or "").split())
    if not (1 <= len(name) <= 20) or ":" in name:
        raise utils.InputError("Название группы: до 20 символов, без двоеточия.")
    return name


async def show_list(target: Message | CallbackQuery) -> None:
    await render(target, _list_text(), ui.products_kb(db.list_products(active_only=False)))


async def show_card(target: Message | CallbackQuery, pid: int) -> None:
    p = db.get_product(pid)
    if not p:
        await show_list(target)
        return
    await render(target, _card_text(p), ui.product_card_kb(p))


MAX_UPLOADED_IMAGES = 9  # вместе с исходной не больше 10: лимит альбома Telegram


async def show_images(target: Message | CallbackQuery, note: str = "") -> None:
    images = db.list_price_images()
    default_exists = config.PRICE_IMAGE.exists()
    default_visible = default_exists and db.get_setting("price_default_hidden") != "1"
    parts = []
    if note:
        parts.append(note)
    parts.append(
        "🖼 Картинки прайса\n"
        f"Исходная: {'показывается' if default_visible else ('скрыта' if default_exists else 'нет')}\n"
        f"Загружено вами: {len(images)} из {MAX_UPLOADED_IMAGES}\n"
        "Клиент видит все картинки одним альбомом, а под ним текст с актуальными ценами."
    )
    await render(target, "\n\n".join(parts), ui.price_images_kb(images, default_exists, default_visible))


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
    elif action == "noop":
        return
    elif action == "cat":
        pid = int(parts[2])
        p = db.get_product(pid)
        if not p:
            await show_list(cb)
            return
        await state.clear()
        if not db.list_categories():
            await render(cb, "Разделов пока нет. Создайте их в «📂 Разделы».", ui.cancel_kb(f"pr:{pid}"))
            return
        await render(cb, f"{p['name']}\n\nВ какой раздел отнести?", ui.category_pick_kb(pid, db.list_categories()))
    elif action == "setcat":
        pid, cid = int(parts[2]), int(parts[3])
        if db.get_product(pid):
            db.set_product_category(pid, cid if db.get_category(cid) else None)
        await state.clear()
        await show_card(cb, pid)
    elif action == "sortall":
        await state.clear()
        await state.update_data(sort_skip=[])
        await show_sort_next(cb, state)
    elif action == "sortset":
        pid, cid = int(parts[2]), int(parts[3])
        if db.get_product(pid):
            db.set_product_category(pid, cid if db.get_category(cid) else None)
        await show_sort_next(cb, state)
    elif action == "sortskip":
        skip = list((await state.get_data()).get("sort_skip") or [])
        skip.append(int(parts[2]))
        await state.update_data(sort_skip=skip)
        await show_sort_next(cb, state)
    elif action == "secs":
        await state.clear()
        await show_sections(cb)
    elif action == "secadd":
        await state.clear()
        await state.set_state(ProductFSM.sec_add)
        await render(cb, "➕ Новый раздел\n\nНапишите название (например: Печенье):", ui.cancel_kb("pr:secs"))
    elif action in ("sec", "secup", "secdn", "secren", "secdel", "secdelyes"):
        cid = int(parts[2])
        c = db.get_category(cid)
        if not c:
            await show_sections(cb)
            return
        if action in ("secup", "secdn"):
            db.move_category(cid, -1 if action == "secup" else 1)
            await show_sections(cb)
        elif action == "secren":
            await state.clear()
            await state.update_data(cid=cid)
            await state.set_state(ProductFSM.sec_ren)
            await render(cb, f"Сейчас: {c['name']}\n\nНапишите новое название:", ui.cancel_kb(f"pr:sec:{cid}"))
        elif action == "secdel":
            n = sum(1 for p in db.list_products(False) if p["category_id"] == cid)
            await render(
                cb,
                f"Удалить раздел «{c['name']}»?\nТоваров в нём: {n}. Они останутся, просто без раздела.",
                ui.confirm_delete_kb(f"pr:secdelyes:{cid}", f"pr:sec:{cid}"),
            )
        elif action == "secdelyes":
            db.delete_category(cid)
            await show_sections(cb, "Раздел удалён.")
        else:
            n = sum(1 for p in db.list_products(False) if p["category_id"] == cid)
            await state.clear()
            await render(cb, f"📂 {c['name']}\nТоваров: {n}", ui.category_card_kb(cid))
    elif action in ("grp", "descr"):
        pid = int(parts[2])
        p = db.get_product(pid)
        if not p:
            await show_list(cb)
            return
        await state.clear()
        await state.update_data(pid=pid)
        if action == "grp":
            await state.set_state(ProductFSM.group)
            await render(
                cb,
                f"{p['name']}\nГруппа: {p['promo_group'] or 'нет'}\n\n"
                "Группа нужна для автоскидок-комплектов (например, «любые 4 из группы за 1 500 ₽»). "
                "Выберите группу кнопкой или напишите название новой (до 20 символов):",
                ui.group_pick_kb(pid, db.list_groups()),
            )
        else:
            await state.set_state(ProductFSM.descr)
            await render(
                cb,
                f"{p['name']}\nСейчас: {p['descr'] or 'нет'}\n\n"
                "Напишите короткое описание вкуса (до 200 символов). Клиент увидит его в прайсе и при выборе товара. "
                "Чтобы убрать описание, отправьте «-».",
                ui.cancel_kb(f"pr:{pid}"),
            )
    elif action == "grpset":
        pid = int(parts[2])
        group = ":".join(parts[3:]).strip()
        if db.get_product(pid):
            db.set_product_group(pid, group or None)
        await state.clear()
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
        await show_images(cb)
    elif action == "imgadd":
        if len(db.list_price_images()) >= MAX_UPLOADED_IMAGES:
            await show_images(cb, f"Можно не больше {MAX_UPLOADED_IMAGES} загруженных картинок. Удалите лишнюю.")
            return
        await state.clear()
        await state.set_state(ProductFSM.photo)
        await render(cb, "🖼 Пришлите картинку прайса (как фото).", ui.cancel_kb("pr:photo"))
    elif action == "imgdel":
        db.delete_price_image(int(parts[2]))
        await show_images(cb, "Картинка удалена.")
    elif action == "imgmgr":
        await state.clear()
        await _send_image_manager(cb)
    elif action == "imgx":  # удаление с превью: кнопка под самой картинкой
        what = parts[2]
        if what == "def":
            db.set_setting("price_default_hidden", "1")
        else:
            db.delete_price_image(int(what))
        try:
            await msg(cb).edit_caption(caption="🗑 Удалена", reply_markup=None)
        except TelegramAPIError:
            pass
    elif action == "bulk":
        await state.clear()
        await state.set_state(ProductFSM.bulk)
        lines = "\n".join(f"{p['name']} - {p['price']}" for p in db.list_products(active_only=False))
        await render(
            cb,
            "📝 Обновление цен списком\n\n"
            "Скопируйте список ниже, поменяйте нужные цены и отправьте одним сообщением. "
            "Строки, которые не менялись, можно убрать.\n\n"
            "Ещё можно сразу всем: «все +10%», «все -5%» или «все +20» (в рублях).\n\n" + lines,
            ui.cancel_kb("pr:list"),
        )
    elif action == "bulkyes":
        changes = (await state.get_data()).get("bulk") or []
        n = 0
        for pid, price in changes:
            if db.get_product(pid):
                db.set_product_price(pid, price)
                n += 1
        await state.clear()
        await render(cb, f"✅ Цены обновлены: {n}. Новые заказы считаются по ним, старые не меняются.",
                     ui.products_kb(db.list_products(active_only=False)))
    elif action == "imgdef":
        hidden = db.get_setting("price_default_hidden") == "1"
        db.set_setting("price_default_hidden", "" if hidden else "1")
        await show_images(cb)
    elif action == "imgview":
        if not await send_price_images(cb.message, "Так видит клиент"):
            await cb.message.answer("Картинок прайса нет: клиент увидит только текст с ценами.")


async def _send_image_manager(cb: CallbackQuery) -> None:
    """Каждая картинка присылается отдельно с кнопкой удаления под ней, чтобы выбирать глазами."""
    m = msg(cb)
    sent = 0
    if config.PRICE_IMAGE.exists() and db.get_setting("price_default_hidden") != "1":
        await m.answer_photo(FSInputFile(config.PRICE_IMAGE), caption="Исходная картинка",
                             reply_markup=ui.image_delete_kb("pr:imgx:def"))
        sent += 1
    for n, img in enumerate(db.list_price_images(), 1):
        try:
            await m.answer_photo(img["file_id"], caption=f"Картинка {n}",
                                 reply_markup=ui.image_delete_kb(f"pr:imgx:{img['id']}"))
            sent += 1
        except TelegramAPIError as e:
            logging.getLogger(__name__).warning("Картинка прайса %s не показана: %s", img["id"], e)
            await m.answer(f"Картинка {n} недоступна в Telegram.", reply_markup=ui.image_delete_kb(f"pr:imgx:{img['id']}"))
    if not sent:
        await show_images(cb, "Картинок для удаления нет.")
        return
    await m.answer("Нажмите «🗑» под картинкой, которую нужно убрать.", reply_markup=ui.cancel_kb("pr:photo"))


@router.message(ProductFSM.bulk, ui.TEXT_INPUT)
async def bulk_text(message: Message, state: FSMContext) -> None:
    products = db.list_products(active_only=False)
    changes, bad = utils.parse_bulk_prices(message.text, products)
    if not changes:
        extra = ("\n\nНе поняты строки:\n" + "\n".join(bad)) if bad else ""
        await message.answer("Изменений цен нет. Проверьте названия и цены." + extra)
        return
    await state.update_data(bulk=[[p["id"], new] for p, new in changes])
    text = "Будут изменены цены:\n\n" + "\n".join(f"{p['name']}: {p['price']} → {new} ₽" for p, new in changes)
    if bad:
        text += "\n\n⚠️ Не поняты и пропущены:\n" + "\n".join(bad)
    await message.answer(text, reply_markup=ui.bulk_confirm_kb())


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


@router.message(ProductFSM.sec_add, ui.TEXT_INPUT)
async def section_add(message: Message, state: FSMContext) -> None:
    try:
        name = _valid_section_name(message.text)
    except utils.InputError as e:
        await message.answer("⚠️ " + str(e))
        return
    db.add_category(name)
    await state.clear()
    await show_sections(message, f"✅ Раздел «{name}» добавлен.")


@router.message(ProductFSM.sec_ren, ui.TEXT_INPUT)
async def section_rename(message: Message, state: FSMContext) -> None:
    cid = (await state.get_data())["cid"]
    try:
        name = _valid_section_name(message.text, skip_id=cid)
    except utils.InputError as e:
        await message.answer("⚠️ " + str(e))
        return
    db.rename_category(cid, name)
    await state.clear()
    await show_sections(message, "✅ Название обновлено.")


@router.message(ProductFSM.group, ui.TEXT_INPUT)
async def set_group(message: Message, state: FSMContext) -> None:
    try:
        group = _valid_group(message.text)
    except utils.InputError as e:
        await message.answer("⚠️ " + str(e))
        return
    pid = (await state.get_data())["pid"]
    db.set_product_group(pid, group)
    await state.clear()
    await message.answer(f"✅ Группа: {group}")
    await show_card(message, pid)


@router.message(ProductFSM.descr, ui.TEXT_INPUT)
async def set_descr(message: Message, state: FSMContext) -> None:
    text = " ".join((message.text or "").split())
    if text == "-":
        text = ""
    if len(text) > 200:
        await message.answer("⚠️ Описание: до 200 символов.")
        return
    pid = (await state.get_data())["pid"]
    db.set_product_descr(pid, text or None)
    await state.clear()
    await message.answer("✅ Описание обновлено." if text else "✅ Описание убрано.")
    await show_card(message, pid)


@router.message(ProductFSM.photo, F.photo)
async def set_price_photo(message: Message, state: FSMContext) -> None:
    if len(db.list_price_images()) >= MAX_UPLOADED_IMAGES:
        await state.clear()
        await show_images(message, f"Можно не больше {MAX_UPLOADED_IMAGES} загруженных картинок.")
        return
    db.add_price_image(message.photo[-1].file_id)
    await state.clear()
    await show_images(message, "✅ Картинка добавлена.")
