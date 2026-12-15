from __future__ import annotations

import logging
from sqlalchemy import event, select
from app.v2.families.models import Family
from app.v2.media.models import MediaAsset

logger = logging.getLogger('zhida.operations')


def lock_family(db, family_id):
    # Use the same family-first order as uploads and membership mutations.
    return db.scalar(select(Family).where(Family.id == family_id).with_for_update()
                     .execution_options(populate_existing=True))


def remove_unreferenced(sessions, storage, family_id, object_key):
    """Recheck committed references under the family lock before unlinking."""
    with sessions() as db:
        lock_family(db, family_id)
        referenced = db.scalar(select(MediaAsset.id).where(MediaAsset.object_key == object_key).limit(1))
        if referenced is not None:
            return False
        deleted = storage.delete(object_key)
        db.commit()
        return deleted


def cleanup_on_rollback(db, sessions, storage, family_id, object_key):
    """Attach a new publication to the outer SQL transaction's outcome.

    A callback after the transaction releases its locks starts a new family
    transaction. An intervening successful uploader wins that lock and its
    asset reference is preserved. A rollback never unlinks a reused file.
    """
    pending = db.info.setdefault('new_private_media', [])
    pending.append((storage, family_id, object_key))
    if db.info.get('media_cleanup_installed'):
        return
    db.info['media_cleanup_installed'] = True

    def committed(session):
        if not session.in_nested_transaction():
            session.info['private_media_committed'] = True

    def transaction_ended(session, transaction):
        if transaction.parent is not None:
            return
        publications = session.info.pop('new_private_media', [])
        if session.info.pop('private_media_committed', False):
            return
        for destination, fid, key in publications:
            try:
                remove_unreferenced(sessions, destination, fid, key)
            except Exception:
                # Never expose exception text, private paths or credentials.
                # Crash/I/O leftovers remain recoverable by the grace-period GC.
                logger.error('media_rollback_cleanup_failed', extra={'event': 'media_rollback_cleanup_failed'})

    event.listen(db, 'after_commit', committed)
    event.listen(db, 'after_transaction_end', transaction_ended)
