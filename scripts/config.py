"""Configuracao central e isolamento estrito de armazenamento no disco E:."""

from __future__ import annotations

import os
from pathlib import Path

# Android: BEBEZAO_DATA_DIR aponta p/ o filesDir do app (gravável);
# desktop segue a raiz do projeto.
BASE_DIR = Path(os.environ.get("BEBEZAO_DATA_DIR")
                or Path(__file__).resolve().parent.parent)

DIRS = {
    "base": BASE_DIR,
    "musicas": BASE_DIR / "musicas",
    "brutos": BASE_DIR / "brutos",
    "assets": BASE_DIR / "assets",
    "assets_fonts": BASE_DIR / "assets" / "fonts",
    "presets": BASE_DIR / "presets",
    "cache": BASE_DIR / "cache",
    "cache_scenes": BASE_DIR / "cache" / "scenes",
    "cache_audio": BASE_DIR / "cache" / "audio",
    "cache_pycache": BASE_DIR / "cache" / "pycache",
    "cache_xdg": BASE_DIR / "cache" / "xdg",
    "cache_pip": BASE_DIR / "cache" / "pip",
    "exclusions": BASE_DIR / "exclusions",
    "presets": BASE_DIR / "presets",
    "temp": BASE_DIR / "temp",
    "renders": BASE_DIR / "renders",
    "scripts": BASE_DIR / "scripts",
    "ui": BASE_DIR / "ui",
}


def ensure_directories_and_env() -> dict[str, str]:
    """Cria as pastas necessarias e forca variaveis TEMP/TMP/Cache para dentro de E:\\."""
    for path in DIRS.values():
        path.mkdir(parents=True, exist_ok=True)

    temp_str = str(DIRS["temp"])
    cache_env = {
        "TEMP": temp_str,
        "TMP": temp_str,
        "TMPDIR": temp_str,
        "PYTHONPYCACHEPREFIX": str(DIRS["cache_pycache"]),
        "PIP_CACHE_DIR": str(DIRS["cache_pip"]),
        "XDG_CACHE_HOME": str(DIRS["cache_xdg"]),
    }
    for key, val in cache_env.items():
        os.environ[key] = val

    env = os.environ.copy()
    env.update(cache_env)
    return env


# Presets oficiais (Projeto 1 = 9:16 | Projeto 2 = 4:5)
QUALITY_PRESETS = {
    "4_5_turbo_360": {
        "label": "4:5 Turbo Leve (360x450, 24fps)",
        "aspect": "4:5",
        "width": 360,
        "height": 450,
        "fps": 24,
        "crf": 24,
        "preset": "veryfast",
        "audio_bitrate": "160k",
        "is_turbo": True,
    },
    "4_5_turbo_480": {
        "label": "4:5 Turbo Medio (480x600, 24fps)",
        "aspect": "4:5",
        "width": 480,
        "height": 600,
        "fps": 24,
        "crf": 22,
        "preset": "veryfast",
        "audio_bitrate": "192k",
        "is_turbo": True,
    },
    "4_5_final": {
        "label": "4:5 Final Alta Qualidade (1080x1350, 24/30fps)",
        "aspect": "4:5",
        "width": 1080,
        "height": 1350,
        "fps": 24,
        "crf": 18,
        "preset": "medium",
        "audio_bitrate": "256k",
        "is_turbo": False,
    },
    "1_1_final": {
        "label": "1:1 Quadrado Final (1080x1080, 25/30fps)",
        "aspect": "1:1",
        "width": 1080,
        "height": 1080,
        "fps": 25,
        "crf": 18,
        "preset": "medium",
        "audio_bitrate": "256k",
        "is_turbo": False,
    },
    "9_16_turbo": {
        "label": "9:16 Turbo Leve (720x1280, 24/30fps)",
        "aspect": "9:16",
        "width": 720,
        "height": 1280,
        "fps": 30,
        "crf": 23,
        "preset": "veryfast",
        "audio_bitrate": "192k",
        "is_turbo": True,
    },
    "9_16_final": {
        "label": "9:16 Final Alta Qualidade (1080x1920, 30fps)",
        "aspect": "9:16",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "crf": 18,
        "preset": "medium",
        "audio_bitrate": "256k",
        "is_turbo": False,
    },
}

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
AUDIO_EXTENSIONS = {".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg"}
SUBTITLE_EXTENSIONS = {".srt", ".lrc", ".txt"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
FONT_EXTENSIONS = {".ttf", ".otf", ".woff", ".woff2"}

# FPS: presets de qualidade seguem 24/30, mas params["fps"] (ou effects["fps"]
# de um style preset, ex. i-wont) pode pedir ate 60.
MAX_FPS = 60
MIN_FPS = 1


def clamp_fps(value: object, default: int = 30) -> int:
    """Normaliza fps pedido via params para a faixa permitida (1..60)."""
    try:
        fps = int(round(float(value)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        fps = default
    return max(MIN_FPS, min(MAX_FPS, fps))


# Upload: teto unico de 2 GiB (streaming, sem carregar na RAM) e whitelist
# de extensoes por pasta de destino.
MAX_UPLOAD_BYTES = 2 * 1024**3
UPLOAD_EXTENSIONS = {
    "musicas": AUDIO_EXTENSIONS | SUBTITLE_EXTENSIONS,
    "brutos": VIDEO_EXTENSIONS,
    "assets": IMAGE_EXTENSIONS | FONT_EXTENSIONS,
}

CPU_COUNT = os.cpu_count() or 4
DEFAULT_THREADS = max(1, min(4, CPU_COUNT // 2))
