"""Check disclosure-field completeness, without verifying a real-world identity."""
import re


OPERATOR_PLACEHOLDERS = {'个人', '企业', '公司', '个体', '未定', '待配置', 'your_operator'}


def _contains_control(value):
    # Reject BOM/zero-width no-break space too: JS trims it but Python does not.
    return any(ord(char) < 32 or 127 <= ord(char) <= 159 or char == '\ufeff' for char in value)


def privacy_operator_complete(value):
    if not isinstance(value, str) or _contains_control(value):
        return False
    name = value.strip()
    return bool(name and name.casefold() not in OPERATOR_PLACEHOLDERS)


def privacy_contact_valid(value):
    if not isinstance(value, str) or _contains_control(value):
        return False
    # Match the ASCII-space normalization used by settings and public policy.
    return bool(re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', value.strip(' ')))
