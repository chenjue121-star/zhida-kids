"""Fixed synthetic graph and scoped replay used only by the isolated rehearsal.

This is deliberately not a general privacy purge or production restore tool.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import secrets

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import MetaData, Table, create_engine, delete, func, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.v2.children.models import Child, ChildMeasurement
from app.v2.core.config import V2Settings
from app.v2.core.database import load_metadata
from app.v2.core.schema import SCHEMA_REVISION
from app.v2.families.models import Family, Invitation, Membership, MutationReceipt
from app.v2.identity.models import User
from app.v2.identity.tokens import issue_token
from app.v2.main import create_app
from app.v2.media.models import MediaAsset
from app.v2.media.storage import FileStorage
from app.v2.operations.models import FamilyRecognitionUsage, MediaAssetSize, RecognitionReservation
from app.v2.privacy.admin import manage_request
from app.v2.privacy.models import PrivacyConsent, PrivacyRequest
from app.v2.recognition.models import IntakeBatch, IntakeItem, RecognitionAttempt
from app.v2.wardrobe.models import ChildClothing, Clothing
from scripts.joint_restore_rehearsal import (BACKEND, SOURCE, TARGET, Ledger, canonical, checked_path,
    digest, private_inventory, write_json)


def checked_url(value, root, role):
    url = make_url(value)
    database = SOURCE if role == 'source' else TARGET if role == 'target' else None
    if (url.drivername != 'mysql+pymysql' or database is None or url.database != database or url.host or url.port
            or url.username != ('jr_source' if role == 'source' else 'jr_restore') or not url.password
            or dict(url.query) != {'unix_socket': str(root / 's.sock'), 'charset': 'utf8mb4'}):
        raise ValueError('Only this fresh isolated socket and fixed database are allowed')
    return url


def _normal(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return {'bytes': value.hex()}
    if isinstance(value, dict):
        return {str(k): _normal(v) for k, v in sorted(value.items())}
    if isinstance(value, (tuple, list)):
        return [_normal(v) for v in value]
    return value


def table_rows(connection):
    result = {}
    metadata = MetaData()
    metadata.reflect(bind=connection)
    for name, table in sorted(metadata.tables.items()):
        columns = sorted(table.columns, key=lambda col: col.name)
        rows = connection.execute(select(*columns)).mappings().all()
        result[name] = {'columns': [(col.name, str(col.type)) for col in columns],
                       'rows': sorted(digest(canonical(_normal(dict(row)))) for row in rows),
                       'count': len(rows)}
    return result


def _preserved(db, fixture):
    """All B records and specific A keep records; no creator-based inference."""
    result = {}
    for table_name, ids in fixture['preserve'].items():
        table = load_metadata().tables[table_name]
        # Every table selected here has a single `id` or asset_id key.
        key = table.c.asset_id if table_name == 'media_asset_sizes' else table.c.child_id if table_name == 'child_preference_settings' else table.c.id
        rows = db.execute(select(table).where(key.in_(ids))).mappings().all()
        result[table_name] = sorted(digest(canonical(_normal(dict(row)))) for row in rows)
        if len(rows) != len(ids):
            raise ValueError('Preserved record missing')
    return result


def seed(db, media, identity):
    if not identity.startswith('jr-synthetic-'):
        raise ValueError('Synthetic prefix required')
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    users = [User(openid=f'{identity}-{label}', nickname=f'jr-synthetic-{label}') for label in ('A1', 'A2', 'B1', 'B2')]
    db.add_all(users)
    db.flush()
    a1, a2, b1, b2 = users
    families = [Family(name='jr-synthetic-family-A', created_by=a1.id), Family(name='jr-synthetic-family-B', created_by=b1.id)]
    db.add_all(families)
    db.flush()
    a, b = families
    members = [Membership(family_id=fid, user_id=user.id, role=role) for fid, user, role in
        ((a.id, a1, 'admin'), (a.id, a2, 'admin'), (b.id, b1, 'admin'), (b.id, b2, 'viewer'))]
    db.add_all(members)
    children = [Child(family_id=fid, nickname='jr-synthetic-' + label, age_months=age,
                      age_recorded_on=now.date(), skin_tone='neutral') for fid, label, age in
                     ((a.id, 'A-child-delete', 25), (a.id, 'A-child-keep', 49), (b.id, 'B-child-keep', 61))]
    db.add_all(children)
    db.flush()
    from app.v2.preferences.schemas import InitialPreferences
    from app.v2.preferences.service import create_defaults
    measurements = []
    for i, child in enumerate(children):
        create_defaults(db, child, InitialPreferences())
        measurement = ChildMeasurement(child_id=child.id, height_cm=90 + i * 7,
                                       weight_kg=13 + i * 3, measured_on=now.date())
        measurements.append(measurement)
        db.add(measurement)
    db.add_all([PrivacyConsent(user_id=u.id, version='2026-10-07', accepted=True,
                              guardian_accepted=True, accepted_at=now) for u in users])
    db.flush()
    storage = FileStorage(media)
    assets = []
    for fid, color in ((a.id, (30, 110, 170)), (a.id, (180, 60, 40)), (b.id, (30, 110, 170))):
        buffer = BytesIO()
        Image.new('RGB', (24, 18), color).save(buffer, 'JPEG')
        content = buffer.getvalue()
        checksum = sha256(content).hexdigest()
        key = storage.put(fid, checksum, content)
        asset = MediaAsset(family_id=fid, sha256=checksum, object_key=key, width=24, height=18)
        db.add(asset)
        db.flush()
        db.add(MediaAssetSize(asset_id=asset.id, size_bytes=len(content)))
        assets.append(asset)
    shared, private, b_asset = assets
    garments = [Clothing(family_id=fid, created_by=creator, name='jr-synthetic-' + name,
                        category='top', asset_id=asset, colors=['blue']) for fid, creator, name, asset in
                       ((a.id, a1.id, 'A-shared-one', shared.id), (a.id, a1.id, 'A-shared-two', shared.id),
                        (b.id, b1.id, 'B-garment', b_asset.id))]
    db.add_all(garments)
    db.flush()
    associations = []
    for garment, child in ((garments[0], children[0]), (garments[0], children[1]), (garments[1], children[1]), (garments[2], children[2])):
        link = ChildClothing(clothing_id=garment.id, child_id=child.id, fit='fit')
        db.add(link)
        associations.append(link)
    batch = IntakeBatch(family_id=a.id, created_by=a1.id, default_child_id=children[0].id)
    db.add(batch)
    db.flush()
    item = IntakeItem(batch_id=batch.id, client_id='jr-synthetic-private-item', source='photo', asset_id=private.id, status='failed', generation=1)
    db.add(item)
    db.flush()
    attempt = RecognitionAttempt(item_id=item.id, generation=1, status='failed', tries=1,
                                 request_id='jr-synthetic-failed-request', error={'code': 'SYNTHETIC_FAILURE'})
    db.add(attempt)
    db.flush()
    db.add(RecognitionReservation(attempt_id=attempt.id, reserved_date=now.date(), charged_try=1))
    db.add(FamilyRecognitionUsage(family_id=a.id, usage_date=now.date(), recognition_requests=1))
    invitation_token = secrets.token_hex(24)
    invitation = Invitation(family_id=a.id, token_hash=sha256(invitation_token.encode()).hexdigest(),
                            role='viewer', expires_at=now + timedelta(days=7), created_by=a1.id)
    receipt = MutationReceipt(actor_id=a2.id, operation='jr-synthetic-history', idempotency_key=identity,
        request_hash=sha256(identity.encode()).hexdigest(), status_code=200,
        response_body={'deleted_child': {'id': children[0].id, 'nickname': children[0].nickname},
                       'keep_child': {'id': children[1].id, 'nickname': children[1].nickname}})
    db.add_all([invitation, receipt])
    db.flush()
    from app.v2.preferences.models import PreferenceProfile, PreferenceSettings
    keep_children = [children[1].id, children[2].id]
    preserve = {'users': [a2.id, b1.id, b2.id], 'families': [b.id], 'memberships': [m.id for m in members[1:]],
        'children': keep_children, 'child_measurements': [measurements[1].id, measurements[2].id],
        'clothing': [g.id for g in garments], 'child_clothing': [link.id for link in associations[1:]],
        'media_assets': [shared.id, b_asset.id], 'media_asset_sizes': [shared.id, b_asset.id],
        'privacy_consents': list(db.scalars(select(PrivacyConsent.id).where(PrivacyConsent.user_id.in_([a2.id, b1.id, b2.id])))),
        'preference_profiles': list(db.scalars(select(PreferenceProfile.id).where(PreferenceProfile.child_id.in_(keep_children)))),
        'child_preference_settings': list(db.scalars(select(PreferenceSettings.child_id).where(PreferenceSettings.child_id.in_(keep_children))))}
    fixture = {'synthetic': True, 'identity': identity, 'schema': SCHEMA_REVISION, 'now': now.isoformat(),
        'users': [u.id for u in users], 'families': [f.id for f in families], 'children': [c.id for c in children],
        'assets': [asset.id for asset in assets], 'private_key': private.object_key,
        'shared_keys': [shared.object_key, b_asset.object_key], 'garments': [g.id for g in garments],
        'batch': batch.id, 'item': item.id, 'attempt': attempt.id, 'receipt': receipt.id,
        'invitation': invitation.id, 'invitation_token': invitation_token, 'preserve': preserve,
        'usage_date': now.date().isoformat()}
    fixture['preserved_rows'] = _preserved(db, fixture)
    fixture['preserved_media'] = {key: {'sha256': sha256(storage.get(key)).hexdigest(), 'bytes': len(storage.get(key))} for key in fixture['shared_keys']}
    scope = {'identity': identity, 'schema': SCHEMA_REVISION, 'family_id': a.id, 'cleanup_item_id': item.id,
             'cleanup_attempt_id': attempt.id, 'cleanup_asset_id': private.id, 'cleanup_object_key': private.object_key,
             'receipt_id': receipt.id, 'receipt_target_field': 'deleted_child',
             'keep_children': keep_children, 'keep_assets': [shared.id, b_asset.id],
             'subject_digest': digest(canonical({'user': a1.openid, 'child': children[0].nickname}))}
    fixture['cases'] = [{**scope, 'case_id': identity + '-account', 'kind': 'account_deletion', 'user_id': a1.id, 'child_id': None},
                        {**scope, 'case_id': identity + '-child', 'kind': 'child_deletion', 'user_id': a2.id, 'child_id': children[0].id}]
    return fixture


def _fixture_valid(fixture):
    if fixture.get('synthetic') is not True or not fixture.get('identity', '').startswith('jr-synthetic-') or fixture.get('schema') != SCHEMA_REVISION:
        raise ValueError('Only the fixed synthetic fixture is supported')
    if len(fixture['users']) != 4 or len(fixture['families']) != 2 or len(fixture['children']) != 3:
        raise ValueError('Fixture scope invalid')


def apply_deletions(db, media, fixture):
    _fixture_valid(fixture)
    # Validate all durable intents before any database or filesystem mutation.
    request_times = {}
    for case in fixture['cases']:
        try:
            intent = datetime.fromisoformat(case['requested_at'])
            backup = datetime.fromisoformat(case['backup_completed_at'])
            if intent.tzinfo is not None:
                intent = intent.astimezone(timezone.utc).replace(tzinfo=None)
            if backup.tzinfo is not None:
                backup = backup.astimezone(timezone.utc).replace(tzinfo=None)
            if intent < backup or intent.microsecond:
                raise ValueError('Intent time must follow backup and match MySQL second precision')
            request_times[case['case_id']] = intent
        except (KeyError, TypeError):
            raise ValueError('Durable post-backup intent time required') from None
    a1, a2, _, _ = fixture['users']
    deleted_child = fixture['children'][0]
    for case in fixture['cases']:
        now = request_times[case['case_id']]
        row = db.scalar(select(PrivacyRequest).where(PrivacyRequest.user_id == case['user_id'], PrivacyRequest.client_id == case['case_id']))
        if row is None:
            row = PrivacyRequest(user_id=case['user_id'], family_id=fixture['families'][0] if case['kind'] == 'child_deletion' else None, child_id=case['child_id'],
                kind=case['kind'], client_id=case['case_id'], request_hash=digest(canonical(case)),
                reason='jr-synthetic reviewed scope; no real person', created_at=now, updated_at=now)
            db.add(row)
            db.flush()
        if row.status == 'pending':
            manage_request(db, row.id, 'approve', 'jr-synthetic-operator', 'jr-synthetic approved fixture scope', now=now)
        if row.status == 'approved':
            manage_request(db, row.id, 'begin', 'jr-synthetic-operator', 'jr-synthetic access closure and scoped cleanup', now=now)
        if row.status != 'processing':
            raise ValueError('Unexpected replay request state')
    child = db.get(Child, deleted_child)
    child.nickname = 'jr-synthetic-erased'
    child.birthday = child.age_months = child.age_recorded_on = child.skin_tone = None
    db.execute(delete(ChildMeasurement).where(ChildMeasurement.child_id == deleted_child))
    db.execute(delete(ChildClothing).where(ChildClothing.child_id == deleted_child))
    receipt = db.get(MutationReceipt, fixture['receipt'])
    value = dict(receipt.response_body)
    value['deleted_child'] = {'erased': True}
    receipt.response_body = value
    # Exact order and keys; no `created_by` bulk cleanup or daily quota reset.
    db.execute(delete(RecognitionReservation).where(RecognitionReservation.attempt_id == fixture['attempt']))
    db.execute(delete(RecognitionAttempt).where(RecognitionAttempt.id == fixture['attempt']))
    db.execute(delete(IntakeItem).where(IntakeItem.id == fixture['item']))
    db.execute(delete(IntakeBatch).where(IntakeBatch.id == fixture['batch']))
    db.flush()
    asset = db.get(MediaAsset, fixture['assets'][1])
    storage = FileStorage(media)
    if asset is not None:
        if asset.family_id != fixture['families'][0] or asset.object_key != fixture['private_key']:
            raise ValueError('Cleanup asset scope changed')
        for model in (Clothing, IntakeItem):
            if db.scalar(select(func.count()).select_from(model).where(model.asset_id == asset.id)):
                raise ValueError('Cleanup asset has a retained reference')
        # Controlled fixture JSON is exhaustively checked before deleting bytes.
        for table in load_metadata().tables.values():
            for col in table.columns:
                from sqlalchemy import JSON
                if isinstance(col.type, JSON):
                    for entry in db.scalars(select(col)):
                        if fixture['private_key'] in json.dumps(entry, sort_keys=True):
                            raise ValueError('Cleanup media remains in retained JSON')
        storage.delete(asset.object_key)
        db.execute(delete(MediaAssetSize).where(MediaAssetSize.asset_id == asset.id))
        db.delete(asset)
    elif (Path(media) / fixture['private_key']).exists():
        raise ValueError('Cleanup object remains without its reviewed asset')
    db.flush()


def verify_deletions(db, media, fixture):
    _fixture_valid(fixture)
    a1, a2, _, _ = fixture['users']
    subject = db.get(User, a1)
    if subject.closed_at is None or not subject.openid.startswith('closed:') or subject.nickname != '已注销用户':
        raise ValueError('Account tombstone not preserved')
    if db.scalar(select(Membership.status).where(Membership.user_id == a1)) != 'removed':
        raise ValueError('Deleted user membership revived')
    for consent in db.scalars(select(PrivacyConsent).where(PrivacyConsent.user_id == a1)):
        if consent.accepted or consent.guardian_accepted or consent.revoked_at is None:
            raise ValueError('Deleted user consent revived')
    if db.get(Invitation, fixture['invitation']).revoked_at is None:
        raise ValueError('Old invitation revived')
    child = db.get(Child, fixture['children'][0])
    if (child.archived_at is None or child.nickname != 'jr-synthetic-erased'
            or any(getattr(child, name) is not None for name in ('birthday', 'age_months', 'age_recorded_on', 'skin_tone'))):
        raise ValueError('Deleted child fields revived')
    for model in (ChildMeasurement, ChildClothing):
        if db.scalar(select(func.count()).select_from(model).where(model.child_id == child.id)):
            raise ValueError('Deleted child associations revived')
    receipt = db.get(MutationReceipt, fixture['receipt'])
    if receipt.response_body['deleted_child'] != {'erased': True} or receipt.response_body['keep_child']['id'] != fixture['children'][1]:
        raise ValueError('Historical field replay failed')
    for model, key in ((IntakeBatch, fixture['batch']), (IntakeItem, fixture['item']),
                       (RecognitionAttempt, fixture['attempt']), (RecognitionReservation, fixture['attempt']),
                       (MediaAsset, fixture['assets'][1]), (MediaAssetSize, fixture['assets'][1])):
        if db.get(model, key) is not None:
            raise ValueError('Deleted private graph revived')
    if (Path(media) / fixture['private_key']).exists():
        raise ValueError('Deleted private bytes revived')
    if _preserved(db, fixture) != fixture['preserved_rows']:
        raise ValueError('Shared or other-family records changed')
    inventory = private_inventory(media)
    if inventory != fixture['preserved_media']:
        raise ValueError('Retained or other-family media changed')
    usage = db.get(FamilyRecognitionUsage, (fixture['families'][0], date.fromisoformat(fixture['usage_date'])))
    if usage is None or usage.recognition_requests != 1:
        raise ValueError('Spent daily usage must remain charged')
    requests = list(db.scalars(select(PrivacyRequest)))
    if len(requests) != 2 or {r.client_id for r in requests} != {c['case_id'] for c in fixture['cases']} or any(r.status != 'processing' for r in requests):
        raise ValueError('Independent ledger requests were not recreated')
    return True


def verify_mysql(connection, media):
    inspector = inspect(connection)
    names = sorted(inspector.get_table_names())
    if len(names) != 33 or connection.execute(text('SELECT version_num FROM alembic_version')).scalars().all() != [SCHEMA_REVISION]:
        raise ValueError('Migration/schema mismatch')
    details = connection.execute(text("SELECT TABLE_NAME,ENGINE,TABLE_COLLATION FROM information_schema.tables WHERE table_schema=DATABASE() AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME")).all()
    if len(details) != 33 or any(row[1:] != ('InnoDB', 'utf8mb4_bin') for row in details):
        raise ValueError('InnoDB/utf8mb4_bin required for every table')
    if connection.execute(text('SELECT @@foreign_key_checks')).scalar_one() != 1:
        raise ValueError('Foreign key checks disabled')
    foreign_keys, orphan_total = {}, 0
    quote = connection.dialect.identifier_preparer.quote
    for name in names:
        definitions = []
        for fk in inspector.get_foreign_keys(name):
            if fk.get('referred_schema') not in (None, connection.engine.url.database):
                raise ValueError('Cross-schema FK unsupported')
            local, remote = fk['constrained_columns'], fk['referred_columns']
            join = ' AND '.join('c.' + quote(c) + '=p.' + quote(p) for c, p in zip(local, remote))
            nonnull = ' AND '.join('c.' + quote(c) + ' IS NOT NULL' for c in local)
            statement = f'SELECT COUNT(*) FROM {quote(name)} c LEFT JOIN {quote(fk["referred_table"])} p ON {join} WHERE {nonnull} AND p.{quote(remote[0])} IS NULL'
            orphan_total += connection.execute(text(statement)).scalar_one()
            definitions.append({'name': fk['name'], 'columns': local, 'target': fk['referred_table'],
                                'target_columns': remote, 'options': fk.get('options', {})})
        foreign_keys[name] = sorted(definitions, key=lambda value: value['name'])
    if orphan_total:
        raise ValueError('Foreign key orphans found')
    media_inventory = private_inventory(media)
    assets = connection.execute(select(MediaAsset.__table__)).mappings().all()
    if set(media_inventory) != {asset['object_key'] for asset in assets}:
        raise ValueError('Database media inventory mismatch')
    for asset in assets:
        expected = f'families/{asset["family_id"]}/{asset["sha256"][:2]}/{asset["sha256"]}.jpg'
        if asset['object_key'] != expected or asset['content_type'] != 'image/jpeg':
            raise ValueError('Asset scope/type mismatch')
        item = media_inventory[expected]
        size = connection.execute(select(MediaAssetSize.size_bytes).where(MediaAssetSize.asset_id == asset['id'])).scalar_one()
        if item['sha256'] != asset['sha256'] or item['bytes'] != size:
            raise ValueError('Media hash/size ledger mismatch')
        with Image.open(Path(media) / expected) as image:
            if image.format != 'JPEG' or image.size != (asset['width'], asset['height']):
                raise ValueError('Media pixels/type mismatch')
    for table, family_sql in (('clothing', 'r.family_id'), ('intake_items', 'b.family_id')):
        batch_join = ' JOIN intake_batches b ON b.id=r.batch_id' if table == 'intake_items' else ''
        if connection.execute(text(f'SELECT COUNT(*) FROM {table} r{batch_join} JOIN media_assets a ON a.id=r.asset_id WHERE {family_sql}<>a.family_id')).scalar_one():
            raise ValueError('Cross-family media reference')
    if connection.execute(text("SELECT COUNT(*) FROM recognition_attempts WHERE status IN ('queued','running') OR lease_until IS NOT NULL")).scalar_one():
        raise ValueError('Active recognition work exists')
    if connection.execute(text('SELECT COUNT(*) FROM worker_heartbeats')).scalar_one():
        raise ValueError('Unexpected worker')
    if connection.execute(text('SELECT COUNT(*) FROM recognition_reservations r LEFT JOIN recognition_attempts a ON a.id=r.attempt_id WHERE a.id IS NULL OR a.tries<>r.charged_try')).scalar_one():
        raise ValueError('Recognition reservation mismatch')
    return {'tables': table_rows(connection), 'foreign_keys': foreign_keys, 'foreign_key_orphans': orphan_total,
            'media': media_inventory}


def settings_for(cfg, url, media):
    return V2Settings(_env_file=None, database_url=url, jwt_secret=cfg['jwt_secret'], env='test',
        private_storage_dir=str(media), recognition_provider='disabled', outfit_provider='disabled',
        privacy_enforce=True, privacy_operator='jr-synthetic-operator', privacy_contact_email='jr-synthetic@example.invalid')


def verify_access(engine, cfg, fixture, media):
    calls = []
    def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError('External provider forbidden during restore verification')
    class Forbidden:
        def __getattr__(self, name):
            return forbidden
    settings = settings_for(cfg, str(engine.url.render_as_string(hide_password=False)), media)
    tokens = fixture['tokens']
    a, b = fixture['families']
    shared, private, own_b = fixture['assets']
    a1, a2, b1, b2 = [dict(Authorization='Bearer ' + value) for value in tokens]
    app = create_app(settings, engine, wechat_exchange=forbidden, recognition_provider=Forbidden(),
                     outfit_provider=Forbidden(), forecast_provider=Forbidden())
    with TestClient(app) as client:
        requests = [('/health', None, 200), ('/ready', None, 200), ('/v2/me', a1, 401),
            (f'/v2/families/{a}/assets/{shared}/content', a1, 401),
            (f'/v2/families/{a}', a2, 200), (f'/v2/families/{a}/children/{fixture["children"][1]}', a2, 200),
            (f'/v2/families/{a}/children/{fixture["children"][0]}', a2, 404),
            (f'/v2/families/{a}/garments/{fixture["garments"][0]}', a2, 200),
            (f'/v2/families/{a}/garments/{fixture["garments"][1]}', a2, 200)]
        for path, auth, expected in requests:
            if client.get(path, headers=auth).status_code != expected:
                raise ValueError('Restored access boundary failed')
        for family, asset, auth in ((a, shared, a2), (b, own_b, b1), (b, own_b, b2)):
            for representation in ('content', 'thumbnail'):
                response = client.get(f'/v2/families/{family}/assets/{asset}/{representation}', headers=auth)
                if response.status_code != 200 or response.headers.get('Cache-Control') != 'private, no-store':
                    raise ValueError('Retained private media unavailable')
        for family, asset, auth in ((a, shared, b1), (a, shared, b2), (b, own_b, a2), (a, private, a2)):
            for representation in ('content', 'thumbnail'):
                if client.get(f'/v2/families/{family}/assets/{asset}/{representation}', headers=auth).status_code not in (403, 404):
                    raise ValueError('Cross-family/deleted image was exposed')
        for family, asset in ((a, shared), (b, own_b)):
            if client.get(f'/v2/families/{family}/assets/{asset}/content').status_code != 401:
                raise ValueError('Anonymous private media was exposed')
        response = client.get(f'/v2/families/{a}/children', headers=a2)
        if response.status_code != 200 or {item['id'] for item in response.json()} != {str(fixture['children'][1])}:
            raise ValueError('Deleted child remains in ordinary list')
        response = client.post('/v2/invitations/accept', headers=b2, json={'token': fixture['invitation_token']})
        if response.status_code != 410:
            raise ValueError('Old invitation may resurrect access')
        if client.get('/v2/privacy/status', headers=a1).status_code != 401:
            raise ValueError('Closed consent may be reused')
    if calls:
        raise ValueError('Provider called during verification')


def worker(config_path, action):
    # This entry point is invoked only by the orchestration CLI in a scrubbed process.
    config_path = checked_path(config_path)
    root = checked_path(config_path.parent)
    if config_path.name != 'private-config.json' or not root.name.startswith('jr-') or root.parent != BACKEND.parent / 'output':
        raise ValueError('Invalid isolated configuration path')
    cfg = json.loads(config_path.read_bytes())
    if cfg.get('root') != str(root) or cfg.get('synthetic') is not True:
        raise ValueError('Synthetic configuration required')
    role = 'source' if action.startswith('source-') or action in {'migrate', 'seed'} else 'target'
    url = checked_url(cfg[role + '_url'], root, role)
    media = root / 'media' if role == 'source' else root / 'stage/media'
    engine = create_engine(url, poolclass=NullPool)
    try:
        if action == 'migrate':
            config = Config(str(BACKEND / 'alembic-v2.ini'))
            config.attributes['database_url'] = url.render_as_string(hide_password=False)
            command.upgrade(config, 'head')
            with engine.connect() as connection:
                verify_mysql(connection, media)
            return
        if action == 'seed':
            with Session(engine) as db, db.begin():
                fixture = seed(db, media, 'jr-synthetic-' + secrets.token_hex(8))
                settings = settings_for(cfg, url.render_as_string(hide_password=False), media)
                fixture['tokens'] = [issue_token(db.get(User, user_id), settings)[0] for user_id in fixture['users']]
            write_json(root / 'fixture.json', fixture)
            return
        fixture = json.loads((root / 'fixture.json').read_bytes())
        case_path = root / 'post-backup-cases.json'
        if case_path.exists():
            cases = json.loads(case_path.read_bytes())
            if [{key: value for key, value in case.items() if key not in {'requested_at', 'backup_completed_at'}} for case in cases] != fixture['cases']:
                raise ValueError('Post-backup case scope changed')
            fixture['cases'] = cases
        if action in {'source-before', 'source-after-backup', 'target-before-replay', 'target-after-first-replay', 'target-after-second-replay'}:
            with engine.connect() as connection:
                value = verify_mysql(connection, media)
            write_json(root / (action + '.json'), value)
            return
        if action in {'source-cleanup', 'target-replay', 'target-replay-again'}:
            ledger = Ledger(root / 'ledger', existing=True)
            rows = ledger._read() if role == 'source' else ledger.read_complete()
            approved = [row['case'] for row in rows if row['state'] == 'INTENT']
            if approved != fixture['cases']:
                raise ValueError('Independent ledger fixture scope mismatch')
            with Session(engine) as db, db.begin():
                if action == 'source-cleanup' and db.scalar(select(func.count()).select_from(PrivacyRequest)):
                    raise ValueError('Post-backup requests must not preexist')
                apply_deletions(db, media, fixture)
            return
        if action in {'source-verify-cleanup', 'target-verify-cleanup', 'target-verify-again'}:
            with Session(engine) as db:
                verify_deletions(db, media, fixture)
            with engine.connect() as connection:
                state = verify_mysql(connection, media)
            verify_access(engine, cfg, fixture, media)
            if action == 'target-verify-again':
                write_json(root / 'target-verification.json', {'foreign_keys_verified': True, 'media_verified': True,
                    'usage_verified': True, 'shared_boundaries_verified': True, 'access_verified': True,
                    'foreign_key_orphans': 0, 'tables': len(state['tables']), 'retained_media': len(state['media'])})
            return
        raise ValueError('Unknown isolated worker action')
    finally:
        engine.dispose()
