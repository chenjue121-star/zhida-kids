from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, ForeignKey, JSON, String, UniqueConstraint, event
from sqlalchemy.dialects import mysql

from app.v2.core.clock import utcnow
from app.v2.core.database import Base, ID


class PrivacyConsent(Base):
    __tablename__ = 'privacy_consents'
    __table_args__ = (UniqueConstraint('user_id', 'version'),)
    id = Column(ID, primary_key=True, autoincrement=True)
    user_id = Column(ID, ForeignKey('users.id'), nullable=False, index=True)
    version = Column(String(40).with_variant(
        mysql.VARCHAR(40, charset='utf8mb4', collation='utf8mb4_bin'), 'mysql'), nullable=False)
    accepted = Column(Boolean, nullable=False, default=False)
    guardian_accepted = Column(Boolean, nullable=False, default=False)
    accepted_at = Column(DateTime)
    revoked_at = Column(DateTime)


class PrivacyRequest(Base):
    __tablename__ = 'privacy_requests'
    __table_args__ = (
        UniqueConstraint('user_id', 'client_id'),
        CheckConstraint("kind IN ('account_deletion','child_deletion','feedback')", name='kind'),
        CheckConstraint("status IN ('pending','approved','processing','completed','rejected')", name='status'),
    )
    id = Column(ID, primary_key=True, autoincrement=True)
    user_id = Column(ID, ForeignKey('users.id'), nullable=False, index=True)
    family_id = Column(ID, ForeignKey('families.id'))
    child_id = Column(ID, ForeignKey('children.id'))
    kind = Column(String(24), nullable=False)
    client_id = Column(String(128), nullable=False)
    request_hash = Column(String(64), nullable=False)
    reason = Column(String(2000), nullable=False, default='')
    status = Column(String(16), nullable=False, default='pending')
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow)
    resolution = Column(String(2000), nullable=False, default='')


class PrivacyRequestEvent(Base):
    __tablename__ = 'privacy_request_events'
    id = Column(ID, primary_key=True, autoincrement=True)
    request_id = Column(ID, ForeignKey('privacy_requests.id'), nullable=False, index=True)
    action = Column(String(32), nullable=False)
    operator = Column(String(120), nullable=False)
    note = Column(String(2000), nullable=False)
    evidence = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime, nullable=False, default=utcnow)


@event.listens_for(PrivacyRequestEvent, 'before_update')
@event.listens_for(PrivacyRequestEvent, 'before_delete')
def immutable_request_event(mapper, connection, target):
    raise ValueError('Privacy request audit events are immutable')
