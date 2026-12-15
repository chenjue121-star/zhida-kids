"""Family cost/disk budgets and durable worker heartbeat."""
from alembic import op
import sqlalchemy as sa

revision = '0007_launch_operations'
down_revision = '0006_launch_privacy'
branch_labels = None
depends_on = None


def upgrade():
    identifier = sa.BigInteger().with_variant(sa.Integer(), 'sqlite')
    op.create_table('family_recognition_usage',
        sa.Column('family_id', identifier, primary_key=True),
        sa.Column('usage_date', sa.Date(), primary_key=True),
        sa.Column('recognition_requests', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['family_id'], ['families.id'], ondelete='CASCADE',
            name=op.f('fk_family_recognition_usage_family_id_families')))
    op.create_table('media_asset_sizes',
        sa.Column('asset_id', identifier, primary_key=True),
        sa.Column('size_bytes', sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(['asset_id'], ['media_assets.id'], ondelete='CASCADE',
            name=op.f('fk_media_asset_sizes_asset_id_media_assets')))
    op.create_table('recognition_reservations',
        sa.Column('attempt_id', identifier, primary_key=True),
        sa.Column('reserved_date', sa.Date(), nullable=False),
        sa.Column('charged_try', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['attempt_id'], ['recognition_attempts.id'], ondelete='CASCADE',
            name=op.f('fk_recognition_reservations_attempt_id_recognition_attempts')))
    op.create_table('worker_heartbeats',
        sa.Column('worker_id', sa.String(64), primary_key=True),
        sa.Column('state', sa.String(16), nullable=False),
        sa.Column('heartbeat_at', sa.DateTime(), nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=False))
    op.create_index(op.f('ix_worker_heartbeats_heartbeat_at'), 'worker_heartbeats', ['heartbeat_at'])


def downgrade():
    op.drop_table('worker_heartbeats')
    op.drop_table('recognition_reservations')
    op.drop_table('media_asset_sizes')
    op.drop_table('family_recognition_usage')
