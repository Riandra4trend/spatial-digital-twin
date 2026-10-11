"""Validation of camera stream URLs (server-side request forgery guard) and LAN address discovery.

Camera URLs are opened by FFmpeg inside the API process, so a URL is a request the server makes on the user's
behalf. Only network schemes are accepted (rtsp, rtsps, http, https); FFmpeg pseudo-protocols such as ``file:``,
``concat:``, ``pipe:``, ``data:`` or ``subfile:`` are refused, as are link-local and cloud-metadata addresses,
multicast, unspecified and reserved addresses. Loopback is allowed in development only (``SDT_ALLOW_LOOPBACK_CAMERAS``)
and private LAN ranges are allowed unless ``SDT_ALLOW_PRIVATE_CAMERAS=false``: CCTV lives on LANs.

The host is resolved and every address checked. Re-validate right before opening a stream (DNS can change).
"""
from __future__ import annotations

import concurrent.futures
import ipaddress
import logging
import re
import socket
from urllib.parse import SplitResult, parse_qsl, quote, urlencode, urlsplit, urlunsplit

from ..config import get_settings

SCHEMES = {"rtsp": 554, "rtsps": 322, "http": 80, "https": 443}
FORBIDDEN_PREFIXES = ("file:", "concat:", "pipe:", "data:", "subfile:", "async:", "cache:", "crypto:", "fd:",
                      "ffrtmpcrypt:", "gopher:", "hls+", "tee:", "unix:", "zmq:")
_BAD_CHARS = re.compile(r"[\s|\\<>\"'`{}^\x00-\x1f\x7f]")
# well-known instance-metadata endpoints outside 169.254/16 (AWS IPv6, Alibaba, Oracle, Azure wire server)
_METADATA = {ipaddress.ip_address(a) for a in ("fd00:ec2::254", "100.100.100.200", "192.0.0.192", "168.63.129.16")}
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_SECRET_PARAMS = {"pwd", "pass", "passwd", "password", "token", "key", "apikey", "api_key", "auth", "secret",
                  "access_token", "sig", "signature"}
RESOLVE_TIMEOUT_S = 3.0


class CameraUrlError(ValueError):
    """The URL must not be opened; the message is safe to show to the user."""


def _settings_flags() -> tuple[bool, bool]:
    s = get_settings()
    loopback = s.allow_loopback_cameras if s.allow_loopback_cameras is not None else s.env != "prod"
    return bool(loopback), bool(s.allow_private_cameras)


def _embedded_v4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """IPv4 address hidden in an IPv6 one (v4-mapped, 6to4, Teredo, NAT64), if any."""
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip.teredo is not None:
        return ip.teredo[1]
    if ip in _NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def check_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_loopback: bool,
                  allow_private: bool) -> None:
    """Raise ``CameraUrlError`` when a camera may not be reached at ``ip``."""
    if isinstance(ip, ipaddress.IPv6Address):
        inner = _embedded_v4(ip)
        if inner is not None:
            check_address(inner, allow_loopback=allow_loopback, allow_private=allow_private)
            return
    if ip in _METADATA or ip.is_link_local:
        raise CameraUrlError(f"{ip} is a link-local or cloud-metadata address, which cameras cannot use")
    if ip.is_multicast:
        raise CameraUrlError(f"{ip} is a multicast address; use the camera's own unicast address")
    if ip.is_unspecified or (isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("0.0.0.0/8")):
        raise CameraUrlError(f"{ip} is not a usable camera address")
    if ip.is_loopback:
        if not allow_loopback:
            raise CameraUrlError("this server does not allow cameras on its own loopback address (localhost)")
        return
    if ip.is_reserved:
        raise CameraUrlError(f"{ip} is a reserved address")
    if ip.is_private or ip in _CGNAT:
        if not allow_private:
            raise CameraUrlError("this server only allows cameras on public addresses")
        return
    if not ip.is_global:
        raise CameraUrlError(f"{ip} is not a routable camera address")


def resolve_host(host: str, port: int, timeout_s: float = RESOLVE_TIMEOUT_S) -> list[str]:
    """IP addresses of ``host`` (a DNS lookup with a deadline; ``getaddrinfo`` itself has none)."""
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="sdt-dns")
    try:
        fut = pool.submit(socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM)
        infos = fut.result(timeout=timeout_s)
    except concurrent.futures.TimeoutError:
        raise CameraUrlError(f"looking up {host} took too long") from None
    except (socket.gaierror, UnicodeError, OSError):
        raise CameraUrlError(f"the camera host {host} could not be found") from None
    finally:
        pool.shutdown(wait=False)
    return sorted({info[4][0].split("%")[0] for info in infos})


