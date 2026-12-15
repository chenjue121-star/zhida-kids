"""Deployment checks report field names and status, never credential values."""
from __future__ import annotations

from app.v2.core.schema import SCHEMA_REVISION
from app.v2.core.config import valid_https_url
from app.v2.core.privacy_identity import privacy_contact_valid, privacy_operator_complete
from urllib.parse import urlsplit


def configuration_report(settings):
    checks = []

    def check(name, passed, message):
        checks.append({'name': name, 'passed': bool(passed), 'message': message})

    check('production_environment', settings.env == 'production', 'V2_ENV 必须为 production')
    # The full production validator checks URL syntax, secret strength and providers.
    try:
        settings.validate_production()
        valid = True
    except ValueError:
        valid = False
    check('production_configuration', valid, '生产配置、HTTPS、凭据及隐私信息必须完整有效')
    check('public_api', valid_https_url(settings.public_api_base_url, public=True) and
          urlsplit(settings.public_api_base_url).path.rstrip('/') == '/v2', '填写正式 HTTPS API 地址，以 /v2 结尾')
    check('privacy_operator', privacy_operator_complete(settings.privacy_operator), '填写真实运营主体名称或姓名')
    check('privacy_contact', privacy_contact_valid(settings.privacy_contact_email),
          '填写隐私及反馈联系邮箱')
    check('privacy_enforcement', settings.privacy_enforce, '启用用户政策及监护人同意检查')
    check('wechat', bool(settings.wechat_appid and settings.wechat_secret.get_secret_value()) and not settings.dev_wechat_mock,
          '配置真实微信登录，并关闭模拟登录')
    check('weather', valid_https_url(settings.qweather_api_host, host_only=True, public=True) and
          bool(settings.qweather_api_key.get_secret_value()),
          '配置目标日期天气服务')
    for name, provider in (('recognition', settings.recognition_provider), ('outfits', settings.outfit_provider)):
        key = settings.ark_api_key if provider == 'ark' else settings.qwen_api_key
        base = settings.ark_base_url if provider == 'ark' else settings.qwen_base_url
        check(name, provider == 'disabled' or (bool(key.get_secret_value()) and valid_https_url(base, public=True)),
              '配置所选模型供应商地址及凭据，或明确关闭该能力')
    return {'status': 'ready' if all(item['passed'] for item in checks) else 'blocked',
            'schema_revision': SCHEMA_REVISION, 'checks': checks}


def runtime_report(settings):
    from sqlalchemy import text
    from app.v2.core.database import build_engine, load_metadata, session_factory
    from app.v2.media.storage import FileStorage
    from app.v2.operations.service import runtime_status
    engine = None
    try:
        engine = build_engine(settings.database_url)
        load_metadata()
        with engine.connect() as connection:
            current = connection.execute(text('SELECT version_num FROM alembic_version')).scalars().all()
        if current != [SCHEMA_REVISION]:
            return {'status': 'not_ready', 'database_migrated': False}
        result = runtime_status(session_factory(engine), FileStorage(settings.private_storage_dir), settings)
        return {**result, 'database_migrated': True}
    except Exception:
        # SQL and filesystem exception strings can contain private deployment details.
        return {'status': 'not_ready', 'database_migrated': False, 'message': '数据库、存储或任务运行检查失败'}
    finally:
        if engine is not None:
            engine.dispose()
