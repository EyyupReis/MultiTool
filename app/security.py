"""Local-only access control for the MT HTTP API.

Trust model (no tokens, no pairing):

* The ``Host`` header must name the loopback interface. This defeats DNS rebinding.
* Requests without an ``Origin`` header (address bar navigation, same-page GET, curl)
  and same-origin requests from the app itself are allowed.
* The MT browser extension is recognised by its fixed ``chrome-extension://`` origin,
  which web pages cannot forge. It receives CORS headers scoped to that origin.
* Every other origin, and any ``Sec-Fetch-Site: cross-site`` request that is not from
  the extension, is rejected with 403.
"""
from __future__ import annotations

import json
from typing import Any, Awaitable, Callable

from .identity import EXTENSION_ORIGIN

ALLOWED_HOSTS = frozenset({'127.0.0.1', 'localhost', 'testserver'})
APP_ORIGINS = frozenset({'http://127.0.0.1:8765', 'http://localhost:8765'})

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: https://i.ytimg.com https://*.ytimg.com https://*.ggpht.com; "
    "media-src 'self' blob:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; "
    "base-uri 'none'; form-action 'self'"
)
SECURITY_HEADERS = (
    (b'x-content-type-options', b'nosniff'),
    (b'referrer-policy', b'no-referrer'),
    (b'content-security-policy', CONTENT_SECURITY_POLICY.encode()),
)
EXTENSION_CORS_HEADERS = (
    (b'access-control-allow-origin', EXTENSION_ORIGIN.encode()),
    (b'access-control-allow-methods', b'GET, POST, PUT, PATCH, DELETE'),
    (b'access-control-allow-headers', b'Content-Type'),
    (b'access-control-allow-private-network', b'true'),
    (b'access-control-max-age', b'600'),
    (b'vary', b'Origin'),
)

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict]]
Send = Callable[[dict], Awaitable[None]]


def host_name(host_header: str) -> str:
    """Return the host part of a ``Host`` header (without port), lower-cased."""
    host = host_header.strip().lower()
    if host.startswith('['):  # IPv6 literal; loopback ::1 is not an accepted host name.
        return host.split(']')[0] + ']'
    return host.rsplit(':', 1)[0] if ':' in host else host


def is_extension_origin(origin: str | None) -> bool:
    return origin == EXTENSION_ORIGIN


def classify(method: str, scheme: str, headers: dict[str, str]) -> tuple[str, str | None]:
    """Decide how to treat a request.

    Returns ``(verdict, message)`` where verdict is one of ``allow``, ``extension``,
    ``preflight`` (extension CORS preflight) or ``deny``.
    """
    host = headers.get('host', '')
    if host_name(host) not in ALLOWED_HOSTS:
        return 'deny', 'Yalnızca yerel erişim.'
    origin = headers.get('origin')
    if is_extension_origin(origin):
        return ('preflight' if method == 'OPTIONS' else 'extension'), None
    blocked = 'Başka sitelerden erişim engellendi.'
    if origin is not None and origin not in APP_ORIGINS and origin != f'{scheme}://{host}':
        return 'deny', blocked
    if headers.get('sec-fetch-site') == 'cross-site':
        return 'deny', blocked
    return 'allow', None


class LocalSecurityMiddleware:
    """Pure ASGI middleware implementing the policy above plus security headers."""

    def __init__(self, app: Callable[[Scope, Receive, Send], Awaitable[None]]):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return
        headers = {key.decode('latin-1').lower(): value.decode('latin-1') for key, value in scope.get('headers', [])}
        verdict, message = classify(scope.get('method', 'GET'), scope.get('scheme', 'http'), headers)
        if verdict == 'deny':
            await self._respond(send, 403, {'detail': message})
            return
        if verdict == 'preflight':
            await self._respond(send, 204, None, extra=EXTENSION_CORS_HEADERS)
            return
        extra = EXTENSION_CORS_HEADERS if verdict == 'extension' else ()

        async def send_with_headers(message: dict) -> None:
            if message['type'] == 'http.response.start':
                existing = [(k, v) for k, v in message.get('headers', [])
                            if k.lower() not in {name for name, _ in (*SECURITY_HEADERS, *extra)}]
                message = {**message, 'headers': existing + list(SECURITY_HEADERS) + list(extra)}
            await send(message)

        await self.app(scope, receive, send_with_headers)

    @staticmethod
    async def _respond(send: Send, status: int, body: dict | None, extra=()) -> None:
        payload = b'' if body is None else json.dumps(body, ensure_ascii=False).encode()
        headers = list(SECURITY_HEADERS) + list(extra)
        if body is not None:
            headers += [(b'content-type', b'application/json'), (b'content-length', str(len(payload)).encode())]
        await send({'type': 'http.response.start', 'status': status, 'headers': headers})
        await send({'type': 'http.response.body', 'body': payload})
