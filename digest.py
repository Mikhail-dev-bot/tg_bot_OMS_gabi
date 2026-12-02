"""Утренняя сводка поставщику: заказы на сегодня и ближайшие дни, что и сколько готовить."""
from datetime import timedelta

import config
import db
import utils

WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
LIMIT = 3500  # запас до лимита Telegram в 4096 символов


def build(today=None) -> list[str]:
    """Тексты сводки (одно или несколько сообщений). Пустой список, если заказов в окне нет."""
    today = today or db.now_local().date()
    days = [today + timedelta(days=i) for i in range(config.DIGEST_DAYS + 1)]
    by_day: dict = {d: [] for d in days}
    for row in db.list_orders(active_only=True):
        d = utils.pickup_dt(row["pickup"]).date()
        if d in by_day:
            by_day[d].append(row)
    blocks = []
    for d in days:
        rows = sorted(by_day[d], key=lambda r: r["pickup"])
        if not rows:
            continue
        label = "сегодня" if d == today else ("завтра" if d == today + timedelta(days=1) else WEEKDAYS[d.weekday()])
        totals: dict[str, int] = {}
        for r in rows:
            for name, qty, _price in utils.order_items(r):
                totals[name] = totals.get(name, 0) + qty
        lines = [f"📅 {d.strftime('%d.%m')} ({label}): заказов {len(rows)}",
                 "Нужно: " + ", ".join(f"{n} × {q}" for n, q in totals.items())]
        for r in rows:
            lines.append(f"• {r['pickup'][11:]} №{r['id']} {r['full_name']} · {utils.STATUS_PLAIN[r['status']]}")
        blocks.append("\n".join(lines))
    if not blocks:
        return []
    head = f"🔔 Заказы на ближайшие дни (сегодня и {config.DIGEST_DAYS} дн. вперёд)"
    out, cur = [], head
    for b in blocks:
        if len(cur) + len(b) + 2 > LIMIT:
            out.append(cur)
            cur = b[:LIMIT]
        else:
            cur += "\n\n" + b
    out.append(cur)
    return out
