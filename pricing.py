"""Автоматические скидки: акции-комплекты (kind 'pack' и 'set').

pack: любые N штук товаров одной группы за фиксированную цену (можно одинаковые).
set:  по одному каждого активного товара группы за фиксированную цену.

Для каждой группы подбирается самая выгодная для клиента комбинация комплектов,
остальные штуки считаются по обычной цене. Группа товара задаётся в карточке товара.
"""
from dataclasses import dataclass, field

import db
import utils


@dataclass
class Applied:
    title: str
    times: int
    saving: int


@dataclass
class Result:
    plain: int  # сумма без акций
    total: int  # к оплате
    applied: list[Applied] = field(default_factory=list)

    @property
    def discount(self) -> int:
        return self.plain - self.total


def _best(lines: dict, packs: list, set_rule, set_names: list):
    """lines: {название: (кол-во, цена)} одной группы.
    Возвращает (стоимость, [Applied]) для самой выгодной комбинации."""
    can_set = bool(set_rule) and len(set_names) >= 2 and all(n in lines for n in set_names)
    kmax = min(lines[n][0] for n in set_names) if can_set else 0
    set_sum = sum(lines[n][1] for n in set_names) if can_set else 0
    best = None
    for k in range(kmax + 1):
        prices = []
        for name, (qty, price) in lines.items():
            prices += [price] * (qty - (k if can_set and name in set_names else 0))
        prices.sort(reverse=True)
        m = len(prices)
        f = [0] * (m + 1)
        choice = [None] * (m + 1)
        for i in range(1, m + 1):
            f[i] = f[i - 1] + prices[i - 1]
            for n, pack_price, title in packs:
                if i >= n and f[i - n] + pack_price < f[i]:
                    f[i] = f[i - n] + pack_price
                    choice[i] = (n, pack_price, title)
        cost = f[m] + (k * set_rule[0] if can_set else 0)
        if best is None or cost < best[0]:
            applied = []
            if k:
                applied.append(Applied(set_rule[1], k, k * (set_sum - set_rule[0])))
            used: dict[str, Applied] = {}
            i = m
            while i > 0:
                ch = choice[i]
                if ch is None:
                    i -= 1
                    continue
                n, pack_price, title = ch
                a = used.setdefault(title, Applied(title, 0, 0))
                a.times += 1
                a.saving += sum(prices[i - n:i]) - pack_price
                i -= n
            best = (cost, applied + list(used.values()))
    return best


def calc(items) -> Result:
    """items: список [название, кол-во, цена за штуку]. Цена берётся из самой позиции,
    поэтому старые заказы считаются так же, как при оформлении."""
    plain = sum(int(q) * int(p) for _, q, p in items)
    bundles = db.active_bundles()
    if not bundles or not items:
        return Result(plain, plain)

    group_of = {}
    active_names: dict[str, list[str]] = {}
    for p in db.list_products(active_only=False):
        if p["promo_group"]:
            group_of[p["name"]] = p["promo_group"]
            if p["active"]:
                active_names.setdefault(p["promo_group"], []).append(p["name"])

    by_group: dict[str, dict] = {}
    for name, qty, price in items:
        g = group_of.get(name)
        if g and int(qty) > 0:
            old_qty = by_group.setdefault(g, {}).get(name, (0, 0))[0]
            by_group[g][name] = (old_qty + int(qty), int(price))

    total = plain
    applied: list[Applied] = []
    for g, lines in by_group.items():
        rules = [b for b in bundles if b["grp"] == g and b["price"]]
        packs = [(b["qty"], b["price"], b["title"]) for b in rules if b["kind"] == "pack" and (b["qty"] or 0) >= 2]
        sets = [(b["price"], b["title"]) for b in rules if b["kind"] == "set"]
        if not packs and not sets:
            continue
        group_plain = sum(q * p for q, p in lines.values())
        cost, group_applied = _best(lines, packs, min(sets) if sets else None, active_names.get(g, []))
        total -= group_plain - cost
        applied += group_applied
    return Result(plain, total, applied)


def lines(result: Result) -> list[str]:
    """Строки для корзины и сводки: какие комплекты сработали и сколько сэкономлено."""
    out = []
    for a in result.applied:
        times = f" × {a.times}" if a.times > 1 else ""
        out.append(f"🎁 {a.title}{times}: −{utils.money(a.saving)}")
    return out
