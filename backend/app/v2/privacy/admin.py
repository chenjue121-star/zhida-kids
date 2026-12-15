"""Operator-only workflow. Never mounted as a public administrative API.

`begin` closes access; it deliberately does not claim complete data erasure.
The operator follows the manifest and runbook before attesting completion.
"""
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from app.v2.children.models import Child
from app.v2.core.clock import utcnow
from app.v2.core.errors import fail
from app.v2.families.access import family_access
from app.v2.families.models import Family, Invitation, Membership
from app.v2.identity.models import User
from app.v2.privacy.models import PrivacyConsent, PrivacyRequest, PrivacyRequestEvent
from app.v2.privacy.service import request_json

EVIDENCE_FIELDS = ('database', 'storage', 'backups', 'shared_boundary', 'verified_by')
TRANSITIONS = {
    'approve': (('pending',), 'approved'),
    'reject': (('pending', 'approved'), 'rejected'),
    'begin': (('approved',), 'processing'),
    'complete': (('processing',), 'completed'),
}

MANUAL_CLEANUP = [
    '先核实申请人、监护权、处理范围、其他家人共享权益；最后管理员须交接，独占家庭需单独核实全家清理授权。',
    '数据库：依据外键清单核对资料、偏好、识别任务/结果、推荐、计划修订、反馈和幂等回执；历史JSON可能含儿童昵称、生日、成员昵称或照片引用，逐项删除/去标识并保留处理证据。',
    '私有存储：核对media_assets在所有clothing/intake_items中的引用；共享图片只移除申请人/儿童的关联，不按created_by或默认孩子删除整个批次/家庭。仅无任何保留引用的对象及缩略图可清理。',
    '备份/日志/供应商：记录保留依据与期限、恢复后重放删除清单，按供应商实际流程核实识别图片和结果清理。不得声称备份或供应商已即时删除。',
    '由独立复核人验证其他家庭成员仍能访问其保留资料，并验证申请人旧token不可使用；记录五项证据及用户可读保留边界后才能complete。',
]


def get_request(db, request_id, lock=False):
    statement = select(PrivacyRequest).where(PrivacyRequest.id == request_id)
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    row = db.scalar(statement)
    if row is None:
        fail(404, 'NOT_FOUND', '隐私申请不存在')
    return row


def inspect_request(db, request_id):
    row = get_request(db, request_id)
    subject = db.get(User, row.user_id)
    active = list(db.scalars(select(Membership).where(Membership.user_id == row.user_id,
                                                      Membership.status == 'active').order_by(Membership.family_id)))
    families = []
    for member in active:
        members = list(db.scalars(select(Membership).where(Membership.family_id == member.family_id,
                                                           Membership.status == 'active')))
        others = [item for item in members if item.user_id != row.user_id]
        families.append({'id': str(member.family_id), 'role': member.role, 'other_members': len(others),
                         'requires_admin_transfer': member.role == 'admin' and bool(others) and not any(item.role == 'admin' for item in others),
                         'sole_member_family': not others})
    # Enumerate all real FK references rather than assuming created_by means ownership.
    from app.v2.core.database import load_metadata
    references = []
    metadata = load_metadata()
    for table in metadata.sorted_tables:
        for column in table.columns:
            targets = {foreign.target_fullname for foreign in column.foreign_keys}
            subject_id = row.user_id if 'users.id' in targets else row.child_id if 'children.id' in targets else None
            if subject_id is None:
                continue
            count = db.scalar(select(func.count()).select_from(table).where(column == subject_id))
            if count:
                references.append({'table': table.name, 'column': column.name, 'rows': count})
    return {
        'request': request_json(row), 'user_id': str(row.user_id), 'family_id': str(row.family_id) if row.family_id else None,
        'child_id': str(row.child_id) if row.child_id else None, 'reason': row.reason,
        'account_closed': bool(subject and subject.closed_at), 'families': families, 'references': references,
        'shared_data_policy': '保留其他成员的共享衣物、家庭、孩子和历史计划；只清理经核验的申请范围。User/Membership以无身份标识的tombstone保留外键，不能级联删除。',
        'manual_cleanup': MANUAL_CLEANUP,
        'events': [{'action': item.action, 'operator': item.operator, 'note': item.note,
                    'evidence': item.evidence, 'created_at': item.created_at.isoformat()}
                   for item in db.scalars(select(PrivacyRequestEvent).where(PrivacyRequestEvent.request_id == row.id)
                                         .order_by(PrivacyRequestEvent.id))],
    }


