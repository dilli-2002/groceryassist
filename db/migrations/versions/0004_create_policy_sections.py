"""Create the searchable store policies."""

from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    op.execute("""
        CREATE EXTENSION vector;

        CREATE TABLE policy_sections (
            policy    text NOT NULL,
            heading   text NOT NULL,
            content   text NOT NULL,
            -- The size must match the embedding model in policy_search.py.
            embedding vector(768) NOT NULL,
            PRIMARY KEY (policy, heading)
        );
        -- No vector index: with a few dozen rows, checking them all is exact and fast.

        GRANT SELECT ON policy_sections TO groceryassist_readonly;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE policy_sections; DROP EXTENSION vector")
