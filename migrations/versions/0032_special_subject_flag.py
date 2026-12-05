"""Special classes get a flag instead of a reserved subject name, and session and attendance times are required.

- Each class's special classes (workshops, shown but not counted) hang off one hidden subject.
  It was recognised by the reserved name __SPECIAL_CLASS__; subject.is_special now says so,
  and the subject is called "Special class".
- class_session.created_at and attendance.timestamp were nullable, though every percentage,
  report and lock depends on them. The app always sets both; a missing session start becomes
  its end, and a missing attendance time becomes its session's start.

Revision ID: 0032_special_subject_flag
Revises: 0031_notification
Create Date: 2026-12-05

"""

import sqlalchemy as sa
from alembic import op

revision = '0032_special_subject_flag'
down_revision = '0031_notification'
branch_labels = None
depends_on = None

RESERVED_NAME = '__SPECIAL_CLASS__'
SPECIAL_NAME = 'Special class'


def upgrade():
    with op.batch_alter_table('subject') as batch:
        batch.add_column(sa.Column('is_special', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.execute(
        sa.text("UPDATE subject SET is_special = :yes, name = :special WHERE name = :reserved").bindparams(
            yes=True, special=SPECIAL_NAME, reserved=RESERVED_NAME
        )
    )

    op.execute("UPDATE class_session SET created_at = expires_at WHERE created_at IS NULL")
    op.execute(
        "UPDATE attendance SET timestamp = "
        "(SELECT class_session.created_at FROM class_session WHERE class_session.id = attendance.session_id) "
        "WHERE timestamp IS NULL"
    )
    with op.batch_alter_table('class_session') as batch:
        batch.alter_column('created_at', existing_type=sa.DateTime(), nullable=False)
    with op.batch_alter_table('attendance') as batch:
        batch.alter_column('timestamp', existing_type=sa.DateTime(), nullable=False)


def downgrade():
    with op.batch_alter_table('attendance') as batch:
        batch.alter_column('timestamp', existing_type=sa.DateTime(), nullable=True)
    with op.batch_alter_table('class_session') as batch:
        batch.alter_column('created_at', existing_type=sa.DateTime(), nullable=True)

    op.execute(
        sa.text("UPDATE subject SET name = :reserved WHERE is_special = :yes").bindparams(
            reserved=RESERVED_NAME, yes=True
        )
    )
    with op.batch_alter_table('subject') as batch:
        batch.drop_column('is_special')
