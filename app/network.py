"""Automatic network route selection (system proxy / VPN client / direct), zero configuration.

Why this exists
    MultiTool runs as a background server that may have been started from any terminal,
    the browser extension's native host or an autostart entry. Its environment variables
    therefore say little about how this computer actually reaches the internet right now.
    A VPN client such as Clash Verge publishes a *system proxy* (KDE / GNOME / Windows
    settings) that the browser follows; when the VPN is switched off, the same setting
    may point to a dead port. This module finds the route that works *now*, the way the
    browser would, and re-checks it when the network changes.

Candidates, in priority order (the highest-priority working one wins, not the fastest):

1. Desktop system proxy — KDE ``kioslaverc`` (manual / PAC / environment modes), GNOME
   ``gsettings org.gnome.system.proxy`` (manual / auto), Windows registry
   ``HKCU\\...\\Internet Settings``. PAC files are fetched and their ``PROXY h:p`` /
   ``HTTPS h:p`` / ``SOCKS5 h:p`` tokens are read with a regex (no JavaScript is run).
2. Process environment proxies (``HTTPS_PROXY`` / ``HTTP_PROXY`` / ``ALL_PROXY``, any case).
3. Direct connection.
4. Heuristics — well-known local VPN client ports on 127.0.0.1 and proxy ports on the
   default gateway, only when something listens there (quick TCP connect check).

Every candidate is probed concurrently with a real HTTPS request to a connectivity
endpoint (``generate_204``). The result is cached for :data:`ROUTE_TTL` seconds and
invalidated early when the *network signature* changes (routing table, local address,
interfaces, proxy configuration files, listening state of local proxy ports) or when a
downloader calls :func:`report_failure` after network errors.

Loopback, private-network and system ``NoProxy`` hosts always go direct
(:meth:`Route.proxy_for`).

All public functions are thread-safe and may block for a few seconds while probing, so
call them from worker threads (FastAPI endpoints use the threadpool).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
import ipaddress
import logging
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import threading
import time
from typing import Callable, Iterable
from urllib.parse import urlsplit

ROUTE_TTL = 60.0             # seconds a verified route is trusted without re-probing
OFFLINE_TTL = 8.0            # an "offline" verdict is re-checked much sooner
SIGNATURE_INTERVAL = 2.0     # how often the cheap network signature is recomputed
FAILURE_RECHECK = 3.0        # minimum spacing of re-detections triggered by report_failure
PROBE_TIMEOUT = 4.0          # per connectivity request
PROBE_BUDGET = 7.0           # per candidate (all endpoints together)
PROBE_ENDPOINTS = ('https://www.gstatic.com/generate_204', 'https://cp.cloudflare.com/generate_204',
                   'https://www.google.com/generate_204')
LOCAL_VPN_PORTS = ((7897, 'http'), (7890, 'http'), (10809, 'http'), (10808, 'socks5h'), (2080, 'http'),
                   (1080, 'socks5h'), (8080, 'http'))
GATEWAY_PORTS = ((1080, 'http'), (3128, 'http'), (8080, 'http'), (1080, 'socks5h'))
ENV_NAMES = ('HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy', 'ALL_PROXY', 'all_proxy')
NO_PROXY_NAMES = ('NO_PROXY', 'no_proxy')
KIOSLAVERC = Path.home() / '.config' / 'kioslaverc'
DCONF_USER = Path.home() / '.config' / 'dconf' / 'user'
OVERRIDE_ENV = 'MULTITOOL_PROXY'   # optional: "direct" or a proxy URL; disables detection

PRIORITY = {'system': 0, 'env': 1, 'direct': 2, 'heuristic': 3}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


# --------------------------------------------------------------------------- data model
@dataclass(frozen=True)
class Candidate:
    """One way to reach the internet: a proxy URL, or ``None`` for a direct connection."""

    proxy: str | None
    source: str                  # system | env | direct | heuristic
    origin: str = ''             # e.g. "KDE", "GNOME", "PAC", "Windows"
    bypass: tuple[str, ...] = ()  # NoProxy entries that came with this proxy

    @property
    def label(self) -> str:
        where = endpoint(self.proxy) if self.proxy else ''
        if self.proxy and self.proxy.startswith('socks'):
            where = 'SOCKS ' + where
        if self.source == 'system':
            return f"Sistem proxy'si ({where})"
        if self.source == 'env':
            return f"Ortam değişkeni proxy'si ({where})"
        if self.source == 'heuristic':
            host = (urlsplit(self.proxy or '').hostname or '')
            if _is_loopback_host(host):
                return f'VPN istemcisi ({where})'
            return f"Ağ geçidi proxy'si ({where})"
        return 'Doğrudan bağlantı'


@dataclass(frozen=True)
class Route:
    """The route in use. ``proxy`` is ``None`` for direct connections (and when offline)."""

    proxy: str | None             # when offline: the last working proxy (kept for retries)
    label: str
    mode: str                     # proxy | direct | offline
    source: str = 'direct'
    bypass: tuple[str, ...] = ()
    checked_at: str = field(default_factory=_now_iso)
    generation: int = 0
    tried: tuple[str, ...] = ()   # labels of candidates that were probed (for diagnostics)

    @property
    def online(self) -> bool:
        return self.mode != 'offline'

    def proxy_for(self, url: str) -> str | None:
        """Proxy to use for ``url``: ``None`` for loopback / private / NoProxy hosts."""
        if not self.proxy or bypasses_proxy(url, self.bypass):
            return None
        return self.proxy

    def public(self) -> dict:
        return {'mode': self.mode, 'label': self.label, 'proxy': self.proxy if self.online else None,
                'checked_at': self.checked_at}


# --------------------------------------------------------------------------- helpers
def endpoint(proxy: str | None) -> str:
    """``host:port`` part of a proxy URL (credentials are never shown)."""
    if not proxy:
        return ''
    parts = urlsplit(proxy)
    host = parts.hostname or ''
    if ':' in host:
        host = f'[{host}]'
    return f'{host}:{parts.port}' if parts.port else host


def normalize_proxy(value: str | None, default_scheme: str = 'http') -> str | None:
    """Turn the many spellings of a proxy setting into a URL httpx / yt-dlp understand.

    ``127.0.0.1:7897``, ``http://127.0.0.1 7897`` (old KDE format), ``socks://h:p`` and
    ``socks5://h:p`` are accepted. SOCKS proxies become ``socks5h://`` so DNS resolution
    also goes through the proxy (needed when local DNS is blocked).
    """
    text = (value or '').strip().strip('"\'')
    if not text or text.lower() in {'direct', 'none', 'off'}:
        return None
    if re.fullmatch(r'\S+\s+\d{1,5}', text):  # KDE: "http://host 8080"
        text = re.sub(r'\s+(\d{1,5})$', r':\1', text)
    if '://' not in text:
        text = f'{default_scheme}://{text}'
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    scheme = {'socks': 'socks5h', 'socks5': 'socks5h', 'socks4': 'socks5h', 'socks4a': 'socks5h'}.get(scheme, scheme)
    if scheme not in {'http', 'https', 'socks5h'} or not parts.hostname:
        return None
    if port is None:
        port = {'http': 80, 'https': 443}.get(scheme, 1080)
    if port <= 0:
        return None
    host = parts.hostname
    if ':' in host:
        host = f'[{host}]'
    auth = parts.netloc.rpartition('@')[0]
    return f"{scheme}://{auth + '@' if auth else ''}{host}:{port}"


def _is_loopback_host(host: str) -> bool:
    host = host.strip('[]').lower()
    if host == 'localhost' or host.endswith('.localhost'):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def bypasses_proxy(url: str, extra: Iterable[str] = ()) -> bool:
    """True when ``url`` must be fetched directly (loopback, private address, NoProxy list)."""
    try:
        host = (urlsplit(url).hostname or '').strip('[]').lower()
    except ValueError:
        return False
    if not host:
        return False
    if _is_loopback_host(host) or host.endswith('.local') or '.' not in host and ':' not in host:
        return True  # localhost, mDNS names and single-label intranet names
    address = None
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    if address is not None and (address.is_private or address.is_link_local):
        return True
    for entry in extra:
        rule = entry.strip().lower()
        if not rule:
            continue
        if rule in {'*', '<local>'}:
            if rule == '*':
                return True
            continue
        if address is not None and '/' in rule:
            try:
                if address in ipaddress.ip_network(rule, strict=False):
                    return True
            except ValueError:
                pass
            continue
        rule = rule.lstrip('*')
        if rule.startswith('.'):
            if host.endswith(rule) or host == rule[1:]:
                return True
        elif host == rule or host.endswith('.' + rule):
            return True
    return False


def _split_list(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in re.split(r'[,;\s]+', value or '') if item.strip())


def tcp_listening(host: str, port: int, timeout: float = 0.3) -> bool:
    """Quick check that something accepts TCP connections on ``host:port``."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def default_gateway() -> str | None:
    """IPv4 default gateway (Linux ``/proc/net/route``; ``None`` elsewhere)."""
    try:
        lines = Path('/proc/net/route').read_text().splitlines()[1:]
    except OSError:
        return None
    for line in lines:
        fields = line.split()
        if len(fields) > 3 and fields[1] == '00000000' and int(fields[3], 16) & 2:
            try:
                return socket.inet_ntoa(bytes.fromhex(fields[2])[::-1])
            except (ValueError, OSError):
                continue
    return None


