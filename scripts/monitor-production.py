#!/usr/bin/env python3
"""Single-run local monitor. No delivery, remediation, env reads or ACME orders.

Prepare only: check the example with --check-config. Sampling requires root,
confirmed container metadata and --sample. Runtime probes read aggregate SQL
state and briefly create/remove the existing private-media health probe.
"""
import argparse
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import selectors
import signal
import socket
import ssl
import stat
import subprocess
import time
from urllib.error import HTTPError
import urllib.request

DOMAIN = 'api.zhidakids.cn'
STATE_DIRECTORY = '/var/lib/zhida-v2-monitor'
LIMIT = 65536
CONFIG_KEYS = {'version', 'transport', 'state_directory', 'api_container',
               'worker_container', 'image_id', 'compose_working_dir', 'disk_paths', 'unconfigured_checks'}
BOOL_METRICS = {'api_ready', 'api_container', 'worker_container', 'worker_available',
                'renewal_timer', 'renewal_service'}
NUMBER_METRICS = {'queue_age_seconds', 'disk_free_percent', 'inode_free_percent', 'tls_days_remaining'}
METRICS = BOOL_METRICS | NUMBER_METRICS
COVERAGE = {'backup_last_success': 'not_configured', 'backup_target_verify': 'not_configured',
            'independent_deletion_register': 'not_configured'}
CODES = {'api_unavailable', 'api_container', 'worker_container', 'worker_unavailable',
         'worker_unknown', 'queue_wait', 'queue_unknown', 'disk_space', 'disk_unknown',
         'inode_space', 'inode_unknown', 'tls_expiry', 'tls_unknown', 'renewal_timer',
         'renewal_timer_unknown', 'renewal_result', 'renewal_result_unknown'}


class MonitorError(Exception):
    """Only fixed codes may cross the CLI boundary."""


def require(condition, code='CONFIG_INVALID'):
    if not condition:
        raise MonitorError(code)


def decode_json(raw):
    require(len(raw) <= LIMIT)
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result)
            result[key] = value
        return result
    def constant(_value):
        raise MonitorError('CONFIG_INVALID')
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


def absolute_path(value):
    return (isinstance(value, str) and 0 < len(value) <= 300 and
            not any(ord(c) < 32 or ord(c) >= 127 for c in value) and
            PurePosixPath(value).is_absolute() and '..' not in PurePosixPath(value).parts and
            str(PurePosixPath(value)) == value)


def validate_config(value):
    require(isinstance(value, dict) and set(value) == CONFIG_KEYS)
    require(type(value['version']) is int and value['version'] == 1)
    require(value['transport'] == 'disabled' and value['state_directory'] == STATE_DIRECTORY)
    require(value['unconfigured_checks'] == COVERAGE)
    require(isinstance(value['disk_paths'], list) and 1 <= len(value['disk_paths']) <= 4 and
            all(absolute_path(p) for p in value['disk_paths']) and
            len(set(value['disk_paths'])) == len(value['disk_paths']))
    require(isinstance(value['compose_working_dir'], str) and re.fullmatch(
        r'/opt/zhida/releases/[a-zA-Z0-9][a-zA-Z0-9_-]{0,100}/deploy', value['compose_working_dir']))
    for name in ('api_container', 'worker_container', 'image_id'):
        require(isinstance(value[name], str))
        require(value[name] != '', 'CONFIG_NOT_DEPLOYABLE')
    require(all(re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}', value[name])
                for name in ('api_container', 'worker_container')))
    require(value['api_container'] != value['worker_container'])
    require(re.fullmatch(r'sha256:[0-9a-f]{64}', value['image_id']))
    return value


