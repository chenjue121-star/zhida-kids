"""Fail-closed contracts for the local-only joint restore rehearsal."""
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import stat
import tempfile

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'joint_restore_rehearsal.py'


def tool():
    assert SCRIPT.is_file(), 'the isolated restore rehearsal CLI has not been implemented'
    spec = spec_from_file_location('joint_restore_rehearsal', SCRIPT)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_no_inherited_database_provider_proxy_or_login_configuration():
    env = tool().clean_environment({'V2_DATABASE_URL': 'secret', 'MYSQL_PWD': 'secret',
        'HTTPS_PROXY': 'secret', 'HOME': '/private/real-user', 'PATH': '/untrusted', 'LANG': 'zh_CN.UTF-8'})
    assert env == {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8', 'PYTHONNOUSERSITE': '1'}


def test_root_is_exclusive_and_under_worktree_output():
    with tempfile.TemporaryDirectory(dir='/private/tmp', prefix='jrt-') as temporary:
        worktree = Path(temporary) / 'worktree'
        worktree.mkdir()
        (worktree / 'output').mkdir()
        root = worktree / 'output' / 'jr-1234abcd'
        assert tool().create_run_root(worktree, root) == root
        assert stat.S_IMODE(root.stat().st_mode) == 0o700
        with pytest.raises(ValueError):
            tool().create_run_root(worktree, root)
        with pytest.raises(ValueError):
            tool().create_run_root(worktree, Path(temporary) / 'jr-1234abcd')


def test_paths_reject_symlink_parent_hardlink_fifo_and_permissions(tmp_path):
    m = tool()
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    source = root / 'one'
    m.write_private(source, b'one')
    assert m.private_inventory(root)['one']['bytes'] == 3
    os.link(source, root / 'two')
    with pytest.raises(ValueError):
        m.private_inventory(root)
    (root / 'two').unlink()
    source.chmod(0o644)
    with pytest.raises(ValueError):
        m.private_inventory(root)
    source.chmod(0o600)
    link = tmp_path / 'link'
    link.symlink_to(root, target_is_directory=True)
    with pytest.raises(ValueError):
        m.private_inventory(link)
    os.mkfifo(root / 'fifo', 0o600)
    with pytest.raises(ValueError):
        m.private_inventory(root)


def test_result_requires_real_mysql_import_and_all_checks():
    m = tool()
    checks = {key: True for key in m.REQUIRED_CHECKS}
    result = m.verdict(checks, server_version='9.6.0', client_versions=['9.6.0', '9.6.0'], execution_completed=True)
    assert result['method_rehearsal_verified'] is True
    assert result['production_version_restore_verified'] is False
    assert result['production_version_reason'] == 'SERVER_VERSION_DIFFERS_FROM_PRODUCTION'
    for key in m.REQUIRED_CHECKS:
        failed = dict(checks, **{key: False})
        assert m.verdict(failed, server_version='9.6.0', client_versions=['9.6.0', '9.6.0'], execution_completed=True)['method_rehearsal_verified'] is False
    # No production identity/version fingerprint is supplied by this local-only CLI.
    assert m.verdict(checks, server_version='8.4.7', client_versions=['8.4.7', '8.4.7'], execution_completed=True)['production_version_restore_verified'] is False


def test_ledger_requires_fsynced_hash_chain_and_complete_cases(tmp_path):
    m = tool()
    ledger = m.Ledger(tmp_path / 'ledger')
    intent = {'case_id': 'jr-synthetic-account', 'kind': 'account_deletion', 'subject': 1}
    ledger.append('INTENT', intent)
    with pytest.raises(ValueError):
        ledger.read_complete()
    ledger.append('EXECUTED', intent)
    ledger.append('VERIFIED', intent)
    assert len(ledger.read_complete()) == 3
    path = sorted(ledger.root.glob('*.json'))[1]
    path.write_text(path.read_text().replace('EXECUTED', 'VERIFIED'))
    with pytest.raises(ValueError):
        ledger.read_complete()


@pytest.mark.parametrize('bad', [
    'USE zhida_kids_v2_production;',
    '/*!50003 CREATE*/ /*!50017 DEFINER=`root`@`localhost`*/ TRIGGER bad;',
    'CREATE DATABASE another;', 'DROP DATABASE another;',
    'INSERT INTO `another`.`users` VALUES (1);',
    'CREATE EVENT unwanted ON SCHEDULE EVERY 1 SECOND DO SELECT 1;',
])
def test_synthetic_dump_rejects_cross_database_and_executable_objects(bad):
    with pytest.raises(ValueError):
        tool().review_synthetic_dump(bad.encode(), {'users'})


def test_synthetic_dump_requires_all_expected_table_definitions():
    m = tool()
    sql = b'-- MySQL dump\nCREATE TABLE `users` (id int);\nINSERT INTO `users` VALUES (1);\n'
    assert m.review_synthetic_dump(sql, {'users'})
    with pytest.raises(ValueError):
        m.review_synthetic_dump(sql, {'users', 'families'})


def test_subprocess_failure_and_timeout_do_not_leak_synthetic_secrets():
    import subprocess
    import sys
    m = tool()
    sentinel = 'jr-synthetic-secret-not-for-public-output'
    with pytest.raises(ValueError) as failure:
        m._run([sys.executable, '-c', 'import sys;sys.stderr.write(sys.argv[1]);sys.exit(9)', sentinel], env=m.clean_environment())
    assert sentinel not in str(failure.value)
    with pytest.raises(subprocess.TimeoutExpired):
        m._run([sys.executable, '-c', 'import time;time.sleep(10)'], env=m.clean_environment(), timeout=.05)


def test_ledger_rejects_gap_missing_and_subject_drift(tmp_path):
    m = tool()
    ledger = m.Ledger(tmp_path / 'ledger')
    with pytest.raises(ValueError):
        ledger.read_complete()
    case = {'case_id': 'jr-synthetic-case', 'subject': 1}
    ledger.append('INTENT', case)
    with pytest.raises(ValueError):
        ledger.append('EXECUTED', dict(case, subject=2))
    ledger.append('EXECUTED', case)
    ledger.append('VERIFIED', case)
    (ledger.root / '0002.json').unlink()
    with pytest.raises(ValueError):
        ledger.read_complete()


def test_cli_requires_explicit_arguments_and_has_no_existing_instance_option():
    import subprocess
    import sys
    result = subprocess.run([sys.executable, '-B', str(SCRIPT)], capture_output=True, text=True)
    assert result.returncode != 0
    assert result.stderr.strip() == 'JOINT_RESTORE_REHEARSAL_STOPPED phase=PRECHECK'
    help_text = subprocess.run([sys.executable, '-B', str(SCRIPT), '--help'], capture_output=True, text=True).stdout
    assert '--existing-instance' not in help_text and '--database-url' not in help_text


def test_grant_review_requires_only_fixed_database_privileges():
    m = tool()
    allowed = ['GRANT USAGE ON *.* TO `jr_source`@`localhost`',
               r'GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, DROP ON `zhida\_kids\_v2\_jr\_source`.* TO `jr_source`@`localhost`']
    assert m.review_grants(allowed, 'jr_source', m.SOURCE)
    for bad in [allowed + ['GRANT SELECT ON *.* TO `jr_source`@`localhost`'],
                [allowed[0], allowed[1].replace(m.SOURCE.replace('_', r'\_'), m.TARGET.replace('_', r'\_'))],
                [allowed[0], allowed[1] + ' WITH GRANT OPTION']]:
        with pytest.raises(ValueError):
            m.review_grants(bad, 'jr_source', m.SOURCE)


def test_version_probe_ignores_client_login_paths(monkeypatch):
    from types import SimpleNamespace
    m = tool()
    calls = []
    def fake_run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=b'mysql Ver 9.6.0')
    monkeypatch.setattr(m.subprocess, 'run', fake_run)
    m._binary('/opt/homebrew/bin/mysql', 'mysql', '9.6.0', m.clean_environment())
    assert calls[0][1:3] == ['--no-defaults', '--no-login-paths']


