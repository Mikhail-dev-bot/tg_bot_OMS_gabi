"""Поставщик: управление акциями. Клиенты видят кнопку и блок «Акции» только пока есть действующие акции."""
import asyncio
import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

import db
import ui
import utils
from filters import IsSupplier
from tgutil import render, safe_answer

log = logging.getLogger(__name__)

router = Router()
router.message.filter(IsSupplier())
router.callback_query.filter(IsSupplier())


class PromoFSM(StatesGroup):
    title = State()
    text = State()
    ends = State()


def _status(p) -> str:
    if not p["active"]:
        return "⚪️ выключена"
    if p["ends_on"] and p["ends_on"] < db.now_local().strftime("%Y-%m-%d"):
        return "⌛ срок истёк (клиенты не видят)"
    return "🟢 действует, клиенты видят"


def _card_text(p) -> str:
    return f"{utils.promo_text(p)}\n\nСтатус: {_status(p)}"


async def show_list(target: Message | CallbackQuery) -> None:
    promos = db.list_promos()
    text = "🎁 Управление акциями\nКлиенты видят акции, только пока хотя бы одна действует. Если акций нет, раздел скрыт."
    if not promos:
        text += "\n\nАкций пока нет."
    await render(target, text, ui.promos_kb(promos))


async def show_card(target: Message | CallbackQuery, pid: int) -> None:
    p = db.get_promo(pid)
    if not p:
        await show_list(target)
        return
    await render(target, _card_text(p), ui.promo_card_kb(p))


@router.message(F.text == ui.BTN_PROMO_MANAGE)
async def open_promos(message: Message, state: FSMContext) -> None:
    await state.clear()
    await show_list(message)


async def _create(message_or_cb: Message | CallbackQuery, state: FSMContext, ends_on: str | None) -> None:
    data = await state.get_data()
    pid = db.add_promo(data["title"], data["text"], ends_on)
    await state.clear()
    target = message_or_cb.message if isinstance(message_or_cb, CallbackQuery) else message_or_cb
    # обновляем меню поставщику: там появилась кнопка «Акции»
    await target.answer("✅ Акция создана и уже видна клиентам.", reply_markup=ui.main_menu(message_or_cb.from_user.id))
    await show_card(target, pid)


@router.callback_query(F.data.startswith("ap:"))
async def promos_cb(cb: CallbackQuery, state: FSMContext) -> None:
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
        await state.set_state(PromoFSM.title)
        await render(cb, "➕ Новая акция\n\nКороткий заголовок (например: «-10% на наборы»):", ui.cancel_kb("ap:list"))
    elif action == "noend":
        if await state.get_state() == PromoFSM.ends.state:
            await _create(cb, state, None)
    elif action == "tog":
        pid = int(parts[2])
        p = db.get_promo(pid)
        if p:
            db.set_promo_active(pid, not p["active"])
        await show_card(cb, pid)
    elif action == "del":
        pid = int(parts[2])
        p = db.get_promo(pid)
        if not p:
            await show_list(cb)
            return
        await render(cb, f"Удалить акцию «{p['title']}»?", ui.confirm_delete_kb(f"ap:delyes:{pid}", f"ap:{pid}"))
    elif action == "delyes":
        db.delete_promo(int(parts[2]))
        await cb.message.answer("Акция удалена.", reply_markup=ui.main_menu(cb.from_user.id))
        await show_list(cb)
    elif action == "send":
        pid = int(parts[2])
        n = len(db.list_user_ids())
        await render(
            cb,
            f"Разослать акцию всем, кто запускал бота ({n} чел.)?\n\n" + (utils.promo_text(db.get_promo(pid)) if db.get_promo(pid) else ""),
            ui.promo_send_kb(pid, n),
        )
    elif action == "sendyes":
        await _broadcast(cb, int(parts[2]))


async def _broadcast(cb: CallbackQuery, pid: int) -> None:
    p = db.get_promo(pid)
    if not p:
        await show_list(cb)
        return
    await render(cb, "Отправляю…")
    text = utils.promo_text(p)
    ok = fail = 0
    for uid in db.list_user_ids():
        try:
            # вместе с сообщением обновляем клиенту меню, чтобы появилась кнопка «Акции»
            await cb.bot.send_message(uid, text, reply_markup=ui.main_menu(uid))
            ok += 1
        except TelegramAPIError as e:
            fail += 1
            log.info("Рассылка: не доставлено %s: %s", uid, e)
        await asyncio.sleep(0.05)  # не превышаем лимиты Telegram
    await render(cb, f"📣 Рассылка завершена: доставлено {ok}, не доставлено {fail}.", ui.cancel_kb(f"ap:{pid}"))


@router.message(PromoFSM.title, ui.TEXT_INPUT)
async def promo_title(message: Message, state: FSMContext) -> None:
    title = " ".join(message.text.split())
    if not (1 <= len(title) <= 80):
        await message.answer("⚠️ Заголовок: от 1 до 80 символов.")
        return
    await state.update_data(title=title)
    await state.set_state(PromoFSM.text)
    await message.answer("Описание акции (что и на каких условиях):", reply_markup=ui.cancel_kb("ap:list"))


@router.message(PromoFSM.text, ui.TEXT_INPUT)
async def promo_text(message: Message, state: FSMContext) -> None:
    text = message.text.strip()
    if not (1 <= len(text) <= 1000):
        await message.answer("⚠️ Описание: от 1 до 1000 символов.")
        return
    await state.update_data(text=text)
    await state.set_state(PromoFSM.ends)
    await message.answer(
        "До какого числа действует? Напишите дату (ДД.ММ) или нажмите «Без срока».",
        reply_markup=ui.promo_noend_kb(),
    )


@router.message(PromoFSM.ends, ui.TEXT_INPUT)
async def promo_end(message: Message, state: FSMContext) -> None:
    try:
        d = utils.parse_any_date(message.text)
    except utils.InputError as e:
        await message.answer("⚠️ " + str(e))
        return
    await _create(message, state, d.isoformat())