def stop_process(process):
    # Descendants can retain stdout after the leader exits. Stop the whole
    # private group even then, including children that ignore TERM.
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    with suppress(subprocess.TimeoutExpired):
        process.wait(timeout=0.3)
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def run_command(arguments, deadline):
    """Bound bytes/time; discard stderr; fixed callers never use shell=True."""
    remaining = min(8, deadline - time.monotonic())
    require(remaining > 0, 'PROBE_UNAVAILABLE')
    end = time.monotonic() + remaining
    process = subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, start_new_session=True,
        env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C', 'LC_ALL': 'C', 'TZ': 'UTC'})
    data = bytearray()
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = end - time.monotonic()
                require(remaining > 0, 'PROBE_UNAVAILABLE')
                events = selector.select(remaining)
                require(events, 'PROBE_UNAVAILABLE')
                chunk = os.read(process.stdout.fileno(), min(4096, LIMIT + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                require(len(data) <= LIMIT, 'PROBE_UNAVAILABLE')
        return process.wait(timeout=max(0.001, end - time.monotonic())), bytes(data)
    finally:
        process.stdout.close()
        stop_process(process)


INSPECT_FORMAT = ('{"id":{{json .ID}},"status":{{json .State.Status}},"health":'
    '{{if .State.Health}}{{json .State.Health.Status}}{{else}}null{{end}},'
    '"image":{{json .Image}},"working_dir":'
    '{{json (index .Config.Labels "com.docker.compose.project.working_dir")}}}')

WORKER_SETUP = ("import runpy,signal,sys; "
    "signal.signal(signal.SIGALRM,signal.SIG_DFL); signal.alarm(6); "
    "sys.argv=['scripts/launch_check.py','--env-file','/dev/null','--worker-only']; ")
WORKER_PROBE = WORKER_SETUP + "runpy.run_path(sys.argv[0],run_name='__main__')"
# Container startup and imports can consume a large fraction of a second.
# Cross a whole-second boundary after loading the CLI, then run its unchanged
# checks against the real clock. No heartbeat, TTL or timestamp is rewritten.
WORKER_RECHECK = WORKER_SETUP + """
import time
main = runpy.run_path(sys.argv[0])['main']
from app.v2.core.database import load_metadata
from app.v2.release.checks import runtime_report
from app.v2.operations.service import runtime_status
from app.v2.media.storage import FileStorage
load_metadata()
time.sleep(1.05 - time.time() % 1)
sys.exit(main())
"""


def docker_sample(config, runner, deadline):
    health = []
    api_id = worker_id = None
    for service in ('api', 'worker'):
        try:
            code, raw = runner(['/usr/bin/docker', 'inspect', '--type', 'container',
                '--format', INSPECT_FORMAT, config[service + '_container']], deadline)
            data = decode_json(raw)
            require(code == 0 and isinstance(data, dict) and
                    set(data) == {'id', 'status', 'health', 'image', 'working_dir'} and
                    isinstance(data['id'], str) and re.fullmatch(r'[0-9a-f]{64}', data['id']))
            if service == 'api':
                api_id = data['id']
            else:
                require(data['id'] != api_id)
            matches = (data['status'] == 'running' and data['image'] == config['image_id'] and
                       data['working_dir'] == config['compose_working_dir'])
            health.append(bool(matches and data['health'] == 'healthy'))
            if service == 'worker' and matches:
                worker_id = data['id']
        except Exception:
            health.append(None)
    worker, queue = None, None
    if worker_id:
        try:
            # A replacement can take over the name between inspect and exec.
            command = ['/usr/bin/docker', 'exec', worker_id, 'python', '-c', WORKER_PROBE]
            code, raw = runner(command, deadline)
            worker, queue = parse_runtime(code, raw)
            # Older images write fractional heartbeats to a DATETIME(0) column.
            # Confirm an isolated negative once after the rounding window. Keep
            # the observed queue delay and fail closed on an inconclusive retry.
            if (worker is False and code == 1 and health[1] and
                    deadline - time.monotonic() > 8 and decode_json(raw)['storage_writable']):
                retry_code, retry_raw = runner([*command[:-1], WORKER_RECHECK], deadline)
                available, age = parse_runtime(retry_code, retry_raw)
                if age is not None:
                    queue = max(queue, age)
                if retry_code == 0 and available is True:
                    worker = True
        except Exception:
            pass
    return health[0], health[1], worker, queue


def count(value):
    return type(value) is int and 0 <= value <= 10**12


def parse_runtime(code, raw):
    try:
        data = decode_json(raw)
        fields = {'status', 'database_migrated', 'database_ready', 'storage_writable', 'worker_available', 'queue'}
        require(code in (0, 1) and isinstance(data, dict) and set(data) == fields)
        require(data['status'] in ('ready', 'not_ready'))
        require(all(type(data[key]) is bool for key in fields - {'status', 'queue'}))
        require((code == 0) == (data['status'] == 'ready'))
        require(data['status'] != 'ready' or all(data[k] for k in
            ('database_migrated', 'database_ready', 'storage_writable')))
        # SQL failure can occur after reading a heartbeat but before queue
        # aggregation. Neither dependent metric is complete in that case.
        if not data['database_migrated'] or not data['database_ready']:
            return None, None
        queue = data['queue']
        require(isinstance(queue, dict) and set(queue) == {'queued', 'running', 'oldest_queued_age_seconds'})
        require(count(queue['queued']) and count(queue['running']))
        age = queue['oldest_queued_age_seconds']
        require(age is None or count(age))
        require(queue['queued'] == 0 or age is not None)
        require(queue['queued'] != 0 or age is None)
        return data['worker_available'], age if age is not None else 0
    except Exception:
        return None, None


def upcoming_timer(value):
    # run_command pins LC_ALL=C and TZ=UTC. Avoid accepting an ambiguous
    # abbreviation or interpreting a timestamp in the monitor's own locale.
    match = re.fullmatch(r'([A-Za-z]{3}) (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) UTC', value)
    if not match:
        return None
    try:
        moment = datetime.fromisoformat(match.group(2)).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if match.group(1) != ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')[moment.weekday()]:
        return None
    return moment.timestamp() >= int(time.time())


def renewal_sample(runner, deadline):
    def fields(unit, names):
        try:
            args = ['/usr/bin/systemctl', 'show', unit, '--no-pager']
            args += ['--property=' + name for name in names]
            code, raw = runner(args, deadline)
            require(code == 0)
            rows = [line.split('=', 1) for line in raw.decode('ascii').splitlines()]
            require(all(len(row) == 2 for row in rows))
            result = dict(rows)
            require(set(result) == set(names) and len(rows) == len(names))
            require(all(len(value) <= 256 and not any(ord(c) < 32 or ord(c) > 126 for c in value)
                        for value in result.values()))
            return result
        except Exception:
            return None
    timer = fields('snap.certbot.renew.timer', ('ActiveState', 'NextElapseUSecRealtime'))
    service = fields('snap.certbot.renew.service',
                     ('Result', 'ExecMainStatus', 'ExecMainExitTimestampMonotonic'))
    timer_ok = service_ok = None
    if timer is not None:
        if timer['ActiveState'] != 'active':
            timer_ok = False
        else:
            timer_ok = upcoming_timer(timer['NextElapseUSecRealtime'])
    if service is not None:
        if service['Result'] not in ('', 'success') or (service['ExecMainStatus'].isdigit() and service['ExecMainStatus'] != '0'):
            service_ok = False
        elif (service['Result'] == 'success' and service['ExecMainStatus'] == '0' and
              service['ExecMainExitTimestampMonotonic'].isdigit() and
              int(service['ExecMainExitTimestampMonotonic']) > 0):
            service_ok = True
    return timer_ok, service_ok


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def probe_timeout(deadline):
    remaining = min(3, deadline - time.monotonic())
    require(remaining > 0, 'PROBE_UNAVAILABLE')
    return remaining


@contextmanager
def absolute_probe_deadline(deadline):
    """Bound the whole POSIX probe, including headers/body or TLS handshake.

    This dedicated CLI is single-threaded and normally has no caller timer.
    Preserve an existing timer's interval and elapsed countdown if supplied.
    """
    timeout = probe_timeout(deadline)
    previous_handler = signal.getsignal(signal.SIGALRM)
    previous_timer = signal.getitimer(signal.ITIMER_REAL)
    started = time.monotonic()
    if previous_timer[0] > 0:
        timeout = min(timeout, previous_timer[0])

    def expired(_signum, _frame):
        raise MonitorError('PROBE_UNAVAILABLE')

    signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, timeout)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)
        remaining, interval = previous_timer
        if remaining > 0:
            remaining = max(0.000001, remaining - (time.monotonic() - started))
        signal.setitimer(signal.ITIMER_REAL, remaining, interval)


