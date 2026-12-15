"""Conservative recovery of files without committed asset records."""
from datetime import timezone
from sqlalchemy import select
from app.v2.core.clock import utcnow
from app.v2.core.errors import DomainError
from app.v2.media.models import MediaAsset
from app.v2.operations.media import lock_family


def collect_orphans(sessions, storage, *, grace_seconds=86400, now=None, apply=False, family_id=None):
    if grace_seconds < 0:
        raise ValueError('Media GC grace period must not be negative')
    now = now or utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    cutoff = now.timestamp() - grace_seconds
    result = {'scanned': 0, 'referenced': 0, 'young': 0, 'eligible': 0, 'deleted': 0, 'skipped': 0,
              'dry_run': not apply}
    snapshots = storage.objects() if family_id is None else storage.objects(family_id=family_id)
    for snapshot in snapshots:
        if family_id is not None and snapshot.family_id != family_id:
            continue
        result['scanned'] += 1
        if snapshot.modified_at > cutoff:
            result['young'] += 1
            continue
        with sessions() as db:
            lock_family(db, snapshot.family_id)
            # A concurrent upload completes before we obtain its family lock;
            # this new transaction observes that committed asset reference.
            referenced = db.scalar(select(MediaAsset.id).where(
                MediaAsset.object_key == snapshot.object_key).limit(1))
            if referenced is not None:
                result['referenced'] += 1
                continue
            result['eligible'] += 1
            if apply:
                try:
                    removed = storage.delete_snapshot(snapshot, older_than=cutoff)
                except (DomainError, OSError):
                    removed = False
                result['deleted' if removed else 'skipped'] += 1
            db.commit()
    return result