PAC_TOKEN = re.compile(r'\b(PROXY|HTTPS|SOCKS5|SOCKS4|SOCKS)\s+([A-Za-z0-9._\-\[\]:]+:\d{1,5})', re.IGNORECASE)


def parse_pac(text: str) -> list[str]:
    """Proxy URLs named in a PAC script, in order (``DIRECT`` is covered by candidate 3)."""
    result: list[str] = []
    for kind, address in PAC_TOKEN.findall(text or ''):
        scheme = {'PROXY': 'http', 'HTTPS': 'https'}.get(kind.upper(), 'socks5h')
        proxy = normalize_proxy(f'{scheme}://{address}')
        if proxy and proxy not in result:
            result.append(proxy)
    return result


def fetch_pac(url: str, timeout: float = 2.0) -> str:
    """Download a PAC file directly (it is usually served by the local VPN client)."""
    import httpx

    try:
        with httpx.Client(trust_env=False, timeout=timeout, follow_redirects=True) as client:
            response = client.get(url)
            if response.status_code == 200 and len(response.content) < 2_000_000:
                return response.text
    except (httpx.HTTPError, OSError, ValueError):
        pass
    return ''


# --------------------------------------------------------------------------- system sources
def read_kde_group(path: Path, group: str) -> dict[str, str]:
    """Keys of one ``[group]`` in a KDE config file.

    KDE files are INI-like but may have keys before the first group and ``key[$e]``
    style flags, which :mod:`configparser` rejects, so they are parsed by hand.
    """
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return {}
    current = None
    values: dict[str, str] = {}
    for line in lines:
        line = line.strip()
        if not line or line.startswith(('#', ';')):
            continue
        if line.startswith('[') and line.endswith(']'):
            current = line[1:-1]
            continue
        if current == group and '=' in line:
            key, value = line.split('=', 1)
            values[key.split('[', 1)[0].strip()] = value.strip()
    return values


