"""Check disclosure-field completeness, without verifying a real-world identity."""
import re

from app.v2.core.hostnames import valid_hostname


OPERATOR_PLACEHOLDERS = {'个人', '企业', '公司', '个体', '未定', '待配置', 'your_operator'}


def _contains_control(value):
    # Reject BOM/zero-width no-break space too: JS trims it but Python does not.
    return any(ord(char) < 32 or 127 <= ord(char) <= 159 or char == '\ufeff' for char in value)


def privacy_operator_complete(value):
    if not isinstance(value, str) or _contains_control(value):
        return False
    name = value.strip()
    return bool(name and name.casefold() not in OPERATOR_PLACEHOLDERS)


def privacy_contact_valid(value, *, allow_test_domains=False):
    if not isinstance(value, str) or _contains_control(value):
        return False
    # Keep the same unquoted ASCII mailbox contract as check-public-api.cjs.
    local, _, host = value.strip(' ').partition('@')
    if (not re.fullmatch(r"[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}", local)
            or local.startswith('.') or local.endswith('.') or '..' in local or not host.isascii()):
        return False
    host = host.lower()
    synthetic = allow_test_domains and host.endswith(('.invalid', '.test'))
    return valid_hostname(host, public=not synthetic)
