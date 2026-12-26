"""Работа с базой SQLite: пользователи и заказы."""
import json
import os
import secrets
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id   INTEGER PRIMARY KEY,
    full_name TEXT,
    phone     TEXT
);
CREATE TABLE IF NOT EXISTS orders (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    user_id    INTEGER NOT NULL,
    username   TEXT,
    items_json TEXT NOT NULL,
    total      INTEGER NOT NULL,
    pickup     TEXT NOT NULL,          -- 'YYYY-MM-DD HH:MM'
    full_name  TEXT NOT NULL,
    phone      TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'new',
    uid        TEXT,                   -- короткий уникальный код заказа для поиска
    comment    TEXT                    -- комментарий клиента к заказу
);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);

CREATE TABLE IF NOT EXISTS products (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    name   TEXT NOT NULL,              -- полное название (в заказе и прайсе)
    btn    TEXT NOT NULL,              -- короткое название для кнопки
    price  INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1, -- 0: скрыт от клиентов
    sort   INTEGER NOT NULL DEFAULT 0,
    promo_group TEXT,                  -- группа для акций-комплектов (например «Новый год»)
    descr  TEXT,                       -- короткое описание вкуса для клиента
    category_id INTEGER                -- раздел витрины (categories.id), NULL: без раздела
);
CREATE TABLE IF NOT EXISTS categories (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    sort INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS promos (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT NOT NULL,
    text       TEXT NOT NULL,
    ends_on    TEXT,                   -- 'YYYY-MM-DD' или NULL (без срока)
    active     INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'text', -- 'text' (только текст), 'pack' (N любых из группы), 'set' (по одному каждого)
    grp        TEXT,                   -- группа товаров, на которую действует комплект
    qty        INTEGER,                -- для 'pack': сколько штук в комплекте
    price      INTEGER                 -- цена комплекта
);
CREATE TABLE IF NOT EXISTS receipts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    file_id    TEXT NOT NULL,
    file_path  TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_receipts_order ON receipts(order_id);
CREATE TABLE IF NOT EXISTS order_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id   INTEGER NOT NULL,
    who        INTEGER,                -- Telegram ID того, кто изменил (NULL для системы)
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_order_log_order ON order_log(order_id);
CREATE TABLE IF NOT EXISTS price_images (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id TEXT NOT NULL
);
"""

ACTIVE_STATUSES = ("new", "confirmed")


# Одно постоянное соединение на весь процесс: не тратим CPU на открытие файла при каждом запросе.
# Замок нужен, потому что очистка чеков работает в отдельном потоке.
_lock = threading.RLock()
_state: dict = {"path": None, "con": None}
_products_cache: list | None = None


def _connect():
    global _products_cache
    if _state["con"] is None or _state["path"] != config.DB_PATH:
        if _state["con"] is not None:
            _state["con"].close()
        Path(config.DB_PATH).parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(config.DB_PATH, check_same_thread=False)
        con.row_factory = sqlite3.Row
        # WAL и таймаут: запись не блокирует чтение, при занятой базе ждём, а не падаем.
        # Если файловая система не поддерживает WAL, SQLite сам останется в обычном режиме.
        con.execute("PRAGMA busy_timeout = 5000")
        con.execute("PRAGMA journal_mode = WAL")
        con.execute("PRAGMA synchronous = NORMAL")
        _state.update(path=config.DB_PATH, con=con)
        _products_cache = None
    return _state["con"]


@contextmanager
def _conn():
    with _lock:
        con = _connect()
        try:
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise


def _invalidate_products() -> None:
    global _products_cache
    _products_cache = None


def init() -> None:
    Path(config.DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    with _conn() as c:
        c.executescript(SCHEMA)
        if c.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0:
            import catalog  # начальный набор товаров из прайса, дальше всё правится в боте

            for i, it in enumerate(catalog.ITEMS):
                c.execute(
                    "INSERT INTO products (name, btn, price, sort) VALUES (?, ?, ?, ?)",
                    (it["name"], it["btn"], it["price"], i),
                )
        # миграция: колонки uid и comment для баз прошлых версий, UID для старых заказов
        cols = {r["name"] for r in c.execute("PRAGMA table_info(orders)")}
        if "uid" not in cols:
            c.execute("ALTER TABLE orders ADD COLUMN uid TEXT")
        if "comment" not in cols:
            c.execute("ALTER TABLE orders ADD COLUMN comment TEXT")
        for r in c.execute("SELECT id FROM orders WHERE uid IS NULL OR uid = ''").fetchall():
            c.execute("UPDATE orders SET uid = ? WHERE id = ?", (_new_uid(c), r["id"]))
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_uid ON orders(uid)")
        # миграция: группы и описания товаров, акции-комплекты (базы прошлых версий)
        pcols = {r["name"] for r in c.execute("PRAGMA table_info(products)")}
        for col in ("promo_group", "descr"):
            if col not in pcols:
                c.execute(f"ALTER TABLE products ADD COLUMN {col} TEXT")
        acols = {r["name"] for r in c.execute("PRAGMA table_info(promos)")}
        if "kind" not in acols:
            c.execute("ALTER TABLE promos ADD COLUMN kind TEXT NOT NULL DEFAULT 'text'")
        if "grp" not in acols:
            c.execute("ALTER TABLE promos ADD COLUMN grp TEXT")
        if "qty" not in acols:
            c.execute("ALTER TABLE promos ADD COLUMN qty INTEGER")
        if "price" not in acols:
            c.execute("ALTER TABLE promos ADD COLUMN price INTEGER")
        if "category_id" not in pcols:
            c.execute("ALTER TABLE products ADD COLUMN category_id INTEGER")
        _seed_collections(c)
        _seed_categories(c)
        _invalidate_products()
        # перенос картинки из прошлой версии (там была одна заменяемая картинка прайса)
        old = c.execute("SELECT value FROM settings WHERE key = 'price_photo'").fetchone()
        if old and old["value"]:
            c.execute("INSERT INTO price_images (file_id) VALUES (?)", (old["value"],))
            c.execute("UPDATE settings SET value = '' WHERE key = 'price_photo'")
            c.execute(
                "INSERT INTO settings (key, value) VALUES ('price_default_hidden', '1') "
                "ON CONFLICT(key) DO UPDATE SET value = '1'"
            )


# Коллекции декабря 2026 (новогодняя и пирожные). Добавляются один раз при первом запуске новой версии,
# дальше всё правится в боте. Если товар с таким названием уже есть, ему только проставляются группа и описание.
_SEED_FLAG = "seed_collections_2026_12"
# Варианты названий, под которыми товар мог быть добавлен вручную (без «ё», с «Корпусная»): такой товар
# не дублируется, ему только проставляется группа.
_SEED_ALIASES = {
    "Шишка": {"шишка", "корпусная шишка"},
    "Ёлочка": {"елочка", "корпусная елочка"},
    "Мандаринка": {"мандаринка", "мандарин", "корпусная мандаринка", "корпусный мандарин"},
    "Ёлочная игрушка": {"елочная игрушка", "корпусная елочная игрушка"},
}
_SEED_PRODUCTS = [
    # (название, текст кнопки, цена, группа, описание)
    ("Шишка", "🤎 Шишка", 400, "Новый год", None),
    ("Ёлочка", "💚 Ёлочка", 400, "Новый год", None),
    ("Мандаринка", "🧡 Мандаринка", 400, "Новый год", None),
    ("Ёлочная игрушка", "❤️ Ёлочная игрушка", 400, "Новый год", None),
    ("Брызги шампанского", "Брызги шампанского", 350, "Пирожные",
     "Нежный бисквит, воздушный крем и яркая малина"),
    ("Вишня - шоколад", "🍒 Вишня - шоколад", 350, "Пирожные",
     "Насыщенный шоколадный вкус с приятной вишнёвой кислинкой"),
    ("Тирамису", "☕️ Тирамису", 350, "Пирожные",
     "Любимая классика с ароматом кофе и нежным сливочным кремом"),
    ("100% смородина", "🫐 100% смородина", 350, "Пирожные",
     "Воздушное суфле, влажный бисквит и насыщенный ягодный вкус"),
    ("Птичье молоко", "🤍 Птичье молоко", 350, "Пирожные",
     "Невероятно нежное суфле под тонким слоем шоколада"),
]
_SEED_PROMOS = [
    # (заголовок, текст, тип, группа, штук, цена)
    ("Новогодний бокс",
     "Любые 4 десерта из новогодней коллекции за 1 500 ₽ вместо 1 600 ₽. Скидка считается в корзине автоматически.",
     "pack", "Новый год", 4, 1500),
    ("Набор из 4 пирожных",
     "Любые 4 пирожных на ваш выбор (можно одного вкуса) за 1 300 ₽ вместо 1 400 ₽. Скидка считается автоматически.",
     "pack", "Пирожные", 4, 1300),
    ("Дегустационный набор",
     "Все 5 вкусов, по одному пирожному каждого, за 1 600 ₽ вместо 1 750 ₽. Скидка считается автоматически.",
     "set", "Пирожные", None, 1600),
]


def _norm(name: str) -> str:
    """Название для сравнения: регистр, «ё» как «е», лишние пробелы."""
    return " ".join((name or "").lower().replace("ё", "е").split())


def _seed_collections(c) -> None:
    if c.execute("SELECT value FROM settings WHERE key = ?", (_SEED_FLAG,)).fetchone():
        return
    existing = c.execute("SELECT id, name, promo_group, descr FROM products").fetchall()
    for name, btn, price, group, descr in _SEED_PRODUCTS:
        names = {_norm(name)} | _SEED_ALIASES.get(name, set())
        row = next((r for r in existing if _norm(r["name"]) in names), None)
        if row:
            if not row["promo_group"]:
                c.execute("UPDATE products SET promo_group = ? WHERE id = ?", (group, row["id"]))
            if descr and not row["descr"]:
                c.execute("UPDATE products SET descr = ? WHERE id = ?", (descr, row["id"]))
            continue
        nxt = c.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM products").fetchone()[0]
        c.execute(
            "INSERT INTO products (name, btn, price, sort, promo_group, descr) VALUES (?, ?, ?, ?, ?, ?)",
            (name, btn, price, nxt, group, descr),
        )
    for title, text, kind, group, qty, price in _SEED_PROMOS:
        if c.execute("SELECT 1 FROM promos WHERE title = ?", (title,)).fetchone():
            continue
        c.execute(
            "INSERT INTO promos (title, text, ends_on, created_at, kind, grp, qty, price) "
            "VALUES (?, ?, NULL, ?, ?, ?, ?, ?)",
            (title, text, now_local().strftime("%Y-%m-%d %H:%M:%S"), kind, group, qty, price),
        )
    c.execute("INSERT INTO settings (key, value) VALUES (?, '1')", (_SEED_FLAG,))


# Разделы витрины. Создаются один раз; товары раскладываются по явным совпадениям названий,
# остальные остаются «без раздела» и раскладываются в боте (🛠 Товары и цены → 🧺 Разложить).
_SEED_CATEGORIES_FLAG = "seed_categories_2026_12"
_SEED_CATEGORIES = ["Корпусные десерты", "Печёное", "Торты", "Нарезные пирожные", "Пончики", "Наборы"]
_CAT_EXACT = {
    "Корпусные десерты": {"малина", "манго", "кофе", "поп корн", "попкорн", "фисташка", "банан", "банан малый",
                          "шишка", "елочка", "мандаринка", "мандарин", "елочная игрушка"},
    "Нарезные пирожные": {"брызги шампанского", "вишня - шоколад", "тирамису", "100% смородина", "птичье молоко"},
    "Печёное": {"армянская кята", "ореховый рулет", "банан большой"},
}


def guess_category(name: str) -> str | None:
    n = _norm(name)
    for cat, names in _CAT_EXACT.items():
        if n in names:
            return cat
    if "набор" in n or "бокс" in n:
        return "Наборы"
    if "пончик" in n:
        return "Пончики"
    words = set(re.findall(r"[а-яa-z0-9]+", n))
    if "банан" in words and "печенье" not in words:
        if words & {"большой", "большая", "больш"}:
            return "Печёное"
        if words & {"малый", "малая", "маленький", "мини"}:
            return "Корпусные десерты"
    if "печенье" in words:
        return "Печёное"
    if "корпусная" in words or "корпусный" in words:
        return "Корпусные десерты"
    if words & {"кусочек", "кусок", "кусочки"}:
        return "Нарезные пирожные"
    if "торт" in n:
        return "Торты"
    return None


def _seed_categories(c) -> None:
    if c.execute("SELECT value FROM settings WHERE key = ?", (_SEED_CATEGORIES_FLAG,)).fetchone():
        return
    ids = {}
    for i, name in enumerate(_SEED_CATEGORIES, 1):
        row = c.execute("SELECT id FROM categories WHERE name = ?", (name,)).fetchone()
        if row:
            ids[name] = row["id"]
        else:
            ids[name] = c.execute("INSERT INTO categories (name, sort) VALUES (?, ?)", (name, i)).lastrowid
    for p in c.execute("SELECT id, name FROM products WHERE category_id IS NULL").fetchall():
        cat = guess_category(p["name"])
        if cat:
            c.execute("UPDATE products SET category_id = ? WHERE id = ?", (ids[cat], p["id"]))
    c.execute("INSERT INTO settings (key, value) VALUES (?, '1')", (_SEED_CATEGORIES_FLAG,))


UID_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # без похожих символов: 0/O, 1/I/L
UID_LEN = 8


def _new_uid(c) -> str:
    while True:
        uid = "".join(secrets.choice(UID_ALPHABET) for _ in range(UID_LEN))
        if not c.execute("SELECT 1 FROM orders WHERE uid = ?", (uid,)).fetchone():
            return uid


def now_local() -> datetime:
    return datetime.now(ZoneInfo(config.TZ))


def get_user(user_id: int):
    with _conn() as c:
        return c.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()


def set_user_name(user_id: int, full_name: str) -> None:
    """Меняет ФИО в профиле. Это одна запись на Telegram ID: дублей клиента не возникает."""
    with _conn() as c:
        c.execute(
            "INSERT INTO users (user_id, full_name) VALUES (?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET full_name = excluded.full_name",
            (user_id, full_name),
        )


def set_user_phone(user_id: int, phone: str) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO users (user_id, phone) VALUES (?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET phone = excluded.phone",
            (user_id, phone),
        )


def save_user(user_id: int, full_name: str, phone: str) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO users (user_id, full_name, phone) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET full_name = excluded.full_name, phone = excluded.phone",
            (user_id, full_name, phone),
        )


def create_order(user_id, username, items, total, pickup, full_name, phone, comment: str = "") -> int:
    """items: список [название, количество, цена за штуку].
    ФИО и телефон записываются в заказ как есть на момент оформления и потом не меняются сами."""
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO orders (created_at, user_id, username, items_json, total, pickup, full_name, phone, "
            "uid, comment) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                now_local().strftime("%Y-%m-%d %H:%M:%S"),
                user_id,
                username,
                json.dumps(items, ensure_ascii=False),
                total,
                pickup,
                full_name,
                phone,
                _new_uid(c),
                comment or None,
            ),
        )
        c.execute(
            "INSERT INTO order_log (order_id, who, text, created_at) VALUES (?, ?, ?, ?)",
            (cur.lastrowid, user_id, "заказ создан клиентом", now_local().strftime("%Y-%m-%d %H:%M:%S")),
        )
        return cur.lastrowid


def get_order(order_id: int):
    with _conn() as c:
        return c.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()


def list_orders(active_only=False, user_id=None, limit=None, newest_first=False):
    sql = "SELECT * FROM orders WHERE 1=1"
    params: list = []
    if active_only:
        sql += " AND status IN (%s)" % ",".join("?" * len(ACTIVE_STATUSES))
        params += list(ACTIVE_STATUSES)
    if user_id is not None:
        sql += " AND user_id = ?"
        params.append(user_id)
    sql += " ORDER BY id " + ("DESC" if newest_first else "ASC")
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    with _conn() as c:
        return c.execute(sql, params).fetchall()


def set_status(order_id: int, status: str) -> None:
    with _conn() as c:
        c.execute("UPDATE orders SET status = ? WHERE id = ?", (status, order_id))


ORDER_EDITABLE = {"full_name", "phone", "pickup", "comment", "status", "items_json", "total"}


def update_order(order_id: int, **fields) -> None:
    """Правка полей заказа (для администратора). Разрешены только поля из ORDER_EDITABLE."""
    bad = set(fields) - ORDER_EDITABLE
    if bad or not fields:
        raise ValueError(f"Нельзя менять поля: {bad or 'нет полей'}")
    sets = ", ".join(f"{k} = ?" for k in fields)
    with _conn() as c:
        c.execute(f"UPDATE orders SET {sets} WHERE id = ?", (*fields.values(), order_id))


def get_order_by_uid(uid: str):
    with _conn() as c:
        return c.execute("SELECT * FROM orders WHERE uid = ?", (uid.strip().upper(),)).fetchone()


def find_orders(query: str, limit: int = 10):
    """Поиск заказов: UID, номер заказа, Telegram ID, телефон (цифры), ФИО, @username, комментарий."""
    q = (query or "").strip()
    if not q:
        return []
    qd = "".join(ch for ch in q if ch.isdigit())
    ql = q.casefold().lstrip("@")
    out = []
    for r in list_orders(newest_first=True):
        phone_digits = "".join(ch for ch in r["phone"] if ch.isdigit())
        hit = (
            (r["uid"] or "").upper() == q.upper()
            or q == str(r["id"])
            or q == str(r["user_id"])
            or (len(qd) >= 4 and qd in phone_digits)
            or ql in r["full_name"].casefold()
            or (r["username"] and ql in r["username"].casefold())
            or (r["comment"] and ql in r["comment"].casefold())
        )
        if hit:
            out.append(r)
            if len(out) >= limit:
                break
    return out


def delete_order(order_id: int) -> list[str]:
    """Удаляет заказ, его чеки и журнал. Возвращает пути файлов чеков, которые нужно стереть с диска."""
    with _conn() as c:
        paths = [r["file_path"] for r in c.execute(
            "SELECT file_path FROM receipts WHERE order_id = ? AND file_path IS NOT NULL", (order_id,)
        )]
        c.execute("DELETE FROM receipts WHERE order_id = ?", (order_id,))
        c.execute("DELETE FROM order_log WHERE order_id = ?", (order_id,))
        c.execute("DELETE FROM orders WHERE id = ?", (order_id,))
        return paths


def erase_user(user_id: int):
    """«Удалить мои данные». Возвращает None, если у клиента есть активные заказы (их ещё выполняют),
    иначе пути файлов чеков для удаления с диска.

    Профиль и чеки удаляются, а в старых заказах имя, телефон, @username и комментарий обезличиваются:
    сами заказы (состав, суммы, даты) остаются в учёте без привязки к человеку."""
    if count_active_orders(user_id):
        return None
    with _conn() as c:
        ids = [r["id"] for r in c.execute("SELECT id FROM orders WHERE user_id = ?", (user_id,))]
        paths = [r["file_path"] for r in c.execute(
            "SELECT file_path FROM receipts WHERE user_id = ? AND file_path IS NOT NULL", (user_id,)
        )]
        c.execute("DELETE FROM receipts WHERE user_id = ?", (user_id,))
        for oid in ids:
            c.execute("DELETE FROM order_log WHERE order_id = ?", (oid,))
            c.execute(
                "UPDATE orders SET full_name = 'Данные удалены', phone = '', username = NULL, comment = NULL, "
                "user_id = 0 WHERE id = ?", (oid,)
            )
            c.execute(
                "INSERT INTO order_log (order_id, who, text, created_at) VALUES (?, NULL, ?, ?)",
                (oid, "данные клиента удалены по его просьбе", now_local().strftime("%Y-%m-%d %H:%M:%S")),
            )
        c.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
    return paths


def log_order_event(order_id: int, who: int | None, text: str) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO order_log (order_id, who, text, created_at) VALUES (?, ?, ?, ?)",
            (order_id, who, text, now_local().strftime("%Y-%m-%d %H:%M:%S")),
        )


def list_order_log(order_id: int, limit: int = 5):
    with _conn() as c:
        return c.execute(
            "SELECT * FROM order_log WHERE order_id = ? ORDER BY id DESC LIMIT ?", (order_id, limit)
        ).fetchall()


def stats() -> dict:
    with _conn() as c:
        by_status = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM orders GROUP BY status")}
        return {
            "orders": sum(by_status.values()),
            "by_status": by_status,
            "users": c.execute("SELECT COUNT(*) FROM users").fetchone()[0],
            "receipts": c.execute("SELECT COUNT(*) FROM receipts").fetchone()[0],
            "revenue_done": c.execute("SELECT COALESCE(SUM(total), 0) FROM orders WHERE status = 'done'").fetchone()[0],
        }


# ---------- пользователи ----------

def touch_user(user_id: int) -> None:
    """Запоминает, что пользователь запускал бота (нужно для рассылки акций)."""
    with _conn() as c:
        c.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))


def list_user_ids() -> list[int]:
    with _conn() as c:
        return [r["user_id"] for r in c.execute("SELECT user_id FROM users")]


# ---------- товары ----------

def list_products(active_only: bool = True):
    """Товары читаются из памяти: корзина и меню обращаются к ним постоянно. Кэш сбрасывается при любой правке."""
    global _products_cache
    with _lock:
        if _products_cache is None:
            with _conn() as c:
                _products_cache = c.execute("SELECT * FROM products ORDER BY sort, id").fetchall()
        rows = _products_cache
    return [p for p in rows if p["active"]] if active_only else list(rows)


def get_product(product_id: int):
    for p in list_products(active_only=False):
        if p["id"] == product_id:
            return p
    return None


def add_product(name: str, price: int) -> int:
    with _conn() as c:
        nxt = c.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM products").fetchone()[0]
        cur = c.execute(
            "INSERT INTO products (name, btn, price, sort) VALUES (?, ?, ?, ?)", (name, name[:30], price, nxt)
        )
        _invalidate_products()
        return cur.lastrowid


def set_product_price(product_id: int, price: int) -> None:
    with _conn() as c:
        c.execute("UPDATE products SET price = ? WHERE id = ?", (price, product_id))
        _invalidate_products()


def set_product_name(product_id: int, name: str) -> None:
    with _conn() as c:
        c.execute("UPDATE products SET name = ?, btn = ? WHERE id = ?", (name, name[:30], product_id))
        _invalidate_products()


def set_product_active(product_id: int, active: bool) -> None:
    with _conn() as c:
        c.execute("UPDATE products SET active = ? WHERE id = ?", (1 if active else 0, product_id))
        _invalidate_products()


# ---------- разделы витрины ----------

def list_categories():
    with _conn() as c:
        return c.execute("SELECT * FROM categories ORDER BY sort, id").fetchall()


def get_category(category_id: int):
    with _conn() as c:
        return c.execute("SELECT * FROM categories WHERE id = ?", (category_id,)).fetchone()


def add_category(name: str) -> int:
    with _conn() as c:
        nxt = c.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM categories").fetchone()[0]
        return c.execute("INSERT INTO categories (name, sort) VALUES (?, ?)", (name, nxt)).lastrowid


def rename_category(category_id: int, name: str) -> None:
    with _conn() as c:
        c.execute("UPDATE categories SET name = ? WHERE id = ?", (name, category_id))


def move_category(category_id: int, delta: int) -> None:
    """delta -1: выше, +1: ниже. Порядок хранится как 1..N, поэтому сначала нумеруем заново."""
    with _conn() as c:
        ids = [r["id"] for r in c.execute("SELECT id FROM categories ORDER BY sort, id")]
        if category_id not in ids:
            return
        i = ids.index(category_id)
        j = i + delta
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
        for n, cid in enumerate(ids, 1):
            c.execute("UPDATE categories SET sort = ? WHERE id = ?", (n, cid))


def delete_category(category_id: int) -> None:
    """Товары раздела остаются, просто без раздела."""
    with _conn() as c:
        c.execute("UPDATE products SET category_id = NULL WHERE category_id = ?", (category_id,))
        c.execute("DELETE FROM categories WHERE id = ?", (category_id,))
        _invalidate_products()


def set_product_category(product_id: int, category_id: int | None) -> None:
    with _conn() as c:
        c.execute("UPDATE products SET category_id = ? WHERE id = ?", (category_id or None, product_id))
        _invalidate_products()


def uncategorized_products(active_only: bool = False):
    valid = {c["id"] for c in list_categories()}
    return [p for p in list_products(active_only) if p["category_id"] not in valid]


def client_sections() -> list[tuple[int, str]]:
    """Разделы для клиента: только непустые (есть показываемые товары), по порядку.
    Товары без раздела собираются в «Другое» (id 0), но только если разделы вообще используются."""
    cats = list_categories()
    valid = {c["id"] for c in cats}
    active = list_products(True)
    out = [(c["id"], c["name"]) for c in cats if any(p["category_id"] == c["id"] for p in active)]
    if out and any(p["category_id"] not in valid for p in active):
        out.append((0, "Другое"))
    return out


def products_in_section(section_id: int):
    valid = {c["id"] for c in list_categories()}
    if section_id == 0:
        return [p for p in list_products(True) if p["category_id"] not in valid]
    return [p for p in list_products(True) if p["category_id"] == section_id]


def set_product_group(product_id: int, group: str | None) -> None:
    with _conn() as c:
        c.execute("UPDATE products SET promo_group = ? WHERE id = ?", (group or None, product_id))
        _invalidate_products()


def set_product_descr(product_id: int, descr: str | None) -> None:
    with _conn() as c:
        c.execute("UPDATE products SET descr = ? WHERE id = ?", (descr or None, product_id))
        _invalidate_products()


def list_groups() -> list[str]:
    """Названия групп товаров (для акций-комплектов), по алфавиту."""
    return sorted({p["promo_group"] for p in list_products(active_only=False) if p["promo_group"]})


def delete_product(product_id: int) -> None:
    with _conn() as c:
        c.execute("DELETE FROM products WHERE id = ?", (product_id,))
        _invalidate_products()


# ---------- настройки ----------

def get_setting(key: str) -> str | None:
    with _conn() as c:
        r = c.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return r["value"] if r and r["value"] else None


def set_setting(key: str, value: str) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


# ---------- картинки прайса ----------

def list_price_images():
    with _conn() as c:
        return c.execute("SELECT * FROM price_images ORDER BY id").fetchall()


def add_price_image(file_id: str) -> int:
    with _conn() as c:
        return c.execute("INSERT INTO price_images (file_id) VALUES (?)", (file_id,)).lastrowid


def delete_price_image(image_id: int) -> None:
    with _conn() as c:
        c.execute("DELETE FROM price_images WHERE id = ?", (image_id,))


# ---------- акции ----------

def add_promo(title: str, text: str, ends_on: str | None, kind: str = "text", grp: str | None = None,
              qty: int | None = None, price: int | None = None) -> int:
    """kind: 'text' (только объявление), 'pack' (qty любых штук группы grp за price),
    'set' (по одному каждого товара группы grp за price)."""
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO promos (title, text, ends_on, created_at, kind, grp, qty, price) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (title, text, ends_on, now_local().strftime("%Y-%m-%d %H:%M:%S"), kind, grp, qty, price),
        )
        return cur.lastrowid


def get_promo(promo_id: int):
    with _conn() as c:
        return c.execute("SELECT * FROM promos WHERE id = ?", (promo_id,)).fetchone()


def list_promos():
    """Все акции для поставщика (новые сверху)."""
    with _conn() as c:
        return c.execute("SELECT * FROM promos ORDER BY id DESC").fetchall()


def active_promos():
    """Акции, которые видят клиенты: включены и срок не истёк."""
    today = now_local().strftime("%Y-%m-%d")
    with _conn() as c:
        return c.execute(
            "SELECT * FROM promos WHERE active = 1 AND (ends_on IS NULL OR ends_on >= ?) ORDER BY id DESC",
            (today,),
        ).fetchall()


def active_bundles():
    """Действующие акции-комплекты (их считает pricing.calc)."""
    return [p for p in active_promos() if p["kind"] in ("pack", "set")]


def set_promo_active(promo_id: int, active: bool) -> None:
    with _conn() as c:
        c.execute("UPDATE promos SET active = ? WHERE id = ?", (1 if active else 0, promo_id))


def delete_promo(promo_id: int) -> None:
    with _conn() as c:
        c.execute("DELETE FROM promos WHERE id = ?", (promo_id,))


# ---------- чеки предоплаты (хранятся RECEIPT_TTL_DAYS дней) ----------

def add_receipt(order_id: int, user_id: int, file_id: str, file_path: str | None) -> int:
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO receipts (order_id, user_id, file_id, file_path, created_at) VALUES (?, ?, ?, ?, ?)",
            (order_id, user_id, file_id, file_path, now_local().strftime("%Y-%m-%d %H:%M:%S")),
        )
        return cur.lastrowid


def list_receipts(order_id: int):
    with _conn() as c:
        return c.execute("SELECT * FROM receipts WHERE order_id = ? ORDER BY id", (order_id,)).fetchall()


def receipt_count(order_id: int) -> int:
    with _conn() as c:
        return c.execute("SELECT COUNT(*) FROM receipts WHERE order_id = ?", (order_id,)).fetchone()[0]


def count_order_receipts(order_id: int) -> int:
    with _conn() as c:
        return c.execute("SELECT COUNT(*) FROM receipts WHERE order_id = ?", (order_id,)).fetchone()[0]


def count_active_orders(user_id: int) -> int:
    with _conn() as c:
        return c.execute(
            "SELECT COUNT(*) FROM orders WHERE user_id = ? AND status IN (%s)" % ",".join("?" * len(ACTIVE_STATUSES)),
            (user_id, *ACTIVE_STATUSES),
        ).fetchone()[0]


# ---------- резервные копии ----------

def _backup_to(path: str) -> None:
    """Согласованная копия работающей базы (штатный механизм SQLite, а не простое копирование файла)."""
    dst = sqlite3.connect(path)
    try:
        with _lock:
            _connect().backup(dst)
    finally:
        dst.close()


def backup_paths() -> list[str]:
    return [os.path.join(config.BACKUP_DIR, f"orders.bak{i}.db") for i in range(1, config.BACKUP_COUNT + 1)]


def backup_if_due(force: bool = False) -> str | None:
    """Делает копию, если последней нет или она старше BACKUP_EVERY_HOURS. Хранится BACKUP_COUNT копий:
    bak1 самая свежая, остальные сдвигаются и самая старая затирается."""
    import time

    paths = backup_paths()
    os.makedirs(config.BACKUP_DIR, exist_ok=True)
    if not force and os.path.exists(paths[0]):
        if time.time() - os.path.getmtime(paths[0]) < config.BACKUP_EVERY_HOURS * 3600:
            return None
    tmp = os.path.join(config.BACKUP_DIR, "orders.new.tmp")
    _backup_to(tmp)
    for i in range(len(paths) - 1, 0, -1):
        if os.path.exists(paths[i - 1]):
            os.replace(paths[i - 1], paths[i])
    os.replace(tmp, paths[0])
    return paths[0]


def export_snapshot() -> str:
    """Свежий снимок базы для выгрузки администратору (файл нужно удалить после отправки)."""
    os.makedirs(config.BACKUP_DIR, exist_ok=True)
    path = os.path.join(config.BACKUP_DIR, "orders.export.db")
    _backup_to(path)
    return path


def cleanup_receipts() -> int:
    """Удаляет чеки старше RECEIPT_TTL_DAYS: и файлы с диска, и записи в базе. Возвращает число удалённых."""
    import os
    from datetime import timedelta

    cutoff = (now_local() - timedelta(days=config.RECEIPT_TTL_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        old = c.execute("SELECT id, file_path FROM receipts WHERE created_at < ?", (cutoff,)).fetchall()
        for r in old:
            if r["file_path"]:
                try:
                    os.remove(r["file_path"])
                except FileNotFoundError:
                    pass
                except OSError:
                    continue  # не смогли удалить файл: попробуем в следующий раз, запись оставляем
            c.execute("DELETE FROM receipts WHERE id = ?", (r["id"],))
        return len(old)