def kde_candidates(path: Path = KIOSLAVERC, environ: dict | None = None,
                   pac_fetcher: Callable[[str], str] = fetch_pac) -> list[Candidate]:
    """Proxies from KDE's ``kioslaverc`` ``[Proxy Settings]`` (ProxyType 1, 2 or 4)."""
    environ = os.environ if environ is None else environ
    values = read_kde_group(path, 'Proxy Settings')
    if not values:
        return []
    try:
        kind = int(values.get('ProxyType', '0') or 0)
    except ValueError:
        return []
    reversed_list = values.get('ReversedException', 'false').strip().lower() == 'true'
    bypass = () if reversed_list else _split_list(values.get('NoProxyFor', ''))
    proxies: list[str | None] = []
    if kind in (1, 4):
        for key, scheme in (('httpsProxy', 'http'), ('httpProxy', 'http'), ('socksProxy', 'socks5h')):
            raw = values.get(key, '').strip()
            if kind == 4:  # the settings name environment variables
                raw = environ.get(raw, '') if raw else ''
                if key == 'httpsProxy' and not raw:
                    raw = environ.get('HTTPS_PROXY') or environ.get('https_proxy') or ''
            proxies.append(normalize_proxy(raw, scheme))
        if kind == 4:
            bypass = _split_list(environ.get(values.get('NoProxyFor', ''), '')) or bypass
    elif kind == 2:
        script = values.get('Proxy Config Script', '').strip()
        if script:
            proxies.extend(parse_pac(pac_fetcher(script)))
    origin = 'KDE PAC' if kind == 2 else 'KDE'
    return _unique(Candidate(proxy, 'system', origin, bypass) for proxy in proxies if proxy)


