"""Synthetic credentials only; never reads a real env or production path."""
from contextlib import contextmanager
import getpass
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import warnings

import pytest
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / 'backend/scripts/prepare_production_v2.py'


@pytest.fixture
def tool():
    if not SCRIPT.is_file():
        pytest.skip('Missing tool is covered by test_private_operator_tool_exists')
    spec = importlib.util.spec_from_file_location('private_input_under_test', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_private_operator_tool_exists():
    assert SCRIPT.is_file(), 'The private, operator-run configuration tool is missing'


@pytest.fixture
def inputs(tool):
    return tool.PrivateInputs('合成人名', 'https://synthetic.qweatherapi.com',
                              "synthetic-wechat'# $LITERAL=\"key",
                              'synthetic-weather-key', 'synthetic-ark-key')


@contextmanager
def directory(tool, tmp_path):
    # The helper permits ownership injection for unit tests. The CLI has no override.
    target = tmp_path.resolve() / 'private'
    with tool.open_private_directory(target, owner_uid=os.geteuid()) as value:
        yield target, value


class TTY(io.StringIO):
    def isatty(self):
        return True


def cli_fixture(tool, monkeypatch, tmp_path, answers):
    target = tmp_path.resolve() / 'private'
    original_open = tool.open_private_directory
    monkeypatch.setattr(tool, 'CONFIG_DIRECTORY', target)
    monkeypatch.setattr(tool.os, 'geteuid', lambda: 0)
    owner = os.stat(tmp_path).st_uid
    monkeypatch.setattr(tool, 'open_private_directory',
                        lambda path: original_open(path, owner_uid=owner))
    monkeypatch.setattr(tool.sys, 'stdin', TTY())
    monkeypatch.setattr(tool.sys, 'stderr', TTY())
    monkeypatch.setattr(tool.sys, 'stdout', io.StringIO())
    pending = iter(answers)
    monkeypatch.setattr(tool.getpass, 'getpass', lambda *args, **kwargs: next(pending))
    return target


def test_artifacts_roundtrip_and_separate_credentials(tool, inputs, monkeypatch):
    requested = []
    original = tool.secrets.token_urlsafe
    def token(size):
        requested.append(size)
        return original(size)
    monkeypatch.setattr(tool.secrets, 'token_urlsafe', token)
    artifacts = tool.build_artifacts(inputs)
    assert set(artifacts) == {'production.env', 'migration.env', 'mysql-root-password', 'mysql-bootstrap.sql'}
    production = dotenv_values(stream=io.StringIO(artifacts['production.env']))
    migration = dotenv_values(stream=io.StringIO(artifacts['migration.env']))
    assert production['V2_WECHAT_SECRET'] == inputs.wechat_secret
    assert production['V2_PRIVACY_OPERATOR'] == inputs.operator
    assert production['V2_PRIVACY_CONTACT_EMAIL'] == '121120527@qq.com'
    assert production['V2_PUBLIC_API_BASE_URL'] == 'https://api.zhidakids.cn/v2'
    project = json.loads((ROOT / 'miniprogram-v2/project.config.json').read_text())
    assert production['V2_WECHAT_APPID'] == migration['V2_WECHAT_APPID'] == project['appid'] == 'wxcd4f2f4bde842d23'
    assert production['V2_PRIVACY_POLICY_VERSION'] == '2026-10-07'
    assert production['V2_RECOGNITION_PROVIDER'] == 'ark'
    assert production['V2_OUTFIT_PROVIDER'] == 'disabled'
    assert production['V2_ARK_API_KEY'] == inputs.ark_key
    assert production['V2_QWEATHER_API_KEY'] == inputs.weather_key
    assert production['V2_QWEATHER_API_HOST'] == inputs.weather_host
    assert production['V2_PRIVATE_STORAGE_DIR'] == '/app/var/private-media'
    assert {k: v for k, v in production.items() if k != 'V2_DATABASE_URL'} == {
        k: v for k, v in migration.items() if k != 'V2_DATABASE_URL'}
    password_pattern = r'([A-Za-z0-9_-]{64,})'
    runtime_password = re.fullmatch(
        r'mysql\+pymysql://zhida_runtime:' + password_pattern +
        r'@mysql:3306/zhida_kids_v2_production\?charset=utf8mb4', production['V2_DATABASE_URL']).group(1)
    migration_password = re.fullmatch(
        r'mysql\+pymysql://zhida_migration:' + password_pattern +
        r'@mysql:3306/zhida_kids_v2_production\?charset=utf8mb4', migration['V2_DATABASE_URL']).group(1)
    credentials = {runtime_password, migration_password, artifacts['mysql-root-password'].strip(),
                   production['V2_JWT_SECRET']}
    assert len(credentials) == 4 and all(re.fullmatch(password_pattern, value) for value in credentials)
    assert requested == [48] * 4
    sql = artifacts['mysql-bootstrap.sql']
    assert "IDENTIFIED BY '" + migration_password + "'" in sql
    assert "IDENTIFIED BY '" + runtime_password + "'" in sql
    assert 'CHARACTER SET utf8mb4 COLLATE utf8mb4_bin' in sql
    assert 'ALTER DATABASE zhida_kids_v2_production' in sql
    assert 'GRANT SELECT, INSERT, UPDATE, DELETE\n  ON zhida_kids_v2_production.*' in sql
    assert 'CREATE, ALTER, INDEX, DROP, REFERENCES' in sql
    assert 'DROP DATABASE' not in sql and 'DROP USER' not in sql and 'ALTER USER' not in sql
    assert '*.*' not in sql and 'WITH GRANT OPTION' not in sql and 'IF NOT EXISTS \'zhida_' not in sql
    assert all(value not in sql for value in (inputs.wechat_secret, inputs.weather_key, inputs.ark_key))
    assert inputs.wechat_secret not in repr(inputs)


def test_nonsecret_defaults_follow_the_reviewed_template(tool, inputs):
    current = dotenv_values(ROOT / 'deploy/.env.production.example')
    generated = dotenv_values(stream=io.StringIO(tool.build_artifacts(inputs)['production.env']))
    supplied = {'V2_DATABASE_URL', 'V2_JWT_SECRET', 'V2_PRIVACY_OPERATOR', 'V2_PRIVACY_CONTACT_EMAIL',
                'V2_PRIVACY_POLICY_VERSION', 'V2_WECHAT_SECRET', 'V2_QWEATHER_API_HOST',
                'V2_QWEATHER_API_KEY', 'V2_ARK_API_KEY'}
    assert set(generated) == set(current)
    assert {k: v for k, v in generated.items() if k not in supplied} == {
        k: v for k, v in current.items() if k not in supplied}


@pytest.mark.parametrize('value', ['synthetic\\backslash"#=key', 'synthetic\\\\path\\'])
def test_backslash_credentials_roundtrip_without_variable_expansion(tool, inputs, value):
    inputs.wechat_secret = value
    artifacts = tool.build_artifacts(inputs)
    values = dotenv_values(stream=io.StringIO(artifacts['production.env']))
    assert values['V2_WECHAT_SECRET'] == value


@pytest.mark.parametrize('field', ['operator', 'wechat_secret', 'weather_key', 'ark_key'])
def test_ambiguous_backslash_dollar_rejected_before_randomness(tool, inputs, monkeypatch, field):
    value = "synthetic-wechat'\\# $LITERAL=\"key"
    setattr(inputs, field, value)
    monkeypatch.setattr(tool.secrets, 'token_urlsafe', lambda size: pytest.fail('Generated before validation'))
    with pytest.raises(tool.ConfigurationError) as error:
        tool.build_artifacts(inputs)
    assert value not in str(error.value)


@pytest.mark.parametrize('name', ['', '个人', '企业', '公司', '个体', '未定', '待配置', 'YOUR_OPERATOR',
                                  ' 个人 ', '${NAME}', '合成\n人名', '合成\u202e人名', '合成' * 41])
def test_rejects_operator_type_or_placeholder(tool, inputs, name):
    inputs.operator = name
    with pytest.raises(tool.ConfigurationError):
        tool.build_artifacts(inputs)


@pytest.mark.parametrize('name', ['王', '张三', 'Li', ' 王 '])
def test_operator_name_is_supplied_by_human_without_spelling_inference(tool, inputs, name):
    inputs.operator = name
    values = dotenv_values(stream=io.StringIO(tool.build_artifacts(inputs)['production.env']))
    assert values['V2_PRIVACY_OPERATOR'] == name.strip()


@pytest.mark.parametrize('host', ['', 'http://synthetic.qweatherapi.com', 'https://localhost',
    'https://127.0.0.1', 'https://[::1]', 'https://private.local', 'https://api.test',
    'https://api.internal', 'https://-bad.com', 'https://user:pass@api.qweatherapi.com',
    'https://api.qweatherapi.com/path', 'https://api.qweatherapi.com?secret=x',
    'https://api.qweatherapi.com#x', 'https://api.qweatherapi.com:8443',
    'https://api.qweatherapi.com\n', 'https://${WEATHER_HOST}', 'https://api.qweatherapi.com\\evil'])
def test_rejects_nonpublic_or_malformed_weather_host(tool, inputs, host):
    inputs.weather_host = host
    with pytest.raises(tool.ConfigurationError):
        tool.build_artifacts(inputs)


@pytest.mark.parametrize('field', ['wechat_secret', 'weather_key', 'ark_key'])
@pytest.mark.parametrize('value', ['', ' ', 'YOUR_API_KEY', 'changeme', 'synthetic\nsecret',
                                   'synthetic\rsecret', 'synthetic\0secret', 'synthetic\tsecret',
                                   'synthetic\u202esecret', '${SECRET}', 'synthetic${SECRET}'])
def test_rejects_empty_placeholder_control_and_interpolated_keys(tool, inputs, field, value):
    setattr(inputs, field, value)
    with pytest.raises(tool.ConfigurationError) as error:
        tool.build_artifacts(inputs)
    assert value not in str(error.value) or not value.strip()


def test_random_generation_refuses_shared_or_weak_credentials(tool, inputs, monkeypatch):
    monkeypatch.setattr(tool.secrets, 'token_urlsafe', lambda size: 'A' * 64)
    with pytest.raises(tool.ConfigurationError):
        tool.build_artifacts(inputs)


def test_publishes_private_files_with_no_existing_overwrite(tool, inputs, tmp_path):
    with directory(tool, tmp_path) as (target, private):
        artifacts = tool.build_artifacts(inputs)
        tool.publish_artifacts(private, artifacts)
        assert stat.S_IMODE(target.stat().st_mode) == 0o700
        assert {p.name for p in target.iterdir()} == set(artifacts)
        for name, body in artifacts.items():
            created = target / name
            assert created.read_text(encoding='utf-8') == body
            assert stat.S_IMODE(created.stat().st_mode) == 0o600
            assert created.stat().st_nlink == 1
        with pytest.raises(tool.ConfigurationError):
            tool.publish_artifacts(private, artifacts)
        assert (target / 'production.env').read_text() == artifacts['production.env']


@pytest.mark.parametrize('kind', ['file', 'symlink', 'hardlink', 'fifo'])
def test_refuses_existing_target_before_input_or_randomness(tool, monkeypatch, tmp_path, kind):
    target = cli_fixture(tool, monkeypatch, tmp_path, [])
    target.mkdir(mode=0o700)
    foreign = tmp_path / 'foreign'
    foreign.write_text('FOREIGN_FILE_NOT_A_SECRET')
    existing = target / 'production.env'
    if kind == 'file':
        existing.write_text('EXISTING_SYNTHETIC_FILE')
    elif kind == 'symlink':
        existing.symlink_to(foreign)
    elif kind == 'hardlink':
        os.link(foreign, existing)
    else:
        os.mkfifo(existing)
    monkeypatch.setattr(tool.getpass, 'getpass', lambda *args, **kwargs: pytest.fail('Prompted before refusing'))
    monkeypatch.setattr(tool.secrets, 'token_urlsafe', lambda *args: pytest.fail('Generated before refusing'))
    assert tool.main([]) == 1
    assert existing.lstat() and foreign.read_text() == 'FOREIGN_FILE_NOT_A_SECRET'
    assert {p.name for p in target.iterdir()} == {'production.env'}


@pytest.mark.parametrize('placement', ['parent', 'directory'])
def test_refuses_symlink_at_any_directory_level(tool, tmp_path, placement):
    real = tmp_path / 'real'
    real.mkdir(mode=0o700)
    link = tmp_path / 'link'
    link.symlink_to(real, target_is_directory=True)
    path = link / 'private' if placement == 'parent' else link
    with pytest.raises(tool.ConfigurationError):
        with tool.open_private_directory(path.resolve().parent / path.name if placement == 'directory' else path,
                                         owner_uid=os.geteuid()):
            pass


@pytest.mark.parametrize('placement,mode', [('parent', 0o777), ('parent', 0o770),
                                            ('directory', 0o755), ('directory', 0o710)])
def test_refuses_unprotected_directory_permissions(tool, tmp_path, placement, mode):
    parent = tmp_path / 'parent'
    parent.mkdir(mode=0o700)
    target = parent / 'private'
    if placement == 'directory':
        target.mkdir(mode=mode)
        target.chmod(mode)
    else:
        parent.chmod(mode)
    with pytest.raises(tool.ConfigurationError):
        with tool.open_private_directory(target.resolve(), owner_uid=os.geteuid()):
            pass


def test_directory_owner_must_match_root_or_injected_test_owner(tool, tmp_path):
    with pytest.raises(tool.ConfigurationError):
        with tool.open_private_directory(tmp_path.resolve() / 'private', owner_uid=987654):
            pass


def test_partial_write_failure_cleans_only_new_files_and_hides_error(tool, inputs, monkeypatch, tmp_path):
    target = cli_fixture(tool, monkeypatch, tmp_path, [inputs.operator, inputs.weather_host,
        inputs.wechat_secret, inputs.weather_key, inputs.ark_key])
    target.mkdir(mode=0o700)
    (target / 'unrelated.txt').write_text('KEEP_FOREIGN')
    original_write = tool.os.write
    calls = 0
    def fail_later(fd, value):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError('SYNTHETIC_EXCEPTION_WITH_SECRET_' + inputs.ark_key)
        return original_write(fd, value)
    monkeypatch.setattr(tool.os, 'write', fail_later)
    assert tool.main([]) == 1
    assert {p.name for p in target.iterdir()} == {'unrelated.txt'}
    output = tool.sys.stdout.getvalue() + tool.sys.stderr.getvalue()
    assert inputs.ark_key not in output and 'SYNTHETIC_EXCEPTION' not in output


def test_exclusive_publish_race_never_overwrites_foreign_final(tool, inputs, tmp_path, monkeypatch):
    with directory(tool, tmp_path) as (target, private):
        original_link = tool.os.link
        def racing_link(source, destination, **kwargs):
            if destination == 'production.env':
                (target / destination).write_text('FOREIGN_RACE')
            return original_link(source, destination, **kwargs)
        monkeypatch.setattr(tool.os, 'link', racing_link)
        with pytest.raises(tool.ConfigurationError):
            tool.publish_artifacts(private, tool.build_artifacts(inputs))
        assert {p.name for p in target.iterdir()} == {'production.env'}
        assert (target / 'production.env').read_text() == 'FOREIGN_RACE'


def test_cleanup_does_not_remove_replaced_inode(tool, inputs, tmp_path, monkeypatch):
    with directory(tool, tmp_path) as (target, private):
        original_link = tool.os.link
        count = 0
        def replace_then_fail(source, destination, **kwargs):
            nonlocal count
            count += 1
            if count == 2:
                previous = target / 'production.env'
                previous.rename(target / 'moved-own-file')
                previous.write_text('FOREIGN_REPLACEMENT')
                raise OSError('SYNTHETIC_FAILURE')
            return original_link(source, destination, **kwargs)
        monkeypatch.setattr(tool.os, 'link', replace_then_fail)
        with pytest.raises(tool.ConfigurationError):
            tool.publish_artifacts(private, tool.build_artifacts(inputs))
        assert (target / 'production.env').read_text() == 'FOREIGN_REPLACEMENT'
        assert {p.name for p in target.iterdir()} == {'production.env', 'moved-own-file'}


def test_rejects_directory_identity_drift_and_preserves_replacement(tool, inputs, tmp_path, monkeypatch):
    with directory(tool, tmp_path) as (target, private):
        original_write = tool.os.write
        moved = tmp_path / 'moved'
        def drift(fd, value):
            target.rename(moved)
            target.mkdir(mode=0o700)
            (target / 'production.env').write_text('FOREIGN_DIRECTORY')
            return original_write(fd, value)
        monkeypatch.setattr(tool.os, 'write', drift)
        with pytest.raises(tool.ConfigurationError):
            tool.publish_artifacts(private, tool.build_artifacts(inputs))
        assert not list(moved.iterdir())
        assert (target / 'production.env').read_text() == 'FOREIGN_DIRECTORY'


@pytest.mark.parametrize('drift', ['mode', 'hardlink'])
def test_rejects_final_permission_or_link_drift(tool, inputs, tmp_path, monkeypatch, drift):
    with directory(tool, tmp_path) as (target, private):
        original_fsync = tool.os.fsync
        mutated = False
        def mutate_after_publish(fd):
            nonlocal mutated
            result = original_fsync(fd)
            final = target / 'production.env'
            if final.exists() and not mutated:
                mutated = True
                if drift == 'mode':
                    final.chmod(0o640)
                else:
                    os.link(final, target / 'foreign-link')
            return result
        monkeypatch.setattr(tool.os, 'fsync', mutate_after_publish)
        with pytest.raises(tool.ConfigurationError):
            tool.publish_artifacts(private, tool.build_artifacts(inputs))
        assert {p.name for p in target.iterdir()} == ({'foreign-link'} if drift == 'hardlink' else set())


def test_termination_during_publication_rolls_back_owned_files(tool, inputs, tmp_path, monkeypatch):
    with directory(tool, tmp_path) as (target, private):
        original_write = tool.os.write
        original_handler = signal.getsignal(signal.SIGTERM)
        def interrupt(fd, value):
            result = original_write(fd, value)
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            return result
        monkeypatch.setattr(tool.os, 'write', interrupt)
        with pytest.raises(tool.ConfigurationError):
            tool.publish_artifacts(private, tool.build_artifacts(inputs))
        assert not list(target.iterdir())
        assert signal.getsignal(signal.SIGTERM) == original_handler


def test_signal_during_last_directory_verification_rolls_back(tool, inputs, tmp_path, monkeypatch):
    with directory(tool, tmp_path) as (target, private):
        original_fsync = tool.os.fsync
        original_verify = private.verify
        complete_directory_syncs = 0
        def track_sync(fd):
            nonlocal complete_directory_syncs
            result = original_fsync(fd)
            if fd == private.fd and all((target / name).is_file() for name in tool.FILENAMES):
                complete_directory_syncs += 1
            return result
        def interrupt_last_verification():
            original_verify()
            if complete_directory_syncs >= 2:
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        monkeypatch.setattr(tool.os, 'fsync', track_sync)
        monkeypatch.setattr(private, 'verify', interrupt_last_verification)
        with pytest.raises(tool.ConfigurationError):
            tool.publish_artifacts(private, tool.build_artifacts(inputs))
        assert not list(target.iterdir())


@pytest.mark.parametrize('guard', ['root', 'stdin', 'stderr', 'argument'])
def test_cli_guards_before_prompt_path_or_randomness(tool, monkeypatch, guard):
    monkeypatch.setattr(tool.os, 'geteuid', lambda: 1 if guard == 'root' else 0)
    monkeypatch.setattr(tool.sys, 'stdin', io.StringIO() if guard == 'stdin' else TTY())
    monkeypatch.setattr(tool.sys, 'stderr', io.StringIO() if guard == 'stderr' else TTY())
    monkeypatch.setattr(tool.sys, 'stdout', io.StringIO())
    monkeypatch.setattr(tool, 'open_private_directory', lambda *args: pytest.fail('Opened directory before guard'))
    monkeypatch.setattr(tool.getpass, 'getpass', lambda *args, **kwargs: pytest.fail('Prompted before guard'))
    secret_argument = 'SYNTHETIC_SECRET_ARG'
    assert tool.main([secret_argument] if guard == 'argument' else []) != 0
    assert secret_argument not in tool.sys.stderr.getvalue()


@pytest.mark.parametrize('failure', ['warning', 'eof', 'interrupt'])
def test_prompt_failure_aborts_without_files_or_values(tool, inputs, monkeypatch, tmp_path, failure):
    target = cli_fixture(tool, monkeypatch, tmp_path, [])
    def failing_getpass(*args, **kwargs):
        if failure == 'warning':
            warnings.warn('SYNTHETIC_PRIVATE_WARNING_' + inputs.ark_key, getpass.GetPassWarning)
            return inputs.ark_key
        if failure == 'eof':
            raise EOFError(inputs.ark_key)
        raise KeyboardInterrupt(inputs.ark_key)
    monkeypatch.setattr(tool.getpass, 'getpass', failing_getpass)
    assert tool.main([]) == 1
    assert not list(target.iterdir())
    assert inputs.ark_key not in tool.sys.stderr.getvalue()


def test_cli_success_only_reports_status_without_values(tool, inputs, monkeypatch, tmp_path):
    target = cli_fixture(tool, monkeypatch, tmp_path, [inputs.operator, inputs.weather_host,
        inputs.wechat_secret, inputs.weather_key, inputs.ark_key])
    assert tool.main([]) == 0
    output = tool.sys.stdout.getvalue() + tool.sys.stderr.getvalue()
    assert output.strip() == 'Private configuration prepared: 4 files; no values displayed.'
    artifacts = {p.name: p.read_text() for p in target.iterdir()}
    for value in (inputs.operator, inputs.weather_host, inputs.wechat_secret, inputs.weather_key,
                  inputs.ark_key, artifacts['mysql-root-password'].strip()):
        assert value not in output
    assert len(artifacts) == 4


def test_standalone_script_has_no_application_or_execution_dependency(tool):
    import ast
    tree = ast.parse(SCRIPT.read_text())
    allowed = {'contextlib', 'dataclasses', 'getpass', 'os', 'pathlib', 're', 'secrets',
               'signal', 'stat', 'sys', 'unicodedata', 'urllib', 'warnings', '__future__'}
    imports = [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
    for node in imports:
        names = [item.name for item in node.names] if isinstance(node, ast.Import) else [node.module]
        assert all(name.split('.')[0] in allowed for name in names)
    assert tool.CONFIG_DIRECTORY == Path('/etc/zhida')


_PRIVATE_FIELDS = ('operator', 'weather_host', 'wechat_secret', 'weather_key', 'ark_key')
_PRIVATE_PROMPTS = (
    'Actual personal operator name (hidden): ',
    'Public HTTPS QWeather API host (hidden): ',
    'WeChat AppSecret (hidden): ',
    'QWeather API key (hidden): ',
    'Ark API key (hidden): ',
)


def _private_output(tool):
    return tool.sys.stdout.getvalue() + tool.sys.stderr.getvalue()


def _assert_private_values_hidden(output, inputs):
    for value in (inputs.operator, inputs.weather_host, inputs.wechat_secret,
                  inputs.weather_key, inputs.ark_key, 'SYNTHETIC_PRIVATE_EXCEPTION'):
        assert value not in output
    assert 'Traceback' not in output


@pytest.mark.parametrize('field,invalid,reason', [
    ('operator', '个人', 'OPERATOR_IDENTITY_REQUIRED'),
    ('weather_host', 'synthetic.qweatherapi.com', 'WEATHER_HTTPS_HOST_REQUIRED'),
    ('wechat_secret', ' YOUR_API_KEY ', 'INVALID_TEXT'),
    ('weather_key', '${SYNTHETIC_KEY}', 'INVALID_TEXT'),
    ('ark_key', 'synthetic\nunsafe', 'INVALID_TEXT'),
])
def test_cli_retries_only_invalid_field_and_preserves_prior_values(
        tool, inputs, monkeypatch, tmp_path, field, invalid, reason):
    values = [getattr(inputs, name) for name in _PRIVATE_FIELDS]
    index = _PRIVATE_FIELDS.index(field)
    answers = iter(values[:index] + [invalid] + values[index:])
    target = cli_fixture(tool, monkeypatch, tmp_path, [])
    prompts = []
    def getpass_once(message, **kwargs):
        prompts.append(message)
        assert not list(target.iterdir()), 'Private files appeared during input'
        return next(answers)
    monkeypatch.setattr(tool.getpass, 'getpass', getpass_once)
    original_random = tool.secrets.token_urlsafe
    def after_validation(size):
        assert len(prompts) == 6, 'Randomness generated before all fields passed'
        return original_random(size)
    monkeypatch.setattr(tool.secrets, 'token_urlsafe', after_validation)
    assert tool.main([]) == 0
    assert prompts == list(_PRIVATE_PROMPTS[:index]) + [_PRIVATE_PROMPTS[index]] + list(_PRIVATE_PROMPTS[index:])
    output = _private_output(tool)
    assert 'field=' + field + ' reason=' + reason in output
    assert tool.sys.stdout.getvalue() == 'Private configuration prepared: 4 files; no values displayed.\n'
    _assert_private_values_hidden(output, inputs)
    assert invalid not in output
    production = dotenv_values(target / 'production.env')
    for key, value in [('V2_PRIVACY_OPERATOR', inputs.operator), ('V2_QWEATHER_API_HOST', inputs.weather_host),
                       ('V2_WECHAT_SECRET', inputs.wechat_secret), ('V2_QWEATHER_API_KEY', inputs.weather_key),
                       ('V2_ARK_API_KEY', inputs.ark_key)]:
        assert production[key] == value


@pytest.mark.parametrize('field', _PRIVATE_FIELDS)
@pytest.mark.parametrize('failure,reason', [('eof', 'EOF'), ('interrupt', 'INTERRUPTED'),
    ('decode', 'ENCODING'), ('encode', 'ENCODING'), ('warning', 'ECHO_UNAVAILABLE'),
    ('unknown', 'READ_FAILED')])
def test_cli_each_prompt_fault_exits_once_with_safe_stage(
        tool, inputs, monkeypatch, tmp_path, field, failure, reason):
    index = _PRIVATE_FIELDS.index(field)
    values = [getattr(inputs, name) for name in _PRIVATE_FIELDS]
    target = cli_fixture(tool, monkeypatch, tmp_path, [])
    calls = []
    def getpass_fault(message, **kwargs):
        calls.append(message)
        if len(calls) <= index:
            return values[len(calls) - 1]
        private = 'SYNTHETIC_PRIVATE_EXCEPTION_' + inputs.ark_key
        if failure == 'eof':
            raise EOFError(private)
        if failure == 'interrupt':
            raise KeyboardInterrupt(private)
        if failure == 'decode':
            raise UnicodeDecodeError('utf-8', b'\xffPRIVATE', 0, 1, private)
        if failure == 'encode':
            raise UnicodeEncodeError('ascii', '合成' + private, 0, 1, private)
        if failure == 'warning':
            warnings.warn(private, getpass.GetPassWarning)
        error = tool.ConfigurationError(private)
        error.reason_code = private
        error.phase = private
        error.field = private
        raise error
    monkeypatch.setattr(tool.getpass, 'getpass', getpass_fault)
    monkeypatch.setattr(tool.secrets, 'token_urlsafe', lambda size: pytest.fail('Generated after read fault'))
    assert tool.main([]) == 1
    assert calls == list(_PRIVATE_PROMPTS[:index + 1])
    output = _private_output(tool)
    assert 'phase=read field=' + field + ' reason=' + reason in output
    _assert_private_values_hidden(output, inputs)
    assert not list(target.iterdir())


@pytest.mark.parametrize('stage', ['random', 'serialize', 'publish'])
def test_cli_generation_and_publication_faults_have_fixed_stage(
        tool, inputs, monkeypatch, tmp_path, stage):
    target = cli_fixture(tool, monkeypatch, tmp_path, [getattr(inputs, name) for name in _PRIVATE_FIELDS])
    private = 'SYNTHETIC_PRIVATE_EXCEPTION_' + inputs.ark_key
    def fail(*args, **kwargs):
        raise OSError(private)
    if stage == 'random':
        monkeypatch.setattr(tool.secrets, 'token_urlsafe', fail)
    elif stage == 'serialize':
        def encoding_fault(value):
            raise UnicodeEncodeError('ascii', '合成' + private, 0, 1, private)
        monkeypatch.setattr(tool, '_dotenv_value', encoding_fault)
    else:
        monkeypatch.setattr(tool.os, 'write', fail)
    assert tool.main([]) == 1
    output = _private_output(tool)
    expected = ('phase=publish field=none reason=PUBLISH_FAILED' if stage == 'publish'
                else 'phase=generate field=none reason=GENERATION_FAILED')
    assert expected in output
    _assert_private_values_hidden(output, inputs)
    assert not list(target.iterdir())


def test_cli_existing_target_reports_directory_without_prompt(tool, monkeypatch, tmp_path):
    target = cli_fixture(tool, monkeypatch, tmp_path, [])
    target.mkdir(mode=0o700)
    (target / 'production.env').write_text('SYNTHETIC_EXISTING_FILE')
    monkeypatch.setattr(tool.getpass, 'getpass', lambda *args, **kwargs: pytest.fail('Prompted before refusal'))
    monkeypatch.setattr(tool.secrets, 'token_urlsafe', lambda size: pytest.fail('Generated before refusal'))
    assert tool.main([]) == 1
    assert 'phase=directory field=none reason=DIRECTORY_FAILED' in _private_output(tool)
    assert (target / 'production.env').read_text() == 'SYNTHETIC_EXISTING_FILE'


@pytest.mark.parametrize('field', _PRIVATE_FIELDS)
@pytest.mark.parametrize('failure', ['ordinary', 'marker_spoof', 'subclass_spoof'])
def test_unknown_validation_failure_never_retries_or_trusts_exception_fields(
        tool, inputs, monkeypatch, tmp_path, field, failure):
    target = cli_fixture(tool, monkeypatch, tmp_path, [])
    values = [getattr(inputs, name) for name in _PRIVATE_FIELDS]
    index = _PRIVATE_FIELDS.index(field)
    calls = []
    def hidden_read(message, **kwargs):
        calls.append(message)
        return values[len(calls) - 1]
    monkeypatch.setattr(tool.getpass, 'getpass', hidden_read)
    original = tool._validate_field
    private = 'SYNTHETIC_PRIVATE_EXCEPTION_' + inputs.ark_key
    def bad_validator(name, value):
        if name != field:
            return original(name, value)
        if failure == 'ordinary':
            error = tool.ConfigurationError(private)
        elif failure == 'marker_spoof':
            error = tool._InputValidationError(object())
            error.marker = private
        else:
            class UntrustedSubclass(tool._InputValidationError):
                pass
            error = UntrustedSubclass(tool._INPUT_REASONS[0][0])
        error.reason_code = private
        error.phase = private
        error.field = private
        raise error
    monkeypatch.setattr(tool, '_validate_field', bad_validator)
    monkeypatch.setattr(tool.secrets, 'token_urlsafe', lambda size: pytest.fail('Generated after validation fault'))
    assert tool.main([]) == 1
    assert calls == list(_PRIVATE_PROMPTS[:index + 1])
    output = _private_output(tool)
    assert 'phase=validate field=' + field + ' reason=VALIDATION_FAILED' in output
    assert 'Input rejected:' not in output
    _assert_private_values_hidden(output, inputs)
    assert not list(target.iterdir())


@pytest.mark.parametrize('signum', (signal.SIGINT, signal.SIGTERM, signal.SIGHUP))
def test_cli_publication_signal_retains_interrupt_stage_and_restores_handlers(
        tool, inputs, monkeypatch, tmp_path, signum):
    target = cli_fixture(tool, monkeypatch, tmp_path, [getattr(inputs, name) for name in _PRIVATE_FIELDS])
    original_write = tool.os.write
    handlers = {number: signal.getsignal(number) for number in tool.SIGNALS}
    def interrupted_write(fd, value):
        written = original_write(fd, value)
        signal.getsignal(signum)(signum, None)
        return written
    monkeypatch.setattr(tool.os, 'write', interrupted_write)
    assert tool.main([]) == 1
    output = _private_output(tool)
    assert 'phase=publish field=none reason=INTERRUPTED' in output
    _assert_private_values_hidden(output, inputs)
    assert not list(target.iterdir())
    assert {number: signal.getsignal(number) for number in tool.SIGNALS} == handlers

