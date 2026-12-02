"""Source format catalogs, bounded transport settings and explicit audio exports."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Callable

from .sources import cookies_from_browser, normalize_source


FORMAT_ID = re.compile(r"[A-Za-z0-9_.-]{1,120}\Z")
AUDIO_FORMATS = {"auto", "opus", "m4a", "mp3", "flac", "wav", "ogg"}
VIDEO_FORMATS = {"auto", "mp4", "mkv", "webm"}
AUDIO_EXTS = {"opus", "m4a", "mp3", "flac", "wav", "ogg", "mka", "aac", "wma", "aiff", "alac", "ac3"}


class QuietLogger:
    def debug(self, message):
        pass

    info = debug
    warning = debug
    error = debug


def format_selector(options: dict, video: bool) -> str:
    """Only generated predicates and a literal allowlisted ID enter yt-dlp syntax."""
    selected = options.get("format_id", "")
    if selected and not FORMAT_ID.fullmatch(selected):
        raise ValueError("Geçersiz kaynak biçimi kimliği.")
    if not video:
        return f"best*[format_id={selected}]" if selected else "bestaudio/best"
    if selected:
        height = options.get("video_height", 0)
        cap = f"[height<={height}]" if height else ""
        # Formats with their own audio are left intact; silent video gets best audio.
        return f"best*[format_id={selected}][vcodec!=none][acodec!=none]{cap}/bestvideo[format_id={selected}]{cap}+bestaudio"
    # The container never decides the picture: resolution (and its cap) is ranked by
    # format_sort(), so "MP4" cannot silently turn a VP9-only 4K video into 1080p.
    audio = {"mp4": "m4a", "webm": "webm"}.get(options.get("video_format", "auto"))
    preferred = f"bv*+ba[ext={audio}]/" if audio else ""
    return preferred + "bv*+ba/b/bv*"      # last: videos without any sound


def format_sort(options: dict) -> list[str]:
    """yt-dlp ranking for video: resolution first (short side ≤ the chosen quality, the
    smallest one when nothing is that small), then fps, then what the container likes.

    ``res`` is the shorter side, so 1080p also means 1080×1920 for vertical videos.
    """
    height = int(options.get("video_height") or 0)
    # Separate streams before ready-made low-bitrate files ("+hasaud"), plain https before HLS;
    # "lang" keeps the original sound ahead of dubbed tracks, whatever the container prefers.
    order = [f"res:{height}" if height else "res", "fps", "+hasaud", "proto", "lang"]
    container = options.get("video_format", "auto")
    if container == "mp4":
        # Plays everywhere: MP4 streams, H.264/AAC where that resolution has them.
        return order + ["vext:mp4", "vcodec:h264", "aext:m4a", "acodec:aac"]
    if container == "webm":
        return order + ["vext:webm", "aext:webm"]
    return order


def source_attempts(url: str, options: dict) -> tuple[dict, list[tuple[str, bool]]]:
    resolved = normalize_source(url, options.get("source_page", ""))
    attempts = [(resolved["url"], False), (resolved["url"], True)]
    attempts.extend((candidate, False) for candidate in resolved["candidates"])
    return resolved, attempts


YOUTUBE_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com", "googlevideo.com", "ytimg.com")
HTTP_CHUNK_SIZE = 10 * 1024 * 1024


def is_youtube(url: str) -> bool:
    """YouTube page / stream hosts: always use yt-dlp's native downloader there."""
    from urllib.parse import urlsplit

    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return any(host == name or host.endswith("." + name) for name in YOUTUBE_HOSTS)


def js_runtimes() -> dict:
    """JavaScript runtimes for yt-dlp's YouTube challenge solver (EJS), when installed.

    yt-dlp enables only deno by default; node is added when present so systems with
    just Node.js can still solve the signature / n challenges. Empty → yt-dlp default.
    """
    runtimes = {}
    for name in ("deno", "node", "bun"):
        path = shutil.which(name)
        if path:
            runtimes[name] = {"path": path}
    return runtimes


