"""Deterministic HTTP transport + real files exercise model recovery and integrity."""
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import httpx

from app.model_download import ensure_model, ModelDownloadCancelled, ModelDownloadError, _Progress


COMMIT = "a" * 40
REPO = "Systran/faster-whisper-tiny"
DATA = {"config.json": b'{"config":1}', "tokenizer.json": b'{"tokens":[]}',
        "vocabulary.json": b'["test"]', "model.bin": b"abcdefghijklmno"}


def details(name, data):
    if name == "model.bin":
        return {"rfilename": name, "size": len(data),
                "blobId": "b" * 40, "lfs": {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}}
    digest = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    return {"rfilename": name, "size": len(data), "blobId": digest}


def seed(cache, *, full=False):
    root = Path(cache) / "models--Systran--faster-whisper-tiny"
    (root / "refs").mkdir(parents=True)
    (root / "trees").mkdir()
    (root / "blobs").mkdir()
    (root / "refs/main").write_text(COMMIT)
    files = {}
    for name, content in DATA.items():
        d = details(name, content)
        entry = {"size": d["size"], "blob_id": d["blobId"]}
        digest = d["blobId"]
        if "lfs" in d:
            entry["lfs_sha256"] = d["lfs"]["sha256"]
            digest = entry["lfs_sha256"]
        files[name] = entry
        if full or name != "model.bin":
            (root / "blobs" / digest).write_bytes(content)
    (root / "trees" / (COMMIT + ".json")).write_text(json.dumps({"format_version": 1, "files": files}))
    return root


def response_for(request, content=DATA["model.bin"]):
    offset = int(request.headers.get("range", "bytes=0-").split("=")[1].rstrip("-"))
    headers = {"Content-Range": f"bytes {offset}-{len(content)-1}/{len(content)}"}
    return httpx.Response(206 if offset else 200, content=content[offset:], headers=headers)


