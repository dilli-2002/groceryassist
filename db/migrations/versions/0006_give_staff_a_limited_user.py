"""Let staff decide waiting refunds, and change nothing else."""

from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade() -> None:
    op.execute("""
        GRANT SELECT ON complaints, refunds TO groceryassist_staff;
        -- Not the amount, or a small refund could become a large one.
        GRANT UPDATE (status, decided_by) ON refunds TO groceryassist_staff;

        -- USING: only waiting refunds can change. WITH CHECK: only into a person's decision.
        CREATE POLICY staff_decide_waiting_refunds ON refunds
            FOR UPDATE TO groceryassist_staff
            USING (status = 'waiting')
            WITH CHECK (status IN ('paid', 'declined') AND decided_by = 'person');
    """)


def downgrade() -> None:
    op.execute("""
        DROP POLICY staff_decide_waiting_refunds ON refunds;
        REVOKE ALL (status, decided_by) ON refunds FROM groceryassist_staff;
        REVOKE ALL ON complaints, refunds FROM groceryassist_staff;
    """)
