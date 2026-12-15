from datetime import datetime


def test_first_child_creates_private_family_once(client, login, auth):
    user = login('first-use-parent')
    client.app.state.clock = lambda: datetime(2026, 9, 22, 4, 0)
    body = {'nickname': '宝贝', 'age_months': 27, 'styles': ['clean_daily']}
    headers = {**auth(user), 'Idempotency-Key': 'first-child-one'}
    created = client.post('/v2/onboarding/child', headers=headers, json=body)
    assert created.status_code == 201, created.text
    result = created.json()
    assert result['child']['birthday'] is None
    assert result['child']['age_months'] == 27
    assert result['child']['age_recorded_on'] == '2026-09-22'
    assert result['child']['preference_summary']['styles'] == ['clean_daily']
    assert result['family']['city'] is None
    assert client.post('/v2/onboarding/child', headers=headers, json=body).json() == result
    assert len(client.get('/v2/families', headers=auth(user)).json()) == 1
    assert len(client.get('/v2/families/' + result['family']['id'] + '/children', headers=auth(user)).json()) == 1


def test_first_child_requires_age_and_rejects_duplicate_initial_child(client, login, auth):
    user = login('first-use-invalid')
    headers = auth(user)
    assert client.post('/v2/onboarding/child', headers=headers, json={'age_months': 84}).status_code == 422
    assert client.post('/v2/onboarding/child', headers=headers, json={'nickname': '宝贝'}).status_code == 422
    assert client.get('/v2/families', headers=headers).json() == []
    first = client.post('/v2/onboarding/child', headers=headers, json={'age_months': 0})
    assert first.status_code == 201
    second = client.post('/v2/onboarding/child', headers=headers, json={'age_months': 5})
    assert second.status_code == 409


def test_age_only_child_and_later_birthday(client, family_factory, auth):
    family, users = family_factory()
    path = '/v2/families/' + family['id'] + '/children'
    created = client.post(path, headers=auth(users[0]), json={'nickname': '小花', 'age_months': 49})
    assert created.status_code == 201, created.text
    child = created.json()
    assert child['birthday'] is None
    assert child['age_months'] == 49
    edited = client.put(path + '/' + child['id'], headers=auth(users[0]), json={
        'birthday': '2022-08-01', 'expected_version': child['version']})
    assert edited.status_code == 200, edited.text
    assert edited.json()['birthday'] == '2022-08-01'
    assert edited.json()['age_months'] is None


def test_personal_family_respects_current_role_before_first_child_and_replay(client, login, auth):
    owner, admin = auth(login('original-owner')), auth(login('second-admin'))
    path = '/v2/onboarding/child'
    payload = {'nickname': '小宝', 'age_months': 20}
    original = {**owner, 'Idempotency-Key': 'original'}
    first = client.post(path, json=payload, headers=original).json()
    root = '/v2/families/' + first['family']['id']
    invite = client.post(root + '/invitations', headers=owner, json={'role': 'editor'}).json()
    joined = client.post('/v2/invitations/accept', headers=admin, json={'token': invite['token']}).json()
    member = next(m for m in client.get(root + '/members', headers=owner).json() if m['role'] == 'admin')

    def change_role(actor, member_id, role):
        version = client.get(root, headers=actor).json()['version']
        result = client.put(root + '/members/' + member_id, headers=actor,
                            json={'expected_family_version': version, 'role': role})
        assert result.status_code == 200, result.text

    change_role(owner, joined['membership']['id'], 'admin')
    change_role(admin, member['id'], 'viewer')
    child = first['child']
    assert client.delete(root + '/children/' + child['id'], headers=admin,
                         params={'expected_version': child['version']}).status_code == 204
    assert client.post(root + '/children', headers=owner, json=payload).status_code == 403
    retry = {**owner, 'Idempotency-Key': 'next'}
    for headers in (retry, original):
        denied = client.post(path, headers=headers, json=payload)
        assert denied.status_code == 403
        assert denied.json()['error']['code'] == 'FORBIDDEN'
    assert client.get(root + '/children', headers=admin).json() == []
    change_role(admin, member['id'], 'editor')
    assert client.post(path, headers=retry, json=payload).status_code == 201
    assert len(client.get(root + '/children', headers=admin).json()) == 1
