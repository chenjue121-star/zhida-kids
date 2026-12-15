"""Current-read budget races in the explicitly isolated MySQL test database.

The shared fixture refuses every database except zhida_kids_v2_test before
connecting. Each racer uses its own REPEATABLE READ connection and establishes
an ordinary SELECT snapshot before trying the family lock. No provider runs.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import hashlib
from threading import Barrier, Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from test_member_races import mysql_sessions, setup_family
from app.v2.children import service as children
from app.v2.children.schemas import ChildCreate
from app.v2.core.errors import DomainError
from app.v2.families.access import family_access
from app.v2.families.models import Family
from app.v2.families.schemas import FamilyCreate
from app.v2.families.service import create_family
from app.v2.identity.access import lock_active_user
from app.v2.identity.models import User
from app.v2.identity.service import get_or_create_user
from app.v2.media.models import MediaAsset
from app.v2.media.storage import FileStorage
from app.v2.operations.models import FamilyRecognitionUsage, MediaAssetSize, RecognitionReservation
from app.v2.privacy.admin import close_account_access
from app.v2.recognition import service as intake
from app.v2.recognition.models import IntakeBatch, IntakeItem, RecognitionAttempt
from app.v2.recognition.schemas import BatchCreate, ItemCreate

NOW = datetime(2026, 10, 6, 1)


def attempt_count(family_id):
    return select(func.count()).select_from(RecognitionAttempt).join(
        IntakeItem, IntakeItem.id == RecognitionAttempt.item_id).join(
        IntakeBatch, IntakeBatch.id == IntakeItem.batch_id).where(IntakeBatch.family_id == family_id)


@pytest.fixture
def intake_case(mysql_sessions, tmp_path):
    family_id, users = setup_family(mysql_sessions, ('admin',))
    user_id = users[0]
    storage = FileStorage(tmp_path)
    content = b'private launch race fixture; no outbound recognition'
    digest = hashlib.sha256(content).hexdigest()
    object_key = storage.put(family_id, digest, content)
    with mysql_sessions.begin() as db:
        user = db.get(User, user_id)
        family, _ = family_access(db, family_id, user, ('admin', 'editor'), lock=True)
        child = children.create_child(db, family, user, ChildCreate(nickname='Launch race', age_months=24), None)
        created = intake.create_batch(db, family, user, BatchCreate(default_child_id=child['id']), uuid4().hex)
        batch_id = int(created['id'])
        batch = intake.get_batch(db, family_id, batch_id, user, lock=True)
        asset = MediaAsset(family_id=family_id, sha256=digest, object_key=object_key, width=1, height=1)
        db.add(asset)
        db.flush()
        db.add(MediaAssetSize(asset_id=asset.id, size_bytes=len(content)))
        item_ids = []
        for _ in range(2):
            created_item = intake.create_item(db, batch, ItemCreate(client_id=uuid4().hex, source='album'))
            item = intake.get_item(db, batch_id, int(created_item['id']), lock=True)
            item.asset_id = asset.id
            item_ids.append(item.id)
        db.add(FamilyRecognitionUsage(family_id=family_id, usage_date=NOW.date(), recognition_requests=0))
    yield family_id, user_id, batch_id, item_ids, storage
    # Leave no claimable mock work for unrelated MySQL worker tests. Keep the
    # uniquely-created records; this never deletes or changes another family.
    with mysql_sessions.begin() as db:
        family_access(db, family_id, db.get(User, user_id), lock=True)
        attempts = db.scalars(select(RecognitionAttempt).join(IntakeItem).join(IntakeBatch)
            .where(IntakeBatch.family_id == family_id).with_for_update()).all()
        for attempt in attempts:
            attempt.status = 'failed'
            attempt.claim_token, attempt.lease_until = None, None
        for item in db.scalars(select(IntakeItem).join(IntakeBatch)
                .where(IntakeBatch.family_id == family_id).with_for_update()):
            item.status = 'failed' if item.generation else 'manual'


def concurrent_after_snapshots(sessions, actions, snapshot):
    barrier = Barrier(len(actions))
    def run(action):
        with sessions() as db:
            db.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
            connection_id = db.scalar(text('SELECT CONNECTION_ID()'))
            before = snapshot(db)
            barrier.wait(timeout=10)
            try:
                result = action(db)
                db.commit()
                return connection_id, before, 200, result
            except DomainError as error:
                db.rollback()
                return connection_id, before, error.status, error.code
    with ThreadPoolExecutor(max_workers=len(actions)) as pool:
        futures = [pool.submit(run, action) for action in actions]
        results = [future.result(timeout=25) for future in futures]
    assert len({result[0] for result in results}) == len(actions), 'Racers must have independent SQL connections'
    return [(before, status, result) for _, before, status, result in results]


def enqueue_action(case, item_id, settings):
    family_id, user_id, batch_id, _, _ = case
    def execute(db):
        user = db.get(User, user_id)
        family_access(db, family_id, user, ('admin', 'editor'), lock=True)
        batch = intake.get_batch(db, family_id, batch_id, user, lock=True)
        item = intake.get_item(db, batch_id, item_id, lock=True)
        return intake.enqueue(db, batch, item, now=NOW, settings=settings)
    return execute


def test_mysql_daily_limit_refreshes_old_snapshots_and_queued_replays_are_free(mysql_sessions, intake_case):
    family_id, _, _, item_ids, _ = intake_case
    settings = SimpleNamespace(family_recognition_daily_limit=1, family_pending_recognition_limit=50)
    def snapshot(db):
        return db.scalar(select(FamilyRecognitionUsage.recognition_requests).where(
            FamilyRecognitionUsage.family_id == family_id, FamilyRecognitionUsage.usage_date == NOW.date()))
    results = concurrent_after_snapshots(mysql_sessions,
        [enqueue_action(intake_case, iid, settings) for iid in item_ids], snapshot)
    assert [before for before, _, _ in results] == [0, 0]
    assert sorted(status for _, status, _ in results) == [200, 429]
    assert next(result for _, status, result in results if status == 429) == 'FAMILY_RECOGNITION_DAILY_LIMIT'
    winner = next(result for _, status, result in results if status == 200)
    replay = enqueue_action(intake_case, int(winner['id']), settings)
    replays = concurrent_after_snapshots(mysql_sessions, [replay, replay], snapshot)
    assert all(before == 1 and status == 200 and result == winner for before, status, result in replays)
    with mysql_sessions() as db:
        usage = db.get(FamilyRecognitionUsage, (family_id, NOW.date()))
        assert usage.recognition_requests == 1
        assert db.scalar(attempt_count(family_id)) == 1
        assert db.scalar(select(func.count()).select_from(RecognitionReservation).join(RecognitionAttempt)
            .join(IntakeItem).join(IntakeBatch).where(IntakeBatch.family_id == family_id)) == 1


def test_mysql_queue_limit_reads_new_commits_after_old_snapshot(mysql_sessions, intake_case):
    family_id, _, _, item_ids, storage = intake_case
    settings = SimpleNamespace(family_recognition_daily_limit=100, family_pending_recognition_limit=1)
    results = concurrent_after_snapshots(mysql_sessions,
        [enqueue_action(intake_case, iid, settings) for iid in item_ids],
        lambda db: db.scalar(attempt_count(family_id)))
    assert [before for before, _, _ in results] == [0, 0]
    assert sorted(status for _, status, _ in results) == [200, 429]
    assert next(result for _, status, result in results if status == 429) == 'FAMILY_RECOGNITION_QUEUE_LIMIT'
    with mysql_sessions() as db:
        assert db.scalar(attempt_count(family_id)) == 1
        assert db.get(FamilyRecognitionUsage, (family_id, NOW.date())).recognition_requests == 1
        assert db.scalar(select(func.count()).select_from(MediaAsset).where(MediaAsset.family_id == family_id)) == 1
        assets = db.scalars(select(IntakeItem.asset_id).join(IntakeBatch)
            .where(IntakeBatch.family_id == family_id)).all()
        assert len(assets) == 2 and assets[0] == assets[1]
    assert len(list(storage.objects(family_id=family_id))) == 1


def test_mysql_actor_lock_refreshes_closed_user_after_repeatable_read_snapshot(mysql_sessions):
    with mysql_sessions.begin() as db:
        uid = get_or_create_user(db, {'openid': uuid4().hex}).id
    snapshot_ready, closer_locked, reader_lock_requested = Event(), Event(), Event()
    def close():
        assert snapshot_ready.wait(timeout=10)
        with mysql_sessions.begin() as db:
            connection_id = db.scalar(text('SELECT CONNECTION_ID()'))
            actor = lock_active_user(db, uid)
            closer_locked.set()
            assert reader_lock_requested.wait(timeout=10)
            close_account_access(db, actor, NOW)
            return connection_id
    with ThreadPoolExecutor(max_workers=1) as pool, mysql_sessions() as stale:
        closer = pool.submit(close)
        stale.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
        reader_connection = stale.scalar(text('SELECT CONNECTION_ID()'))
        actor = stale.scalar(select(User).where(User.id == uid))
        assert actor.closed_at is None
        snapshot_ready.set()
        assert closer_locked.wait(timeout=10)
        reader_lock_requested.set()
        with pytest.raises(DomainError) as rejected:
            create_family(stale, actor, FamilyCreate(name='Must not exist'), None)
        assert rejected.value.code == 'UNAUTHORIZED'
        assert actor.closed_at == NOW, 'The locking read must refresh the cached actor'
        assert stale.scalar(select(User.closed_at).where(User.id == uid)) is None, 'The original snapshot stays old'
        stale.rollback()
        assert closer.result(timeout=25) != reader_connection
    with mysql_sessions() as db:
        assert db.get(User, uid).closed_at == NOW
        assert db.scalar(select(func.count()).select_from(Family).where(Family.created_by == uid)) == 0


def test_mysql_heartbeat_is_visible_immediately_before_second_boundary(mysql_sessions, tmp_path):
    from app.v2.jobs.worker import RecognitionWorker
    from app.v2.operations.models import WorkerHeartbeat
    from app.v2.operations.service import runtime_status
    from app.v2.core.clock import utcnow
    moment = utcnow().replace(microsecond=900000)
    storage = FileStorage(tmp_path)
    settings = SimpleNamespace(recognition_provider='mock', worker_heartbeat_ttl_seconds=120)
    worker = RecognitionWorker(mysql_sessions, storage, None, clock=lambda: moment)
    try:
        worker.heartbeat('idle')
        assert runtime_status(mysql_sessions, storage, settings, now=moment)['status'] == 'ready'
        with mysql_sessions() as db:
            assert db.get(WorkerHeartbeat, worker.worker_id).heartbeat_at <= moment
    finally:
        with mysql_sessions.begin() as db:
            beat = db.get(WorkerHeartbeat, worker.worker_id)
            if beat:
                db.delete(beat)


@pytest.mark.parametrize('operation', ['create', 'join', 'last_admin'])
def test_mysql_closure_uses_memberships_committed_after_request_snapshot(mysql_sessions, operation):
    """The operator may discover the request while a family write holds the user lock."""
    from app.v2.families.models import Membership
    from app.v2.families.service import accept_invitation, create_invitation
    from app.v2.privacy.admin import manage_request
    from app.v2.privacy.models import PrivacyRequest

    shared_id, (owner_id,) = setup_family(mysql_sessions, ('admin',))
    with mysql_sessions.begin() as db:
        uid = get_or_create_user(db, {'openid': uuid4().hex}).id
        token = create_invitation(db, db.get(Family, shared_id), db.get(User, owner_id), 'editor', NOW)['token']
        request = PrivacyRequest(user_id=uid, kind='account_deletion', status='approved',
                                 client_id=uuid4().hex, request_hash='0' * 64)
        db.add(request)
        db.flush()
        rid = request.id

    with mysql_sessions() as closing, mysql_sessions() as writer:
        closing.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
        actor = lock_active_user(writer, uid)
        if operation == 'join':
            accept_invitation(writer, token, actor, NOW)
            fid = shared_id
        else:
            fid = int(create_family(writer, actor, FamilyCreate(name='Concurrent family'), None)['id'])
            if operation == 'last_admin':
                writer.add(Membership(family_id=fid, user_id=owner_id, role='editor'))
                writer.flush()
        # Establish the same snapshot as manage_request's discovery SELECT, then
        # release the actor before the operator's locking read. No sleeps needed.
        assert closing.scalar(select(PrivacyRequest.user_id).where(PrivacyRequest.id == rid)) == uid
        writer.commit()
        if operation == 'last_admin':
            with pytest.raises(DomainError) as rejected:
                manage_request(closing, rid, 'begin', 'operator', 'verified', now=NOW)
            assert rejected.value.code == 'LAST_ADMIN'
            closing.rollback()
        else:
            manage_request(closing, rid, 'begin', 'operator', 'verified', now=NOW)
            closing.commit()

    with mysql_sessions() as db:
        blocked = operation == 'last_admin'
        assert db.get(User, uid).closed_at == (None if blocked else NOW)
        assert db.get(PrivacyRequest, rid).status == ('approved' if blocked else 'processing')
        assert db.scalar(select(Membership.status).where(
            Membership.family_id == fid, Membership.user_id == uid)) == ('active' if blocked else 'removed')
        assert db.scalar(select(Membership.status).where(
            Membership.family_id == shared_id, Membership.user_id == owner_id)) == 'active'


def test_mysql_closure_can_retry_a_busy_family_without_partial_cleanup(mysql_sessions):
    from app.v2.families.models import Membership
    from app.v2.privacy.admin import manage_request
    from app.v2.privacy.models import PrivacyRequest, PrivacyRequestEvent

    fid, (uid,) = setup_family(mysql_sessions, ('admin',))
    with mysql_sessions.begin() as db:
        request = PrivacyRequest(user_id=uid, kind='account_deletion', status='approved',
                                 client_id=uuid4().hex, request_hash='0' * 64)
        db.add(request)
        db.flush()
        rid = request.id

    with mysql_sessions.begin() as busy:
        busy.scalar(select(Family).where(Family.id == fid).with_for_update())
        with pytest.raises(DomainError) as rejected, mysql_sessions.begin() as closing:
            manage_request(closing, rid, 'begin', 'operator', 'verified', now=NOW)
        assert rejected.value.code == 'VERSION_CONFLICT'
        assert busy.get(User, uid).closed_at is None
        assert busy.get(PrivacyRequest, rid).status == 'approved'
        assert busy.scalar(select(PrivacyRequestEvent).where(PrivacyRequestEvent.request_id == rid)) is None

    with mysql_sessions.begin() as db:
        manage_request(db, rid, 'begin', 'operator', 'verified', now=NOW)
    with mysql_sessions() as db:
        assert db.get(User, uid).closed_at == NOW
        assert db.scalar(select(Membership.status).where(Membership.family_id == fid)) == 'removed'
        assert db.scalars(select(PrivacyRequestEvent).where(PrivacyRequestEvent.request_id == rid)).one().action == 'begin'