def gnome_values(runner: Callable[[list[str]], str] | None = None) -> dict[str, str]:
    """``gsettings list-recursively org.gnome.system.proxy`` as ``{"http.host": "...", ...}``."""
    if runner is None:
        executable = shutil.which('gsettings')
        if not executable:
            return {}

        def runner(command):
            return subprocess.run(command, capture_output=True, text=True, timeout=3, check=False).stdout
        command = [executable, 'list-recursively', 'org.gnome.system.proxy']
    else:
        command = ['gsettings', 'list-recursively', 'org.gnome.system.proxy']
    try:
        output = runner(command)
    except (OSError, subprocess.SubprocessError):
        return {}
    result = {}
    for line in (output or '').splitlines():
        match = re.match(r'org\.gnome\.system\.proxy(?:\.(\w+))?\s+([\w-]+)\s+(.*)$', line.strip())
        if match:
            section, key, value = match.groups()
            result[f'{section}.{key}' if section else key] = value.strip()
    return result


def _gvalue(text: str | None) -> str:
    text = (text or '').strip()
    if text.startswith('@'):
        text = text.split(' ', 1)[-1]
    return text.strip("'\"")


def gnome_candidates(values: dict[str, str] | None = None,
                     pac_fetcher: Callable[[str], str] = fetch_pac) -> list[Candidate]:
    """Proxies from GNOME settings (mode ``manual`` or ``auto``)."""
    values = gnome_values() if values is None else values
    mode = _gvalue(values.get('mode'))
    bypass = tuple(re.findall(r"'([^']*)'", values.get('ignore-hosts', '')))
    proxies: list[str | None] = []
    if mode == 'manual':
        for section, scheme in (('https', 'http'), ('http', 'http'), ('socks', 'socks5h')):
            host = _gvalue(values.get(f'{section}.host'))
            port = _gvalue(values.get(f'{section}.port'))
            if host and port.isdigit() and int(port) > 0:
                proxies.append(normalize_proxy(f'{host}:{port}', scheme))
    elif mode == 'auto':
        script = _gvalue(values.get('autoconfig-url'))
        if script:
            proxies.extend(parse_pac(pac_fetcher(script)))
    return _unique(Candidate(proxy, 'system', 'GNOME', bypass) for proxy in proxies if proxy)


