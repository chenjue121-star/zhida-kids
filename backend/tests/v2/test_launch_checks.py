import logging

from app.v2.core.config import V2Settings


def test_release_configuration_report_lists_missing_fields_without_secrets():
    from app.v2.release.checks import configuration_report
    settings = V2Settings(_env_file=None, database_url='sqlite://',
        jwt_secret='private-value-that-must-never-appear', env='development')
    report = configuration_report(settings)
    assert report['status'] == 'blocked'
    failed = {item['name'] for item in report['checks'] if not item['passed']}
    assert {'production_environment', 'public_api', 'privacy_operator', 'privacy_contact',
            'wechat', 'weather'} <= failed
    assert 'private-value-that-must-never-appear' not in str(report)


def test_release_configuration_report_validates_actual_production_values():
    from app.v2.release.checks import configuration_report
    from test_launch_config import production
    assert configuration_report(production())['status'] == 'ready'


def test_privacy_sensitive_request_values_are_not_in_request_log(client, caplog):
    caplog.set_level(logging.INFO, logger='zhida.http')
    response = client.get('/v2/families/12345?token=do-not-log-this')
    assert response.status_code == 401
    records = [record.getMessage() for record in caplog.records if record.name == 'zhida.http']
    assert records
    assert '/v2/families/{fid}' in records[-1]
    assert 'do-not-log-this' not in str(records)
    assert '12345' not in str(records)


def test_operational_readiness_does_not_disclose_metrics(client, monkeypatch):
    from app.v2.operations import service
    monkeypatch.setattr(service, 'runtime_status', lambda *args, **kwargs: {
        'status': 'not_ready', 'storage_writable': True, 'worker_available': False,
        'queue': {'queued': 5, 'running': 1, 'oldest_queued_age_seconds': 321}})
    response = client.get('/ops/ready')
    assert response.status_code == 503
    assert response.json() == {'status': 'not_ready'}


def test_operational_readiness_rejects_unmigrated_database(client, monkeypatch):
    from app.v2.operations import service
    monkeypatch.setattr(service, 'runtime_status', lambda *args, **kwargs: {'status': 'ready'})
    assert client.get('/ops/ready').status_code == 503


def test_worker_only_runtime_cli_combination_is_safe(tmp_path, monkeypatch, capsys):
    import os
    import runpy
    from pathlib import Path
    from app.v2.release import checks
    for name in list(os.environ):
        if name.startswith('V2_'):
            monkeypatch.delenv(name)
    config = tmp_path / 'safe.env'
    config.write_text('V2_DATABASE_URL=sqlite://\nV2_JWT_SECRET=fixture\n')
    monkeypatch.setattr(checks, 'runtime_report', lambda settings: {'status': 'ready'})
    main = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'scripts/launch_check.py'))['main']
    assert main(['--env-file', str(config), '--worker-only', '--runtime']) == 0
    assert 'ready' in capsys.readouterr().out


def test_policy_names_enabled_services_and_disabled_external_processing():
    from app.v2.privacy.policy import policy
    settings = V2Settings(_env_file=None, database_url='sqlite://', jwt_secret='fixture',
        recognition_provider='ark', outfit_provider='qwen')
    body = ''.join(section['body'] for section in policy(settings)['sections'])
    assert '火山引擎 Ark' in body and '阿里云百炼' in body and '和风天气' in body
    assert '不向搭配服务发送孩子昵称' in body
    settings.recognition_provider = settings.outfit_provider = 'disabled'
    body = ''.join(section['body'] for section in policy(settings)['sections'])
    assert '当前未启用第三方识别' in body
    assert '当前未启用第三方搭配' in body


def test_production_unexpected_error_does_not_escape_as_sensitive_traceback(client, caplog):
    client.app.state.settings.env = 'production'
    @client.app.get('/fixture/unexpected')
    def broken():
        raise RuntimeError('fixture-private-sql-payload')
    caplog.set_level(logging.INFO, logger='zhida.http')
    response = client.get('/fixture/unexpected')
    assert response.status_code == 500
    assert response.json()['error']['code'] == 'INTERNAL_ERROR'
    assert response.headers['X-Request-ID']
    assert 'fixture-private-sql-payload' not in response.text + caplog.text


def test_empty_production_template_lists_missing_fields(tmp_path, monkeypatch, capsys):
    import json
    import os
    import runpy
    from pathlib import Path
    for name in list(os.environ):
        if name.startswith('V2_'):
            monkeypatch.delenv(name)
    template = tmp_path / 'empty.env'
    template.write_text('V2_ENV=production\nV2_DATABASE_URL=\nV2_JWT_SECRET=\n')
    main = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'scripts/launch_check.py'))['main']
    assert main(['--env-file', str(template)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert {'V2_DATABASE_URL', 'V2_JWT_SECRET', 'V2_PUBLIC_API_BASE_URL',
            'V2_PRIVACY_OPERATOR', 'V2_PRIVACY_CONTACT_EMAIL'} <= set(report['missing'])


def test_runtime_report_controls_engine_construction_failure_without_private_details(monkeypatch):
    from types import SimpleNamespace
    from app.v2.core import database
    from app.v2.release.checks import runtime_report

    def broken_engine(url):
        raise RuntimeError('synthetic-private-sentinel')

    monkeypatch.setattr(database, 'build_engine', broken_engine)
    report = runtime_report(SimpleNamespace(database_url='synthetic-invalid-driver://'))
    assert report['status'] == 'not_ready'
    assert report['database_migrated'] is False
    assert 'synthetic-private-sentinel' not in str(report)


def test_cli_style_configuration_report_checks_public_supplier_hosts():
    from test_launch_config import production
    from app.v2.release.checks import configuration_report
    settings = production(env='development', qweather_api_host='https://weather.local')
    settings.env = 'production'
    assert configuration_report(settings)['status'] == 'blocked'
