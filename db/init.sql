-- E-commerce schema with intentional ambiguities for the clarification engine.
CREATE TABLE customers (
    id SERIAL PRIMARY KEY,
    email VARCHAR(255) NOT NULL UNIQUE,
    full_name VARCHAR(150) NOT NULL,
    country CHAR(2) NOT NULL,
    created_at TIMESTAMP NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE
);
CREATE TABLE products (
    id SERIAL PRIMARY KEY,
    sku VARCHAR(40) NOT NULL UNIQUE,
    name VARCHAR(200) NOT NULL,
    category VARCHAR(80) NOT NULL,
    list_price NUMERIC(10, 2) NOT NULL CHECK (list_price >= 0),
    is_active BOOLEAN NOT NULL DEFAULT TRUE
);
CREATE TABLE orders (
    id SERIAL PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    status VARCHAR(20) NOT NULL CHECK (
        status IN (
            'pending',
            'paid',
            'shipped',
            'completed',
            'refunded',
            'cancelled'
        )
    ),
    created_at TIMESTAMP NOT NULL,
    shipped_at TIMESTAMP,
    gross_amount NUMERIC(12, 2) NOT NULL,
    discount_amount NUMERIC(12, 2) NOT NULL DEFAULT 0,
    net_amount NUMERIC(12, 2) NOT NULL
);
CREATE TABLE order_items (
    id SERIAL PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price NUMERIC(10, 2) NOT NULL,
    line_total NUMERIC(12, 2) NOT NULL
);
CREATE TABLE payments (
    id SERIAL PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    amount NUMERIC(12, 2) NOT NULL,
    method VARCHAR(20) NOT NULL CHECK (method IN ('card', 'paypal', 'bank_transfer')),
    status VARCHAR(20) NOT NULL CHECK (
        status IN ('pending', 'succeeded', 'failed', 'refunded')
    ),
    paid_at TIMESTAMP
);
CREATE INDEX idx_orders_customer ON orders(customer_id);
CREATE INDEX idx_orders_created ON orders(created_at);
CREATE INDEX idx_items_order ON order_items(order_id);
CREATE INDEX idx_items_product ON order_items(product_id);
CREATE INDEX idx_payments_order ON payments(order_id);
-- Column comments are read by the schema introspector in Phase 2 (pg_description).
-- They describe the ambiguous fields so the LLM has real business context.
COMMENT ON COLUMN orders.gross_amount IS 'Sum of line totals before discounts. Not what the business keeps.';
COMMENT ON COLUMN orders.net_amount IS 'gross_amount minus discount_amount. Revenue after discounts.';
COMMENT ON COLUMN orders.created_at IS 'When the customer placed the order.';
COMMENT ON COLUMN orders.shipped_at IS 'When the order left the warehouse. NULL if not yet shipped.';
COMMENT ON COLUMN orders.status IS 'pending=awaiting payment, paid=paid not shipped, shipped=in transit, completed=delivered, refunded=money returned, cancelled=voided.';
COMMENT ON COLUMN payments.amount IS 'Cash actually charged for the order. May differ from net_amount when payments are pending or refunded.';
COMMENT ON COLUMN payments.paid_at IS 'Settlement timestamp from the payment processor.';