def http_ready(deadline):
    with absolute_probe_deadline(deadline):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        for attempt in range(2):
            try:
                with opener.open('http://127.0.0.1:8001/ops/ready', timeout=probe_timeout(deadline)) as response:
                    if response.status != 200:
                        return False
                    body = response.read(1025)
                    return len(body) <= 1024 and decode_json(body) == {'status': 'ready'}
            except HTTPError as error:
                error.close()
                # This local endpoint also checks the same worker heartbeat.
                if error.code != 503 or attempt or deadline - time.monotonic() <= 0.55:
                    return False
                time.sleep(0.55)


def tls_days(now, deadline):
    with absolute_probe_deadline(deadline):
        with socket.create_connection(('127.0.0.1', 443), timeout=probe_timeout(deadline)) as connection:
            with ssl.create_default_context().wrap_socket(connection, server_hostname=DOMAIN) as tls:
                expires = ssl.cert_time_to_seconds(tls.getpeercert()['notAfter'])
                return math.floor((expires - now) / 86400)


def disk_percentages(paths):
    free, inodes = [], []
    for path in paths:
        info = os.statvfs(path)
        require(info.f_blocks > 0 and info.f_files > 0, 'PROBE_UNAVAILABLE')
        free.append(100 * info.f_bavail / info.f_blocks)
        inodes.append(100 * info.f_favail / info.f_files)
    return min(free), min(inodes)


