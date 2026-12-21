"""Passkeys: a WebAuthn credential on a student's phone confirms their attendance (PASSKEYS=1).

Revision ID: 0033_passkey
Revises: 0032_special_subject_flag
Create Date: 2026-12-19

"""

import sqlalchemy as sa
from alembic import op

revision = '0033_passkey'
down_revision = '0032_special_subject_flag'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'passkey',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('student_id', sa.Integer(), nullable=False),
        sa.Column('credential_id', sa.String(1400), nullable=False),
        sa.Column('public_key', sa.LargeBinary(), nullable=False),
        sa.Column('sign_count', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('last_used_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['student_id'], ['student.id'], ondelete='CASCADE', name='fk_passkey_student'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('credential_id', name='uq_passkey_credential_id'),
    )
    op.create_index('ix_passkey_student', 'passkey', ['student_id'])


def downgrade():
    op.drop_index('ix_passkey_student', table_name='passkey')
    op.drop_table('passkey')
