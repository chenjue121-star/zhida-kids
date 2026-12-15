"""Shared DNS label and public-domain checks for URLs and contact mailboxes."""
import ipaddress
import re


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
