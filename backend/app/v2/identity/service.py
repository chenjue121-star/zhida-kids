from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from app.v2.identity.models import User


_LEGACY_WECHAT_APPID = 'wx33ab8a66217dc933'


def user_json(user):
    return {'id': str(user.id), 'nickname': user.nickname}


def get_or_create_user(db, identity, wechat_appid=''):
    openid = identity['openid']
    if wechat_appid and wechat_appid != _LEGACY_WECHAT_APPID:
        # New apps never fall back to another app's historical, unscoped identity.
        openid = 'wxapp-v1:' + sha256((wechat_appid + '\0' + openid).encode('utf-8')).hexdigest()
    user = db.execute(select(User).where(User.openid == openid)).scalar_one_or_none()
    if user is not None:
        return user
    try:
        with db.begin_nested():
            user = User(openid=openid, nickname=identity.get('nickname', '')[:80])
            db.add(user)
            db.flush()
    except IntegrityError:
        # A locking read sees the winner even under MySQL REPEATABLE READ.
        user = db.execute(select(User).where(User.openid == openid).with_for_update()).scalar_one_or_none()
        if user is None:
            raise
    return user
