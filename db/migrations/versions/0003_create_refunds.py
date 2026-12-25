"""Create the refunds table."""

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE refunds (
            refund_id    integer PRIMARY KEY,
            complaint_id integer NOT NULL UNIQUE REFERENCES complaints,
            amount       numeric(10, 2) NOT NULL CHECK (amount > 0),
            status       text NOT NULL CHECK (status IN ('paid', 'waiting', 'declined')),
            decided_by   text CHECK (decided_by IN ('rule', 'person')),
            requested_at timestamptz NOT NULL,
            CONSTRAINT waiting_refunds_are_undecided
                CHECK ((status = 'waiting') = (decided_by IS NULL)),
            -- The main safety rule: refunds of $50 or more always need a person.
            CONSTRAINT large_refunds_need_a_person
                CHECK (amount < 50 OR decided_by IS DISTINCT FROM 'rule')
        );

        GRANT SELECT ON refunds TO groceryassist_readonly;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE refunds")