def windows_values() -> dict:
    """Relevant ``HKCU\\...\\Internet Settings`` values (empty on other systems)."""
    if os.name != 'nt':
        return {}
    try:
        import winreg
        result = {}
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r'Software\Microsoft\Windows\CurrentVersion\Internet Settings') as key:
            for name in ('ProxyEnable', 'ProxyServer', 'AutoConfigURL', 'ProxyOverride'):
                try:
                    result[name] = winreg.QueryValueEx(key, name)[0]
                except OSError:
                    pass
        return result
    except (OSError, ImportError):
        return {}


def windows_candidates(values: dict | None = None,
                       pac_fetcher: Callable[[str], str] = fetch_pac) -> list[Candidate]:
    """Proxies from the Windows registry (manual ``ProxyServer`` and PAC ``AutoConfigURL``)."""
    values = windows_values() if values is None else values
    bypass = _split_list(str(values.get('ProxyOverride') or ''))
    proxies: list[str | None] = []
    script = str(values.get('AutoConfigURL') or '').strip()
    if script:
        proxies.extend(parse_pac(pac_fetcher(script)))
    server = str(values.get('ProxyServer') or '').strip()
    if values.get('ProxyEnable') and server:
        if '=' in server:  # "http=h:p;https=h:p;socks=h:p"
            parts = dict(item.split('=', 1) for item in server.split(';') if '=' in item)
            for key, scheme in (('https', 'http'), ('http', 'http'), ('socks', 'socks5h')):
                if parts.get(key):
                    proxies.append(normalize_proxy(parts[key], scheme))
        else:
            proxies.append(normalize_proxy(server))
    return _unique(Candidate(proxy, 'system', 'Windows', bypass) for proxy in proxies if proxy)


def env_candidates(environ: dict | None = None) -> list[Candidate]:
    environ = os.environ if environ is None else environ
    bypass = ()
    for name in NO_PROXY_NAMES:
        if environ.get(name):
            bypass = _split_list(environ[name])
            break
    return _unique(Candidate(normalize_proxy(environ.get(name)), 'env', name, bypass)
                   for name in ENV_NAMES if normalize_proxy(environ.get(name)))


def heuristic_candidates(gateway: str | None = None,
                         listening: Callable[[str, int], bool] = tcp_listening) -> list[Candidate]:
    """Local VPN client ports and gateway proxies that currently accept connections."""
    gateway = default_gateway() if gateway is None else gateway
    targets = [('127.0.0.1', port, scheme) for port, scheme in LOCAL_VPN_PORTS]
    if gateway:
        targets += [(gateway, port, scheme) for port, scheme in GATEWAY_PORTS]
    addresses = sorted({(host, port) for host, port, _ in targets})
    with ThreadPoolExecutor(max_workers=8) as pool:
        open_ports = dict(zip(addresses, pool.map(lambda address: listening(*address), addresses)))
    return _unique(Candidate(normalize_proxy(f'{scheme}://{host}:{port}'), 'heuristic', 'port')
                   for host, port, scheme in targets if open_ports[(host, port)])


def _unique(candidates: Iterable[Candidate]) -> list[Candidate]:
    seen: set[str | None] = set()
    result = []
    for candidate in candidates:
        if candidate.proxy in seen:
            continue
        seen.add(candidate.proxy)
        result.append(candidate)
    return result


def system_candidates() -> list[Candidate]:
    """Desktop proxy settings; the running desktop's own settings are read first."""
    if os.name == 'nt':
        return windows_candidates()
    desktop = (os.environ.get('XDG_CURRENT_DESKTOP', '') + os.environ.get('DESKTOP_SESSION', '')).lower()
    readers = [kde_candidates, gnome_candidates]
    if desktop and 'kde' not in desktop and 'plasma' not in desktop:
        readers.reverse()
    result: list[Candidate] = []
    for reader in readers:
        try:
            result += reader()
        except Exception:  # noqa: BLE001 - a broken desktop config must never break downloads
            logging.debug('Sistem proxy ayarı okunamadı', exc_info=True)
    return _unique(result)