def collect(config):
    deadline = time.monotonic() + 20
    result = dict.fromkeys(METRICS)
    # Each independent failure remains unknown; raw failures never leave this boundary.
    try:
        result['api_ready'] = http_ready(deadline)
    except Exception:
        pass
    try:
        values = docker_sample(config, run_command, deadline)
        for name, value in zip(('api_container', 'worker_container', 'worker_available', 'queue_age_seconds'), values):
            result[name] = value
    except Exception:
        pass
    try:
        result['disk_free_percent'], result['inode_free_percent'] = disk_percentages(config['disk_paths'])
    except Exception:
        pass
    try:
        result['tls_days_remaining'] = tls_days(time.time(), deadline)
    except Exception:
        pass
    try:
        result['renewal_timer'], result['renewal_service'] = renewal_sample(run_command, deadline)
    except Exception:
        pass
    return result


def new_state():
    return {'version': 1, 'samples': 0, 'api_failures': 0, 'issues': {}, 'events': [],
            'history_dropped': 0, 'sample': dict.fromkeys(METRICS), 'sampled_at': 0,
            'coverage': dict(COVERAGE), 'delivery_configured': False, 'delivery_tested': False}


def clean_sample(sample):
    result = dict.fromkeys(METRICS)
    for key in BOOL_METRICS:
        if type(sample.get(key)) is bool:
            result[key] = sample[key]
    for key in NUMBER_METRICS:
        value = sample.get(key)
        if type(value) in (int, float) and math.isfinite(value) and abs(value) <= 10**12:
            if key in ('disk_free_percent', 'inode_free_percent') and not 0 <= value <= 100:
                continue
            if key == 'queue_age_seconds' and value < 0:
                continue
            result[key] = value
    return result


