"""Remember what customers ask us to, for their next chats too."""

from alembic import op

revision = "0009"
down_revision = "0008"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE notes (
            note_id    integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            -- A customer, or one visit to the demo, where strangers share customers.
            person     text NOT NULL,
            note       text NOT NULL CHECK (length(note) BETWEEN 1 AND 150),
            expires_at timestamptz NOT NULL,
            UNIQUE (person, note)
        );
        CREATE INDEX ON notes (expires_at);

        -- Only the user that knows nothing about the store.
        GRANT SELECT, INSERT, UPDATE, DELETE ON notes TO groceryassist_chats;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE notes")