def gather_candidates() -> list[Candidate]:
    """All candidates in priority order: system → environment → direct → heuristics."""
    ordered = system_candidates() + env_candidates() + [Candidate(None, 'direct')]
    known = {candidate.proxy for candidate in ordered}
    ordered += [c for c in heuristic_candidates() if c.proxy not in known]
    return _unique(ordered)


# --------------------------------------------------------------------------- probing
def probe_candidate(candidate: Candidate, endpoints: Iterable[str] = PROBE_ENDPOINTS,
                    timeout: float = PROBE_TIMEOUT, budget: float = PROBE_BUDGET) -> bool:
    """True when an HTTPS connectivity check succeeds through ``candidate``."""
    import httpx

    if candidate.proxy:
        parts = urlsplit(candidate.proxy)
        if not tcp_listening(parts.hostname or '', parts.port or 0, timeout=min(1.0, timeout)):
            return False
        if parts.scheme.startswith('socks'):
            try:
                import socksio  # noqa: F401
            except ImportError:
                return False
    deadline = time.monotonic() + budget
    try:
        with httpx.Client(proxy=candidate.proxy, trust_env=False, follow_redirects=False,
                          timeout=httpx.Timeout(timeout, connect=timeout)) as client:
            for url in endpoints:
                if time.monotonic() >= deadline:
                    return False
                try:
                    response = client.get(url, headers={'User-Agent': 'MultiTool connectivity check'})
                except (httpx.HTTPError, OSError, ValueError):
                    continue
                # 204 proves real internet; captive portals answer 200/30x with a login page.
                if response.status_code == 204:
                    return True
    except (httpx.HTTPError, OSError, ValueError, ImportError):
        return False
    return False


def network_signature(extra_ports: Iterable[tuple[str, int]] = ()) -> tuple:
    """Cheap fingerprint of the network situation; it changes when the network does."""
    parts: list = []
    try:
        parts.append(Path('/proc/net/route').read_text())
    except OSError:
        parts.append('')
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(('192.0.2.1', 9))  # no packet is sent; picks the outgoing address
            parts.append(probe.getsockname()[0])
    except OSError:
        parts.append('')
    try:
        parts.append(tuple(sorted(name for _, name in socket.if_nameindex())))
    except (OSError, AttributeError):
        parts.append(())
    for path in (KIOSLAVERC, DCONF_USER):
        try:
            parts.append(path.stat().st_mtime_ns)
        except OSError:
            parts.append(0)
    parts.append(tuple(os.environ.get(name, '') for name in ENV_NAMES))
    if os.name == 'nt':
        parts.append(tuple(sorted((str(k), str(v)) for k, v in windows_values().items())))
    parts.append(tuple(tcp_listening(host, port, 0.2) for host, port in extra_ports))
    return tuple(parts)


