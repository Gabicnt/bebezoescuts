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


def _exclusion_file_for_video(video_path: Path) -> Path:
    try:
        rel = video_path.resolve().relative_to(DIRS["brutos"].resolve()).as_posix()
    except ValueError:
        rel = video_path.name
    digest = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:16]
    safe_stem = re.sub(r"[^a-zA-Z0-9._-]+", "_", video_path.stem).strip("._-") or "video"
    return DIRS["exclusions"] / f"{safe_stem}_{digest}.json"


def load_video_exclusions(video_path: Path) -> dict[str, Any]:
    """Carrega intervalos excluidos manualmente de E:\\BebezaoCUTS\\exclusions."""
    DIRS["exclusions"].mkdir(parents=True, exist_ok=True)
    ex_file = _exclusion_file_for_video(video_path)
    if not ex_file.exists():
        return {"video": video_path.name, "ranges": []}
    try:
        data = json.loads(ex_file.read_text(encoding="utf-8"))
        ranges = data.get("ranges")
        if isinstance(ranges, list):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"video": video_path.name, "ranges": []}


def save_video_exclusions(
    video_path: Path,
    ranges: list[dict[str, Any]],
    fps: float,
    total_frames: int,
    duration: float,
) -> Path:
    """Persiste intervalos excluidos (por frame e em segundos) em E:\\BebezaoCUTS\\exclusions."""
    DIRS["exclusions"].mkdir(parents=True, exist_ok=True)
    ex_file = _exclusion_file_for_video(video_path)
    try:
        rel = video_path.resolve().relative_to(DIRS["brutos"].resolve()).as_posix()
    except ValueError:
        rel = video_path.name

    clean_ranges: list[dict[str, Any]] = []
    safe_fps = fps if fps > 0 else 24.0
    for item in ranges:
        sf = int(item.get("start_frame", 0))
        ef = int(item.get("end_frame", 0))
        if ef <= sf:
            continue
        sf = max(0, min(sf, max(0, total_frames)))
        ef = max(sf + 1, min(ef, max(1, total_frames)))
        s_sec = round(sf / safe_fps, 4)
        e_sec = round(min(duration, ef / safe_fps), 4)
        if e_sec - s_sec >= 0.04:
            clean_ranges.append(
                {
                    "start_frame": sf,
                    "end_frame": ef,
                    "start": s_sec,
                    "end": e_sec,
                }
            )

    clean_ranges.sort(key=lambda r: r["start_frame"])
    # Mescla intervalos sobrepostos ou encostados
    merged: list[dict[str, Any]] = []
    for r in clean_ranges:
        if merged and r["start_frame"] <= merged[-1]["end_frame"]:
            merged[-1]["end_frame"] = max(merged[-1]["end_frame"], r["end_frame"])
            merged[-1]["end"] = max(merged[-1]["end"], r["end"])
        else:
            merged.append(r)

    payload = {
        "video": rel,
        "fps": round(safe_fps, 4),
        "total_frames": int(total_frames),
        "duration": round(duration, 4),
        "ranges": merged,
    }
    ex_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return ex_file


def subtract_exclusions(
    takes: list[tuple[float, float]],
    excluded_ranges: list[dict[str, Any]],
    min_take_len: float = 0.55,
) -> list[tuple[float, float]]:
    """Remove zonas excluidas dos takes limpos, preservando apenas os trechos aproveitaveis."""
    if not excluded_ranges:
        return takes

    ex_intervals = sorted(
        (float(r["start"]), float(r["end"]))
        for r in excluded_ranges
        if float(r.get("end", 0.0)) > float(r.get("start", 0.0))
    )
    if not ex_intervals:
        return takes

    result: list[tuple[float, float]] = []
    for t_start, t_end in takes:
        segments = [(t_start, t_end)]
        for ex_s, ex_e in ex_intervals:
            next_segments: list[tuple[float, float]] = []
            for s0, s1 in segments:
                if ex_e <= s0 or ex_s >= s1:
                    next_segments.append((s0, s1))
                else:
                    if ex_s > s0:
                        next_segments.append((s0, ex_s))
                    if ex_e < s1:
                        next_segments.append((ex_e, s1))
            segments = next_segments

        for s0, s1 in segments:
            if s1 - s0 >= min_take_len:
                result.append((round(s0, 4), round(s1, 4)))
    return result


