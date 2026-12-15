"""Public privacy disclosures and release identity checks use synthetic data only."""
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.v2.core.config import V2Settings
from app.v2.privacy.policy import policy
from app.v2.release.checks import configuration_report
from test_launch_config import production


CURRENT_VERSION = '2026-10-07'
TYPE_OR_PLACEHOLDER_NAMES = ('', '   ', '个人', '企业', '公司', '个体', '未定', '待配置',
                             'YOUR_OPERATOR', 'your_operator', '张三\n', 'Test\x7f operator',
                             '\ufeff个人\ufeff')
INVALID_EMAILS = ('', '未定', 'mail', 'mail@example', '@example.com',
                  'mail@example.com\n', 'mail@example.com\r', 'mail@example.com\t',
                  'mail@example.com\x00', 'mail@exa\x7fmple.com', 'mail@exa\x85mple.com',
                  '\u3000mail@example.com\u3000', '\u00a0mail@example.com',
                  '\ufeffmail@example.com', 'mail@exam\ufeffple.com', 'mail@example.com\ufeff')


def disclosure_settings(**overrides):
    values = dict(_env_file=None, database_url='sqlite://', jwt_secret='synthetic-policy-key',
                  env='test', privacy_operator='测试运营主体', privacy_contact_email='privacy@example.invalid')
    values.update(overrides)
    return V2Settings(**values)


def section_body(settings, title):
    return next(section['body'] for section in policy(settings)['sections'] if section['title'] == title)


@pytest.mark.parametrize('operator', TYPE_OR_PLACEHOLDER_NAMES)
def test_public_policy_requires_a_name_beyond_operator_type_or_placeholder(operator):
    assert policy(disclosure_settings(privacy_operator=operator))['ready'] is False


@pytest.mark.parametrize('operator', TYPE_OR_PLACEHOLDER_NAMES)
def test_production_rejects_operator_type_or_placeholder(operator):
    with pytest.raises(ValidationError, match='V2_PRIVACY_OPERATOR'):
        production(privacy_operator=operator)


@pytest.mark.parametrize('email', INVALID_EMAILS)
def test_public_policy_rejects_malformed_or_control_bearing_contact(email):
    assert policy(disclosure_settings(privacy_contact_email=email))['ready'] is False


@pytest.mark.parametrize('email', INVALID_EMAILS)
def test_production_rejects_malformed_or_control_bearing_contact(email):
    with pytest.raises(ValidationError, match='V2_PRIVACY_CONTACT_EMAIL'):
        production(privacy_contact_email=email)


@pytest.mark.parametrize('operator', ('测试运营主体', '上海示例服饰有限公司', '张三', '王', 'Li'))
def test_identity_check_retains_names_without_claiming_real_world_verification(operator):
    settings = production(privacy_operator=operator, privacy_contact_email='operator@example.com')
    assert policy(settings)['ready'] is True
    assert configuration_report(settings)['status'] == 'ready'


@pytest.mark.parametrize('field,value,failed_check', [
    ('privacy_operator', '个人', 'privacy_operator'),
    ('privacy_operator', 'your_operator', 'privacy_operator'),
    ('privacy_operator', '\ufeff个人\ufeff', 'privacy_operator'),
    ('privacy_contact_email', 'broken', 'privacy_contact'),
    ('privacy_contact_email', 'mail@example.com\n', 'privacy_contact'),
    ('privacy_contact_email', 'mail@exa\x7fmple.com', 'privacy_contact'),
    ('privacy_contact_email', '\u3000mail@example.com\u3000', 'privacy_contact'),
    ('privacy_contact_email', '\ufeffmail@example.com', 'privacy_contact'),
])
def test_preflight_and_public_policy_agree_on_incomplete_identity(field, value, failed_check):
    settings = production()
    setattr(settings, field, value)
    report = configuration_report(settings)
    assert report['status'] == 'blocked'
    checks = {item['name']: item['passed'] for item in report['checks']}
    assert checks[failed_check] is False
    assert checks['production_configuration'] is False
    assert policy(settings)['ready'] is False


def test_children_disclosure_explains_optional_skin_tone_and_separate_guardian_confirmation():
    body = section_body(disclosure_settings(), '收集的信息与用途')
    assert all(term in body for term in ('肤色', '选填', '身高', '体重', '年龄', '生日',
                                         '分别', '监护人', '不满十四周岁', '敏感个人信息'))
    assert '现有穿搭规则不依据肤色' in body


def test_location_disclosure_covers_foreground_request_and_saved_shared_coordinates():
    body = section_body(disclosure_settings(), '位置与天气')
    assert all(term in body for term in ('未手动选择城市', '前台定位', '经纬度', '拒绝定位',
                                         '手动选择城市', '天气快照', '方案历史', '家庭授权成员'))
    assert '不持续后台追踪位置' in body
    sharing = section_body(disclosure_settings(), '家庭共享')
    assert all(term in sharing for term in ('管理员', '编辑者', '查看者', '位置', '历史方案'))


def test_photo_disclosure_matches_reencoding_and_private_authorization():
    body = section_body(disclosure_settings(), '衣物照片与第三方服务')
    assert all(term in body for term in ('重新编码', '图片元数据', '私有存储', '登录', '家庭权限',
                                         '孩子照片', '人脸', '手动填写'))


