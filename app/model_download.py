"""Observable, resumable public model downloads without the optional Xet transport.

Files use the normal Hugging Face blob/snapshot layout. Existing HF tree metadata,
complete blobs, snapshots and partial downloads can therefore be reused offline.
"""
from __future__ import annotations

from datetime import datetime, timezone
from collections import deque
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import ssl
import threading
import time
from typing import Callable

import httpx


class ModelDownloadError(RuntimeError):
    """A permanent failure requiring user action, rather than another retry."""


class ModelDownloadCancelled(RuntimeError):
    pass


_PATTERNS = ("config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*")
_HASH = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})\Z")
_COMMIT = re.compile(r"[a-f0-9]{40}\Z")


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _check(stop: threading.Event) -> None:
    if stop.is_set():
        raise ModelDownloadCancelled("Model indirme iptal edildi.")


def _file_spec(name: str, entry: dict) -> dict:
    if Path(name).name != name or not any(fnmatch.fnmatchcase(name, pattern) for pattern in _PATTERNS):
        raise ModelDownloadError("Model dosya listesi geçersiz.")
    lfs = entry.get("lfs") or {}
    digest = entry.get("sha256") or entry.get("lfs_sha256") or lfs.get("sha256")
    algorithm = "sha256" if digest else "gitsha1"
    digest = digest or entry.get("blob_id") or entry.get("blobId")
    size = entry.get("size")
    if size is None:
        size = entry.get("lfs_size", lfs.get("size"))
    if (not isinstance(digest, str) or not _HASH.fullmatch(digest)
            or len(digest) != (64 if algorithm == "sha256" else 40)
            or not isinstance(size, int) or size < 0):
        raise ModelDownloadError("Model dosyalarının boyut veya bütünlük bilgisi eksik.")
    return {"name": name, "size": size, "digest": digest, "algorithm": algorithm}


def _manifest(repo: str, commit: str, entries: dict) -> dict:
    if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
        raise ModelDownloadError("Model sürüm bilgisi geçersiz.")
    selected = [_file_spec(name, entry) for name, entry in entries.items()
                if Path(name).name == name and any(fnmatch.fnmatchcase(name, p) for p in _PATTERNS)]
    names = {item["name"] for item in selected}
    if not {"model.bin", "config.json", "tokenizer.json"} <= names or not any(
        name.startswith("vocabulary.") for name in names
    ):
        raise ModelDownloadError("Modelin gerekli dosyaları eksik.")
    return {"repo": repo, "commit": commit, "files": selected}


def _cached_manifest(root: Path, repo: str) -> dict | None:
    """HF 1.x/2.x tree cache, or our previously validated immutable manifest."""
    try:
        cached = json.loads((root / "transkript-manifest.json").read_text())
        if cached["repo"] == repo:
            entries = {
                item["name"]: {"size": item["size"],
                               "sha256" if item["algorithm"] == "sha256" else "blob_id": item["digest"]}
                for item in cached["files"]
            }
            return _manifest(repo, cached["commit"], entries)
    except (OSError, ValueError, TypeError, KeyError):
        pass
    try:
        commit = (root / "refs" / "main").read_text().strip()
        if not _COMMIT.fullmatch(commit):
            return None
        tree = json.loads((root / "trees" / f"{commit}.json").read_text())
        return _manifest(repo, commit, tree["files"])
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _save_manifest(root: Path, manifest: dict) -> None:
    root.mkdir(parents=True, exist_ok=True)
    target = root / "transkript-manifest.json"
    temporary = root / "transkript-manifest.json.part"
    temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    os.replace(temporary, target)
    (root / "refs").mkdir(exist_ok=True)
    (root / "refs" / "main").write_text(manifest["commit"])


