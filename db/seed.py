"""
Deterministic seed data for the Text-to-SQL demo shop.

Runs inside the `seed` container once Postgres is healthy.
Uses a fixed random seed so benchmark ground truth stays stable.
Safe to re-run: exits early if customers already exist.
"""
import os
import random
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

import psycopg2
from psycopg2.extras import execute_values

SEED = 42
N_CUSTOMERS = 300
N_PRODUCTS = 60
N_ORDERS = 3000
# fixed "today" for reproducible dates
ANCHOR_NOW = datetime(2026, 12, 6, 12, 0, 0)

FIRST_NAMES = ["Aarav", "Sita", "Ramesh", "Maya", "Liam", "Olivia", "Noah", "Emma",
               "Sofia", "Mateo", "Yuki", "Priya", "Amara", "Lucas", "Chloe", "Ivan"]
LAST_NAMES = ["Sharma", "Thapa", "Gurung", "Smith", "Johnson", "Garcia", "Tanaka",
              "Patel", "Okafor", "Muller", "Rossi", "Nguyen"]
COUNTRIES = ["US"] * 5 + ["NP"] * 2 + \
    ["GB", "DE", "IN", "JP", "BR", "CA", "AU", "FR"]

CATEGORIES = {
    "Electronics": ["Wireless Earbuds", "Smart Plug", "USB-C Hub", "Bluetooth Speaker", "Webcam"],
    "Home": ["Desk Lamp", "Ceramic Mug Set", "Throw Blanket", "Air Purifier"],
    "Books": ["SQL Basics Handbook", "Data Modeling Guide", "Python Cookbook"],
    "Fitness": ["Yoga Mat", "Resistance Band Set", "Water Bottle"],
}
VARIANTS = ["Pro", "Basic", "Plus", "Mini", "XL"]

STATUSES = ["pending", "paid", "shipped", "completed", "refunded", "cancelled"]
STATUS_WEIGHTS = [0.08, 0.10, 0.12, 0.50, 0.12, 0.08]
DISCOUNT_RATES = ["0", "0", "0", "0.10", "0.15", "0.20"]


def money(value) -> Decimal:
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def connect():
    return psycopg2.connect(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=int(os.getenv("POSTGRES_PORT", "5432")),
        dbname=os.getenv("POSTGRES_DB", "shop"),
        user=os.getenv("POSTGRES_USER", "postgres"),
        password=os.getenv("POSTGRES_PASSWORD", "postgres"),
    )


def build_customers():
    rows = []
    for i in range(N_CUSTOMERS):
        name = f"{random.choice(FIRST_NAMES)} {random.choice(LAST_NAMES)}"
        created = ANCHOR_NOW - timedelta(days=random.randint(0, 730))
        rows.append((
            f"user{i + 1}@example.com",
            name,
            random.choice(COUNTRIES),
            created,
            random.random() > 0.1,
        ))
    return rows


def build_products():
    rows = []
    for i in range(N_PRODUCTS):
        category = random.choice(list(CATEGORIES))
        base = random.choice(CATEGORIES[category])
        name = f"{base} ({random.choice(VARIANTS)})"
        price = money(random.uniform(5, 300))
        rows.append((f"SKU-{i + 1:04d}", name, category, price, True))
    return rows


def main():
    random.seed(SEED)

    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM customers")
        if cur.fetchone()[0] > 0:
            print("Database already seeded. Skipping.")
            return

        # Customers and products, returning generated IDs
        customer_ids = [r[0] for r in execute_values(
            cur,
            "INSERT INTO customers (email, full_name, country, created_at, is_active) "
            "VALUES %s RETURNING id",
            build_customers(), fetch=True, page_size=1000)]

        product_rows = build_products()
        product_ids = [r[0] for r in execute_values(
            cur,
            "INSERT INTO products (sku, name, category, list_price, is_active) "
            "VALUES %s RETURNING id",
            product_rows, fetch=True, page_size=1000)]
        product_pool = [(pid, row[3])
                        for pid, row in zip(product_ids, product_rows)]

        # Heavy-tailed customer activity: a few customers place many orders
        cust_weights = [1 / (i + 1) ** 0.8 for i in range(N_CUSTOMERS)]

        order_rows, items_per_order = [], []
        for _ in range(N_ORDERS):
            customer_id = random.choices(customer_ids, weights=cust_weights)[0]
            status = random.choices(STATUSES, weights=STATUS_WEIGHTS)[0]
            created = ANCHOR_NOW - timedelta(days=random.randint(0, 365),
                                             minutes=random.randint(0, 1440))
            shipped = None
            if status in ("shipped", "completed", "refunded"):
                shipped = created + timedelta(days=random.randint(1, 5))

            items = []
            for _ in range(random.randint(1, 4)):
                product_id, price = random.choice(product_pool)
                qty = random.randint(1, 3)
                line_total = money(price * qty)
                items.append((product_id, qty, price, line_total))

            gross = sum((item[3] for item in items), Decimal("0"))
            discount = money(gross * Decimal(random.choice(DISCOUNT_RATES)))
            net = gross - discount

            order_rows.append((customer_id, status, created,
                              shipped, gross, discount, net))
            items_per_order.append((created, status, net, items))

        order_ids = [r[0] for r in execute_values(
            cur,
            "INSERT INTO orders (customer_id, status, created_at, shipped_at, "
            "gross_amount, discount_amount, net_amount) VALUES %s RETURNING id",
            order_rows, fetch=True, page_size=1000)]

        item_rows, payment_rows = [], []
        for order_id, (created, status, net, items) in zip(order_ids, items_per_order):
            for product_id, qty, unit_price, line_total in items:
                item_rows.append(
                    (order_id, product_id, qty, unit_price, line_total))

            if status == "cancelled":
                continue  # no payment for voided orders

            if status == "pending":
                pay_status, paid_at = "pending", None
            elif status == "refunded":
                pay_status = "refunded"
                paid_at = created + timedelta(hours=random.randint(1, 24))
            else:
                pay_status = "succeeded"
                paid_at = created + timedelta(hours=random.randint(1, 24))

            payment_rows.append((
                order_id, net, random.choice(
                    ["card", "paypal", "bank_transfer"]),
                pay_status, paid_at,
            ))

        execute_values(
            cur,
            "INSERT INTO order_items (order_id, product_id, quantity, unit_price, line_total) VALUES %s",
            item_rows, page_size=2000)
        execute_values(
            cur,
            "INSERT INTO payments (order_id, amount, method, status, paid_at) VALUES %s",
            payment_rows, page_size=2000)

        print(f"Seeded: {len(customer_ids)} customers, {len(product_ids)} products, "
              f"{len(order_ids)} orders, {len(item_rows)} order items, "
              f"{len(payment_rows)} payments.")


if __name__ == "__main__":
    main()
