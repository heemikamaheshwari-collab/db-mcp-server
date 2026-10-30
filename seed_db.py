"""Create the sample shop database with realistic fake data.

Usage:  python seed_db.py            # creates shop.db (replaces an existing one)
        python seed_db.py other.db   # custom path

A fixed random seed makes the data identical on every run, so demo questions
always give the same answers.
"""

import hashlib
import random
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from faker import Faker

from config import PROJECT_DIR

SCHEMA = """
CREATE TABLE customers (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    email         TEXT NOT NULL UNIQUE,
    phone         TEXT,
    city          TEXT,
    password_hash TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE products (
    id       INTEGER PRIMARY KEY,
    name     TEXT NOT NULL,
    category TEXT NOT NULL,
    price    REAL NOT NULL CHECK (price > 0),
    stock    INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0)
);

CREATE TABLE orders (
    id          INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    order_date  TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('pending', 'shipped', 'delivered', 'cancelled'))
);

CREATE TABLE order_items (
    id         INTEGER PRIMARY KEY,
    order_id   INTEGER NOT NULL REFERENCES orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity   INTEGER NOT NULL CHECK (quantity > 0),
    unit_price REAL NOT NULL CHECK (unit_price > 0)
);

-- Used to demonstrate index vs full scan in explain_query.
CREATE INDEX idx_orders_customer ON orders(customer_id);
CREATE INDEX idx_order_items_order ON order_items(order_id);
"""

CATALOG = {
    "Electronics": ["Wireless Mouse", "USB-C Cable", "Bluetooth Speaker", "Power Bank", "Earbuds",
                    "Keyboard", "Webcam", "Smartwatch", "Phone Stand", "HDMI Adapter"],
    "Books": ["Python Crash Course", "Clean Code", "Database Systems", "Atomic Habits", "The Alchemist",
              "Wings of Fire", "Operating Systems", "Computer Networks", "Deep Learning", "Rich Dad Poor Dad"],
    "Clothing": ["Cotton T-Shirt", "Denim Jeans", "Hoodie", "Kurta", "Sports Shoes",
                 "Formal Shirt", "Track Pants", "Jacket", "Cap", "Socks (Pack of 3)"],
    "Home": ["Water Bottle", "Coffee Mug", "Desk Lamp", "Bedsheet", "Wall Clock",
             "Cushion Cover", "Lunch Box", "Pressure Cooker", "Table Fan", "Storage Box"],
    "Sports": ["Cricket Bat", "Football", "Yoga Mat", "Badminton Racket", "Dumbbells (5kg)",
               "Skipping Rope", "Cycling Gloves", "Tennis Ball (Pack)", "Shuttlecock (Pack)", "Gym Bag"],
}
STATUSES = ["pending", "shipped", "delivered", "cancelled"]
STATUS_WEIGHTS = [15, 25, 55, 5]


def create_database(path: Path, customers: int = 200, orders: int = 1000, seed: int = 42) -> Path:
    path = Path(path)
    path.unlink(missing_ok=True)
    rng = random.Random(seed)
    fake = Faker("en_IN")
    fake.seed_instance(seed)
    today = datetime(2026, 10, 1)

    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(SCHEMA)

        conn.executemany(
            "INSERT INTO customers (id, name, email, phone, city, password_hash, created_at) VALUES (?,?,?,?,?,?,?)",
            [
                (i, fake.name(), fake.unique.email(), fake.phone_number(), fake.city(),
                 hashlib.sha256(fake.password().encode()).hexdigest(),
                 (today - timedelta(days=rng.randint(200, 900))).date().isoformat())
                for i in range(1, customers + 1)
            ],
        )

        products = [(name, cat, round(rng.uniform(99, 4999), 0), rng.randint(0, 200))
                    for cat, names in CATALOG.items() for name in names]
        conn.executemany("INSERT INTO products (name, category, price, stock) VALUES (?,?,?,?)", products)
        prices = {i: p[2] for i, p in enumerate(products, start=1)}

        item_id = 1
        for order_id in range(1, orders + 1):
            conn.execute(
                "INSERT INTO orders (id, customer_id, order_date, status) VALUES (?,?,?,?)",
                (order_id, rng.randint(1, customers),
                 (today - timedelta(days=rng.randint(0, 365))).date().isoformat(),
                 rng.choices(STATUSES, STATUS_WEIGHTS)[0]),
            )
            for product_id in rng.sample(sorted(prices), rng.randint(1, 5)):
                conn.execute(
                    "INSERT INTO order_items (id, order_id, product_id, quantity, unit_price) VALUES (?,?,?,?,?)",
                    (item_id, order_id, product_id, rng.randint(1, 4), prices[product_id]),
                )
                item_id += 1
    return path


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else PROJECT_DIR / "shop.db"
    create_database(target)
    with closing(sqlite3.connect(target)) as conn:
        for table in ("customers", "products", "orders", "order_items"):
            print(f"{table:12} {conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]:>5} rows")
    print(f"Created {target}")
