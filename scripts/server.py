"""Servidor web local minimo (HTTP + SSE + streaming Range) em Python padrao.

Dados ficam na pasta de dados (BEBEZAO_DATA_DIR ou raiz do projeto);
nada aqui assume disco/letra fixa.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import inspect
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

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
    MAX_FPS,
    MAX_UPLOAD_BYTES,
    QUALITY_PRESETS,
    SUBTITLE_EXTENSIONS,
    UPLOAD_EXTENSIONS,
    VIDEO_EXTENSIONS,
    clamp_fps,
    ensure_directories_and_env,
)
from scripts.media_analyzer import load_video_exclusions, probe_media, save_video_exclusions
from scripts.pro_timeline import normalize_pro_timeline, pro_summary
from scripts.process_utils import cleanup_temp_dir, resolve_ffmpeg_binaries
from scripts.render_engine import RenderJobState, generate_auto_project, run_render_pipeline
from scripts.whisper_external import transcribe_external, whisper_info

try:  # scripts/extras.py (port Bebezão): opcional, server sobe sem ele.
    from scripts import extras as _extras
except Exception:  # noqa: BLE001 - qualquer erro de import vira fallback honesto
    _extras = None  # type: ignore[assignment]

JOBS: dict[str, RenderJobState] = {}
JOBS_LOCK = threading.Lock()
JOB_CONDITIONS: dict[str, threading.Condition] = {}
INSTANCE_ID = uuid.uuid4().hex
APP_VERSION = "1.6-dev"

# Fila de render: um por vez (CPU/ffmpeg nao brigam), resto espera.
RENDER_QUEUE: deque[tuple[str, dict[str, Any]]] = deque()
RENDER_QUEUE_COND = threading.Condition()
_RENDER_WORKER_STARTED = False
# Indirecao p/ teste poder trocar o pipeline sem renderizar de verdade.
RENDER_RUNNER = run_render_pipeline


def _refresh_queue_positions() -> None:
    for pos, (job_id, _params) in enumerate(RENDER_QUEUE, 1):
        state = JOBS.get(job_id)
        if state:
            state.queue_position = pos


def _render_worker() -> None:
    while True:
        with RENDER_QUEUE_COND:
            while not RENDER_QUEUE:
                RENDER_QUEUE_COND.wait()
            job_id, params = RENDER_QUEUE.popleft()
            _refresh_queue_positions()
        with JOBS_LOCK:
            state = JOBS.get(job_id)
        if state is None:
            continue
        state.queue_position = 0
        if state.cancel_requested:
            state.status = "cancelled"
            state.stage = "Cancelado na fila"
            _notify_job(job_id)
            continue
        try:
            RENDER_RUNNER(params, state, on_update=lambda _s: _notify_job(job_id))
        except Exception:
            pass  # estado ja carrega o erro
        finally:
            _notify_job(job_id)


def enqueue_render(params: dict[str, Any]) -> RenderJobState:
    global _RENDER_WORKER_STARTED
    job_id = uuid.uuid4().hex[:10]
    state = RenderJobState(
        job_id=job_id,
        project_name=str(params.get("project_name") or "sem nome")[:80],
    )
    cond = threading.Condition()
    with JOBS_LOCK:
        JOBS[job_id] = state
        JOB_CONDITIONS[job_id] = cond
    with RENDER_QUEUE_COND:
        RENDER_QUEUE.append((job_id, params))
        _refresh_queue_positions()
        if not _RENDER_WORKER_STARTED:
            _RENDER_WORKER_STARTED = True
            threading.Thread(target=_render_worker, daemon=True, name="render-queue").start()
        RENDER_QUEUE_COND.notify()
    if state.queue_position > 1:
        state.stage = f"Na fila (posicao {state.queue_position})"
    return state

# Estado do import do YouTube (um por vez, em thread).
YT_LOCK = threading.Lock()
YT_STATE: dict[str, Any] = {
    "status": "idle",  # idle | running | done | error
    "kind": None,
    "url": None,
    "progress": 0.0,
    "message": "",
    "file": None,
    "error": None,
}
# Cache leve em RAM para metadados ffprobe (evita re-probing repetido na UI)
PROBE_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
PROBE_CACHE_LOCK = threading.Lock()


def _cached_probe(video_path: Path) -> dict[str, Any]:
    st = video_path.stat()
    key = (str(video_path), st.st_size, st.st_mtime_ns)
    with PROBE_CACHE_LOCK:
        hit = PROBE_CACHE.get(key)
    if hit is not None:
        return hit
    meta = probe_media(video_path)
    with PROBE_CACHE_LOCK:
        PROBE_CACHE[key] = meta
    return meta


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


def _slugify_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", name.strip()).strip("._-")
    return cleaned or f"item_{uuid.uuid4().hex[:6]}"


def _migrate_legacy_presets_file() -> None:
    legacy = DIRS["base"] / "presets.json"
    if not legacy.exists():
        return
    try:
        data = json.loads(legacy.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            DIRS["presets"].mkdir(parents=True, exist_ok=True)
            for name, settings in data.items():
                if isinstance(settings, dict):
                    _save_single_preset_file(str(name), settings)
        legacy.unlink(missing_ok=True)
    except (OSError, json.JSONDecodeError):
        pass


def _preset_file_path(name: str) -> Path:
    return DIRS["presets"] / f"{_slugify_name(name)}.json"


def _save_single_preset_file(name: str, settings: dict[str, Any]) -> Path:
    DIRS["presets"].mkdir(parents=True, exist_ok=True)
    target = _preset_file_path(name)
    payload = {
        "name": name,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "settings": settings,
    }
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def _load_user_presets() -> dict[str, Any]:
    DIRS["presets"].mkdir(parents=True, exist_ok=True)
    _migrate_legacy_presets_file()
    out: dict[str, Any] = {}
    for p in sorted(DIRS["presets"].glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "settings" in data:
                name = str(data.get("name") or p.stem)
                out[name] = data["settings"]
            # sem "settings" = preset de estilo versionado (noticia-limpa etc.), nao preset do usuario
        except (OSError, json.JSONDecodeError):
            continue
    return out


def _delete_single_preset_file(name: str) -> None:
    DIRS["presets"].mkdir(parents=True, exist_ok=True)
    target = _preset_file_path(name)
    if target.exists():
        target.unlink(missing_ok=True)
        return
    for p in DIRS["presets"].glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "settings" in data and data.get("name") == name:
                p.unlink(missing_ok=True)
                break
        except (OSError, json.JSONDecodeError):
            pass


def _resolve_raw_video(rel: str) -> Optional[Path]:
    if not rel:
        return None
    target = (DIRS["brutos"] / rel).resolve()
    brutos_root = DIRS["brutos"].resolve()
    if target != brutos_root and brutos_root not in target.parents:
        return None
    if not target.exists() or not target.is_file():
        return None
    return target


def _pro_thumb(source_rel: str, t: float) -> Path | None:
    """Frame JPEG de um bruto em t segundos (preview/miniatura do Manual).

    Cache em temp/pro-thumbs por (arquivo, mtime, t arredondado a 0,5s).
    None se o bruto não existir ou o ffmpeg falhar — a UI cai no preto
    honesto com aviso, sem inventar imagem.
    """
    target = _resolve_raw_video(source_rel)
    if target is None:
        return None
    t = max(0.0, min(float(t or 0), 86400.0))
    bucket = round(t * 2) / 2
    key = hashlib.sha256(
        f"{target}|{target.stat().st_mtime_ns}|{bucket}".encode()).hexdigest()[:24]
    cache_dir = DIRS["temp"] / "pro-thumbs"
    cache_dir.mkdir(parents=True, exist_ok=True)
    out = cache_dir / f"{key}.jpg"
    if out.is_file() and out.stat().st_size > 0:
        return out
    ffmpeg_bin, _ = resolve_ffmpeg_binaries()
    if not ffmpeg_bin:
        return None
    tmp = out.with_suffix(".tmp.jpg")
    try:
        proc = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-loglevel", "error",
             "-ss", f"{bucket:.2f}", "-i", str(target),
             "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "4",
             "-y", str(tmp)],
            capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        return None
    tmp.replace(out)
    return out

def _extras_fn(name: str):
    return getattr(_extras, name, None) if _extras is not None else None


def _call_filtered(fn, **kwargs):
    """Chama fn passando so os kwargs que a assinatura aceita (extras evolui)."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(**kwargs)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        return fn(**kwargs)
    return fn(**{k: v for k, v in kwargs.items() if k in sig.parameters})