def validate_camera_url(url: str, *, allow_loopback: bool | None = None, allow_private: bool | None = None,
                        resolve: bool = True) -> str:
    """Return the cleaned URL or raise ``CameraUrlError``. Settings decide loopback/private unless given."""
    if not isinstance(url, str):
        raise CameraUrlError("the stream URL must be text")
    url = url.strip()
    if not url:
        raise CameraUrlError("enter the camera's stream URL")
    if len(url) > 1000:
        raise CameraUrlError("the stream URL is too long")
    if _BAD_CHARS.search(url):
        raise CameraUrlError("the stream URL contains spaces or characters that are not allowed")
    low = url.lower()
    if low.startswith(FORBIDDEN_PREFIXES):
        raise CameraUrlError("only rtsp://, rtsps://, http:// and https:// camera URLs are allowed")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise CameraUrlError("the stream URL is not valid (check the host and port)") from None
    scheme = parts.scheme.lower()
    if scheme not in SCHEMES:
        raise CameraUrlError("only rtsp://, rtsps://, http:// and https:// camera URLs are allowed")
    host = parts.hostname
    if not host:
        raise CameraUrlError("the stream URL needs a camera host, e.g. rtsp://192.168.1.10:554/stream1")
    if port == 0:
        raise CameraUrlError("the stream URL has an invalid port")
    lb, pv = _settings_flags()
    allow_loopback = lb if allow_loopback is None else allow_loopback
    allow_private = pv if allow_private is None else allow_private
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        addresses = [literal]
    elif resolve:
        addresses = [ipaddress.ip_address(a) for a in resolve_host(host, port or SCHEMES[scheme])]
        if not addresses:
            raise CameraUrlError(f"the camera host {host} could not be found")
    else:
        addresses = []
    for ip in addresses:
        check_address(ip, allow_loopback=allow_loopback, allow_private=allow_private)
    return scheme + url[len(parts.scheme):]  # FFmpeg matches protocol names case-sensitively


def mask_url(url: str | None) -> str | None:
    """The URL with its password (and secret-looking query parameters) replaced by ``***``."""
    if not url:
        return None
    try:
        p = urlsplit(url)
        host = p.hostname or ""
        port = p.port
    except ValueError:
        return "***"
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc += f":{port}"
    if p.username is not None:
        user = quote(p.username, safe="")
        netloc = f"{user}:***@{netloc}" if p.password is not None else f"{user}@{netloc}"
    query = p.query
    if query:
        pairs = parse_qsl(query, keep_blank_values=True)
        query = urlencode([(k, "***" if k.lower() in _SECRET_PARAMS else v) for k, v in pairs], safe="*:/")
    return urlunsplit(SplitResult(p.scheme, netloc, p.path, query, ""))


# ------------------------------------------------------------------------------------------- LAN discovery
def lan_ipv4_addresses() -> list[str]:
    """Non-loopback IPv4 addresses of this machine (no external calls): the default-route interface first, then
    other private addresses, then public ones."""
    routed: list[str] = []
    # the address of the interface that routes outwards (UDP connect sends no packet)
    for probe in ("8.8.8.8", "192.168.255.255", "10.255.255.255"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((probe, 1))
                routed.append(sock.getsockname()[0])
        except OSError:
            continue
    others: list[str] = []
    try:
        others = [info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    out: list[ipaddress.IPv4Address] = []
    for a in routed + others:
        try:
            ip = ipaddress.IPv4Address(a)
        except ValueError:
            continue
        if ip in out or ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            continue
        out.append(ip)
    first = [ip for ip in out if str(ip) in routed]
    rest = sorted((ip for ip in out if str(ip) not in routed), key=lambda ip: (not ip.is_private, ip.packed))
    return [str(ip) for ip in first + rest]


# ------------------------------------------------------------------------------------------- log hygiene
_QUERY_SECRETS = re.compile(r"([?&](?:token|pair|sig|share)=)[^&\s\"']+")


def _redact(m: re.Match) -> str:
    return m.group(1) + "***"


class RedactQuerySecrets(logging.Filter):
    """Replaces ``token=``, ``pair=``, ``sig=`` and ``share=`` query values in log lines with ``***``: WebSocket
    tokens, pairing tokens and signed preview URLs travel in query strings, which uvicorn logs verbatim."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and record.args:
            record.args = tuple(_QUERY_SECRETS.sub(_redact, a) if isinstance(a, str) else a for a in record.args)
        elif isinstance(record.msg, str) and not record.args:
            record.msg = _QUERY_SECRETS.sub(_redact, record.msg)
        return True


def install_log_redaction(names: tuple[str, ...] = ("uvicorn.access", "uvicorn.error")) -> None:
    for name in names:
        logger = logging.getLogger(name)
        if not any(isinstance(f, RedactQuerySecrets) for f in logger.filters):
            logger.addFilter(RedactQuerySecrets())