def _verify(path: Path, spec: dict, stop: threading.Event) -> bool:
    if not path.is_file() or path.stat().st_size != spec["size"]:
        return False
    if spec["algorithm"] == "gitsha1":
        digest = hashlib.sha1(f"blob {spec['size']}\0".encode())
    else:
        digest = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(1024 * 1024):
            _check(stop)
            digest.update(chunk)
    return digest.hexdigest() == spec["digest"]


def _partial(root: Path, spec: dict) -> Path:
    blobs = root / "blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    matches = [path for path in blobs.glob(spec["digest"] + "*.incomplete")
               if path.is_file() and path.stat().st_size <= spec["size"]]
    return max(matches, key=lambda path: path.stat().st_size) if matches else blobs / (spec["digest"] + ".transkript.incomplete")


def _certificate_error(exc: Exception) -> bool:
    seen = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        message = str(current).lower()
        if isinstance(current, ssl.SSLCertVerificationError) or any(
            phrase in message for phrase in ("certificate verify failed", "certificate_verify_failed",
                                             "unable to get local issuer certificate", "self signed certificate")
        ):
            return True
        current = current.__cause__ or current.__context__
    return False


def _retryable(exc: Exception) -> bool:
    if _certificate_error(exc):
        return False
    if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and (
        exc.response.status_code in {408, 425, 429} or exc.response.status_code >= 500
    )


def _permanent(exc: Exception) -> ModelDownloadError:
    if isinstance(exc, ModelDownloadError):
        return exc
    if _certificate_error(exc):
        return ModelDownloadError("Model sunucusunun TLS sertifikası doğrulanamadı. Sistem saatini, CA sertifikalarını "
                                  "ve ağdaki HTTPS filtrelemesini kontrol edin; güvenli bağlantı denetimi kapatılmadı.")
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status in {401, 403}:
            return ModelDownloadError("Model sunucusu erişimi reddetti (HTTP 401/403). Model erişimi veya ağ engelini kontrol edin.")
        if status == 404:
            return ModelDownloadError("Model sürümü veya dosyası sunucuda bulunamadı (HTTP 404).")
        return ModelDownloadError(f"Model sunucusu isteği reddetti (HTTP {status}).")
    if isinstance(exc, OSError):
        return ModelDownloadError("Model önbelleğine yazılamadı. Boş disk alanını ve klasör izinlerini kontrol edin.")
    return ModelDownloadError("Model indirme yanıtı işlenemedi. Model dosya listesi veya sunucu yanıtı geçersiz.")


