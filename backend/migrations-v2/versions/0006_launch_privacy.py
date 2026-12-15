"""Release consent, privacy request workflow and account access tombstones."""
from alembic import op
import sqlalchemy as sa

revision = '0006_launch_privacy'
down_revision = '0005_personalization_calendar'
branch_labels = None
depends_on = None


def identifier(name, primary=False, nullable=False):
    return sa.Column(name, sa.BigInteger().with_variant(sa.Integer(), 'sqlite'),
                     primary_key=primary, autoincrement=primary, nullable=nullable)


def fk(table, column, target):
    return sa.ForeignKeyConstraint([column], [target + '.id'], name=op.f(f'fk_{table}_{column}_{target}'))


def upgrade():
    op.add_column('users', sa.Column('closed_at', sa.DateTime()))
    table = 'privacy_consents'
    op.create_table(table, identifier('id', primary=True), identifier('user_id'),
                    sa.Column('version', sa.String(40), nullable=False),
                    sa.Column('accepted', sa.Boolean(), nullable=False),
                    sa.Column('guardian_accepted', sa.Boolean(), nullable=False),
                    sa.Column('accepted_at', sa.DateTime()), sa.Column('revoked_at', sa.DateTime()),
                    fk(table, 'user_id', 'users'),
                    sa.UniqueConstraint('user_id', 'version', name=op.f('uq_privacy_consents_user_id')))
    op.create_index(op.f('ix_privacy_consents_user_id'), table, ['user_id'])
    table = 'privacy_requests'
    op.create_table(table, identifier('id', primary=True), identifier('user_id'),
                    identifier('family_id', nullable=True), identifier('child_id', nullable=True),
                    sa.Column('kind', sa.String(24), nullable=False), sa.Column('client_id', sa.String(128), nullable=False),
                    sa.Column('request_hash', sa.String(64), nullable=False), sa.Column('reason', sa.String(2000), nullable=False),
                    sa.Column('status', sa.String(16), nullable=False), sa.Column('created_at', sa.DateTime(), nullable=False),
                    sa.Column('updated_at', sa.DateTime(), nullable=False), sa.Column('resolution', sa.String(2000), nullable=False),
                    fk(table, 'user_id', 'users'), fk(table, 'family_id', 'families'), fk(table, 'child_id', 'children'),
                    sa.UniqueConstraint('user_id', 'client_id', name=op.f('uq_privacy_requests_user_id')),
                    sa.CheckConstraint("kind IN ('account_deletion','child_deletion','feedback')", name=op.f('ck_privacy_requests_kind')),
                    sa.CheckConstraint("status IN ('pending','approved','processing','completed','rejected')", name=op.f('ck_privacy_requests_status')))
    op.create_index(op.f('ix_privacy_requests_user_id'), table, ['user_id'])
    table = 'privacy_request_events'
    op.create_table(table, identifier('id', primary=True), identifier('request_id'),
                    sa.Column('action', sa.String(32), nullable=False), sa.Column('operator', sa.String(120), nullable=False),
                    sa.Column('note', sa.String(2000), nullable=False), sa.Column('evidence', sa.JSON(), nullable=False),
                    sa.Column('created_at', sa.DateTime(), nullable=False), fk(table, 'request_id', 'privacy_requests'))
    op.create_index(op.f('ix_privacy_request_events_request_id'), table, ['request_id'])


def downgrade():
    op.drop_table('privacy_request_events')
    op.drop_table('privacy_requests')
    op.drop_table('privacy_consents')
    with op.batch_alter_table('users') as batch:
        batch.drop_column('closed_at')
