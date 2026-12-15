"""C2/C9. Use only synthetic photos and an isolated storage directory."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
import sys

import pytest

from app.v2.core.errors import DomainError
from app.v2.media.service import normalize_image
from app.v2.media.storage import FileStorage
from app.v2.operations.gc import collect_orphans
from test_b_worker_assets import photo
from test_launch_resource_operations import draft_item, limits, next_item, send


@pytest.mark.parametrize('stage', ['before_link', 'after_link'])
def test_interrupted_upload_counts_once_and_gc_removes_every_abandoned_name(
        stage, tmp_path, client, family_factory, auth):
    family, headers, path, first = draft_item(client, family_factory, auth, tmp_path)
    # Stop the child without running finally, on each side of atomic publication.
    crash = subprocess.run([sys.executable, '-c', """
import hashlib, os, sys
from app.v2.media.storage import FileStorage
link = os.link
def interrupt(source, dest):
    if sys.argv[3] == 'after_link':
        link(source, dest)
    os._exit(23)
os.link = interrupt
content = b'x' * 1024
FileStorage(sys.argv[1]).put(int(sys.argv[2]), hashlib.sha256(content).hexdigest(), content)
""", str(tmp_path), family['id'], stage], cwd=Path(__file__).resolve().parents[2])
    assert crash.returncode == 23
    temporary, = tmp_path.rglob('.upload-*')
    assert temporary.stat().st_size == 1024
    size = len(normalize_image(photo(), 'image/png')[0])
    limits(client, family_storage_max_bytes=1024 + size)
    assert send(client, headers, path, first['id']).status_code == 200
    second = next_item(client, headers, path)
    assert send(client, headers, path, second['id'], 'red').status_code == 413

    state = client.app.state
    assert collect_orphans(state.session_factory, state.storage, apply=True)['deleted'] == 0
    later = datetime.now(timezone.utc) + timedelta(days=2)
    count = 2 if stage == 'after_link' else 1
    dry = collect_orphans(state.session_factory, state.storage, now=later)
    assert dry['eligible'] == count and temporary.exists()
    result = collect_orphans(state.session_factory, state.storage, apply=True, now=later)
    assert result['deleted'] == count and result['referenced'] == 1
    assert not temporary.exists()
    assert send(client, headers, path, second['id'], 'red').status_code == 200


def test_recovery_unlinks_only_temporary_alias_of_referenced_photo(
        tmp_path, client, family_factory, auth):
    family, headers, path, first = draft_item(client, family_factory, auth, tmp_path)
    assert send(client, headers, path, first['id']).status_code == 200
    published, = tmp_path.rglob('*.jpg')
    alias = published.with_name('.upload-abcdefgh')
    alias.hardlink_to(published)
    symlink = published.with_name('.upload-bbbbbbbb')
    symlink.symlink_to(published)
    unrelated = tmp_path / alias.name
    unrelated.write_bytes(b'not in a storage shard')
    state = client.app.state
    key = alias.relative_to(tmp_path).as_posix()
    for action in (state.storage.get, state.storage.delete, state.storage.size):
        with pytest.raises(DomainError):
            action(key)
    later = datetime.now(timezone.utc) + timedelta(days=2)
    result = collect_orphans(state.session_factory, state.storage, apply=True,
                             now=later, family_id=int(family['id']))
    assert result['deleted'] == 1 and result['referenced'] == 1
    assert not alias.exists() and published.is_file() and symlink.is_symlink() and unrelated.exists()


def test_temporary_snapshot_rechecks_last_write_before_cleanup(tmp_path):
    storage = FileStorage(tmp_path)
    path = tmp_path / 'families/1/aa/.upload-abcdefgh'
    path.parent.mkdir(parents=True)
    path.write_bytes(b'initial')
    snapshot, = storage.objects()
    path.write_bytes(b'still uploading')
    assert not storage.delete_snapshot(snapshot, older_than=snapshot.modified_at + 1000)
    assert path.read_bytes() == b'still uploading'


def test_scan_failure_never_reduces_quota_or_reports_a_clean_gc(
        tmp_path, client, family_factory, auth, monkeypatch):
    family, headers, path, first = draft_item(client, family_factory, auth, tmp_path)
    assert send(client, headers, path, first['id']).status_code == 200
    published, = tmp_path.rglob('*.jpg')
    limits(client, family_storage_max_bytes=published.stat().st_size)
    second = next_item(client, headers, path)
    assert send(client, headers, path, second['id'], 'red').status_code == 413
    scan = os.scandir

    def fail_one_shard(directory):
        if os.fspath(directory) == str(published.parent):
            raise PermissionError('sensitive storage path')
        return scan(directory)

    with monkeypatch.context() as patch:
        patch.setattr(os, 'scandir', fail_one_shard)
        denied = send(client, headers, path, second['id'], 'red')
        assert denied.status_code == 503 and 'sensitive' not in denied.text
        state = client.app.state
        with pytest.raises(OSError):
            collect_orphans(state.session_factory, state.storage, apply=True)
        assert list(state.storage.objects(family_id=int(family['id']) + 1)) == []
    assert list(tmp_path.rglob('*.jpg')) == [published]
    assert send(client, headers, path, second['id'], 'red').status_code == 413


def test_unreadable_asset_while_backfilling_legacy_usage_also_blocks_upload(
        tmp_path, client, family_factory, auth, monkeypatch):
    from sqlalchemy import delete
    from app.v2.operations.models import MediaAssetSize

    _, headers, path, first = draft_item(client, family_factory, auth, tmp_path)
    assert send(client, headers, path, first['id']).status_code == 200
    state = client.app.state
    with state.session_factory.begin() as db:
        db.execute(delete(MediaAssetSize))

    def cannot_read_size(key):
        raise PermissionError('sensitive storage path')

    monkeypatch.setattr(state.storage, 'size', cannot_read_size)
    denied = send(client, headers, path, next_item(client, headers, path)['id'], 'red')
    assert denied.status_code == 503 and 'sensitive' not in denied.text
    assert len(list(tmp_path.rglob('*.jpg'))) == 1
