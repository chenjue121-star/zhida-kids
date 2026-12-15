from sqlalchemy import BigInteger, Column, Date, DateTime, ForeignKey, Integer, String
from app.v2.core.clock import utcnow
from app.v2.core.database import Base, ID


class FamilyRecognitionUsage(Base):
    __tablename__ = 'family_recognition_usage'
    family_id = Column(ID, ForeignKey('families.id', ondelete='CASCADE'), primary_key=True)
    usage_date = Column(Date, primary_key=True)
    recognition_requests = Column(Integer, nullable=False, default=0)


class MediaAssetSize(Base):
    __tablename__ = 'media_asset_sizes'
    asset_id = Column(ID, ForeignKey('media_assets.id', ondelete='CASCADE'), primary_key=True)
    size_bytes = Column(BigInteger, nullable=False)


class RecognitionReservation(Base):
    __tablename__ = 'recognition_reservations'
    attempt_id = Column(ID, ForeignKey('recognition_attempts.id', ondelete='CASCADE'), primary_key=True)
    reserved_date = Column(Date, nullable=False)
    charged_try = Column(Integer, nullable=False, default=1)


class WorkerHeartbeat(Base):
    __tablename__ = 'worker_heartbeats'
    worker_id = Column(String(64), primary_key=True)
    state = Column(String(16), nullable=False, default='idle')
    heartbeat_at = Column(DateTime, nullable=False, default=utcnow, index=True)
    started_at = Column(DateTime, nullable=False, default=utcnow)