@pytest.mark.parametrize('recognition,outfits,expected,absent', [
    ('ark', 'disabled', '火山引擎 Ark', '阿里云百炼'),
    ('qwen', 'disabled', '阿里云百炼', '火山引擎 Ark'),
    ('disabled', 'ark', '火山引擎 Ark', '阿里云百炼'),
    ('disabled', 'qwen', '阿里云百炼', '火山引擎 Ark'),
])
def test_disclosed_model_provider_follows_actual_configuration(recognition, outfits, expected, absent):
    body = section_body(disclosure_settings(recognition_provider=recognition, outfit_provider=outfits),
                        '衣物照片与第三方服务')
    assert expected in body and absent not in body
    if outfits == 'disabled':
        assert '当前未启用第三方搭配' in body and '服务端规则' in body
    if recognition == 'disabled':
        assert '当前未启用第三方识别' in body
    if outfits != 'disabled':
        assert '不向搭配服务发送孩子昵称、生日、微信标识、位置或照片' in body


def test_disabled_model_disclosure_and_local_recovery_cleanup_are_explicit():
    settings = disclosure_settings(recognition_provider='disabled', outfit_provider='disabled')
    photo = section_body(settings, '衣物照片与第三方服务')
    assert '火山引擎 Ark' not in photo and '阿里云百炼' not in photo
    storage = section_body(settings, '存储与联系')
    assert all(term in storage for term in ('本机', '草稿', '弱网恢复', '已选城市', '图片',
                                            '退出登录', '撤回同意', '清理', '缓存'))


def test_withdrawal_disclosure_preserves_deletion_obligations_and_operator_rights_channel():
    settings = disclosure_settings()
    body = section_body(settings, '同意、撤回和删除申请')
    assert all(term in body for term in ('撤回', '停止访问', '不会即时清空云端', '人工核验',
                                         '不免除', '依法', '删除义务', '再次提交申请', '唯一条件',
                                         '提交或归档不代表已删除'))
    storage = section_body(settings, '存储与联系')
    assert all(term in storage for term in ('查阅', '复制', '更正', '删除', '邮箱', '解释', '投诉', '限制处理'))
    assert '加密存储' not in storage and '永久保留' not in storage


def test_policy_default_version_and_nonsecret_template_contact_are_current():
    assert disclosure_settings().privacy_policy_version == CURRENT_VERSION
    assert policy(disclosure_settings())['version'] == CURRENT_VERSION
    template = (Path(__file__).resolve().parents[3] / 'deploy' / '.env.production.example').read_text()
    assert f'V2_PRIVACY_POLICY_VERSION={CURRENT_VERSION}\n' in template
    assert 'V2_PRIVACY_CONTACT_EMAIL=121120527@qq.com\n' in template
    assert 'V2_PRIVACY_OPERATOR=\n' in template


def test_previous_default_consent_restricts_family_access_until_renewed(client, login, auth):
    from app.v2.privacy.models import PrivacyConsent

    settings = client.app.state.settings
    settings.privacy_operator = '测试运营主体'
    settings.privacy_contact_email = 'privacy@example.invalid'
    settings.privacy_enforce = True
    user = login('previous-policy-parent')
    headers = auth(user)
    with client.app.state.session_factory() as db:
        db.add(PrivacyConsent(user_id=int(user['user']['id']), version='2026-10-06',
                              accepted=True, guardian_accepted=True, accepted_at=client.app.state.clock()))
        db.commit()

    status = client.get('/v2/privacy/status', headers=headers).json()
    assert status['version'] == CURRENT_VERSION
    assert status['accepted'] is False and status['guardian_accepted'] is False
    assert status['consent_required'] is True
    assert client.get('/v2/families', headers=headers).status_code == 403
    stale = client.post('/v2/privacy/consents', headers=headers,
                        json={'version': '2026-10-06', 'accepted': True, 'guardian': True})
    assert stale.status_code == 409 and stale.json()['error']['code'] == 'PRIVACY_VERSION_CHANGED'
    renewed = client.post('/v2/privacy/consents', headers=headers,
                          json={'version': CURRENT_VERSION, 'accepted': True, 'guardian': True})
    assert renewed.status_code == 200 and renewed.json()['guardian_accepted'] is True
    assert client.get('/v2/families', headers=headers).status_code == 200


@pytest.mark.parametrize('email', [
    'privacy@example..com', 'privacy..dept@example.com', 'privacy@example.com,',
    '.privacy@example.com', 'privacy.@example.com', 'privacy@-example.com',
    'privacy@example-.com', 'privacy@localhost.test', 'privacy@example.invalid',
    'privacy@192.0.2.1', 'privacy@example.c', 'privacy@' + 'a' * 64 + '.com',
    'a' * 65 + '@example.com', 'privacy@example.com/path',
])
def test_release_rejects_contacts_disallowed_by_public_api_check(email):
    settings = production()
    settings.privacy_contact_email = email
    assert not policy(settings)['ready']
    report = configuration_report(settings)
    assert report['status'] == 'blocked'
    assert not next(item for item in report['checks'] if item['name'] == 'privacy_contact')['passed']
    with pytest.raises(ValidationError, match='V2_PRIVACY_CONTACT_EMAIL'):
        production(privacy_contact_email=email)


def test_release_accepts_dotted_and_tagged_mailbox_with_ascii_spaces():
    settings = production(privacy_contact_email=' Privacy.Team+children@Mail.Example.com ')
    assert policy(settings)['contact_email'] == 'Privacy.Team+children@Mail.Example.com'
    assert configuration_report(settings)['status'] == 'ready'
