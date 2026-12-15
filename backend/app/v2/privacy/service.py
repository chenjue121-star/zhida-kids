import hashlib
import json

from sqlalchemy import select

from app.v2.children.models import Child
from app.v2.core.errors import fail
from app.v2.families.access import family_access
from app.v2.families.models import Membership
from app.v2.identity.access import lock_active_user
from app.v2.privacy.models import PrivacyConsent, PrivacyRequest
from app.v2.privacy.policy import enforcement_enabled, policy


def consent_status(db, user, settings):
    version = policy(settings)['version']
    consent = db.scalar(select(PrivacyConsent).where(PrivacyConsent.user_id == user.id,
                                                    PrivacyConsent.version == version))
    accepted = bool(consent and consent.accepted and consent.revoked_at is None)
    return {'version': version, 'accepted': accepted,
            'guardian_accepted': bool(accepted and consent.guardian_accepted),
            'consent_required': bool(enforcement_enabled(settings) and (not accepted or not policy(settings)['ready'])),
            'accepted_at': consent.accepted_at.isoformat() if accepted and consent.accepted_at else None}


def require_consent(db, user, settings, guardian=False):
    if not enforcement_enabled(settings):
        return
    if not policy(settings)['ready']:
        fail(503, 'PRIVACY_POLICY_NOT_READY', '隐私政策尚未配置完成，请稍后重试')
    status = consent_status(db, user, settings)
    if not status['accepted']:
        fail(403, 'PRIVACY_CONSENT_REQUIRED', '请先阅读并同意当前隐私政策')
    if guardian and not status['guardian_accepted']:
        fail(403, 'GUARDIAN_CONSENT_REQUIRED', '请先确认你是孩子的家长或监护人，并同意处理儿童资料')


def record_consent(db, user, settings, body, now):
    current = policy(settings)
    if body.version != current['version']:
        fail(409, 'PRIVACY_VERSION_CHANGED', '隐私政策已更新，请重新阅读并同意')
    if not current['ready']:
        fail(503, 'PRIVACY_POLICY_NOT_READY', '隐私政策尚未配置完成，请稍后重试')
    user = lock_active_user(db, user.id)
    consent = db.scalar(select(PrivacyConsent).where(PrivacyConsent.user_id == user.id,
                                                    PrivacyConsent.version == body.version).with_for_update())
    if not body.guardian and (consent is None or consent.guardian_accepted):
        user.consent_generation += 1
    if consent is None:
        consent = PrivacyConsent(user_id=user.id, version=body.version)
        db.add(consent)
    consent.accepted = True
    consent.guardian_accepted = body.guardian
    consent.accepted_at = now
    consent.revoked_at = None
    db.flush()
    return consent_status(db, user, settings)


def revoke_consent(db, user, settings, now):
    user = lock_active_user(db, user.id)
    user.consent_generation += 1
    for consent in db.scalars(select(PrivacyConsent).where(PrivacyConsent.user_id == user.id).with_for_update()):
        consent.accepted = False
        consent.guardian_accepted = False
        consent.revoked_at = now
    db.flush()
    return consent_status(db, user, settings)


MESSAGES = {
    'pending': '申请已收到，待人工核验处理；尚未删除任何资料。',
    'approved': '申请已审核，等待执行资料清理；尚未完成删除。',
    'processing': '正在处理并核查资料、私有图片及备份；尚未完成删除。',
    'completed': '处理已完成，保留边界与结果请查看处理说明。',
    'rejected': '申请未获批准，请查看处理说明。',
}


def request_json(row):
    result = {'id': str(row.id), 'kind': row.kind, 'status': row.status,
              'created_at': row.created_at.isoformat(), 'message': MESSAGES[row.status]}
    if row.resolution:
        result['resolution'] = row.resolution
    return result


def _request_views(db, user, rows):
    # History remains available after withdrawal. Resolve labels from current
    # access, never from an earlier response or an archived child snapshot.
    items = [request_json(row) for row in rows]
    targets = {row.id: item for row, item in zip(rows, items) if row.kind == 'child_deletion'}
    if not targets:
        return items
    settings = db.info.get('v2_settings')
    if settings is None:
        return items
    if enforcement_enabled(settings):
        status = consent_status(db, user, settings)
        if status['consent_required'] or not status['guardian_accepted']:
            return items
    names = select(PrivacyRequest.id, Child.nickname).join(
        Child, (Child.id == PrivacyRequest.child_id) & (Child.family_id == PrivacyRequest.family_id)
    ).join(Membership, Membership.family_id == Child.family_id).where(
        PrivacyRequest.id.in_(targets), PrivacyRequest.user_id == user.id,
        Membership.user_id == user.id, Membership.status == 'active', Membership.role == 'admin',
        Child.archived_at.is_(None))
    for request_id, nickname in db.execute(names):
        targets[request_id]['child_nickname'] = nickname
    return items


def submit_request(db, user, body, now):
    digest = hashlib.sha256(json.dumps(body.model_dump(mode='json'), sort_keys=True,
                                       ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    # Serialize each user's key namespace; never trust a family/actor supplied by the client.
    user = lock_active_user(db, user.id)
    row = db.scalar(select(PrivacyRequest).where(PrivacyRequest.user_id == user.id,
                                                PrivacyRequest.client_id == body.client_id).with_for_update())
    if row is not None:
        if row.request_hash != digest:
            fail(409, 'IDEMPOTENCY_CONFLICT', '同一申请标识不能用于不同内容')
        return _request_views(db, user, [row])[0]
    if body.family_id is not None:
        family_access(db, body.family_id, user, ('admin',) if body.kind == 'child_deletion' else None, lock=True)
    if body.child_id is not None:
        child = db.scalar(select(Child).where(Child.id == body.child_id, Child.family_id == body.family_id))
        if child is None:
            fail(404, 'NOT_FOUND', '孩子档案不存在')
    row = PrivacyRequest(user_id=user.id, **body.model_dump(), request_hash=digest, created_at=now, updated_at=now)
    db.add(row)
    db.flush()
    return _request_views(db, user, [row])[0]


def list_requests(db, user):
    rows = db.scalars(select(PrivacyRequest).where(PrivacyRequest.user_id == user.id)
                      .order_by(PrivacyRequest.id.desc())).all()
    return _request_views(db, user, rows)
