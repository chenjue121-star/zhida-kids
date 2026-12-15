"""Private media writes are transactional and orphan recovery is conservative."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from types import SimpleNamespace
from importlib.util import find_spec
import hashlib
import os

import pytest
from sqlalchemy import event, select

from app.v2.media.models import MediaAsset
from app.v2.media.storage import FileStorage
from app.v2.operations.models import FamilyRecognitionUsage, MediaAssetSize, WorkerHeartbeat
from app.v2.recognition.models import IntakeItem, RecognitionAttempt
from test_b_wardrobe_intake import batch, child
from test_b_worker_assets import photo, uploaded, worker, ClothesProvider


def draft_item(client, family_factory, auth, tmp_path):
    client.app.state.storage = FileStorage(tmp_path)
    family, users = family_factory()
    root, headers = '/v2/families/' + family['id'], auth(users[0])
    kid = child(client, root, headers)
    b = batch(client, root, headers, kid['id'])
    path = root + '/intake/batches/' + b['id']
    item = client.post(path + '/items', headers=headers,
        json={'client_id': uuid4().hex, 'source': 'album'}).json()
    return family, headers, path, item


def send(client, headers, path, iid, color='blue'):
    return client.put(path + '/items/' + str(iid) + '/upload',
        headers={**headers, 'Content-Type': 'image/png'}, content=photo(color))


def test_missing_item_does_not_publish_an_orphan(client, family_factory, auth, tmp_path):
    _, headers, path, _ = draft_item(client, family_factory, auth, tmp_path)
    assert send(client, headers, path, 999999).status_code == 404
    assert list(tmp_path.rglob('*.jpg')) == []


def test_discarded_item_does_not_publish_an_orphan(client, family_factory, auth, tmp_path):
    _, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    assert client.put(path + '/items/' + item['id'], headers=headers,
        json={'discarded': True, 'expected_version': item['version']}).status_code == 200
    assert send(client, headers, path, item['id']).status_code == 409
    assert list(tmp_path.rglob('*.jpg')) == []


def test_conflicting_upload_leaves_only_the_existing_photo(client, family_factory, auth, tmp_path):
    _, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    assert send(client, headers, path, item['id']).status_code == 200
    before = list(tmp_path.rglob('*.jpg'))
    assert send(client, headers, path, item['id'], 'red').status_code == 409
    assert list(tmp_path.rglob('*.jpg')) == before


def test_database_failure_removes_new_file(client, family_factory, auth, tmp_path, engine):
    _, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    def fail_attempt(connection, cursor, statement, parameters, context, many):
        if statement.startswith('INSERT INTO recognition_attempts'):
            raise RuntimeError('forced queue failure')
    event.listen(engine, 'before_cursor_execute', fail_attempt)
    try:
        with pytest.raises(RuntimeError, match='forced queue failure'):
            send(client, headers, path, item['id'])
    finally:
        event.remove(engine, 'before_cursor_execute', fail_attempt)
    assert list(tmp_path.rglob('*.jpg')) == []
    with client.app.state.session_factory() as db:
        assert db.get(IntakeItem, int(item['id'])).asset_id is None
        assert db.scalars(select(MediaAsset)).all() == []


def test_database_rollback_keeps_shared_photo(client, family_factory, auth, tmp_path, engine):
    _, headers, path, first = draft_item(client, family_factory, auth, tmp_path)
    assert send(client, headers, path, first['id']).status_code == 200
    existing_file = next(tmp_path.rglob('*.jpg'))
    original = existing_file.read_bytes()
    second = client.post(path + '/items', headers=headers,
        json={'client_id': uuid4().hex, 'source': 'album'}).json()
    def fail_attempt(connection, cursor, statement, parameters, context, many):
        if statement.startswith('INSERT INTO recognition_attempts'):
            raise RuntimeError('forced queue failure')
    event.listen(engine, 'before_cursor_execute', fail_attempt)
    try:
        with pytest.raises(RuntimeError, match='forced queue failure'):
            send(client, headers, path, second['id'])
    finally:
        event.remove(engine, 'before_cursor_execute', fail_attempt)
    assert existing_file.read_bytes() == original
    assert len(list(tmp_path.rglob('*.jpg'))) == 1


def test_worker_rechecks_permission_after_storage_before_external_call(
        client, family_factory, auth, tmp_path):
    from app.v2.families.models import Membership
    class Counting(ClothesProvider):
        calls = 0
        def recognize(self, image, content_type='image/jpeg'):
            self.calls += 1
            return super().recognize(image, content_type)
    provider = Counting()
    w = worker(client, tmp_path, provider)
    client.app.state.clock = w.clock
    family, users = family_factory(('admin', 'editor'))
    root, headers = '/v2/families/' + family['id'], auth(users[1])
    kid = child(client, root, auth(users[0]))
    uploaded(client, root, headers, kid)
    claim = w.claim()
    original = w.storage
    class RevokingRead:
        def get(self, key):
            image = original.get(key)
            with client.app.state.session_factory() as db:
                member = db.scalar(select(Membership).where(Membership.family_id == int(family['id']),
                    Membership.user_id == int(users[1]['user']['id'])))
                member.status = 'removed'
                db.commit()
            return image
    w.storage = RevokingRead()
    w.process(claim)
    assert provider.calls == 0


def limits(client, **changes):
    settings = client.app.state.settings.model_dump()
    client.app.state.settings = SimpleNamespace(**{**settings, **changes})


def next_item(client, headers, path):
    return client.post(path + '/items', headers=headers,
        json={'client_id': uuid4().hex, 'source': 'album'}).json()


def test_daily_family_limit_counts_different_items_and_replays_are_free(
        client, family_factory, auth, tmp_path):
    family, headers, path, first = draft_item(client, family_factory, auth, tmp_path)
    limits(client, family_recognition_daily_limit=1)
    assert send(client, headers, path, first['id']).status_code == 200
    assert send(client, headers, path, first['id']).status_code == 200
    second = next_item(client, headers, path)
    rejected = send(client, headers, path, second['id'])
    assert rejected.status_code == 429, rejected.text
    assert rejected.json()['error']['code'] == 'FAMILY_RECOGNITION_DAILY_LIMIT'
    with client.app.state.session_factory() as db:
        assert db.get(IntakeItem, int(second['id'])).asset_id is None
        assert len(db.scalars(select(RecognitionAttempt)).all()) == 1


def test_queue_limit_does_not_publish_or_charge_rejected_item(
        client, family_factory, auth, tmp_path):
    _, headers, path, first = draft_item(client, family_factory, auth, tmp_path)
    limits(client, family_pending_recognition_limit=1)
    assert send(client, headers, path, first['id']).status_code == 200
    second = next_item(client, headers, path)
    rejected = send(client, headers, path, second['id'], 'red')
    assert rejected.status_code == 429, rejected.text
    assert rejected.json()['error']['code'] == 'FAMILY_RECOGNITION_QUEUE_LIMIT'
    assert len(list(tmp_path.rglob('*.jpg'))) == 1


def test_storage_limit_is_family_total_and_equal_hash_reuse_is_free(
        client, family_factory, auth, tmp_path):
    from app.v2.media.service import normalize_image
    _, headers, path, first = draft_item(client, family_factory, auth, tmp_path)
    image_size = len(normalize_image(photo(), 'image/png')[0])
    limits(client, family_storage_max_bytes=image_size)
    assert send(client, headers, path, first['id']).status_code == 200
    same = next_item(client, headers, path)
    assert send(client, headers, path, same['id']).status_code == 200
    different = next_item(client, headers, path)
    rejected = send(client, headers, path, different['id'], 'red')
    assert rejected.status_code == 413, rejected.text
    assert rejected.json()['error']['code'] == 'FAMILY_STORAGE_LIMIT'
    assert len(list(tmp_path.rglob('*.jpg'))) == 1


def test_daily_allowance_resets_using_family_local_date(client, family_factory, auth, tmp_path):
    _, headers, path, first = draft_item(client, family_factory, auth, tmp_path)
    limits(client, family_recognition_daily_limit=1)
    client.app.state.clock = lambda: datetime(2026, 10, 1, 15, 59)
    assert send(client, headers, path, first['id']).status_code == 200
    client.app.state.clock = lambda: datetime(2026, 10, 1, 16, 1)
    second = next_item(client, headers, path)
    assert send(client, headers, path, second['id'], 'red').status_code == 200
    third = next_item(client, headers, path)
    assert send(client, headers, path, third['id'], 'green').status_code == 429


def test_rollback_does_not_consume_daily_allowance(client, family_factory, auth, tmp_path, engine):
    _, headers, path, first = draft_item(client, family_factory, auth, tmp_path)
    limits(client, family_recognition_daily_limit=1)
    def fail_attempt(connection, cursor, statement, parameters, context, many):
        if statement.startswith('INSERT INTO recognition_attempts'):
            raise RuntimeError('forced queue failure')
    event.listen(engine, 'before_cursor_execute', fail_attempt)
    try:
        with pytest.raises(RuntimeError, match='forced queue failure'):
            send(client, headers, path, first['id'])
    finally:
        event.remove(engine, 'before_cursor_execute', fail_attempt)
    assert send(client, headers, path, first['id']).status_code == 200


def gc_function():
    assert find_spec('app.v2.operations.gc') is not None, 'safe orphan recovery is missing'
    from app.v2.operations.gc import collect_orphans
    return collect_orphans


def test_orphan_gc_defaults_to_dry_run_and_honors_grace_and_references(
        client, family_factory, auth, tmp_path):
    collect = gc_function()
    _, headers, path, first = draft_item(client, family_factory, auth, tmp_path)
    assert send(client, headers, path, first['id']).status_code == 200
    storage = client.app.state.storage
    old_content, young_content = b'old orphan', b'young orphan'
    old = storage.put(1, hashlib.sha256(old_content).hexdigest(), old_content)
    young = storage.put(1, hashlib.sha256(young_content).hexdigest(), young_content)
    now = datetime.now(timezone.utc)
    os.utime(tmp_path / old, (now.timestamp() - 172800,) * 2)
    result = collect(client.app.state.session_factory, storage, now=now)
    assert result['eligible'] == 1 and result['deleted'] == 0
    assert storage.get(old) == old_content
    result = collect(client.app.state.session_factory, storage, now=now, apply=True)
    assert result['deleted'] == 1
    assert not (tmp_path / old).exists()
    assert storage.get(young) == young_content
    assert len(list(tmp_path.rglob('*.jpg'))) == 2


def test_gc_does_not_follow_or_delete_symlinks(client, tmp_path):
    collect = gc_function()
    storage = FileStorage(tmp_path / 'media')
    content = b'outside private fixture'
    key = storage.put(7, hashlib.sha256(content).hexdigest(), content)
    external = tmp_path / 'keep.jpg'
    external.write_bytes(content)
    asset = storage.root / key
    asset.unlink()
    asset.symlink_to(external)
    result = collect(client.app.state.session_factory, storage, grace_seconds=0, apply=True)
    assert result['deleted'] == 0
    assert external.read_bytes() == content and asset.is_symlink()
    assert hasattr(storage, 'delete'), 'explicit validated delete is missing'
    from app.v2.core.errors import DomainError
    with pytest.raises(DomainError):
        storage.delete(key)


def test_gc_rechecks_references_after_scan(client, family_factory, auth, tmp_path):
    collect = gc_function()
    family, _, _, _ = draft_item(client, family_factory, auth, tmp_path)
    storage = client.app.state.storage
    content = b'newly referenced private fixture'
    sha = hashlib.sha256(content).hexdigest()
    key = storage.put(int(family['id']), sha, content)
    original_objects = storage.objects
    def late_reference():
        snapshots = list(original_objects())
        with client.app.state.session_factory() as db:
            db.add(MediaAsset(family_id=int(family['id']), sha256=sha, object_key=key, width=1, height=1))
            db.commit()
        yield from snapshots
    storage.objects = late_reference
    result = collect(client.app.state.session_factory, storage, grace_seconds=0, apply=True)
    assert result['deleted'] == 0
    assert storage.get(key) == content


def test_worker_records_idle_and_completed_heartbeats(client, tmp_path):
    w = worker(client, tmp_path)
    assert w.run_once() is False
    with client.app.state.session_factory() as db:
        beats = db.scalars(select(WorkerHeartbeat)).all()
        assert len(beats) == 1, 'idle workers need a durable heartbeat'
        assert beats[0].state == 'idle' and beats[0].heartbeat_at == w.clock()


def test_runtime_status_detects_stale_worker_and_cleans_storage_probe(client, tmp_path):
    assert find_spec('app.v2.operations.service') is not None, 'runtime checks are missing'
    from app.v2.operations.service import runtime_status
    storage = FileStorage(tmp_path)
    now = datetime(2026, 10, 2)
    result = runtime_status(client.app.state.session_factory, storage, client.app.state.settings, now=now)
    assert result['status'] == 'not_ready' and result['storage_writable'] is True
    assert result['worker_available'] is False
    assert list(tmp_path.iterdir()) == []
    with client.app.state.session_factory() as db:
        db.add(WorkerHeartbeat(worker_id='fixture-worker', heartbeat_at=now, started_at=now, state='idle'))
        db.commit()
    result = runtime_status(client.app.state.session_factory, storage, client.app.state.settings, now=now)
    assert result['status'] == 'ready'
    result = runtime_status(client.app.state.session_factory, storage, client.app.state.settings,
        now=now + timedelta(seconds=121))
    assert result['status'] == 'not_ready'


def test_automatic_retry_cannot_bypass_family_daily_provider_budget(client, family_factory, auth, tmp_path):
    from app.v2.integrations.recognition import RecognitionFailure
    class Flaky(ClothesProvider):
        calls = 0
        def recognize(self, image, content_type='image/jpeg'):
            self.calls += 1
            raise RecognitionFailure('RATE_LIMITED', '稍后重试', retryable=True)
    family, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    limits(client, family_recognition_daily_limit=1)
    now = [datetime(2026, 10, 2)]
    client.app.state.clock = lambda: now[0]
    assert send(client, headers, path, item['id']).status_code == 200
    from app.v2.jobs.worker import RecognitionWorker
    provider = Flaky()
    w = RecognitionWorker(client.app.state.session_factory, client.app.state.storage, provider,
        clock=lambda: now[0], settings=client.app.state.settings)
    assert w.run_once()
    now[0] += timedelta(seconds=10)
    assert w.run_once()
    assert provider.calls == 1, 'automatic retries must consume the same family budget'
    with client.app.state.session_factory() as db:
        assert db.get(IntakeItem, int(item['id'])).error['code'] == 'FAMILY_RECOGNITION_DAILY_LIMIT'
        assert db.get(FamilyRecognitionUsage, (int(family['id']), now[0].date())).recognition_requests == 1


def test_provider_work_on_a_new_day_also_uses_that_days_budget(client, family_factory, auth, tmp_path):
    family, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    limits(client, family_recognition_daily_limit=1)
    now = [datetime(2026, 10, 1, 15, 59)]
    client.app.state.clock = lambda: now[0]
    assert send(client, headers, path, item['id']).status_code == 200
    now[0] = datetime(2026, 10, 1, 16, 1)
    second = next_item(client, headers, path)
    assert send(client, headers, path, second['id'], 'red').status_code == 200
    from app.v2.jobs.worker import RecognitionWorker
    class Counting(ClothesProvider):
        calls = 0
        def recognize(self, image, content_type='image/jpeg'):
            self.calls += 1
            return super().recognize(image, content_type)
    provider = Counting()
    w = RecognitionWorker(client.app.state.session_factory, client.app.state.storage, provider,
        clock=lambda: now[0], settings=client.app.state.settings)
    assert w.run_once()
    assert provider.calls == 0
    assert w.run_once()
    assert provider.calls == 1


def test_worker_does_not_send_pixels_after_the_item_reference_is_removed(
        client, family_factory, auth, tmp_path):
    _, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    now = datetime(2026, 10, 2)
    client.app.state.clock = lambda: now
    assert send(client, headers, path, item['id']).status_code == 200
    from app.v2.jobs.worker import RecognitionWorker
    class Counting(ClothesProvider):
        calls = 0
        def recognize(self, image, content_type='image/jpeg'):
            self.calls += 1
            return super().recognize(image, content_type)
    provider = Counting()
    original = client.app.state.storage
    class RemovingRead:
        def get(self, key):
            image = original.get(key)
            with client.app.state.session_factory() as db:
                db.get(IntakeItem, int(item['id'])).asset_id = None
                db.commit()
            return image
    w = RecognitionWorker(client.app.state.session_factory, RemovingRead(), provider, clock=lambda: now)
    assert w.run_once()
    assert provider.calls == 0


def test_reupload_restores_missing_original_without_spending_another_allowance(
        client, family_factory, auth, tmp_path):
    _, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    limits(client, family_recognition_daily_limit=1)
    assert send(client, headers, path, item['id']).status_code == 200
    original = next(tmp_path.rglob('*.jpg'))
    data = original.read_bytes()
    original.unlink()
    assert send(client, headers, path, item['id']).status_code == 200
    assert original.exists(), 'an idempotent upload must restore missing bytes'
    assert original.read_bytes() == data


def test_reusing_an_existing_orphan_does_not_double_count_its_disk_bytes(
        client, family_factory, auth, tmp_path):
    from app.v2.media.service import normalize_image
    family, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    content, digest, _, _ = normalize_image(photo(), 'image/png')
    client.app.state.storage.put(int(family['id']), digest, content)
    limits(client, family_storage_max_bytes=len(content))
    result = send(client, headers, path, item['id'])
    assert result.status_code == 200, result.text
    assert len(list(tmp_path.rglob('*.jpg'))) == 1


def test_retry_route_uses_the_same_family_budget(client, family_factory, auth, tmp_path):
    _, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    limits(client, family_recognition_daily_limit=1)
    assert send(client, headers, path, item['id']).status_code == 200
    assert client.post(path + '/items/' + item['id'] + '/recognition', headers=headers).status_code == 202
    with client.app.state.session_factory() as db:
        db.get(IntakeItem, int(item['id'])).status = 'failed'
        db.scalar(select(RecognitionAttempt)).status = 'failed'
        db.commit()
    rejected = client.post(path + '/items/' + item['id'] + '/recognition', headers=headers)
    assert rejected.status_code == 429, rejected.text


def set_guardian(client, headers, accepted):
    response = client.post('/v2/privacy/consents', headers=headers, json={
        'version': client.app.state.settings.privacy_policy_version, 'accepted': True, 'guardian': accepted})
    assert response.status_code == 200, response.text
    assert response.json()['guardian_accepted'] is accepted


@pytest.mark.parametrize('phase', ['before_upload', 'during_decode'])
def test_missing_guardian_stops_upload_without_publishing_or_spending_quota(
        client, family_factory, auth, tmp_path, monkeypatch, phase):
    from app.v2.media import router as media_router
    from app.v2.operations.models import RecognitionReservation
    from app.v2.privacy.models import PrivacyConsent

    _, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    limits(client, privacy_enforce=True, privacy_operator='Test operator',
           privacy_contact_email='privacy@example.invalid', family_recognition_daily_limit=1)
    set_guardian(client, headers, phase == 'during_decode')
    normalize = media_router.normalize_image
    decoded = []

    def normalize_and_withdraw(*args):
        decoded.append(True)
        result = normalize(*args)
        with client.app.state.session_factory.begin() as db:
            db.scalar(select(PrivacyConsent)).guardian_accepted = False
        return result

    with monkeypatch.context() as patch:
        patch.setattr(media_router, 'normalize_image', normalize_and_withdraw)
        rejected = send(client, headers, path, item['id'])
    assert rejected.status_code == 403, rejected.text
    assert rejected.json()['error']['code'] == 'GUARDIAN_CONSENT_REQUIRED'
    assert bool(decoded) == (phase == 'during_decode')
    assert list(tmp_path.rglob('*.jpg')) == []
    with client.app.state.session_factory() as db:
        saved = db.get(IntakeItem, int(item['id']))
        assert saved.asset_id is None and saved.generation == 0 and saved.version == item['version']
        for model in (MediaAsset, MediaAssetSize, RecognitionAttempt, RecognitionReservation, FamilyRecognitionUsage):
            assert db.scalar(select(model)) is None

    set_guardian(client, headers, True)
    uploaded = send(client, headers, path, item['id'])
    assert uploaded.status_code == 200 and uploaded.json()['status'] == 'queued'
    assert send(client, headers, path, item['id']).json() == uploaded.json()
    with client.app.state.session_factory() as db:
        assert db.scalars(select(FamilyRecognitionUsage)).one().recognition_requests == 1


def test_editor_retry_requires_renewed_guardian_consent_before_second_reservation(
        client, family_factory, auth, tmp_path):
    from app.v2.jobs.worker import RecognitionWorker
    from app.v2.operations.models import RecognitionReservation

    family, users = family_factory(('admin', 'editor'))
    root, headers = '/v2/families/' + family['id'], auth(users[1])
    kid = child(client, root, auth(users[0]))
    client.app.state.storage = FileStorage(tmp_path)
    client.app.state.clock = lambda: datetime(2026, 10, 2)
    limits(client, privacy_enforce=True, privacy_operator='Test operator',
           privacy_contact_email='privacy@example.invalid', family_recognition_daily_limit=2)
    set_guardian(client, headers, True)
    _, item, path = uploaded(client, root, headers, kid)
    retry = path + '/items/' + item['id'] + '/recognition'
    w = RecognitionWorker(client.app.state.session_factory, client.app.state.storage, ClothesProvider(),
                          clock=client.app.state.clock, settings=client.app.state.settings)
    set_guardian(client, headers, False)
    assert w.claim() is None
    failed = client.get(path, headers=headers).json()
    assert failed['items'][0]['status'] == 'failed'
    rejected = client.post(retry, headers=headers)
    assert rejected.status_code == 403, rejected.text
    assert rejected.json()['error']['code'] == 'GUARDIAN_CONSENT_REQUIRED'
    assert client.get(path, headers=headers).json() == failed
    with client.app.state.session_factory() as db:
        assert db.scalars(select(FamilyRecognitionUsage)).one().recognition_requests == 1
        assert db.scalars(select(RecognitionAttempt)).one().error['code'] == 'PERMISSION_REVOKED'
        assert len(db.scalars(select(RecognitionReservation)).all()) == 1

    set_guardian(client, headers, True)
    queued = client.post(retry, headers=headers)
    assert queued.status_code == 202 and queued.json()['status'] == 'queued'
    assert client.post(retry, headers=headers).json() == queued.json()
    assert w.run_once()
    assert client.get(path, headers=headers).json()['items'][0]['status'] == 'succeeded'
    with client.app.state.session_factory() as db:
        assert db.scalars(select(FamilyRecognitionUsage)).one().recognition_requests == 2


def test_retry_failure_preserves_last_daily_slot_and_cannot_exceed_limit(
        client, family_factory, auth, tmp_path, engine):
    from app.v2.operations.models import RecognitionReservation

    _, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    limits(client, privacy_enforce=True, privacy_operator='Test operator',
           privacy_contact_email='privacy@example.invalid', family_recognition_daily_limit=2)
    set_guardian(client, headers, True)
    w = worker(client, tmp_path)  # Unconfigured provider fails locally.
    client.app.state.clock = w.clock
    retry = path + '/items/' + item['id'] + '/recognition'
    assert send(client, headers, path, item['id']).status_code == 200
    assert w.run_once()

    def assert_charged(count):
        with client.app.state.session_factory() as db:
            assert db.scalars(select(FamilyRecognitionUsage)).one().recognition_requests == count
            assert len(db.scalars(select(RecognitionReservation)).all()) == count
            assert db.get(IntakeItem, int(item['id'])).generation == count

    def fail_reservation(connection, cursor, statement, parameters, context, many):
        if statement.startswith('INSERT INTO recognition_reservations'):
            raise RuntimeError('forced reservation failure')

    event.listen(engine, 'before_cursor_execute', fail_reservation)
    try:
        with pytest.raises(RuntimeError, match='forced reservation failure'):
            client.post(retry, headers=headers)
    finally:
        event.remove(engine, 'before_cursor_execute', fail_reservation)
    assert_charged(1)
    assert client.post(retry, headers=headers).status_code == 202
    assert w.run_once()
    assert_charged(2)
    rejected = client.post(retry, headers=headers)
    assert rejected.status_code == 429, rejected.text
    assert rejected.json()['error']['code'] == 'FAMILY_RECOGNITION_DAILY_LIMIT'
    assert_charged(2)


def test_database_commit_failure_rolls_back_file_and_ledgers(
        client, family_factory, auth, tmp_path, engine):
    _, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    fired = []
    def fail_commit(connection):
        if not fired:
            fired.append(True)
            raise RuntimeError('forced commit failure')
    event.listen(engine, 'commit', fail_commit)
    try:
        with pytest.raises(RuntimeError, match='forced commit failure'):
            send(client, headers, path, item['id'])
    finally:
        event.remove(engine, 'commit', fail_commit)
    assert list(tmp_path.rglob('*.jpg')) == []
    with client.app.state.session_factory() as db:
        assert db.scalars(select(MediaAssetSize)).all() == []
        assert db.scalars(select(FamilyRecognitionUsage)).all() == []


def test_rollback_cleanup_preserves_a_concurrently_committed_reference(
        client, family_factory, auth, tmp_path, engine, monkeypatch):
    from app.v2.operations import media
    family, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    original_remove = media.remove_unreferenced
    def concurrently_referenced(sessions, storage, fid, key):
        with sessions() as db:
            db.add(MediaAsset(family_id=fid, sha256=key.rsplit('/', 1)[1][:-4],
                object_key=key, width=32, height=24))
            db.commit()
        return original_remove(sessions, storage, fid, key)
    monkeypatch.setattr(media, 'remove_unreferenced', concurrently_referenced)
    def fail_attempt(connection, cursor, statement, parameters, context, many):
        if statement.startswith('INSERT INTO recognition_attempts'):
            raise RuntimeError('forced queue failure')
    event.listen(engine, 'before_cursor_execute', fail_attempt)
    try:
        with pytest.raises(RuntimeError, match='forced queue failure'):
            send(client, headers, path, item['id'])
    finally:
        event.remove(engine, 'before_cursor_execute', fail_attempt)
    assert len(list(tmp_path.rglob('*.jpg'))) == 1
    with client.app.state.session_factory() as db:
        assert len(db.scalars(select(MediaAsset)).all()) == 1


def test_gc_fences_files_touched_since_the_scan(client, tmp_path):
    collect = gc_function()
    storage = FileStorage(tmp_path)
    content = b'old orphan with renewed writer'
    key = storage.put(7, hashlib.sha256(content).hexdigest(), content)
    old = datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp()
    os.utime(tmp_path / key, (old,) * 2)
    original_objects = storage.objects
    def renewed():
        snapshot = list(original_objects())
        os.utime(tmp_path / key, None)
        yield from snapshot
    storage.objects = renewed
    result = collect(client.app.state.session_factory, storage,
        now=datetime(2026, 10, 3), apply=True)
    assert result['deleted'] == 0 and result['skipped'] == 1
    assert storage.get(key) == content


def test_worker_cli_failure_logs_only_a_safe_event(client, monkeypatch, tmp_path, caplog):
    import sys
    from app.v2.core import config, database
    from app.v2.jobs import worker as worker_module
    monkeypatch.setattr(config, 'V2Settings', lambda: client.app.state.settings)
    monkeypatch.setattr(database, 'build_engine', lambda url: SimpleNamespace(dispose=lambda: None))
    monkeypatch.setattr(database, 'session_factory', lambda engine: 'sessions')
    monkeypatch.setattr(worker_module, 'provider_from_settings', lambda settings: None)
    class FailingWorker:
        def __init__(self, *args, **kwargs):
            pass
        def run_once(self):
            raise RuntimeError('sensitive-provider-key-and-child-details')
    monkeypatch.setattr(worker_module, 'RecognitionWorker', FailingWorker)
    monkeypatch.setattr(sys, 'argv', ['worker', '--once'])
    assert worker_module.main() == 1
    assert 'sensitive-provider-key-and-child-details' not in caplog.text
    assert 'worker_failed' in caplog.text


def test_family_storage_scan_never_traverses_other_households(tmp_path):
    storage = FileStorage(tmp_path)
    data = b'family-scoped asset fixture'
    digest = hashlib.sha256(data).hexdigest()
    first = storage.put(7, digest, data)
    second = storage.put(8, digest, data)
    # A second household's rejected link cannot prevent quota checks for 7.
    (tmp_path / second).unlink()
    (tmp_path / second).symlink_to(tmp_path / first)
    objects = list(storage.objects(family_id=7))
    assert len(objects) == 1 and objects[0].object_key == first


def test_withdrawing_privacy_consent_stops_already_queued_pixels(
        client, family_factory, auth, tmp_path):
    from app.v2.privacy.models import PrivacyConsent
    from app.v2.recognition.models import IntakeBatch
    family, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    now = datetime(2026, 10, 2)
    client.app.state.clock = lambda: now
    assert send(client, headers, path, item['id']).status_code == 200
    limits(client, privacy_enforce=True, privacy_operator='Test operator',
        privacy_contact_email='privacy@example.invalid')
    with client.app.state.session_factory() as db:
        user_id = db.get(IntakeBatch, int(path.rsplit('/', 1)[1])).created_by
        db.add(PrivacyConsent(user_id=user_id, version=client.app.state.settings.privacy_policy_version,
            accepted=True, guardian_accepted=True, accepted_at=now))
        db.commit()
    from app.v2.jobs.worker import RecognitionWorker
    class Counting(ClothesProvider):
        calls = 0
        def recognize(self, image, content_type='image/jpeg'):
            self.calls += 1
            return super().recognize(image, content_type)
    provider = Counting()
    w = RecognitionWorker(client.app.state.session_factory, client.app.state.storage, provider,
        clock=lambda: now, settings=client.app.state.settings)
    claim = w.claim()
    assert claim is not None
    revoked = client.post('/v2/privacy/consents/revoke', headers=headers)
    assert revoked.status_code == 200, revoked.text
    w.process(claim)
    assert provider.calls == 0


def test_late_provider_result_is_fenced_after_the_photo_reference_is_removed(
        client, family_factory, auth, tmp_path):
    _, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    now = datetime(2026, 10, 2)
    client.app.state.clock = lambda: now
    assert send(client, headers, path, item['id']).status_code == 200
    from app.v2.jobs.worker import RecognitionWorker
    class RemovingProvider(ClothesProvider):
        def recognize(self, image, content_type='image/jpeg'):
            with client.app.state.session_factory() as db:
                db.get(IntakeItem, int(item['id'])).asset_id = None
                db.commit()
            return super().recognize(image, content_type)
    w = RecognitionWorker(client.app.state.session_factory, client.app.state.storage,
        RemovingProvider(), clock=lambda: now)
    assert w.run_once()
    current = client.get(path, headers=headers).json()
    assert current['candidates'] == []
    assert current['items'][0]['status'] == 'failed'


def test_budget_rechecks_usage_after_obtaining_the_family_lock(
        client, family_factory, auth, tmp_path):
    from app.v2.core.errors import DomainError
    from app.v2.operations.limits import reserve_recognition
    family, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    now = datetime(2026, 10, 2)
    client.app.state.clock = lambda: now
    assert send(client, headers, path, item['id']).status_code == 200
    key = (int(family['id']), now.date())
    with client.app.state.session_factory() as stale:
        cached = stale.get(FamilyRecognitionUsage, key)
        assert cached.recognition_requests == 1
        with client.app.state.session_factory() as other:
            other.get(FamilyRecognitionUsage, key).recognition_requests = 100
            other.commit()
        with pytest.raises(DomainError) as rejected:
            reserve_recognition(stale, int(family['id']), now, check_queue=False)
        assert rejected.value.code == 'FAMILY_RECOGNITION_DAILY_LIMIT'


def enable_consent(client, path):
    from app.v2.privacy.models import PrivacyConsent
    from app.v2.recognition.models import IntakeBatch
    limits(client, privacy_enforce=True, privacy_operator='Test operator',
        privacy_contact_email='privacy@example.invalid')
    with client.app.state.session_factory() as db:
        uid = db.get(IntakeBatch, int(path.rsplit('/', 1)[1])).created_by
        db.add(PrivacyConsent(user_id=uid, version=client.app.state.settings.privacy_policy_version,
            accepted=True, guardian_accepted=True, accepted_at=client.app.state.clock()))
        db.commit()
    def withdraw():
        with client.app.state.session_factory() as db:
            row = db.scalar(select(PrivacyConsent).where(PrivacyConsent.user_id == uid))
            row.accepted = False
            row.guardian_accepted = False
            row.revoked_at = client.app.state.clock()
            db.commit()
    return withdraw


@pytest.mark.parametrize('representation, phase', [
    ('content', 'storage'), ('thumbnail', 'storage'), ('thumbnail', 'resize')])
def test_inflight_private_pixels_stop_after_consent_withdrawal(
        client, family_factory, auth, tmp_path, monkeypatch, representation, phase):
    family, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    upload = send(client, headers, path, item['id'])
    assert upload.status_code == 200
    asset_id = upload.json()['asset_id']
    withdraw = enable_consent(client, path)
    if phase == 'storage':
        original = client.app.state.storage
        class WithdrawingStorage:
            def get(self, key):
                image = original.get(key)
                withdraw()
                return image
        client.app.state.storage = WithdrawingStorage()
    else:
        from PIL import Image
        original_resize = Image.Image.thumbnail
        def withdrawing_resize(image, *args, **kwargs):
            original_resize(image, *args, **kwargs)
            withdraw()
        monkeypatch.setattr(Image.Image, 'thumbnail', withdrawing_resize)
    response = client.get('/v2/families/' + family['id'] + '/assets/' + asset_id + '/' + representation,
        headers=headers)
    assert response.status_code == 403, response.text
    assert response.json()['error']['code'] == 'PRIVACY_CONSENT_REQUIRED'
    assert response.headers['content-type'] == 'application/json'


@pytest.mark.parametrize('phase', ['stream', 'normalize'])
def test_inflight_upload_stops_after_consent_withdrawal(
        client, family_factory, auth, tmp_path, monkeypatch, phase):
    from app.v2.media import router as media_router
    _, headers, path, item = draft_item(client, family_factory, auth, tmp_path)
    withdraw = enable_consent(client, path)
    raw = photo()
    if phase == 'normalize':
        original_normalize = media_router.normalize_image
        def withdrawing_normalize(*args, **kwargs):
            image = original_normalize(*args, **kwargs)
            withdraw()
            return image
        monkeypatch.setattr(media_router, 'normalize_image', withdrawing_normalize)
        payload = raw
    else:
        def streamed():
            yield raw[:len(raw) // 2]
            withdraw()
            yield raw[len(raw) // 2:]
        payload = streamed()
    response = client.put(path + '/items/' + item['id'] + '/upload',
        headers={**headers, 'Content-Type': 'image/png'}, content=payload)
    assert response.status_code == 403, response.text
    assert response.json()['error']['code'] == 'PRIVACY_CONSENT_REQUIRED'
    assert list(tmp_path.rglob('*.jpg')) == []
    with client.app.state.session_factory() as db:
        assert db.get(IntakeItem, int(item['id'])).asset_id is None
        assert db.scalars(select(FamilyRecognitionUsage)).all() == []


def test_disabled_recognition_preserves_upload_and_manual_entry_without_queue_or_charges(
        client, family_factory, auth, tmp_path):
    from app.v2.operations.models import RecognitionReservation

    _, headers, path, first = draft_item(client, family_factory, auth, tmp_path)
    limits(client, recognition_provider='disabled', family_pending_recognition_limit=1,
           family_recognition_daily_limit=1)
    uploaded = send(client, headers, path, first['id'])
    assert uploaded.status_code == 200
    item = uploaded.json()
    assert item['status'] == 'manual' and item['asset_id']
    assert item['version'] > first['version']
    assert send(client, headers, path, first['id']).json() == item
    second = next_item(client, headers, path)
    assert send(client, headers, path, second['id'], 'red').status_code == 200
    candidate = client.post(path + '/candidates', headers=headers, json={
        'item_id': first['id'], 'client_id': uuid4().hex, 'name': '上衣', 'category': 'top'})
    assert candidate.status_code == 201, candidate.text
    assert candidate.json()['asset_id'] == item['asset_id']
    with client.app.state.session_factory() as db:
        for model in (RecognitionAttempt, RecognitionReservation, FamilyRecognitionUsage):
            assert db.scalar(select(model)) is None
        assert len(db.scalars(select(MediaAssetSize)).all()) == 2


def test_disabled_retry_does_not_enqueue_until_recognition_is_enabled(
        client, family_factory, auth, tmp_path):
    _, headers, path, first = draft_item(client, family_factory, auth, tmp_path)
    limits(client, recognition_provider='disabled')
    assert send(client, headers, path, first['id']).status_code == 200
    url = path + '/items/' + first['id'] + '/recognition'
    disabled = client.post(url, headers=headers)
    assert disabled.status_code == 503
    assert disabled.json()['error']['code'] == 'RECOGNITION_UNCONFIGURED'
    with client.app.state.session_factory() as db:
        assert db.scalar(select(RecognitionAttempt)) is None
        assert db.scalar(select(FamilyRecognitionUsage)) is None
    client.app.state.settings.recognition_provider = 'ark'
    for _ in range(2):
        assert client.post(url, headers=headers).json()['status'] == 'queued'
    with client.app.state.session_factory() as db:
        assert len(db.scalars(select(RecognitionAttempt)).all()) == 1
        assert db.scalars(select(FamilyRecognitionUsage)).one().recognition_requests == 1
