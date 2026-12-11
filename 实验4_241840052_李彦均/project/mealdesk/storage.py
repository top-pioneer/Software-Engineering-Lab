"""SQLite 持久化与事务边界。约束负责阻止负库存和重复支付。"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
import threading


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    account TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    salt TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    roles TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    credit INTEGER NOT NULL DEFAULT 100,
    online INTEGER NOT NULL DEFAULT 0,
    max_orders INTEGER NOT NULL DEFAULT 5
);
CREATE TABLE IF NOT EXISTS shops (
    id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    address TEXT NOT NULL,
    hours TEXT NOT NULL DEFAULT '09:00-22:00',
    status TEXT NOT NULL DEFAULT 'OPEN',
    auto_accept INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY,
    shop_id INTEGER NOT NULL REFERENCES shops(id),
    name TEXT NOT NULL,
    UNIQUE(shop_id, name)
);
CREATE TABLE IF NOT EXISTS dishes (
    id INTEGER PRIMARY KEY,
    shop_id INTEGER NOT NULL REFERENCES shops(id),
    category_id INTEGER NOT NULL REFERENCES categories(id),
    name TEXT NOT NULL,
    price INTEGER NOT NULL CHECK(price >= 0),
    status TEXT NOT NULL DEFAULT 'ON_SALE',
    available INTEGER NOT NULL CHECK(available >= 0),
    locked INTEGER NOT NULL DEFAULT 0 CHECK(locked >= 0)
);
CREATE TABLE IF NOT EXISTS cart_items (
    customer_id INTEGER NOT NULL REFERENCES users(id),
    dish_id INTEGER NOT NULL REFERENCES dishes(id),
    quantity INTEGER NOT NULL CHECK(quantity > 0),
    snapshot_price INTEGER NOT NULL,
    invalid INTEGER NOT NULL DEFAULT 0,
    notice TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(customer_id, dish_id)
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES users(id),
    shop_id INTEGER NOT NULL REFERENCES shops(id),
    status TEXT NOT NULL DEFAULT 'CREATED',
    delivery_type TEXT NOT NULL,
    address TEXT NOT NULL,
    contact TEXT NOT NULL,
    phone TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    subtotal INTEGER NOT NULL,
    packaging INTEGER NOT NULL,
    delivery INTEGER NOT NULL,
    discount INTEGER NOT NULL,
    total INTEGER NOT NULL CHECK(total >= 0),
    created_at REAL NOT NULL,
    paid_at REAL,
    accepted_at REAL,
    ready_at REAL,
    delivered_at REAL,
    closed_at REAL,
    reason TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    dish_id INTEGER NOT NULL REFERENCES dishes(id),
    dish_name TEXT NOT NULL,
    unit_price INTEGER NOT NULL,
    quantity INTEGER NOT NULL CHECK(quantity > 0)
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    payer_id INTEGER NOT NULL REFERENCES users(id),
    idem_key TEXT UNIQUE NOT NULL,
    amount INTEGER NOT NULL,
    status TEXT NOT NULL,
    channel TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_success_payment
    ON payments(order_id) WHERE status = 'SUCCESS';
CREATE TABLE IF NOT EXISTS refunds (
    id INTEGER PRIMARY KEY,
    order_id INTEGER UNIQUE NOT NULL REFERENCES orders(id),
    payment_id INTEGER UNIQUE NOT NULL REFERENCES payments(id),
    amount INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS delivery_tasks (
    id INTEGER PRIMARY KEY,
    order_id INTEGER UNIQUE NOT NULL REFERENCES orders(id),
    courier_id INTEGER REFERENCES users(id),
    status TEXT NOT NULL DEFAULT 'PENDING_ASSIGN',
    published_at REAL NOT NULL,
    assigned_at REAL,
    delivered_at REAL
);
CREATE TABLE IF NOT EXISTS delivery_evidence (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES delivery_tasks(id),
    image_path TEXT NOT NULL,
    caption TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS operation_logs (
    id INTEGER PRIMARY KEY,
    operator_id INTEGER REFERENCES users(id),
    action TEXT NOT NULL,
    order_id INTEGER REFERENCES orders(id),
    reason TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    kind TEXT NOT NULL,
    amount INTEGER NOT NULL,
    created_at REAL NOT NULL,
    archived_at REAL
);
CREATE TABLE IF NOT EXISTS disputes (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    raiser_id INTEGER NOT NULL REFERENCES users(id),
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN',
    resolution TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    resolved_at REAL
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    body TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES users(id),
    signature TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    due_at REAL NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    UNIQUE(kind, entity_id)
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS keep_transactions
    BEFORE DELETE ON transactions BEGIN
    SELECT RAISE(ABORT, '交易记录禁止删除'); END;
CREATE TRIGGER IF NOT EXISTS keep_logs
    BEFORE DELETE ON operation_logs BEGIN
    SELECT RAISE(ABORT, '操作日志禁止删除'); END;
"""


class Database:
    """同一连接串行化，多进程通过 SQLite BEGIN IMMEDIATE 互斥写入。"""

    def __init__(self, path: str | Path = ":memory:"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(
            self.path,
            isolation_level=None,
            timeout=10,
            check_same_thread=False,
        )
        self.connection.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.connection.executescript(SCHEMA)

    @contextmanager
    def transaction(self):
        """业务操作要么全部提交，要么全部回滚，包括日志与后台任务。"""
        with self.lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.connection.execute("COMMIT")
            except BaseException:
                self.connection.execute("ROLLBACK")
                raise

    def execute(self, sql: str, values: tuple = ()) -> sqlite3.Cursor:
        return self.connection.execute(sql, values)

    def rows(self, sql: str, values: tuple = ()) -> list[dict]:
        with self.lock:
            return [dict(row) for row in self.execute(sql, values).fetchall()]

    def one(self, sql: str, values: tuple = ()) -> dict | None:
        with self.lock:
            row = self.execute(sql, values).fetchone()
            return dict(row) if row else None

    def close(self) -> None:
        self.connection.close()