class _Session:
    """httpx client on the automatic network route (system proxy / VPN / direct).

    The route is looked up before every request (cached by :mod:`app.network`); after a
    network failure it is reported, so the next request re-detects it and a new client
    is built when the proxy changed. An injected test transport disables routing.
    """

    def __init__(self, transport: httpx.BaseTransport | None, headers: dict):
        self._transport = transport
        self._headers = headers
        self._client: httpx.Client | None = None
        self._proxy: str | None = None
        self._route = None

    def _build(self, proxy: str | None) -> httpx.Client:
        return httpx.Client(transport=self._transport, proxy=proxy, trust_env=False, follow_redirects=True,
                            timeout=httpx.Timeout(10.0), headers=self._headers)

    def _current(self) -> httpx.Client:
        if self._transport is not None:
            if self._client is None:
                self._client = self._build(None)
            return self._client
        from . import network
        self._route, proxy = network.route_for("https://huggingface.co/")
        if self._client is None or proxy != self._proxy:
            self.close()
            self._client, self._proxy = self._build(proxy), proxy
        return self._client

    def get(self, *args, **kwargs):
        return self._current().get(*args, **kwargs)

    def stream(self, *args, **kwargs):
        return self._current().stream(*args, **kwargs)

    def network_failed(self, exc: Exception) -> None:
        if self._transport is None and self._route is not None and not isinstance(exc, httpx.HTTPStatusError):
            from . import network
            network.report_failure(self._route)

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class _Progress:
    def __init__(self, emit: Callable, stop: threading.Event, retry_base: float):
        self.emit = emit
        self.stop = stop
        self.retry_base = retry_base
        self.data = {"phase": "model", "state": "downloading", "stage": "metadata", "downloaded_bytes": 0,
                     "total_bytes": None, "speed_bps": 0, "eta_seconds": None,
                     "percent": None, "attempt": 1, "last_activity_at": _iso_now(), "file": None}
        self.completed = 0
        self.received = 0
        self.samples = deque()
        self.last_emit = 0.0

    def send(self, *, force=False, **fields):
        self.data.update(fields)
        total = self.data["total_bytes"]
        self.data["percent"] = (round(min(100, self.data["downloaded_bytes"] * 100 / total), 2)
                                if total else None)
        now = time.monotonic()
        if force or now - self.last_emit >= 0.2:
            self.last_emit = now
            self.emit(dict(self.data))

    def bytes(self, current: int, added: int):
        self.received += added
        now = time.monotonic()
        self.samples.append((now, self.received))
        while len(self.samples) > 2 and self.samples[1][0] <= now - 5:
            self.samples.popleft()
        elapsed = now - self.samples[0][0]
        speed = (self.received - self.samples[0][1]) / elapsed if elapsed > 0 else 0
        downloaded = self.completed + current
        remaining = max(0, (self.data["total_bytes"] or downloaded) - downloaded)
        self.send(state="downloading", downloaded_bytes=downloaded, speed_bps=round(speed, 1),
                  eta_seconds=round(remaining / speed) if speed > 0 else None,
                  last_activity_at=_iso_now())

    def reset_rate(self):
        # A new HTTP request/file must not inherit outage or hash-verification time.
        self.received = 0
        self.samples.clear()

    def retry(self, failures: int):
        self.reset_rate()
        self.data["attempt"] += 1
        self.send(force=True, state="retrying", speed_bps=0, eta_seconds=None)
        delay = min(30.0, self.retry_base * (2 ** min(failures - 1, 10)))
        until = time.monotonic() + delay
        while time.monotonic() < until:
            _check(self.stop)
            self.stop.wait(min(0.2, max(0, until - time.monotonic())))


def _request_manifest(client: _Session, repo: str, progress: _Progress) -> dict:
    failures = 0
    while True:
        _check(progress.stop)
        try:
            progress.send(force=True, state="downloading", stage="metadata", file=None)
            response = client.get(f"https://huggingface.co/api/models/{repo}", params={"blobs": "true"})
            response.raise_for_status()
            body = response.json()
            return _manifest(repo, body["sha"], {item["rfilename"]: item for item in body["siblings"]})
        except Exception as exc:
            if isinstance(exc, ModelDownloadCancelled):
                raise
            if not _retryable(exc):
                raise _permanent(exc) from exc
            client.network_failed(exc)
            failures += 1
            progress.retry(failures)


