"""Timeline Pro: normalizacao/validacao do payload ``pro_timeline``.

Formato (UI aba Pro -> /api/render):

    {
      "enabled": true,
      "video_clips": [{"source": "clipe.mp4", "start": 0, "duration": 3,
                       "source_start": 1.2, "speed": 1.0, "label": "..."}],
      "captions":    [{"start": 0, "end": 2, "text": "..."}],
      "zoom_keyframes": [{"time": 0, "value": 1.0, "easing": "linear"}],
      "sfx":         [{"source": "whoosh.mp3", "start": 1.5,
                       "duration": 0.8, "volume": 0.8}]
    }

Tudo e clampado/limitado aqui (nunca confiar no cliente): clipes de
video nao podem se sobrepor (buraco vira preto no render), keyframes
de zoom ficam em 1..3x e SFX em volume 0..2. Sem ``enabled`` ou sem
nenhuma trilha, devolve ``enabled=False`` e o render segue o fluxo
automatico de sempre.
"""

from __future__ import annotations

from typing import Any

MAX_VIDEO_CLIPS = 200
MAX_CAPTIONS = 500
MAX_KEYFRAMES = 128
MAX_SFX = 64
MAX_TIMELINE_SEC = 3600.0
EASINGS = ("linear", "ease_in_out", "step")


def _num(value: Any, default: float = 0.0) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v if v == v and abs(v) != float("inf") else default


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def normalize_pro_timeline(raw: Any) -> dict[str, Any]:
    """Valida/clampa o payload; ValueError com mensagem legivel se invalido."""
    empty = {
        "enabled": False,
        "video_clips": [],
        "captions": [],
        "zoom_keyframes": [],
        "sfx": [],
        "duration": 0.0,
    }
    if not isinstance(raw, dict) or not raw.get("enabled"):
        return empty

    clips: list[dict[str, Any]] = []
    for item in (raw.get("video_clips") or [])[:MAX_VIDEO_CLIPS]:
        if not isinstance(item, dict):
            continue
        source = str(item.get("source") or "").strip()
        duration = _clamp(_num(item.get("duration")), 0.1, MAX_TIMELINE_SEC)
        if not source:
            continue
        clips.append(
            {
                "source": source,
                "start": round(_clamp(_num(item.get("start")), 0.0, MAX_TIMELINE_SEC), 3),
                "duration": round(duration, 3),
                "source_start": round(_clamp(_num(item.get("source_start")), 0.0, MAX_TIMELINE_SEC), 3),
                "speed": round(_clamp(_num(item.get("speed"), 1.0), 0.25, 4.0), 3),
                "label": str(item.get("label") or "")[:80],
            }
        )
    clips.sort(key=lambda c: c["start"])
    for prev, cur in zip(clips, clips[1:]):
        if cur["start"] < prev["start"] + prev["duration"] - 0.01:
            raise ValueError(
                "Timeline Pro: clipes de video sobrepostos "
                f"({prev['source']} e {cur['source']}); ajuste os tempos."
            )

    captions: list[dict[str, Any]] = []
    for item in (raw.get("captions") or [])[:MAX_CAPTIONS]:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        start = _clamp(_num(item.get("start")), 0.0, MAX_TIMELINE_SEC)
        end = _clamp(_num(item.get("end"), start + 1.0), 0.0, MAX_TIMELINE_SEC)
        if text and end > start:
            captions.append(
                {"start": round(start, 3), "end": round(end, 3), "text": text[:300]}
            )
    captions.sort(key=lambda c: c["start"])

    keyframes: list[dict[str, Any]] = []
    for item in (raw.get("zoom_keyframes") or [])[:MAX_KEYFRAMES]:
        if not isinstance(item, dict):
            continue
        easing = str(item.get("easing") or "linear").lower()
        keyframes.append(
            {
                "time": round(_clamp(_num(item.get("time")), 0.0, MAX_TIMELINE_SEC), 3),
                "value": round(_clamp(_num(item.get("value"), 1.0), 1.0, 3.0), 3),
                "easing": easing if easing in EASINGS else "linear",
            }
        )
    keyframes.sort(key=lambda k: k["time"])
    # tempos duplicados: o ultimo vence (UI arrastando por cima)
    deduped: list[dict[str, Any]] = []
    for kf in keyframes:
        if deduped and abs(deduped[-1]["time"] - kf["time"]) < 0.001:
            deduped[-1] = kf
        else:
            deduped.append(kf)
    keyframes = deduped
    if len(keyframes) == 1 and keyframes[0]["value"] <= 1.001:
        keyframes = []  # zoom 1x sozinho nao faz nada

    sfx: list[dict[str, Any]] = []
    for item in (raw.get("sfx") or [])[:MAX_SFX]:
        if not isinstance(item, dict):
            continue
        source = str(item.get("source") or "").strip()
        if not source:
            continue
        sfx.append(
            {
                "source": source,
                "start": round(_clamp(_num(item.get("start")), 0.0, MAX_TIMELINE_SEC), 3),
                "duration": round(_clamp(_num(item.get("duration"), 1.0), 0.05, 120.0), 3),
                "volume": round(_clamp(_num(item.get("volume"), 0.8), 0.0, 2.0), 3),
                "label": str(item.get("label") or "")[:80],
            }
        )
    sfx.sort(key=lambda s: s["start"])

    if not clips and not captions and not keyframes and not sfx:
        return empty

    duration = 0.0
    for c in clips:
        duration = max(duration, c["start"] + c["duration"])
    for c in captions:
        duration = max(duration, c["end"])
    for s in sfx:
        duration = max(duration, s["start"] + s["duration"])
    for k in keyframes:
        duration = max(duration, k["time"])

    return {
        "enabled": True,
        "video_clips": clips,
        "captions": captions,
        "zoom_keyframes": keyframes,
        "sfx": sfx,
        "duration": round(duration, 3),
    }


def pro_summary(pro: dict[str, Any]) -> dict[str, Any]:
    return {
        "enabled": bool(pro.get("enabled")),
        "video_clips": len(pro.get("video_clips") or []),
        "captions": len(pro.get("captions") or []),
        "zoom_keyframes": len(pro.get("zoom_keyframes") or []),
        "sfx": len(pro.get("sfx") or []),
        "duration": pro.get("duration") or 0.0,
    }
