"""Администратор: просмотр и правка любых заказов (для отладки и решения локальных проблем).

Остальной функционал поставщика и клиента админу доступен как обычно.
Все изменения записываются в журнал заказа и видны в карточке.
"""
import asyncio
import json
import logging
import os

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, FSInputFile, Message

import db
import pricing
import ui
import utils
from filters import IsAdmin
from handlers.supplier import send_receipts
from tgutil import msg, render, safe_answer

log = logging.getLogger(__name__)

router = Router()
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())

FIELDS = {
    "name": ("ФИО", "full_name"),
    "phone": ("Телефон", "phone"),
    "dt": ("Дата и время получения", "pickup"),
    "cm": ("Комментарий", "comment"),
}
PROMPTS = {
    "name": "Напишите новые фамилию и имя (меняется только в этом заказе, профиль клиента не затрагивается):",
    "phone": "Напишите новый телефон, например +7 999 123-45-67 (только в этом заказе):",
    "dt": "Напишите дату и время получения: ДД.ММ.ГГГГ ЧЧ:ММ (без ограничений по сроку), например 05.12.2026 14:30",
    "cm": "Напишите новый комментарий (до 300 символов) или «-», чтобы убрать комментарий:",
}


class AdminFSM(StatesGroup):
    find = State()
    edit = State()
    reply = State()


def _log(oid: int, admin_id: int, text: str) -> None:
    db.log_order_event(oid, admin_id, f"админ {admin_id}: {text}")


async def show_panel(target: Message | CallbackQuery) -> None:
    await render(
        target,
        "🛡 Админ-панель\n\nПоиск работает по UID заказа, номеру заказа, Telegram ID клиента, "
        "телефону (от 4 цифр), ФИО, @username и тексту комментария.",
        ui.admin_menu_kb(),
    )


async def show_order(target: Message | CallbackQuery, oid: int) -> None:
    row = db.get_order(oid)
    if not row:
        await render(target, f"Заказ №{oid} не найден (возможно, удалён).", ui.admin_menu_kb())
        return
    await render(target, utils.order_admin_text(row), ui.admin_order_kb(oid))


async def show_results(target: Message | CallbackQuery, rows, title: str) -> None:
    if not rows:
        await render(target, "Ничего не найдено.", ui.admin_menu_kb())
    else:
        await render(target, f"{title}: {len(rows)}\nВыберите заказ:", ui.admin_results_kb(rows))


@router.message(F.text == ui.BTN_ADMIN)
async def open_panel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await show_panel(message)


@router.callback_query(F.data.startswith("ad:"))
async def panel_cb(cb: CallbackQuery, state: FSMContext) -> None:
    action = cb.data.split(":")[1]
    await safe_answer(cb)
    if action == "menu":
        await state.clear()
        await show_panel(cb)
    elif action == "find":
        await state.clear()
        await state.set_state(AdminFSM.find)
        await render(
            cb,
            "🔍 Напишите, что искать: UID заказа, номер, Telegram ID, телефон, ФИО или @username.",
            ui.cancel_kb("ad:menu"),
        )
    elif action == "recent":
        await state.clear()
        await show_results(cb, db.list_orders(limit=10, newest_first=True), "Последние заказы")
    elif action == "backup":
        path = await asyncio.to_thread(db.export_snapshot)
        try:
            await msg(cb).answer_document(
                FSInputFile(path, filename="orders.db"),
                caption="💾 Снимок базы. Внутри имена и телефоны клиентов: не пересылайте и удалите после проверки.",
            )
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
    elif action == "stats":
        s = db.stats()
        labels = utils.STATUS_LABELS
        lines = [f"{labels[k]}: {s['by_status'].get(k, 0)}" for k in labels]
        await render(
            cb,
            "📊 Сводка\n\n"
            f"Заказов всего: {s['orders']}\n" + "\n".join(lines) + "\n\n"
            f"Выполнено на сумму: {utils.money(s['revenue_done'])}\n"
            f"Клиентов в базе: {s['users']}\n"
            f"Чеков на хранении: {s['receipts']}",
            ui.cancel_kb("ad:menu"),
        )