def _download_file(client: _Session, repo: str, manifest: dict, root: Path,
                   spec: dict, progress: _Progress) -> Path:
    from huggingface_hub import hf_hub_url

    final = root / "blobs" / spec["digest"]
    partial = _partial(root, spec)
    failures = 0
    url = hf_hub_url(repo, spec["name"], revision=manifest["commit"])
    while True:
        _check(progress.stop)
        try:
            offset = partial.stat().st_size if partial.exists() else 0
            if offset == spec["size"] and _verify(partial, spec, progress.stop):
                os.replace(partial, final)
                return final
            if offset == spec["size"]:
                raise ModelDownloadError(f"{spec['name']} bütünlük kontrolünden geçemedi. Bozuk dosya model olarak yüklenmedi.")
            headers = {"Range": f"bytes={offset}-"} if offset else {}
            progress.reset_rate()
            progress.send(force=True, state="downloading", stage="transferring", file=spec["name"],
                          downloaded_bytes=progress.completed + offset, speed_bps=0, eta_seconds=None)
            with client.stream("GET", url, headers=headers) as response:
                response.raise_for_status()
                if response.status_code == 206:
                    content_range = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("content-range", ""))
                    if (not content_range or int(content_range[1]) != offset
                            or int(content_range[3]) != spec["size"]
                            or int(content_range[2]) >= spec["size"]):
                        raise ModelDownloadError("Model sunucusu tutarsız bir devam yanıtı verdi; dosya kabul edilmedi.")
                elif response.status_code == 200:
                    # Never truncate an existing HF client's partial when Range is ignored.
                    partial = root / "blobs" / (spec["digest"] + ".transkript.incomplete")
                    offset = 0
                    progress.send(force=True, downloaded_bytes=progress.completed, percent=0)
                else:
                    raise ModelDownloadError("Model sunucusu beklenmeyen bir indirme yanıtı verdi.")
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise ModelDownloadError("Model sunucusu beklenmeyen bir sıkıştırma biçimi döndürdü.")
                with partial.open("ab" if offset else "wb") as output:
                    received = offset
                    for chunk in response.iter_bytes():
                        _check(progress.stop)
                        if not chunk:
                            continue
                        if received + len(chunk) > spec["size"]:
                            raise ModelDownloadError("Model dosyası beklenen boyutu aştı; dosya kabul edilmedi.")
                        output.write(chunk)
                        received += len(chunk)
                        progress.bytes(received, len(chunk))
                    output.flush()
                    os.fsync(output.fileno())
            if partial.stat().st_size != spec["size"]:
                raise httpx.ReadError("Incomplete model transfer")
            progress.send(force=True, state="downloading", stage="verifying", file=spec["name"], speed_bps=0, eta_seconds=None)
            if not _verify(partial, spec, progress.stop):
                raise ModelDownloadError(f"{spec['name']} bütünlük kontrolünden geçemedi. Bozuk dosya model olarak yüklenmedi.")
            os.replace(partial, final)
            return final
        except Exception as exc:
            if isinstance(exc, ModelDownloadCancelled):
                raise
            if not _retryable(exc):
                raise _permanent(exc) from exc
            client.network_failed(exc)
            failures += 1
            progress.retry(failures)


def _ensure(model_name: str, cache_dir: Path, emit: Callable, stop: threading.Event,
            transport: httpx.BaseTransport | None, retry_base: float) -> str:
    from faster_whisper.utils import _MODELS

    repo = _MODELS.get(model_name)
    if not repo:
        raise ModelDownloadError("Geçersiz yerel konuşma modeli seçimi.")
    root = cache_dir / ("models--" + repo.replace("/", "--"))
    progress = _Progress(emit, stop, retry_base)
    progress.send(force=True)
    with _Session(transport, {"Accept-Encoding": "identity",
                              "User-Agent": "Transkript/1.0 local-model-downloader"}) as client:
        manifest = _cached_manifest(root, repo)
        if manifest is None:
            manifest = _request_manifest(client, repo, progress)
        _save_manifest(root, manifest)
        snapshot = root / "snapshots" / manifest["commit"]
        snapshot.mkdir(parents=True, exist_ok=True)
        progress.send(force=True, total_bytes=sum(item["size"] for item in manifest["files"]),
                      state="downloading", stage="verifying", file=None)
        ready = {}
        for spec in manifest["files"]:
            _check(stop)
            progress.send(force=True, state="downloading", stage="verifying", file=spec["name"], speed_bps=0, eta_seconds=None)
            existing = [snapshot / spec["name"], root / "blobs" / spec["digest"]]
            valid = next((path for path in existing if _verify(path, spec, stop)), None)
            if valid:
                ready[spec["name"]] = valid
                progress.completed += spec["size"]
                progress.send(force=True, downloaded_bytes=progress.completed, last_activity_at=_iso_now())
        for spec in manifest["files"]:
            _check(stop)
            destination = snapshot / spec["name"]
            valid = ready.get(spec["name"])
            if valid is None:
                valid = _download_file(client, repo, manifest, root, spec, progress)
                progress.completed += spec["size"]
            if valid != destination:
                temporary = snapshot / (spec["name"] + ".transkript-link")
                temporary.unlink(missing_ok=True)
                temporary.symlink_to(os.path.relpath(valid, snapshot))
                os.replace(temporary, destination)
            progress.send(force=True, downloaded_bytes=progress.completed, last_activity_at=_iso_now())
        progress.send(force=True, state="complete", stage="ready", downloaded_bytes=progress.data["total_bytes"],
                      speed_bps=0, eta_seconds=0, file=None, last_activity_at=_iso_now())
        return str(snapshot)


