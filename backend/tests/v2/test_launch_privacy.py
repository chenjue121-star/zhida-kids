"""Release privacy contract; all tests use the isolated in-memory v2 database."""
from __future__ import annotations

import pytest

VERSION = '2026-10-06'


@pytest.fixture
def enforced(client):
    settings = client.app.state.settings
    for name, value in {'privacy_policy_version': VERSION, 'privacy_operator': '测试运营主体',
                        'privacy_contact_email': 'privacy@example.invalid', 'privacy_enforce': True}.items():
        object.__setattr__(settings, name, value)
    return client


def accept(client, auth, user, guardian=False):
    response = client.post('/v2/privacy/consents', headers=auth(user),
                           json={'version': VERSION, 'accepted': True, 'guardian': guardian})
    assert response.status_code == 200, response.text
    return response.json()


def test_policy_public_and_identity_edit(client, login, auth):
    policy = client.get('/v2/privacy/policy')
    assert policy.status_code == 200
    assert set(policy.json()) == {'version', 'operator', 'contact_email', 'ready', 'sections'}
    assert policy.json()['version'] == '2026-10-07'
    assert policy.json()['ready'] is False
    text = ''.join(section['body'] for section in policy.json()['sections'])
    assert all(word in text for word in ['儿童', '共享', '位置', '天气', '衣物', '识别', '孩子照片', '撤回', '申请'])
    user = login('nickname-editor')
    result = client.patch('/v2/me', headers=auth(user), json={'nickname': '  小乐家长  '})
    assert result.status_code == 200
    assert result.json() == {'id': user['user']['id'], 'nickname': '小乐家长'}
    assert client.get('/v2/me', headers=auth(user)).json()['user']['nickname'] == '小乐家长'
    for nickname in ['', '   ', 'x' * 81]:
        assert client.patch('/v2/me', headers=auth(user), json={'nickname': nickname}).status_code == 422
    assert client.patch('/v2/me', headers=auth(user), json={'nickname': '新名', 'openid': 'other'}).status_code == 422
    assert client.put('/v2/me', headers=auth(user), json={'nickname': '小程序家长'}).json()['nickname'] == '小程序家长'


def test_consent_version_guardian_and_revoke_cut_off_old_session(enforced, login, auth):
    user = login('privacy-parent')
    headers = auth(user)
    status = enforced.get('/v2/privacy/status', headers=headers)
    assert status.status_code == 200
    assert status.json() == {'version': VERSION, 'accepted': False, 'guardian_accepted': False,
                             'consent_required': True, 'accepted_at': None}
    assert enforced.post('/v2/families', headers=headers, json={'name': '家'}).status_code == 403
    assert enforced.post('/v2/privacy/consents', headers=headers,
                         json={'version': 'old', 'accepted': True, 'guardian': True}).status_code == 409
    for payload in [{'version': VERSION, 'accepted': False, 'guardian': True},
                    {'version': VERSION, 'accepted': True, 'guardian': 'true'}]:
        assert enforced.post('/v2/privacy/consents', headers=headers, json=payload).status_code == 422
    accepted = accept(enforced, auth, user)
    assert accepted['accepted'] is True and accepted['guardian_accepted'] is False
    assert accepted['accepted_at']
    family = enforced.post('/v2/families', headers=headers, json={'name': '家'}).json()
    child_url = f"/v2/families/{family['id']}/children"
    assert enforced.post(child_url, headers=headers, json={'nickname': '宝贝', 'age_months': 24}).status_code == 403
    assert enforced.post('/v2/onboarding/child', headers=headers, json={'age_months': 24}).status_code == 403
    accept(enforced, auth, user, guardian=True)
    assert enforced.post(child_url, headers=headers, json={'nickname': '宝贝', 'age_months': 24}).status_code == 201
    assert enforced.post('/v2/privacy/consents/revoke', headers=headers).status_code == 200
    assert enforced.get(child_url, headers=headers).status_code == 403
    assert enforced.get('/v2/families', headers=headers).status_code == 403
    me = enforced.get('/v2/me', headers=headers).json()
    assert me == {'user': user['user'], 'families': [], 'memberships': []}
    assert enforced.get('/v2/privacy/status', headers=headers).json()['accepted'] is False
    assert enforced.get('/v2/privacy/requests', headers=headers).status_code == 200
    accept(enforced, auth, user, guardian=True)
    assert enforced.get(child_url, headers=headers).status_code == 200
    object.__setattr__(enforced.app.state.settings, 'privacy_policy_version', '2026-10-07')
    assert enforced.get(child_url, headers=headers).status_code == 403


