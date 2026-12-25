"""Create the store tables.

Bad values are refused here, whatever wrote them.
"""

from alembic import op

revision = "0001"
down_revision = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE customers (
            customer_id integer PRIMARY KEY,
            full_name   text NOT NULL CHECK (full_name <> ''),
            email       text NOT NULL UNIQUE,
            suburb      text NOT NULL,
            distance_km numeric(5, 1) NOT NULL CHECK (distance_km >= 0),
            created_at  timestamptz NOT NULL
        );

        CREATE TABLE products (
            product_id integer PRIMARY KEY,
            name       text NOT NULL UNIQUE,
            category   text NOT NULL,
            price      numeric(10, 2) NOT NULL CHECK (price > 0)
        );

        CREATE TABLE orders (
            order_id     integer PRIMARY KEY,
            customer_id  integer NOT NULL REFERENCES customers,
            status       text NOT NULL CHECK (status IN ('scheduled', 'delivered', 'cancelled')),
            placed_at    timestamptz NOT NULL,
            slot_start   timestamptz NOT NULL,
            slot_end     timestamptz NOT NULL,
            delivered_at timestamptz,
            item_count   integer NOT NULL CHECK (item_count > 0),
            total_amount numeric(10, 2) NOT NULL CHECK (total_amount >= 0),
            CONSTRAINT slot_after_order CHECK (placed_at <= slot_start AND slot_start < slot_end),
            -- Delivered orders have a delivery time; other orders do not.
            CONSTRAINT delivery_time_matches_status
                CHECK ((status = 'delivered') = (delivered_at IS NOT NULL))
        );

        -- Postgres does not index foreign keys by itself. This one serves "my orders".
        CREATE INDEX orders_customer_id_idx ON orders (customer_id);

        CREATE TABLE order_items (
            order_id   integer NOT NULL REFERENCES orders,
            product_id integer NOT NULL REFERENCES products,
            quantity   integer NOT NULL CHECK (quantity > 0),
            unit_price numeric(10, 2) NOT NULL CHECK (unit_price >= 0), -- price when ordered
            PRIMARY KEY (order_id, product_id)
        );

        CREATE TABLE complaints (
            complaint_id integer PRIMARY KEY,
            order_id     integer NOT NULL REFERENCES orders,
            category     text NOT NULL
                CHECK (category IN ('late_delivery', 'damaged_item', 'missing_item', 'wrong_item')),
            message      text NOT NULL CHECK (message <> ''),
            created_at   timestamptz NOT NULL
        );

        CREATE INDEX complaints_order_id_idx ON complaints (order_id);

        -- List tables by name, so a new table stays private until someone decides otherwise.
        GRANT SELECT ON customers, products, orders, order_items, complaints
            TO groceryassist_readonly;
    """)


def downgrade() -> None:
    # One statement, so the order of the linked tables does not matter.
    op.execute("DROP TABLE complaints, order_items, orders, products, customers")
