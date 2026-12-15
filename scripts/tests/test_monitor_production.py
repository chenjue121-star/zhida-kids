"""Synthetic monitor checks; never use Docker, a network or production files."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/monitor-production.py'
NOW = 1792195200


def module():
    assert SCRIPT.exists(), 'monitor preparation is not implemented'
    spec = importlib.util.spec_from_file_location('monitor_production', SCRIPT)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def config():
    return {'version': 1, 'transport': 'disabled',
            'state_directory': '/var/lib/zhida-v2-monitor',
            'api_container': 'zhida-v2-api-1', 'worker_container': 'zhida-v2-worker-1',
            'image_id': 'sha256:' + 'a' * 64,
            'compose_working_dir': '/opt/zhida/releases/server-2026-10-07-private-input/deploy',
            'disk_paths': ['/', '/var/lib/docker'],
            'unconfigured_checks': {'backup_last_success': 'not_configured',
                'backup_target_verify': 'not_configured', 'independent_deletion_register': 'not_configured'}}


def sample():
    return dict(api_ready=True, api_container=True, worker_container=True,
                worker_available=True, queue_age_seconds=0,
                disk_free_percent=60, inode_free_percent=80, tls_days_remaining=80,
                renewal_timer=True, renewal_service=True)


@pytest.mark.parametrize('field,value', [('transport', 'smtp'), ('url', 'http://169.254.169.254'),
    ('command', ['sh', '-c', 'anything']), ('api_container', '-invalid'),
    ('worker_container', 'name; echo x'), ('image_id', 'latest'),
    ('state_directory', str(ROOT / 'media')), ('state_directory', '/var/lib/docker/monitor'),
    ('state_directory', '/etc/zhida'), ('disk_paths', ['relative']),
    ('compose_working_dir', '/tmp/arbitrary'), ('version', True)])
def test_rejects_unsafe_or_unknown_configuration(field, value):
    m = module()
    value_map = config()
    value_map[field] = value
    with pytest.raises(m.MonitorError):
        m.validate_config(value_map)


def test_example_is_explicitly_not_deployable_and_check_does_no_io(tmp_path, monkeypatch, capsys):
    m = module()
    example = ROOT / 'deploy/monitor.v2.example.json'
    assert example.exists()
    monkeypatch.setattr(m, 'collect', lambda *a: pytest.fail('config check collected data'))
    monkeypatch.setattr(m, 'StateStore', lambda *a, **kw: pytest.fail('config check opened state'))
    assert m.main(['--config', str(example), '--check-config']) == 2
    output = capsys.readouterr().out
    assert 'CONFIG_NOT_DEPLOYABLE' in output and 'delivery_configured=false' in output
    assert 'delivery_tested=false' in output


def test_good_config_check_never_samples_or_creates_state(tmp_path, monkeypatch, capsys):
    m = module()
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(config()))
    monkeypatch.setattr(m, 'collect', lambda *a: pytest.fail('unexpected collection'))
    monkeypatch.setattr(m, 'StateStore', lambda *a, **kw: pytest.fail('unexpected state'))
    assert m.main(['--config', str(path), '--check-config']) == 0
    assert 'CONFIG_VALID_NOT_DEPLOYED' in capsys.readouterr().out


def test_missing_or_unknown_cli_arguments_do_not_echo_values(capsys):
    m = module()
    assert m.main(['--secret', 'SENSITIVE_SYNTHETIC']) == 2
    captured = capsys.readouterr()
    assert 'SENSITIVE_SYNTHETIC' not in captured.out + captured.err


def test_three_failures_deduplicate_and_recovery_is_local():
    m = module()
    state = m.new_state()
    bad = {**sample(), 'api_ready': False}
    state = m.advance(state, bad, NOW)
    assert 'api_unavailable' not in state['issues'] and state['api_failures'] == 1
    state = m.advance(state, bad, NOW + 30)
    assert 'api_unavailable' not in state['issues']
    state = m.advance(state, bad, NOW + 60)
    assert state['issues']['api_unavailable'] == 'critical'
    count = len(state['events'])
    state = m.advance(state, bad, NOW + 90)
    assert len(state['events']) == count
    state = m.advance(state, sample(), NOW + 120)
    assert state['api_failures'] == 0 and 'api_unavailable' not in state['issues']
    assert state['events'][-1]['severity'] == 'recovered'
    assert state['delivery_configured'] is False and state['delivery_tested'] is False
    assert all(value == 'not_configured' for value in state['coverage'].values())


@pytest.mark.parametrize('field,value,code,severity', [
    ('queue_age_seconds', 241, 'queue_wait', 'warning'),
    ('queue_age_seconds', 601, 'queue_wait', 'critical'),
    ('disk_free_percent', 19, 'disk_space', 'warning'),
    ('disk_free_percent', 9, 'disk_space', 'critical'),
    ('inode_free_percent', 9, 'inode_space', 'critical'),
    ('tls_days_remaining', 29, 'tls_expiry', 'warning'),
    ('tls_days_remaining', 13, 'tls_expiry', 'critical'),
    ('tls_days_remaining', -1, 'tls_expiry', 'critical'),
    ('worker_available', False, 'worker_unavailable', 'critical'),
    ('renewal_timer', False, 'renewal_timer', 'critical'),
    ('renewal_service', False, 'renewal_result', 'critical'),
    ('worker_available', None, 'worker_unknown', 'warning'),
    ('queue_age_seconds', None, 'queue_unknown', 'warning'),
    ('disk_free_percent', None, 'disk_unknown', 'warning'),
    ('tls_days_remaining', None, 'tls_unknown', 'critical'),
    ('renewal_timer', None, 'renewal_timer_unknown', 'warning'),
    ('renewal_service', None, 'renewal_result_unknown', 'warning')])
def test_thresholds_and_missing_measurements_are_not_passes(field, value, code, severity):
    m = module()
    state = m.advance(m.new_state(), {**sample(), field: value}, NOW)
    assert state['issues'][code] == severity


def test_event_queue_is_bounded_and_escalation_is_recorded():
    m = module()
    state = m.new_state()
    for n in range(151):
        state = m.advance(state, {**sample(), 'queue_age_seconds': 241 if n % 2 else 601}, NOW + n)
    assert len(state['events']) == 100 and state['history_dropped'] == 51
    assert state['events'][-1]['severity'] == 'critical'


def test_runtime_json_accepts_exit_one_but_rejects_unexpected_or_private_output():
    m = module()
    runtime = {'status': 'not_ready', 'database_migrated': True, 'database_ready': True,
               'storage_writable': True, 'worker_available': False,
               'queue': {'queued': 2, 'running': 1, 'oldest_queued_age_seconds': 321}}
    assert m.parse_runtime(1, json.dumps(runtime).encode()) == (False, 321)
    for code, payload in [(2, runtime), (0, {**runtime, 'private': 'SENSITIVE'}),
                          (0, {**runtime, 'worker_available': 'true'}),
                          (0, {**runtime, 'queue': {'queued': 0, 'running': 0,
                              'oldest_queued_age_seconds': True}})]:
        assert m.parse_runtime(code, json.dumps(payload).encode()) == (None, None)
    assert m.parse_runtime(0, b'not json SENSITIVE') == (None, None)


def test_docker_identity_fence_and_fixed_worker_command(monkeypatch):
    m = module()
    calls = []
    def runner(args, deadline):
        calls.append(args)
        if args[1] == 'inspect':
            return 0, json.dumps({'id': 'b'*64 if args[-1] == config()['worker_container'] else 'c'*64,
                 'status': 'running', 'health': 'healthy',
                 'image': config()['image_id'], 'working_dir': config()['compose_working_dir']}).encode()
        # A rolling deployment can reuse the inspected name for a new container.
        assert args == ['/usr/bin/docker', 'exec', 'b'*64, 'python', '-c', m.WORKER_PROBE]
        return 0, json.dumps({'status': 'ready', 'database_migrated': True,
            'database_ready': True, 'storage_writable': True, 'worker_available': True,
            'queue': {'queued': 0, 'running': 0, 'oldest_queued_age_seconds': None}}).encode()
    assert m.docker_sample(config(), runner, 123) == (True, True, True, 0)
    assert all('Env' not in ' '.join(args) for args in calls)
    assert sum(args[1] == 'exec' for args in calls) == 1
    calls.clear()
    def wrong(args, deadline):
        calls.append(args)
        return 0, json.dumps({'id': 'b'*64 if args[-1] == config()['worker_container'] else 'c'*64,
                 'status': 'running', 'health': 'healthy',
                              'image': 'sha256:'+'b'*64, 'working_dir': config()['compose_working_dir']}).encode()
    assert m.docker_sample(config(), wrong, 123) == (False, False, None, None)
    assert not any(args[1] == 'exec' for args in calls)


@pytest.mark.parametrize('worker_id', [None, 'a'*12, '--privileged', 'c'*64])
def test_unverified_or_duplicate_worker_id_prevents_execution(worker_id):
    m = module()
    calls = []
    def runner(args, deadline):
        calls.append(args)
        return 0, json.dumps({'id': worker_id if args[-1] == config()['worker_container'] else 'c'*64,
            'status': 'running', 'health': 'healthy',
            'image': config()['image_id'], 'working_dir': config()['compose_working_dir']}).encode()
    api, worker, available, queue = m.docker_sample(config(), runner, 123)
    assert api and not worker and available is None and queue is None
    assert not any(args[1] == 'exec' for args in calls)


def test_probe_failures_never_persist_exception_text(monkeypatch):
    m = module()
    def fail(*args, **kwargs):
        raise RuntimeError('SENSITIVE_SYNTHETIC_EXCEPTION')
    for name in ('http_ready', 'tls_days', 'disk_percentages', 'docker_sample', 'renewal_sample'):
        monkeypatch.setattr(m, name, fail)
    result = m.collect(config())
    state = m.advance(m.new_state(), result, NOW)
    assert 'SENSITIVE' not in json.dumps(state)
    assert state['issues']


def test_systemd_safe_missing_fields_and_failure(monkeypatch):
    m = module()
    monkeypatch.setattr(m.time, 'time', lambda: NOW)
    def run(args, deadline):
        if 'snap.certbot.renew.timer' in args:
            return 0, b'ActiveState=active\nNextElapseUSecRealtime=Sun 2026-10-18 03:42:00 UTC\n'
        return 0, b'Result=success\nExecMainStatus=0\nExecMainExitTimestampMonotonic=12345\n'
    assert m.renewal_sample(run, 123) == (True, True)
    assert m.renewal_sample(lambda *a: (0,b''), 123) == (None,None)
    assert m.renewal_sample(lambda *a: (1,b'SENSITIVE'),123) == (None,None)


@pytest.mark.parametrize('timer,expected', [
    ('Sun 2026-10-18 03:42:00 UTC', True),
    ('Fri 2026-10-16 03:42:00 UTC', False),
    ('Sun 2026-10-18 99:42:00 UTC', None),
    ('Sun 2026-02-30 03:42:00 UTC', None),
    ('Mon 2026-10-18 03:42:00 UTC', None),
    ('Sun 2026-10-18 03:42:00 BAD', None),
])
def test_only_real_upcoming_timer_counts_as_scheduled(timer, expected, monkeypatch):
    m = module()
    monkeypatch.setattr(m.time, 'time', lambda: NOW)
    def run(args, deadline):
        if 'snap.certbot.renew.timer' in args:
            return 0, f'ActiveState=active\nNextElapseUSecRealtime={timer}\n'.encode()
        return 0, b'Result=success\nExecMainStatus=0\nExecMainExitTimestampMonotonic=1234\n'
    assert m.renewal_sample(run, 123) == (expected, True)


def test_systemd_dates_use_utc_even_when_host_timezone_differs():
    m = module()
    code, raw = m.run_command([sys.executable, '-c', "import os; print(os.getenv('TZ'))"],
                              m.time.monotonic()+3)
    assert (code, raw) == (0, b'UTC\n')


def test_state_secure_atomic_persistence_lock_and_no_links(tmp_path):
    m = module()
    path = tmp_path.resolve() / 'monitor'
    with m.StateStore(path, owner_uid=os.getuid()) as store:
        state = m.advance(m.new_state(), sample(), NOW)
        store.save(state)
        assert store.load() == state
        with pytest.raises(m.MonitorError):
            with m.StateStore(path, owner_uid=os.getuid()):
                pass
    assert stat.S_IMODE(path.stat().st_mode) == 0o700
    assert stat.S_IMODE((path/'state.json').stat().st_mode) == 0o600
    assert (path/'state.json').stat().st_nlink == 1
    (path/'state.json').rename(path/'keep')
    (path/'state.json').symlink_to(path/'keep')
    with m.StateStore(path, owner_uid=os.getuid()) as store:
        with pytest.raises(m.MonitorError):
            store.load()


def test_state_rejects_hardlinks_and_bad_permissions(tmp_path):
    m = module()
    path = tmp_path.resolve()/'monitor'
    with m.StateStore(path, owner_uid=os.getuid()) as store:
        store.save(m.new_state())
    os.link(path/'state.json', path/'alias')
    with m.StateStore(path, owner_uid=os.getuid()) as store:
        with pytest.raises(m.MonitorError):
            store.load()
    (path/'alias').unlink()
    (path/'state.json').chmod(0o644)
    with m.StateStore(path, owner_uid=os.getuid()) as store:
        with pytest.raises(m.MonitorError):
            store.load()


def test_templates_are_preparation_only():
    module()
    service = (ROOT/'deploy/systemd/zhida-v2-monitor.service.example').read_text()
    timer = (ROOT/'deploy/systemd/zhida-v2-monitor.timer.example').read_text()
    assert '--sample' in service and '--config /etc/zhida/monitor.v2.json' in service
    assert 'OnUnitActiveSec=30s' in timer
    assert 'SMTP' not in service and 'webhook' not in service


def test_http_probe_is_fixed_loopback_ignores_proxies_and_requires_exact_json(monkeypatch):
    m = module()
    from contextlib import nullcontext
    calls = []
    class Response:
        status = 200
        def read(self, limit):
            assert limit == 1025
            return b'{"status":"ready"}'
    class Opener:
        def open(self, url, timeout):
            calls.append(url)
            assert 0 < timeout <= 3
            return nullcontext(Response())
    def opener(*handlers):
        assert handlers[0].proxies == {}
        assert isinstance(handlers[1], m.NoRedirect)
        return Opener()
    monkeypatch.setattr(m.urllib.request, 'build_opener', opener)
    assert m.http_ready(m.time.monotonic()+10) is True
    assert calls == ['http://127.0.0.1:8001/ops/ready']
    monkeypatch.setattr(Response, 'read', lambda self, n: b'{"status":"ready","private":"SENSITIVE"}')
    assert m.http_ready(m.time.monotonic()+10) is False
    # A valid prefix padded to the read cap must not hide trailing bytes.
    monkeypatch.setattr(Response, 'read', lambda self, n: b'{"status":"ready"}'.ljust(n))
    assert m.http_ready(m.time.monotonic()+10) is False


def test_tls_probe_uses_system_trust_and_fixed_sni(monkeypatch):
    m = module()
    from contextlib import nullcontext
    class TLS:
        def getpeercert(self):
            return {'notAfter': 'Oct 20 00:00:00 2026 GMT'}
    class Context:
        verify_mode = m.ssl.CERT_REQUIRED
        check_hostname = True
        def wrap_socket(self, connection, server_hostname):
            assert server_hostname == 'api.zhidakids.cn'
            return nullcontext(TLS())
    def connection(address, timeout):
        assert address == ('127.0.0.1', 443)
        return nullcontext(object())
    monkeypatch.setattr(m.socket, 'create_connection', connection)
    monkeypatch.setattr(m.ssl, 'create_default_context', Context)
    now = m.ssl.cert_time_to_seconds('Oct 17 00:00:00 2026 GMT')
    assert m.tls_days(now, m.time.monotonic()+10) == 3


def test_subprocess_timeout_and_output_cap_reap_local_children():
    m = module()
    for args, budget in [([sys.executable, '-c', 'import time; time.sleep(5)'], .1),
                         ([sys.executable, '-c', 'print("x"*70000)'], 3)]:
        started = m.time.monotonic()
        with pytest.raises(m.MonitorError):
            m.run_command(args, started+budget)
        assert m.time.monotonic()-started < 2
    code, raw = m.run_command([sys.executable, '-c', 'print("safe")'], m.time.monotonic()+3)
    assert code == 0 and raw == b'safe\n'


def test_missing_systemd_fields_are_unknown_and_failed_run_is_abnormal():
    m = module()
    def run(args, deadline):
        if 'snap.certbot.renew.timer' in args:
            return 0, b'ActiveState=inactive\nNextElapseUSecRealtime=\n'
        return 0, b'Result=exit-code\nExecMainStatus=1\nExecMainExitTimestampMonotonic=1234\n'
    assert m.renewal_sample(run, 123) == (False, False)


def test_state_refuses_malformed_existing_data_without_overwriting(tmp_path):
    m = module()
    path = tmp_path.resolve()/'monitor'
    with m.StateStore(path, owner_uid=os.getuid()) as store:
        store.save(m.new_state())
    target = path/'state.json'
    target.write_text('{"private":"SENSITIVE"}')
    with m.StateStore(path, owner_uid=os.getuid()) as store:
        with pytest.raises(m.MonitorError):
            store.save(m.new_state())
    assert target.read_text() == '{"private":"SENSITIVE"}'


def test_runtime_rejects_age_when_queue_is_empty():
    m = module()
    payload = {'status': 'ready', 'database_migrated': True, 'database_ready': True,
               'storage_writable': True, 'worker_available': True,
               'queue': {'queued': 0, 'running': 0, 'oldest_queued_age_seconds': 400}}
    assert m.parse_runtime(0, json.dumps(payload).encode()) == (None, None)


def test_fifo_config_cannot_hang_the_configuration_check(tmp_path):
    module()
    path = tmp_path/'config.json'
    os.mkfifo(path, 0o600)
    result = subprocess.run([sys.executable, str(SCRIPT), '--config', str(path), '--check-config'],
                            capture_output=True, text=True, timeout=.8)
    assert result.returncode == 2 and 'MONITOR_NOT_RECORDED' in result.stdout


def test_linked_state_directory_is_rejected(tmp_path):
    m = module()
    path = tmp_path.resolve()/'real'
    path.mkdir(mode=0o700)
    link = tmp_path.resolve()/'link'
    link.symlink_to(path, target_is_directory=True)
    with pytest.raises(m.MonitorError):
        with m.StateStore(link, owner_uid=os.getuid()):
            pass


def test_malformed_next_timer_is_unknown():
    m = module()
    def run(args, deadline):
        if 'snap.certbot.renew.timer' in args:
            return 0, b'ActiveState=active\nNextElapseUSecRealtime=garbage\n'
        return 0, b'Result=success\nExecMainStatus=0\nExecMainExitTimestampMonotonic=1234\n'
    assert m.renewal_sample(run, 123) == (None, True)


def test_timeout_cleans_descendants_after_command_leader_exits(tmp_path):
    m = module()
    pid_file = tmp_path/'synthetic-child-pid'
    code = ("import os,signal,time; from pathlib import Path; "
            "pid=os.fork(); "
            "os._exit(0) if pid else None; "
            "signal.signal(signal.SIGTERM,signal.SIG_IGN); "
            "Path("+repr(str(pid_file))+").write_text(str(os.getpid())); time.sleep(5)")
    pid = None
    try:
        with pytest.raises(m.MonitorError):
            m.run_command([sys.executable, '-c', code], m.time.monotonic()+.2)
        pid = int(pid_file.read_text())
        for _ in range(30):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            m.time.sleep(.01)
        else:
            pytest.fail('a timed-out command left its descendant running')
    finally:
        if pid is not None:
            try:
                os.kill(pid, m.signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_worker_wrapper_terminates_a_blocked_runtime_inside_container(tmp_path):
    m = module()
    fake = tmp_path/'scripts'
    fake.mkdir()
    (fake/'launch_check.py').write_text('import time; time.sleep(30)')
    started = m.time.monotonic()
    result = subprocess.run([sys.executable, '-c', m.WORKER_PROBE], cwd=tmp_path,
                            capture_output=True, timeout=8)
    assert result.returncode == -m.signal.SIGALRM
    assert 5 <= m.time.monotonic()-started < 8
    assert result.stdout == b'' and result.stderr == b''


def test_example_explicitly_declares_missing_operational_evidence():
    module()
    example = json.loads((ROOT/'deploy/monitor.v2.example.json').read_text())
    assert example['unconfigured_checks'] == {
        'backup_last_success': 'not_configured', 'backup_target_verify': 'not_configured',
        'independent_deletion_register': 'not_configured'}


@pytest.mark.parametrize('failed_field', ['database_ready', 'database_migrated'])
def test_runtime_does_not_treat_partial_database_failure_as_healthy_metrics(failed_field):
    m = module()
    payload = {'status': 'not_ready', 'database_migrated': True, 'database_ready': True,
               'storage_writable': True, 'worker_available': True,
               'queue': {'queued': 0, 'running': 0, 'oldest_queued_age_seconds': None}}
    payload[failed_field] = False
    assert m.parse_runtime(1, json.dumps(payload).encode()) == (None, None)


def test_storage_failure_keeps_independent_database_aggregate_metrics():
    m = module()
    payload = {'status': 'not_ready', 'database_migrated': True, 'database_ready': True,
               'storage_writable': False, 'worker_available': True,
               'queue': {'queued': 3, 'running': 1, 'oldest_queued_age_seconds': 321}}
    assert m.parse_runtime(1, json.dumps(payload).encode()) == (True, 321)


@pytest.mark.parametrize('phase', ['http_headers', 'http_body', 'tls_connect', 'tls_handshake'])
def test_absolute_probe_deadline_stops_trickling_and_restores_alarm(phase, monkeypatch):
    m = module()
    from contextlib import nullcontext
    real_clock = m.time.monotonic
    def trickle():
        for _ in range(20):
            m.time.sleep(.01)
    class Response:
        status = 200
        def read(self, _limit):
            if phase == 'http_body':
                trickle()
            return b'{"status":"ready"}'
    class Opener:
        def open(self, _url, timeout):
            if phase == 'http_headers':
                trickle()
            return nullcontext(Response())
    class TLS:
        def getpeercert(self):
            return {'notAfter': 'Jan 05 05:58:58 2027 GMT'}
    class Context:
        def wrap_socket(self, connection, server_hostname):
            if phase == 'tls_handshake':
                trickle()
            return nullcontext(TLS())
    def connection(address, timeout):
        if phase == 'tls_connect':
            trickle()
        return nullcontext(object())
    monkeypatch.setattr(m.urllib.request, 'build_opener', lambda *a: Opener())
    monkeypatch.setattr(m.socket, 'create_connection', connection)
    monkeypatch.setattr(m.ssl, 'create_default_context', Context)
    monkeypatch.setattr(m, 'docker_sample', lambda *a: (True, True, True, 0))
    monkeypatch.setattr(m, 'disk_percentages', lambda *a: (80, 80))
    monkeypatch.setattr(m, 'renewal_sample', lambda *a: (True, True))
    if phase.startswith('http'):
        original = m.http_ready
        monkeypatch.setattr(m, 'http_ready', lambda deadline: original(real_clock()+.05))
        monkeypatch.setattr(m, 'tls_days', lambda *a: 80)
        metric = 'api_ready'
    else:
        original = m.tls_days
        monkeypatch.setattr(m, 'tls_days', lambda now, deadline: original(now, real_clock()+.05))
        monkeypatch.setattr(m, 'http_ready', lambda *a: True)
        metric = 'tls_days_remaining'
    previous_handler = m.signal.getsignal(m.signal.SIGALRM)
    previous_timer = m.signal.getitimer(m.signal.ITIMER_REAL)
    def caller_handler(*_args):
        pytest.fail('the caller alarm must not fire during the short test')
    m.signal.signal(m.signal.SIGALRM, caller_handler)
    m.signal.setitimer(m.signal.ITIMER_REAL, 10, 2)
    try:
        started = real_clock()
        result = m.collect(config())
        elapsed = real_clock()-started
        assert result[metric] is None, 'an over-budget trickle cannot report healthy'
        assert elapsed < .15, 'deadline must cover the full operation, not each socket read'
        assert m.signal.getsignal(m.signal.SIGALRM) is caller_handler
        delay, interval = m.signal.getitimer(m.signal.ITIMER_REAL)
        assert 9.7 < delay <= 10 and interval == 2
        state = m.advance(m.new_state(), result, NOW)
        assert 'SENSITIVE' not in json.dumps(state)
    finally:
        m.signal.setitimer(m.signal.ITIMER_REAL, 0)
        m.signal.signal(m.signal.SIGALRM, previous_handler)
        m.signal.setitimer(m.signal.ITIMER_REAL, *previous_timer)


def test_probe_exception_is_redacted_and_restores_alarm(monkeypatch):
    m = module()
    previous_handler = m.signal.getsignal(m.signal.SIGALRM)
    previous_timer = m.signal.getitimer(m.signal.ITIMER_REAL)
    def fail(*args, **kwargs):
        raise RuntimeError('SENSITIVE_SYNTHETIC_EXCEPTION')
    monkeypatch.setattr(m.urllib.request, 'build_opener', fail)
    monkeypatch.setattr(m.socket, 'create_connection', fail)
    monkeypatch.setattr(m, 'docker_sample', lambda *a: (True, True, True, 0))
    monkeypatch.setattr(m, 'disk_percentages', lambda *a: (80, 80))
    monkeypatch.setattr(m, 'renewal_sample', lambda *a: (True, True))
    result = m.collect(config())
    assert result['api_ready'] is None and result['tls_days_remaining'] is None
    assert m.signal.getsignal(m.signal.SIGALRM) == previous_handler
    assert m.signal.getitimer(m.signal.ITIMER_REAL) == previous_timer
    assert 'SENSITIVE' not in json.dumps(m.advance(m.new_state(), result, NOW))


def test_synthetic_outage_and_recovery_survive_restarting_the_sampler(tmp_path, monkeypatch):
    m = module()
    current = sample()
    monkeypatch.setattr(m, 'http_ready', lambda deadline: current['api_ready'])
    monkeypatch.setattr(m, 'docker_sample', lambda *a: (True, True, True, current['queue_age_seconds']))
    monkeypatch.setattr(m, 'disk_percentages', lambda *a: (60, 80))
    monkeypatch.setattr(m, 'tls_days', lambda *a: current['tls_days_remaining'])
    monkeypatch.setattr(m, 'renewal_sample', lambda *a: (True, True))

    def restart(step):
        with m.StateStore(tmp_path.resolve() / 'monitor', owner_uid=os.getuid()) as store:
            previous = store.load()
            state = m.advance(previous, m.collect(config()), NOW + step * 30)
            store.save(state)
            return store.load()

    assert restart(0)['events'] == []
    current.update(api_ready=False, queue_age_seconds=610, tls_days_remaining=22)
    for step in (1, 2):
        assert restart(step)['issues'] == {'queue_wait': 'critical', 'tls_expiry': 'warning'}
    failed = restart(3)
    assert failed['issues']['api_unavailable'] == 'critical'
    assert len(failed['events']) == 3
    assert restart(4)['events'] == failed['events']
    current.update(sample())
    recovered = restart(5)
    assert recovered['samples'] == 6 and not recovered['issues']
    assert len(recovered['events']) == 6
    assert {e['code'] for e in recovered['events'] if e['severity'] == 'recovered'} == set(failed['issues'])
    assert not recovered['delivery_configured'] and not recovered['delivery_tested']


@pytest.mark.parametrize('second,expected', [('ready', True), ('not_ready', False),
                                              ('malformed', False), ('timeout', False)])
def test_transient_heartbeat_rechecked_once_on_same_worker(monkeypatch, second, expected):
    m = module()
    calls, sleeps = [], []
    monkeypatch.setattr(m.time, 'sleep', sleeps.append)
    deadline = m.time.monotonic() + 20

    def runner(args, end):
        assert end == deadline
        if args[1] == 'inspect':
            return 0, json.dumps({'id': 'b'*64 if args[-1] == config()['worker_container'] else 'c'*64,
                'status': 'running', 'health': 'healthy', 'image': config()['image_id'],
                'working_dir': config()['compose_working_dir']}).encode()
        calls.append(args)
        mode = 'not_ready' if len(calls) == 1 else second
        if mode == 'timeout':
            raise TimeoutError
        if mode == 'malformed':
            return 0, b'{}'
        return int(mode != 'ready'), json.dumps({'status': mode, 'database_migrated': True,
            'database_ready': True, 'storage_writable': True, 'worker_available': mode == 'ready',
            'queue': {'queued': 1, 'running': 0,
                      'oldest_queued_age_seconds': 620 if len(calls) == 1 else 1}}).encode()

    assert m.docker_sample(config(), runner, deadline) == (True, True, expected, 620)
    assert calls == [['/usr/bin/docker', 'exec', 'b'*64, 'python', '-c', code]
                     for code in (m.WORKER_PROBE, m.WORKER_RECHECK)]
    assert sleeps == []  # Wait inside the second probe, after container startup.


@pytest.mark.parametrize('code,success,attempts', [(503, True, 2), (503, False, 2), (403, False, 1)])
def test_only_retry_local_503_within_original_deadline(monkeypatch, code, success, attempts):
    from contextlib import nullcontext
    from urllib.error import HTTPError
    m = module()
    calls, sleeps = [], []
    monkeypatch.setattr(m.time, 'sleep', sleeps.append)
    class Ready:
        status = 200
        def read(self, limit):
            return b'{"status":"ready"}'
    class Opener:
        def open(self, url, timeout):
            calls.append(url)
            if success and len(calls) == 2:
                return nullcontext(Ready())
            raise HTTPError(url, code, 'not ready', {}, None)
    monkeypatch.setattr(m.urllib.request, 'build_opener', lambda *a: Opener())
    assert m.http_ready(m.time.monotonic() + 10) is success
    assert calls == ['http://127.0.0.1:8001/ops/ready'] * attempts
    assert len(sleeps) == attempts-1


@pytest.mark.parametrize('health,writable,remaining', [('unhealthy', True, 20), ('healthy', False, 20),
                                                        ('healthy', True, 5)])
def test_no_worker_retry_when_unhealthy_storage_failed_or_budget_low(monkeypatch, health, writable, remaining):
    m = module()
    calls = []
    monkeypatch.setattr(m.time, 'sleep', lambda *a: pytest.fail('no retry expected'))
    def run(args, end):
        if args[1] == 'inspect':
            return 0, json.dumps({'id': 'b'*64 if args[-1] == config()['worker_container'] else 'c'*64,
                'status': 'running', 'health': health, 'image': config()['image_id'],
                'working_dir': config()['compose_working_dir']}).encode()
        calls.append(args)
        return 1, json.dumps({'status': 'not_ready', 'database_migrated': True,
            'database_ready': True, 'storage_writable': writable, 'worker_available': False,
            'queue': {'queued': 0, 'running': 0, 'oldest_queued_age_seconds': None}}).encode()
    assert m.docker_sample(config(), run, m.time.monotonic()+remaining)[2:] == (False, 0)
    assert len(calls) == 1


@pytest.mark.parametrize('available', [True, False])
def test_worker_confirmation_waits_after_imports_and_keeps_real_status(tmp_path, available):
    # Simulate a CLI whose imports finish 0.84 s into a second. Waiting before
    # docker exec would still let it observe the rounded-up heartbeat.
    m = module()
    (tmp_path/'scripts').mkdir()
    (tmp_path/'scripts/launch_check.py').write_text('''
import sys, time, types
clock = [100.0]
def load_metadata():
    clock[0] = 100.84
def sleep(delay):
    assert 0 < delay <= 1.1
    clock[0] += delay
def main():
    assert sys.argv[1:] == ['--env-file', '/dev/null', '--worker-only']
    assert 101.0 < clock[0] < 101.4
    print('checked')
    return '''+str(int(not available))+'''
time.time = lambda: clock[0]
time.sleep = sleep
sys.modules['app.v2.core.database'] = types.SimpleNamespace(load_metadata=load_metadata)
sys.modules['app.v2.release.checks'] = types.SimpleNamespace(runtime_report=None)
sys.modules['app.v2.operations.service'] = types.SimpleNamespace(runtime_status=None)
sys.modules['app.v2.media.storage'] = types.SimpleNamespace(FileStorage=None)
''')
    checked = subprocess.run([sys.executable, '-c', m.WORKER_RECHECK], cwd=tmp_path,
                             capture_output=True, timeout=8)
    assert checked.returncode == int(not available)
    assert checked.stdout == b'checked\n'


@pytest.mark.parametrize('metric,bad_value,issue,unknown', [
    ('worker_available', False, 'worker_unavailable', 'worker_unknown'),
    ('renewal_timer', False, 'renewal_timer', 'renewal_timer_unknown'),
    ('renewal_service', False, 'renewal_result', 'renewal_result_unknown'),
    ('queue_age_seconds', 800, 'queue_wait', 'queue_unknown'),
    ('disk_free_percent', 8, 'disk_space', 'disk_unknown'),
    ('inode_free_percent', 8, 'inode_space', 'inode_unknown'),
    ('tls_days_remaining', 10, 'tls_expiry', 'tls_unknown'),
])
def test_unknown_sample_preserves_prior_incident_until_confirmed_recovery(metric, bad_value, issue, unknown):
    m = module()
    bad = {**sample(), metric: bad_value}
    missing = {**sample(), metric: None}
    state = m.advance(m.new_state(), bad, NOW)
    for step in (1, 2):
        state = m.validate_state(m.advance(state, missing, NOW + step))
        assert state['sample'][metric] is None
        assert state['issues'].get(issue) == 'critical' and unknown in state['issues']
    state = m.advance(state, bad, NOW + 3)
    assert [e['severity'] for e in state['events'] if e['code'] == issue] == ['critical']
    state = m.advance(state, sample(), NOW + 4)
    assert not state['issues']
    assert state['events'][-1] == {'time': NOW + 4, 'code': issue, 'severity': 'recovered'}
