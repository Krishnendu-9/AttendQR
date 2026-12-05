"""Notifications: students hear about changes others made to their leave, attendance or eligibility.

Revision ID: 0031_notification
Revises: 0030_leave_window
Create Date: 2026-12-01

"""

import sqlalchemy as sa
from alembic import op

revision = '0031_notification'
down_revision = '0030_leave_window'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'notification',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(30), nullable=False),
        sa.Column('message', sa.String(300), nullable=False),
        sa.Column('link', sa.String(200), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('read_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['user_account.id'], ondelete='CASCADE', name='fk_notification_user'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_notification_user_read', 'notification', ['user_id', 'read_at'])


def downgrade():
    op.drop_index('ix_notification_user_read', table_name='notification')
    op.drop_table('notification')
