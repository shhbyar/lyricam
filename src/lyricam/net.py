"""Outgoing HTTP, in one place so the proxy setting applies to every lyrics request.

Supported proxies: socks5, socks5h, socks4, socks4a (via PySocks) and http/https (stdlib).
As in curl, `socks5h://` / `socks4a://` let the proxy resolve host names (what you want when
DNS is filtered), while `socks5://` / `socks4://` resolve them on this machine first.
A bare `host:port` is treated as `socks5h://host:port`.
"""

from __future__ import annotations

import ipaddress
import os
import urllib.request
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlparse

from .util import log

_SOCKS = {"socks5": ("SOCKS5", False), "socks5h": ("SOCKS5", True),
          "socks4": ("SOCKS4", False), "socks4a": ("SOCKS4", True)}
_HTTP = ("http", "https")
_DIRECT_WORDS = {"", "none", "direct", "off"}
_ENV_VARS = ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")


@dataclass(frozen=True)
class Proxy:
    scheme: str
    host: str
    port: int
    username: str | None = None
    password: str | None = None

    @property
    def is_socks(self) -> bool:
        return self.scheme in _SOCKS

    def __str__(self) -> str:  # never shows the password
        auth = f"{self.username}:***@" if self.username else ""
        return f"{self.scheme}://{auth}{self.host}:{self.port}"

    def http_url(self) -> str:
        auth = ""
        if self.username:
            auth = quote(self.username, safe="") + (":" + quote(self.password or "", safe="")) + "@"
        return f"{self.scheme}://{auth}{self.host}:{self.port}"


def parse_proxy(spec: str) -> Proxy | None:
    """None means 'connect directly'. Raises ValueError if the text can't be used."""
    spec = spec.strip()
    if spec.lower() in _DIRECT_WORDS:
        return None
    if "://" not in spec:
        spec = "socks5h://" + spec
    parsed = urlparse(spec)
    scheme = parsed.scheme.lower()
    if scheme not in _SOCKS and scheme not in _HTTP:
        raise ValueError(f"unsupported proxy scheme {scheme!r}; use socks5h, socks5, socks4a, socks4, http or https")
    if not parsed.hostname:
        raise ValueError("the proxy address has no host name")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("the proxy port isn't a valid number") from None
    return Proxy(
        scheme=scheme,
        host=parsed.hostname,
        port=port or (1080 if scheme in _SOCKS else 8080),
        username=unquote(parsed.username) if parsed.username else None,
        password=unquote(parsed.password) if parsed.password else None,
    )


def _direct_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _opener_for(proxy: Proxy) -> urllib.request.OpenerDirector:
    if proxy.is_socks:
        import socks
        from sockshandler import SocksiPyHandler

        kind, remote_dns = _SOCKS[proxy.scheme]
        ptype = socks.SOCKS5 if kind == "SOCKS5" else socks.SOCKS4
        handler = SocksiPyHandler(ptype, proxy.host, proxy.port, rdns=remote_dns,
                                  username=proxy.username, password=proxy.password)
        return urllib.request.build_opener(urllib.request.ProxyHandler({}), handler)
    url = proxy.http_url()
    return urllib.request.build_opener(urllib.request.ProxyHandler({"http": url, "https": url}))


def _env_socks_proxy() -> str | None:
    """urllib already understands http(s)_proxy variables but not a SOCKS URL in them."""
    for name in _ENV_VARS:
        value = os.environ.get(name, "").strip()
        if value.lower().startswith(("socks5", "socks4")):
            return value
    return None


_default = urllib.request.build_opener()
_opener = _default
_description = "system/environment defaults"


def configure(spec: str | None) -> str | None:
    """Choose the proxy for all lyrics requests.

    spec: a proxy URL, "none" for a direct connection, or None to follow the environment
    (ALL_PROXY / HTTPS_PROXY, including SOCKS) and the system settings. Returns a warning
    message if the setting can't be used (the app then connects normally).
    """
    global _opener, _description
    source = "settings"
    if spec is None:
        spec = _env_socks_proxy()
        source = "environment"
    try:
        if spec is None:
            _opener, _description = _default, "system/environment defaults"
            return None
        proxy = parse_proxy(spec)
        if proxy is None:
            _opener, _description = _direct_opener(), "direct (proxy disabled)"
            return None
        _opener = _opener_for(proxy)
        _description = f"{proxy} (from {source})"
        log(f"network: using {_description}")
        return None
    except ImportError:
        _opener, _description = _default, "system/environment defaults"
        return "SOCKS proxies need PySocks: pip install PySocks"
    except ValueError as exc:
        _opener, _description = _default, "system/environment defaults"
        return f"proxy ignored: {exc}"


def describe() -> str:
    return _description


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def urlopen(req: urllib.request.Request, timeout: float = 10):
    """Like urllib.request.urlopen, through the configured proxy (a local mirror is never proxied)."""
    host = urlparse(req.full_url).hostname or ""
    opener = _direct_opener() if _is_loopback(host) else _opener
    return opener.open(req, timeout=timeout)