def downloader_options(options: dict, resolved: dict, *, video: bool, inspect: bool = False,
                       proxy: str | None = None) -> dict:
    """yt-dlp options for one source.

    ``proxy``: ``None`` leaves yt-dlp's own proxy handling alone; ``""`` forces a direct
    connection; a URL routes every request (and aria2c) through that proxy. Callers get
    it from :func:`app.network.route_for`.
    """
    config = {
        "noplaylist": True, "quiet": True, "no_warnings": True, "logger": QuietLogger(),
        "socket_timeout": 10, "retries": 2, "fragment_retries": 3,
        "restrictfilenames": True, "overwrites": False, "continuedl": True,
        "concurrent_fragment_downloads": options.get("connections", 4),
        # DASH https formats (YouTube) are fetched in ranged chunks: resumable, never throttled to one stream.
        "http_chunk_size": HTTP_CHUNK_SIZE,
        **({"format_sort": format_sort(options)} if video and not inspect else {}),
        "skip_unavailable_fragments": False,
    }
    if not inspect:
        config["format"] = format_selector(options, video)
    else:
        # The catalog lists every format; never ask for one single-file "best" (YouTube has none).
        config["ignore_no_formats_error"] = True
    runtimes = js_runtimes()
    if runtimes:
        config["js_runtimes"] = runtimes
    if proxy is not None:
        config["proxy"] = proxy
    cookies = cookies_from_browser(options.get("browser", "none"), options.get("browser_profile", ""))
    if cookies:
        config["cookiesfrombrowser"] = cookies
    referer = resolved["referer"] or (resolved["url"] if resolved["kind"] == "bigbluebutton" else "")
    if referer:
        config["http_headers"] = {"Referer": referer}
    if inspect:
        config["skip_download"] = True
        return config
    config["merge_output_format"] = options.get("video_format", "auto") if options.get("video_format", "auto") != "auto" else "mkv"
    if video and options.get("video_format", "auto") != "auto":
        config["postprocessors"] = [{"key": "FFmpegVideoRemuxer", "preferedformat": options["video_format"]}]
    elif not video:
        # Export encoding is a separate step, so speech always sees the original stream.
        config["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "best"}]
    connections = options.get("connections", 4)
    aria = shutil.which("aria2c")
    socks = bool(proxy) and not str(proxy).startswith(("http://", "https://"))
    if connections > 1 and aria and not socks and not is_youtube(resolved["url"]):
        # Plain direct-file formats from other sites: aria2 splits them like IDM.
        # YouTube / googlevideo stay on the native downloader (aria2 times out there),
        # and aria2 cannot use SOCKS proxies. HLS/DASH stay native too.
        # yt-dlp carries its cookie jar and Referer into aria2; no credential reimplementation.
        aria_proxy = proxy or ""  # "" overrides proxy variables aria2 would read from the environment
        config["external_downloader"] = {"http": aria, "https": aria}
        config["external_downloader_args"] = {"aria2c": [
            f"-x{connections}", f"-s{connections}", f"-j{connections}", "--min-split-size=1M",
            "--max-tries=1", "--connect-timeout=10", "--timeout=10", "--retry-wait=2",
            f"--all-proxy={aria_proxy}", f"--http-proxy={aria_proxy}", f"--https-proxy={aria_proxy}",
        ]}
    return config


def _note(value) -> str:
    return re.sub(r"https?://\S+", "[bağlantı]", str(value or ""))[:300]


def catalog_from_metadata(metadata: dict, *, bbb_component: bool = False) -> dict:
    audio, video = [], []
    formats = metadata.get("formats") or [metadata]
    seen = set()
    for entry in formats:
        identifier = str(entry.get("format_id") or "")
        if not FORMAT_ID.fullmatch(identifier) or identifier in seen or entry.get("has_drm"):
            continue
        seen.add(identifier)
        ext = entry.get("ext")
        # YouTube storyboards (preview thumbnails) are images, not video qualities.
        if ext == "mhtml" or entry.get("protocol") == "mhtml" or "storyboard" in str(entry.get("format_note") or "").lower():
            continue
        acodec, vcodec = entry.get("acodec"), entry.get("vcodec")
        has_video = bool(vcodec and vcodec != "none") or bool(entry.get("height"))
        has_audio = bool(acodec and acodec != "none") or (vcodec == "none" and ext in AUDIO_EXTS)
        size = entry.get("filesize") or entry.get("filesize_approx")
        base = {"id": identifier, "ext": ext, "filesize": size,
                "filesize_is_estimate": not bool(entry.get("filesize")) and bool(size),
                "format_note": _note(entry.get("format_note"))}
        if has_audio:
            audio.append({**base, "codec": acodec, "abr": entry.get("abr"), "contains_video": has_video})
        if has_video:
            video.append({**base, "codec": vcodec, "height": entry.get("height"),
                          "width": entry.get("width"), "fps": entry.get("fps"),
                          "has_audio": has_audio})
    audio.sort(key=lambda item: (item["contains_video"], -(item["abr"] or 0)))
    video.sort(key=lambda item: (-(item["height"] or 0), -(item["fps"] or 0)))
    notes = []
    if not any(not item["contains_video"] for item in audio):
        notes.append("Ayrı ses akışı sunulmuyor. Ses için görüntülü kaynak alınması gerekebilir; dosya boyutu kaynağa bağlıdır.")
    if bbb_component:
        notes.append("BigBlueButton medya bileşeni: slayt, beyaz tahta ve ekran paylaşımı bu dosyada birleşik olmayabilir.")
    return {"audio": audio, "video": video, "duration": metadata.get("duration"),
            "title": str(metadata.get("title") or "Bağlantı kaydı")[:300],
            "source_note": " ".join(notes), "has_standalone_audio": any(not item["contains_video"] for item in audio)}


def catalog_has_formats(catalog: dict) -> bool:
    return bool(catalog.get("video") or catalog.get("audio"))


def resolve_catalog(url: str, options: dict, update: Callable = lambda **fields: None) -> dict:
    """Read actual source formats; no media bytes, URL credentials or model are returned.

    The network route (system proxy / VPN / direct) is re-resolved on every network
    failure, so switching a VPN on or off while waiting recovers by itself.
    """
    from yt_dlp import YoutubeDL
    from . import network
    from .transfer import is_network_error

    resolved, attempts = source_attempts(url, options)
    last_error = None
    for index, (candidate, generic) in enumerate(attempts):
        try:
            retry = 0
            while True:
                route, proxy = network.route_for(candidate)
                config = downloader_options(options, resolved, video=False, inspect=True,
                                            proxy=network.ytdlp_proxy(proxy))
                try:
                    update(status="downloading", message="Kaynağın sunduğu ses ve görüntü biçimleri inceleniyor…")
                    with YoutubeDL(config) as downloader:
                        metadata = downloader.extract_info(candidate, download=False, force_generic_extractor=generic)
                    if not metadata or metadata.get("_type") in {"playlist", "multi_video"}:
                        raise ValueError("Tek bir kayıt bağlantısı kullanın.")
                    catalog = catalog_from_metadata(metadata, bbb_component=resolved["kind"] == "bigbluebutton" and index >= 2)
                    if not catalog_has_formats(catalog):
                        raise ValueError("Kaynakta indirilebilir ses veya görüntü biçimi bulunamadı.")
                    return catalog
                except Exception as exc:
                    if not is_network_error(exc):
                        raise
                    network.report_failure(route)
                    retry += 1
                    for remaining in range(min(30, 2 ** min(retry, 5)), 0, -1):
                        update(status="waiting_network", message=f"Kaynak sunucusu bekleniyor. {remaining} sn sonra yeniden denenecek.")
                        time.sleep(1)
        except Exception as exc:
            last_error = exc
    raise RuntimeError("Kaynak biçimleri okunamadı. Tarayıcı oturumu ve kayıt erişimini kontrol edin. "
                       f"({type(last_error).__name__})") from last_error


def export_audio(source: Path, folder: Path, target_format: str,
                 cancelled: Callable[[], bool] = lambda: False) -> tuple[Path, str]:
    """Keep original audio for auto; explicit codec exports never alter speech input."""
    if target_format not in AUDIO_FORMATS:
        raise ValueError("Geçersiz ses biçimi.")
    if (target_format == "auto" and source.suffix.lower().lstrip(".") in AUDIO_EXTS) or (target_format in {"opus", "m4a", "mp3", "flac", "wav"} and source.suffix.lower() == "." + target_format):
        return source, "Otomatik ses biçimi: kaynağın mevcut ses akışı korunur; yeniden kodlama uygulanmaz."
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise RuntimeError("FFmpeg/ffprobe bulunamadı. Arch Linux: sudo pacman -S ffmpeg")
    if cancelled():
        raise RuntimeError("Ses dışa aktarma iptal edildi.")
    if target_format == "auto":
        try:
            probe = subprocess.run([ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries",
                                    "stream=codec_name", "-of", "json", str(source.resolve())],
                                   capture_output=True, check=True, timeout=30)
            codec = json.loads(probe.stdout)["streams"][0]["codec_name"]
        except (subprocess.SubprocessError, ValueError, KeyError, IndexError) as exc:
            raise RuntimeError("Kaynakta okunabilir bir ses akışı bulunamadı.") from exc
        extension = {"opus": "opus", "aac": "m4a", "alac": "m4a", "mp3": "mp3", "flac": "flac",
                     "vorbis": "ogg", "pcm_s16le": "wav", "pcm_s24le": "wav", "ac3": "ac3"}.get(codec, "mka")
        codec_args = ["-c:a", "copy"]
        note = "Otomatik ses biçimi: özgün ses akışı yeniden kodlanmadan ayrıldı."
    else:
        extension = target_format
        codec_args = {
            "opus": ["-c:a", "libopus", "-b:a", "192k", "-vbr", "on"],
            "m4a": ["-c:a", "aac", "-b:a", "192k"],
            "mp3": ["-c:a", "libmp3lame", "-b:a", "192k"],
            "ogg": ["-c:a", "libvorbis", "-q:a", "6"],
            "flac": ["-c:a", "flac"], "wav": ["-c:a", "pcm_s16le"],
        }[target_format]
        if target_format in {"flac", "wav"}:
            note = "FLAC/WAV kayıpsız bir çıktı kabıdır; kaynakta daha önce kaybolan ses ayrıntısını geri getirmez."
        else:
            note = f"{target_format.upper()} açıkça seçildi: ses yeniden kodlanır; kayıplı sıkıştırma uygulanır."
    destination = folder / ("export." + extension)
    temporary = folder / ("export.part." + extension)
    command = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source.resolve()),
               "-map", "0:a:0", "-vn", *codec_args, str(temporary.resolve())]
    with (folder / "audio-export.log").open("w+") as log:
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=log)
        try:
            while process.poll() is None:
                if cancelled():
                    raise RuntimeError("Ses dışa aktarma iptal edildi.")
                time.sleep(0.1)
            if process.returncode:
                raise RuntimeError("Ses dışa aktarılamadı. Kaynağın ses akışını veya seçilen kodek desteğini kontrol edin.")
            if not temporary.is_file() or temporary.stat().st_size == 0:
                raise RuntimeError("Ses dışa aktarma boş çıktı üretti.")
            temporary.replace(destination)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            temporary.unlink(missing_ok=True)
    (folder / "audio-export.log").unlink(missing_ok=True)
    return destination, note
