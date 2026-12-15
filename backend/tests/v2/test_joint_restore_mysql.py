"""Fixture semantic checks; actual MySQL evidence is produced only by the CLI."""
from importlib.util import find_spec
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session


def seed_fixture(module, db, media, identity):
    from datetime import datetime, timedelta, timezone
    fixture = module.seed(db, media, identity)
    completed = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    fixture['cases'] = [dict(case, backup_completed_at=completed.isoformat(), requested_at=(completed + timedelta(seconds=1)).isoformat()) for case in fixture['cases']]
    return fixture


def fixture_module():
    assert find_spec('app.v2.release.joint_restore_fixture') is not None, 'synthetic joint fixture is missing'
    from app.v2.release import joint_restore_fixture
    return joint_restore_fixture


@pytest.mark.parametrize('url', ['sqlite://', 'mysql+pymysql://user:pass@localhost/zhida_kids_v2_jr_source',
    'mysql+pymysql://user:pass@/zhida_kids_v2_production?unix_socket=/tmp/mysql.sock'])
def test_worker_rejects_default_tcp_sqlite_and_production(url, tmp_path):
    with pytest.raises(ValueError):
        fixture_module().checked_url(url, tmp_path, 'source')


def test_explicit_synthetic_cleanup_is_idempotent_and_preserves_shared_graph(engine, tmp_path):
    m = fixture_module()
    media = tmp_path / 'media'
    media.mkdir(mode=0o700)
    with Session(engine) as db, db.begin():
        fixture = seed_fixture(m, db, media, 'jr-synthetic-test')
    with Session(engine) as db, db.begin():
        m.apply_deletions(db, media, fixture)
    with Session(engine) as db:
        first = m.table_rows(db.connection())
        m.verify_deletions(db, media, fixture)
    with Session(engine) as db, db.begin():
        m.apply_deletions(db, media, fixture)
    with Session(engine) as db:
        assert m.table_rows(db.connection()) == first
        m.verify_deletions(db, media, fixture)


def test_interrupted_cleanup_is_not_accepted_as_verified(engine, tmp_path):
    m = fixture_module()
    media = tmp_path / 'media'
    media.mkdir(mode=0o700)
    with Session(engine) as db, db.begin():
        fixture = seed_fixture(m, db, media, 'jr-synthetic-interrupted')
    with Session(engine) as db:
        with pytest.raises(ValueError):
            m.verify_deletions(db, media, fixture)


@pytest.mark.parametrize('fault', ['shared_bytes', 'missing_shared_media', 'retained_b_record', 'spent_usage'])
def test_cleanup_verification_rejects_corruption_or_shared_data_loss(engine, tmp_path, fault):
    m = fixture_module()
    media = tmp_path / 'media'
    media.mkdir(mode=0o700)
    with Session(engine) as db, db.begin():
        fixture = seed_fixture(m, db, media, 'jr-synthetic-corruption')
    with Session(engine) as db, db.begin():
        m.apply_deletions(db, media, fixture)
        if fault == 'retained_b_record':
            from app.v2.identity.models import User
            db.get(User, fixture['users'][2]).nickname = 'corrupted'
        if fault == 'spent_usage':
            from app.v2.operations.models import FamilyRecognitionUsage
            from datetime import date
            db.get(FamilyRecognitionUsage, (fixture['families'][0], date.fromisoformat(fixture['usage_date']))).recognition_requests = 0
    if fault == 'shared_bytes':
        (media / fixture['shared_keys'][0]).write_bytes(b'corruption')
    if fault == 'missing_shared_media':
        (media / fixture['shared_keys'][0]).unlink()
    with Session(engine) as db:
        with pytest.raises(ValueError):
            m.verify_deletions(db, media, fixture)


def test_acl_oracle_rejects_cross_family_access_regression(engine, tmp_path, monkeypatch):
    m = fixture_module()
    media = tmp_path / 'media'
    media.mkdir(mode=0o700)
    cfg = {'jwt_secret': 'jr-synthetic-secret-at-least-thirty-two-characters'}
    settings = m.settings_for(cfg, 'sqlite://', media)
    from app.v2.identity.tokens import issue_token
    from app.v2.identity.models import User
    with Session(engine) as db, db.begin():
        fixture = seed_fixture(m, db, media, 'jr-synthetic-acl')
        fixture['tokens'] = [issue_token(db.get(User, key), settings)[0] for key in fixture['users']]
    with Session(engine) as db, db.begin():
        m.apply_deletions(db, media, fixture)
    # The unit engine is SQLite; this is only an ACL oracle test.
    from sqlalchemy import text
    with engine.begin() as connection:
        connection.execute(text('CREATE TABLE alembic_version (version_num varchar(32) NOT NULL)'))
        from app.v2.core.schema import SCHEMA_REVISION
        connection.execute(text("INSERT INTO alembic_version VALUES (:version)"), {'version': SCHEMA_REVISION})
    # First establish the real ACL oracle accepts this controlled graph.
    m.verify_access(engine, cfg, fixture, media)
    from app.v2.media import router
    from app.v2.families.models import Membership
    def bypass(db, fid, user, *args, **kwargs):
        member = db.scalar(select(Membership).where(Membership.family_id == fid, Membership.status == 'active'))
        return None, member
    monkeypatch.setattr(router, 'family_access', bypass)
    with pytest.raises(ValueError):
        m.verify_access(engine, cfg, fixture, media)


def test_deletion_requests_use_durable_post_backup_intent_time(engine, tmp_path):
    m = fixture_module()
    from datetime import datetime, timedelta, timezone
    from app.v2.privacy.models import PrivacyRequest, PrivacyRequestEvent
    media = tmp_path / 'media'
    media.mkdir(mode=0o700)
    with Session(engine) as db, db.begin():
        fixture = seed_fixture(m, db, media, 'jr-synthetic-request-time')
    backup = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0) + timedelta(seconds=2)
    intent = backup + timedelta(seconds=1)
    fixture['cases'] = [dict(case, backup_completed_at=backup.isoformat(), requested_at=intent.isoformat()) for case in fixture['cases']]
    with Session(engine) as db, db.begin():
        m.apply_deletions(db, media, fixture)
    with Session(engine) as db:
        requests = list(db.scalars(select(PrivacyRequest)))
        assert all(row.created_at == intent and row.updated_at == intent for row in requests)
        account = next(row for row in requests if row.kind == 'account_deletion')
        assert account.family_id is None and account.child_id is None
        assert all(event.created_at == intent for event in db.scalars(select(PrivacyRequestEvent)))


def test_deletion_rejects_intent_before_completed_backup(engine, tmp_path):
    m = fixture_module()
    media = tmp_path / 'media'
    media.mkdir(mode=0o700)
    with Session(engine) as db, db.begin():
        fixture = seed_fixture(m, db, media, 'jr-synthetic-invalid-request-time')
    fixture['cases'] = [dict(case, backup_completed_at='2026-10-17T02:01:00', requested_at='2026-10-17T02:00:00') for case in fixture['cases']]
    with Session(engine) as db, db.begin():
        with pytest.raises(ValueError):
            m.apply_deletions(db, media, fixture)