# --------------------------------------------------------------------------- monitor
class NetworkMonitor:
    """Detects, caches and re-validates the route. One shared instance per process."""

    def __init__(self, *, candidates: Callable[[], list[Candidate]] = gather_candidates,
                 probe: Callable[[Candidate], bool] = probe_candidate,
                 signature: Callable[[Iterable[tuple[str, int]]], tuple] = network_signature,
                 ttl: float = ROUTE_TTL, offline_ttl: float = OFFLINE_TTL,
                 signature_interval: float = SIGNATURE_INTERVAL, failure_recheck: float = FAILURE_RECHECK,
                 clock: Callable[[], float] = time.monotonic):
        self._candidates = candidates
        self._probe = probe
        self._signature = signature
        self.ttl = ttl
        self.offline_ttl = offline_ttl
        self.signature_interval = signature_interval
        self.failure_recheck = failure_recheck
        self._clock = clock
        self._lock = threading.Lock()
        self._detecting = threading.Condition(self._lock)
        self._busy = False
        self._route: Route | None = None
        self._expires = 0.0
        self._detected_at = -1e9
        self._sig: tuple | None = None
        self._sig_checked = -1e9
        self._watch_ports: tuple[tuple[str, int], ...] = ()
        self._dirty = False
        self._generation = 0
        self._listeners: list[Callable[[Route], None]] = []

    # ---------------------------------------------------------------- public API
    def get_route(self) -> Route:
        """The verified route; detects it when missing, stale or invalidated (blocking)."""
        with self._detecting:
            while True:
                if not self._busy and not self._needs_detection():
                    return self._route  # type: ignore[return-value]
                if not self._busy:
                    self._busy = True
                    break
                self._detecting.wait(timeout=1.0)  # another thread is detecting; share its result
        route = None
        try:
            route = self._detect()
        finally:
            with self._detecting:
                if route is not None:
                    self._store(route)
                self._busy = False
                self._detecting.notify_all()
        self._notify(route)
        return route

    def peek(self) -> Route | None:
        """The cached route without any network activity (may be ``None``)."""
        with self._lock:
            return self._route

    def report_failure(self, route: Route | None = None) -> None:
        """A downloader saw network errors on ``route``; re-detect before the next use."""
        if route is not None and route.generation == 0:
            return  # local / private hosts bypass detection; their failures say nothing about the route
        with self._lock:
            if route is None or self._route is None or route.generation == self._route.generation:
                self._dirty = True

    def refresh(self) -> Route:
        """Force a fresh detection now (``POST /api/network/refresh``)."""
        with self._lock:
            self._dirty = True
            self._detected_at = -1e9
        return self.get_route()

    def subscribe(self, listener: Callable[[Route], None]) -> None:
        """``listener(route)`` runs after every detection (outside the lock)."""
        with self._lock:
            self._listeners.append(listener)

    # ---------------------------------------------------------------- internals
    def _needs_detection(self) -> bool:
        """Called with the lock held."""
        if self._route is None:
            return True
        now = self._clock()
        if self._dirty and now - self._detected_at >= self.failure_recheck:
            return True
        if now >= self._expires:
            return True
        if now - self._sig_checked >= self.signature_interval:
            self._sig_checked = now
            ports = self._watch_ports
            self._lock.release()  # the signature does a little I/O; never hold the lock for it
            try:
                signature = self._signature(ports)
            finally:
                self._lock.acquire()
            if self._sig is not None and signature != self._sig:
                logging.info('Ağ değişikliği algılandı; bağlantı yolu yeniden belirleniyor.')
                return True
        return False

    def _detect(self) -> Route:
        try:
            candidates = self._candidates()
        except Exception:  # noqa: BLE001
            logging.exception('Ağ adayları belirlenemedi')
            candidates = [Candidate(None, 'direct')]
        if not candidates:
            candidates = [Candidate(None, 'direct')]
        winner: Candidate | None = None
        pool = ThreadPoolExecutor(max_workers=min(12, len(candidates)), thread_name_prefix='mt-netprobe')
        try:
            futures = [pool.submit(self._safe_probe, candidate) for candidate in candidates]
            for candidate, future in zip(candidates, futures):  # priority order, first success wins
                if future.result():
                    winner = candidate
                    break
        finally:
            # Lower-priority probes still running are not waited for; they end on their own timeout.
            pool.shutdown(wait=False, cancel_futures=True)
        tried = tuple(candidate.label for candidate in candidates)
        watch = tuple(sorted({(urlsplit(c.proxy).hostname or '', urlsplit(c.proxy).port or 0)
                              for c in candidates + [Candidate(normalize_proxy(f'{s}://127.0.0.1:{p}'), 'heuristic')
                                                     for p, s in LOCAL_VPN_PORTS]
                              if c.proxy and _is_loopback_host(urlsplit(c.proxy).hostname or '')}))
        with self._lock:
            self._watch_ports = watch
            self._generation += 1
            generation = self._generation
        if winner is None:
            logging.warning('İnternet bağlantısı bulunamadı (denenen: %s)', ', '.join(tried))
            # Keep using the last working proxy while offline: it is the most likely way back,
            # and downloaders do not needlessly rebuild their connections for "no route".
            previous = self.peek()
            return Route(previous.proxy if previous else None, 'Bağlantı yok', 'offline', 'offline',
                         bypass=previous.bypass if previous else (), generation=generation, tried=tried)
        logging.info('Ağ yolu: %s', winner.label)
        return Route(winner.proxy, winner.label, 'proxy' if winner.proxy else 'direct', winner.source,
                     bypass=winner.bypass, generation=generation, tried=tried)

    def _safe_probe(self, candidate: Candidate) -> bool:
        try:
            return bool(self._probe(candidate))
        except Exception:  # noqa: BLE001
            logging.debug('Bağlantı denemesi başarısız', exc_info=True)
            return False

    def _store(self, route: Route) -> None:
        """Called with the lock held."""
        now = self._clock()
        self._route = route
        self._dirty = False
        self._detected_at = now
        self._expires = now + (self.ttl if route.online else self.offline_ttl)
        self._sig_checked = now
        ports = self._watch_ports
        self._lock.release()
        try:
            signature = self._signature(ports)
        except Exception:  # noqa: BLE001
            signature = None
        finally:
            self._lock.acquire()
        self._sig = signature

    def _notify(self, route: Route | None) -> None:
        if route is None:
            return
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(route)
            except Exception:  # noqa: BLE001
                logging.exception('Ağ dinleyicisi başarısız oldu')