def ensure_model(model_name: str, cache_dir: str | Path, update: Callable,
                 cancelled: Callable[[], bool] = lambda: False, *,
                 _transport: httpx.BaseTransport | None = None, _retry_base: float = 2.0,
                 _heartbeat_interval: float = 1.0, _idle_after: float = 5.0) -> str:
    """Return a fully verified local model folder; publish real byte/connection state.

    ``update(status=..., message=..., download={...})`` is invoked on the caller's
    thread, including heartbeats while the bounded HTTP worker is blocked.
    Cancellation raises ModelDownloadCancelled; transient network errors retry
    until cancelled. Authentication, missing model, disk and integrity errors fail.
    Underscore keyword arguments are injection points for offline transport tests.
    """
    events = queue.Queue()
    stop = threading.Event()
    latest = {"phase": "model", "state": "downloading", "stage": "metadata", "downloaded_bytes": 0,
              "total_bytes": None, "speed_bps": 0, "eta_seconds": None, "percent": None,
              "attempt": 1, "last_activity_at": _iso_now(), "file": None}

    def worker():
        try:
            result = _ensure(model_name, Path(cache_dir), lambda data: events.put(("progress", data)),
                             stop, _transport, _retry_base)
            events.put(("result", result))
        except Exception as exc:
            events.put(("error", exc if isinstance(exc, (ModelDownloadError, ModelDownloadCancelled)) else _permanent(exc)))

    if cancelled():
        raise ModelDownloadCancelled("Model indirme iptal edildi.")
    thread = threading.Thread(target=worker, name="transkript-model-download", daemon=True)
    thread.start()
    last_event = time.monotonic()
    next_heartbeat = time.monotonic()

    def publish(data):
        state = data["state"]
        waiting = state in {"waiting_network", "retrying"}
        text = {"waiting_network": "Model sunucusundan veri bekleniyor; bağlantı otomatik yeniden denenecek.",
                "retrying": "Model indirmesi kesildi; kaldığı yerden otomatik yeniden deneniyor.",
                "complete": "Model hazır; konuşma motoru yükleniyor…"}.get(
                    state, "Model indiriliyor. İndirilen bölüm korunur; bağlantı kesilirse devam edilir.")
        if data.get("stage") == "verifying":
            text = "Model dosyalarının bütünlüğü doğrulanıyor…"
        update(status="waiting_network" if waiting else "loading_model", message=text, download=dict(data))

    try:
        while True:
            if cancelled():
                stop.set()
                raise ModelDownloadCancelled("Model indirme iptal edildi.")
            try:
                kind, payload = events.get(timeout=min(0.2, _heartbeat_interval))
                if kind == "result":
                    return payload
                if kind == "error":
                    raise payload
                latest = payload
                last_event = time.monotonic()
                publish(latest)
                next_heartbeat = time.monotonic() + _heartbeat_interval
            except queue.Empty:
                now = time.monotonic()
                if now >= next_heartbeat:
                    heartbeat = dict(latest)
                    if (heartbeat["state"] == "downloading" and heartbeat.get("stage") != "verifying"
                            and now - last_event >= _idle_after):
                        heartbeat.update(state="waiting_network", speed_bps=0, eta_seconds=None)
                    publish(heartbeat)
                    next_heartbeat = now + _heartbeat_interval
    finally:
        stop.set()