def test_requests_owned_idempotent_and_revoke_does_not_remove_data(enforced, login, auth):
    one, other = login('requester'), login('unrelated')
    payload = {'kind': 'account_deletion', 'reason': '不再使用', 'client_id': 'deletion-1'}
    response = enforced.post('/v2/privacy/requests', headers=auth(one), json=payload)
    assert response.status_code == 201
    result = response.json()
    assert result['kind'] == 'account_deletion' and result['status'] == 'pending'
    assert result['message'] and result['created_at']
    replay = enforced.post('/v2/privacy/requests', headers=auth(one), json=payload)
    assert replay.status_code == 201 and replay.json() == result
    changed = enforced.post('/v2/privacy/requests', headers=auth(one), json={**payload, 'reason': '改了理由'})
    assert changed.status_code == 409
    assert enforced.get('/v2/privacy/requests', headers=auth(one)).json() == [result]
    assert enforced.get('/v2/privacy/requests', headers=auth(other)).json() == []
    # Each account owns its key namespace, and pending does not disable login.
    assert enforced.post('/v2/privacy/requests', headers=auth(other), json=payload).status_code == 201
    assert enforced.get('/v2/me', headers=auth(one)).status_code == 200
    assert enforced.get('/v2/privacy/status').status_code == 401


def test_child_deletion_requires_current_family_admin(client, family_factory, auth):
    family, users = family_factory(('admin', 'editor', 'viewer'))
    child = client.post(f"/v2/families/{family['id']}/children", headers=auth(users[0]),
                        json={'nickname': '宝贝', 'age_months': 24}).json()
    payload = {'kind': 'child_deletion', 'family_id': family['id'], 'child_id': child['id'], 'client_id': 'child-delete'}
    for user in users[1:]:
        assert client.post('/v2/privacy/requests', headers=auth(user), json=payload).status_code == 403
    response = client.post('/v2/privacy/requests', headers=auth(users[0]), json=payload)
    assert response.status_code == 201 and response.json()['status'] == 'pending'
    assert client.get(f"/v2/families/{family['id']}/children", headers=auth(users[0])).json()[0]['id'] == child['id']
    mismatch = {**payload, 'family_id': '9999', 'client_id': 'mismatch'}
    assert client.post('/v2/privacy/requests', headers=auth(users[0]), json=mismatch).status_code == 404
    for invalid in [{'kind': 'child_deletion', 'client_id': 'no-child'},
                    {'kind': 'account_deletion', 'family_id': family['id'], 'client_id': 'scope'},
                    {'kind': 'feedback', 'client_id': 'empty-feedback'},
                    {'kind': 'feedback', 'client_id': 'x' * 129, 'reason': '建议'}]:
        assert client.post('/v2/privacy/requests', headers=auth(users[0]), json=invalid).status_code == 422