def _safe_join(base: Path, rel: str) -> Path | None:
    """Resolve rel dentro de base; None se escapar (path traversal)."""
    if not rel:
        return None
    target = (base / rel).resolve()
    base_r = base.resolve()
    if target != base_r and base_r not in target.parents:
        return None
    return target


def _load_style_presets() -> list[dict[str, Any]]:
    """Style presets de presets/*.json via extras; fallback local minimo."""
    fn = _extras_fn("load_style_presets")
    if fn is not None:
        try:
            data = fn(DIRS["presets"])
        except TypeError:
            data = fn(str(DIRS["presets"]))
        if isinstance(data, dict):
            out = []
            for key, val in data.items():
                if isinstance(val, dict):
                    out.append({"id": str(val.get("id") or key), **val})
            return out
        if isinstance(data, list):
            return [p for p in data if isinstance(p, dict)]
        return []
    presets: list[dict[str, Any]] = []
    if DIRS["presets"].exists():
        for p in sorted(DIRS["presets"].glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(data, dict):
                presets.append({"id": p.stem, **data})
    return presets


def _fmt_srt_time(sec: float) -> str:
    sec = max(0.0, float(sec))
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _normalize_cues(raw: Any) -> list[dict[str, Any]]:
    cues: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return cues
    for item in raw:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        try:
            start = max(0.0, float(item.get("start", 0.0)))
            end = float(item.get("end", start + 1.0))
        except (TypeError, ValueError):
            continue
        cues.append({"start": round(start, 3), "end": round(max(end, start + 0.1), 3), "text": text})
    cues.sort(key=lambda c: c["start"])
    return cues


def _cues_to_srt(cues: list[dict[str, Any]]) -> str:
    fn = _extras_fn("cues_to_srt")
    if fn is not None:
        result = fn(cues)
        if isinstance(result, str) and result.strip():
            return result if result.endswith("\n") else result + "\n"
    blocks = [
        f"{i}\n{_fmt_srt_time(c['start'])} --> {_fmt_srt_time(c['end'])}\n{c['text']}"
        for i, c in enumerate(cues, 1)
    ]
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def _whisper_backend() -> str | None:
    return whisper_info()["backend"]


def _binary_info(env_var: str, resolved: str) -> dict[str, Any]:
    """ffmpeg/ffprobe resolvido de verdade (env embutido > PATH)."""
    env_val = os.environ.get(env_var)
    path = Path(resolved)
    exists = path.is_file() if ("/" in resolved or "\\" in resolved) else shutil.which(resolved) is not None
    return {
        "ok": bool(exists),
        "path": str(path) if exists else None,
        "source": "env" if env_val else ("path" if exists else None),
    }


def _transcribe_words(audio_path: Path, language: str | None, prompt: str, model: str) -> list[dict[str, Any]]:
    """Palavras com timestamp: Whisper interno ou do Python do sistema."""
    info = whisper_info()
    backend = info["backend"]
    if backend is None:
        raise RuntimeError("whisper-absent")
    if info["source"] == "external":
        return transcribe_external(info["python"], audio_path, language, prompt, model)
    words: list[dict[str, Any]] = []
    if backend == "faster-whisper":
        from faster_whisper import WhisperModel

        m = WhisperModel(model or "tiny", device="cpu", compute_type="int8")
        segments, _info = m.transcribe(
            str(audio_path),
            language=language or None,
            word_timestamps=True,
            vad_filter=not prompt,
            initial_prompt=prompt[:800] or None,
        )
        for seg in segments:
            for w in getattr(seg, "words", None) or []:
                words.append({"start": round(float(w.start), 3), "end": round(float(w.end), 3), "text": w.word})
            if not getattr(seg, "words", None) and seg.text.strip():
                words.append({"start": round(float(seg.start), 3), "end": round(float(seg.end), 3), "text": seg.text.strip()})
        return words
    import whisper as openai_whisper

    m = openai_whisper.load_model(model or "tiny", device="cpu")
    result = m.transcribe(
        str(audio_path), language=language or None, word_timestamps=True, initial_prompt=prompt[:800] or None
    )
    for seg in result.get("segments", []):
        seg_words = seg.get("words") or []
        for w in seg_words:
            words.append({"start": round(float(w["start"]), 3), "end": round(float(w["end"]), 3), "text": w["word"]})
        if not seg_words and str(seg.get("text", "")).strip():
            words.append(
                {"start": round(float(seg["start"]), 3), "end": round(float(seg["end"]), 3), "text": seg["text"].strip()}
            )
    return words


class StudioHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "no-referrer")

    def send_error(self, code, message=None, explain=None) -> None:  # type: ignore[override]
        body = json.dumps({"error": message or self.responses.get(code, ("Erro",))[0]}, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._security_headers()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, content_type: str | None = None, download_name: str | None = None) -> None:
        if not path.exists() or not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Arquivo nao encontrado")
            return
        size = path.stat().st_size
        ctype = content_type or mimetypes.guess_type(str(path))[0] or "application/octet-stream"

        range_hdr = self.headers.get("Range")
        if range_hdr and range_hdr.startswith("bytes="):
            spec = range_hdr.split("=", 1)[1].split(",")[0].strip()
            parts = spec.split("-", 1)
            try:
                if not parts[0] and len(parts) > 1 and parts[1]:
                    # Range de sufixo: bytes=-500 = ultimos 500 bytes.
                    start = max(0, size - int(parts[1]))
                    end = size - 1
                else:
                    start = int(parts[0]) if parts[0] else 0
                    end = int(parts[1]) if len(parts) > 1 and parts[1] else size - 1
            except ValueError:
                self.send_error(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, "Range invalido")
                return
            if size == 0 or start >= size or end < start:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self._security_headers()
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start = max(0, min(start, size - 1))
            end = max(start, min(end, size - 1))
            length = end - start + 1

            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self._security_headers()
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(length))
            self.end_headers()

            try:
                with path.open("rb") as f:
                    f.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = f.read(min(131072, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            return

        self.send_response(HTTPStatus.OK)
        self._security_headers()
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(size))
        if download_name:
            safe = _safe_filename(download_name)
            self.send_header("Content-Disposition", f'attachment; filename="{safe}"')
        self.end_headers()
        try:
            with path.open("rb") as f:
                while True:
                    chunk = f.read(131072)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 10 * 1024**2:
            raise ValueError("Corpo JSON grande demais (max 10 MiB)")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON precisa ser um objeto")
        return data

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
        if path == "/logo-bebezao-cuts.png":
            self._send_file(DIRS["ui"] / "logo-bebezao-cuts.png", "image/png")
            return
        if path.startswith("/fonts/"):
            rel = urllib.parse.unquote(path[len("/fonts/"):])
            target = (DIRS["ui"] / "fonts" / rel).resolve()
            if (DIRS["ui"] / "fonts").resolve() not in target.parents:
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            self._send_file(target)
            return
        if path.startswith("/renders/"):
            rel = urllib.parse.unquote(path[len("/renders/") :])
            target = (DIRS["renders"] / rel).resolve()
            if DIRS["renders"].resolve() not in target.parents:
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            self._send_file(target, "video/mp4")
            return
        if path.startswith("/brutos/"):
            rel = urllib.parse.unquote(path[len("/brutos/") :])
            target = _resolve_raw_video(rel)
            if not target:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            self._send_file(target)
            return

        if path == "/api/pro/thumb":
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                t = float(qs.get("t", ["0"])[0] or 0)
            except ValueError:
                t = 0.0
            thumb = _pro_thumb(qs.get("source", [""])[0], t)
            if thumb is None:
                self._send_json({"error": "frame nao disponivel"}, status=404)
                return
            self._send_file(thumb, "image/jpeg")
            return

        if path == "/api/health":
            ffmpeg_bin, ffprobe_bin = resolve_ffmpeg_binaries()
            ffmpeg_info = _binary_info("FFMPEG_BIN", ffmpeg_bin)
            ffprobe_info = _binary_info("FFPROBE_BIN", ffprobe_bin)
            whisper = whisper_info()
            self._send_json(
                {
                    "ok": True,
                    "status": "ok",
                    "app": "bebezao-cuts",
                    "version": APP_VERSION,
                    "instance_id": INSTANCE_ID,
                    "pid": os.getpid(),
                    "port": self.server.server_address[1],
                    "base_dir": str(DIRS["base"]),
                    "data_dir": str(DIRS["base"]),
                    "ffmpeg": ffmpeg_info["ok"],
                    "ffprobe": ffprobe_info["ok"],
                    "ffmpeg_detail": ffmpeg_info,
                    "ffprobe_detail": ffprobe_info,
                    "extras": _extras is not None,
                    "whisper": whisper["backend"],
                    "whisper_detail": whisper,
                    "yt_dlp": importlib.util.find_spec("yt_dlp") is not None,
                    "style_presets": len(_load_style_presets()),
                    "queue": len(RENDER_QUEUE),
                    "max_fps": MAX_FPS,
                    "max_upload_bytes": MAX_UPLOAD_BYTES,
                }
            )
            return

        if path == "/api/render/queue":
            with JOBS_LOCK:
                jobs = sorted(JOBS.values(), key=lambda s: s.started_at, reverse=True)[:30]
            self._send_json(
                {
                    "ok": True,
                    "jobs": [
                        {
                            "job_id": s.job_id,
                            "project_name": s.project_name,
                            "status": s.status,
                            "stage": s.stage,
                            "progress": round(s.progress, 1),
                            "queue_position": s.queue_position,
                            "output_url": s.output_url,
                            "error": s.error,
                        }
                        for s in jobs
                    ],
                }
            )
            return

        if path == "/api/style-presets":
            self._send_json({"ok": True, "presets": _load_style_presets()})
            return

        if path == "/api/youtube/status":
            with YT_LOCK:
                self._send_json({"ok": True, **YT_STATE})
            return

        if path == "/api/subtitles/export":
            qs = urllib.parse.parse_qs(parsed.query)
            rel = (qs.get("file", [""])[0] or "").strip()
            target = _safe_join(DIRS["musicas"], rel)
            if target is None or target.suffix.lower() not in SUBTITLE_EXTENSIONS or not target.is_file():
                self._send_json({"error": "Legenda nao encontrada em musicas/"}, status=404)
                return
            self._send_file(target, "text/plain; charset=utf-8", download_name=target.name)
            return

        if path == "/api/library":
            usage = shutil.disk_usage(DIRS["base"])
            renders = sorted(
                (p for p in DIRS["renders"].glob("*.mp4") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:15]
            raw_list = _list_files(DIRS["brutos"], VIDEO_EXTENSIONS)
            exclusions_counts: dict[str, int] = {}
            for rel in raw_list:
                vpath = _resolve_raw_video(rel)
                if vpath:
                    ex_data = load_video_exclusions(vpath)
                    exclusions_counts[rel] = len(ex_data.get("ranges") or [])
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
                    "style_presets": _load_style_presets(),
                    "max_fps": MAX_FPS,
                    "audios": _list_files(DIRS["musicas"], AUDIO_EXTENSIONS),
                    "srts": _list_files(DIRS["musicas"], SUBTITLE_EXTENSIONS),
                    "subtitles": _list_files(DIRS["musicas"], SUBTITLE_EXTENSIONS),
                    "exclusions_counts": exclusions_counts,
                    "raw_videos": raw_list,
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

        if path == "/api/raw-timeline":
            qs = urllib.parse.parse_qs(parsed.query)
            rel = urllib.parse.unquote((qs.get("video", [""])[0] or "").strip())
            vpath = _resolve_raw_video(rel)
            if not vpath:
                self._send_json({"error": "Video bruto nao encontrado"}, status=404)
                return
            meta = _cached_probe(vpath)
            fps = float(meta.get("fps") or 24.0)
            duration = float(meta.get("duration") or 0.0)
            total_frames = max(1, int(round(duration * fps)))
            ex_data = load_video_exclusions(vpath)
            self._send_json(
                {
                    "video": rel,
                    "video_url": f"/brutos/{urllib.parse.quote(rel)}",
                    "duration": round(duration, 4),
                    "fps": round(fps, 3),
                    "total_frames": total_frames,
                    "width": meta.get("width", 0),
                    "height": meta.get("height", 0),
                    "exclusions": ex_data.get("ranges") or [],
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
            self._security_headers()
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
            ext = Path(safe_name).suffix.lower()
            if ext not in UPLOAD_EXTENSIONS[folder]:
                allowed = ", ".join(sorted(UPLOAD_EXTENSIONS[folder]))
                self._send_json(
                    {"error": f"Extensao '{ext or '(sem extensao)'}' nao permitida em {folder}/. Permitidas: {allowed}"},
                    status=415,
                )
                return
            dest_dir = DIRS["assets_fonts"] if (folder == "assets" and Path(safe_name).suffix.lower() in FONT_EXTENSIONS) else DIRS[folder]
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / safe_name
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                self._send_json({"error": "Arquivo vazio"}, status=400)
                return
            if length > MAX_UPLOAD_BYTES:
                self._send_json({"error": "Arquivo acima do teto de 2 GiB"}, status=413)
                return
            remaining = length
            written = 0
            try:
                with dest.open("wb") as f:
                    while remaining > 0:
                        chunk = self.rfile.read(min(131072, remaining))
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > MAX_UPLOAD_BYTES:  # defesa se o header mentir
                            raise ValueError("Arquivo acima do teto de 2 GiB")
                        f.write(chunk)
                        remaining -= len(chunk)
            except ValueError as exc:
                dest.unlink(missing_ok=True)
                self._send_json({"error": str(exc)}, status=413)
                return
            if written != length:
                dest.unlink(missing_ok=True)
                self._send_json({"error": "Upload incompleto"}, status=400)
                return
            self._send_json({"ok": True, "filename": safe_name, "folder": folder, "size": written})
            return

        if path == "/api/render":
            try:
                params = self._read_json_body()
            except (json.JSONDecodeError, ValueError):
                self._send_json({"error": "JSON invalido"}, status=400)
                return

            try:
                normalize_pro_timeline(params.get("pro_timeline"))
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=400)
                return
            state = enqueue_render(params)
            self._send_json(
                {"job_id": state.job_id, "queue_position": state.queue_position},
                status=202,
            )
            return

        if path.startswith("/api/jobs/") and path.endswith("/cancel"):
            job_id = path[len("/api/jobs/") : -len("/cancel")].strip("/")
            with JOBS_LOCK:
                state = JOBS.get(job_id)
            if not state:
                self._send_json({"error": "Job nao encontrado"}, status=404)
                return
            state.cancel_requested = True
            with RENDER_QUEUE_COND:
                kept = [(j, p) for j, p in RENDER_QUEUE if j != job_id]
                if len(kept) != len(RENDER_QUEUE):
                    RENDER_QUEUE.clear()
                    RENDER_QUEUE.extend(kept)
                    _refresh_queue_positions()
                    state.status = "cancelled"
                    state.stage = "Cancelado na fila"
                    state.queue_position = 0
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
            with PROBE_CACHE_LOCK:
                PROBE_CACHE.clear()
            cleanup_temp_dir()
            self._send_json({"ok": True})
            return

        if path == "/api/exclusions":
            try:
                body = self._read_json_body()
            except json.JSONDecodeError:
                self._send_json({"error": "JSON invalido"}, status=400)
                return
            rel = str(body.get("video") or "").strip()
            vpath = _resolve_raw_video(rel)
            if not vpath:
                self._send_json({"error": "Video bruto nao encontrado"}, status=404)
                return
            meta = _cached_probe(vpath)
            fps = float(body.get("fps") or meta.get("fps") or 24.0)
            duration = float(body.get("duration") or meta.get("duration") or 0.0)
            total_frames = int(body.get("total_frames") or max(1, int(round(duration * fps))))
            ranges = body.get("ranges") or []
            saved_path = save_video_exclusions(
                video_path=vpath,
                ranges=ranges,
                fps=fps,
                total_frames=total_frames,
                duration=duration,
            )
            updated = load_video_exclusions(vpath)
            self._send_json({"ok": True, "file": saved_path.name, "exclusions": updated.get("ranges") or []})
            return

        if path == "/api/user-presets":
            try:
                body = self._read_json_body()
            except (json.JSONDecodeError, ValueError):
                self._send_json({"error": "JSON invalido"}, status=400)
                return
            name = str(body.get("name") or "").strip()
            settings = body.get("settings")
            if not name or not isinstance(settings, dict):
                self._send_json({"error": "Informe nome e configuracoes do preset"}, status=400)
                return
            saved_file = _save_single_preset_file(name, settings)
            self._send_json({"ok": True, "file": saved_file.name, "user_presets": _load_user_presets()})
            return

        if path == "/api/user-presets/delete":
            try:
                body = self._read_json_body()
            except (json.JSONDecodeError, ValueError):
                self._send_json({"error": "JSON invalido"}, status=400)
                return
            name = str(body.get("name") or "").strip()
            if name:
                _delete_single_preset_file(name)
            self._send_json({"ok": True, "user_presets": _load_user_presets()})
            return

        if path == "/api/project/from-auto":
            # Automático -> projeto editável do Manual (sem renderizar):
            # mesmos parâmetros, timeline gerada pelo planejamento real.
            try:
                body = self._read_json_body()
            except (json.JSONDecodeError, ValueError):
                self._send_json({"error": "JSON invalido"}, status=400)
                return
            params = body.get("params") if isinstance(body.get("params"), dict) else body
            try:
                result = generate_auto_project(params)
            except (ValueError, FileNotFoundError) as exc:
                self._send_json({"error": str(exc)}, status=400)
                return
            except Exception as exc:  # noqa: BLE001
                self._send_json(
                    {"error": f"Nao deu p/ gerar o projeto: {exc}"}, status=500)
                return
            self._send_json(result)
            return

        if path == "/api/pro/validate":
            try:
                body = self._read_json_body()
                pro = normalize_pro_timeline(body.get("pro_timeline", body))
            except (json.JSONDecodeError, ValueError) as exc:
                self._send_json({"error": str(exc) or "Timeline Pro invalida"}, status=400)
                return
            self._send_json({"ok": True, "summary": pro_summary(pro), "pro_timeline": pro})
            return

        if path == "/api/lyrics/sync":
            self._post_lyrics_sync()
            return
        if path == "/api/subtitles/save":
            self._post_subtitles_save()
            return
        if path == "/api/youtube/import":
            self._post_youtube_import()
            return
        if path == "/api/render/plan":
            self._post_render_plan()
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    # --- Port Bebezão: letra/whisper, legendas, YouTube, plano de render ---

    def _post_lyrics_sync(self) -> None:
        try:
            body = self._read_json_body()
        except (json.JSONDecodeError, ValueError):
            self._send_json({"error": "JSON invalido"}, status=400)
            return
        text = str(body.get("text") or body.get("lyrics") or "").strip()
        audio_rel = str(body.get("audio_file") or "").strip()
        language = str(body.get("language") or "").strip() or None
        model = str(body.get("model") or "tiny").strip() or "tiny"
        if not text:
            self._send_json({"error": "Cole a letra (text) primeiro"}, status=400)
            return
        audio_path = _safe_join(DIRS["musicas"], audio_rel)
        if audio_path is None or not audio_path.is_file():
            self._send_json({"error": "Audio nao encontrado em musicas/"}, status=404)
            return
        if _whisper_backend() is None:
            self._send_json(
                {
                    "error": "Whisper nao encontrado neste PC (nem no executavel, nem no Python "
                    "do sistema). Instale com: pip install faster-whisper e tente de novo. "
                    "Nada foi gerado."
                },
                status=501,
            )
            return
        try:
            words = _transcribe_words(audio_path, language, text, model)
        except Exception as exc:  # noqa: BLE001
            self._send_json({"error": f"Whisper falhou: {exc}"}, status=500)
            return
        if not words:
            self._send_json({"error": "Whisper nao achou palavras no audio"}, status=422)
            return
        parse_fn = _extras_fn("parse_lyrics_input")
        lines = parse_fn(text) if parse_fn else [ln.strip() for ln in text.splitlines() if ln.strip()]
        align_fn = _extras_fn("align_lyrics")
        if align_fn is None:
            self._send_json(
                {"error": "scripts/extras.py (align_lyrics) ainda nao disponivel; transcricao feita mas nao alinhada"},
                status=501,
            )
            return
        try:
            result = align_fn(lines, words)
        except Exception as exc:  # noqa: BLE001
            self._send_json({"error": f"Alinhamento falhou: {exc}"}, status=422)
            return
        if isinstance(result, tuple) and len(result) == 2:
            raw_cues, stats = result
        elif isinstance(result, dict):
            raw_cues, stats = result.get("cues", []), result.get("stats", {})
        else:
            raw_cues, stats = result, {}
        cues = _normalize_cues(raw_cues)
        if not cues:
            self._send_json({"error": "Alinhamento nao gerou legendas"}, status=422)
            return
        out_name = _safe_filename(str(body.get("name") or f"{audio_path.stem}.srt"))
        if not out_name.lower().endswith(".srt"):
            out_name = f"{Path(out_name).stem}.srt"
        (DIRS["musicas"] / out_name).write_text(_cues_to_srt(cues), encoding="utf-8")
        self._send_json(
            {"ok": True, "file": out_name, "cues": cues, "stats": stats if isinstance(stats, dict) else {"raw": str(stats)}}
        )

    def _post_subtitles_save(self) -> None:
        try:
            body = self._read_json_body()
        except (json.JSONDecodeError, ValueError):
            self._send_json({"error": "JSON invalido"}, status=400)
            return
        cues = _normalize_cues(body.get("cues"))
        if not cues:
            self._send_json({"error": "Informe cues [{start,end,text}]"}, status=400)
            return
        name = _safe_filename(str(body.get("name") or "legenda.srt"))
        if not name.lower().endswith(".srt"):
            name = f"{Path(name).stem}.srt"
        (DIRS["musicas"] / name).write_text(_cues_to_srt(cues), encoding="utf-8")
        self._send_json({"ok": True, "file": name, "count": len(cues)})

    def _post_youtube_import(self) -> None:
        try:
            body = self._read_json_body()
        except (json.JSONDecodeError, ValueError):
            self._send_json({"error": "JSON invalido"}, status=400)
            return
        kind = str(body.get("kind") or "video").strip().lower()
        kind = {"music": "audio", "musica": "audio", "song": "audio"}.get(kind, kind)
        if kind not in ("audio", "video"):
            self._send_json({"error": "kind precisa ser 'audio' ou 'video'"}, status=400)
            return
        url = str(body.get("url") or "").strip()
        validate_fn = _extras_fn("validate_youtube_url")
        try:
            if validate_fn is not None:
                url = str(validate_fn(url) or url)
            elif not re.match(r"^https?://(www\.|m\.|music\.)?(youtube\.com|youtu\.be)/", url):
                raise ValueError("URL nao parece ser do YouTube")
        except Exception as exc:  # noqa: BLE001
            self._send_json({"error": str(exc) or "URL do YouTube invalida"}, status=400)
            return
        import_fn = _extras_fn("youtube_import")
        if import_fn is None:
            self._send_json(
                {"error": "Import do YouTube indisponivel: scripts/extras.py (youtube_import) ainda nao presente"},
                status=501,
            )
            return
        dest_dir = DIRS["musicas"] if kind == "audio" else DIRS["brutos"]
        with YT_LOCK:
            if YT_STATE["status"] == "running":
                self._send_json({"error": "Ja existe um import do YouTube rodando"}, status=409)
                return
            YT_STATE.update(
                {"status": "running", "kind": kind, "url": url, "progress": 0.0, "message": "Iniciando", "file": None, "error": None}
            )

        def _progress(update: Any) -> None:
            with YT_LOCK:
                if isinstance(update, dict):
                    if "progress" in update:
                        try:
                            YT_STATE["progress"] = float(update["progress"])
                        except (TypeError, ValueError):
                            pass
                    YT_STATE["message"] = str(update.get("message") or update.get("status") or YT_STATE["message"])
                elif isinstance(update, (int, float)):
                    YT_STATE["progress"] = float(update)
                elif update:
                    YT_STATE["message"] = str(update)

        def _worker() -> None:
            try:
                names = list(inspect.signature(import_fn).parameters)
                if names[:4] == ["kind", "url", "dest_dir", "progress_cb"] or len(names) >= 4:
                    result = import_fn(kind, url, dest_dir, _progress)
                else:
                    result = _call_filtered(
                        import_fn, kind=kind, url=url, dest_dir=dest_dir, progress_cb=_progress
                    )
                file_name = None
                if isinstance(result, dict):
                    file_name = result.get("file") or result.get("filename") or result.get("path")
                elif result:
                    file_name = str(result)
                if file_name:
                    file_name = Path(str(file_name)).name
                with YT_LOCK:
                    YT_STATE.update(
                        {"status": "done", "progress": 100.0, "message": "Concluido", "file": file_name, "error": None}
                    )
            except Exception as exc:  # noqa: BLE001
                with YT_LOCK:
                    YT_STATE.update({"status": "error", "message": "Falhou", "error": str(exc)})

        threading.Thread(target=_worker, daemon=True).start()
        self._send_json({"ok": True, "status": "running", "kind": kind}, status=202)

    def _post_render_plan(self) -> None:
        try:
            body = self._read_json_body()
        except (json.JSONDecodeError, ValueError):
            self._send_json({"error": "JSON invalido"}, status=400)
            return
        params = body.get("params") if isinstance(body.get("params"), dict) else body
        plan_fn = _extras_fn("render_plan")
        if plan_fn is not None:
            try:
                if len(inspect.signature(plan_fn).parameters) >= 2:
                    plan = plan_fn(params, DIRS["cache"] / "render-plan-state.json")
                else:
                    plan = _call_filtered(
                        plan_fn, params=params, state_file=DIRS["cache"] / "render-plan-state.json"
                    )
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": f"render_plan falhou: {exc}"}, status=500)
                return
            self._send_json(plan if isinstance(plan, dict) else {"ok": True, "plan": plan})
            return
        # Fallback honesto sem extras: estimativa a partir dos params, sem renderizar.
        preset = QUALITY_PRESETS.get(str(params.get("preset_key") or ""), QUALITY_PRESETS["9_16_turbo"])
        effects = params.get("effects") if isinstance(params.get("effects"), dict) else {}
        fps = clamp_fps(params.get("fps") or effects.get("fps") or preset["fps"])
        duration = float(params.get("target_duration") or 30.0)
        min_cut = max(0.35, float(params.get("min_cut_dur") or params.get("min_cut") or 0.85))
        self._send_json(
            {
                "ok": True,
                "source": "fallback-sem-extras",
                "preset_key": params.get("preset_key"),
                "style_preset": params.get("style_preset"),
                "width": preset["width"],
                "height": preset["height"],
                "fps": fps,
                "duration": duration,
                "estimated_cuts": max(1, int(duration / min_cut)),
                "estimated_frames": int(duration * fps),
                "effects": sorted(k for k, v in effects.items() if v),
                "framing_mode": params.get("framing_mode", "cover_smart"),
                "subtitle_mode": params.get("subtitle_mode"),
                "warnings": ["scripts/extras.py ausente: plano estimado, nao e o render_plan oficial"],
            }
        )


class StudioHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = False


def _existing_instance(host: str, port: int) -> dict[str, Any] | None:
    """Health de um Bebezão ja rodando em host:port, ou None.

    Nunca mata processo por PID (PID reusado = processo alheio): quem
    decide reusar/trocar de porta e o launcher, com esta prova.
    """
    try:
        with urllib.request.urlopen(
            f"http://{host}:{port}/api/health", timeout=2
        ) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    return data if isinstance(data, dict) and data.get("app") == "bebezao-cuts" else None


def main() -> None:
    parser = argparse.ArgumentParser(description="BebezaoCUTS - Servidor Local")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    ensure_directories_and_env()
    cleanup_temp_dir()

    try:
        server = StudioHTTPServer((args.host, args.port), StudioHandler)
    except OSError as exc:
        existing = _existing_instance(args.host, args.port)
        if existing:
            print(
                f"Bebezão Cuts ja esta rodando em http://{args.host}:{args.port} "
                f"(PID {existing.get('pid')}); nada foi encerrado."
            )
            return
        raise SystemExit(
            f"Porta {args.port} ocupada por outro programa ({exc}). "
            "Feche esse programa ou rode com --port OUTRA_PORTA."
        ) from exc

    pid_file = DIRS["cache"] / "server.pid"
    pid_file.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "port": args.port,
                "instance_id": INSTANCE_ID,
                "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
        ),
        encoding="utf-8",
    )
    print(f"Bebezão Cuts rodando em http://{args.host}:{args.port} (PID {os.getpid()})")
    print(f"Pasta de dados: {DIRS['base']}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nEncerrando servidor...")
    finally:
        server.server_close()
        try:
            saved = json.loads(pid_file.read_text(encoding="utf-8"))
            if saved.get("instance_id") == INSTANCE_ID:
                pid_file.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass


if __name__ == "__main__":
    main()
