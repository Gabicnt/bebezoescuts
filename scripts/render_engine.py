"""Orquestrador em etapas do render (Analise -> Cortes Limpos -> Composicao Final -> Limpeza E:\\temp)."""

from __future__ import annotations

import inspect
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from scripts.beat_srt_sync import (
    assign_anime_directions,
    assign_clean_clips,
    detect_kick_onsets,
    parse_srt,
    plan_cut_timeline,
)
from scripts.config import DIRS, QUALITY_PRESETS, VIDEO_EXTENSIONS, clamp_fps, ensure_directories_and_env
from scripts.ffmpeg_builder import (
    build_black_segment_command,
    build_final_compose_command,
    build_segment_command,
)
from scripts.pro_timeline import normalize_pro_timeline, pro_summary
from scripts.media_analyzer import probe_media
from scripts.process_utils import (
    cleanup_temp_dir,
    resolve_ffmpeg_binaries,
    run_command,
    run_ffmpeg_with_progress,
)
from scripts.subtitle_ass import generate_ass_file, read_font_family_name

try:  # scripts/extras.py (port Bebezão): opcional.
    from scripts import extras as _extras
except Exception:  # noqa: BLE001
    _extras = None  # type: ignore[assignment]


def _normalize_ui_effects(effects: dict[str, Any]) -> dict[str, Any]:
    """Sliders da UI (0..100) -> chaves do ffmpeg_builder.

    A UI manda grain/flash/jump/boom/squash/dark/rgb numericos; sem esta
    traducao eles eram ignorados e o preset aplicado na tela nao chegava
    ao render. Slider 50 = intensidade padrao do preset (flash 0.18,
    boom 0.06, jump_factor 2.0). Chave explicita do preset ja traduzida
    (flash_beat etc.) nao e sobrescrita por slider zerado.
    """
    eff = dict(effects)

    def _num(key: str) -> float | None:
        try:
            return float(eff[key]) if eff.get(key) is not None else None
        except (TypeError, ValueError):
            return None

    grain = _num("grain")
    if grain:
        eff["noise"] = max(0.0, min(50.0, grain))
    flash = _num("flash")
    if flash:
        eff["flash_beat"] = True
        eff["flash_intensity"] = round(min(0.5, flash / 100 * 0.36), 3)
    boom = _num("boom")
    if boom:
        eff["beat_boom"] = True
        eff["boom_intensity"] = round(min(0.15, boom / 100 * 0.12), 4)
    jump = _num("jump")
    if jump:
        eff["jump_cut"] = True
        eff["jump_factor"] = round(1 + jump / 50, 3)
    squash = eff.get("squash")
    if isinstance(squash, (int, float)) and squash:
        # Slider squash = esticar na vertical (compress_h), 100 -> 0.5.
        eff["squash"] = "compress_h"
        eff["squash_intensity"] = round(min(0.5, float(squash) / 200), 3)
    elif not squash:
        eff.pop("squash", None)
    dark = _num("dark")
    if dark:
        eff["dark_grade"] = round(min(1.0, dark / 100), 3)
    rgb = _num("rgb")
    if rgb:
        eff["rgb_shift"] = int(max(1, min(24, round(rgb / 100 * 12))))
    sharp = _num("sharpness")
    if sharp is not None and sharp > 2:  # slider 0..100 -> 0..2
        eff["sharpness"] = round(min(2.0, sharp / 50), 3)
    for ui_key in ("grain", "flash", "boom", "jump", "dark", "rgb"):
        eff.pop(ui_key, None)
    return eff


