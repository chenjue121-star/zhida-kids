from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.v2.core.config import V2Settings
from app.v2.families.models import Family, Membership
from app.v2.identity.models import User
from app.v2.main import create_app


LEGACY_APPID = 'wx33ab8a66217dc933'
NEW_APPID = 'wxcd4f2f4bde842d23'
OTHER_APPID = 'wx1111222233334444'
PROVIDER_OPENID = 'same-provider-openid'


@pytest.fixture
def app_client(engine, tmp_path):
    with ExitStack() as clients:
        def create(appid, *, mock=False, openid=PROVIDER_OPENID):
            settings = V2Settings(
                _env_file=None, database_url='sqlite://', env='test',
                jwt_secret='synthetic-app-switch-jwt-secret-unchanged',
                wechat_appid=appid, dev_wechat_mock=mock,
                privacy_enforce=False, private_storage_dir=str(tmp_path / 'media'),
            )
            provider = None if mock else lambda code: {'openid': openid, 'nickname': 'Synthetic parent'}
            return clients.enter_context(TestClient(create_app(settings, engine, provider)))

        yield create


def login(client, code='synthetic-login-code'):
    response = client.post('/v2/auth/wechat-login', json={'code': code})
    assert response.status_code == 200
    return response.json()


def headers(identity):
    return {'Authorization': 'Bearer ' + identity['token']}


def create_family(client, identity):
    response = client.post('/v2/families', headers=headers(identity), json={'name': 'Retained legacy family'})
    assert response.status_code == 201
    return response.json()


def test_new_app_does_not_reuse_legacy_openid_or_inherit_its_family(app_client, engine):
    legacy = app_client(LEGACY_APPID)
    old_identity = login(legacy)
    family = create_family(legacy, old_identity)
    with Session(engine) as db:
        old = db.get(User, int(old_identity['user']['id']))
        old_values = (old.openid, old.nickname, old.created_at, old.closed_at)

    current = app_client(NEW_APPID)
    new_identity = login(current)

    assert new_identity['user']['id'] != old_identity['user']['id']
    response = current.get('/v2/me', headers=headers(new_identity))
    assert response.status_code == 200
    assert response.json()['families'] == []
    assert response.json()['memberships'] == []
    assert current.get(f"/v2/families/{family['id']}", headers=headers(new_identity)).status_code == 404
    with Session(engine) as db:
        old = db.get(User, int(old_identity['user']['id']))
        assert (old.openid, old.nickname, old.created_at, old.closed_at) == old_values
        assert old.openid == PROVIDER_OPENID
        retained_family = db.get(Family, int(family['id']))
        assert (retained_family.created_by, retained_family.name, retained_family.version) == (
            old.id, family['name'], family['version'],
        )
        member = db.execute(select(Membership).where(Membership.family_id == int(family['id']))).scalar_one()
        assert (member.user_id, member.role, member.status) == (old.id, 'admin', 'active')
        assert db.scalar(select(func.count()).select_from(User)) == 2
        assert db.scalar(select(func.count()).select_from(Family)) == 1
        assert db.scalar(select(func.count()).select_from(Membership)) == 1
        assert db.scalar(select(func.count()).select_from(Membership).where(
            Membership.user_id == int(new_identity['user']['id']),
        )) == 0


def test_different_new_appids_do_not_share_the_same_provider_openid(app_client, engine):
    one = login(app_client(NEW_APPID))
    two = login(app_client(OTHER_APPID))

    assert one['user']['id'] != two['user']['id']
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(User)) == 2


def test_new_app_repeated_login_after_app_recreation_keeps_one_bounded_identity(app_client, engine):
    provider_openid = 'x' * 128
    one = login(app_client(NEW_APPID, openid=provider_openid))
    two = login(app_client(NEW_APPID, openid=provider_openid), code='second-synthetic-login-code')

    assert one['user'] == two['user']
    assert 'openid' not in one['user']
    with Session(engine) as db:
        stored = db.execute(select(User)).scalar_one()
        assert stored.openid != provider_openid
        assert len(stored.openid) <= User.__table__.c.openid.type.length


def test_legacy_raw_identity_family_and_existing_jwt_stay_usable(app_client, engine):
    with Session(engine) as db:
        old = User(openid=PROVIDER_OPENID, nickname='Retained synthetic parent')
        db.add(old)
        db.commit()
        old_id = old.id

    legacy = app_client(LEGACY_APPID)
    old_identity = login(legacy)
    assert old_identity['user'] == {'id': str(old_id), 'nickname': 'Retained synthetic parent'}
    family = create_family(legacy, old_identity)

    current = app_client(NEW_APPID)
    response = current.get('/v2/me', headers=headers(old_identity))
    assert response.status_code == 200
    assert response.json()['user'] == old_identity['user']
    assert [item['id'] for item in response.json()['families']] == [family['id']]
    assert login(legacy)['user'] == old_identity['user']
    assert legacy.get(f"/v2/families/{family['id']}", headers=headers(old_identity)).status_code == 200
    with Session(engine) as db:
        assert db.get(User, old_id).openid == PROVIDER_OPENID
        assert db.scalar(select(func.count()).select_from(User)) == 1


@pytest.mark.parametrize(('appid', 'mock'), [('', False), ('', True), (NEW_APPID, True)])
def test_unconfigured_and_mock_identity_lookups_keep_fixture_compatibility(app_client, engine, appid, mock):
    openid = 'dev:synthetic-login-code' if mock else PROVIDER_OPENID
    with Session(engine) as db:
        old = User(openid=openid, nickname='Existing fixture identity')
        db.add(old)
        db.commit()
        old_id = old.id

    identity = login(app_client(appid, mock=mock))

    assert identity['user'] == {'id': str(old_id), 'nickname': 'Existing fixture identity'}
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(User)) == 1