def advance(previous, sample, now):
    data = clean_sample(sample)
    state = new_state()
    state['samples'] = min(10**12, previous['samples'] + 1)
    state['sampled_at'] = int(now)
    state['sample'] = data
    state['api_failures'] = 0 if data['api_ready'] is True else min(3, previous['api_failures'] + 1)
    issues = state['issues']
    if state['api_failures'] >= 3:
        issues['api_unavailable'] = 'critical'
    for key in ('api_container', 'worker_container'):
        if data[key] is not True:
            issues[key] = 'critical'

    def missing(code, incident):
        # Losing a measurement is a separate issue, not evidence of recovery.
        issues[code + '_unknown'] = 'critical' if code == 'tls' else 'warning'
        if incident in previous['issues']:
            issues[incident] = previous['issues'][incident]

    for key, code in (('worker_available', 'worker'), ('renewal_timer', 'renewal_timer'), ('renewal_service', 'renewal_result')):
        name = 'worker_unavailable' if key == 'worker_available' else code
        if data[key] is None:
            missing(code, name)
        elif data[key] is False:
            issues[name] = 'critical'
    for key, code, warning, critical, low in (
        ('queue_age_seconds', 'queue', 240, 600, False),
        ('disk_free_percent', 'disk', 20, 10, True),
        ('inode_free_percent', 'inode', 20, 10, True),
        ('tls_days_remaining', 'tls', 30, 14, True)):
        value = data[key]
        name = {'queue': 'queue_wait', 'disk': 'disk_space', 'inode': 'inode_space', 'tls': 'tls_expiry'}[code]
        if value is None:
            missing(code, name)
        elif (value <= warning if low else value >= warning):
            issues[name] = 'critical' if (value <= critical if low else value >= critical) else 'warning'
    events = list(previous['events'])
    for code in sorted(set(previous['issues']) | set(issues)):
        before, after = previous['issues'].get(code), issues.get(code)
        if before != after:
            events.append({'time': int(now), 'code': code, 'severity': after or 'recovered'})
    state['history_dropped'] = min(10**12, previous['history_dropped'] + max(0, len(events) - 100))
    state['events'] = events[-100:]
    return state


def validate_state(value):
    require(isinstance(value, dict) and set(value) == set(new_state()), 'STATE_INVALID')
    require(type(value['version']) is int and value['version'] == 1, 'STATE_INVALID')
    require(all(count(value[k]) for k in ('samples', 'sampled_at', 'history_dropped', 'api_failures')) and value['api_failures'] <= 3, 'STATE_INVALID')
    require(value['coverage'] == COVERAGE and value['delivery_configured'] is False and value['delivery_tested'] is False, 'STATE_INVALID')
    require(isinstance(value['sample'], dict) and set(value['sample']) == METRICS and clean_sample(value['sample']) == value['sample'], 'STATE_INVALID')
    require(isinstance(value['issues'], dict) and all(k in CODES and v in ('warning', 'critical') for k, v in value['issues'].items()), 'STATE_INVALID')
    require(isinstance(value['events'], list) and len(value['events']) <= 100, 'STATE_INVALID')
    for event in value['events']:
        require(isinstance(event, dict) and set(event) == {'time', 'code', 'severity'} and count(event['time']) and event['code'] in CODES and event['severity'] in ('warning', 'critical', 'recovered'), 'STATE_INVALID')
    return value


DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def open_directory(path, owner_uid, *, create=False, private=False):
    require(path.is_absolute() and '..' not in path.parts, 'STATE_UNSAFE')
    fd = os.open('/', DIRECTORY_FLAGS)
    try:
        for index, component in enumerate(path.parts[1:]):
            final = index == len(path.parts) - 2
            if create and final:
                with suppress(FileExistsError):
                    os.mkdir(component, mode=0o700, dir_fd=fd)
            child = os.open(component, DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            require(stat.S_ISDIR(info.st_mode) and info.st_uid in (0, owner_uid) and not info.st_mode & 0o022, 'STATE_UNSAFE')
            if final and private:
                require(info.st_uid == owner_uid and stat.S_IMODE(info.st_mode) == 0o700, 'STATE_UNSAFE')
        return fd
    except BaseException:
        os.close(fd)
        raise


def check_file(fd, owner_uid, *, private=True):
    info = os.fstat(fd)
    require(stat.S_ISREG(info.st_mode) and info.st_uid == owner_uid and info.st_nlink == 1 and not info.st_mode & 0o022, 'STATE_UNSAFE')
    if private:
        require(stat.S_IMODE(info.st_mode) == 0o600, 'STATE_UNSAFE')


class StateStore:
    """Root-only state/event ring; lock covers collection and atomic publication."""
    def __init__(self, path, owner_uid=0):
        self.path, self.owner_uid = Path(path), owner_uid
        self.fd = self.lock = None

    def __enter__(self):
        try:
            self.fd = open_directory(self.path, self.owner_uid, create=True, private=True)
            self.lock = os.open('.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=self.fd)
            check_file(self.lock, self.owner_uid)
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise MonitorError('STATE_UNSAFE_OR_BUSY') from None

    def __exit__(self, *_args):
        for name in ('lock', 'fd'):
            fd = getattr(self, name)
            if fd is not None:
                os.close(fd)
                setattr(self, name, None)

    def load(self):
        try:
            fd = os.open('state.json', os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=self.fd)
        except FileNotFoundError:
            return new_state()
        except OSError:
            raise MonitorError('STATE_UNSAFE') from None
        try:
            check_file(fd, self.owner_uid)
            require(os.fstat(fd).st_size <= LIMIT, 'STATE_INVALID')
            return validate_state(decode_json(os.read(fd, LIMIT + 1)))
        finally:
            os.close(fd)

    def save(self, value):
        validate_state(value)
        fresh = open_directory(self.path, self.owner_uid, private=True)
        try:
            require((os.fstat(fresh).st_dev, os.fstat(fresh).st_ino) ==
                    (os.fstat(self.fd).st_dev, os.fstat(self.fd).st_ino), 'STATE_UNSAFE')
        finally:
            os.close(fresh)
        # Recheck the existing target rather than replacing an unsafe link/file.
        self.load()
        raw = (json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode()
        require(len(raw) <= LIMIT, 'STATE_INVALID')
        name = '.state-' + secrets.token_hex(12)
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=self.fd)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, 'state.json', src_dir_fd=self.fd, dst_dir_fd=self.fd)
            os.fsync(self.fd)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(name, dir_fd=self.fd)


class Parser(argparse.ArgumentParser):
    def error(self, _message):
        raise MonitorError('CONFIG_INVALID')


def read_config(path, *, secure):
    require(path.is_absolute())
    parent = None
    try:
        if secure:
            parent = open_directory(path.parent, 0)
            fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
        else:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 16384)
            if secure:
                check_file(fd, 0, private=False)
            return validate_config(decode_json(os.read(fd, 16385)))
        finally:
            os.close(fd)
    finally:
        if parent is not None:
            os.close(parent)


def main(argv=None):
    try:
        parser = Parser(description='Prepare local aggregate monitoring. Delivery is always disabled.')
        parser.add_argument('--config', required=True, type=Path)
        modes = parser.add_mutually_exclusive_group(required=True)
        modes.add_argument('--check-config', action='store_true', help='Validate only; no state or service access')
        modes.add_argument('--sample', action='store_true', help='Explicit local collection; requires root and confirmed metadata')
        args = parser.parse_args(argv)
        if args.sample:
            require(os.geteuid() == 0, 'ROOT_REQUIRED')
        config = read_config(args.config, secure=args.sample)
        if args.check_config:
            print('CONFIG_VALID_NOT_DEPLOYED delivery_configured=false delivery_tested=false')
            return 0
        with StateStore(config['state_directory']) as store:
            state = advance(store.load(), collect(config), time.time())
            store.save(state)
        print('MONITOR_SAMPLE_RECORDED delivery_configured=false delivery_tested=false')
        return 1 if state['issues'] or state['api_failures'] else 0
    except (Exception, KeyboardInterrupt) as error:
        code = 'CONFIG_NOT_DEPLOYABLE' if isinstance(error, MonitorError) and str(error) == 'CONFIG_NOT_DEPLOYABLE' else 'MONITOR_NOT_RECORDED'
        print(code + ' delivery_configured=false delivery_tested=false')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
