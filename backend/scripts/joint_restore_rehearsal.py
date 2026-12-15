"""Local synthetic MySQL/media restore rehearsal; never accepts an existing server.

No production configuration is read. Run artifacts are retained, including failures.
This CLI can establish a local method result only, never production readiness.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import time

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
SOURCE = 'zhida_kids_v2_jr_source'
TARGET = 'zhida_kids_v2_jr_restore'
PHASES = ('PRECHECK', 'INITIALIZE', 'BOOTSTRAP', 'MIGRATE', 'FIXTURE', 'BACKUP', 'STAGE',
          'LEDGER', 'SOURCE_CLEANUP', 'IMPORT', 'REPLAY', 'VERIFY', 'PROCESS_CLEANUP')
REQUIRED_CHECKS = ('isolated_instance_verified', 'database_accounts_scoped_verified', 'mysql_engine_verified', 'schema_verified',
    'write_barrier_verified', 'real_dump_verified', 'files_staged_verified', 'database_imported',
    'pre_replay_database_media_verified', 'foreign_keys_verified', 'media_verified',
    'usage_verified', 'independent_ledger_verified', 'deletion_replay_verified',
    'replay_idempotent_verified', 'shared_boundaries_verified', 'access_verified',
    'bundle_immutable_verified', 'process_cleanup_verified')


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def clean_environment(_inherited=None):
    return {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8', 'PYTHONNOUSERSITE': '1'}


def checked_path(value):
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Absolute normalized paths required')
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError('Symlink paths forbidden')
    return path


def create_run_root(worktree, root):
    worktree, root = checked_path(worktree), checked_path(root)
    if root.parent != worktree / 'output' or not re.fullmatch(r'jr-[0-9a-f]{8}', root.name):
        raise ValueError('Invalid isolated root')
    if len(os.fsencode(root / 's.sock')) > 100:
        raise ValueError('Socket path too long')
    if not root.parent.is_dir() or root.exists():
        raise ValueError('Output must be an existing parent and exclusive new run')
    root.mkdir(mode=0o700)
    return root


def write_private(path, data):
    path = checked_path(path)
    if not path.parent.is_dir() or stat.S_IMODE(path.parent.stat().st_mode) != 0o700:
        raise ValueError('Private parent required')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def write_json(path, value):
    write_private(path, canonical(value) + b'\n')


def private_inventory(root):
    root = checked_path(root)
    result = {}
    for folder, directories, files in os.walk(root, followlinks=False):
        base = checked_path(folder)
        if stat.S_IMODE(base.stat().st_mode) != 0o700:
            raise ValueError('Directory permissions invalid')
        for name in directories:
            candidate = checked_path(base / name)
            if not stat.S_ISDIR(candidate.lstat().st_mode):
                raise ValueError('Non-directory entry')
        for name in files:
            path = checked_path(base / name)
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600:
                raise ValueError('Non-private regular file')
            result[path.relative_to(root).as_posix()] = {'sha256': digest(path.read_bytes()), 'bytes': info.st_size}
    return result


class Ledger:
    def __init__(self, root, *, existing=False):
        self.root = checked_path(root)
        if not existing:
            self.root.mkdir(mode=0o700)
        private_inventory(self.root)

    def _read(self):
        inventory = private_inventory(self.root)
        names = sorted(inventory)
        if names != [f'{n:04d}.json' for n in range(1, len(names) + 1)]:
            raise ValueError('Ledger sequence invalid')
        previous, rows = '0' * 64, []
        for index, name in enumerate(names, 1):
            row = json.loads((self.root / name).read_bytes())
            checksum = row.pop('sha256', None)
            if row.get('sequence') != index or row.get('previous_sha256') != previous or digest(canonical(row)) != checksum:
                raise ValueError('Ledger chain invalid')
            previous = checksum
            rows.append({**row, 'sha256': checksum})
        return rows

    def append(self, state, case):
        if state not in {'INTENT', 'EXECUTED', 'VERIFIED'}:
            raise ValueError('Ledger state invalid')
        rows = self._read()
        prior = [row for row in rows if row['case']['case_id'] == case['case_id']]
        expected = ['INTENT', 'EXECUTED', 'VERIFIED']
        if len(prior) >= 3 or state != expected[len(prior)] or any(row['case'] != case for row in prior):
            raise ValueError('Ledger transition invalid')
        value = {'sequence': len(rows) + 1, 'previous_sha256': rows[-1]['sha256'] if rows else '0' * 64,
                 'state': state, 'case': case}
        value['sha256'] = digest(canonical(value))
        write_json(self.root / f'{len(rows) + 1:04d}.json', value)

    def read_complete(self):
        rows = self._read()
        if not rows:
            raise ValueError('Ledger missing')
        cases = {}
        for row in rows:
            case_id = row['case']['case_id']
            prior = cases.setdefault(case_id, [])
            if any(item['case'] != row['case'] for item in prior):
                raise ValueError('Ledger subject changed')
            prior.append(row)
        for prior in cases.values():
            if [r['state'] for r in prior] != ['INTENT', 'EXECUTED', 'VERIFIED']:
                raise ValueError('Ledger incomplete')
        return rows


def review_grants(rows, user, database):
    if (user, database) not in {('jr_source', SOURCE), ('jr_restore', TARGET)} or len(rows) != 2:
        raise ValueError('Unexpected account grants')
    usage = f'GRANT USAGE ON *.* TO `{user}`@`localhost`'
    scoped = [row for row in rows if row != usage]
    if usage not in rows or len(scoped) != 1 or 'WITH GRANT OPTION' in scoped[0]:
        raise ValueError('Unexpected account authority')
    expression = r'GRANT ([A-Z ,]+) ON `' + re.escape(database.replace('_', r'\_')) + r'`\.\* TO `' + user + r'`@`localhost`'
    match = re.fullmatch(expression, scoped[0])
    allowed = {'SELECT', 'INSERT', 'UPDATE', 'DELETE', 'CREATE', 'ALTER', 'INDEX', 'DROP',
               'REFERENCES', 'TRIGGER', 'SHOW VIEW', 'EVENT'}
    if user == 'jr_restore':
        allowed.add('LOCK TABLES')
    if match is None or not set(match[1].split(', ')) <= allowed:
        raise ValueError('Account escapes its fixed database')
    return True


def review_synthetic_dump(content, tables):
    """Review only this controlled, synthetic schema, not arbitrary SQL backups.

    Expand version comment bodies before inspecting executable statements. The
    target-only DB grant is an independent fence against cross-schema writes.
    """
    sql = content.decode('utf-8')
    expanded = re.sub(r'/\*!\d*\s?(.*?)\*/', r'\1', sql, flags=re.S)
    expanded = re.sub(r'/\*.*?\*/|(?m:^--[^\n]*$)', '', expanded, flags=re.S)
    if re.search(r'\b(?:USE|DEFINER|TRIGGER|PROCEDURE|FUNCTION|EVENT|VIEW)\b|\b(?:CREATE|DROP)\s+DATABASE\b|`[^`]+`\s*\.\s*`', expanded, re.I):
        raise ValueError('Synthetic dump scope invalid')
    definitions = re.findall(r'\bCREATE\s+TABLE\s+`([a-z0-9_]+)`', expanded, re.I)
    if len(definitions) != len(set(definitions)) or set(definitions) != set(tables):
        raise ValueError('Synthetic dump schema mismatch')
    return True


def verdict(checks, *, server_version, client_versions, execution_completed=False):
    verified = execution_completed is True and all(checks.get(name) is True for name in REQUIRED_CHECKS)
    return {'method_rehearsal_verified': verified, 'production_version_restore_verified': False,
            'production_version_reason': 'SERVER_VERSION_DIFFERS_FROM_PRODUCTION' if not server_version.startswith('8.4.')
                else 'DEPLOYED_EXACT_VERSION_AND_MIGRATION_IDENTITY_NOT_ATTESTED',
            'server_version': server_version, 'client_versions': client_versions, 'checks': checks, 'execution_completed': execution_completed is True}


def _run(args, *, env, stdout=None, stderr=None, stdin=None, input=None, timeout=60):
    result = subprocess.run(args, shell=False, env=env, stdin=stdin, input=input, stdout=stdout or subprocess.PIPE,
                            stderr=stderr or subprocess.PIPE, timeout=timeout, check=False)
    if result.returncode:
        raise ValueError('Private subprocess failed')
    return result.stdout


def _log(path):
    write_private(path, b'')
    return path.open('ab')


def _binary(path, name, expected, env):
    raw = Path(path)
    if not raw.is_absolute() or not raw.is_file() or not os.access(raw, os.X_OK):
        raise ValueError('Explicit executable required')
    options = ['--no-defaults'] + ([] if name == 'mysqld' else ['--no-login-paths'])
    output = _run([str(raw), *options, '--version'], env=env).decode()
    match = re.search(r'\b(?:Ver|Distrib)\s+(\d+\.\d+\.\d+)', output)
    if match is None or match[1] != expected or name not in output.lower():
        raise ValueError('Version mismatch')
    return match[1]


def _client(binary, defaults, database=None):
    args = [str(binary), '--defaults-file=' + str(defaults), '--no-login-paths', '--protocol=socket',
            '--local-infile=0', '--skip-reconnect', '--batch', '--raw', '--skip-column-names']
    if database:
        if database not in {SOURCE, TARGET}:
            raise ValueError('Database scope invalid')
        args.append(database)
    return args


def _option(value):
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"') + '"'


def _defaults(root, name, user, password, socket):
    path = root / name
    write_private(path, ('[client]\nuser=' + _option(user) + '\npassword=' + _option(password)
                         + '\nsocket=' + _option(socket) + '\nprotocol=socket\ndefault-character-set=utf8mb4\n').encode())
    return path


def _identity(mysql, root_defaults, root, process, env):
    raw = _run(_client(mysql, root_defaults), env=env, input=b'SELECT @@version,@@datadir,@@socket,@@skip_networking,@@event_scheduler,@@local_infile;\n')
    values = raw.decode().strip().split('\t')
    if len(values) != 6 or Path(values[1]).resolve() != (root / 'data').resolve() or values[2] != str(root / 's.sock') or values[3:] != ['1', 'OFF', '0']:
        raise ValueError('Instance identity mismatch')
    if process.poll() is not None or int((root / 'server.pid').read_text().strip()) != process.pid:
        raise ValueError('Instance process mismatch')
    return values[0]


def stop_owned_process(process):
    """Stop exactly the live handle this invocation created and require exit 0."""
    try:
        if process.poll() is not None:
            process.wait(timeout=10)
            return False  # An exit before our shutdown barrier is unexpected.
        process.terminate()
        return process.wait(timeout=30) == 0
    except subprocess.TimeoutExpired:
        # A forced stop preserves artifacts and is not a clean rehearsal result.
        try:
            process.kill()
            process.wait(timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
        return False
    except (OSError, subprocess.SubprocessError):
        return False


def run(args):
    from sqlalchemy.engine import URL
    env = clean_environment()
    phase = 'PRECHECK'
    root = None
    process = None
    handles = []
    checks = {name: False for name in REQUIRED_CHECKS}
    versions = []
    version = ''
    times = {}
    started = time.monotonic()
    outcome = None
    original_umask = os.umask(0o077)
    try:
        expected = args.expected_version
        if not re.fullmatch(r'\d+\.\d+\.\d+', expected) or args.scope != 'local-method-rehearsal':
            raise ValueError('Local method scope only')
        versions = [_binary(args.mysqld, 'mysqld', expected, env), _binary(args.mysql, 'mysql', expected, env),
                    _binary(args.mysqldump, 'mysqldump', expected, env)]
        worktree = checked_path(args.worktree_root)
        if worktree != BACKEND.parent or not (worktree / 'backend/alembic-v2.ini').is_file():
            raise ValueError('Use this checkout only')
        root = create_run_root(worktree, worktree / 'output' / ('jr-' + secrets.token_hex(4)))
        for name in ('data', 'media'):
            (root / name).mkdir(mode=0o700)
        write_json(root / 'scope.json', {'synthetic': True, 'scope': args.scope, 'production_access': False})
        phase = 'INITIALIZE'
        write_private(root / 'initialize.log', b'')
        write_private(root / 'server.log', b'')
        with _log(root / 'initialize-process.log') as log:
            _run([args.mysqld, '--no-defaults', '--initialize-insecure', '--datadir=' + str(root / 'data'),
                  '--log-error=' + str(root / 'initialize.log')], env=env, stdout=log, stderr=log, timeout=90)
        serverlog = _log(root / 'server-process.log')
        handles.append(serverlog)
        process = subprocess.Popen([args.mysqld, '--no-defaults', '--datadir=' + str(root / 'data'),
            '--socket=' + str(root / 's.sock'), '--skip-networking', '--mysqlx=OFF', '--event-scheduler=OFF',
            '--local-infile=OFF', '--pid-file=' + str(root / 'server.pid'), '--log-error=' + str(root / 'server.log')],
            stdout=serverlog, stderr=serverlog, env=env, shell=False)
        deadline = time.monotonic() + 45
        while not (root / 's.sock').exists():
            if process.poll() is not None or time.monotonic() > deadline:
                raise ValueError('Isolated server unavailable')
            time.sleep(.1)
        phase = 'BOOTSTRAP'
        passwords = [secrets.token_hex(32) for _ in range(3)]
        bootstrap_defaults = _defaults(root, 'bootstrap.cnf', 'root', '', root / 's.sock')
        # Check process/socket identity before the first DDL, including ALTER USER.
        version = _identity(args.mysql, bootstrap_defaults, root, process, env)
        if version.split('-')[0] != expected:
            raise ValueError('Running server version mismatch')
        sql = f"ALTER USER 'root'@'localhost' IDENTIFIED BY '{passwords[0]}';\n"
        for user, database, password in zip(('jr_source', 'jr_restore'), (SOURCE, TARGET), passwords[1:]):
            grant_database = database.replace('_', r'\_')
            restore_lock = ',LOCK TABLES' if user == 'jr_restore' else ''
            sql += f"CREATE USER '{user}'@'localhost' IDENTIFIED BY '{password}';\nCREATE DATABASE `{database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;\nGRANT SELECT,INSERT,UPDATE,DELETE,CREATE,ALTER,INDEX,DROP,REFERENCES,TRIGGER,SHOW VIEW,EVENT{restore_lock} ON `{grant_database}`.* TO '{user}'@'localhost';\n"
        _run(_client(args.mysql, bootstrap_defaults), env=env, input=sql.encode())
        root_defaults = _defaults(root, 'root.cnf', 'root', passwords[0], root / 's.sock')
        source_defaults = _defaults(root, 'source.cnf', 'jr_source', passwords[1], root / 's.sock')
        restore_defaults = _defaults(root, 'restore.cnf', 'jr_restore', passwords[2], root / 's.sock')
        version = _identity(args.mysql, root_defaults, root, process, env)
        if version.split('-')[0] != expected:
            raise ValueError('Running server version mismatch')
        tables = _run(_client(args.mysql, root_defaults), env=env, input=(
            "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema IN ('" + SOURCE + "','" + TARGET + "');").encode())
        if tables.strip() != b'0':
            raise ValueError('Databases must be empty')
        for defaults, user, database in ((source_defaults, 'jr_source', SOURCE), (restore_defaults, 'jr_restore', TARGET)):
            grants = _run(_client(args.mysql, defaults), env=env, input=b'SHOW GRANTS;').decode().strip().splitlines()
            review_grants(grants, user, database)
        checks['database_accounts_scoped_verified'] = True
        checks['isolated_instance_verified'] = checks['mysql_engine_verified'] = True
        cfg = {'root': str(root), 'socket': str(root / 's.sock'), 'synthetic': True,
               'source_url': URL.create('mysql+pymysql', username='jr_source', password=passwords[1], database=SOURCE,
                   query={'unix_socket': str(root / 's.sock'), 'charset': 'utf8mb4'}).render_as_string(hide_password=False),
               'target_url': URL.create('mysql+pymysql', username='jr_restore', password=passwords[2], database=TARGET,
                   query={'unix_socket': str(root / 's.sock'), 'charset': 'utf8mb4'}).render_as_string(hide_password=False),
               'jwt_secret': secrets.token_hex(32)}
        write_json(root / 'private-config.json', cfg)

        def worker(action):
            with _log(root / (action + '-process.log')) as log:
                _run([sys.executable, '-I', '-B', '-c',
                    'import sys;sys.path.insert(0,sys.argv[1]);from app.v2.release.joint_restore_fixture import worker;worker(sys.argv[2],sys.argv[3])',
                    str(BACKEND), str(root / 'private-config.json'), action], env=env, stdout=log, stderr=log, timeout=120)

        phase = 'MIGRATE'
        worker('migrate')
        phase = 'FIXTURE'
        worker('seed')
        worker('source-before')
        before = json.loads((root / 'source-before.json').read_bytes())
        checks['schema_verified'] = True
        checks['write_barrier_verified'] = True  # All writer subprocesses exited and engines disposed; no listeners/workers.
        times['writes_paused_at'] = datetime.now(timezone.utc).isoformat()
        phase = 'BACKUP'
        _identity(args.mysql, root_defaults, root, process, env)
        write_private(root / 'source-backup.env', ('V2_DATABASE_URL=' + cfg['source_url'] + '\nV2_PRIVATE_STORAGE_DIR=' + str(root / 'media') + '\n').encode())
        # Run the existing real mysqldump backup in a clean child environment.
        with _log(root / 'backup-process.log') as log:
            _run([sys.executable, '-I', '-B', '-c',
                'import sys;sys.path.insert(0,sys.argv[1]);from scripts import backup_v2;b=backup_v2.backup(sys.argv[2],sys.argv[3],writes_paused=True,mysqldump=sys.argv[4],timeout=60);assert b["engine"]=="mysql";backup_v2.verify(sys.argv[3])',
                str(BACKEND), str(root / 'source-backup.env'), str(root / 'bundle'), args.mysqldump], env=env, stdout=log, stderr=log, timeout=90)
        bundle_before = private_inventory(root / 'bundle')
        if any(root.glob('bundle/.backup-credentials-*')):
            raise ValueError('Temporary credentials retained')
        worker('source-after-backup')
        if json.loads((root / 'source-after-backup.json').read_bytes()) != before:
            raise ValueError('Source drift during backup')
        checks['real_dump_verified'] = True
        times['backup_completed_at'] = datetime.now(timezone.utc).isoformat()
        phase = 'STAGE'
        with _log(root / 'stage-process.log') as log:
            _run([sys.executable, '-I', '-B', '-c',
                'import sys;sys.path.insert(0,sys.argv[1]);from scripts import backup_v2;r=backup_v2.restore_stage(sys.argv[2],sys.argv[3]);assert r["database_imported"] is False;assert r["production_restored"] is False',
                str(BACKEND), str(root / 'bundle'), str(root / 'stage')], env=env, stdout=log, stderr=log)
        private_inventory(root / 'stage')
        checks['files_staged_verified'] = True
        times['staging_verified_at'] = datetime.now(timezone.utc).isoformat()
        phase = 'LEDGER'
        fixture = json.loads((root / 'fixture.json').read_bytes())
        ledger = Ledger(root / 'ledger')
        backup_instant = datetime.fromisoformat(times['backup_completed_at'])
        while datetime.now(timezone.utc).replace(microsecond=0) <= backup_instant:
            time.sleep(.05)
        requested_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        cases = [dict(case, backup_completed_at=times['backup_completed_at'], requested_at=requested_at) for case in fixture['cases']]
        write_json(root / 'post-backup-cases.json', cases)
        for case in cases:
            ledger.append('INTENT', case)
        phase = 'SOURCE_CLEANUP'
        worker('source-cleanup')
        for case in cases:
            ledger.append('EXECUTED', case)
        worker('source-verify-cleanup')
        for case in cases:
            ledger.append('VERIFIED', case)
        ledger_rows = ledger.read_complete()
        checks['independent_ledger_verified'] = True
        times['source_cleanup_verified_at'] = datetime.now(timezone.utc).isoformat()
        phase = 'IMPORT'
        _identity(args.mysql, root_defaults, root, process, env)
        count = _run(_client(args.mysql, restore_defaults, TARGET), env=env, input=b'SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE();')
        if count.strip() != b'0':
            raise ValueError('Restore target no longer empty')
        dump = root / 'stage/database.sql'
        review_synthetic_dump(dump.read_bytes(), set(before['tables']))
        if digest(dump.read_bytes()) != bundle_before['database.sql']['sha256']:
            raise ValueError('Staged dump drift')
        with dump.open('rb') as source, _log(root / 'import-process.log') as log:
            _run(_client(args.mysql, restore_defaults, TARGET), env=env, stdin=source, stdout=log, stderr=log, timeout=90)
        checks['database_imported'] = True
        times['database_imported_at'] = datetime.now(timezone.utc).isoformat()
        worker('target-before-replay')
        if json.loads((root / 'target-before-replay.json').read_bytes()) != before:
            raise ValueError('Full restored fingerprint mismatch')
        checks['pre_replay_database_media_verified'] = True
        phase = 'REPLAY'
        worker('target-replay')
        worker('target-verify-cleanup')
        worker('target-after-first-replay')
        worker('target-replay-again')
        worker('target-after-second-replay')
        if (root / 'target-after-first-replay.json').read_bytes() != (root / 'target-after-second-replay.json').read_bytes():
            raise ValueError('Replay is not idempotent')
        checks['deletion_replay_verified'] = checks['replay_idempotent_verified'] = True
        times['replay_verified_at'] = datetime.now(timezone.utc).isoformat()
        phase = 'VERIFY'
        worker('target-verify-again')
        summary = json.loads((root / 'target-verification.json').read_bytes())
        for key in ('foreign_keys_verified', 'media_verified', 'usage_verified', 'shared_boundaries_verified', 'access_verified'):
            if summary.get(key) is not True:
                raise ValueError('Restore verification incomplete')
            checks[key] = True
        if private_inventory(root / 'bundle') != bundle_before:
            raise ValueError('Immutable bundle changed')
        checks['bundle_immutable_verified'] = True
        times['verification_completed_at'] = datetime.now(timezone.utc).isoformat()
        write_json(root / 'evidence-digests.json', {'bundle_files': bundle_before,
                   'tool_source_sha256': {str(path.relative_to(BACKEND)): digest(path.read_bytes()) for path in
                       (Path(__file__), BACKEND / 'app/v2/release/joint_restore_fixture.py')},
                   'ledger_sha256': digest(canonical(ledger_rows)), 'migration_source_sha256':
                   digest(b''.join(p.read_bytes() for p in sorted((BACKEND / 'migrations-v2').rglob('*.py'))))})
        outcome = True
    except Exception:
        # Exceptions can include SQL and connection strings; never expose them publicly.
        if root is not None:
            import traceback
            write_private(root / ('failure-' + phase.lower() + '.log'), traceback.format_exc().encode())
        outcome = False
    finally:
        cleanup_ok = process is None
        if process is not None:
            cleanup_ok = stop_owned_process(process)
        for handle in handles:
            handle.close()
        checks['process_cleanup_verified'] = cleanup_ok
        times['process_cleanup_completed_at'] = datetime.now(timezone.utc).isoformat()
        if not cleanup_ok:
            outcome = False
            phase = 'PROCESS_CLEANUP'
        os.umask(original_umask)
    if root is not None:
        times['duration_seconds'] = round(time.monotonic() - started, 3)
        result = verdict(checks, server_version=version, client_versions=versions[1:], execution_completed=outcome is True)
        result.update({'synthetic': True, 'scope': 'local-method-rehearsal', 'run_directory': str(root),
            'production_database_accessed': False, 'offsite_backup_verified': False,
            'worker_recovery_verified': False, 'timing': times, 'stopped_phase': None if outcome else phase})
        write_json(root / 'result.json', result)
    if outcome and all(checks.values()):
        print('LOCAL_MYSQL_JOINT_RESTORE_REHEARSAL_VERIFIED')
        print(root / 'result.json')
        return 0
    print('JOINT_RESTORE_REHEARSAL_STOPPED phase=' + phase)
    if root is not None:
        print(root / 'result.json')
    return 1


class PrivateArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, 'JOINT_RESTORE_REHEARSAL_STOPPED phase=PRECHECK\n')


def main():
    parser = PrivateArgumentParser(description=__doc__)
    for option in ('worktree-root', 'mysqld', 'mysql', 'mysqldump', 'expected-version'):
        parser.add_argument('--' + option, required=True)
    parser.add_argument('--scope', choices=['local-method-rehearsal'], required=True)
    return run(parser.parse_args())


if __name__ == '__main__':
    raise SystemExit(main())
