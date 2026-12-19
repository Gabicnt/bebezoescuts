"""Analise de midia via ffprobe/ffmpeg e deteccao anti-corte-sujo com cache JSON em E:\\."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from scripts.config import DIRS
from scripts.process_utils import resolve_ffmpeg_binaries, run_command

_PTS_RE = re.compile(r"pts_time:([0-9]+(?:\.[0-9]+)?)")


def _parse_fps(rate_str: str) -> float:
    if not rate_str or rate_str == "0/0":
        return 24.0
    if "/" in rate_str:
        num_s, den_s = rate_str.split("/", 1)
        try:
            num = float(num_s)
            den = float(den_s)
            return num / den if den > 0 else 24.0
        except ValueError:
            return 24.0
    try:
        return float(rate_str)
    except ValueError:
        return 24.0


def probe_media(media_path: Path, priority_mode: str = "below_normal") -> dict[str, Any]:
    """Extrai metadados basicos (duracao, largura, altura, fps) via ffprobe."""
    _, ffprobe = resolve_ffmpeg_binaries()
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(media_path),
    ]
    res = run_command(cmd, priority_mode=priority_mode, check=True)
    data = json.loads(res.stdout or "{}")

    fmt = data.get("format", {})
    streams = data.get("streams", [])
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    duration = float(fmt.get("duration") or (v_stream or {}).get("duration") or 0.0)
    width = int((v_stream or {}).get("width") or 0)
    height = int((v_stream or {}).get("height") or 0)
    fps = _parse_fps((v_stream or {}).get("avg_frame_rate") or (v_stream or {}).get("r_frame_rate") or "24/1")

    return {
        "path": str(media_path),
        "name": media_path.name,
        "duration": round(duration, 4),
        "width": width,
        "height": height,
        "fps": round(fps, 3),
        "has_video": v_stream is not None,
        "has_audio": a_stream is not None,
    }


def _scene_cache_path(video_path: Path, threshold: float) -> Path:
    stat = video_path.stat()
    raw_key = f"{video_path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{threshold:.3f}"
    digest = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:20]
    return DIRS["cache_scenes"] / f"{digest}.json"


def detect_scene_cuts(
    video_path: Path,
    threshold: float = 0.32,
    threads: int = 2,
    priority_mode: str = "below_normal",
) -> dict[str, Any]:
    """Detecta mudancas de camera originais no video bruto e guarda em E:\\cache\\scenes."""
    cache_file = _scene_cache_path(video_path, threshold)
    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if "cuts" in cached and "meta" in cached:
                return cached
        except (OSError, json.JSONDecodeError):
            pass

    meta = probe_media(video_path, priority_mode=priority_mode)
    ffmpeg, _ = resolve_ffmpeg_binaries()

    # Reduz para 320px de largura antes de rodar o detector de cena: rapido e economico em RAM
    vf = f"scale=320:-2:flags=fast_bilinear,select='gt(scene,{threshold:.3f})',showinfo"
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-nostats",
        "-threads",
        str(max(1, threads)),
        "-i",
        str(video_path),
        "-vf",
        vf,
        "-an",
        "-f",
        "null",
        "-",
    ]
    res = run_command(cmd, priority_mode=priority_mode, check=False)
    raw_times = [float(m) for m in _PTS_RE.findall(res.stderr or "")]

    # Deduplica cortes muito proximos (< 0.12s)
    cuts: list[float] = []
    for t in sorted(raw_times):
        if 0.05 < t < max(0.0, meta["duration"] - 0.05):
            if not cuts or (t - cuts[-1]) >= 0.12:
                cuts.append(round(t, 4))

    payload = {
        "meta": meta,
        "threshold": threshold,
        "cuts": cuts,
    }
    try:
        cache_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return payload


def build_clean_subtakes(
    duration: float,
    scene_cuts: list[float],
    margin_after_cut: float = 0.45,
    margin_before_cut: float = 0.35,
    min_take_len: float = 0.65,
) -> list[tuple[float, float]]:
    """Calcula intervalos seguros entre cortes originais para evitar piscadas e cortes sujos."""
    if duration <= 0.3:
        return []

    boundaries = [0.0] + [c for c in sorted(scene_cuts) if 0.0 < c < duration] + [duration]

    def _collect(after_m: float, before_m: float, min_len: float) -> list[tuple[float, float]]:
        intervals: list[tuple[float, float]] = []
        for idx in range(len(boundaries) - 1):
            raw_start = boundaries[idx]
            raw_end = boundaries[idx + 1]
            # Pequena folga inicial no comeco absoluto do arquivo; margem completa apos corte de camera
            safe_start = raw_start + (0.06 if idx == 0 else after_m)
            safe_end = raw_end - (0.10 if idx == len(boundaries) - 2 else before_m)
            if safe_end - safe_start >= min_len:
                intervals.append((round(safe_start, 4), round(safe_end, 4)))
        return intervals

    clean = _collect(margin_after_cut, margin_before_cut, min_take_len)
    if not clean:
        # Fallback controlado caso o video seja muito picotado
        clean = _collect(0.15, 0.15, max(0.35, min_take_len * 0.6))
    if not clean and duration > 0.4:
        clean = [(0.05, round(duration - 0.05, 4))]
    return clean
