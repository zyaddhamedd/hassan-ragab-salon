"""Merge customer history and barber payroll migration branches.

Revision ID: aae_merge_history_payroll
Revises: aac_customer_visit_baseline, aad_settlement_receipt_snapshot
"""

revision = "aae_merge_history_payroll"
down_revision = ("aac_customer_visit_baseline", "aad_settlement_receipt_snapshot")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
