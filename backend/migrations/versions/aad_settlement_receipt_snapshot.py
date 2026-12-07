"""Freeze receipt identity and the balance immediately after each payment."""

import sqlalchemy as sa
from alembic import op

revision = "aad_settlement_receipt_snapshot"
down_revision = "aac_settlement_payment_funding"


def upgrade():
    op.add_column("settlement_payments", sa.Column("receipt_employee_name", sa.Text()))
    op.add_column("settlement_payments", sa.Column("receipt_remaining_balance", sa.Numeric(10, 2)))


def downgrade():
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT 1 FROM settlement_payments "
        "WHERE receipt_employee_name IS NOT NULL OR receipt_remaining_balance IS NOT NULL)"
    )):
        raise RuntimeError("Cannot remove historical settlement receipt snapshots")
    op.drop_column("settlement_payments", "receipt_remaining_balance")
    op.drop_column("settlement_payments", "receipt_employee_name")
