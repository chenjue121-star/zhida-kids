import json
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[3]
CHECKER = ROOT / 'scripts/check-miniprogram-release.cjs'
EXPECTED_APPID = 'wx0123456789abcdef'  # Synthetic identifier, no claim of platform qualification.
KNOWN_TEST_APPID = 'wx33ab8a66217dc933'


def fixture_app(tmp_path, url):
    (tmp_path / 'pages').mkdir()
    for suffix in ('js', 'json', 'wxml'):
        (tmp_path / f'pages/home.{suffix}').write_text('{}' if suffix == 'json' else '')
    (tmp_path / 'app.json').write_text(json.dumps({'pages': ['pages/home']}))
    (tmp_path / 'project.config.json').write_text(json.dumps({
        'appid': EXPECTED_APPID,
        'setting': {'urlCheck': True}, 'packOptions': {'ignore': [{'type': 'folder', 'value': 'tests'}]}}))
    (tmp_path / 'config.js').write_text('const environments = { trial: { apiBase: ' + json.dumps(url) +
        ' }, release: { apiBase: ' + json.dumps(url) + ' }}; module.exports = { environments };')
    return tmp_path


def run_check(directory, *args, expected_appid=EXPECTED_APPID):
    identity_args = [] if expected_appid is None else ['--appid', expected_appid]
    result = subprocess.run(['node', str(CHECKER), '--root', str(directory), *identity_args, *args], capture_output=True, text=True)
    return result.returncode, json.loads(result.stdout)


def test_release_check_blocks_missing_config_and_mismatched_backend(tmp_path):
    directory = fixture_app(tmp_path, '')
    code, report = run_check(directory)
    assert code == 1 and report['status'] == 'blocked'
    assert {c['name'] for c in report['checks'] if not c['passed']} >= {'trial_api', 'release_api'}
    fixture_app_config = directory / 'config.js'
    fixture_app_config.write_text('module.exports={environments:{trial:{apiBase:"https://api.fixture.example.com/v2"},release:{apiBase:"https://api.fixture.example.com/v2"}}};')
    code, report = run_check(directory, '--api-base', 'https://other.fixture.example.com/v2')
    assert code == 1
    assert any(c['name'] == 'backend_api_match' and not c['passed'] for c in report['checks'])


def test_release_check_accepts_real_shape_and_catches_missing_page(tmp_path):
    directory = fixture_app(tmp_path, 'https://api.fixture.example.com/v2')
    code, report = run_check(directory)
    assert code == 0 and report['status'] == 'ready'
    (directory / 'pages/home.wxml').unlink()
    code, report = run_check(directory)
    assert code == 1
    assert any(c['name'] == 'page_files' and not c['passed'] for c in report['checks'])


def test_release_check_rejects_public_ip_and_secret_in_url(tmp_path):
    directory = fixture_app(tmp_path, 'https://8.8.8.8/v2')
    assert run_check(directory)[0] == 1
    (directory / 'config.js').write_text('module.exports={environments:{trial:{apiBase:"https://private:secret@api.zhida.test/v2"},release:{apiBase:"https://private:secret@api.zhida.test/v2"}}};')
    code, report = run_check(directory)
    assert code == 1 and 'secret' not in str(report)


@pytest.mark.parametrize('override', [False, None, 'true', 1, {}, []])
def test_release_check_blocks_private_override_without_domain_validation(tmp_path, override):
    directory = fixture_app(tmp_path, 'https://api.fixture.example.com/v2')
    (directory / 'project.private.config.json').write_text(json.dumps({
        'setting': {'urlCheck': override}}))

    code, report = run_check(directory)

    assert code == 1 and report['status'] == 'blocked'
    assert any(c['name'] == 'domain_validation' and not c['passed'] for c in report['checks'])


@pytest.mark.parametrize('private_config', [{}, {'setting': {}}, {'setting': {'compileHotReLoad': True}}])
def test_release_check_preserves_shared_domain_validation_without_private_override(tmp_path, private_config):
    directory = fixture_app(tmp_path, 'https://api.fixture.example.com/v2')
    (directory / 'project.private.config.json').write_text(json.dumps(private_config))

    code, report = run_check(directory)

    assert code == 0 and report['status'] == 'ready'
    assert any(c['name'] == 'domain_validation' and c['passed'] for c in report['checks'])


def test_release_check_accepts_private_domain_validation_override(tmp_path):
    directory = fixture_app(tmp_path, 'https://api.fixture.example.com/v2')
    shared_path = directory / 'project.config.json'
    shared_config = json.loads(shared_path.read_text())
    shared_config['setting']['urlCheck'] = False
    shared_path.write_text(json.dumps(shared_config))
    (directory / 'project.private.config.json').write_text(json.dumps({'setting': {'urlCheck': True}}))

    code, report = run_check(directory)

    assert code == 0 and report['status'] == 'ready'


