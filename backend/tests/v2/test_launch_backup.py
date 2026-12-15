"""Synthetic local fixtures only; MySQL dump execution is replaced by a spy."""
from contextlib import closing
from pathlib import Path
import hashlib
import json
import os
import sqlite3
import stat
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def backup_module():
    assert (ROOT / 'scripts' / 'backup_v2.py').is_file(), 'Release backup CLI is missing'
    from scripts import backup_v2
    return backup_v2


@pytest.fixture
def synthetic(tmp_path):
    db_path = tmp_path / 'synthetic.sqlite'
    with sqlite3.connect(db_path) as db:
        db.execute('CREATE TABLE synthetic (id INTEGER PRIMARY KEY, value TEXT)')
        db.execute('INSERT INTO synthetic(value) VALUES (?)', ('synthetic fixture only',))
    media = tmp_path / 'private-media'
    (media / 'families' / '1').mkdir(parents=True)
    (media / 'families' / '1' / 'synthetic.jpg').write_bytes(b'synthetic media bytes')
    env = tmp_path / 'fixture.env'
    env.write_text(f'V2_DATABASE_URL=sqlite:///{db_path}\nV2_PRIVATE_STORAGE_DIR={media}\nV2_JWT_SECRET=NEVER_INCLUDE_THIS\n', encoding='utf-8')
    env.chmod(0o600)
    return db_path, media, env


@pytest.fixture
def referenced_photo(synthetic):
    db_path, media, _ = synthetic
    content = b'private synthetic photo'
    digest = hashlib.sha256(content).hexdigest()
    key = f'families/1/{digest[:2]}/{digest}.jpg'
    with sqlite3.connect(db_path) as db:
        db.execute('CREATE TABLE media_assets (object_key TEXT NOT NULL, sha256 TEXT NOT NULL)')
        db.execute('INSERT INTO media_assets VALUES (?, ?)', (key, digest))
    photo = media / key
    photo.parent.mkdir()
    photo.write_bytes(content)
    return photo


def test_synthetic_sqlite_bundle_private_hash_verified_and_stage_does_not_overwrite(tmp_path, synthetic):
    module = backup_module()
    db, media, env = synthetic
    bundle = tmp_path / 'new-backup'
    manifest = module.backup(env, bundle, writes_paused=True)
    assert manifest['engine'] == 'sqlite' and manifest['writes_paused_declared'] is True
    assert 'database.sqlite' in manifest['files']
    assert 'media/families/1/synthetic.jpg' in manifest['files']
    assert 'NEVER_INCLUDE_THIS' not in (bundle / 'manifest.json').read_text()
    assert stat.S_IMODE(bundle.stat().st_mode) == 0o700
    for path in bundle.rglob('*'):
        assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
    assert module.verify(bundle) == manifest
    staged = tmp_path / 'new-restore-stage'
    module.restore_stage(bundle, staged)
    with sqlite3.connect(staged / 'database.sqlite') as restored:
        assert restored.execute('SELECT value FROM synthetic').fetchone() == ('synthetic fixture only',)
    assert (staged / 'media/families/1/synthetic.jpg').read_bytes() == b'synthetic media bytes'
    with pytest.raises(ValueError):
        module.restore_stage(bundle, staged)
    assert db.exists() and media.exists() and env.exists()


def simulate_mysql_source(module, monkeypatch, synthetic, dump=None):
    # Use the same SELECT against a real local database while keeping tests offline.
    import sqlalchemy
    db_path, media, env = synthetic
    env.write_text('V2_DATABASE_URL=mysql+pymysql://synthetic-user:SUPER_SECRET@127.0.0.1:3306/zhida_kids_v2_fixture\n'
                   f'V2_PRIVATE_STORAGE_DIR={media}\n', encoding='utf-8')

    def synthetic_dump(args, **kwargs):
        kwargs['stdout'].write(b'-- synthetic dump\n')
        return subprocess.CompletedProcess(args, 0, stderr=b'')

    def connect(url, **kwargs):
        assert url.database == 'zhida_kids_v2_fixture'
        return sqlalchemy.create_engine(f'sqlite:///{db_path}')

    monkeypatch.setattr(module, 'create_engine', connect, raising=False)
    monkeypatch.setattr(module.subprocess, 'run', dump or synthetic_dump)


