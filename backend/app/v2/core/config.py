from __future__ import annotations

from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
import ipaddress
import re

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.v2.core.privacy_identity import privacy_contact_valid, privacy_operator_complete

BACKEND_ROOT = Path(__file__).resolve().parents[3]


def valid_hostname(host, *, public=False):
    try:
        ipaddress.ip_address(host)
        return not public
    except ValueError:
        pass
    if not host or len(host) > 253 or not all(re.fullmatch(
        r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in host.split('.')):
        return False
    if not public:
        return True
    tld = host.rsplit('.', 1)[-1]
    return '.' in host and bool(re.fullmatch(r'(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})', tld)) and tld not in {
        'test', 'invalid', 'example', 'internal', 'local', 'localhost'}


def valid_https_url(value, *, host_only=False, public=False):
    try:
        parts = urlsplit(value)
        return (parts.scheme == 'https' and valid_hostname((parts.hostname or '').lower(), public=public)
            and not (parts.username or parts.password or parts.query or parts.fragment)
            and parts.port in (None, 443) and (not host_only or parts.path in ('', '/')))
    except ValueError:
        return False


class V2Settings(BaseSettings):
    database_url: str
    jwt_secret: SecretStr
    env: Literal['development', 'test', 'production'] = 'development'
    public_api_base_url: str = ''
    privacy_operator: str = ''
    privacy_contact_email: str = ''
    privacy_policy_version: str = '2026-10-07'
    privacy_enforce: bool | None = None
    dev_wechat_mock: bool = False
    wechat_appid: str = ''
    wechat_secret: SecretStr = SecretStr('')
    qweather_api_host: str = ''
    qweather_api_key: SecretStr = SecretStr('')
    private_storage_dir: str = str(BACKEND_ROOT / 'var' / 'private-media')
    upload_max_bytes: int = 12 * 1024 * 1024
    recognition_provider: Literal['qwen', 'ark', 'disabled'] = 'ark'
    recognition_model: str = 'doubao-seed-2-1-lite-260915'
    qwen_api_key: SecretStr = SecretStr('')
    qwen_base_url: str = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
    ark_api_key: SecretStr = SecretStr('')
    ark_base_url: str = 'https://ark.cn-beijing.volces.com/api/v3'
    recognition_max_attempts: int = 3
    recognition_lease_seconds: int = 120
    family_recognition_daily_limit: int = 100
    family_pending_recognition_limit: int = 50
    family_storage_max_bytes: int = 512 * 1024 * 1024
    worker_heartbeat_ttl_seconds: int = 120
    media_gc_grace_seconds: int = 86400
    outfit_provider: Literal['qwen', 'ark', 'disabled'] = 'disabled'
    outfit_model: str = 'qwen3.7-plus-2026-05-26'
    outfit_timeout_seconds: int = 15
    jwt_issuer: str = 'zhida-v2'
    jwt_audience: str = 'zhida-miniprogram-v2'
    jwt_ttl_seconds: int = 604800
    model_config = SettingsConfigDict(
        env_prefix='V2_', env_file=str(BACKEND_ROOT / '.env.v2'), extra='ignore',
        hide_input_in_errors=True,
    )

    @model_validator(mode='after')
    def validate_settings(self):
        if not self.database_url.strip() or not self.jwt_secret.get_secret_value().strip():
            raise ValueError('V2_DATABASE_URL and V2_JWT_SECRET must not be empty')
        if self.env == 'production' and self.dev_wechat_mock:
            raise ValueError('Wechat mock is forbidden in production')
        if self.privacy_enforce is None:
            self.privacy_enforce = self.env != 'test'
        # Preserve controls so normalization cannot turn malformed disclosure fields into valid ones.
        self.privacy_operator = self.privacy_operator.strip(' ')
        self.privacy_contact_email = self.privacy_contact_email.strip(' ')
        self.privacy_policy_version = self.privacy_policy_version.strip()
        if not self.privacy_policy_version or len(self.privacy_policy_version) > 40:
            raise ValueError('Privacy policy version must be between 1 and 40 characters')
        if any(value <= 0 for value in (self.family_recognition_daily_limit,
            self.family_pending_recognition_limit, self.family_storage_max_bytes,
            self.worker_heartbeat_ttl_seconds, self.media_gc_grace_seconds)):
            raise ValueError('Family quotas and operational intervals must be positive')
        if self.jwt_ttl_seconds <= 0:
            raise ValueError('JWT lifetime must be positive')
        if self.upload_max_bytes <= 0 or self.recognition_max_attempts not in range(1, 6) or self.recognition_lease_seconds < 30:
            raise ValueError('Invalid media/recognition limits')
        if not 1 <= self.outfit_timeout_seconds <= 60:
            raise ValueError('Invalid outfit timeout')
        if not Path(self.private_storage_dir).is_absolute():
            raise ValueError('Private storage path must be absolute')
        for value in (self.qwen_base_url, self.ark_base_url):
            if not valid_https_url(value, public=self.env == 'production'):
                raise ValueError('Model API base URLs require a valid HTTPS hostname without embedded credentials')
        if self.qweather_api_host and not valid_https_url(self.qweather_api_host,
                host_only=True, public=self.env == 'production'):
            raise ValueError('V2_QWEATHER_API_HOST must be a valid HTTPS host without credentials, path or query')
        if self.env == 'production':
            self.validate_production()
        return self

    def validate_production(self):
        if self.dev_wechat_mock:
            raise ValueError('Wechat mock is forbidden in production')
        if not all(valid_https_url(value, public=True) for value in (self.qwen_base_url, self.ark_base_url)):
            raise ValueError('Production model APIs require public HTTPS hostnames')
        if not valid_https_url(self.qweather_api_host, host_only=True, public=True):
            raise ValueError('Production requires a valid public HTTPS weather host')
        from sqlalchemy.engine import make_url
        try:
            database = make_url(self.database_url)
        except Exception:
            raise ValueError('Production database URL is invalid') from None
        if (database.drivername != 'mysql+pymysql' or
            not re.fullmatch(r'zhida_kids_v2_[A-Za-z0-9_]+', database.database or '') or
            database.database in {'zhida_kids_v2_test', 'zhida_kids_v2_migration_test'}):
            raise ValueError('Production requires mysql+pymysql and an isolated MySQL v2 business database')
        secret = self.jwt_secret.get_secret_value()
        if len(secret) < 32 or len(set(secret)) < 8:
            raise ValueError('Production requires a long random JWT secret')
        if not self.privacy_enforce:
            raise ValueError('Production requires privacy enforcement')
        if not privacy_operator_complete(self.privacy_operator):
            raise ValueError('Production requires V2_PRIVACY_OPERATOR')
        if not privacy_contact_valid(self.privacy_contact_email):
            raise ValueError('Production requires a valid V2_PRIVACY_CONTACT_EMAIL')
        parsed = urlsplit(self.public_api_base_url)
        if not valid_https_url(self.public_api_base_url, public=True) or parsed.path.rstrip('/') != '/v2':
            raise ValueError('Production requires a public HTTPS V2_PUBLIC_API_BASE_URL ending in /v2')
        if not self.wechat_appid.strip() or not self.wechat_secret.get_secret_value().strip():
            raise ValueError('Production requires real Wechat credentials')
        if not self.qweather_api_host or not self.qweather_api_key.get_secret_value():
            raise ValueError('Production requires target-day weather credentials')
        if self.recognition_provider != 'disabled':
            key = self.ark_api_key if self.recognition_provider == 'ark' else self.qwen_api_key
            if not key.get_secret_value():
                raise ValueError('Production recognition provider credentials are missing')
        if self.outfit_provider != 'disabled':
            key = self.ark_api_key if self.outfit_provider == 'ark' else self.qwen_api_key
            if not key.get_secret_value():
                raise ValueError('Production outfit provider credentials are missing')
