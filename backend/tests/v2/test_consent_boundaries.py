"""C1, C3 and C14. Only isolated storage, databases and a synthetic provider."""
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.v2.children.models import Child
from app.v2.core.errors import DomainError
from app.v2.families.models import Membership
from app.v2.identity.models import User
from app.v2.jobs.worker import RecognitionWorker
from app.v2.operations.authorization import require_current_consent
from app.v2.privacy.models import PrivacyConsent
from app.v2.privacy.schemas import ConsentInput
from app.v2.privacy.service import consent_status, record_consent, revoke_consent
from app.v2.recognition.models import RecognitionAttempt
from test_b_wardrobe_intake import child
from test_b_worker_assets import ClothesProvider
from test_launch_resource_operations import draft_item, limits, send, set_guardian
from test_member_races import mysql_sessions, setup_family

NOW = datetime(2026, 12, 15, 10)
POLICY = dict(privacy_enforce=True, privacy_operator='Test operator',
              privacy_contact_email='privacy@example.invalid', privacy_policy_version='2026-12-A')


def renew(client, headers):
    response = client.post('/v2/privacy/consents/revoke', headers=headers)
    assert response.status_code == 200 and not response.json()['accepted']
    set_guardian(client, headers, True)


@pytest.mark.parametrize('phase', ['queued', 'claimed', 'storage', 'provider', 'guardian', 'new_policy_without_guardian'])
def test_renewal_does_not_resume_old_recognition(client, family_factory, auth, tmp_path, monkeypatch, phase):
    _, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    state = client.app.state
    state.clock = lambda: NOW  # withdrawal and new grant can share a database timestamp
    limits(client, **POLICY)
    set_guardian(client, headers, True)
    assert send(client, headers, path, item['id']).json()['status'] == 'queued'
    calls = []

    class Provider(ClothesProvider):
        def recognize(self, *args):
            calls.append(1)
            if phase == 'provider' and len(calls) == 1:
                renew(client, headers)
            return super().recognize(*args)

    worker = RecognitionWorker(state.session_factory, state.storage, Provider(),
                               clock=state.clock, settings=state.settings)
    if phase == 'new_policy_without_guardian':
        state.settings.privacy_policy_version = '2026-12-B'
    if phase in ('guardian', 'new_policy_without_guardian'):
        set_guardian(client, headers, False)
        set_guardian(client, headers, True)
    if phase == 'queued':
        renew(client, headers)
    if phase == 'claimed':
        claim = worker.claim()
        assert claim
        renew(client, headers)
        worker.process(claim)
    else:
        with monkeypatch.context() as patch:
            if phase == 'storage':
                read = state.storage.get

                def read_then_renew(key):
                    image = read(key)
                    renew(client, headers)
                    return image

                patch.setattr(state.storage, 'get', read_then_renew)
            worker.run_once()
    assert len(calls) == int(phase == 'provider')
    failed = client.get(path, headers=headers).json()
    assert failed['candidates'] == [] and failed['items'][0]['status'] == 'failed'
    with state.session_factory() as db:
        attempt = db.scalars(select(RecognitionAttempt)).one()
        assert attempt.error['code'] == 'PERMISSION_REVOKED' and attempt.result is None
    # Only a fresh, explicit retry may run in the new consent period.
    retry = client.post(path + '/items/' + item['id'] + '/recognition', headers=headers)
    assert retry.status_code == 202 and retry.json()['status'] == 'queued'
    assert worker.run_once()
    assert len(client.get(path, headers=headers).json()['candidates']) == 1


def test_consent_change_during_decode_requires_fresh_upload(client, family_factory, auth, tmp_path, monkeypatch):
    from app.v2.media import router
    _, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    limits(client, **POLICY)
    set_guardian(client, headers, True)
    normalize = router.normalize_image

    def decode(*args):
        with client.app.state.session_factory.begin() as db:
            actor = db.scalars(select(User)).one()
            settings = client.app.state.settings
            revoke_consent(db, actor, settings, NOW)
            grant = ConsentInput(version=settings.privacy_policy_version, accepted=True, guardian=True)
            record_consent(db, actor, settings, grant, NOW)
        return normalize(*args)

    with monkeypatch.context() as patch:
        patch.setattr(router, 'normalize_image', decode)
        conflict = send(client, headers, path, item['id'])
        # A 403 would tell the client to purge editor drafts after a fresh grant.
        assert conflict.status_code == 409 and conflict.json()['error']['code'] == 'CONSENT_CHANGED'
    assert not list(tmp_path.rglob('*.jpg'))
    assert send(client, headers, path, item['id']).json()['status'] == 'queued'


