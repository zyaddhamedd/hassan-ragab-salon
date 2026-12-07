"""Add daily_wage column to employees table for Hassan Ragab Barber Payroll

Revision ID: aab_barber_daily_wage
Revises: aaa_dual_visa_terminals
Create Date: 2026-11-28 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'aab_barber_daily_wage'
down_revision = 'aaa_dual_visa_terminals'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'employees',
        sa.Column('daily_wage', sa.Numeric(10, 2), nullable=False, server_default='0.00')
    )


def downgrade():
    op.drop_column('employees', 'daily_wage')
