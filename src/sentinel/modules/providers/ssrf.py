"""SSRF, DNS validation, IP-pinning, and header security controls for custom providers.

Security model:
1. HTTPS is REQUIRED by default for all custom providers.
2. Plaintext HTTP is rejected unless BOTH the operator sets
   ``SENTINEL_ALLOW_LOCAL_HTTP_PROVIDERS=true`` AND the provider explicitly sets
   ``allow_insecure_http=true`` AND the target hostname is in the explicit
   ``SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS`` allowlist.
3. Cloud metadata / link-local (169.254.0.0/16, fe80::/10), unspecified (0.0.0.0/8, ::),
   multicast, and reserved ranges are ALWAYS blocked unconditionally.
4. Loopback (127.0.0.0/8, ::1) and private RFC1918/ULA/CGNAT ranges are BLOCKED by default
   and require BOTH ``allow_private_network=true`` on the provider AND explicit inclusion
   in ``SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS`` or ``SENTINEL_TRUSTED_PRIVATE_CIDRS``.
5. DNS rebinding mitigation: resolves DNS, validates EVERY returned IP address, and returns
   a pinned IP connection target with preserved ``Host`` header and TLS SNI hostname so the
   HTTP client connects only to the verified IP rather than performing a second DNS lookup.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from sentinel.core.exceptions import PolicyDeniedError, ValidationError

IPAddr = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNet = ipaddress.IPv4Network | ipaddress.IPv6Network

_HEADER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9\-]{1,64}$")
_CONTROL_CHARS_PATTERN = re.compile(r"[\r\n\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_FORBIDDEN_CUSTOM_HEADERS: frozenset[str] = frozenset(
    {
        "host",
        "authorization",
        "proxy-authorization",
        "content-length",
        "transfer-encoding",
        "connection",
        "keep-alive",
        "upgrade",
        "te",
        "trailer",
        "cookie",
        "set-cookie",
        "forwarded",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
        "x-real-ip",
    }
)

_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_MAX_CUSTOM_HEADERS = 16
_MAX_HEADER_VALUE_LEN = 512


@dataclass(frozen=True, slots=True)
class CustomEndpointPolicy:
    """Operator-configured network trust policy for custom OpenAI-compatible providers."""

    allow_local_http_providers: bool = False
    trusted_local_hosts: frozenset[str] = frozenset()
    trusted_private_cidrs: tuple[IPNet, ...] = ()

    @classmethod
    def from_raw(
        cls,
        *,
        allow_local_http_providers: bool = False,
        trusted_local_hosts: list[str] | None = None,
        trusted_private_cidrs: list[str] | None = None,
    ) -> CustomEndpointPolicy:
        hosts = frozenset(h.strip().lower() for h in (trusted_local_hosts or []) if h.strip())
        cidrs: list[IPNet] = []
        for raw_cidr in trusted_private_cidrs or []:
            text = raw_cidr.strip()
            if not text:
                continue
            try:
                cidrs.append(ipaddress.ip_network(text, strict=False))
            except ValueError as exc:
                raise ValidationError(
                    f"Invalid trusted private CIDR '{raw_cidr}'",
                    code="invalid_cidr",
                ) from exc
        return cls(
            allow_local_http_providers=allow_local_http_providers,
            trusted_local_hosts=hosts,
            trusted_private_cidrs=tuple(cidrs),
        )


@dataclass(frozen=True, slots=True)
class ValidatedEndpoint:
    """DNS-resolved, SSRF-verified endpoint pinned to a validated IP address."""

    original_base_url: str
    scheme: str
    original_host: str
    port: int
    base_path: str
    pinned_ip: str
    host_header: str

    def build_pinned_url(self, suffix_path: str) -> str:
        """Build IP-pinned URL avoiding a second DNS lookup (mitigates DNS rebinding)."""
        clean_base = self.base_path.rstrip("/")
        clean_suffix = "/" + suffix_path.lstrip("/")
        ip_literal = f"[{self.pinned_ip}]" if ":" in self.pinned_ip else self.pinned_ip
        default_port = 443 if self.scheme == "https" else 80
        port_part = "" if self.port == default_port else f":{self.port}"
        return f"{self.scheme}://{ip_literal}{port_part}{clean_base}{clean_suffix}"


def validate_custom_headers(headers: dict[str, str] | None) -> dict[str, str]:
    """Strictly validate custom HTTP headers against CRLF injection and restricted headers."""
    if not headers:
        return {}
    if len(headers) > _MAX_CUSTOM_HEADERS:
        raise ValidationError(
            f"Custom provider headers exceed maximum count of {_MAX_CUSTOM_HEADERS}",
            code="invalid_custom_headers",
        )
    cleaned: dict[str, str] = {}
    for raw_key, raw_val in headers.items():
        if not isinstance(raw_key, str) or not isinstance(raw_val, str):
            raise ValidationError(
                "Custom header names and values must be strings",
                code="invalid_custom_headers",
            )
        key = raw_key.strip()
        if not _HEADER_NAME_PATTERN.match(key):
            raise ValidationError(
                f"Invalid custom HTTP header name '{key}'",
                code="invalid_custom_headers",
            )
        if key.lower() in _FORBIDDEN_CUSTOM_HEADERS:
            raise PolicyDeniedError(
                f"Custom header '{key}' is restricted and cannot be overridden",
                code="forbidden_custom_header",
            )
        if _CONTROL_CHARS_PATTERN.search(raw_val):
            raise ValidationError(
                f"Custom header '{key}' contains forbidden control or newline characters",
                code="invalid_custom_headers",
            )
        if len(raw_val) > _MAX_HEADER_VALUE_LEN:
            raise ValidationError(
                f"Custom header '{key}' exceeds maximum length of {_MAX_HEADER_VALUE_LEN}",
                code="invalid_custom_headers",
            )
        cleaned[key] = raw_val.strip()
    return cleaned


def _is_always_blocked_ip(ip: IPAddr) -> bool:
    """Unconditionally reject cloud metadata, link-local, unspecified, multicast, and reserved."""
    if ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_always_blocked_ip(ip.ipv4_mapped)
    return False


def _is_private_or_loopback_ip(ip: IPAddr) -> bool:
    if ip.is_loopback or ip.is_private:
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_private_or_loopback_ip(ip.ipv4_mapped)
    return False


def _ip_in_trusted_cidrs(ip: IPAddr, cidrs: tuple[IPNet, ...]) -> bool:
    return any(ip.version == net.version and ip in net for net in cidrs)


def resolve_and_validate_custom_endpoint(
    base_url: str,
    *,
    policy: CustomEndpointPolicy,
    allow_insecure_http: bool = False,
    allow_private_network: bool = False,
    resolver_fn: Callable[..., list[Any]] | None = None,
) -> ValidatedEndpoint:
    """Validate custom provider base_url, resolve DNS, check every IP, and return pinned target."""
    raw = base_url.strip()
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ("https", "http"):
        raise PolicyDeniedError(
            f"Custom provider URL scheme '{scheme or 'missing'}' is not allowed",
            code="ssrf_invalid_scheme",
        )
    if parsed.username or parsed.password:
        raise PolicyDeniedError(
            "Custom provider URL must not contain embedded userinfo credentials",
            code="ssrf_embedded_userinfo",
        )
    if parsed.query or parsed.fragment:
        raise ValidationError(
            "Custom provider base_url must not contain query parameters or fragments",
            code="invalid_base_url",
        )
    if ".." in parsed.path:
        raise PolicyDeniedError(
            "Custom provider base_url path traversal blocked",
            code="ssrf_path_traversal",
        )

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise ValidationError("Custom provider base_url must include a valid host")

    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise ValidationError("Custom provider base_url contains an invalid port") from exc

    if not (1 <= port <= 65535):
        raise ValidationError("Custom provider port must be between 1 and 65535")

    is_trusted_host = hostname in policy.trusted_local_hosts

    if scheme == "http":
        if not policy.allow_local_http_providers:
            raise PolicyDeniedError(
                "Plaintext HTTP custom providers are disabled. Enable "
                "SENTINEL_ALLOW_LOCAL_HTTP_PROVIDERS=true and allowlist the trusted local host.",
                code="ssrf_http_disabled",
            )
        if not allow_insecure_http:
            raise PolicyDeniedError(
                "Custom provider requires explicit allow_insecure_http=true for HTTP endpoints",
                code="ssrf_http_opt_in_required",
            )
        if not is_trusted_host:
            raise PolicyDeniedError(
                f"HTTP host '{hostname}' is not in SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS",
                code="ssrf_host_not_allowlisted",
            )

    # Resolve IP literal directly or via DNS and validate EVERY returned IP address
    resolved_ips: list[IPAddr] = []
    try:
        literal_ip = ipaddress.ip_address(hostname)
        resolved_ips.append(literal_ip)
    except ValueError:
        dns_lookup = resolver_fn or socket.getaddrinfo
        try:
            addr_infos = dns_lookup(hostname, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise PolicyDeniedError(
                f"DNS resolution failed for custom provider host '{hostname}'",
                code="ssrf_dns_resolution_failed",
            ) from exc
        for info in addr_infos:
            sockaddr = info[4]
            if sockaddr:
                raw_ip = sockaddr[0]
                if isinstance(raw_ip, str):
                    ip_text = raw_ip.split("%")[0]
                    try:
                        ip_obj = ipaddress.ip_address(ip_text)
                    except ValueError:
                        continue
                    if ip_obj not in resolved_ips:
                        resolved_ips.append(ip_obj)

    if not resolved_ips:
        raise PolicyDeniedError(
            f"No valid IP addresses resolved for custom provider host '{hostname}'",
            code="ssrf_dns_empty",
        )

    for ip_obj in resolved_ips:
        if _is_always_blocked_ip(ip_obj):
            raise PolicyDeniedError(
                f"Custom provider target resolved to blocked metadata/link-local/reserved IP "
                f"({ip_obj})",
                code="ssrf_blocked_ip",
            )
        if _is_private_or_loopback_ip(ip_obj):
            if not allow_private_network:
                raise PolicyDeniedError(
                    f"Custom provider target resolved to private/loopback IP ({ip_obj}) while "
                    "allow_private_network is disabled",
                    code="ssrf_private_network_blocked",
                )
            if not (is_trusted_host or _ip_in_trusted_cidrs(ip_obj, policy.trusted_private_cidrs)):
                raise PolicyDeniedError(
                    f"Private/loopback target '{hostname}' ({ip_obj}) is not in "
                    "SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS or SENTINEL_TRUSTED_PRIVATE_CIDRS",
                    code="ssrf_private_host_not_allowlisted",
                )

    pinned_ip = str(resolved_ips[0])
    default_port = 443 if scheme == "https" else 80
    host_display = f"[{hostname}]" if ":" in hostname else hostname
    host_header = host_display if port == default_port else f"{host_display}:{port}"

    return ValidatedEndpoint(
        original_base_url=raw.rstrip("/"),
        scheme=scheme,
        original_host=hostname,
        port=port,
        base_path=parsed.path.rstrip("/"),
        pinned_ip=pinned_ip,
        host_header=host_header,
    )
