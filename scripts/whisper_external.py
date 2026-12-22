"""Whisper fora do executavel: acha um Python do sistema com Whisper.

O .exe/executavel PyInstaller nao embute faster-whisper/openai-whisper
(pesados + modelo baixa na 1a vez). Quem ja instalou Whisper no PC
(``pip install faster-whisper``) tem ele no Python do sistema — mas o
Python isolado do PyInstaller nao enxerga esse site-packages. Entao:

1. interno: se o processo atual importa faster_whisper/whisper, usa;
2. externo: procura interpretadores candidatos (env
   ``BEBEZAO_WHISPER_PYTHON``, ``py``/``python``/``python3`` no PATH e
   instalacoes comuns do Windows), sonda cada um num subprocesso curto
   (``import faster_whisper``) e transcreve num subprocesso controlado
   (sem shell, argumentos em lista, resultado em JSON temporario).

Nada e instalado nem baixado aqui; modelo continua sendo o que o
Whisper do usuario ja tem/baixa por conta dele.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

_PROBE_CODE = (
    "import importlib.util,sys;"
    "print('faster-whisper' if importlib.util.find_spec('faster_whisper')"
    " else 'openai-whisper' if importlib.util.find_spec('whisper') else '')"
)

_TRANSCRIBE_CODE = r"""
import json, sys
audio, language, prompt, model, out_path = sys.argv[1:6]
words = []
try:
    from faster_whisper import WhisperModel
    m = WhisperModel(model or "tiny", device="cpu", compute_type="int8")
    segments, _info = m.transcribe(
        audio, language=language or None, word_timestamps=True,
        vad_filter=not prompt, initial_prompt=prompt[:800] or None)
    for seg in segments:
        seg_words = getattr(seg, "words", None) or []
        for w in seg_words:
            words.append({"start": round(float(w.start), 3),
                          "end": round(float(w.end), 3), "text": w.word})
        if not seg_words and seg.text.strip():
            words.append({"start": round(float(seg.start), 3),
                          "end": round(float(seg.end), 3),
                          "text": seg.text.strip()})
except ImportError:
    import whisper as openai_whisper
    m = openai_whisper.load_model(model or "tiny", device="cpu")
    result = m.transcribe(audio, language=language or None,
                          word_timestamps=True,
                          initial_prompt=prompt[:800] or None)
    for seg in result.get("segments", []):
        seg_words = seg.get("words") or []
        for w in seg_words:
            words.append({"start": round(float(w["start"]), 3),
                          "end": round(float(w["end"]), 3), "text": w["word"]})
        if not seg_words and str(seg.get("text", "")).strip():
            words.append({"start": round(float(seg["start"]), 3),
                          "end": round(float(seg["end"]), 3),
                          "text": str(seg["text"]).strip()})
with open(out_path, "w", encoding="utf-8") as fh:
    json.dump(words, fh)
"""

_CACHE: dict[str, Any] = {"at": 0.0, "info": None}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL = 60.0


def _internal_backend() -> str | None:
    if importlib.util.find_spec("faster_whisper") is not None:
        return "faster-whisper"
    if importlib.util.find_spec("whisper") is not None:
        return "openai-whisper"
    return None


def _candidate_pythons() -> list[str]:
    out: list[str] = []
    seen: set[str] = set()

    def add(path: str | None) -> None:
        if not path:
            return
        key = os.path.normcase(os.path.abspath(path)) if os.path.isabs(path) else path
        if key not in seen:
            seen.add(key)
            out.append(path)

    add(os.environ.get("BEBEZAO_WHISPER_PYTHON"))
    # Rodando de codigo-fonte, o proprio interpretador e o 1o candidato.
    if not getattr(sys, "frozen", False):
        add(sys.executable)
    for name in ("py", "python", "python3"):
        add(shutil.which(name))
    if os.name == "nt":
        roots = [
            os.environ.get("LOCALAPPDATA", ""),
            os.environ.get("ProgramFiles", ""),
            os.environ.get("ProgramFiles(x86)", ""),
        ]
        for root in roots:
            if not root:
                continue
            for base in (Path(root) / "Programs" / "Python", Path(root) / "Python"):
                try:
                    for exe in sorted(base.glob("Python*/python.exe"), reverse=True):
                        add(str(exe))
                except OSError:
                    continue
    return out


def _probe_python(python: str, timeout: float = 20.0) -> str | None:
    """Backend que este interpretador tem, ou None. Subprocesso sem shell."""
    try:
        proc = subprocess.run(
            [python, "-c", _PROBE_CODE],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=0x08000000 if os.name == "nt" else 0,  # CREATE_NO_WINDOW
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    backend = (proc.stdout or "").strip().splitlines()[-1:] or [""]
    return backend[0] if backend[0] in ("faster-whisper", "openai-whisper") else None


def whisper_info(force: bool = False) -> dict[str, Any]:
    """{backend, source: internal|external|None, python} com cache de 60s."""
    now = time.time()
    with _CACHE_LOCK:
        if not force and _CACHE["info"] is not None and now - _CACHE["at"] < _CACHE_TTL:
            return dict(_CACHE["info"])
    internal = _internal_backend()
    if internal:
        info: dict[str, Any] = {"backend": internal, "source": "internal", "python": sys.executable}
    else:
        info = {"backend": None, "source": None, "python": None}
        for python in _candidate_pythons():
            backend = _probe_python(python)
            if backend:
                info = {"backend": backend, "source": "external", "python": python}
                break
    with _CACHE_LOCK:
        _CACHE.update(at=now, info=dict(info))
    return info


def transcribe_external(
    python: str,
    audio_path: Path,
    language: str | None,
    prompt: str,
    model: str,
    timeout: float = 3600.0,
) -> list[dict[str, Any]]:
    """Transcreve no Python externo; palavras [{start,end,text}]."""
    with tempfile.TemporaryDirectory(prefix="bebezao-whisper-") as tmp:
        out_path = Path(tmp) / "words.json"
        proc = subprocess.run(
            [
                python,
                "-c",
                _TRANSCRIBE_CODE,
                str(audio_path),
                language or "",
                prompt or "",
                model or "tiny",
                str(out_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        if proc.returncode != 0 or not out_path.exists():
            tail = (proc.stderr or proc.stdout or "").strip()[-600:]
            raise RuntimeError(f"Whisper externo ({python}) falhou: {tail or proc.returncode}")
        words = json.loads(out_path.read_text(encoding="utf-8"))
    return words if isinstance(words, list) else []
