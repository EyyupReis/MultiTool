"""Network failure classification shared by resumable media jobs."""
import errno
import socket
import ssl
from urllib.error import URLError


def is_network_error(error):
    """Retry transport/server failures, never auth, missing sources, disk or TLS trust."""
    import httpx
    from yt_dlp.networking.exceptions import CertificateVerifyError, TransportError

    pending = [error]
    seen = set()
    chain = []
    while pending:
        current = pending.pop()
        if not isinstance(current, BaseException) or id(current) in seen:
            continue
        seen.add(id(current))
        chain.append(current)
        pending.extend([getattr(current, '__cause__', None), getattr(current, '__context__', None),
                        getattr(current, 'cause', None), getattr(current, 'reason', None)])
        info = getattr(current, 'exc_info', None)
        if isinstance(info, tuple) and len(info) > 1:
            pending.append(info[1])
    for current in chain:
        if isinstance(current, (CertificateVerifyError, ssl.SSLCertVerificationError)) or 'CERTIFICATE_VERIFY_FAILED' in str(current):
            return False
    for current in chain:
        status = getattr(current, 'status', None)
        response = getattr(current, 'response', None)
        status = status or getattr(response, 'status_code', None)
        if isinstance(status, int):
            return status in {408, 425, 429} or status >= 500
    for current in chain:
        if isinstance(current, (TransportError, httpx.TransportError, socket.gaierror,
                                ConnectionError, TimeoutError, URLError)):
            return True
        if isinstance(current, OSError) and current.errno in {
            errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ECONNRESET,
            errno.ECONNABORTED, errno.ECONNREFUSED, errno.ETIMEDOUT, errno.EPIPE,
        }:
            return True
    return False
