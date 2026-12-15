"""All reservations share the family mutation lock and caller transaction."""
from datetime import timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from sqlalchemy import select
from app.v2.core.errors import fail
from app.v2.media.models import MediaAsset
from app.v2.recognition.models import IntakeBatch, IntakeItem, RecognitionAttempt
from app.v2.operations.media import lock_family
from app.v2.operations.models import FamilyRecognitionUsage, MediaAssetSize, RecognitionReservation

DAILY_LIMIT = 100
PENDING_LIMIT = 50
STORAGE_MAX_BYTES = 512 * 1024 * 1024


def configured(db, settings=None):
    return settings if settings is not None else db.info.get('v2_settings')


def family_day(family, now):
    # Database dates are naive UTC. Families retain their configured zone.
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    try:
        zone = ZoneInfo(family.timezone)
    except (ZoneInfoNotFoundError, TypeError):
        zone = ZoneInfo('Asia/Shanghai')
    return now.astimezone(zone).date()


def reserve_recognition(db, family_id, now, settings=None, *, check_queue=True):
    settings = configured(db, settings)
    family = lock_family(db, family_id)
    if family is None:
        fail(404, 'NOT_FOUND', '家庭不存在')
    pending_limit = getattr(settings, 'family_pending_recognition_limit', PENDING_LIMIT)
    if check_queue:
        pending = list(db.scalars(select(RecognitionAttempt.id)
            .join(IntakeItem, IntakeItem.id == RecognitionAttempt.item_id)
            .join(IntakeBatch, IntakeBatch.id == IntakeItem.batch_id)
            .where(IntakeBatch.family_id == family_id, RecognitionAttempt.status.in_(('queued', 'running')))
            .with_for_update()))
        if len(pending) >= pending_limit:
            fail(429, 'FAMILY_RECOGNITION_QUEUE_LIMIT', '家庭待识别照片过多，请稍后重试或手填')
    day = family_day(family, now)
    # A family lock serializes writers, but an earlier ordinary SELECT can
    # leave a MySQL snapshot or ORM identity-map value stale. Locking reads
    # explicitly refresh each budget decision after that lock is obtained.
    usage = db.scalar(select(FamilyRecognitionUsage).where(
        FamilyRecognitionUsage.family_id == family_id, FamilyRecognitionUsage.usage_date == day)
        .with_for_update().execution_options(populate_existing=True))
    if usage is None:
        usage = FamilyRecognitionUsage(family_id=family_id, usage_date=day, recognition_requests=0)
        db.add(usage)
    daily_limit = getattr(settings, 'family_recognition_daily_limit', DAILY_LIMIT)
    if usage.recognition_requests >= daily_limit:
        fail(429, 'FAMILY_RECOGNITION_DAILY_LIMIT', '家庭今日识别额度已用完，请继续手填或明日再试')
    usage.recognition_requests += 1
    return day


def reserve_provider_call(db, family_id, attempt, now, settings=None):
    """Reuse the enqueue reservation once; debit retries and day rollover."""
    family = lock_family(db, family_id)
    if family is None:
        fail(404, 'NOT_FOUND', '家庭不存在')
    day = family_day(family, now)
    reservation = db.scalar(select(RecognitionReservation).where(RecognitionReservation.attempt_id == attempt.id)
        .with_for_update().execution_options(populate_existing=True))
    if reservation is not None and reservation.reserved_date == day and reservation.charged_try == attempt.tries:
        return
    reserve_recognition(db, family_id, now, settings, check_queue=False)
    if reservation is None:
        db.add(RecognitionReservation(attempt_id=attempt.id, reserved_date=day, charged_try=attempt.tries))
    else:
        reservation.reserved_date, reservation.charged_try = day, attempt.tries


def enforce_storage_limit(db, family_id, storage, content_size, settings=None, *, object_key=None):
    settings = configured(db, settings)
    try:
        total, reused = _storage_usage(db, family_id, storage, object_key)
    except OSError:
        fail(503, 'STORAGE_SCAN_FAILED', '暂时无法核对家庭照片空间，请稍后重试')
    if not reused and total + content_size > getattr(settings, 'family_storage_max_bytes', STORAGE_MAX_BYTES):
        fail(413, 'FAMILY_STORAGE_LIMIT', '家庭照片空间已满，请清理不需要的照片后重试')


def _storage_usage(db, family_id, storage, object_key):
    # Older installations have no byte ledger. Backfill only missing entries;
    # a missing file consumes no new disk space, while unsafe paths fail closed.
    rows = db.execute(select(MediaAsset, MediaAssetSize).outerjoin(
        MediaAssetSize, MediaAssetSize.asset_id == MediaAsset.id).where(MediaAsset.family_id == family_id)
        .with_for_update().execution_options(populate_existing=True)).all()
    total = 0
    for asset, size in rows:
        if size is None:
            try:
                count = storage.size(asset.object_key)
            except FileNotFoundError:
                count = 0
            size = MediaAssetSize(asset_id=asset.id, size_bytes=count)
            db.add(size)
        total += size.size_bytes
    # Include legacy/crash orphans so a run of failed uploads cannot bypass
    # the disk ceiling during the GC grace period.
    if not hasattr(storage, 'objects'):
        return total, False
    # A crash between link and unlink leaves two names for one physical file.
    files = {}
    reused = False
    for obj in storage.objects(family_id=family_id):
        files[obj.device, obj.inode] = obj.size_bytes
        if obj.object_key == object_key:
            reused = True
    return sum(files.values()), reused


def record_asset_size(db, asset_id, size_bytes):
    size = db.get(MediaAssetSize, asset_id)
    if size is None:
        db.add(MediaAssetSize(asset_id=asset_id, size_bytes=size_bytes))
    else:
        size.size_bytes = size_bytes