class ModelDownloadTests(unittest.TestCase):
    def run_download(self, directory, handler, updates=None, **kwargs):
        updates = updates if updates is not None else []
        return ensure_model("tiny", directory, lambda **fields: updates.append(fields),
                            _transport=httpx.MockTransport(handler), _retry_base=0.001,
                            _heartbeat_interval=0.01, _idle_after=0.02, **kwargs)

    def test_completed_hf_cache_is_verified_and_used_without_network(self):
        with tempfile.TemporaryDirectory() as directory:
            seed(directory, full=True)
            def forbidden(request):
                self.fail("Completed cache must not use network")
            updates = []
            result = self.run_download(directory, forbidden, updates)
            self.assertEqual((Path(result) / "model.bin").read_bytes(), DATA["model.bin"])
            self.assertEqual(updates[-1]["download"]["state"], "complete")
            self.assertEqual(updates[-1]["download"]["downloaded_bytes"], sum(map(len, DATA.values())))

    def test_hf_partial_resumes_with_http206(self):
        with tempfile.TemporaryDirectory() as directory:
            root = seed(directory)
            digest = hashlib.sha256(DATA["model.bin"]).hexdigest()
            (root / "blobs" / (digest + ".random.incomplete")).write_bytes(DATA["model.bin"][:5])
            requests = []
            def handler(request):
                requests.append(request)
                return response_for(request)
            result = self.run_download(directory, handler)
            self.assertEqual(requests[0].headers["range"], "bytes=5-")
            self.assertEqual((Path(result) / "model.bin").read_bytes(), DATA["model.bin"])

    def test_range_ignored_restarts_without_truncating_original_partial(self):
        with tempfile.TemporaryDirectory() as directory:
            root = seed(directory)
            digest = hashlib.sha256(DATA["model.bin"]).hexdigest()
            original = root / "blobs" / (digest + ".hf.incomplete")
            original.write_bytes(DATA["model.bin"][:5])
            result = self.run_download(directory, lambda request: httpx.Response(200, content=DATA["model.bin"]))
            self.assertEqual(original.read_bytes(), DATA["model.bin"][:5])
            self.assertEqual((Path(result) / "model.bin").read_bytes(), DATA["model.bin"])

    def test_interrupted_stream_resumes_written_bytes(self):
        class BrokenStream(httpx.SyncByteStream):
            def __iter__(self):
                yield DATA["model.bin"][:6]
                raise httpx.ReadError("connection dropped")
        with tempfile.TemporaryDirectory() as directory:
            seed(directory)
            requests = []
            def handler(request):
                requests.append(request)
                if len(requests) == 1:
                    return httpx.Response(200, stream=BrokenStream())
                return response_for(request)
            updates = []
            result = self.run_download(directory, handler, updates)
            self.assertEqual(requests[1].headers["range"], "bytes=6-")
            self.assertIn("retrying", [item["download"]["state"] for item in updates])
            self.assertEqual((Path(result) / "model.bin").read_bytes(), DATA["model.bin"])

    def test_blocked_connection_publishes_waiting_then_retries_and_resumes(self):
        with tempfile.TemporaryDirectory() as directory:
            seed(directory)
            calls = []
            def handler(request):
                calls.append(request)
                if len(calls) == 1:
                    time.sleep(0.08)
                    raise httpx.ConnectError("network temporarily unavailable")
                return response_for(request)
            updates = []
            self.run_download(directory, handler, updates)
            states = [entry["download"]["state"] for entry in updates]
            self.assertIn("waiting_network", states)
            self.assertIn("retrying", states)
            self.assertEqual(states[-1], "complete")
            self.assertGreaterEqual(max(entry["download"]["attempt"] for entry in updates), 2)

    def test_corrupt_transfer_never_becomes_completed_blob(self):
        with tempfile.TemporaryDirectory() as directory:
            root = seed(directory)
            with self.assertRaisesRegex(ModelDownloadError, "bütünlük"):
                self.run_download(directory, lambda request: httpx.Response(200, content=b"X" * len(DATA["model.bin"])))
            digest = hashlib.sha256(DATA["model.bin"]).hexdigest()
            self.assertFalse((root / "blobs" / digest).exists())
            self.assertFalse((root / "snapshots" / COMMIT / "model.bin").exists())

    def test_metadata_block_uses_unknown_total_then_real_total(self):
        with tempfile.TemporaryDirectory() as directory:
            def handler(request):
                if "/api/models/" in request.url.path:
                    time.sleep(0.06)
                    return httpx.Response(200, json={"sha": COMMIT,
                        "siblings": [details(name, data) for name, data in DATA.items()]})
                name = request.url.path.rsplit("/", 1)[-1]
                return response_for(request, DATA[name])
            updates = []
            self.run_download(directory, handler, updates)
            waiting = [item["download"] for item in updates if item["download"]["state"] == "waiting_network"]
            self.assertTrue(waiting)
            self.assertIsNone(waiting[0]["total_bytes"])
            self.assertIsNone(waiting[0]["percent"])
            self.assertEqual(updates[-1]["download"]["total_bytes"], sum(map(len, DATA.values())))

    def test_auth_or_missing_file_is_permanent_not_endless_retry(self):
        for status in (401, 403, 404):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                seed(directory)
                calls = []
                def handler(request):
                    calls.append(request)
                    return httpx.Response(status)
                with self.assertRaises(ModelDownloadError):
                    self.run_download(directory, handler)
                self.assertEqual(len(calls), 1)

    def test_certificate_failure_is_permanent_and_tls_stays_enabled(self):
        with tempfile.TemporaryDirectory() as directory:
            seed(directory)
            calls = []
            def handler(request):
                calls.append(request)
                raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
            with self.assertRaisesRegex(ModelDownloadError, "TLS sertifikası"):
                self.run_download(directory, handler)
            self.assertEqual(len(calls), 1)

    def test_recent_transfer_speed_resets_after_outage(self):
        clock = [0.0]
        updates = []
        with patch("app.model_download.time.monotonic", side_effect=lambda: clock[0]):
            progress = _Progress(updates.append, threading.Event(), retry_base=0)
            progress.data["total_bytes"] = 1000
            progress.bytes(100, 100)
            clock[0] = 1
            progress.bytes(200, 100)
            self.assertEqual(updates[-1]["speed_bps"], 100)
            clock[0] = 100
            progress.retry(1)
            progress.bytes(300, 100)
            self.assertEqual(progress.data["speed_bps"], 0)
            clock[0] = 101
            progress.bytes(400, 100)
            self.assertEqual(updates[-1]["speed_bps"], 100)
            self.assertEqual(updates[-1]["eta_seconds"], 6)

    def test_wrong_range_is_not_appended(self):
        with tempfile.TemporaryDirectory() as directory:
            root = seed(directory)
            digest = hashlib.sha256(DATA["model.bin"]).hexdigest()
            partial = root / "blobs" / (digest + ".hf.incomplete")
            partial.write_bytes(DATA["model.bin"][:5])
            with self.assertRaisesRegex(ModelDownloadError, "devam yanıtı"):
                self.run_download(directory, lambda request: httpx.Response(206, content=b"bad",
                    headers={"Content-Range": "bytes 0-2/15"}))
            self.assertEqual(partial.read_bytes(), DATA["model.bin"][:5])

    def test_cancel_returns_while_network_is_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            seed(directory)
            gate = threading.Event()
            def handler(request):
                gate.wait(timeout=1)
                raise httpx.ConnectError("network unavailable")
            started = time.monotonic()
            try:
                with self.assertRaises(ModelDownloadCancelled):
                    self.run_download(directory, handler, cancelled=lambda: time.monotonic() - started > 0.03)
                self.assertLess(time.monotonic() - started, 0.5)
            finally:
                gate.set()


if __name__ == "__main__":
    unittest.main()
