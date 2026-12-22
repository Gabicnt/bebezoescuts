"""Entrada Android (Chaquopy): sobe o Bebezão Cuts (fork) em 127.0.0.1:8765.

packaging/prepare_android.py copia scripts/, ui/, presets/ e assets/
p/ a pasta `bebezao/` ao lado deste arquivo — mesmo código do desktop.
Os dados graváveis vão p/ o filesDir do app (BEBEZAO_DATA_DIR): ui/,
presets/ e assets/ são copiados p/ lá a cada abertura (atualiza com o
APK; presets do usuário ficam em arquivo próprio, não são tocados).
ffmpeg/ffprobe são os binários nativos do APK (jniLibs), passados por
FFMPEG_BIN/FFPROBE_BIN.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import threading
from pathlib import Path

_started = False


def start(files_dir: str, native_lib_dir: str) -> None:
    global _started
    if _started:
        return
    _started = True
    here = Path(__file__).resolve().parent
    app_root = here / "bebezao"
    data_dir = Path(files_dir) / "bebezao-cuts"
    data_dir.mkdir(parents=True, exist_ok=True)
    # Preset de estilo aposentado (sem "settings", fora do APK) sai da
    # lista e vai p/ backup; preset salvo pelo usuário não é tocado.
    src_presets = app_root / "presets"
    data_presets = data_dir / "presets"
    if src_presets.is_dir() and data_presets.is_dir():
        bundled = {item.name for item in src_presets.glob("*.json")}
        for item in sorted(data_presets.glob("*.json")):
            if item.name in bundled:
                continue
            try:
                payload = json.loads(item.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(payload, dict) and "settings" not in payload:
                backup = data_presets / ".backup-removed" / item.name
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(item), str(backup))
    for name in ("ui", "presets", "assets"):
        src = app_root / name
        if src.exists():
            shutil.copytree(src, data_dir / name, dirs_exist_ok=True)
    sys.path.insert(0, str(app_root))
    os.environ["BEBEZAO_DATA_DIR"] = str(data_dir)
    for name, env in (("libffmpeg.so", "FFMPEG_BIN"),
                      ("libffprobe.so", "FFPROBE_BIN")):
        candidate = Path(native_lib_dir) / name
        if candidate.exists():
            os.environ[env] = str(candidate)

    def serve() -> None:
        sys.argv = ["server.py", "--host", "127.0.0.1", "--port", "8765"]
        from scripts.server import main
        main()

    threading.Thread(target=serve, daemon=True, name="bebezao-server").start()
