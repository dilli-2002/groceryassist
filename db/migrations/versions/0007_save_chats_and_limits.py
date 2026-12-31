"""Remember chats and count requests, so a restart or a second API copy changes nothing."""

from alembic import op

revision = "0007"
down_revision = "0006"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE chats (
            chat_id     uuid PRIMARY KEY,
            -- Not a foreign key: the daily job replaces every customer, and chats may stay.
            customer_id integer NOT NULL,
            last_used   timestamptz NOT NULL DEFAULT now(),
            messages    jsonb NOT NULL CHECK (jsonb_typeof(messages) = 'array')
        );
        CREATE INDEX ON chats (last_used);

        CREATE TABLE recent_uses (
            person  text NOT NULL,  -- a code, not a name or an address
            used_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX ON recent_uses (person, used_at);
        CREATE INDEX ON recent_uses (used_at);

        -- Deleting is allowed, because old chats must go. The other users see none of this.
        GRANT SELECT, INSERT, UPDATE, DELETE ON chats TO groceryassist_chats;
        GRANT SELECT, INSERT, DELETE ON recent_uses TO groceryassist_chats;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE chats, recent_uses")