def test_management_flow_deactivation_preserves_shared_data_and_requires_cleanup_evidence(client, family_factory, auth, engine):
    from pathlib import Path
    assert (Path(__file__).resolve().parents[2] / 'scripts' / 'privacy_requests.py').is_file()
    from app.v2.core.clock import utcnow
    from app.v2.core.database import session_factory
    from app.v2.core.errors import DomainError
    from app.v2.identity.models import User
    from app.v2.children.models import Child
    from app.v2.families.models import Membership
    from app.v2.privacy.admin import manage_request, inspect_request
    from app.v2.privacy.models import PrivacyRequest, PrivacyRequestEvent
    from sqlalchemy import select

    family, users = family_factory(('admin', 'editor'))
    child = client.post(f"/v2/families/{family['id']}/children", headers=auth(users[0]),
                        json={'nickname': '仍共享的孩子', 'age_months': 36}).json()
    row = client.post('/v2/privacy/requests', headers=auth(users[0]),
                      json={'kind': 'account_deletion', 'client_id': 'close-account'}).json()
    with session_factory(engine)() as db:
        manage_request(db, int(row['id']), 'approve', 'operator-a', '身份已核验', now=utcnow())
        db.commit()
        with pytest.raises(DomainError) as error:
            manage_request(db, int(row['id']), 'begin', 'operator-a', '关闭访问', now=utcnow())
        assert error.value.code == 'LAST_ADMIN'
        db.rollback()
    # Promote the remaining member through the supported API before closing.
    latest = client.get(f"/v2/families/{family['id']}", headers=auth(users[0])).json()
    members = client.get(f"/v2/families/{family['id']}/members", headers=auth(users[0])).json()
    member = next(m for m in members if m['user_id'] == users[1]['user']['id'])
    assert client.patch(f"/v2/families/{family['id']}/members/{member['id']}", headers=auth(users[0]),
                        json={'role': 'admin', 'expected_family_version': latest['version']}).status_code == 200
    with session_factory(engine)() as db:
        report = inspect_request(db, int(row['id']))
        assert report['request']['status'] == 'approved'
        assert report['shared_data_policy'] and report['manual_cleanup']
        manage_request(db, int(row['id']), 'begin', 'operator-a', '关闭访问', now=utcnow())
        db.commit()
        subject = db.get(User, int(users[0]['user']['id']))
        assert subject.closed_at is not None and subject.nickname == '已注销用户'
        assert subject.openid != users[0]['user']['nickname']
        assert db.get(Child, int(child['id'])).nickname == '仍共享的孩子'
        assert db.scalar(select(Membership).where(Membership.user_id == subject.id)).status == 'removed'
        with pytest.raises(DomainError) as error:
            manage_request(db, int(row['id']), 'complete', 'operator-a', '已处理', now=utcnow())
        assert error.value.code == 'CLEANUP_EVIDENCE_REQUIRED'
        db.rollback()
        assert db.get(PrivacyRequest, int(row['id'])).status == 'processing'
        evidence = {name: 'ticket-1:已核验并记录处理范围' for name in ('database', 'storage', 'backups', 'shared_boundary', 'verified_by')}
        manage_request(db, int(row['id']), 'complete', 'operator-a', '已注销；保留家庭共享衣物及其他成员历史记录',
                       evidence=evidence, now=utcnow())
        db.commit()
        assert db.get(PrivacyRequest, int(row['id'])).status == 'completed'
        assert len(list(db.scalars(select(PrivacyRequestEvent)))) == 3
    assert client.get('/v2/me', headers=auth(users[0])).status_code == 401
    assert client.get(f"/v2/families/{family['id']}/children", headers=auth(users[1])).status_code == 200


def test_child_processing_is_archive_not_completion_and_revalidates_admin(client, family_factory, auth, engine):
    from pathlib import Path
    assert (Path(__file__).resolve().parents[2] / 'scripts' / 'privacy_requests.py').is_file()
    from app.v2.core.database import session_factory
    from app.v2.core.errors import DomainError
    from app.v2.privacy.admin import manage_request
    family, users = family_factory(('admin', 'editor'))
    child = client.post(f"/v2/families/{family['id']}/children", headers=auth(users[0]),
                        json={'nickname': '孩子', 'age_months': 24}).json()
    response = client.post('/v2/privacy/requests', headers=auth(users[0]),
                           json={'kind': 'child_deletion', 'family_id': family['id'],
                                 'child_id': child['id'], 'client_id': 'erase-child'})
    request_id = int(response.json()['id'])
    with session_factory(engine)() as db:
        manage_request(db, request_id, 'approve', 'operator-a', '核实监护权', now=client.app.state.clock())
        manage_request(db, request_id, 'begin', 'operator-a', '归档并转人工清理', now=client.app.state.clock())
        db.commit()
        with pytest.raises(DomainError) as error:
            manage_request(db, request_id, 'complete', 'operator-a', '仅归档', now=client.app.state.clock())
        assert error.value.code == 'CLEANUP_EVIDENCE_REQUIRED'
    assert client.get(f"/v2/families/{family['id']}/children", headers=auth(users[1])).json() == []
    assert client.get('/v2/privacy/requests', headers=auth(users[0])).json()[0]['status'] == 'processing'