def test_unknown_cli_argument_never_echoes_secret():
    import subprocess
    import sys
    sentinel = 'jr-synthetic-command-line-secret'
    result = subprocess.run([sys.executable, '-B', str(SCRIPT), '--worktree-root', '/unused', '--mysqld', '/unused', '--mysql', '/unused', '--mysqldump', '/unused', '--expected-version', '9.6.0', '--scope', 'local-method-rehearsal', '--unknown=' + sentinel], capture_output=True, text=True)
    assert result.returncode != 0
    assert sentinel not in result.stdout + result.stderr
    assert result.stderr.strip() == 'JOINT_RESTORE_REHEARSAL_STOPPED phase=PRECHECK'


def test_owned_process_timeout_kills_only_owned_handle_and_fails_clean_shutdown():
    import subprocess
    m = tool()
    class Owned:
        def __init__(self):
            self.calls = []
        def poll(self):
            return None
        def terminate(self):
            self.calls.append('terminate')
        def wait(self, timeout):
            self.calls.append('wait')
            if 'kill' not in self.calls:
                raise subprocess.TimeoutExpired('owned-mysqld', timeout)
            return -9
        def kill(self):
            self.calls.append('kill')
    owned = Owned()
    assert m.stop_owned_process(owned) is False
    assert owned.calls == ['terminate', 'wait', 'kill', 'wait']


def test_grant_review_rejects_unescaped_database_wildcards():
    m = tool()
    usage = 'GRANT USAGE ON *.* TO `jr_source`@`localhost`'
    wildcard = 'GRANT SELECT ON `zhida_kids_v2_jr_source`.* TO `jr_source`@`localhost`'
    with pytest.raises(ValueError):
        m.review_grants([usage, wildcard], 'jr_source', m.SOURCE)


def test_all_stage_checks_cannot_attest_an_incomplete_execution():
    m = tool()
    checks = {key: True for key in m.REQUIRED_CHECKS}
    result = m.verdict(checks, server_version='9.6.0', client_versions=['9.6.0', '9.6.0'])
    assert result['method_rehearsal_verified'] is False


@pytest.mark.parametrize('status', [-11, -15, 1, 0])
def test_owned_server_already_dead_is_never_a_clean_rehearsal(status):
    m = tool()
    class Dead:
        def poll(self):
            return status
        def wait(self, timeout):
            return status
    assert m.stop_owned_process(Dead()) is False


def test_owned_server_signal_during_graceful_shutdown_is_not_accepted():
    m = tool()
    class Interrupted:
        def poll(self):
            return None
        def terminate(self):
            pass
        def wait(self, timeout):
            return -11
    assert m.stop_owned_process(Interrupted()) is False


def test_restoring_existing_dump_allows_lock_tables_only_in_fixed_target():
    m = tool()
    target = [r'GRANT USAGE ON *.* TO `jr_restore`@`localhost`',
              r'GRANT SELECT, LOCK TABLES ON `zhida\_kids\_v2\_jr\_restore`.* TO `jr_restore`@`localhost`']
    assert m.review_grants(target, 'jr_restore', m.TARGET)
    source = [row.replace('jr_restore', 'jr_source').replace(r'jr\_restore', r'jr\_source') for row in target]
    with pytest.raises(ValueError):
        m.review_grants(source, 'jr_source', m.SOURCE)
