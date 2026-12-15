"""Refresh privacy capability after the caller obtains its serialization locks."""
from sqlalchemy import select
from app.v2.core.errors import fail


def require_current_consent(db, user, settings, *, guardian=False):
    if settings is None:
        return
    from app.v2.privacy.policy import enforcement_enabled, policy
    from app.v2.privacy.service import require_consent
    from app.v2.privacy.models import PrivacyConsent
    if not enforcement_enabled(settings):
        return
    current_policy = policy(settings)
    if not current_policy['ready']:
        require_consent(db, user, settings, guardian=guardian)
    # Keep a strong reference through require_consent: ORM identity-map rows
    # are weakly held, and its ordinary SELECT may use an older MySQL snapshot.
    current = db.scalar(select(PrivacyConsent)
        .where(PrivacyConsent.user_id == user.id, PrivacyConsent.version == current_policy['version'])
        .with_for_update().execution_options(populate_existing=True))
    if current is None:
        fail(403, 'PRIVACY_CONSENT_REQUIRED', '请先阅读并同意当前隐私政策')
    require_consent(db, user, settings, guardian=guardian)
