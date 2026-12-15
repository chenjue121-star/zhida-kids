"""Human-run, stdlib-only private configuration preparation (Python 3.12+).

This script has no deployment, database, application, or vendor API dependency.
Run on the reviewed server in a private interactive terminal, never through TAT.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import getpass
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import sys
import unicodedata
from urllib.parse import quote, urlsplit
import warnings

CONFIG_DIRECTORY = Path('/etc/zhida')
FILENAMES = ('production.env', 'migration.env', 'mysql-root-password', 'mysql-bootstrap.sql')
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC

# Reviewed nonsecret defaults from deploy/.env.production.example. No env is read.
DEFAULTS = {
    'V2_ENV': 'production',
    'V2_DEV_WECHAT_MOCK': 'false',
    'V2_PUBLIC_API_BASE_URL': 'https://api.zhidakids.cn/v2',
    'V2_PRIVACY_CONTACT_EMAIL': '121120527@qq.com',
    'V2_PRIVACY_POLICY_VERSION': '2026-10-07',
    'V2_PRIVACY_ENFORCE': 'true',
    'V2_WECHAT_APPID': 'wxcd4f2f4bde842d23',
    'V2_PRIVATE_STORAGE_DIR': '/app/var/private-media',
    'V2_UPLOAD_MAX_BYTES': '12582912',
    'V2_RECOGNITION_PROVIDER': 'ark',
    'V2_RECOGNITION_MODEL': 'doubao-seed-2-1-lite-260915',
    'V2_ARK_BASE_URL': 'https://ark.cn-beijing.volces.com/api/v3',
    'V2_QWEN_API_KEY': '',
    'V2_QWEN_BASE_URL': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    'V2_RECOGNITION_MAX_ATTEMPTS': '3',
    'V2_RECOGNITION_LEASE_SECONDS': '120',
    'V2_OUTFIT_PROVIDER': 'disabled',
    'V2_OUTFIT_MODEL': 'qwen3.7-plus-2026-05-26',
    'V2_OUTFIT_TIMEOUT_SECONDS': '15',
    'V2_FAMILY_RECOGNITION_DAILY_LIMIT': '100',
    'V2_FAMILY_PENDING_RECOGNITION_LIMIT': '50',
    'V2_FAMILY_STORAGE_MAX_BYTES': '536870912',
    'V2_WORKER_HEARTBEAT_TTL_SECONDS': '120',
    'V2_MEDIA_GC_GRACE_SECONDS': '86400',
}


class ConfigurationError(ValueError):
    """A value-free failure suitable for the private terminal."""


# Identity tokens distinguish our validators from arbitrary exception messages/codes.
_INPUT_REASONS = (
    (object(), 'INVALID_TEXT',
     'Enter nonempty plain text without surrounding whitespace, controls, or interpolation.'),
    (object(), 'OPERATOR_IDENTITY_REQUIRED',
     'Enter the actual personal operator name, not a type or placeholder; at most 80 characters.'),
    (object(), 'WEATHER_HTTPS_HOST_REQUIRED',
     'Enter a public HTTPS hostname without a path, credentials, query, fragment, or non-443 port.'),
    (object(), 'ACTUAL_CREDENTIAL_REQUIRED',
     'Enter the actual provider credential, not a placeholder.'),
)


class _InputValidationError(ConfigurationError):
    def __init__(self, marker):
        self.marker = marker
        reason = next((description for token, _, description in _INPUT_REASONS
                       if marker is token), 'Input validation failed.')
        super().__init__(reason)


class _PreparationInterrupted(ConfigurationError):
    """Publication signal state, retained without an exception message inspection."""


def _invalid_input(index):
    raise _InputValidationError(_INPUT_REASONS[index][0])


def _known_input_reason(error):
    if type(error) is _InputValidationError:
        for token, code, description in _INPUT_REASONS:
            if error.marker is token:
                return code, description
    return None


@dataclass(repr=False)
class PrivateInputs:
    operator: str
    weather_host: str
    wechat_secret: str
    weather_key: str
    ark_key: str


def _single_line(value, *, trim=False):
    if (not isinstance(value, str) or not value or len(value) > 8192
            or (not trim and value != value.strip()) or '${' in value
            or ('\\' in value and '$' in value)
            or any(unicodedata.category(char).startswith('C') for char in value)):
        _invalid_input(0)
    value = value.strip() if trim else value
    if not value:
        _invalid_input(0)
    return value


def _validate_operator(value):
    name = _single_line(value, trim=True)
    if (name.casefold() in {'个人', '企业', '公司', '个体', '未定', '待配置', 'your_operator'}
            or len(name) > 80):
        _invalid_input(1)
    return name


def _validate_weather_host(value):
    host = _single_line(value)
    try:
        parts = urlsplit(host)
        hostname = parts.hostname or ''
        labels = hostname.split('.')
        public = (len(labels) > 1 and len(hostname) <= 253
                  and all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in labels)
                  and bool(re.fullmatch(r'[a-z]{2,63}|xn--[a-z0-9-]{1,59}', labels[-1]))
                  and labels[-1] not in {'test', 'invalid', 'example', 'internal', 'local', 'localhost'})
        valid = (parts.scheme == 'https' and public and '\\' not in host
                 and not parts.username and not parts.password and not parts.query and not parts.fragment
                 and parts.port in (None, 443) and parts.path in ('', '/'))
    except ValueError:
        valid = False
    if not valid:
        _invalid_input(2)


def _validate_credential(value):
    key = _single_line(value)
    if (key.casefold() in {'changeme', 'change-me', 'placeholder', 'todo', 'tbd', 'test', 'example'}
            or key.casefold().startswith(('your_', 'your-', 'replace_', 'replace-', '填入', '待配置', '在安全终端'))):
        _invalid_input(3)


def _validate_field(field, value):
    if field == 'operator':
        _validate_operator(value)
    elif field == 'weather_host':
        _validate_weather_host(value)
    elif field in ('wechat_secret', 'weather_key', 'ark_key'):
        _validate_credential(value)
    else:
        raise ConfigurationError('Unexpected private input field.')


def _validate_inputs(inputs):
    name = _validate_operator(inputs.operator)
    _validate_weather_host(inputs.weather_host)
    for value in (inputs.wechat_secret, inputs.weather_key, inputs.ark_key):
        _validate_credential(value)
    return name


def _dotenv_value(value):
    # Compose preserves backslashes in single quotes, while python-dotenv decodes
    # them. Use double quotes for backslashes only when no dollar can interpolate.
    # ${...} and the ambiguous backslash+dollar combination were rejected earlier.
    if '\\' in value:
        return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'
    return "'" + value.replace("'", "\\'") + "'"


def _random_credentials():
    credentials = []
    for _ in range(4):
        for attempt in range(32):
            candidate = secrets.token_urlsafe(48)
            if not re.fullmatch(r'[A-Za-z0-9_-]{64,}', candidate) or len(set(candidate)) < 8:
                raise ConfigurationError('Secure credential generation failed.')
            if candidate not in credentials:
                credentials.append(candidate)
                break
        else:
            raise ConfigurationError('Distinct credential generation failed.')
    return credentials


def build_artifacts(inputs):
    """Validate all human input before generating four independent credentials."""
    operator = _validate_inputs(inputs)
    jwt, root_password, migration_password, runtime_password = _random_credentials()
    shared = {**DEFAULTS, 'V2_JWT_SECRET': jwt, 'V2_PRIVACY_OPERATOR': operator,
              'V2_WECHAT_SECRET': inputs.wechat_secret, 'V2_QWEATHER_API_HOST': inputs.weather_host,
              'V2_QWEATHER_API_KEY': inputs.weather_key, 'V2_ARK_API_KEY': inputs.ark_key}

    def env(username, password):
        dsn = (f'mysql+pymysql://{username}:{quote(password, safe="")}@mysql:3306/'
               'zhida_kids_v2_production?charset=utf8mb4')
        return ''.join(f'{key}={_dotenv_value(value)}\n' for key, value in
                       {'V2_DATABASE_URL': dsn, **shared}.items())

    # Passwords are generated URL-safe ASCII, so no input ever reaches SQL literals.
    sql = (
        '-- Operator review required: this bootstrap is only for a new empty v2 database.\n'
        'CREATE DATABASE IF NOT EXISTS zhida_kids_v2_production CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;\n'
        '-- The official image may already have created the empty database with its default collation.\n'
        'ALTER DATABASE zhida_kids_v2_production CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;\n'
        f"CREATE USER 'zhida_migration'@'%' IDENTIFIED BY '{migration_password}';\n"
        f"CREATE USER 'zhida_runtime'@'%' IDENTIFIED BY '{runtime_password}';\n"
        'GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP, REFERENCES\n'
        "  ON zhida_kids_v2_production.* TO 'zhida_migration'@'%';\n"
        'GRANT SELECT, INSERT, UPDATE, DELETE\n'
        "  ON zhida_kids_v2_production.* TO 'zhida_runtime'@'%';\n"
    )
    return {'production.env': env('zhida_runtime', runtime_password),
            'migration.env': env('zhida_migration', migration_password),
            'mysql-root-password': root_password + '\n', 'mysql-bootstrap.sql': sql}


def _identity(value):
    return value.st_dev, value.st_ino


def _check_directory(value, *, final, owner_uid):
    if (not stat.S_ISDIR(value.st_mode) or value.st_uid not in {0, owner_uid}
            or stat.S_IMODE(value.st_mode) & 0o022
            or (final and (value.st_uid != owner_uid or stat.S_IMODE(value.st_mode) != 0o700))):
        raise ConfigurationError('Directory ownership or permissions are unsafe.')


def _walk_directory(path, *, owner_uid, create):
    if not path.is_absolute() or '..' in path.parts or len(path.parts) < 2:
        raise ConfigurationError('Private directory must be an absolute, secure path.')
    fd = os.open('/', DIRECTORY_FLAGS)
    try:
        _check_directory(os.fstat(fd), final=False, owner_uid=owner_uid)
        for index, component in enumerate(path.parts[1:]):
            final = index == len(path.parts) - 2
            created = False
            if final and create:
                try:
                    os.mkdir(component, mode=0o700, dir_fd=fd)
                    created = True
                except FileExistsError:
                    pass
            child = os.open(component, DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
            if created:
                os.fchmod(fd, 0o700)
            _check_directory(os.fstat(fd), final=final, owner_uid=owner_uid)
        return fd
    except BaseException:
        os.close(fd)
        raise


@dataclass(repr=False)
class PrivateDirectory:
    path: Path
    fd: int
    owner_uid: int

    def verify(self):
        fresh = _walk_directory(self.path, owner_uid=self.owner_uid, create=False)
        try:
            if _identity(os.fstat(fresh)) != _identity(os.fstat(self.fd)):
                raise ConfigurationError('Private directory identity changed.')
        finally:
            os.close(fresh)

    def refuse_existing(self):
        for name in FILENAMES:
            try:
                os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise ConfigurationError('A target already exists; no input or files were changed.')


@contextmanager
def open_private_directory(path, *, owner_uid=0):
    """The ownership parameter exists for isolated unit helpers; CLI always uses 0."""
    fd = None
    try:
        fd = _walk_directory(Path(path), owner_uid=owner_uid, create=True)
        directory = PrivateDirectory(Path(path), fd, owner_uid)
        directory.refuse_existing()
        yield directory
    except OSError:
        raise ConfigurationError('Private directory cannot be opened safely.') from None
    finally:
        if fd is not None:
            os.close(fd)


def _check_file(value, owner_uid):
    if (not stat.S_ISREG(value.st_mode) or stat.S_IMODE(value.st_mode) != 0o600
            or value.st_uid != owner_uid or value.st_nlink != 1):
        raise ConfigurationError('Private file ownership, permissions, or links changed.')


def publish_artifacts(directory, artifacts):
    """Fsync complete private temporary files, then publish with exclusive links.

    Rollback unlinks only names still pointing to inodes created by this call.
    Signals are deferred to checkpoints so an interrupted link cannot go untracked.
    SIGKILL and power loss cannot be caught: an incomplete run must be reviewed.
    """
    owned = {}
    interrupted = False
    previous = {}

    def signal_handler(signum, frame):
        nonlocal interrupted
        interrupted = True

    def checkpoint():
        if interrupted:
            raise _PreparationInterrupted('Preparation interrupted.')
        directory.verify()
        if interrupted:
            raise _PreparationInterrupted('Preparation interrupted.')

    def cleanup():
        for name, identity in reversed(tuple(owned.items())):
            try:
                current = os.stat(name, dir_fd=directory.fd, follow_symlinks=False)
                if _identity(current) == identity:
                    os.unlink(name, dir_fd=directory.fd)
            except OSError:
                pass
        try:
            os.fsync(directory.fd)
        except OSError:
            pass

    try:
        if set(artifacts) != set(FILENAMES):
            raise ConfigurationError('Unexpected private artifact set.')
        directory.verify()
        directory.refuse_existing()
        for signum in SIGNALS:
            previous[signum] = signal.getsignal(signum)
            signal.signal(signum, signal_handler)
        for name in FILENAMES:
            checkpoint()
            temporary = '.' + name + '.' + secrets.token_hex(16) + '.tmp'
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                         0o600, dir_fd=directory.fd)
            try:
                owned[temporary] = _identity(os.fstat(fd))
                os.fchmod(fd, 0o600)
                _check_file(os.fstat(fd), directory.owner_uid)
                data = artifacts[name].encode('utf-8')
                offset = 0
                while offset < len(data):
                    written = os.write(fd, data[offset:])
                    if written <= 0:
                        raise ConfigurationError('Private file write failed.')
                    offset += written
                    checkpoint()
                os.fsync(fd)
                checkpoint()
                current = os.stat(temporary, dir_fd=directory.fd, follow_symlinks=False)
                _check_file(current, directory.owner_uid)
                if _identity(current) != owned[temporary]:
                    raise ConfigurationError('Private temporary file identity changed.')
                os.link(temporary, name, src_dir_fd=directory.fd, dst_dir_fd=directory.fd,
                        follow_symlinks=False)
                owned[name] = owned[temporary]
                os.unlink(temporary, dir_fd=directory.fd)
                del owned[temporary]
                os.fsync(fd)
                os.fsync(directory.fd)
                checkpoint()
                final = os.stat(name, dir_fd=directory.fd, follow_symlinks=False)
                _check_file(final, directory.owner_uid)
                if _identity(final) != owned[name]:
                    raise ConfigurationError('Private final file identity changed.')
            finally:
                os.close(fd)
        checkpoint()
        for name in FILENAMES:
            current = os.stat(name, dir_fd=directory.fd, follow_symlinks=False)
            _check_file(current, directory.owner_uid)
            if _identity(current) != owned[name]:
                raise ConfigurationError('Private final file identity changed.')
        os.fsync(directory.fd)
        checkpoint()
    except (Exception, KeyboardInterrupt) as error:
        cleanup()
        if interrupted or isinstance(error, (KeyboardInterrupt, _PreparationInterrupted)):
            raise _PreparationInterrupted('Preparation interrupted.') from None
        raise ConfigurationError('Private configuration publication failed; review directory before retrying.') from None
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _interactive_guard():
    if os.geteuid() != 0:
        raise ConfigurationError('Run as root in the reviewed server terminal.')
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ConfigurationError('A private interactive terminal is required for stdin and stderr.')


def _prompt(message):
    _interactive_guard()
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        return getpass.getpass(message, stream=sys.stderr)


_FIELDS = (
    ('operator', 'Actual personal operator name (hidden): '),
    ('weather_host', 'Public HTTPS QWeather API host (hidden): '),
    ('wechat_secret', 'WeChat AppSecret (hidden): '),
    ('weather_key', 'QWeather API key (hidden): '),
    ('ark_key', 'Ark API key (hidden): '),
)
_STAGE_FAILURES = {
    'guard': 'GUARD_FAILED', 'directory': 'DIRECTORY_FAILED', 'read': 'READ_FAILED',
    'validate': 'VALIDATION_FAILED', 'generate': 'GENERATION_FAILED', 'publish': 'PUBLISH_FAILED',
}


def _stop_reason(phase, error):
    if isinstance(error, (KeyboardInterrupt, _PreparationInterrupted)):
        return 'INTERRUPTED'
    if phase == 'read':
        if isinstance(error, EOFError):
            return 'EOF'
        if isinstance(error, UnicodeError):
            return 'ENCODING'
        if isinstance(error, getpass.GetPassWarning):
            return 'ECHO_UNAVAILABLE'
    return _STAGE_FAILURES.get(phase, 'PREPARATION_FAILED')


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    if arguments == ['--help']:
        print('Usage: sudo python3 backend/scripts/prepare_production_v2.py\n'
              'Private interactive terminal only; no values or arguments accepted.')
        return 0
    if arguments:
        print('Arguments are not accepted; enter values only at private prompts.', file=sys.stderr)
        return 2
    previous = {}
    phase, field = 'guard', 'none'

    def abort_prompt(signum, frame):
        raise KeyboardInterrupt

    try:
        _interactive_guard()
        for signum in SIGNALS:
            previous[signum] = signal.getsignal(signum)
            signal.signal(signum, abort_prompt)
        phase = 'directory'
        with open_private_directory(CONFIG_DIRECTORY) as directory:
            values = {}
            for field, message in _FIELDS:
                while True:
                    phase = 'read'
                    value = _prompt(message)
                    phase = 'validate'
                    try:
                        _validate_field(field, value)
                    except _InputValidationError as error:
                        safe = _known_input_reason(error)
                        if safe is None:
                            raise
                        code, description = safe
                        print(f'Input rejected: field={field} reason={code}. {description}', file=sys.stderr)
                        continue
                    values[field] = value  # Keep exact accepted input in this process only.
                    break
            inputs = PrivateInputs(**values)
            phase, field = 'generate', 'none'
            artifacts = build_artifacts(inputs)
            phase = 'publish'
            publish_artifacts(directory, artifacts)
        print('Private configuration prepared: 4 files; no values displayed.')
        return 0
    except (Exception, KeyboardInterrupt) as error:
        # Never format an input, an exception, env contents, a DSN, or SQL here.
        safe_phase = phase if phase in _STAGE_FAILURES else 'unknown'
        safe_field = field if field in {name for name, _ in _FIELDS} else 'none'
        reason = _stop_reason(safe_phase, error)
        print(f'Preparation stopped: phase={safe_phase} field={safe_field} reason={reason}. '
              'No values displayed. Review terminal access and private files before retrying.',
              file=sys.stderr)
        return 1
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


if __name__ == '__main__':
    raise SystemExit(main())