def close_account_access(db, subject, now):
    # Discovery may have opened an old REPEATABLE READ snapshot. Lock both
    # sides of the join for a current read, including families just joined.
    # MySQL can visit Membership first. Do not wait with it locked while
    # another transaction holds Family and is about to update Membership.
    active = (select(Family, Membership).join(Membership)
              .where(Membership.user_id == subject.id, Membership.status == 'active')
              .order_by(Family.id).with_for_update(nowait=True)
              .execution_options(populate_existing=True))
    try:
        pairs = db.execute(active).all()
    except OperationalError as exc:
        if exc.orig.args and exc.orig.args[0] == 3572:  # MySQL ER_LOCK_NOWAIT
            fail(409, 'VERSION_CONFLICT', '家庭资料正在更新，请稍后重试注销')
        raise
    families = []
    for family, member in pairs:
        members = list(db.scalars(select(Membership).where(Membership.family_id == family.id,
                                                           Membership.status == 'active').with_for_update()
                                 .execution_options(populate_existing=True)))
        others = [item for item in members if item.user_id != subject.id]
        if member.role == 'admin' and others and not any(item.role == 'admin' for item in others):
            fail(409, 'LAST_ADMIN', '共享家庭须先移交管理员权限，再处理注销')
        families.append((family, member, others))
    # Validate every family first: partial removal is never committed after a later guard fails.
    from app.v2.preferences.models import PreferenceSettings
    for family, member, others in families:
        for preferences in db.scalars(select(PreferenceSettings).where(PreferenceSettings.designated_member_id == member.id)
                                     .with_for_update()):
            preferences.mode = 'family'
            preferences.designated_member_id = None
            preferences.version += 1
        member.status = 'removed'
        family.version += 1
        if not others:
            # A stale invitation must not resurrect a family with no active administrator.
            for invitation in db.scalars(select(Invitation).where(Invitation.family_id == family.id).with_for_update()):
                invitation.revoked_at = now
    for invitation in db.scalars(select(Invitation).where(Invitation.created_by == subject.id).with_for_update()):
        invitation.revoked_at = now
    for consent in db.scalars(select(PrivacyConsent).where(PrivacyConsent.user_id == subject.id).with_for_update()):
        consent.accepted = False
        consent.guardian_accepted = False
        consent.revoked_at = now
    subject.openid = 'closed:' + uuid4().hex
    subject.nickname = '已注销用户'
    subject.closed_at = now


def manage_request(db, request_id, action, operator, note, evidence=None, now=None):
    operator, note = operator.strip(), note.strip()
    if not operator or len(operator) > 120 or not note or len(note) > 2000:
        fail(422, 'VALIDATION_ERROR', '处理人和处理说明不能为空或超出长度限制')
    if action not in TRANSITIONS:
        fail(422, 'VALIDATION_ERROR', '未知处理动作')
    now = now or utcnow()
    # Discovery is read-only: user_id is immutable for an application's request.
    # Match authenticated writes (User -> PrivacyRequest) before taking either
    # mutable row lock, so a client retry and this CLI cannot lock in reverse.
    subject_id = db.scalar(select(PrivacyRequest.user_id).where(PrivacyRequest.id == request_id))
    if subject_id is None:
        fail(404, 'NOT_FOUND', '隐私申请不存在')
    # A closed tombstone must remain manageable while deletion is processing;
    # lock_active_user would incorrectly prevent its completion.
    subject = db.scalar(select(User).where(User.id == subject_id).with_for_update()
                        .execution_options(populate_existing=True))
    row = get_request(db, request_id, lock=True)
    allowed, status = TRANSITIONS[action]
    if row.status not in allowed:
        fail(409, 'PRIVACY_REQUEST_STATE', '当前申请状态不允许此处理动作')
    evidence = evidence or {}
    if not isinstance(evidence, dict):
        fail(422, 'VALIDATION_ERROR', '处理证据须为JSON对象')
    if action == 'complete' and row.kind != 'feedback':
        if any(not isinstance(evidence.get(name), str) or not evidence[name].strip() for name in EVIDENCE_FIELDS):
            fail(409, 'CLEANUP_EVIDENCE_REQUIRED', '须核验数据库、私有存储、备份、共享保留边界及复核人证据后才能完成')
    if action == 'begin':
        if row.kind == 'account_deletion':
            if subject.closed_at is None:
                close_account_access(db, subject, now)
        elif row.kind == 'child_deletion':
            # Submission is insufficient if membership/guardianship authority was removed afterward.
            family_access(db, row.family_id, subject, ('admin',), lock=True)
            child = db.scalar(select(Child).where(Child.id == row.child_id, Child.family_id == row.family_id)
                              .with_for_update().execution_options(populate_existing=True))
            if child is None:
                fail(404, 'NOT_FOUND', '儿童档案不存在，须人工核查')
            child.archived_at = now
            child.version += 1
    row.status = status
    row.updated_at = now
    if action in ('reject', 'complete'):
        row.resolution = note
    db.add(PrivacyRequestEvent(request_id=row.id, action=action, operator=operator, note=note,
                              evidence=evidence, created_at=now))
    db.flush()
    return request_json(row)