def _sanitize_slug(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", name.strip()).strip("._-")
    return cleaned or "projeto"


def _supported_kwargs(fn: Any, kwargs: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Separa kwargs aceitos pela assinatura atual de fn dos ignorados."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return dict(kwargs), []
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return dict(kwargs), []
    accepted = {k: v for k, v in kwargs.items() if k in params}
    return accepted, [k for k in kwargs if k not in params]


def _load_style_presets() -> list[dict[str, Any]]:
    fn = getattr(_extras, "load_style_presets", None) if _extras is not None else None
    if fn is not None:
        try:
            data = fn(DIRS["presets"])
        except TypeError:
            data = fn(str(DIRS["presets"]))
        if isinstance(data, dict):
            return [{"id": str(v.get("id") or k), **v} for k, v in data.items() if isinstance(v, dict)]
        if isinstance(data, list):
            return [p for p in data if isinstance(p, dict)]
        return []
    out: list[dict[str, Any]] = []
    if DIRS["presets"].exists():
        for p in sorted(DIRS["presets"].glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(data, dict):
                out.append({"id": p.stem, **data})
    return out


def _apply_style_preset(params: dict[str, Any], log: Callable[[str], None]) -> dict[str, Any]:
    """style_preset vira defaults; qualquer param explicito do usuario vence."""
    raw = params.get("style_preset")
    if not raw:
        return params
    preset: dict[str, Any] | None = None
    label = ""
    if isinstance(raw, dict):
        preset, label = raw, str(raw.get("name") or raw.get("id") or "custom")
    else:
        label = str(raw)
        for cand in _load_style_presets():
            if label in (str(cand.get("id") or ""), str(cand.get("name") or "")):
                preset = cand
                break
    if not preset:
        log(f"Style preset '{label}' nao encontrado em presets/; seguindo sem ele.")
        return params
    merged = dict(params)

    def _default(key: str, value: Any) -> None:
        if value is not None and merged.get(key) is None:
            merged[key] = value

    # extras.load_style_presets ja entrega params mapeados p/ nomes do fork.
    mapped = preset.get("params") if isinstance(preset.get("params"), dict) else None
    if mapped:
        for key, value in mapped.items():
            if key in ("effects", "preset_key_turbo"):
                continue
            _default(key, value)
        preset_effects = mapped.get("effects") if isinstance(mapped.get("effects"), dict) else {}
        explicit_effects = merged.get("effects") if isinstance(merged.get("effects"), dict) else {}
        merged["effects"] = {**preset_effects, **explicit_effects}
        log(f"Style preset aplicado como defaults: {preset.get('name') or label} (params explicitos vencem)")
        return merged

    # effects do preset por baixo dos effects explicitos
    preset_effects = preset.get("effects") if isinstance(preset.get("effects"), dict) else {}
    explicit_effects = merged.get("effects") if isinstance(merged.get("effects"), dict) else {}
    merged["effects"] = {**preset_effects, **explicit_effects}
    if preset.get("shake") is not None:
        merged["effects"].setdefault("shake", bool(preset["shake"]))
    if preset.get("zoom") is not None:
        merged["effects"].setdefault("zoom", bool(preset["zoom"]))
    _default("fps", preset_effects.get("fps") or preset.get("fps"))
    _default("min_cut_dur", preset.get("min_cut"))
    if preset.get("cut_mode") == "beat":
        _default("sync_mode", "hybrid")
    resolution = str(preset.get("resolution") or "")
    _default("preset_key", {"9:16": "9_16_final", "4:5": "4_5_final", "1:1": "1_1_final"}.get(resolution))
    overlay = preset.get("overlay") if isinstance(preset.get("overlay"), dict) else {}
    _default("track_title", overlay.get("title") or None)
    _default("artist_name", overlay.get("artist") or None)
    # chaves genericas do preset que ja sao params conhecidos
    for key in ("framing_mode", "transition_mode", "subtitle_mode", "highlight_color",
                "kinetic_colors", "kinetic_emoji", "max_words_chunk", "subtitle_color",
                "vignette_strength", "anime_curve", "anime_directions", "anime_frequency"):
        _default(key, preset.get(key))
    style = preset.get("subtitle_style") if isinstance(preset.get("subtitle_style"), dict) else {}
    if style:
        _default("subtitle_font", style.get("font_name"))
        _default("subtitle_color", style.get("color"))
        _default("highlight_color", style.get("highlight_color"))
        _default("kinetic_colors", style.get("kinetic_colors"))
        _default("kinetic_emoji", style.get("kinetic_emoji"))
        _default("max_words_chunk", style.get("max_words_per_chunk"))
        if style.get("scale_y"):
            _default("subtitle_scale_y", float(style["scale_y"]) / 100.0)
        if str(style.get("subtitle_mode") or "").lower() in ("none", "off", "sem_legenda"):
            _default("subtitle_mode", "none")
        elif style.get("kinetic"):
            _default("subtitle_mode", "kinetic")
        elif style.get("semantic_highlight"):
            _default("subtitle_mode", "semantic")
        position = str(style.get("position") or "")
        if position == "middle":
            _default("subtitle_alignment", 5)
        elif position == "bottom":
            _default("subtitle_alignment", 2)
            _default("subtitle_pos_pct", 8.0)
        elif position == "top":
            _default("subtitle_alignment", 8)
            _default("subtitle_pos_pct", 8.0)
    log(f"Style preset aplicado como defaults: {preset.get('name') or label} (params explicitos vencem)")
    return merged


def _parse_lrc_or_txt(path: Path, duration: float) -> list[dict[str, Any]]:
    """Legenda .lrc (timestamps) ou .txt (linhas espalhadas) -> cues."""
    text = path.read_text(encoding="utf-8", errors="ignore")
    cues: list[dict[str, Any]] = []
    if path.suffix.lower() == ".lrc":
        stamp = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]\s*(.*)")
        for line in text.splitlines():
            m = stamp.match(line.strip())
            if m and m.group(3).strip():
                cues.append({"start": int(m.group(1)) * 60 + float(m.group(2)), "text": m.group(3).strip()})
        cues.sort(key=lambda c: c["start"])
        for i, cue in enumerate(cues):
            cue["end"] = cues[i + 1]["start"] if i + 1 < len(cues) else cue["start"] + 3.0
    else:
        fn = getattr(_extras, "parse_lyrics_input", None) if _extras is not None else None
        lines = fn(text) if fn else [ln.strip() for ln in text.splitlines() if ln.strip()]
        if lines and duration > 0:
            step = duration / len(lines)
            cues = [
                {"start": round(i * step, 3), "end": round((i + 1) * step, 3), "text": str(ln)}
                for i, ln in enumerate(lines)
            ]
    return [c for c in cues if c["end"] > c["start"]]


def _yolo_person_center(video_path: Path, at_sec: float, log: Callable[[str], None]) -> float | None:
    """Centro x (0..1) da pessoa via ultralytics+pesos locais; None = fallback.

    Nunca baixa pesos nem quebra o render: sem ultralytics/cv2/pesos locais,
    devolve None e quem chama loga o fallback cover_smart.
    """
    weights = next(
        (p for p in (DIRS["assets"] / "yolov8n.pt", DIRS["base"] / "yolov8n.pt") if p.exists()), None
    )
    try:
        import cv2  # type: ignore
        from ultralytics import YOLO  # type: ignore
    except Exception:  # noqa: BLE001
        log("yolo_center: ultralytics/cv2 nao instalados; fallback cover_smart (sem deteccao de pessoa).")
        return None
    if weights is None:
        log("yolo_center: pesos yolov8n.pt nao encontrados em assets/ (nada e baixado); fallback cover_smart.")
        return None
    try:
        cap = cv2.VideoCapture(str(video_path))
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, at_sec) * 1000.0)
        ok, frame = cap.read()
        cap.release()
        if not ok or frame is None:
            raise RuntimeError("frame nao lido")
        result = YOLO(str(weights)).predict(frame, classes=[0], verbose=False)[0]
        boxes = result.boxes.xyxy.tolist() if result.boxes is not None else []
        if not boxes:
            log("yolo_center: nenhuma pessoa detectada no frame amostrado; fallback cover_smart.")
            return None
        width = float(frame.shape[1]) or 1.0
        biggest = max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
        center = ((biggest[0] + biggest[2]) / 2.0) / width
        log(f"yolo_center: pessoa centrada em x={center:.2f} do frame ({video_path.name}).")
        return max(0.0, min(1.0, center))
    except Exception as exc:  # noqa: BLE001
        log(f"yolo_center falhou ({exc}); fallback cover_smart.")
        return None


