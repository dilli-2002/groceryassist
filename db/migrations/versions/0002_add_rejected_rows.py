"""Add a table for rows that failed the quality checks."""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    # No read permission for the agent: rejected rows can hold personal details.
    op.execute("""
        CREATE TABLE rejected_rows (
            rejected_row_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            source_table    text NOT NULL,
            line_number     integer NOT NULL,
            reason          text NOT NULL,
            row_data        jsonb NOT NULL, -- exactly as it was in the file
            rejected_at     timestamptz NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE rejected_rows")
