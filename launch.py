#!/usr/bin/env python3
"""Start MultiTool's loopback server and open its desktop window."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time
from urllib.parse import urlencode
from urllib.request import build_opener, ProxyHandler
import webbrowser
from app import VERSION
from app.paths import data_directory

ROOT = Path(__file__).resolve().parent
STATE = data_directory()
URL = "http://127.0.0.1:8765"
PID = STATE / "server.pid"
PYTHON = ROOT / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
OPENER = build_opener(ProxyHandler({}))


def healthy() -> bool:
    try:
        with OPENER.open(URL + "/api/health", timeout=1) as response:
            value = json.load(response)
        return value.get("status") == "ok" and value.get("app") in {"multitool", "transkript"} and value.get("version") == VERSION
    except Exception:
        return False


def own_process(pid: int) -> bool:
    if os.name == 'nt':
        try:
            command = f'$p=Get-CimInstance Win32_Process -Filter "ProcessId={int(pid)}"; $p | Select-Object CommandLine,ExecutablePath | ConvertTo-Json -Compress'
            result = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', command], capture_output=True, text=True, timeout=8)
            info = json.loads(result.stdout)
            return bool(info and Path(info['ExecutablePath']).resolve() == PYTHON.resolve()
                        and 'uvicorn' in info['CommandLine'] and str(ROOT) in info['CommandLine'])
        except (OSError, ValueError, TypeError, KeyError):
            return False
    try:
        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        cwd_text = os.readlink(f"/proc/{pid}/cwd")
        if cwd_text.endswith(" (deleted)"):
            cwd_text = cwd_text[:-10]
        cwd = Path(cwd_text).resolve()
        return cwd == ROOT and b"uvicorn" in args and b"app.main:app" in args
    except (OSError, ValueError):
        return False


def stop() -> int:
    if not PID.exists():
        print("Kaydedilmiş MultiTool sunucusu yok.")
        return 0
    try:
        pid = int(PID.read_text().strip())
    except (ValueError, OSError):
        print("Sunucu PID kaydı okunamadı; başka bir sürece dokunulmadı.", file=sys.stderr)
        return 1
    if own_process(pid):
        if os.name == 'nt':
            subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'], check=True, stdout=subprocess.DEVNULL)
        else:
            os.kill(pid, signal.SIGTERM)
        for _ in range(100):
            if not own_process(pid):
                break
            time.sleep(0.1)
        if own_process(pid):
            print("Sunucu hâlâ kapanıyor; etkin model işleminin bitmesini bekleyin.")
            return 1
        print("MultiTool sunucusu durduruldu.")
    else:
        print("Eski PID kaydı temizlendi; başka bir sürece dokunulmadı.")
    PID.unlink(missing_ok=True)
    return 0


VIEWS = {"downloads", "transcripts", "new", "settings"}


def app_url(job_id: str | None = None, view: str | None = None) -> str:
    """App address with optional ``?job=<id>`` / ``?view=<name>`` query."""
    query = {}
    if job_id:
        query["job"] = str(job_id)
    if view in VIEWS:
        query["view"] = view
    return URL + "/" + ("?" + urlencode(query) if query else "")


def find_app_browser() -> str | None:
    """Chromium-family browser used for MT app windows (Brave preferred)."""
    candidates = ["brave-origin", "brave", "brave-browser", "brave-bin", "chromium", "google-chrome"]
    browser = next((shutil.which(name) for name in candidates if shutil.which(name)), None)
    if browser is None and os.name == 'nt':
        roots = [Path(os.getenv('PROGRAMFILES', 'C:/Program Files')), Path(os.getenv('LOCALAPPDATA', Path.home() / 'AppData/Local'))]
        names = ['BraveSoftware/Brave-Browser/Application/brave.exe', 'Google/Chrome/Application/chrome.exe', 'Microsoft/Edge/Application/msedge.exe']
        browser = next((str(root / name) for root in roots for name in names if (root / name).is_file()), None)
    if browser is None and Path("/opt/brave-bin/brave").exists():
        browser = "/opt/brave-bin/brave"
    return browser


def own_window_python() -> str | None:
    """A Python that has PySide6 with the web engine (the system's one on most distributions)."""
    if os.name == "nt" or sys.platform == "darwin" or os.getenv("MULTITOOL_BROWSER_WINDOW") == "1":
        return None
    cache = STATE / "window-python.json"
    python = "/usr/bin/python3"
    try:
        stamp = [os.stat(python).st_mtime, *(os.stat(p).st_mtime for p in sorted(
            str(p) for p in Path("/usr/lib").glob("python3*/site-packages/PySide6")))]
    except OSError:
        return None
    try:
        known = json.loads(cache.read_text())
        if known["stamp"] == stamp:
            return python if known["usable"] else None
    except (OSError, ValueError, KeyError, TypeError):
        pass
    usable = subprocess.run([python, "-c", "import PySide6.QtWebEngineWidgets, PySide6.QtNetwork"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30).returncode == 0
    try:
        cache.write_text(json.dumps({"stamp": stamp, "usable": usable}))
    except OSError:
        pass
    return python if usable else None


def open_own_window(target: str, size: str) -> bool:
    try:
        python = own_window_python()
        if python is None:
            return False
        environment = {key: value for key, value in os.environ.items()
                       if key not in {"VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME"}}
        process = subprocess.Popen([python, "-I", str(ROOT / "app" / "window.py"), target, size, str(STATE / "window")],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True, env=environment, cwd=str(ROOT))
    except (OSError, subprocess.SubprocessError):
        return False
    try:
        # It ends at once after handing over to a window process that is already running.
        return process.wait(timeout=2.5) == 0
    except subprocess.TimeoutExpired:
        return True


def open_url_window(target: str, size: str = "1320,900") -> None:
    """Open ``target`` (an MT page) as a dedicated app window of the MT browser profile.

    MultiTool's own window (``app/window.py``: own title bar, own icon) is preferred; without
    PySide6 a browser app window is used. ``multitool`` is the name of the desktop file: the
    task bar and the title bar take the icon from it (Wayland shows a yellow "W" otherwise).
    """
    if open_own_window(target, size):
        return
    browser = find_app_browser()
    if browser:
        # A dedicated profile keeps the app window separate from personal sessions.
        profile = STATE / "browser-profile"
        subprocess.Popen(
            [browser, f"--app={target}", f"--user-data-dir={profile}", "--class=multitool", f"--window-size={size}"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=os.name != "nt", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    else:
        webbrowser.open(target)


def open_window(job_id: str | None = None, view: str | None = None) -> None:
    """Open the app in a dedicated browser app window (or the default browser)."""
    open_url_window(app_url(job_id, view))


def main() -> int:
    parser = argparse.ArgumentParser(description="MultiTool masaüstü başlatıcısı")
    parser.add_argument("--no-browser", action="store_true", help="Yalnızca sunucuyu başlat")
    parser.add_argument("--stop", action="store_true", help="Bu projeye ait sunucuyu durdur")
    parser.add_argument("--view", choices=sorted(VIEWS), help="Pencereyi bu görünümle aç")
    parser.add_argument("--job", help="Pencereyi bu transkripsiyon kaydıyla aç")
    args = parser.parse_args()
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = (STATE / "launcher.lock").open("a")
    if os.name == 'nt':
        import msvcrt
        lock.write('0'); lock.flush(); lock.seek(0)
        try: msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            print('MT başlatıcısı zaten çalışıyor.', file=sys.stderr)
            return 1
    else:
        import fcntl
        fcntl.flock(lock, fcntl.LOCK_EX)
    if args.stop:
        return stop()
    if not healthy():
        if PID.exists():
            try:
                existing_pid = int(PID.read_text().strip())
            except (OSError, ValueError):
                existing_pid = -1
            if own_process(existing_pid) and stop() != 0:
                return 1
        if not PYTHON.is_file():
            print("Python ortamı bulunamadı. Proje klasöründe bash setup.sh çalıştırın.", file=sys.stderr)
            return 1
        check = subprocess.run(
            [str(PYTHON), "-c", "import fastapi, uvicorn, multipart, faster_whisper, yt_dlp"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        if check.returncode:
            print("Uygulama bağımlılıkları eksik veya yüklenemiyor. Proje klasöründe bash setup.sh çalıştırın.", file=sys.stderr)
            print(check.stderr.strip()[-1000:], file=sys.stderr)
            return 1
        # Do not launch over a different local service.
        with socket.socket() as probe:
            # Like uvicorn itself: TIME_WAIT leftovers from a just-stopped server
            # must not count as "port in use"; a live listener still does.
            if os.name != "nt":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", 8765))
            except OSError:
                print("8765 portu başka bir uygulamada kullanılıyor. Sunucu başlatılmadı.", file=sys.stderr)
                return 1
        logs = STATE / "logs"
        logs.mkdir(exist_ok=True)
        log_path = logs / "server.log"
        if log_path.exists() and log_path.stat().st_size > 5 * 1024 * 1024:
            log_path.replace(logs / "server.previous.log")
        with log_path.open("ab") as output:
            process = subprocess.Popen(
                [str(PYTHON), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8765", "--app-dir", str(ROOT)],
                cwd=ROOT, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                start_new_session=os.name != "nt", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
        PID.write_text(str(process.pid))
        for _ in range(200):
            if healthy():
                break
            if process.poll() is not None:
                break
            time.sleep(0.1)
        else:
            print(f"Sunucu zamanında yanıt vermedi. Günlük: {log_path}", file=sys.stderr)
            return 1
        if not healthy():
            print(f"Sunucu başlatılamadı. Günlük: {log_path}", file=sys.stderr)
            return 1
    if os.name != 'nt':
        fcntl.flock(lock, fcntl.LOCK_UN)
    try:
        from tools.cleanup_legacy import cleanup
        cleanup(ROOT.parent, after_restart=True)
    except OSError:
        pass
    print(f"MultiTool hazır: {URL}")
    if not args.no_browser:
        open_window(args.job, args.view)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
