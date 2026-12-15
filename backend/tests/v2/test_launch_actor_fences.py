"""Actor and guardian capabilities are refreshed at mutation boundaries."""
from datetime import datetime
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select

from app.v2.children.models import Child, ChildMeasurement
from app.v2.core.errors import DomainError
from app.v2.families.models import Family, Membership
from app.v2.families.schemas import FamilyCreate
from app.v2.identity.models import User
from app.v2.privacy.admin import close_account_access
from app.v2.privacy.models import PrivacyConsent
from app.v2.privacy.service import revoke_consent

NOW = datetime(2026, 10, 6, 1)


def enforce(client, user, auth, *, guardian=True):
    settings = client.app.state.settings
    for name, value in {'privacy_operator': 'Test operator', 'privacy_contact_email': 'privacy@example.invalid',
                        'privacy_enforce': True}.items():
        object.__setattr__(settings, name, value)
    response = client.post('/v2/privacy/consents', headers=auth(user), json={
        'version': settings.privacy_policy_version, 'accepted': True, 'guardian': guardian})
    assert response.status_code == 200, response.text


def change_before_lock(engine, sessions, table, action):
    fired = []
    def intercept(connection, statement, multiparams, params, options):
        if fired or getattr(statement, '_for_update_arg', None) is None:
            return
        if not any(getattr(source, 'name', None) == table for source in statement.get_final_froms()):
            return
        fired.append(True)
        with sessions() as other:
            action(other)
            other.commit()
    event.listen(engine, 'before_execute', intercept)
    return intercept, fired


@pytest.mark.parametrize('replay', [False, True])
def test_onboarding_refreshes_guardian_after_waiting_for_actor_lock(
        client, login, auth, engine, replay):
    user = login(uuid4().hex)
    enforce(client, user, auth)
    uid = int(user['user']['id'])
    payload = {'age_months': 24, 'nickname': '宝贝'}
    headers = {**auth(user), 'Idempotency-Key': uuid4().hex}
    if replay:
        assert client.post('/v2/onboarding/child', headers=headers, json=payload).status_code == 201
    def withdraw(db):
        revoke_consent(db, db.get(User, uid), client.app.state.settings, NOW)
    intercept, fired = change_before_lock(engine, client.app.state.session_factory, 'users', withdraw)
    try:
        response = client.post('/v2/onboarding/child', headers=headers, json=payload)
    finally:
        event.remove(engine, 'before_execute', intercept)
    assert fired
    assert response.status_code == 403, response.text
    assert response.json()['error']['code'] == 'PRIVACY_CONSENT_REQUIRED'
    with client.app.state.session_factory() as db:
        assert db.scalar(select(func.count()).select_from(Child)) == int(replay)
        assert db.scalar(select(func.count()).select_from(Family).where(Family.personal_owner_id == uid)) == int(replay)


def test_family_creation_refuses_account_closed_while_waiting_for_actor_lock(
        client, login, auth, engine):
    user = login(uuid4().hex)
    uid = int(user['user']['id'])
    def close(db):
        subject = db.scalar(select(User).where(User.id == uid).with_for_update())
        close_account_access(db, subject, NOW)
    intercept, fired = change_before_lock(engine, client.app.state.session_factory, 'users', close)
    try:
        response = client.post('/v2/families', headers=auth(user), json={'name': '不可创建'})
    finally:
        event.remove(engine, 'before_execute', intercept)
    assert fired
    assert response.status_code == 401, response.text
    with client.app.state.session_factory() as db:
        assert db.get(User, uid).closed_at is not None
        assert db.scalar(select(func.count()).select_from(Family).where(Family.created_by == uid)) == 0
        assert db.scalar(select(func.count()).select_from(Membership).where(Membership.user_id == uid)) == 0


def test_direct_create_family_refreshes_a_stale_closed_actor(client, login):
    from app.v2.families.service import create_family
    user = login(uuid4().hex)
    uid = int(user['user']['id'])
    with client.app.state.session_factory() as stale:
        actor = stale.get(User, uid)
        assert actor.closed_at is None
        with client.app.state.session_factory() as other:
            close_account_access(other, other.get(User, uid), NOW)
            other.commit()
        with pytest.raises(DomainError) as rejected:
            create_family(stale, actor, FamilyCreate(name='不可创建'), None)
        assert rejected.value.code == 'UNAUTHORIZED'
        stale.rollback()
    with client.app.state.session_factory() as db:
        assert db.scalar(select(func.count()).select_from(Family).where(Family.created_by == uid)) == 0


@pytest.mark.parametrize('action', ['patch', 'measure', 'archive'])
def test_every_child_mutation_requires_current_guardian_consent(
        client, family_factory, auth, action):
    family, users = family_factory()
    user = users[0]
    root = '/v2/families/' + family['id'] + '/children'
    child = client.post(root, headers=auth(user), json={'nickname': '保留姓名', 'age_months': 24}).json()
    enforce(client, user, auth, guardian=False)
    path = root + '/' + child['id']
    if action == 'patch':
        response = client.patch(path, headers=auth(user), json={'nickname': '不应保存', 'expected_version': child['version']})
    elif action == 'measure':
        response = client.post(path + '/measurements', headers=auth(user), json={'height_cm': 90, 'measured_on': '2026-01-01'})
    else:
        response = client.delete(path, headers=auth(user), params={'expected_version': child['version']})
    assert response.status_code == 403, response.text
    assert response.json()['error']['code'] == 'GUARDIAN_CONSENT_REQUIRED'
    with client.app.state.session_factory() as db:
        saved = db.get(Child, int(child['id']))
        assert saved.nickname == '保留姓名' and saved.archived_at is None and saved.version == child['version']
        assert db.scalar(select(func.count()).select_from(ChildMeasurement).where(ChildMeasurement.child_id == saved.id)) == 0


@pytest.mark.parametrize('route', ['nickname', 'consent'])
def test_actor_writes_cannot_resurrect_a_closed_account_from_cached_user(
        client, login, auth, engine, route):
    user = login(uuid4().hex)
    uid = int(user['user']['id'])
    enforce(client, user, auth)
    fired = []
    def intercept(connection, statement, multiparams, params, options):
        if fired or getattr(statement, '_for_update_arg', None) is None:
            return
        if not any(getattr(source, 'name', None) == 'users' for source in statement.get_final_froms()):
            return
        fired.append(True)
        with client.app.state.session_factory() as other:
            close_account_access(other, other.get(User, uid), NOW)
            other.commit()
    event.listen(engine, 'before_execute', intercept)
    try:
        if route == 'nickname':
            response = client.patch('/v2/me', headers=auth(user), json={'nickname': '不应复活'})
        else:
            response = client.post('/v2/privacy/consents', headers=auth(user), json={
                'version': client.app.state.settings.privacy_policy_version, 'accepted': True, 'guardian': True})
    finally:
        event.remove(engine, 'before_execute', intercept)
    assert fired, 'The mutation must serialize on its actor before writing'
    assert response.status_code == 401, response.text
    with client.app.state.session_factory() as db:
        assert db.get(User, uid).nickname == '已注销用户'
        assert not db.scalar(select(PrivacyConsent).where(PrivacyConsent.user_id == uid)).accepted
