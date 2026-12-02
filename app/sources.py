"""Safe URL normalization and explicit local browser profile discovery."""
import os
import sys
from pathlib import Path
import re
from urllib.parse import parse_qs, unquote, urlsplit


BROWSERS = {"none", "brave", "brave-origin", "chrome", "chromium", "edge", "opera", "vivaldi", "firefox"}


def validate_url(url: str) -> str:
    if not isinstance(url, str) or len(url) > 8192 or any(c in url for c in "\r\n\x00"):
        raise ValueError("Geçersiz bağlantı.")
    url = url.strip()
    try:
        parsed = urlsplit(url)
        valid = parsed.scheme in {"http", "https"} and bool(parsed.hostname)
        _ = parsed.port
    except ValueError:
        valid = False
    if not valid or parsed.username or parsed.password:
        raise ValueError("HTTP veya HTTPS video/ses bağlantısı kullanın.")
    return url


def normalize_source(url: str, source_page: str = "") -> dict:
    """Unwrap links, retaining a validated Referer. Never execute page JavaScript."""
    original = validate_url(url)
    current = original
    referer = validate_url(source_page) if source_page else ""
    seen = set()
    for _ in range(4):
        if current in seen:
            raise ValueError("Bağlantı kendi üzerine yönleniyor.")
        seen.add(current)
        query = parse_qs(urlsplit(current).query)
        nested = query.get("url", query.get("URL", []))
        if not nested:
            break
        if len(nested) != 1:
            raise ValueError("Birden fazla iç bağlantı yerine tek kayıt bağlantısı kullanın.")
        value = nested[0]
        # Some portals encode the inner URL twice. Decode at most one extra layer.
        if not value.lower().startswith(("http://", "https://")):
            value = unquote(value)
        value = validate_url(value)
        if not referer:
            referer = current
        current = value
    else:
        raise ValueError("Bağlantı çok fazla iç içe yönlendirme içeriyor.")
    parsed = urlsplit(current)
    query = parse_qs(parsed.query)
    kind = "page"
    candidates = []
    if "/playback/presentation/" in parsed.path:
        identifiers = query.get("meetingId", [])
        if len(identifiers) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", identifiers[0]):
            raise ValueError("BigBlueButton kaydının meetingId değeri geçersiz.")
        kind = "bigbluebutton"
        root = f"{parsed.scheme}://{parsed.netloc}/presentation/{identifiers[0]}"
        # BBB presentation playback commonly stores all speech with webcam media.
        # This is a media component, not a flattened rendering of slides/whiteboard.
        candidates = [f"{root}/video/webcams.webm", f"{root}/video/webcams.mp4",
                      f"{root}/audio/audio.webm", f"{root}/audio/audio.ogg"]
    elif re.search(r"\.(mp4|webm|mkv|mov|m4a|mp3|wav|ogg|opus|m3u8|mpd)$", parsed.path, re.I):
        kind = "media"
    return {"url": current, "referer": referer, "kind": kind, "candidates": candidates}


def browser_profile_roots() -> dict[str, list[str]]:
    """Only inspect directories. Cookie files and values are never opened here."""
    config = Path.home() / ".config"
    paths = {
        "brave-origin": [config / "BraveSoftware/Brave-Origin", config / "BraveSoftware/Brave-Browser-Origin"],
        "brave": [config / "BraveSoftware/Brave-Browser"],
        "chrome": [config / "google-chrome"], "chromium": [config / "chromium"],
        "edge": [config / "microsoft-edge"], "opera": [config / "opera"],
        "vivaldi": [config / "vivaldi"], "firefox": [Path.home() / ".mozilla/firefox"],
    }
    if sys.platform == 'win32':
        local = Path(os.getenv('LOCALAPPDATA', Path.home() / 'AppData/Local'))
        roaming = Path(os.getenv('APPDATA', Path.home() / 'AppData/Roaming'))
        paths = {
            'brave-origin': [local / 'BraveSoftware/Brave-Origin/User Data'],
            'brave': [local / 'BraveSoftware/Brave-Browser/User Data'],
            'chrome': [local / 'Google/Chrome/User Data'], 'chromium': [local / 'Chromium/User Data'],
            'edge': [local / 'Microsoft/Edge/User Data'], 'opera': [roaming / 'Opera Software/Opera Stable'],
            'vivaldi': [local / 'Vivaldi/User Data'], 'firefox': [roaming / 'Mozilla/Firefox/Profiles'],
        }
    return {browser: [str(path) for path in roots if path.is_dir()] for browser, roots in paths.items()}


def cookies_from_browser(browser: str, profile: str = "") -> tuple | None:
    if browser not in BROWSERS:
        raise ValueError("Geçersiz tarayıcı seçimi.")
    if browser == "none":
        return None
    if not isinstance(profile, str) or len(profile) > 4096 or any(c in profile for c in "\r\n\x00"):
        raise ValueError("Geçersiz tarayıcı profili.")
    if profile:
        profile = str(Path(profile).expanduser())
    elif browser == "brave-origin":
        roots = browser_profile_roots()[browser]
        if not roots:
            raise ValueError("Brave Origin profili bulunamadı. Profil klasörünü belirtin.")
        default = Path(roots[0]) / "Default"
        profile = str(default if default.is_dir() else Path(roots[0]))
    return ("brave" if browser == "brave-origin" else browser, profile or None)
