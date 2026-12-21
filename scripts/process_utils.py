"""Utilitarios seguros para execucao de FFmpeg/FFprobe com controle de CPU, prioridade e limpeza."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Optional

from scripts.config import DIRS, ensure_directories_and_env

# Constantes de prioridade de processo no Windows
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
IDLE_PRIORITY_CLASS = 0x00000040
CREATE_NO_WINDOW = 0x08000000


def get_creation_flags(priority_mode: str = "below_normal") -> int:
    """Retorna flags do Windows para limitar impacto na maquina durante o render."""
    if os.name != "nt":
        return 0
    if priority_mode == "idle":
        return IDLE_PRIORITY_CLASS | CREATE_NO_WINDOW
    if priority_mode == "normal":
        return CREATE_NO_WINDOW
    return BELOW_NORMAL_PRIORITY_CLASS | CREATE_NO_WINDOW


def resolve_ffmpeg_binaries() -> tuple[str, str]:
    """Localiza ffmpeg/ffprobe: env (Android/APK) primeiro, depois PATH."""
    ffmpeg = os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg") or "ffmpeg"
    ffprobe = os.environ.get("FFPROBE_BIN") or shutil.which("ffprobe") or "ffprobe"
    return ffmpeg, ffprobe


def run_command(
    cmd: list[str],
    cwd: Optional[Path] = None,
    priority_mode: str = "below_normal",
    check: bool = True,
    capture_text: bool = True,
) -> subprocess.CompletedProcess:
    """Executa um comando com env isolado em E:\\ e prioridade baixa."""
    env = ensure_directories_and_env()
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=capture_text,
        encoding="utf-8" if capture_text else None,
        errors="replace" if capture_text else None,
        creationflags=get_creation_flags(priority_mode),
        check=check,
    )


def run_ffmpeg_with_progress(
    cmd: list[str],
    total_duration: float,
    cwd: Optional[Path] = None,
    priority_mode: str = "below_normal",
    on_progress: Optional[Callable[[float, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> None:
    """Executa FFmpeg lendo `-progress pipe:1` para reportar progresso real sem travar."""
    env = ensure_directories_and_env()
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=get_creation_flags(priority_mode),
    )

    last_speed = ""
    stderr_lines: list[str] = []

    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if cancel_check and cancel_check():
                proc.terminate()
                proc.wait(timeout=5)
                raise RuntimeError("Render cancelado pelo usuario.")

            line = raw_line.strip()
            if not line:
                continue

            if line.startswith("speed="):
                last_speed = line.split("=", 1)[1].strip()
            elif line.startswith("out_time_us="):
                val = line.split("=", 1)[1].strip()
                if val.isdigit() and total_duration > 0:
                    current_sec = int(val) / 1_000_000.0
                    pct = max(0.0, min(1.0, current_sec / total_duration))
                    if on_progress:
                        on_progress(pct, last_speed)
            elif line == "progress=end" and on_progress:
                on_progress(1.0, last_speed)

        stderr_output = proc.stderr.read() if proc.stderr else ""
        if stderr_output:
            stderr_lines.append(stderr_output)
        ret = proc.wait()
        if ret != 0:
            tail = "\n".join(stderr_lines)[-1600:]
            raise RuntimeError(f"FFmpeg retornou erro ({ret}):\n{tail}")
    finally:
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass


def cleanup_temp_dir(target: Optional[Path] = None) -> int:
    """Remove arquivos/pastas temporarias dentro de E:\\BebezaoCUTS\\temp."""
    temp_root = DIRS["temp"].resolve()
    removed = 0

    if target is not None:
        resolved = target.resolve()
        if resolved != temp_root and temp_root in resolved.parents and resolved.exists():
            shutil.rmtree(resolved, ignore_errors=True)
            return 1
        return 0

    if not temp_root.exists():
        return 0

    for item in temp_root.iterdir():
        try:
            if item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink(missing_ok=True)
            removed += 1
        except OSError:
            pass
    return removed