@router.callback_query(F.data.startswith("sp:r:"))
async def support_reply_start(cb: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(cb)
    uid = int(cb.data.split(":")[2])
    await state.clear()
    await state.set_state(AdminFSM.reply)
    await state.update_data(reply_uid=uid)
    await msg(cb).answer(f"✉️ Напишите ответ клиенту (Telegram ID {uid}):", reply_markup=ui.cancel_kb("ad:menu"))


@router.message(AdminFSM.reply, ui.TEXT_INPUT)
async def support_reply_send(message: Message, state: FSMContext) -> None:
    uid = (await state.get_data()).get("reply_uid")
    if not uid:
        await state.clear()
        return
    try:
        await message.bot.send_message(uid, "💬 Ответ поддержки:\n\n" + message.text.strip())
    except TelegramAPIError as e:
        await message.answer(f"⚠️ Не доставлено: {e}")
        return
    await state.clear()
    await message.answer("✅ Ответ отправлен клиенту.")


@router.message(AdminFSM.find, ui.TEXT_INPUT)
async def do_find(message: Message, state: FSMContext) -> None:
    rows = db.find_orders(message.text)
    await state.clear()
    if len(rows) == 1:
        await show_order(message, rows[0]["id"])
    else:
        await show_results(message, rows, "Найдено заказов")


@router.callback_query(F.data.startswith("ao:"))
async def order_cb(cb: CallbackQuery, state: FSMContext) -> None:
    parts = cb.data.split(":")
    if parts[1] == "noop":
        await safe_answer(cb)
        return
    oid = int(parts[1])
    action = parts[2] if len(parts) > 2 else "card"
    row = db.get_order(oid)
    if not row:
        await safe_answer(cb, "Заказ не найден (удалён?)", show_alert=True)
        await show_panel(cb)
        return
    admin_id = cb.from_user.id
    await safe_answer(cb)

    if action == "card":
        await state.clear()
        await show_order(cb, oid)

    elif action == "st":
        await render(
            cb,
            f"Заказ №{oid}: текущий статус {utils.STATUS_LABELS[row['status']]}\n"
            "Выберите новый. Клиенту уведомление не отправляется.",
            ui.admin_status_kb(oid, row["status"]),
        )
    elif action == "setst":
        new = parts[3]
        if new in utils.STATUS_LABELS and new != row["status"]:
            _log(oid, admin_id, f"статус: {utils.STATUS_PLAIN[row['status']]} → {utils.STATUS_PLAIN[new]}")
            db.set_status(oid, new)
        await show_order(cb, oid)

    elif action == "ed":
        field = parts[3]
        label, col = FIELDS[field]
        cur = row[col]
        shown = utils.fmt_pickup(cur) if field == "dt" else (cur or "не указан")
        await state.clear()
        await state.set_state(AdminFSM.edit)
        await state.update_data(oid=oid, field=field)
        await render(
            cb, f"Заказ №{oid}\n{label}: {shown}\n\n{PROMPTS[field]}", ui.cancel_kb(f"ao:{oid}")
        )

    elif action == "items":
        await _show_items(cb, oid)
    elif action in ("q", "rm"):
        items = utils.order_items(row)
        idx = int(parts[3])
        if not (0 <= idx < len(items)):
            await _show_items(cb, oid)
            return
        if action == "q":
            delta = int(parts[4])
            old = items[idx][1]
            items[idx][1] = max(1, min(items[idx][1] + delta, 999))
            if items[idx][1] != old:
                _log(oid, admin_id, f"состав: {items[idx][0]} {old} → {items[idx][1]} шт.")
        else:
            if len(items) == 1:
                await safe_answer(cb, "Нельзя убрать последнюю позицию. Удалите заказ целиком.", show_alert=True)
                return
            _log(oid, admin_id, f"состав: убрано «{items[idx][0]}»")
            items.pop(idx)
        _save_items(oid, items)
        await _show_items(cb, oid)
    elif action == "addm":
        await render(cb, f"Заказ №{oid}: какой товар добавить (1 шт., количество поправите «+»)?", ui.admin_products_kb(oid))
    elif action == "addp":
        p = db.get_product(int(parts[3]))
        if p:
            items = utils.order_items(row)
            for it in items:
                if it[0] == p["name"]:
                    it[1] += 1
                    break
            else:
                items.append([p["name"], 1, p["price"]])
            _log(oid, admin_id, f"состав: добавлено «{p['name']}»")
            _save_items(oid, items)
        await _show_items(cb, oid)

    elif action == "rc":
        if not await send_receipts(cb.bot, msg(cb).chat.id, oid):
            await msg(cb).answer(f"По заказу №{oid} чеков нет (или удалены по сроку хранения).")

    elif action == "del":
        await render(
            cb,
            f"Удалить заказ №{oid} ({row['uid']}) безвозвратно вместе с чеками и журналом?",
            ui.confirm_delete_kb(f"ao:{oid}:delyes", f"ao:{oid}"),
        )
    elif action == "delyes":
        for path in db.delete_order(oid):
            try:
                os.remove(path)
            except OSError:
                pass
        log.info("Админ %s удалил заказ №%s (%s)", admin_id, oid, row["uid"])
        await render(cb, f"🗑 Заказ №{oid} удалён.", ui.admin_menu_kb())


def _save_items(oid: int, items: list) -> None:
    total = pricing.calc(items).total
    db.update_order(oid, items_json=json.dumps(items, ensure_ascii=False), total=total)


async def _show_items(cb: CallbackQuery, oid: int) -> None:
    row = db.get_order(oid)
    items = utils.order_items(row)
    await render(
        cb,
        f"🧾 Состав заказа №{oid}\n\n{utils.items_lines(items, row['total'])}\nИтого: {utils.money(row['total'])}\n\n"
        "Сумма пересчитывается автоматически. Клиенту уведомление не отправляется.",
        ui.admin_items_kb(oid, items),
    )


@router.message(AdminFSM.edit, ui.TEXT_INPUT)
async def edit_value(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    oid, field = data.get("oid"), data.get("field")
    row = db.get_order(oid) if oid else None
    if not row or field not in FIELDS:
        await state.clear()
        await message.answer("Заказ не найден.")
        return
    label, col = FIELDS[field]
    try:
        if field == "name":
            new = utils.parse_name(message.text)
        elif field == "phone":
            new = utils.parse_phone(message.text)
        elif field == "dt":
            new = utils.parse_pickup_any(message.text)
        else:
            new = None if message.text.strip() == "-" else utils.parse_comment(message.text)
    except utils.InputError as e:
        await message.answer("⚠️ " + str(e))
        return
    old = row[col]
    show = (lambda v: utils.fmt_pickup(v) if field == "dt" and v else (v or "—"))
    db.update_order(oid, **{col: new})
    _log(oid, message.from_user.id, f"{label}: «{show(old)}» → «{show(new)}»")
    await state.clear()
    await message.answer(f"✅ {label} изменено.")
    await show_order(message, oid)