def test_mysql_uses_private_defaults_file_and_no_credential_argv(tmp_path, synthetic, referenced_photo, monkeypatch):
    module = backup_module()
    _, _, env = synthetic
    calls = []
    private_files = []
    def dump(args, **kwargs):
        calls.append(args)
        assert args[1].startswith('--defaults-file=')
        defaults = Path(args[1].split('=', 1)[1])
        private_files.append(defaults)
        assert stat.S_IMODE(defaults.stat().st_mode) == 0o600
        content = defaults.read_text()
        assert 'password="SUPER_SECRET"' in content and 'user="synthetic-user"' in content
        assert all('SUPER_SECRET' not in item and 'synthetic-user' not in item for item in args)
        assert not any(item == '--databases' for item in args)
        assert '--single-transaction' in args
        assert kwargs.get('shell', False) is False
        kwargs['stdout'].write(b'-- Synthetic SQL fixture, no real MySQL connection\n')
        return subprocess.CompletedProcess(args, 0, stderr=b'')
    simulate_mysql_source(module, monkeypatch, synthetic, dump)
    bundle = tmp_path / 'mysql-backup'
    manifest = module.backup(env, bundle, writes_paused=True)
    assert manifest['engine'] == 'mysql' and 'database.sql' in manifest['files']
    assert len(calls) == 1 and all(not file.exists() for file in private_files)
    assert 'SUPER_SECRET' not in (bundle / 'manifest.json').read_text()
    assert 'synthetic-user' not in (bundle / 'manifest.json').read_text()
    monkeypatch.setattr(module, 'create_engine', lambda *a, **kw: pytest.fail('Verify and staging must be offline'),
                        raising=False)
    assert module.verify(bundle) == manifest
    staged = tmp_path / 'mysql-stage'
    module.restore_stage(bundle, staged)
    assert (staged / 'database.sql').is_file()  # Staging never connects/imports a target DB.
    assert len(calls) == 1


def test_rejects_unpaused_existing_nested_and_symlink_paths(tmp_path, synthetic):
    module = backup_module()
    _, media, env = synthetic
    output = tmp_path / 'must-not-exist'
    with pytest.raises(ValueError, match='paused'):
        module.backup(env, output, writes_paused=False)
    assert not output.exists()
    with pytest.raises(ValueError):
        module.backup(env, media / 'nested-backup', writes_paused=True)
    assert not (media / 'nested-backup').exists()
    output.mkdir()
    marker = output / 'preserve.txt'
    marker.write_text('existing')
    with pytest.raises(ValueError):
        module.backup(env, output, writes_paused=True)
    assert marker.read_text() == 'existing'
    link = media / 'unsafe-link'
    link.symlink_to(env)
    with pytest.raises(ValueError):
        module.backup(env, tmp_path / 'symlink-backup', writes_paused=True)
    assert not (tmp_path / 'symlink-backup').exists()


def test_nonregular_media_and_manifest_drift_refused(tmp_path, synthetic):
    module = backup_module()
    _, media, env = synthetic
    fifo = media / 'pipe'
    os.mkfifo(fifo)
    with pytest.raises(ValueError):
        module.backup(env, tmp_path / 'fifo-backup', writes_paused=True)
    fifo.unlink()
    bundle = tmp_path / 'backup'
    module.backup(env, bundle, writes_paused=True)
    (bundle / 'media/families/1/synthetic.jpg').write_bytes(b'changed')
    with pytest.raises(ValueError):
        module.verify(bundle)
    with pytest.raises(ValueError):
        module.restore_stage(bundle, tmp_path / 'restore')
    assert not (tmp_path / 'restore').exists()


def test_failed_dump_removes_owned_output_and_never_prints_stderr_secret(tmp_path, synthetic, monkeypatch, capsys):
    module = backup_module()
    _, media, env = synthetic
    env.write_text(f'V2_DATABASE_URL=mysql+pymysql://synthetic-user:SUPER_SECRET@127.0.0.1/zhida_kids_v2_fixture\nV2_PRIVATE_STORAGE_DIR={media}\n', encoding='utf-8')
    defaults = []
    def fail_dump(args, **kwargs):
        defaults.append(Path(args[1].split('=', 1)[1]))
        return subprocess.CompletedProcess(args, 1, stderr=b'MySQL failure includes SUPER_SECRET')
    monkeypatch.setattr(module.subprocess, 'run', fail_dump)
    bundle = tmp_path / 'failed'
    assert module.main(['backup', '--env-file', str(env), '--output-dir', str(bundle), '--writes-paused']) == 2
    printed = capsys.readouterr()
    assert 'SUPER_SECRET' not in printed.out + printed.err
    assert not bundle.exists() and all(not file.exists() for file in defaults)