def _generated_zoom_keyframes(
    segments: list[tuple[float, float]],
    effects: dict[str, Any],
    kick_times: list[float],
    target_duration: float,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Zoom/jump/boom do Automático viram keyframes editáveis do Manual.

    Devolve (keyframes, efeitos representados). Quem foi representado é
    desligado no snapshot do projeto p/ não aplicar duas vezes no render
    do Manual — editar o keyframe passa a mandar no efeito.
    """
    def _on(key: str) -> bool:
        v = effects.get(key)
        return bool(v) and v != "none"

    def _num(key: str, default: float) -> float:
        try:
            return float(effects.get(key, default))
        except (TypeError, ValueError):
            return default

    represented: set[str] = set()
    zoom_amount = max(0.0, min(0.35, _num("zoom_amount", 0.12))) if _on("zoom") else 0.0
    jump = 0.0
    if _on("jump_cut"):
        jump = max(0.0, min(0.18, (_num("jump_factor", 2.0) - 1.0) * 0.06))
    boom = 0.0
    if _on("beat_boom"):
        boom = max(0.0, min(0.15, _num("boom_intensity", 0.06)))
    if zoom_amount:
        represented.add("zoom")
    if jump:
        represented.add("jump_cut")
    if boom:
        represented.add("beat_boom")
    if not represented or not segments:
        return [], represented

    # Valor base em cada instante: push-in do zoom (reinicia por corte,
    # como no ffmpeg_builder) × punch alternado do jump.
    avg_dur = max(0.1, target_duration / len(segments))
    per_segment = 1 < len(segments) <= 32

    def base_at(time_: float) -> float:
        value = 1.0
        if zoom_amount:
            if per_segment:
                seg_start = max((s for s, _e in segments if s <= time_ + 1e-6),
                                default=0.0)
                local = time_ - seg_start
            else:
                local = time_
            span = avg_dur if per_segment else max(0.1, target_duration)
            value *= 1.0 + zoom_amount * min(1.0, max(0.0, local) / span)
        if jump:
            idx = sum(1 for s, _e in segments[1:] if time_ >= s - 1e-6)
            if idx % 2:
                value *= 1.0 + jump
        return round(min(3.0, value), 3)

    points: dict[float, dict[str, Any]] = {}

    def put(time_: float, value: float, easing: str) -> None:
        time_ = round(max(0.0, min(target_duration, time_)), 3)
        points[time_] = {"time": time_, "value": round(min(3.0, value), 3),
                         "easing": easing}

    easing = "linear" if zoom_amount else "step"
    put(0.0, base_at(0.0), easing)
    if per_segment or jump:
        for start, end in segments:
            put(start, base_at(start), easing)
            if zoom_amount and per_segment:
                put(min(end, start + avg_dur), base_at(min(end, start + avg_dur)),
                    "step" if jump else "linear")
    put(target_duration, base_at(target_duration), easing)
    if boom:
        beats = [b for b in kick_times if 0.0 <= b < target_duration]
        if not beats:  # sem kick detectado: pulso nas fronteiras de corte
            beats = [s for s, _e in segments[1:]]
        # Teto de keyframes da timeline: afina os pulsos se precisar.
        room = max(0, (128 - len(points)) // 2)
        if len(beats) > room and room:
            step = len(beats) / room
            beats = [beats[int(i * step)] for i in range(room)]
        for beat in beats[:room]:
            put(beat, base_at(beat) * (1.0 + boom), "ease_in_out")
            put(beat + 0.18, base_at(beat + 0.18), easing)
    keyframes = [points[k] for k in sorted(points)][:128]
    if len(keyframes) == 1 and keyframes[0]["value"] <= 1.001:
        return [], represented
    return keyframes, represented


def generate_auto_project(params: dict[str, Any]) -> dict[str, Any]:
    """Automático -> projeto editável do Manual, sem renderizar.

    Reusa o mesmo planejamento do render (preset de estilo, legendas,
    kick, plan_cut_timeline, assign_clean_clips com a mesma seed) e
    devolve {pro_timeline, params, summary, warnings}: a timeline com
    clipes/legendas/keyframes de zoom/SFX editáveis e o snapshot dos
    parâmetros do Automático p/ o Manual renderizar sem perder nada
    (efeitos convertidos em keyframe são desligados no snapshot).
    """
    if not isinstance(params, dict):
        raise ValueError("Parâmetros do Automático inválidos.")
    logs: list[str] = []
    params = _apply_style_preset(dict(params), logs.append)
    params.pop("pro_timeline", None)
    effects: dict[str, Any] = dict(params.get("effects")) if isinstance(params.get("effects"), dict) else {}
    for toggle in ("shake", "zoom", "beat_boom", "flash_beat", "jump_cut", "kinetic_lyric"):
        if params.get(toggle) is not None:
            effects.setdefault(toggle, params[toggle])
    effects = _normalize_ui_effects(effects)
    threads = max(1, int(params.get("threads", 2) or 2))
    priority_mode = str(params.get("priority_mode", "below_normal"))

    def _inside(folder: Path, rel: str, label: str) -> Path:
        root = folder.resolve()
        path = (root / rel).resolve()
        if root not in path.parents or not path.is_file():
            raise FileNotFoundError(f"{label} nao encontrado: {rel}")
        return path

    audio_rel = str(params.get("audio_file") or "").strip()
    if not audio_rel:
        raise ValueError("Selecione um arquivo de audio no Automático primeiro.")
    audio_path = _inside(DIRS["musicas"], audio_rel, "Audio")
    srt_rel = str(params.get("srt_file") or "").strip()
    srt_path = _inside(DIRS["musicas"], srt_rel, "Legenda") if srt_rel else None
    kick_rel = str(params.get("kick_file") or "").strip()
    kick_path = _inside(DIRS["musicas"], kick_rel, "Stem de kick") if kick_rel else None

    selected_raws = params.get("raw_videos") or []
    if selected_raws:
        raw_videos = [_inside(DIRS["brutos"], str(r), "Video bruto")
                      for r in selected_raws if str(r).strip()]
    else:
        raw_videos = sorted(
            p for p in DIRS["brutos"].rglob("*")
            if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
        )
    if not raw_videos:
        raise ValueError("Nenhum video bruto encontrado na pasta de dados (brutos/).")

    audio_meta = probe_media(audio_path, priority_mode=priority_mode)
    audio_start = max(0.0, float(params.get("audio_start", 0.0) or 0.0))
    req_duration = float(params.get("target_duration", 0.0) or 0.0)
    avail_audio = max(1.0, float(audio_meta["duration"]) - audio_start)
    target_duration = round(
        min(avail_audio, req_duration) if req_duration > 0
        else min(avail_audio, 30.0), 3)

    if srt_path and srt_path.suffix.lower() in (".lrc", ".txt"):
        srt_cues = [
            c for c in _parse_lrc_or_txt(srt_path, audio_start + target_duration)
            if c["end"] > audio_start and c["start"] < audio_start + target_duration
        ]
        for cue in srt_cues:
            cue["start"] = round(max(0.0, cue["start"] - audio_start), 3)
            cue["end"] = round(min(target_duration, cue["end"] - audio_start), 3)
        srt_cues = [c for c in srt_cues if c["end"] > c["start"]]
    else:
        srt_cues = parse_srt(srt_path, audio_start=audio_start,
                             target_duration=target_duration) if srt_path else []
    inline_subs = params.get("subtitles")
    if isinstance(inline_subs, list) and inline_subs:
        srt_cues = [
            {"start": max(0.0, float(c.get("start", 0)) - audio_start),
             "end": max(0.0, float(c.get("end", 0)) - audio_start),
             "text": str(c.get("text", ""))}
            for c in inline_subs
            if isinstance(c, dict) and str(c.get("text", "")).strip()
        ]
        srt_cues = [c for c in srt_cues
                    if c["end"] > c["start"] and c["start"] < target_duration]
    subtitle_mode = str(
        params.get("subtitle_mode")
        or ("kinetic" if effects.get("kinetic_lyric") else "normal")
    ).lower()
    if subtitle_mode in ("none", "off", "sem_legenda"):
        srt_cues = []

    sync_mode = str(params.get("sync_mode", "srt"))
    kick_times: list[float] = []
    beat_effects = [k for k in ("beat_boom", "flash_beat", "jump_cut")
                    if effects.get(k)]
    if sync_mode in ("kick", "hybrid") or beat_effects:
        kick_times = detect_kick_onsets(
            audio_path=kick_path or audio_path,
            audio_start=audio_start,
            duration=target_duration,
            is_kick_stem=kick_path is not None,
            min_gap=float(params.get("min_cut_dur", 0.85)),
            threads=threads,
            priority_mode=priority_mode,
        )

    min_cut_dur = max(0.35, float(params.get("min_cut_dur", 0.85)))
    max_cut_dur = max(min_cut_dur + 0.4, float(params.get("max_cut_dur", 3.6)))
    timeline = plan_cut_timeline(
        target_duration=target_duration,
        srt_cues=srt_cues,
        kick_times=kick_times,
        sync_mode=sync_mode,
        min_cut_dur=min_cut_dur,
        max_cut_dur=max_cut_dur,
    )
    assignments = assign_clean_clips(
        timeline=timeline,
        raw_videos=raw_videos,
        anti_dirty_cut=bool(params.get("anti_dirty_cut", True)),
        scene_threshold=float(params.get("scene_threshold", 0.32)),
        margin_after_cut=float(params.get("margin_after_cut", 0.45)),
        margin_before_cut=float(params.get("margin_before_cut", 0.35)),
        threads=threads,
        priority_mode=priority_mode,
        seed=int(params.get("seed", 0) or 0),
    )

    brutos_root = DIRS["brutos"].resolve()
    video_clips = []
    for a in assignments:
        duration = round(float(a["duration"]), 3)
        take = float(a.get("src_take_dur") or duration)
        video_clips.append({
            "source": a["src_path"].resolve().relative_to(brutos_root).as_posix(),
            "start": round(float(a["out_start"]), 3),
            "duration": duration,
            "source_start": round(float(a["src_start"]), 3),
            "speed": round(max(0.25, min(4.0, take / duration if duration else 1.0)), 3),
            "label": a["src_path"].stem,
        })
    captions = [
        {"start": round(float(c["start"]), 3),
         "end": round(min(float(c["end"]), target_duration), 3),
         "text": str(c["text"])}
        for c in srt_cues if float(c["start"]) < target_duration
    ]
    captions = [c for c in captions if c["end"] > c["start"]]

    zoom_keyframes, represented = _generated_zoom_keyframes(
        timeline, effects, kick_times, target_duration)

    warnings: list[str] = []
    sfx: list[dict[str, Any]] = []
    sfx_rel = str(params.get("sfx_file") or "").strip()
    if sfx_rel:
        _inside(DIRS["musicas"], sfx_rel, "SFX")
        starts = [c["start"] for c in video_clips[1:]]
        if len(starts) > 64:
            step = len(starts) / 64
            starts = [starts[int(i * step)] for i in range(64)]
        sfx = [{"source": sfx_rel, "start": round(s, 3), "duration": 0.6,
                "volume": 0.8, "label": Path(sfx_rel).stem} for s in starts]
        if not sfx:
            warnings.append("SFX escolhido, mas só há um corte: nada p/ marcar.")
    else:
        warnings.append(
            "Sem SFX gerado: escolha um SFX nos cortes no Automático "
            "ou adicione na trilha A1 do Manual.")
    if represented:
        warnings.append(
            "Zoom/jump/boom viraram keyframes editáveis e foram "
            "desligados no projeto p/ não aplicar duas vezes.")
    if effects.get("flash_beat"):
        warnings.append(
            "Flash no beat continua como efeito do projeto "
            "(não vira item de timeline).")

    # Snapshot: mesmos parâmetros, com o que virou keyframe desligado.
    snapshot = json.loads(json.dumps(params))
    snap_effects = dict(snapshot.get("effects")) if isinstance(snapshot.get("effects"), dict) else {}
    if "zoom" in represented:
        snap_effects["zoom"] = False
        snapshot["zoom"] = False
    if "jump_cut" in represented:
        snap_effects["jump"] = 0
        snap_effects["jump_cut"] = False
        snapshot["jump_cut"] = False
    if "beat_boom" in represented:
        snap_effects["boom"] = 0
        snap_effects["beat_boom"] = False
        snapshot["beat_boom"] = False
    if snap_effects:
        snapshot["effects"] = snap_effects
    snapshot["target_duration"] = target_duration

    pro = normalize_pro_timeline({
        "enabled": True,
        "video_clips": video_clips,
        "captions": captions,
        "zoom_keyframes": zoom_keyframes,
        "sfx": sfx,
    })
    if not pro["video_clips"]:
        raise ValueError("O Automático não gerou nenhum corte p/ abrir no Manual.")
    return {
        "ok": True,
        "pro_timeline": pro,
        "params": snapshot,
        "summary": pro_summary(pro),
        "warnings": warnings,
        "logs": logs,
    }


@dataclass
class RenderJobState:
    job_id: str
    status: str = "queued"  # queued | running | done | error | cancelled
    stage: str = "Aguardando"
    progress: float = 0.0  # 0..100
    eta_seconds: Optional[float] = None
    output_file: Optional[str] = None
    output_url: Optional[str] = None
    error: Optional[str] = None
    logs: list[str] = field(default_factory=list)
    cancel_requested: bool = False
    started_at: float = field(default_factory=time.time)
    project_name: str = ""
    queue_position: int = 0  # 0 = rodando/terminado; >=1 = posicao na fila

    def add_log(self, msg: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.logs.append(f"[{stamp}] {msg}")
        if len(self.logs) > 250:
            self.logs = self.logs[-250:]

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "stage": self.stage,
            "progress": round(self.progress, 1),
            "eta_seconds": round(self.eta_seconds, 1) if self.eta_seconds is not None else None,
            "output_file": self.output_file,
            "output_url": self.output_url,
            "error": self.error,
            "project_name": self.project_name,
            "queue_position": self.queue_position,
            "logs": self.logs[-60:],
        }


def run_render_pipeline(
    params: dict[str, Any],
    state: RenderJobState,
    on_update: Optional[Callable[[RenderJobState], None]] = None,
) -> Path:
    """Executa todo o pipeline de video com controle de recursos e limpeza garantida de temp/."""
    ensure_directories_and_env()
    ffmpeg_bin, _ = resolve_ffmpeg_binaries()

    job_temp_dir = DIRS["temp"] / f"job_{state.job_id}_{uuid.uuid4().hex[:6]}"
    job_temp_dir.mkdir(parents=True, exist_ok=True)
    render_start_ts = time.time()

    def notify() -> None:
        if on_update:
            on_update(state)

    def update_eta(pct: float) -> None:
        elapsed = time.time() - render_start_ts
        if pct > 0.03:
            total_est = elapsed / pct
            state.eta_seconds = max(0.0, total_est - elapsed)

    try:
        state.status = "running"
        state.stage = "Preparando arquivos e parametros"
        state.progress = 2.0
        state.add_log("Iniciando pipeline com isolamento em E:\\BebezaoCUTS")
        notify()

        params = _apply_style_preset(params, state.add_log)
        effects: dict[str, Any] = dict(params.get("effects")) if isinstance(params.get("effects"), dict) else {}
        # toggles soltos viram effects (sem sobrescrever effects explicito)
        for toggle in ("shake", "zoom", "beat_boom", "flash_beat", "jump_cut", "kinetic_lyric"):
            if params.get(toggle) is not None:
                effects.setdefault(toggle, params[toggle])
        effects = _normalize_ui_effects(effects)
        pro = normalize_pro_timeline(params.get("pro_timeline"))
        if pro["enabled"]:
            summary = pro_summary(pro)
            state.add_log(
                "Timeline Pro: "
                f"{summary['video_clips']} clipes, {summary['captions']} legendas, "
                f"{summary['zoom_keyframes']} keyframes de zoom, {summary['sfx']} SFX "
                f"({summary['duration']:.1f}s)"
            )
            if pro["zoom_keyframes"]:
                effects["pro_zoom_keyframes"] = pro["zoom_keyframes"]

        # Parametros basicos
        preset_key = params.get("preset_key", "4_5_turbo_360")
        preset = QUALITY_PRESETS.get(preset_key, QUALITY_PRESETS["4_5_turbo_360"])

        width = int(preset["width"])
        height = int(preset["height"])
        fps = clamp_fps(params.get("fps") or effects.get("fps") or preset["fps"], default=int(preset["fps"]))
        crf = int(preset["crf"])
        enc_preset = str(preset["preset"])
        audio_bitrate = str(preset["audio_bitrate"])

        threads = max(1, int(params.get("threads", 2)))
        priority_mode = str(params.get("priority_mode", "below_normal"))

        audio_rel = str(params.get("audio_file") or "").strip()
        if not audio_rel:
            raise ValueError("Selecione um arquivo de audio em E:\\BebezaoCUTS\\musicas.")
        audio_path = (DIRS["musicas"] / audio_rel).resolve()
        if not audio_path.exists():
            raise FileNotFoundError(f"Audio nao encontrado: {audio_path}")

        srt_rel = str(params.get("srt_file") or "").strip()
        srt_path = (DIRS["musicas"] / srt_rel).resolve() if srt_rel else None
        if srt_path and not srt_path.exists():
            raise FileNotFoundError(f"Legenda nao encontrada: {srt_path}")

        kick_rel = str(params.get("kick_file") or "").strip()
        kick_path = (DIRS["musicas"] / kick_rel).resolve() if kick_rel else None
        if kick_path and not kick_path.exists():
            raise FileNotFoundError(f"Stem de kick nao encontrado: {kick_path}")

        # Videos brutos selecionados ou toda a pasta brutos/
        selected_raws = params.get("raw_videos") or []
        if selected_raws:
            raw_videos = [(DIRS["brutos"] / r).resolve() for r in selected_raws if (DIRS["brutos"] / r).exists()]
        else:
            raw_videos = sorted(
                p for p in DIRS["brutos"].rglob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
            )
        if pro["video_clips"]:
            raw_videos = [
                (DIRS["brutos"] / c["source"]).resolve() for c in pro["video_clips"]
            ]
        if not raw_videos:
            raise ValueError("Nenhum video bruto encontrado na pasta de dados (brutos/).")

        audio_meta = probe_media(audio_path, priority_mode=priority_mode)
        audio_start = max(0.0, float(params.get("audio_start", 0.0) or 0.0))
        req_duration = float(params.get("target_duration", 0.0) or 0.0)
        avail_audio = max(1.0, audio_meta["duration"] - audio_start)
        target_duration = round(min(avail_audio, req_duration) if req_duration > 0 else min(avail_audio, 30.0), 3)
        if pro["video_clips"]:
            # A timeline manda na duracao (limitada ao audio disponivel).
            pro_end = max(c["start"] + c["duration"] for c in pro["video_clips"])
            if pro_end > avail_audio:
                state.add_log(
                    f"Timeline Pro ({pro_end:.1f}s) maior que o audio disponivel "
                    f"({avail_audio:.1f}s); cortando no fim do audio."
                )
            target_duration = round(min(avail_audio, pro_end), 3)

        state.add_log(
            f"Preset: {preset['label']} | FPS: {fps} | Threads FFmpeg: {threads} | Prioridade: {priority_mode}"
        )
        state.add_log(f"Audio: {audio_path.name} (inicio {audio_start:.1f}s, duracao alvo {target_duration:.1f}s)")
        notify()

        # Etapa 1: Analise SRT + Kick + Anti-corte-sujo (5% -> 28%)
        state.stage = "Analisando legenda, ritmo e cortes seguros"
        state.progress = 8.0
        notify()

        if srt_path and srt_path.suffix.lower() in (".lrc", ".txt"):
            srt_cues = [
                c for c in _parse_lrc_or_txt(srt_path, audio_start + target_duration)
                if c["end"] > audio_start and c["start"] < audio_start + target_duration
            ]
            for cue in srt_cues:  # tempos relativos ao trecho
                cue["start"] = round(max(0.0, cue["start"] - audio_start), 3)
                cue["end"] = round(min(target_duration, cue["end"] - audio_start), 3)
            srt_cues = [c for c in srt_cues if c["end"] > c["start"]]
        else:
            srt_cues = parse_srt(srt_path, audio_start=audio_start, target_duration=target_duration) if srt_path else []
        inline_subs = params.get("subtitles")
        if isinstance(inline_subs, list) and inline_subs:
            srt_cues = [
                {"start": max(0.0, float(c.get("start", 0)) - audio_start),
                 "end": max(0.0, float(c.get("end", 0)) - audio_start),
                 "text": str(c.get("text", ""))}
                for c in inline_subs if isinstance(c, dict) and str(c.get("text", "")).strip()
            ]
            srt_cues = [c for c in srt_cues if c["end"] > c["start"] and c["start"] < target_duration]
        if pro["captions"]:
            # Trilha de legenda da Pro e o tempo de saida (0 = inicio).
            srt_cues = [
                {
                    "start": c["start"],
                    "end": min(c["end"], target_duration),
                    "text": c["text"],
                }
                for c in pro["captions"]
                if c["start"] < target_duration
            ]
            srt_cues = [c for c in srt_cues if c["end"] > c["start"]]
        subtitle_mode = str(
            params.get("subtitle_mode") or ("kinetic" if effects.get("kinetic_lyric") else "normal")
        ).lower()
        if pro["captions"] and subtitle_mode in ("none", "off", "sem_legenda"):
            subtitle_mode = "normal"
            state.add_log("Legenda da Timeline Pro ligada (modo sem legenda ignorado).")
        if subtitle_mode in ("none", "off", "sem_legenda"):
            # Sem legenda (subtitle_mode none): ignora .srt/letra inline e corta
            # só no beat, sem frase guiando corte nem texto no .ass.
            if srt_cues:
                state.add_log(f"Sem legenda: {len(srt_cues)} frases ignoradas (modo none).")
            srt_cues = []
            subtitle_mode = "none"
        state.add_log(f"Legendas carregadas no trecho: {len(srt_cues)} frases")

        sync_mode = str(params.get("sync_mode", "srt"))
        kick_times: list[float] = []
        if sync_mode in ("kick", "hybrid"):
            guide_audio = kick_path or audio_path
            state.add_log(f"Detectando pulsos ritmicos em: {guide_audio.name}")
            notify()
            kick_times = detect_kick_onsets(
                audio_path=guide_audio,
                audio_start=audio_start,
                duration=target_duration,
                is_kick_stem=kick_path is not None,
                min_gap=float(params.get("min_cut_dur", 0.85)),
                threads=threads,
                priority_mode=priority_mode,
            )
            state.add_log(f"Pulsos de kick detectados: {len(kick_times)}")

        # Effects no beat (boom/flash/jump) precisam de beat_times mesmo com sync por SRT.
        beat_effects = [k for k in ("beat_boom", "flash_beat", "jump_cut") if effects.get(k)]
        if beat_effects and not kick_times:
            kick_times = detect_kick_onsets(
                audio_path=kick_path or audio_path,
                audio_start=audio_start,
                duration=target_duration,
                is_kick_stem=kick_path is not None,
                min_gap=float(params.get("min_cut_dur", 0.85)),
                threads=threads,
                priority_mode=priority_mode,
            )
            state.add_log(f"Beat times p/ effects ({', '.join(beat_effects)}): {len(kick_times)} pulsos")

        min_cut_dur = max(0.35, float(params.get("min_cut_dur", 0.85)))
        max_cut_dur = max(min_cut_dur + 0.4, float(params.get("max_cut_dur", 3.6)))
        transition_mode = str(params.get("transition_mode", "cut_bounce"))

        def _on_scene_status(msg: str) -> None:
            state.add_log(msg)
            notify()

        if pro["video_clips"]:
            # Clipes explicitos da Timeline Pro: sem sorteio/anti-corte;
            # buraco entre clipes vira preto, velocidade e do usuario.
            assignments = []
            cursor = 0.0
            brutos_root = DIRS["brutos"].resolve()
            for clip in pro["video_clips"]:
                if clip["start"] >= target_duration:
                    break
                if clip["start"] > cursor + 0.01:
                    gap = round(min(clip["start"], target_duration) - cursor, 3)
                    assignments.append(
                        {"duration": gap, "src_path": None, "src_start": 0.0,
                         "src_take_dur": gap, "speed_factor": 1.0,
                         "src_width": width, "src_height": height, "black": True}
                    )
                    cursor = round(cursor + gap, 3)
                src_path = (DIRS["brutos"] / clip["source"]).resolve()
                if brutos_root not in src_path.parents or not src_path.is_file():
                    raise FileNotFoundError(
                        f"Clipe da Timeline Pro nao encontrado em brutos/: {clip['source']}"
                    )
                meta = probe_media(src_path, priority_mode=priority_mode)
                dur = round(min(clip["duration"], target_duration - cursor), 3)
                if dur <= 0.01:
                    continue
                take = round(dur * clip["speed"], 3)
                avail_src = float(meta.get("duration") or 0.0) - clip["source_start"]
                if avail_src < take - 0.05:
                    raise ValueError(
                        f"Clipe {clip['source']}: pede {take:.1f}s a partir de "
                        f"{clip['source_start']:.1f}s, mas so restam {max(0.0, avail_src):.1f}s."
                    )
                assignments.append(
                    {"duration": dur, "src_path": src_path,
                     "src_start": clip["source_start"], "src_take_dur": take,
                     # setpts=factor*PTS: speed 2x -> factor 0.5
                     "speed_factor": round(1.0 / clip["speed"], 4),
                     "src_width": int(meta.get("width") or width),
                     "src_height": int(meta.get("height") or height)}
                )
                cursor = round(cursor + dur, 3)
            if cursor < target_duration - 0.01:
                gap = round(target_duration - cursor, 3)
                assignments.append(
                    {"duration": gap, "src_path": None, "src_start": 0.0,
                     "src_take_dur": gap, "speed_factor": 1.0,
                     "src_width": width, "src_height": height, "black": True}
                )
            timeline = [(0.0, target_duration)]
            state.add_log(f"Timeline Pro montada: {len(assignments)} segmentos")
        else:
            timeline = plan_cut_timeline(
                target_duration=target_duration,
                srt_cues=srt_cues,
                kick_times=kick_times,
                sync_mode=sync_mode,
                min_cut_dur=min_cut_dur,
                max_cut_dur=max_cut_dur,
            )
            state.add_log(f"Linha do tempo planejada: {len(timeline)} cortes limpos")
            assignments = assign_clean_clips(
                timeline=timeline,
                raw_videos=raw_videos,
                anti_dirty_cut=bool(params.get("anti_dirty_cut", True)),
                scene_threshold=float(params.get("scene_threshold", 0.32)),
                margin_after_cut=float(params.get("margin_after_cut", 0.45)),
                margin_before_cut=float(params.get("margin_before_cut", 0.35)),
                threads=threads,
                priority_mode=priority_mode,
                seed=int(params.get("seed", 0) or 0),
                on_status=_on_scene_status,
            )
            sample_cuts = ", ".join(
                f"{a['src_path'].stem}@{a['src_start']:.1f}s" for a in assignments[:6]
            )
            state.add_log(
                f"Cortes aleatorios ({len(assignments)}x): {sample_cuts}"
                f"{'...' if len(assignments) > 6 else ''}"
            )
        state.progress = 15.0
        notify()
        xfade_overlap = (
            0.10 if (transition_mode == "xfade_micro" and len(assignments) > 1) else 0.0
        )
        framing_mode = str(params.get("framing_mode", "cover_smart"))

        # Enquadramento manual (Bebezão): offsets -1..1 (ou %), zoom >=1, stretch.
        def _frac(value: Any, default: float = 0.0) -> float:
            try:
                v = float(value)
            except (TypeError, ValueError):
                return default
            return max(-1.0, min(1.0, v / 100.0 if abs(v) > 1.0 else v))

        auto_framing = bool(params.get("auto_framing", True))
        auto_stretch = bool(params.get("auto_stretch", True))
        manual_x = _frac(params.get("manual_x"))
        manual_y = _frac(params.get("manual_y"))
        manual_zoom = max(1.0, min(4.0, float(params.get("manual_zoom") or 1.0)))
        manual_stretch = max(0.5, min(2.0, float(params.get("manual_stretch") or 1.0)))
        manual_requested = (not auto_framing) or manual_x or manual_y or manual_zoom > 1.0 or manual_stretch != 1.0
        if not auto_stretch and framing_mode == "fit_soft_stretch":
            framing_mode = "cover_smart"
            state.add_log("auto_stretch desligado: fit_soft_stretch virou cover_smart (sem esticar).")
        if bool(params.get("yolo_center")) and assignments and assignments[0].get("src_path"):
            center = _yolo_person_center(
                assignments[0]["src_path"], float(assignments[0].get("src_start", 0.0)), state.add_log
            )
            if center is not None:
                effects["yolo_center_x"] = round(center, 3)
                if auto_framing and not manual_x:
                    manual_x = _frac((center - 0.5) * 2.0)
                    manual_requested = True
            elif framing_mode not in ("anime_pan", "blur_pad"):
                framing_mode = "cover_smart"
        anime_curve = str(params.get("anime_curve", "linear"))
        anime_directions = str(params.get("anime_directions", "all"))
        anime_overscan = float(params.get("anime_overscan", 1.18))
        anime_speed_raw = params.get("anime_speed_pct")
        anime_speed_pct = float(anime_speed_raw) if anime_speed_raw is not None else None
        anime_travel = float(params.get("anime_travel_pct", 75.0)) / 100.0

        if framing_mode == "anime_pan":
            anime_frequency = str(params.get("anime_frequency", "always"))
            assign_anime_directions(
                assignments,
                direction_pool=anime_directions,
                frequency=anime_frequency,
                seed=int(params.get("seed", 0) or 0),
            )
            sample_dirs = ", ".join(
                (a["motion"]["label"] if a.get("motion") else "Parado") for a in assignments[:6]
            )
            spd_desc = f"vel {anime_speed_pct:.0f}%" if anime_speed_pct is not None else f"desloc {anime_travel * 100:.0f}%"
            state.add_log(
                f"Modo Anime ({anime_curve}, {spd_desc}, freq {anime_frequency}, folga {anime_overscan:.2f}x): {sample_dirs}{'...' if len(assignments) > 6 else ''}"
            )

        state.progress = 28.0
        update_eta(0.25)
        notify()

        # Etapa 2: Preparo em etapas dos clipes curtos em temp/ (28% -> 65%)
        state.stage = "Preparando e enquadrando clipes em etapas"
        micro_bounce_ms = int(params.get("micro_bounce_ms", 110))
        segment_paths: list[Path] = []
        segment_durations: list[float] = []

        manual_kwargs: dict[str, Any] = {}
        if manual_requested:
            manual_kwargs, unsupported = _supported_kwargs(
                build_segment_command,
                {
                    "manual_x": manual_x,
                    "manual_y": manual_y,
                    "manual_zoom": manual_zoom,
                    "manual_stretch": manual_stretch,
                    "auto_framing": auto_framing,
                    "auto_stretch": auto_stretch,
                },
            )
            unsupported_manual = [u for u in unsupported if u.startswith("manual_")]
            if unsupported_manual:
                effects.setdefault("manual_zoom", manual_zoom)
                effects.setdefault("manual_stretch", manual_stretch)
                state.add_log(
                    "Framing manual parcial: builder nao aceita "
                    f"{', '.join(unsupported_manual)}; offsets nao aplicados no crop."
                )
            elif manual_kwargs:
                state.add_log(
                    f"Framing manual aplicado no crop: x={manual_x:.2f} y={manual_y:.2f} "
                    f"zoom={manual_zoom:.2f} stretch={manual_stretch:.2f}"
                )
            else:
                state.add_log(
                    f"Framing manual aplicado: x={manual_x:.2f} y={manual_y:.2f} "
                    f"zoom={manual_zoom:.2f} stretch={manual_stretch:.2f}"
                )

        total_segs = len(assignments)
        for idx, seg in enumerate(assignments):
            if state.cancel_requested:
                raise RuntimeError("Render cancelado pelo usuario.")

            extra = xfade_overlap if idx < total_segs - 1 else 0.0
            seg_dur = round(seg["duration"] + extra, 3)
            seg_out = job_temp_dir / f"seg_{idx:03d}.mp4"

            if seg.get("black") or seg["src_path"] is None:
                cmd = build_black_segment_command(
                    ffmpeg_bin=ffmpeg_bin, out_path=seg_out, target_dur=seg_dur,
                    dst_w=width, dst_h=height, fps=fps, threads=threads,
                )
                res = run_command(cmd, priority_mode=priority_mode, check=False)
                if res.returncode != 0:
                    raise RuntimeError(f"Erro no segmento preto: {res.stderr[-800:]}")
                segment_paths.append(seg_out)
                segment_durations.append(seg_dur)
                state.progress = 28.0 + ((idx + 1) / total_segs) * 37.0
                notify()
                continue
            cmd = build_segment_command(
                ffmpeg_bin=ffmpeg_bin,
                src_path=seg["src_path"],
                out_path=seg_out,
                src_start=seg["src_start"],
                src_take_dur=min(seg["src_take_dur"] + extra, seg["src_take_dur"] + 0.15),
                target_dur=seg_dur,
                speed_factor=seg["speed_factor"],
                src_w=seg["src_width"],
                src_h=seg["src_height"],
                dst_w=width,
                dst_h=height,
                fps=fps,
                framing_mode=framing_mode,
                micro_bounce_ms=micro_bounce_ms,
                threads=threads,
                motion=seg.get("motion"),
                anime_curve=anime_curve,
                anime_overscan=anime_overscan,
                anime_travel=anime_travel,
                anime_speed_pct=anime_speed_pct,
                **manual_kwargs,
            )
            res = run_command(cmd, priority_mode=priority_mode, check=False)
            if res.returncode != 0:
                raise RuntimeError(f"Erro ao preparar clipe {seg['src_path'].name}: {res.stderr[-800:]}")

            segment_paths.append(seg_out)
            segment_durations.append(seg_dur)

            frac = (idx + 1) / total_segs
            state.progress = 28.0 + frac * 37.0
            update_eta(state.progress / 100.0)
            if idx == 0 or (idx + 1) % 3 == 0 or idx + 1 == total_segs:
                state.add_log(f"Clipes normalizados: {idx + 1}/{total_segs}")
            notify()

        # Concat file dentro de job_temp_dir
        concat_file = job_temp_dir / "concat.txt"
        concat_lines = [f"file '{p.name}'" for p in segment_paths]
        concat_file.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")

        # Etapa 3: Geracao da legenda .ass e composicao final (65% -> 98%)
        state.stage = "Gerando legenda e renderizando video final"
        state.progress = 68.0
        notify()

        font_choice = str(params.get("subtitle_font", "Comic Sans MS")).strip() or "Comic Sans MS"
        if font_choice.lower().endswith((".ttf", ".otf")):
            font_path = (DIRS["assets"] / font_choice).resolve()
            if not font_path.exists():
                font_path = (DIRS["assets_fonts"] / Path(font_choice).name).resolve()
            resolved_font = read_font_family_name(font_path) if font_path.exists() else "Comic Sans MS"
        else:
            # Nome de familia (ex. VT323/Oswald dos style presets) -> arquivo em assets/fonts
            match = next(
                (
                    p
                    for p in sorted(DIRS["assets_fonts"].glob("*"))
                    if p.suffix.lower() in (".ttf", ".otf")
                    and p.stem.lower().replace("-", "").replace("_", "").replace(" ", "")
                    == font_choice.lower().replace("-", "").replace("_", "").replace(" ", "")
                ),
                None,
            ) if DIRS["assets_fonts"].exists() else None
            resolved_font = read_font_family_name(match) if match else font_choice

        cta_mode = str(params.get("cta_mode", "off"))
        cover_rel = str(params.get("cover_file") or "").strip()
        cover_path = (DIRS["assets"] / cover_rel).resolve() if cover_rel else None
        if cover_path and not cover_path.exists():
            cover_path = None

        cta_outro_dur = max(1.0, min(8.0, float(params.get("cta_outro_dur", 2.8))))
        cta_outro_trigger = str(params.get("cta_outro_trigger", "after_last_srt"))

        outro_start: Optional[float] = None
        if cta_mode == "outro":
            if cta_outro_trigger == "after_last_srt" and srt_cues:
                last_srt_end = max(c["end"] for c in srt_cues)
                if target_duration - last_srt_end >= 0.45:
                    outro_start = round(last_srt_end, 3)
                    state.add_log(
                        f"Outro sincronizada com fim da ultima legenda em {outro_start:.2f}s (ate {target_duration:.2f}s)"
                    )
                else:
                    outro_start = round(max(0.0, target_duration - cta_outro_dur), 3)
                    state.add_log(
                        f"Ultima legenda termina muito perto do fim ({last_srt_end:.2f}s); usando duracao fixa da outro ({cta_outro_dur:.1f}s)."
                    )
            else:
                outro_start = round(max(0.0, target_duration - cta_outro_dur), 3)

        ass_path = job_temp_dir / "subs.ass"
        subtitle_kwargs, sub_unsupported = _supported_kwargs(
            generate_ass_file,
            {
                "subtitle_mode": subtitle_mode,
                "highlight_color": params.get("highlight_color") or "#FFD200",
                "kinetic_colors": bool(
                    params.get("kinetic_colors", effects.get("kinetic_colors", False))
                ),
                "kinetic_emoji": bool(params.get("kinetic_emoji", effects.get("kinetic_emoji", False))),
                "max_words_chunk": int(
                    params.get("max_words_chunk") or params.get("max_words_per_chunk") or 4
                ),
                "subtitle_color": params.get("subtitle_color") or "#FFFFFF",
                "outline_color": params.get("outline_color"),
            },
        )
        if sub_unsupported and (
            subtitle_mode != "normal" or params.get("subtitle_color") or params.get("highlight_color")
        ):
            state.add_log(
                "Legenda: subtitle_ass atual nao aceita "
                f"{', '.join(sub_unsupported)}; modo '{subtitle_mode}'/cores pedidos nao aplicados ainda."
            )
        generate_ass_file(
            out_path=ass_path,
            cues=srt_cues,
            width=width,
            height=height,
            total_duration=target_duration,
            font_name=resolved_font,
            lowercase=bool(params.get("subtitle_lowercase", True)),
            font_size_pct=float(params.get("subtitle_size_pct", 5.8)),
            scale_y=float(params.get("subtitle_scale_y", 1.10)),
            vertical_pos_pct=float(params.get("subtitle_pos_pct", 14.0)),
            alignment=int(params.get("subtitle_alignment", 5)),
            bounce_ms=int(params.get("subtitle_bounce_ms", 115)),
            fade_in_ms=int(params.get("subtitle_fade_in_ms", 90)),
            fade_out_ms=int(params.get("subtitle_fade_out_ms", 150)),
            cta_mode=cta_mode,
            track_title=str(params.get("track_title", "")).strip(),
            artist_name=str(params.get("artist_name", "")).strip(),
            cta_text=str(params.get("cta_text", "Ouça no Spotify")).strip(),
            cta_outro_dur=cta_outro_dur,
            outro_start=outro_start,
            has_cover=cover_path is not None,
            **subtitle_kwargs,
        )

        proj_name = _sanitize_slug(str(params.get("project_name") or audio_path.stem))
        ts_label = time.strftime("%Y%m%d_%H%M%S")
        out_filename = f"{proj_name}_{preset_key}_{ts_label}.mp4"
        out_path = DIRS["renders"] / out_filename

        sfx_clips: list[dict[str, Any]] = []
        musicas_root = DIRS["musicas"].resolve()
        for clip in pro["sfx"]:
            sfx_path = (DIRS["musicas"] / clip["source"]).resolve()
            if musicas_root not in sfx_path.parents or not sfx_path.is_file():
                raise FileNotFoundError(
                    f"SFX da Timeline Pro nao encontrado em musicas/: {clip['source']}"
                )
            sfx_clips.append({**clip, "path": sfx_path})
        final_kwargs, final_unsupported = _supported_kwargs(
            build_final_compose_command,
            {"effects": effects, "beat_times": list(kick_times), "sfx_clips": sfx_clips},
        )
        if final_unsupported and (effects or kick_times):
            state.add_log(
                "Effects: ffmpeg_builder final atual nao aceita "
                f"{', '.join(final_unsupported)}; effects pedidos ({', '.join(sorted(effects)) or 'nenhum'}) "
                "nao aplicados nesta composicao."
            )
        elif effects:
            state.add_log(
                f"Effects na composicao final: {', '.join(sorted(effects))} | beat_times={len(kick_times)}"
            )
        final_cmd = build_final_compose_command(
            ffmpeg_bin=ffmpeg_bin,
            concat_file=concat_file,
            segment_paths=segment_paths,
            segment_durations=segment_durations,
            audio_path=audio_path,
            audio_start=audio_start,
            total_duration=target_duration,
            ass_filename=ass_path.name,
            assets_dir=DIRS["assets"],
            out_path=out_path,
            width=width,
            height=height,
            fps=fps,
            crf=crf,
            preset=enc_preset,
            audio_bitrate=audio_bitrate,
            threads=threads,
            vignette_strength=float(params.get("vignette_strength", 0.45)),
            transition_mode=transition_mode,
            cta_mode=cta_mode,
            cover_path=cover_path,
            cta_outro_dur=cta_outro_dur,
            outro_start=outro_start,
            **final_kwargs,
        )

        state.add_log(f"Renderizando saida final: {out_filename}")
        notify()

        def _on_ffmpeg_progress(pct: float, speed_str: str) -> None:
            state.progress = 68.0 + pct * 30.0
            update_eta(state.progress / 100.0)
            if speed_str:
                state.stage = f"Renderizando video final ({speed_str})"
            notify()

        run_ffmpeg_with_progress(
            cmd=final_cmd,
            total_duration=target_duration,
            cwd=job_temp_dir,
            priority_mode=priority_mode,
            on_progress=_on_ffmpeg_progress,
            cancel_check=lambda: state.cancel_requested,
        )

        state.status = "done"
        state.stage = "Concluido!"
        state.progress = 100.0
        state.eta_seconds = 0.0
        state.output_file = str(out_path)
        state.output_url = f"/renders/{out_filename}"
        elapsed = time.time() - render_start_ts
        state.add_log(f"Render finalizado em {elapsed:.1f}s -> {out_path}")
        notify()
        return out_path

    except Exception as exc:
        state.status = "cancelled" if state.cancel_requested else "error"
        state.stage = "Cancelado" if state.cancel_requested else "Erro no render"
        state.error = str(exc)
        state.add_log(f"[ERRO] {exc}")
        notify()
        raise
    finally:
        # Limpeza automatica garantida dos arquivos temporarios sem tocar em C:
        cleanup_temp_dir(job_temp_dir)
        state.add_log("Arquivos temporarios em E:\\BebezaoCUTS\\temp limpos.")
        notify()