def test_mysql_policy_version_is_exact_for_status_lock_and_unique_key(mysql_sessions):
    _, (uid,) = setup_family(mysql_sessions, ('admin',))
    settings = SimpleNamespace(env='test', **POLICY)
    old = ConsentInput(version=settings.privacy_policy_version, accepted=True, guardian=True)
    with mysql_sessions.begin() as db:
        record_consent(db, db.get(User, uid), settings, old, NOW)
    settings.privacy_policy_version = old.version.lower()
    with mysql_sessions.begin() as db:
        user = db.get(User, uid)
        assert consent_status(db, user, settings)['consent_required']
        with pytest.raises(DomainError) as denied:
            require_current_consent(db, user, settings, guardian=True)
        assert denied.value.status == 403
        with pytest.raises(DomainError) as conflict:
            record_consent(db, user, settings, old, NOW)
        assert conflict.value.status == 409
        new = old.model_copy(update={'version': settings.privacy_policy_version})
        assert record_consent(db, user, settings, new, NOW)['guardian_accepted']
        versions = db.scalars(select(PrivacyConsent.version).where(PrivacyConsent.user_id == uid))
        assert set(versions) == {old.version, new.version}


@pytest.mark.parametrize('change', ['revoke', 'guardian', 'demoted', 'removed', 'archived'])
def test_child_request_names_require_current_access_even_on_replay(client, family_factory, auth, change):
    family, (user,) = family_factory()
    h = auth(user)
    root = '/v2/families/' + family['id']
    kids = [child(client, root, h, name) for name in ['小博', '小宁']]
    limits(client, **POLICY)
    set_guardian(client, h, True)
    client.app.state.clock = lambda: NOW
    endpoint = '/v2/privacy/requests'
    bodies = [dict(kind='child_deletion', client_id='delete-' + k['id'],
                   family_id=family['id'], child_id=k['id']) for k in kids]
    created = [client.post(endpoint, headers=h, json=b).json() for b in bodies]
    assert [r.get('child_nickname') for r in created] == ['小博', '小宁']
    assert created[0]['id'] != created[1]['id']
    assert client.get(endpoint, headers=h).json() == created[::-1]
    if change == 'revoke':
        assert client.post('/v2/privacy/consents/revoke', headers=h).status_code == 200
    elif change == 'guardian':
        set_guardian(client, h, False)
    else:
        with client.app.state.session_factory.begin() as db:
            member = db.scalar(select(Membership))
            if change == 'archived':
                db.get(Child, int(kids[0]['id'])).archived_at = NOW
            elif change == 'demoted':
                member.role = 'editor'
            else:
                member.status = 'removed'
    history = client.get(endpoint, headers=h).json()
    assert len(history) == 2 and 'child_nickname' not in history[1]
    assert ('child_nickname' in history[0]) == (change == 'archived')
    replay = client.post(endpoint, headers=h, json=bodies[0]).json()
    assert replay == history[1] and replay['id'] == created[0]['id']


def test_upgrade_fences_preexisting_withdrawn_consent_without_losing_rows(tmp_path):
    from alembic import command
    from sqlalchemy import create_engine, text
    from test_migrations import config_for

    url = f"sqlite:///{tmp_path / 'upgrade.sqlite'}"
    cfg = config_for(url)
    command.upgrade(cfg, '0007_launch_operations')
    engine = create_engine(url)
    with engine.begin() as conn:
        for i in (1, 2):
            conn.execute(text("INSERT INTO users(id, openid, nickname, created_at) VALUES (:i,:name,'test',:t)"),
                         dict(i=i, name=f'user-{i}', t=NOW.isoformat()))
            conn.execute(text("INSERT INTO privacy_consents(user_id, version, accepted, guardian_accepted, revoked_at) "
                              "VALUES (:i, 'A', :active, :active, :revoked)"),
                         dict(i=i, active=i == 1, revoked=NOW.isoformat() if i == 2 else None))
    command.upgrade(cfg, 'head')
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT COUNT(*) FROM privacy_consents")) == 2
        assert [row['consent_generation'] for row in conn.execute(text("SELECT * FROM users ORDER BY id")).mappings()] == [0, 1]
    command.downgrade(cfg, '0007_launch_operations')
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT COUNT(*) FROM privacy_consents")) == 2
    engine.dispose()


def test_migration_never_resumes_a_legacy_job_without_proof_of_continuous_consent(
        client, engine, family_factory, auth, tmp_path):
    from alembic import command
    from test_migrations import config_for

    _, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    limits(client, **POLICY)
    state = client.app.state
    set_guardian(client, headers, True)
    assert send(client, headers, path, item['id']).json()['status'] == 'queued'
    renew(client, headers)
    # 0007 retained only the latest grant. Recreate that database and upgrade it.
    config = config_for('sqlite://')
    with engine.begin() as connection:
        config.attributes['connection'] = connection
        command.stamp(config, 'head')
        command.downgrade(config, '0007_launch_operations')
        command.upgrade(config, 'head')
    worker = RecognitionWorker(state.session_factory, state.storage, ClothesProvider(),
                               clock=state.clock, settings=state.settings)
    assert worker.claim() is None
    assert client.get(path, headers=headers).json()['items'][0]['status'] == 'failed'