def test_manifest_path_traversal_and_unlisted_files_refused(tmp_path, synthetic):
    module = backup_module()
    _, _, env = synthetic
    bundle = tmp_path / 'backup'
    module.backup(env, bundle, writes_paused=True)
    original = (bundle / 'manifest.json').read_text()
    manifest = json.loads(original)
    manifest['files']['../fixture.env'] = {'bytes': 1, 'sha256': '0' * 64}
    (bundle / 'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        module.verify(bundle)
    (bundle / 'manifest.json').write_text(original)
    (bundle / 'unlisted.env').write_text('unexpected')
    with pytest.raises(ValueError):
        module.verify(bundle)


def test_configuration_inside_media_is_not_backed_up(tmp_path, synthetic):
    module = backup_module()
    _, media, env = synthetic
    misplaced = media / 'private-runtime.env'
    misplaced.write_bytes(env.read_bytes())
    output = tmp_path / 'must-not-back-up-credentials'
    with pytest.raises(ValueError, match='configuration'):
        module.backup(misplaced, output, writes_paused=True)
    assert not output.exists()


def test_media_drift_during_dump_and_old_mysql_database_refused(tmp_path, synthetic, monkeypatch):
    module = backup_module()
    _, media, env = synthetic
    env.write_text(f'V2_DATABASE_URL=mysql+pymysql://synthetic-user:SUPER_SECRET@127.0.0.1/zhida_kids\nV2_PRIVATE_STORAGE_DIR={media}\n', encoding='utf-8')
    calls = []
    def dump(args, **kwargs):
        calls.append(args)
        kwargs['stdout'].write(b'-- synthetic SQL fixture\n')
        (media / 'unexpected-new-file.jpg').write_bytes(b'writer was still active')
        return subprocess.CompletedProcess(args, 0, stderr=b'')
    monkeypatch.setattr(module.subprocess, 'run', dump)
    with pytest.raises(ValueError, match='isolated'):
        module.backup(env, tmp_path / 'old-db', writes_paused=True)
    assert calls == [] and not (tmp_path / 'old-db').exists()
    env.write_text(f'V2_DATABASE_URL=mysql+pymysql://synthetic-user:SUPER_SECRET@127.0.0.1/zhida_kids_v2_fixture\nV2_PRIVATE_STORAGE_DIR={media}\n', encoding='utf-8')
    output = tmp_path / 'drifted'
    with pytest.raises(ValueError, match='inventory changed'):
        module.backup(env, output, writes_paused=True)
    assert len(calls) == 1 and not output.exists()


def test_unreadable_media_subtree_fails_instead_of_silently_skipping(tmp_path, synthetic, monkeypatch):
    module = backup_module()
    _, media, env = synthetic
    real_walk = module.os.walk
    def inaccessible(root, **kwargs):
        if Path(root) == media:
            if kwargs.get('onerror'):
                kwargs['onerror'](PermissionError('synthetic unreadable directory'))
            return iter(())
        return real_walk(root, **kwargs)
    monkeypatch.setattr(module.os, 'walk', inaccessible)
    output = tmp_path / 'incomplete-media-must-fail'
    with pytest.raises(ValueError, match='enumerat'):
        module.backup(env, output, writes_paused=True)
    assert not output.exists()


@pytest.mark.parametrize('engine', ['sqlite', 'mysql'])
@pytest.mark.parametrize('damage', ['empty_mount', 'wrong_contents'])
def test_backup_refuses_missing_or_corrupt_referenced_photo(
        tmp_path, synthetic, referenced_photo, engine, damage, monkeypatch):
    module = backup_module()
    _, media, env = synthetic
    if engine == 'mysql':
        simulate_mysql_source(module, monkeypatch, synthetic)
    if damage == 'empty_mount':
        media.rename(tmp_path / 'unmounted-volume')
        media.mkdir()
    else:
        referenced_photo.write_bytes(b'changed synthetic photo')
    bundle = tmp_path / 'backup'
    with pytest.raises(ValueError, match='media'):
        module.backup(env, bundle, writes_paused=True)
    assert not bundle.exists()


def test_mysql_unreadable_asset_table_refuses_backup_without_exposing_credentials(
        tmp_path, synthetic, monkeypatch, capsys):
    module = backup_module()
    _, _, env = synthetic
    simulate_mysql_source(module, monkeypatch, synthetic)
    bundle = tmp_path / 'missing-table'
    assert module.main(['backup', '--env-file', str(env), '--output-dir', str(bundle), '--writes-paused']) == 2
    printed = capsys.readouterr()
    assert 'SECRET' not in printed.out + printed.err
    assert not bundle.exists()


def test_sqlite_verify_and_stage_check_database_references_even_if_file_inventory_matches(
        tmp_path, synthetic, referenced_photo):
    module = backup_module()
    _, media, env = synthetic
    bundle, stage = tmp_path / 'backup', tmp_path / 'stage'
    manifest = module.backup(env, bundle, writes_paused=True)
    relative = 'media/' + referenced_photo.relative_to(media).as_posix()
    (bundle / relative).unlink()
    del manifest['files'][relative]
    (bundle / 'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match='media'):
        module.verify(bundle)
    with pytest.raises(ValueError, match='media'):
        module.restore_stage(bundle, stage)
    assert not stage.exists()


def test_sqlite_wal_backup_contains_committed_rows_without_sidecars(tmp_path, synthetic):
    module = backup_module()
    db_path, _, env = synthetic
    bundle, stage = tmp_path / 'backup', tmp_path / 'stage'
    with closing(sqlite3.connect(db_path)) as writer:
        assert writer.execute('PRAGMA journal_mode=WAL').fetchone() == ('wal',)
        writer.execute('PRAGMA wal_autocheckpoint=0')
        writer.execute("INSERT INTO synthetic(value) VALUES ('committed to WAL')")
        writer.commit()
        assert Path(str(db_path) + '-wal').stat().st_size > 0
        assert module.main(['backup', '--env-file', str(env), '--output-dir', str(bundle), '--writes-paused']) == 0
        assert writer.execute('PRAGMA journal_mode').fetchone() == ('wal',)
    assert module.main(['verify', '--bundle-dir', str(bundle)]) == 0
    assert module.main(['restore-stage', '--bundle-dir', str(bundle), '--output-dir', str(stage)]) == 0
    with closing(sqlite3.connect(stage / 'database.sqlite')) as db:
        assert db.execute('SELECT value FROM synthetic ORDER BY id DESC LIMIT 1').fetchone() == ('committed to WAL',)
    for directory in (bundle, stage):
        assert not list(directory.glob('database.sqlite-*'))
        assert set(module.verify(directory)['files']) == {'database.sqlite', 'media/families/1/synthetic.jpg'}


@pytest.mark.parametrize('rehearsal', [False, True])
def test_backup_omits_unpublished_uploads_and_aliases(tmp_path, synthetic, referenced_photo, rehearsal):
    from app.v2.release.rehearsal import backup_bundle

    database, media, env = synthetic
    alias = referenced_photo.with_name('.upload-abcdefgh')
    alias.hardlink_to(referenced_photo)
    abandoned = referenced_photo.with_name('.upload-12345678')
    abandoned.write_bytes(b'unpublished upload')
    bundle = tmp_path / 'clean-backup'
    if rehearsal:
        manifest = backup_bundle(database, media, bundle)
    else:
        manifest = backup_module().backup(env, bundle, writes_paused=True)
    assert not list(bundle.rglob('.upload-*'))
    assert not any('.upload-' in name for name in manifest['files'])
    assert 'media/' + referenced_photo.relative_to(media).as_posix() in manifest['files']
    assert alias.exists() and abandoned.exists()


@pytest.mark.parametrize('engine', ['sqlite', 'mysql', 'rehearsal'])
def test_legacy_restore_checks_full_bundle_and_flags_temporary_photos_for_gc(
        tmp_path, synthetic, referenced_photo, engine, monkeypatch):
    from app.v2.release import rehearsal as sqlite_rehearsal

    database, media, env = synthetic
    bundle = tmp_path / 'old-backup'
    if engine == 'rehearsal':
        manifest = sqlite_rehearsal.backup_bundle(database, media, bundle)
        restore = sqlite_rehearsal.restore_bundle
    else:
        if engine == 'mysql':
            simulate_mysql_source(backup_module(), monkeypatch, synthetic)
        manifest = backup_module().backup(env, bundle, writes_paused=True)
        restore = backup_module().restore_stage
    # Recreate a verified legacy backup containing an abandoned staging file.
    published = 'media/' + referenced_photo.relative_to(media).as_posix()
    abandoned = (bundle / published).with_name('.upload-oldstage')
    abandoned.write_bytes(b'abandoned private upload')
    abandoned.chmod(0o600)
    relative = abandoned.relative_to(bundle).as_posix()
    manifest['files'][relative] = {
        'bytes': abandoned.stat().st_size, 'sha256': hashlib.sha256(abandoned.read_bytes()).hexdigest()}
    (bundle / 'manifest.json').write_text(json.dumps(manifest))

    target = tmp_path / 'staged'
    status = restore(bundle, target)
    assert status.get('requires_media_gc') is True
    assert (target / published).read_bytes() == referenced_photo.read_bytes()
    assert (target / relative).read_bytes() == abandoned.read_bytes()
    assert json.loads((bundle / 'manifest.json').read_text()) == manifest and abandoned.exists()
    if engine == 'rehearsal':
        assert sqlite_rehearsal.verify_restored(bundle, target)
    else:
        assert not status['database_imported'] and not status['production_restored']
        assert backup_module().verify(target) == manifest
    abandoned.write_bytes(b'modified')
    with pytest.raises(ValueError, match='hash mismatch'):
        restore(bundle, tmp_path / 'blocked-stage')
    assert not (tmp_path / 'blocked-stage').exists()