@pytest.mark.parametrize('filename', ['project.config.json', 'project.private.config.json'])
@pytest.mark.parametrize('content', ['{', 'null', '[]', '"config"',
                                     '{"setting":null}', '{"setting":[]}', '{"setting":"config"}'])
def test_release_check_blocks_malformed_project_configs(tmp_path, filename, content):
    directory = fixture_app(tmp_path, 'https://api.fixture.example.com/v2')
    (directory / filename).write_text(content)

    code, report = run_check(directory)

    assert code == 1 and report['status'] == 'blocked'


def test_release_check_requires_explicit_identity_and_explains_qualification_limit(tmp_path):
    directory = fixture_app(tmp_path, 'https://api.fixture.example.com/v2')
    code, report = run_check(directory, expected_appid=None)
    assert code == 1 and report['status'] == 'blocked'
    assert any(c['name'] == 'formal_appid' and not c['passed'] for c in report['checks'])
    assert '不证明' in report['note'] and '备案' in report['note'] and '平台' in report['note']


@pytest.mark.parametrize('appid', ['', 'touristappid', KNOWN_TEST_APPID, 'wx0123456789abcde',
                                 'wx0123456789abcdef0', 'wx0123456789abcdeg', 'wx0123456789abcdeF',
                                 'WX0123456789abcdef', ' wx0123456789abcdef', 'synthetic-secret'])
def test_release_check_rejects_invalid_or_known_testing_expected_identity(tmp_path, appid):
    directory = fixture_app(tmp_path, 'https://api.fixture.example.com/v2')
    project = directory / 'project.config.json'
    config = json.loads(project.read_text())
    config['appid'] = appid
    project.write_text(json.dumps(config))
    code, report = run_check(directory, expected_appid=appid)
    assert code == 1 and report['status'] == 'blocked'
    assert 'synthetic-secret' not in str(report)


@pytest.mark.parametrize('appid', [None, 'touristappid', KNOWN_TEST_APPID, 'wxabcdef0123456789', 1, {}])
def test_release_check_requires_matching_project_identity(tmp_path, appid):
    directory = fixture_app(tmp_path, 'https://api.fixture.example.com/v2')
    project = directory / 'project.config.json'
    config = json.loads(project.read_text())
    config['appid'] = appid
    project.write_text(json.dumps(config))
    code, report = run_check(directory)
    assert code == 1 and report['status'] == 'blocked'
    assert any(c['name'] == 'formal_appid' and not c['passed'] for c in report['checks'])


def test_release_check_accepts_explicit_matching_identity_without_claiming_platform_ready(tmp_path):
    directory = fixture_app(tmp_path, 'https://api.fixture.example.com/v2')
    code, report = run_check(directory, '--api-base', 'https://api.fixture.example.com/v2')
    assert code == 0 and report['status'] == 'ready'
    assert any(c['name'] == 'formal_appid' and c['passed'] for c in report['checks'])
    assert '不证明' in report['note'] and '平台' in report['note']


def test_release_check_blocks_duplicate_or_missing_identity_option(tmp_path):
    directory = fixture_app(tmp_path, 'https://api.fixture.example.com/v2')
    for args in [('--appid',), ('--appid', EXPECTED_APPID, '--appid', EXPECTED_APPID)]:
        code, report = run_check(directory, *args, expected_appid=None)
        assert code == 1 and report['status'] == 'blocked'


def test_release_check_export_requires_identity_too(tmp_path):
    directory = fixture_app(tmp_path, 'https://api.fixture.example.com/v2')
    script = 'const c=require(process.argv[1]);console.log(JSON.stringify(c.inspect(process.argv[2])));'
    result = subprocess.run(['node', '-e', script, str(CHECKER), str(directory)], capture_output=True, text=True)
    report = json.loads(result.stdout)
    assert report['status'] == 'blocked'
    assert any(c['name'] == 'formal_appid' and not c['passed'] for c in report['checks'])


@pytest.mark.parametrize('identity', [KNOWN_TEST_APPID, 'wxabcdef0123456789', '', None])
def test_release_check_blocks_conflicting_local_identity(tmp_path, identity):
    directory = fixture_app(tmp_path, 'https://api.fixture.example.com/v2')
    (directory / 'project.private.config.json').write_text(json.dumps({'appid': identity}))
    code, report = run_check(directory)
    assert code == 1 and report['status'] == 'blocked'
    assert any(c['name'] == 'formal_appid' and not c['passed'] for c in report['checks'])


def test_release_check_allows_same_local_identity(tmp_path):
    directory = fixture_app(tmp_path, 'https://api.fixture.example.com/v2')
    (directory / 'project.private.config.json').write_text(json.dumps({'appid': EXPECTED_APPID}))
    assert run_check(directory)[0] == 0
