"""Private database/media backups and verified restore staging.

MySQL restore staging never imports into or overwrites any database. Every
backup requires the operator to pause API, worker and maintenance writes first.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import dotenv_values
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from app.v2.core.schema import SCHEMA_REVISION
from app.v2.media.storage import is_upload_temporary
from app.v2.release.rehearsal import database_fingerprint, legacy_upload_warning


def _path(value):
    raw = Path(value)
    if not raw.is_absolute():
        raise ValueError('Use absolute paths for backup and restore')
    # Check before and after normalization: link/.. must not bypass link checks.
    for candidate in (raw, *raw.parents):
        if candidate.is_symlink():
            raise ValueError('Backup paths must not contain symlinks')
    normalized = Path(os.path.abspath(raw))
    for candidate in (normalized, *normalized.parents):
        if candidate.is_symlink():
            raise ValueError('Backup paths must not contain symlinks')
    return normalized


def _regular(value):
    path = _path(value)
    try:
        info = path.lstat()
    except OSError:
        raise ValueError('A required regular file is unavailable') from None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('Backup inputs must be regular files')
    return path


def _inventory(value):
    root = _path(value)
    if not root.is_dir():
        raise ValueError('Media or bundle directory must exist')
    result = {}
    for folder, directories, files in os.walk(root, followlinks=False, onerror=_enumeration_error):
        for name in sorted(directories):
            directory = _path(Path(folder) / name)
            if not stat.S_ISDIR(directory.lstat().st_mode):
                raise ValueError('Media tree contains a nonregular directory')
        for name in sorted(files):
            path = _regular(Path(folder) / name)
            info = path.lstat()
            result[path.relative_to(root).as_posix()] = (path, _file_state(info))
    return result


def _enumeration_error(error):
    raise ValueError('Directory cannot be completely enumerated; refusing an incomplete backup') from None


def _file_state(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _fresh_directory(value):
    path = _path(value)
    if path.exists() or path.is_symlink():
        raise ValueError('Output must be a new directory; existing data is never overwritten')
    created = []
    parent = path.parent
    while not parent.exists():
        created.append(parent)
        parent = parent.parent
    path.mkdir(mode=0o700, parents=True, exist_ok=False)
    for directory in (*created, path):
        directory.chmod(0o700)
    return path


def _new_file(path):
    path = _path(path)
    created = []
    parent = path.parent
    while not parent.exists():
        created.append(parent)
        parent = parent.parent
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for directory in created:
        directory.chmod(0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    return os.fdopen(fd, 'wb')


def _hash(value):
    path = _regular(value)
    digest = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, 'rb') as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError('Backup input changed file type')
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _copy(source, target):
    source = _regular(source)
    before = _file_state(source.lstat())
    fd = os.open(source, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, 'rb') as input_file, _new_file(target) as output_file:
        if _file_state(os.fstat(input_file.fileno())) != before:
            raise ValueError('Backup source changed before copy')
        shutil.copyfileobj(input_file, output_file, length=1024 * 1024)
        output_file.flush()
        os.fsync(output_file.fileno())
        if _file_state(os.fstat(input_file.fileno())) != before:
            raise ValueError('Backup source changed during copy')
    if _file_state(_regular(source).lstat()) != before or _hash(source) != _hash(target):
        raise ValueError('Backup source changed during copy')


def _configuration(env_file):
    # Read only the explicitly supplied file; never search project/user .env files.
    source = _regular(env_file)
    values = dotenv_values(source, interpolate=False)
    database_url = values.get('V2_DATABASE_URL')
    media_root = values.get('V2_PRIVATE_STORAGE_DIR')
    if not database_url or not media_root:
        raise ValueError('The explicit environment file must contain database and private storage settings')
    try:
        url = make_url(database_url)
    except Exception:
        raise ValueError('Database configuration is invalid') from None
    if url.get_backend_name() not in ('mysql', 'sqlite'):
        raise ValueError('Only MySQL and local SQLite are supported')
    if url.get_backend_name() == 'mysql':
        if not re.fullmatch(r'zhida_kids_v2_[A-Za-z0-9_]+', url.database or ''):
            raise ValueError('MySQL backups require an isolated zhida_kids_v2_ database')
        if not url.username or url.password is None:
            raise ValueError('Explicit MySQL credentials are required')
        supported = {'charset', 'unix_socket', 'ssl_ca', 'ssl_cert', 'ssl_key', 'ssl_verify_cert'}
        if set(url.query) - supported:
            raise ValueError('Unsupported MySQL connection option; review the backup configuration')
    else:
        if not url.database or url.database == ':memory:' or url.query or url.host or url.username:
            raise ValueError('SQLite backup requires an existing absolute local database file')
        _regular(url.database)
    return url, _path(media_root)


def _option(value):
    # MySQL option-file values cannot introduce a new line or another section.
    escaped = str(value).replace('\\', '\\\\').replace('"', '\\"')
    escaped = escaped.replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t')
    if '\x00' in escaped:
        raise ValueError('MySQL configuration contains an invalid character')
    return '"' + escaped + '"'


def _mysql_dump(url, output, mysqldump, timeout):
    # Defaults is first, and --databases is intentionally absent: importing this
    # file must not select/create the source database automatically.
    # Keep credentials under this invocation's private bundle instead of an OS
    # temporary directory whose platform alias may itself be a symlink.
    with tempfile.TemporaryDirectory(prefix='.backup-credentials-', dir=output.parent) as folder:
        temporary = Path(folder)
        temporary.chmod(0o700)
        defaults = temporary / 'client.cnf'
        options = {'user': url.username, 'password': url.password, 'default-character-set': 'utf8mb4'}
        if url.query.get('unix_socket'):
            options['socket'] = url.query['unix_socket']
            options['protocol'] = 'socket'
        else:
            options.update({'host': url.host or 'localhost', 'port': url.port or 3306, 'protocol': 'tcp'})
        for source, destination in (('ssl_ca', 'ssl-ca'), ('ssl_cert', 'ssl-cert'), ('ssl_key', 'ssl-key')):
            if source in url.query:
                options[destination] = url.query[source]
        if url.query.get('ssl_verify_cert', '').lower() in ('true', '1'):
            options['ssl-mode'] = 'VERIFY_IDENTITY'
        content = '[client]\n' + ''.join(name + '=' + _option(value) + '\n' for name, value in options.items())
        with _new_file(defaults) as file:
            file.write(content.encode())
            file.flush()
            os.fsync(file.fileno())
        args = [str(mysqldump), '--defaults-file=' + str(defaults), '--no-login-paths',
                '--single-transaction', '--quick', '--routines', '--events', '--triggers',
                '--hex-blob', '--no-tablespaces', '--set-gtid-purged=OFF', url.database]
        process_env = dict(os.environ)
        process_env.pop('MYSQL_PWD', None)
        with _new_file(output) as file:
            result = subprocess.run(args, stdout=file, stderr=subprocess.PIPE, shell=False,
                                    check=False, timeout=timeout, env=process_env)
            file.flush()
            os.fsync(file.fileno())
        if result.returncode != 0 or output.stat().st_size == 0:
            # Never expose stderr: client diagnostics may embed credentials.
            raise ValueError('MySQL dump failed; check client/server compatibility and backup privileges privately')


_ASSET_QUERY = 'SELECT object_key, sha256 FROM media_assets'


def _check_media(rows, files):
    # Compare only against the validated bundle inventory. Never open a path
    # supplied by a database row. Keep unreferenced assets, excluding staging files.
    for key, digest in rows:
        entry = files.get('media/' + key) if isinstance(key, str) else None
        if entry is None or entry['sha256'] != digest:
            raise ValueError('Referenced media missing or hash mismatch')


def _check_sqlite_media(snapshot, files):
    with closing(sqlite3.connect(snapshot.as_uri() + '?mode=ro', uri=True)) as db:
        # SQLite snapshots predating the wardrobe migration have no assets.
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'media_assets' COLLATE NOCASE").fetchone():
            _check_media(db.execute(_ASSET_QUERY), files)


def _check_mysql_media(url, files, timeout):
    # All writers must stay paused through this read. Use the same source as
    # mysqldump without executing the SQL dump or reconnecting during staging.
    engine = create_engine(url.set(drivername='mysql+pymysql'),
                           connect_args={'connect_timeout': min(timeout, 30), 'read_timeout': timeout})
    try:
        with engine.connect() as db:
            with db.execution_options(stream_results=True).exec_driver_sql(_ASSET_QUERY) as rows:
                _check_media(rows, files)
    except SQLAlchemyError:
        raise ValueError('Could not verify MySQL media references') from None
    finally:
        engine.dispose()


def backup(env_file, output_dir, *, writes_paused=False, mysqldump='mysqldump', timeout=3600):
    if writes_paused is not True:
        raise ValueError('Database, media, worker and maintenance writes must be paused; declare --writes-paused')
    if not 1 <= timeout <= 86400:
        raise ValueError('Dump timeout must be between 1 and 86400 seconds')
    url, media_root = _configuration(env_file)
    if _regular(env_file).is_relative_to(media_root):
        raise ValueError('Runtime configuration must be outside the private media tree')
    output = _path(output_dir)
    if output.is_relative_to(media_root):
        raise ValueError('Backup output must be outside the source media tree')
    before = _inventory(media_root)
    bundle = _fresh_directory(output)
    try:
        (bundle / 'media').mkdir(mode=0o700)
        fingerprint = None
        engine = url.get_backend_name()
        database_name = 'database.sqlite' if engine == 'sqlite' else 'database.sql'
        if engine == 'sqlite':
            source_path = _regular(url.database)
            fingerprint = database_fingerprint(source_path)
            with _new_file(bundle / database_name):
                pass
            with closing(sqlite3.connect(source_path.as_uri() + '?mode=ro', uri=True)) as source:
                with closing(sqlite3.connect(bundle / database_name)) as destination:
                    source.backup(destination)
                    # A WAL source also copies its journal mode. Make only the
                    # snapshot standalone before hashing and reopening it.
                    if destination.execute('PRAGMA journal_mode=DELETE').fetchone() != ('delete',):
                        raise ValueError('Could not finalize standalone SQLite backup')
            if database_fingerprint(source_path) != fingerprint or database_fingerprint(bundle / database_name) != fingerprint:
                raise ValueError('Database changed during backup; pause all writes and retry with a fresh directory')
        else:
            _mysql_dump(url, bundle / database_name, mysqldump, timeout)
        for relative, (source, _) in before.items():
            if not is_upload_temporary(relative):
                _copy(source, bundle / 'media' / relative)
        after = _inventory(media_root)
        if {name: state for name, (_, state) in before.items()} != {name: state for name, (_, state) in after.items()}:
            raise ValueError('Media inventory changed during backup; pause all writes and retry')
        if engine == 'sqlite' and database_fingerprint(source_path) != fingerprint:
            raise ValueError('Database changed while media was copied; pause writes and retry')
        files = {}
        for relative, (path, _) in _inventory(bundle).items():
            files[relative] = {'sha256': _hash(path), 'bytes': path.stat().st_size}
        if engine == 'mysql':
            _check_mysql_media(url, files, timeout)
        manifest = {'format_version': 1, 'engine': engine,
                    'created_at': datetime.now(timezone.utc).isoformat(), 'writes_paused_declared': True,
                    'application_schema_expected': SCHEMA_REVISION, 'database_fingerprint': fingerprint, 'files': files}
        with _new_file(bundle / 'manifest.json') as file:
            file.write((json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode())
            file.flush()
            os.fsync(file.fileno())
        verify(bundle)
        return manifest
    except BaseException:
        # Only this invocation's new directory is removed; existing output was
        # rejected before reaching this block.
        if bundle.is_dir() and not bundle.is_symlink():
            shutil.rmtree(bundle)
        raise


def verify(bundle_dir):
    bundle = _path(bundle_dir)
    inventory = _inventory(bundle)
    manifest_path = _regular(bundle / 'manifest.json')
    if manifest_path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError('Backup manifest exceeds the verification limit')
    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    except (ValueError, UnicodeError):
        raise ValueError('Backup manifest is invalid') from None
    expected = {'format_version', 'engine', 'created_at', 'writes_paused_declared',
                'application_schema_expected', 'database_fingerprint', 'files'}
    if (not isinstance(manifest, dict) or set(manifest) != expected or manifest['format_version'] != 1
            or manifest['engine'] not in ('sqlite', 'mysql') or manifest['writes_paused_declared'] is not True
            or not isinstance(manifest['files'], dict)):
        raise ValueError('Backup manifest format is invalid')
    database_name = 'database.sqlite' if manifest['engine'] == 'sqlite' else 'database.sql'
    if database_name not in manifest['files']:
        raise ValueError('Backup manifest has no matching database snapshot')
    for relative, item in manifest['files'].items():
        if not isinstance(relative, str):
            raise ValueError('Backup manifest path is invalid')
        path = PurePosixPath(relative)
        if (path.is_absolute() or '..' in path.parts or path.as_posix() != relative or '\\' in relative
                or not (relative == database_name or relative.startswith('media/'))):
            raise ValueError('Backup manifest path is unsafe')
        if (not isinstance(item, dict) or set(item) != {'sha256', 'bytes'}
                or not isinstance(item['sha256'], str) or not re.fullmatch(r'[0-9a-f]{64}', item['sha256'])
                or type(item['bytes']) is not int or item['bytes'] < 0):
            raise ValueError('Backup file metadata is invalid')
        target = _regular(bundle / relative)
        if target.stat().st_size != item['bytes'] or _hash(target) != item['sha256']:
            raise ValueError('Backup file hash mismatch; restore is refused')
    if set(inventory) != set(manifest['files']) | {'manifest.json'}:
        raise ValueError('Backup inventory drift; restore is refused')
    for directory, directories, files in os.walk(bundle, onerror=_enumeration_error):
        if stat.S_IMODE(Path(directory).stat().st_mode) != 0o700:
            raise ValueError('Backup directory permissions must be 0700')
        for filename in files:
            if stat.S_IMODE((Path(directory) / filename).stat().st_mode) != 0o600:
                raise ValueError('Backup file permissions must be 0600')
    if manifest['engine'] == 'sqlite':
        if database_fingerprint(bundle / database_name) != manifest['database_fingerprint']:
            raise ValueError('SQLite integrity/fingerprint verification failed')
        _check_sqlite_media(bundle / database_name, manifest['files'])
    return manifest


def restore_stage(bundle_dir, output_dir):
    bundle, output = _path(bundle_dir), _path(output_dir)
    manifest = verify(bundle)
    if output.is_relative_to(bundle):
        raise ValueError('Restore output must be outside the backup bundle')
    restored = _fresh_directory(output)
    try:
        (restored / 'media').mkdir(mode=0o700)
        for relative in (*manifest['files'], 'manifest.json'):
            _copy(bundle / relative, restored / relative)
        staged = verify(restored)
        return {'engine': manifest['engine'], 'files_verified': len(manifest['files']),
                'database_imported': False, 'production_restored': False, **legacy_upload_warning(staged)}
    except BaseException:
        if restored.is_dir() and not restored.is_symlink():
            shutil.rmtree(restored)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    capture = commands.add_parser('backup')
    capture.add_argument('--env-file', type=Path, required=True)
    capture.add_argument('--output-dir', type=Path, required=True)
    capture.add_argument('--writes-paused', action='store_true')
    capture.add_argument('--mysqldump', default='mysqldump', help='trusted local MySQL 8 client executable')
    capture.add_argument('--timeout-seconds', type=int, default=3600)
    validation = commands.add_parser('verify')
    validation.add_argument('--bundle-dir', type=Path, required=True)
    stage = commands.add_parser('restore-stage')
    stage.add_argument('--bundle-dir', type=Path, required=True)
    stage.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == 'backup':
            manifest = backup(args.env_file, args.output_dir, writes_paused=args.writes_paused,
                              mysqldump=args.mysqldump, timeout=args.timeout_seconds)
            result = {'status': 'backed_up', 'engine': manifest['engine'], 'files_verified': len(manifest['files']),
                      'production_restore_verified': False}
        elif args.action == 'verify':
            manifest = verify(args.bundle_dir)
            result = {'status': 'verified', 'engine': manifest['engine'], 'files_verified': len(manifest['files']),
                      'production_restore_verified': False}
        else:
            result = {'status': 'staged', **restore_stage(args.bundle_dir, args.output_dir)}
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception:
        # Do not interpolate DB URLs, external-process stderr or .env values.
        print('Backup operation failed. Check paused writes, fresh absolute paths, file types/permissions, hashes and client configuration privately.', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