def get_or_build_filmstrip_sprite(
    video_path: Path,
    tiles: int = 24,
    tile_w: int = 120,
    tile_h: int = 68,
    priority_mode: str = "below_normal",
) -> tuple[Path, dict[str, Any]]:
    """Gera tira horizontal leve (sprite JPEG) em E:\\cache\\thumbs usando seeks rapidos."""
    DIRS["cache_thumbs"].mkdir(parents=True, exist_ok=True)
    stat = video_path.stat()
    raw_key = f"{video_path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{tiles}x{tile_w}x{tile_h}|v2"
    digest = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:20]
    sprite_path = DIRS["cache_thumbs"] / f"strip_{digest}.jpg"
    meta = probe_media(video_path, priority_mode=priority_mode)

    if sprite_path.exists() and sprite_path.stat().st_size > 0:
        return sprite_path, meta

    duration = max(0.5, float(meta.get("duration") or 1.0))
    ffmpeg, _ = resolve_ffmpeg_binaries()

    if duration >= 2.0:
        cmd = [ffmpeg, "-y", "-hide_banner", "-v", "error", "-threads", "2"]
        fc_parts: list[str] = []
        in_labels: list[str] = []
        for i in range(tiles):
            ts = min(max(0.0, duration - 0.15), (i + 0.5) * duration / tiles)
            cmd.extend(["-ss", f"{ts:.3f}", "-noaccurate_seek", "-i", str(video_path)])
            fc_parts.append(
                f"[{i}:v]scale={tile_w}:{tile_h}:force_original_aspect_ratio=decrease:flags=fast_bilinear,"
                f"pad={tile_w}:{tile_h}:(ow-iw)/2:(oh-ih)/2:color=black,trim=end_frame=1,setpts=PTS-STARTPTS[v{i}]"
            )
            in_labels.append(f"[v{i}]")
        fc_parts.append(f"{''.join(in_labels)}hstack=inputs={tiles},format=yuvj420p[out]")
        cmd += ["-filter_complex", ";".join(fc_parts), "-map", "[out]", "-frames:v", "1", "-q:v", "6", str(sprite_path)]
    else:
        sample_fps = tiles / duration
        vf = (
            f"fps={sample_fps:.5f},"
            f"scale={tile_w}:{tile_h}:force_original_aspect_ratio=decrease:flags=fast_bilinear,"
            f"pad={tile_w}:{tile_h}:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"tile={tiles}x1,format=yuvj420p"
        )
        cmd = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-v",
            "error",
            "-threads",
            "2",
            "-i",
            str(video_path),
            "-vf",
            vf,
            "-frames:v",
            "1",
            "-q:v",
            "6",
            str(sprite_path),
        ]

    run_command(cmd, priority_mode=priority_mode, check=True)
    return sprite_path, meta


def extract_single_frame_jpeg(
    video_path: Path,
    timestamp_sec: float,
    width: int = 240,
    priority_mode: str = "below_normal",
) -> bytes:
    """Extrai 1 frame JPEG leve em memoria via pipe (zero SSD / zero C:) para hover scrub."""
    ffmpeg, _ = resolve_ffmpeg_binaries()
    ts = max(0.0, float(timestamp_sec))
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-v",
        "error",
        "-threads",
        "1",
        "-ss",
        f"{ts:.4f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-vf",
        f"scale={width}:-2:flags=fast_bilinear,format=yuvj420p",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-q:v",
        "6",
        "pipe:1",
    ]
    res = run_command(cmd, priority_mode=priority_mode, check=False, capture_text=False)
    return res.stdout or b""
