"""Serialize actor mutations against account closure and consent withdrawal."""
from sqlalchemy import select

from app.v2.core.errors import fail
from app.v2.identity.models import User


def lock_active_user(db, user_id):
    user = db.scalar(select(User).where(User.id == user_id).with_for_update()
                     .execution_options(populate_existing=True))
    if user is None or user.closed_at is not None:
        fail(401, 'UNAUTHORIZED', '登录已失效，请重新登录')
    return user
