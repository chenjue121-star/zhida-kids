"""Aggregate internal checks; no household identifiers, data or credentials."""
from datetime import timedelta
from sqlalchemy import select, func
from sqlalchemy.exc import SQLAlchemyError
from app.v2.core.clock import utcnow
from app.v2.operations.models import WorkerHeartbeat
from app.v2.recognition.models import RecognitionAttempt


def runtime_status(sessions, storage, settings, now=None):
    now = now or utcnow()
    ttl = getattr(settings, 'worker_heartbeat_ttl_seconds', 120)
    storage_writable = storage.check_writable()
    queue = {'queued': 0, 'running': 0, 'oldest_queued_age_seconds': None}
    worker_available, database_ready = False, False
    try:
        with sessions() as db:
            fresh = db.scalar(select(func.count()).select_from(WorkerHeartbeat).where(
                WorkerHeartbeat.heartbeat_at >= now - timedelta(seconds=ttl),
                WorkerHeartbeat.heartbeat_at <= now, WorkerHeartbeat.state.in_(('idle', 'running'))))
            worker_available = bool(fresh)
            counts = db.execute(select(RecognitionAttempt.status, func.count())
                .where(RecognitionAttempt.status.in_(('queued', 'running'))).group_by(RecognitionAttempt.status)).all()
            for state, count in counts:
                queue[state] = count
            oldest = db.scalar(select(func.min(RecognitionAttempt.available_at)).where(RecognitionAttempt.status == 'queued'))
            if oldest is not None:
                queue['oldest_queued_age_seconds'] = max(0, int((now - oldest).total_seconds()))
            database_ready = True
    except SQLAlchemyError:
        pass
    required = getattr(settings, 'recognition_provider', 'disabled') != 'disabled'
    ready = database_ready and storage_writable and (worker_available or not required)
    return {'status': 'ready' if ready else 'not_ready', 'database_ready': database_ready,
            'storage_writable': storage_writable, 'worker_available': worker_available, 'queue': queue}
