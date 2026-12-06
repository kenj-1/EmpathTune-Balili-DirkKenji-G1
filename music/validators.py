import ipaddress
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator

_http_url_validator = URLValidator(schemes=["http", "https"])

_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",
        "metadata",
    }
)
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal")


def _parse_ip_candidate(hostname: str):
    """Parse standard, IPv6, or decimal/hex-obfuscated IP literals if applicable."""
    cleaned = hostname.strip("[]")
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        pass

    # Detect single-integer IPv4 obfuscation (e.g., 2130706433 -> 127.0.0.1 or 0x7f000001)
    if cleaned.isdigit() or cleaned.lower().startswith("0x"):
        try:
            int_val = int(cleaned, 0)
            if 0 <= int_val <= 0xFFFFFFFF:
                return ipaddress.IPv4Address(int_val)
        except ValueError:
            pass

    return None


def validate_public_http_url(raw_url: str, *, field_label: str = "URL") -> str:
    """
    Validate that `raw_url` is a public http:// or https:// URL.

    Blocks XSS schemes (`javascript:`, `data:`, `vbscript:`), local/file schemes
    (`file:`, `ftp:`), and SSRF private/loopback/link-local/metadata hosts
    (`localhost`, `127.0.0.1`, `169.254.169.254`, `10.*`, `172.16-31.*`, `192.168.*`, `::1`).
    """
    if not isinstance(raw_url, str):
        raise ValidationError(f"Enter a valid public http:// or https:// {field_label}.")

    url = raw_url.replace("\x00", "").strip()
    if not url:
        return ""

    _http_url_validator(url)

    parsed = urlsplit(url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValidationError(f"Enter a valid public http:// or https:// {field_label}.")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ValidationError(f"Enter a valid public http:// or https:// {field_label}.")

    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(_BLOCKED_HOST_SUFFIXES):
        raise ValidationError(
            f"Private, loopback, or local network hosts are not allowed for {field_label}."
        )

    ip_obj = _parse_ip_candidate(hostname)
    if ip_obj is not None and (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    ):
        raise ValidationError(
            f"Private, loopback, or link-local IP addresses are not allowed for {field_label}."
        )

    return url


def is_safe_public_http_url(raw_url: str) -> bool:
    """Return True if `raw_url` is non-empty and passes strict public http/https SSRF validation."""
    if not isinstance(raw_url, str) or not raw_url.strip():
        return False
    try:
        return bool(validate_public_http_url(raw_url))
    except ValidationError:
        return False
