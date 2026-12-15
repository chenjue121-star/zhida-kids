from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.v2.core.database import get_db
from app.v2.core.errors import fail
from app.v2.identity.access import lock_active_user
from app.v2.identity.tokens import current_user
from app.v2.families.access import family_access
from app.v2.media.models import MediaAsset
from app.v2.media.service import normalize_image, thumbnail_image
from app.v2.recognition import service
from app.v2.recognition.models import IntakeBatch, IntakeItem
from app.v2.wardrobe.models import Clothing
from app.v2.operations.authorization import require_current_consent

router = APIRouter()
EDITORS = ('admin', 'editor')


def publish_private(db, request, fid, sha256, content):
    from app.v2.operations.limits import enforce_storage_limit
    from app.v2.operations.media import cleanup_on_rollback
    storage = request.app.state.storage
    expected_key = f'families/{fid}/{sha256[:2]}/{sha256}.jpg'
    enforce_storage_limit(db, fid, storage, len(content), request.app.state.settings, object_key=expected_key)
    object_key, created = storage.put_tracked(fid, sha256, content)
    if created:
        cleanup_on_rollback(db, request.app.state.session_factory, storage, fid, object_key)
    return object_key


@router.put('/families/{fid}/intake/batches/{bid}/items/{iid}/upload')
async def upload(fid: int, bid: int, iid: int, request: Request, user=Depends(current_user),
                 db: Session = Depends(get_db)):
    # Authenticate before accepting bytes, then release this read transaction.
    family_access(db, fid, user, EDITORS, lock=True)
    require_current_consent(db, user, request.app.state.settings, guardian=True)
    service.get_batch(db, fid, bid, user)
    service.require_item(service.get_item(db, bid, iid))
    user_id, consent_generation = user.id, user.consent_generation
    db.rollback()
    max_bytes = request.app.state.settings.upload_max_bytes
    raw = bytearray()
    async for part in request.stream():
        raw.extend(part)
        if len(raw) > max_bytes:
            fail(413, 'IMAGE_TOO_LARGE', '照片过大，请选择较小图片')
    content, sha256, width, height = normalize_image(bytes(raw), request.headers.get('content-type', ''), max_bytes)
    # Streaming released the actor lock. Recheck the worker's permissions
    # before publishing any bytes or reserving the first recognition attempt.
    user = lock_active_user(db, user_id)
    family_access(db, fid, user, EDITORS, lock=True)
    require_current_consent(db, user, request.app.state.settings, guardian=True)
    if consent_generation != user.consent_generation:
        fail(409, 'CONSENT_CHANGED', '上传期间授权已变化，请重新上传照片')
    batch = service.get_batch(db, fid, bid, user, lock=True)
    item = service.get_item(db, bid, iid, lock=True)
    service.require_item(item)
    if item.asset_id:
        existing = db.get(MediaAsset, item.asset_id)
        if existing is None or existing.family_id != fid:
            fail(404, 'NOT_FOUND', '照片不存在或暂时无法读取')
        if existing.sha256 != sha256:
            fail(409, 'IMAGE_ALREADY_UPLOADED', '照片已上传，不能替换已有候选的原图；请新增照片项')
        publish_private(db, request, fid, sha256, content)
        from app.v2.operations.limits import record_asset_size
        record_asset_size(db, existing.id, len(content))
        return service.item_json(db, item, batch)
    asset = db.scalar(select(MediaAsset).where(MediaAsset.family_id == fid, MediaAsset.sha256 == sha256).with_for_update())
    if asset is None:
        object_key = publish_private(db, request, fid, sha256, content)
        asset = MediaAsset(family_id=fid, sha256=sha256, object_key=object_key, width=width, height=height)
        db.add(asset)
        db.flush()
    else:
        publish_private(db, request, fid, sha256, content)
    from app.v2.operations.limits import record_asset_size
    record_asset_size(db, asset.id, len(content))
    item.asset_id = asset.id
    return service.enqueue(db, batch, item, max_attempts=request.app.state.settings.recognition_max_attempts,
                           now=request.app.state.clock(), settings=request.app.state.settings)


def readable_asset(db: Session, fid: int, asset_id: int, user, settings=None):
    """The original and preview representations have identical private access."""
    _, member = family_access(db, fid, user, lock=True)
    require_current_consent(db, user, settings)
    asset = db.scalar(select(MediaAsset).where(MediaAsset.id == asset_id, MediaAsset.family_id == fid)
                      .with_for_update().execution_options(populate_existing=True))
    confirmed = db.scalar(select(Clothing.id).where(Clothing.family_id == fid, Clothing.asset_id == asset_id)
                          .limit(1).with_for_update())
    own_draft = None
    if member.role in EDITORS:
        own_draft = db.scalar(select(IntakeItem.id).join(IntakeBatch).where(IntakeBatch.family_id == fid,
            IntakeBatch.created_by == user.id, IntakeItem.asset_id == asset_id).limit(1).with_for_update())
    if asset is None or (confirmed is None and own_draft is None):
        fail(404, 'NOT_FOUND', '图片不存在或无查看权限')
    return asset


def asset_response(fid: int, asset_id: int, request: Request, user, db: Session, *, thumbnail=False):
    asset = readable_asset(db, fid, asset_id, user, request.app.state.settings)
    object_key, content_type = asset.object_key, asset.content_type
    db.rollback()
    try:
        data = request.app.state.storage.get(object_key)
    except (OSError, ValueError):
        fail(404, 'NOT_FOUND', '图片暂不可用')
    if thumbnail:
        data = thumbnail_image(data)
        content_type = 'image/jpeg'
    # Storage and resizing run without a read transaction. Recheck every part
    # of the ACL after both operations before returning any private pixels.
    readable_asset(db, fid, asset_id, user, request.app.state.settings)
    return Response(data, media_type=content_type, headers={'Cache-Control': 'private, no-store',
        'X-Content-Type-Options': 'nosniff'})


@router.get('/families/{fid}/assets/{asset_id}/content')
def content(fid: int, asset_id: int, request: Request, user=Depends(current_user), db: Session = Depends(get_db)):
    return asset_response(fid, asset_id, request, user, db)


@router.get('/families/{fid}/assets/{asset_id}/thumbnail')
def thumbnail(fid: int, asset_id: int, request: Request, user=Depends(current_user), db: Session = Depends(get_db)):
    return asset_response(fid, asset_id, request, user, db, thumbnail=True)
