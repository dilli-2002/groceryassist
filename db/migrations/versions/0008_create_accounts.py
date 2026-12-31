"""Give each customer and staff member their own password."""

from alembic import op

revision = "0008"
down_revision = "0007"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE accounts (
            email         text PRIMARY KEY CHECK (email = lower(email)),
            role          text NOT NULL CHECK (role IN ('customer', 'staff')),
            password_hash text NOT NULL CHECK (password_hash LIKE '$argon2id$%')
        );

        -- Only the user that knows nothing about the store. It cannot add or change accounts.
        GRANT SELECT ON accounts TO groceryassist_chats;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE accounts")
