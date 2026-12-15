"""Static overlay invariants; these checks do not build/start Docker or MySQL.

The optional overlay uses JSON syntax, a valid YAML subset, so critical
structure can be checked with the standard library alone.
"""
from pathlib import Path
import json
import re

ROOT = Path(__file__).resolve().parents[3]
OVERLAY = ROOT / 'deploy' / 'compose.mysql.v2.yml'


def overlay():
    assert OVERLAY.is_file(), 'Optional same-host MySQL overlay is missing'
    value = json.loads(OVERLAY.read_text(encoding='utf-8'))
    assert isinstance(value, dict)
    return value


def test_mysql_is_official_84_and_not_exposed_on_host():
    config = overlay()
    mysql = config['services']['mysql']
    assert mysql['image'] == 'mysql:8.4'
    assert 'ports' not in mysql and 'network_mode' not in mysql
    assert mysql.get('networks', ['default']) == ['default']
    assert 'networks' not in config
    assert 'env_file' not in mysql  # API/provider secrets must not enter this service.


def test_root_password_only_uses_required_private_file_secret():
    config = overlay()
    mysql = config['services']['mysql']
    source = config['secrets']['mysql-root-password']['file']
    assert re.fullmatch(r'\$\{ZHIDA_MYSQL_ROOT_PASSWORD_FILE:\?[^}]+\}', source)
    assert 'absolute' in source.lower()
    assert mysql['secrets'] == ['mysql-root-password']
    assert mysql['environment']['MYSQL_ROOT_PASSWORD_FILE'] == '/run/secrets/mysql-root-password'
    assert not {'MYSQL_ROOT_PASSWORD', 'MYSQL_ALLOW_EMPTY_PASSWORD', 'MYSQL_RANDOM_ROOT_PASSWORD'} & set(mysql['environment'])


def test_database_name_is_isolated_and_runtime_users_are_not_auto_granted():
    mysql = overlay()['services']['mysql']
    assert mysql['environment']['MYSQL_DATABASE'] == 'zhida_kids_v2_production'
    assert not {'MYSQL_USER', 'MYSQL_PASSWORD', 'MYSQL_PASSWORD_FILE'} & set(mysql['environment'])
    assert set(mysql['environment']) == {'MYSQL_DATABASE', 'MYSQL_ROOT_PASSWORD_FILE'}


def test_mysql_has_independent_durable_data_and_bounded_logs():
    config = overlay()
    mysql = config['services']['mysql']
    assert mysql['volumes'] == ['mysql-v2-data:/var/lib/mysql']
    assert config['volumes'] == {'mysql-v2-data': {}}
    assert mysql['restart'] == 'unless-stopped'
    assert mysql['init'] is True
    assert mysql['logging'] == {'driver': 'json-file', 'options': {'max-size': '10m', 'max-file': '5'}}


def test_mysql_healthcheck_checks_daemon_without_credentials_or_schema_claims():
    health = overlay()['services']['mysql']['healthcheck']
    command = health['test']
    assert command[:3] == ['CMD', 'mysqladmin', '--no-defaults']
    assert 'ping' in command and '--silent' in command
    assert '--protocol=tcp' in command and '--host=127.0.0.1' in command
    assert '--connect-timeout=5' in command
    assert not any('password' in arg.lower() or 'secret' in arg.lower() or arg.startswith('-p')
                   for arg in command[2:])
    assert health['timeout'] == '10s' and health['start_period'] == '120s'
    assert health['interval'] == '30s' and health['retries'] >= 3


def test_overlay_preserves_app_settings_and_waits_for_database_daemon():
    services = overlay()['services']
    assert set(services) == {'mysql', 'api', 'worker', 'migrate'}
    for name in ('api', 'worker', 'migrate'):
        assert services[name] == {'depends_on': {'mysql': {'condition': 'service_healthy'}}}
    # The unchanged base continues owning API/worker media and env wiring.
    base = (ROOT / 'deploy' / 'compose.v2.yml').read_text(encoding='utf-8')
    assert 'private-media:/app/var/private-media' in base
    assert 'ZHIDA_ENV_FILE:?' in base
    assert '127.0.0.1:8001:8001' in base
