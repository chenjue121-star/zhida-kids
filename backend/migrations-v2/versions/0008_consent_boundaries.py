"""Fence recognition across withdrawal and compare policy identifiers exactly."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = '0008_consent_boundaries'
down_revision = '0007_launch_operations'
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name == 'mysql':
        op.alter_column('privacy_consents', 'version', existing_type=sa.String(40),
                        type_=mysql.VARCHAR(40, charset='utf8mb4', collation='utf8mb4_bin'),
                        existing_nullable=False)
    for table in ('users', 'recognition_attempts'):
        op.add_column(table, sa.Column('consent_generation', sa.Integer(), nullable=False, server_default='0'))
    # 0007 overwrote revoked_at on re-consent. There is no way to prove
    # uninterrupted permission for an unfinished pre-upgrade attempt.
    op.execute("""UPDATE users SET consent_generation = 1 WHERE id IN (
                      SELECT user_id FROM privacy_consents WHERE revoked_at IS NOT NULL
                      UNION
                      SELECT b.created_by FROM intake_batches b
                      JOIN intake_items i ON i.batch_id = b.id
                      JOIN recognition_attempts a ON a.item_id = i.id
                      WHERE a.status IN ('queued', 'running')
                  )""")


def downgrade():
    if op.get_bind().dialect.name == 'mysql':
        # Restore the table default first. A duplicate on a case-insensitive
        # target must fail before either generation column is removed.
        op.alter_column('privacy_consents', 'version', existing_type=mysql.VARCHAR(40, charset='utf8mb4',
                        collation='utf8mb4_bin'), type_=sa.String(40), existing_nullable=False)
    op.drop_column('recognition_attempts', 'consent_generation')
    op.drop_column('users', 'consent_generation')
