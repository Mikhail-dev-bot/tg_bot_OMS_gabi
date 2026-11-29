"""Работа с базой SQLite: пользователи и заказы."""
import json
import sqlite3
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
    status     TEXT NOT NULL DEFAULT 'new'
);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);

CREATE TABLE IF NOT EXISTS products (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    name   TEXT NOT NULL,              -- полное название (в заказе и прайсе)
    btn    TEXT NOT NULL,              -- короткое название для кнопки
    price  INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1, -- 0: скрыт от клиентов
    sort   INTEGER NOT NULL DEFAULT 0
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
    created_at TEXT NOT NULL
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
CREATE TABLE IF NOT EXISTS price_images (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id TEXT NOT NULL
);
"""

ACTIVE_STATUSES = ("new", "confirmed")


@contextmanager
def _conn():
    con = sqlite3.connect(config.DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()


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
        # перенос картинки из прошлой версии (там была одна заменяемая картинка прайса)
        old = c.execute("SELECT value FROM settings WHERE key = 'price_photo'").fetchone()
        if old and old["value"]:
            c.execute("INSERT INTO price_images (file_id) VALUES (?)", (old["value"],))
            c.execute("UPDATE settings SET value = '' WHERE key = 'price_photo'")
            c.execute(
                "INSERT INTO settings (key, value) VALUES ('price_default_hidden', '1') "
                "ON CONFLICT(key) DO UPDATE SET value = '1'"
            )


def now_local() -> datetime:
    return datetime.now(ZoneInfo(config.TZ))


def get_user(user_id: int):
    with _conn() as c:
        return c.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()


def save_user(user_id: int, full_name: str, phone: str) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO users (user_id, full_name, phone) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET full_name = excluded.full_name, phone = excluded.phone",
            (user_id, full_name, phone),
        )


def create_order(user_id, username, items, total, pickup, full_name, phone) -> int:
    """items: список [название, количество, цена за штуку]."""
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO orders (created_at, user_id, username, items_json, total, pickup, full_name, phone) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                now_local().strftime("%Y-%m-%d %H:%M:%S"),
                user_id,
                username,
                json.dumps(items, ensure_ascii=False),
                total,
                pickup,
                full_name,
                phone,
            ),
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
    sql = "SELECT * FROM products" + (" WHERE active = 1" if active_only else "") + " ORDER BY sort, id"
    with _conn() as c:
        return c.execute(sql).fetchall()


def get_product(product_id: int):
    with _conn() as c:
        return c.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()


def add_product(name: str, price: int) -> int:
    with _conn() as c:
        nxt = c.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM products").fetchone()[0]
        cur = c.execute(
            "INSERT INTO products (name, btn, price, sort) VALUES (?, ?, ?, ?)", (name, name[:30], price, nxt)
        )
        return cur.lastrowid


def set_product_price(product_id: int, price: int) -> None:
    with _conn() as c:
        c.execute("UPDATE products SET price = ? WHERE id = ?", (price, product_id))


def set_product_name(product_id: int, name: str) -> None:
    with _conn() as c:
        c.execute("UPDATE products SET name = ?, btn = ? WHERE id = ?", (name, name[:30], product_id))


def set_product_active(product_id: int, active: bool) -> None:
    with _conn() as c:
        c.execute("UPDATE products SET active = ? WHERE id = ?", (1 if active else 0, product_id))


def delete_product(product_id: int) -> None:
    with _conn() as c:
        c.execute("DELETE FROM products WHERE id = ?", (product_id,))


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

def add_promo(title: str, text: str, ends_on: str | None) -> int:
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO promos (title, text, ends_on, created_at) VALUES (?, ?, ?, ?)",
            (title, text, ends_on, now_local().strftime("%Y-%m-%d %H:%M:%S")),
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
