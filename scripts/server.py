"""Servidor web local minimo (HTTP + SSE + streaming direto para E:\\) em Python padrao."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

# Garante import relativo a E:\BebezaoCUTS mesmo rodando direto via `py scripts/server.py`
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.config import (
    AUDIO_EXTENSIONS,
    CPU_COUNT,
    DEFAULT_THREADS,
    DIRS,
    FONT_EXTENSIONS,
    IMAGE_EXTENSIONS,
    QUALITY_PRESETS,
    SUBTITLE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    ensure_directories_and_env,
)
from scripts.process_utils import cleanup_temp_dir
from scripts.render_engine import RenderJobState, run_render_pipeline

JOBS: dict[str, RenderJobState] = {}
JOBS_LOCK = threading.Lock()
JOB_CONDITIONS: dict[str, threading.Condition] = {}


def _list_files(base_dir: Path, allowed_exts: set[str]) -> list[str]:
    if not base_dir.exists():
        return []
    items: list[str] = []
    for p in sorted(base_dir.rglob("*")):
        if p.is_file() and p.suffix.lower() in allowed_exts:
            items.append(p.relative_to(base_dir).as_posix())
    return items


def _safe_filename(name: str) -> str:
    base = Path(name).name
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base).strip()
    return cleaned or f"arquivo_{uuid.uuid4().hex[:6]}"


def _notify_job(job_id: str) -> None:
    cond = JOB_CONDITIONS.get(job_id)
    if cond:
        with cond:
            cond.notify_all()


def _user_presets_path() -> Path:
    return DIRS["base"] / "presets.json"


def _load_user_presets() -> dict[str, Any]:
    p = _user_presets_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_user_presets(data: dict[str, Any]) -> None:
    _user_presets_path().write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


class StudioHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # Mantem console limpo
        pass

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, content_type: str | None = None) -> None:
        if not path.exists() or not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Arquivo nao encontrado")
            return
        size = path.stat().st_size
        ctype = content_type or mimetypes.guess_type(str(path))[0] or "application/octet-stream"

        range_hdr = self.headers.get("Range")
        if range_hdr and range_hdr.startswith("bytes="):
            spec = range_hdr.split("=", 1)[1].split(",")[0].strip()
            parts = spec.split("-", 1)
            start = int(parts[0]) if parts[0] else 0
            end = int(parts[1]) if len(parts) > 1 and parts[1] else size - 1
            start = max(0, min(start, size - 1))
            end = max(start, min(end, size - 1))
            length = end - start + 1

            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(length))
            self.end_headers()

            with path.open("rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            return

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with path.open("rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/" or path == "/index.html":
            self._send_file(DIRS["ui"] / "index.html", "text/html; charset=utf-8")
            return
        if path == "/styles.css":
            self._send_file(DIRS["ui"] / "styles.css", "text/css; charset=utf-8")
            return
        if path == "/app.js":
            self._send_file(DIRS["ui"] / "app.js", "application/javascript; charset=utf-8")
            return
        if path.startswith("/renders/"):
            rel = urllib.parse.unquote(path[len("/renders/") :])
            target = (DIRS["renders"] / rel).resolve()
            if DIRS["renders"].resolve() not in target.parents:
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            self._send_file(target, "video/mp4")
            return

        if path == "/api/library":
            usage = shutil.disk_usage(DIRS["base"])
            renders = sorted(
                (p for p in DIRS["renders"].glob("*.mp4") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:15]
            self._send_json(
                {
                    "base_dir": str(DIRS["base"]),
                    "temp_dir": str(DIRS["temp"]),
                    "cache_dir": str(DIRS["cache"]),
                    "disk_free_gb": round(usage.free / (1024**3), 1),
                    "cpu_count": CPU_COUNT,
                    "default_threads": DEFAULT_THREADS,
                    "presets": QUALITY_PRESETS,
                    "user_presets": _load_user_presets(),
                    "audios": _list_files(DIRS["musicas"], AUDIO_EXTENSIONS),
                    "srts": _list_files(DIRS["musicas"], SUBTITLE_EXTENSIONS),
                    "raw_videos": _list_files(DIRS["brutos"], VIDEO_EXTENSIONS),
                    "covers": _list_files(DIRS["assets"], IMAGE_EXTENSIONS),
                    "fonts": _list_files(DIRS["assets"], FONT_EXTENSIONS),
                    "renders": [
                        {
                            "name": p.name,
                            "url": f"/renders/{urllib.parse.quote(p.name)}",
                            "size_mb": round(p.stat().st_size / (1024**2), 2),
                        }
                        for p in renders
                    ],
                }
            )
            return

        if path.startswith("/api/jobs/") and path.endswith("/events"):
            job_id = path[len("/api/jobs/") : -len("/events")].strip("/")
            with JOBS_LOCK:
                state = JOBS.get(job_id)
                cond = JOB_CONDITIONS.get(job_id)
            if not state or not cond:
                self._send_json({"error": "Job nao encontrado"}, status=404)
                return

            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

            last_sent = ""
            try:
                while True:
                    payload_str = json.dumps(state.to_dict(), ensure_ascii=False)
                    if payload_str != last_sent:
                        self.wfile.write(f"data: {payload_str}\n\n".encode("utf-8"))
                        self.wfile.flush()
                        last_sent = payload_str
                    if state.status in ("done", "error", "cancelled"):
                        break
                    with cond:
                        cond.wait(timeout=0.5)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            return

        if path.startswith("/api/jobs/"):
            job_id = path[len("/api/jobs/") :].strip("/")
            with JOBS_LOCK:
                state = JOBS.get(job_id)
            if not state:
                self._send_json({"error": "Job nao encontrado"}, status=404)
                return
            self._send_json(state.to_dict())
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/upload":
            qs = urllib.parse.parse_qs(parsed.query)
            folder = (qs.get("folder", [""])[0] or "").strip()
            raw_name = qs.get("filename", [""])[0] or "upload.bin"
            if folder not in ("musicas", "brutos", "assets"):
                self._send_json({"error": "Pasta invalida"}, status=400)
                return
            safe_name = _safe_filename(raw_name)
            dest = DIRS[folder] / safe_name
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                self._send_json({"error": "Arquivo vazio"}, status=400)
                return
            remaining = length
            with dest.open("wb") as f:
                while remaining > 0:
                    chunk = self.rfile.read(min(131072, remaining))
                    if not chunk:
                        break
                    f.write(chunk)
                    remaining -= len(chunk)
            self._send_json({"ok": True, "filename": safe_name, "folder": folder})
            return

        if path == "/api/render":
            try:
                params = self._read_json_body()
            except json.JSONDecodeError:
                self._send_json({"error": "JSON invalido"}, status=400)
                return

            job_id = uuid.uuid4().hex[:10]
            state = RenderJobState(job_id=job_id)
            cond = threading.Condition()
            with JOBS_LOCK:
                JOBS[job_id] = state
                JOB_CONDITIONS[job_id] = cond

            def _worker() -> None:
                try:
                    run_render_pipeline(params, state, on_update=lambda _s: _notify_job(job_id))
                except Exception:
                    pass
                finally:
                    _notify_job(job_id)

            threading.Thread(target=_worker, daemon=True).start()
            self._send_json({"job_id": job_id}, status=202)
            return

        if path.startswith("/api/jobs/") and path.endswith("/cancel"):
            job_id = path[len("/api/jobs/") : -len("/cancel")].strip("/")
            with JOBS_LOCK:
                state = JOBS.get(job_id)
            if not state:
                self._send_json({"error": "Job nao encontrado"}, status=404)
                return
            state.cancel_requested = True
            state.add_log("Solicitacao de cancelamento recebida...")
            _notify_job(job_id)
            self._send_json({"ok": True})
            return

        if path == "/api/open-renders":
            if os.name == "nt":
                subprocess.Popen(["explorer", str(DIRS["renders"])])
            self._send_json({"ok": True})
            return

        if path == "/api/clear-cache":
            for folder_key in ("cache_scenes", "cache_audio"):
                folder = DIRS[folder_key]
                if folder.exists():
                    for item in folder.iterdir():
                        if item.is_file():
                            item.unlink(missing_ok=True)
            cleanup_temp_dir()
            self._send_json({"ok": True})
            return

        if path == "/api/user-presets":
            try:
                body = self._read_json_body()
            except json.JSONDecodeError:
                self._send_json({"error": "JSON invalido"}, status=400)
                return
            name = str(body.get("name") or "").strip()
            settings = body.get("settings")
            if not name or not isinstance(settings, dict):
                self._send_json({"error": "Informe nome e configuracoes do preset"}, status=400)
                return
            all_presets = _load_user_presets()
            all_presets[name] = settings
            _save_user_presets(all_presets)
            self._send_json({"ok": True, "user_presets": all_presets})
            return

        if path == "/api/user-presets/delete":
            try:
                body = self._read_json_body()
            except json.JSONDecodeError:
                self._send_json({"error": "JSON invalido"}, status=400)
                return
            name = str(body.get("name") or "").strip()
            all_presets = _load_user_presets()
            if name in all_presets:
                del all_presets[name]
                _save_user_presets(all_presets)
            self._send_json({"ok": True, "user_presets": all_presets})
            return

        self.send_error(HTTPStatus.NOT_FOUND)


class StudioHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = False


def _stop_previous_server() -> None:
    """Encerra instancia anterior do server.py para evitar processo antigo segurando a porta 8765."""
    pid_file = DIRS["cache"] / "server.pid"
    if pid_file.exists():
        try:
            old_pid = int(pid_file.read_text(encoding="utf-8").strip())
            if old_pid > 0 and old_pid != os.getpid():
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(old_pid)],
                        capture_output=True,
                        check=False,
                    )
                else:
                    os.kill(old_pid, 15)
                time.sleep(0.4)
        except (ValueError, OSError):
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="BebezaoCUTS - Servidor Local")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    ensure_directories_and_env()
    cleanup_temp_dir()
    _stop_previous_server()

    pid_file = DIRS["cache"] / "server.pid"
    pid_file.write_text(str(os.getpid()), encoding="utf-8")

    server = StudioHTTPServer((args.host, args.port), StudioHandler)
    print(f"BebezaoCUTS rodando em http://{args.host}:{args.port} (PID {os.getpid()})")
    print(f"Raiz: {DIRS['base']} | TEMP/Cache isolados em E:\\")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nEncerrando servidor...")
    finally:
        server.server_close()
        pid_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
