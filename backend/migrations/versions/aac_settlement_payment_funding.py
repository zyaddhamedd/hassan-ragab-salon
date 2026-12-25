"""Record the funding source for settlement disbursements."""

from alembic import op
import sqlalchemy as sa

revision = "aac_settlement_payment_funding"
down_revision = "aab_barber_daily_wage"


def upgrade():
    op.add_column("settlement_payments", sa.Column("funding_source", sa.String(24)))
    op.add_column("settlement_payments", sa.Column("paying_branch_id", sa.Integer()))
    op.create_foreign_key(
        "fk_settlement_payment_paying_branch", "settlement_payments", "branches",
        ["paying_branch_id"], ["id"], ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "chk_settlement_payment_funding", "settlement_payments",
        "(funding_source IS NULL AND paying_branch_id IS NULL) OR "
        "(funding_source IS NOT NULL AND ("
        "(funding_source = 'MANAGEMENT_EXTERNAL' AND paying_branch_id IS NULL AND treasury_expense_id IS NULL) OR "
        "(funding_source = 'BRANCH_DRAWER' AND payment_method = 'CASH' "
        "AND paying_branch_id IS NOT NULL AND treasury_expense_id IS NOT NULL)))",
    )
    # Cash reconciliation includes this category through is_cash_event.
    # Keep it inactive so the general expense form cannot post disbursements.
    op.execute(
        "INSERT INTO expense_categories (name, code, is_active, created_at) "
        "VALUES ('صرف تسوية موظف', 'SETTLEMENT_DISBURSEMENT', false, CURRENT_TIMESTAMP)"
    )


def downgrade():
    # Do not erase the funding evidence on recorded disbursements.
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT 1 FROM settlement_payments WHERE funding_source IS NOT NULL)"
    )):
        raise RuntimeError("Cannot remove funding evidence from recorded settlement payments")
    op.execute("DELETE FROM expense_categories WHERE code = 'SETTLEMENT_DISBURSEMENT'")
    op.drop_constraint("chk_settlement_payment_funding", "settlement_payments", type_="check")
    op.drop_constraint("fk_settlement_payment_paying_branch", "settlement_payments", type_="foreignkey")
    op.drop_column("settlement_payments", "paying_branch_id")
    op.drop_column("settlement_payments", "funding_source")
