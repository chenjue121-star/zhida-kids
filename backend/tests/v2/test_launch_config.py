import pytest
from pydantic import ValidationError

from app.v2.core.config import V2Settings


def production(**overrides):
    values = dict(_env_file=None, database_url='mysql+pymysql://user:password@db/zhida_kids_v2_prod',
        jwt_secret='launch-fixture-7af05c83bb764bea832ac4bf', env='production',
        wechat_appid='wxfixtureappid', wechat_secret='wechat-fixture-secret',
        public_api_base_url='https://api.fixture.example.com/v2', privacy_operator='测试运营方',
        privacy_contact_email='privacy@zhida.example.com', recognition_provider='disabled',
        qweather_api_host='https://fixture.qweatherapi.com', qweather_api_key='fixture-weather-key')
    values.update(overrides)
    return V2Settings(**values)


def test_development_and_test_consent_defaults_are_explicit():
    assert V2Settings(_env_file=None, database_url='sqlite://', jwt_secret='test', env='development').privacy_enforce is True
    assert V2Settings(_env_file=None, database_url='sqlite://', jwt_secret='test', env='test').privacy_enforce is False


def test_production_requires_completed_operator_and_contact():
    for missing in ('privacy_operator', 'privacy_contact_email', 'public_api_base_url'):
        with pytest.raises(ValidationError):
            production(**{missing: ''})


@pytest.mark.parametrize('url', ['http://api.zhida.test/v2', 'https://localhost/v2',
    'https://127.0.0.1/v2', 'https://192.168.1.2/v2', 'https://user:password@api.zhida.test/v2',
    'https://api.zhida.test/v2?token=secret', 'https://api.zhida.test/wrong',
    'https://api..fixture.example.com/v2', 'https://api.fixture.example.com./v2',
    'https://-api.fixture.example.com/v2', 'https://api.zhida.test/v2',
    'https://api.zhida.invalid/v2'])
def test_production_rejects_unusable_or_secret_bearing_api_address(url):
    with pytest.raises(ValidationError):
        production(public_api_base_url=url)


@pytest.mark.parametrize('overrides', [{'jwt_secret': 'short'}, {'privacy_enforce': False},
    {'wechat_secret': ''}, {'privacy_contact_email': '未定'}, {'qweather_api_key': ''},
    {'recognition_provider': 'ark', 'ark_api_key': ''},
    {'outfit_provider': 'qwen', 'qwen_api_key': ''}])
def test_production_rejects_incomplete_or_unsafe_configuration(overrides):
    with pytest.raises(ValidationError):
        production(**overrides)


def test_valid_production_configuration_enforces_privacy():
    settings = production()
    assert settings.privacy_enforce is True
    assert settings.family_recognition_daily_limit == 100
    assert settings.family_pending_recognition_limit == 50
    assert settings.family_storage_max_bytes == 512 * 1024 * 1024


@pytest.mark.parametrize('field', ['family_recognition_daily_limit', 'family_pending_recognition_limit',
    'family_storage_max_bytes', 'worker_heartbeat_ttl_seconds', 'media_gc_grace_seconds'])
def test_resource_limits_must_be_positive(field):
    with pytest.raises(ValidationError):
        V2Settings(_env_file=None, database_url='sqlite://', jwt_secret='test', **{field: 0})


def test_policy_version_fits_persisted_consent_column():
    with pytest.raises(ValidationError):
        production(privacy_policy_version='v' * 41)


@pytest.mark.parametrize('url', ['sqlite:///tmp/production.sqlite',
    'mysql+pymysql://user:password@db/zhida_kids',
    'mysql+pymysql://user:password@db/zhida_kids_v2_test',
    'mysql+pymysql://user:password@db/zhida_kids_v2_migration_test'])
def test_production_requires_isolated_mysql_business_database(url):
    with pytest.raises(ValidationError):
        production(database_url=url)


@pytest.mark.parametrize('driver', ['mysql', 'mysql+mysqldb', 'mysql+mysqlconnector', 'mysql+asyncmy'])
def test_production_rejects_database_drivers_missing_from_deployment_image(driver):
    with pytest.raises(ValidationError):
        production(database_url=f'{driver}://user:password@db/zhida_kids_v2_prod')


def test_preflight_rejects_unshipped_driver_before_database_connection():
    from app.v2.release.checks import configuration_report
    settings = production()
    settings.database_url = 'mysql://user:password@db/zhida_kids_v2_prod'
    assert configuration_report(settings)['status'] == 'blocked'


@pytest.mark.parametrize('host', ['https://', 'https://name:secret@weather.example.com',
    'https://weather.example.com?token=secret', 'https://weather..example.com'])
def test_weather_host_must_have_real_hostname_and_no_embedded_credentials(host):
    with pytest.raises(ValidationError):
        production(qweather_api_host=host)


@pytest.mark.parametrize('field', ['ark_base_url', 'qwen_base_url'])
def test_model_url_must_have_real_hostname(field):
    with pytest.raises(ValidationError):
        production(**{field: 'https://'})


def test_policy_version_can_be_accepted_exactly_as_published(client, login, auth):
    from app.v2.release.checks import configuration_report

    settings = production(privacy_policy_version=' 2026-12-15 ')
    assert configuration_report(settings)['status'] == 'ready'
    client.app.state.settings = settings
    headers = auth(login('policy-reader'))
    version = client.get('/v2/privacy/policy').json()['version']
    accepted = client.post('/v2/privacy/consents', headers=headers,
                           json={'version': version, 'accepted': True, 'guardian': True})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()['version'] == version == '2026-12-15'
    assert client.get('/v2/families', headers=headers).status_code == 200