class FixedMonitor(NetworkMonitor):
    """A monitor that always returns one route (``MULTITOOL_PROXY`` override and tests)."""

    def __init__(self, proxy: str | None, label: str | None = None):
        super().__init__(candidates=lambda: [], probe=lambda c: True, signature=lambda ports: ())
        mode = 'proxy' if proxy else 'direct'
        self._fixed = Route(proxy, label or (f'Elle ayarlanan proxy ({endpoint(proxy)})' if proxy
                                             else 'Doğrudan bağlantı'), mode, 'override', generation=1)

    def get_route(self) -> Route:
        return self._fixed

    def peek(self) -> Route | None:
        return self._fixed

    def refresh(self) -> Route:
        return self._fixed


def _initial_monitor() -> NetworkMonitor:
    override = os.environ.get(OVERRIDE_ENV, '').strip()
    if override:
        return FixedMonitor(None if override.lower() == 'direct' else normalize_proxy(override))
    return NetworkMonitor()


_monitor_lock = threading.Lock()
_monitor: NetworkMonitor | None = None


def monitor() -> NetworkMonitor:
    global _monitor
    with _monitor_lock:
        if _monitor is None:
            _monitor = _initial_monitor()
        return _monitor


def set_monitor(value: NetworkMonitor | None) -> NetworkMonitor | None:
    """Replace the process-wide monitor (tests); returns the previous one."""
    global _monitor
    with _monitor_lock:
        previous, _monitor = _monitor, value
        return previous


def get_route() -> Route:
    return monitor().get_route()


def report_failure(route: Route | None = None) -> None:
    monitor().report_failure(route)


def refresh() -> Route:
    return monitor().refresh()


DIRECT_ROUTE = Route(None, 'Doğrudan bağlantı', 'direct', 'direct')


def route_for(url: str) -> tuple[Route, str | None]:
    """``(route, proxy)`` for ``url``. Local / private hosts never trigger detection."""
    if bypasses_proxy(url):
        return DIRECT_ROUTE, None
    route = get_route()
    return route, route.proxy_for(url)


def ytdlp_proxy(proxy: str | None) -> str:
    """yt-dlp ``proxy`` option: ``''`` explicitly disables environment proxies."""
    return proxy or ''
