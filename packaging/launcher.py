"""Ponto de entrada do executável (PyInstaller onefile, Linux/Windows).

Clique duplo: sobe o server local e abre o navegador na interface.
Os dados (musicas/, brutos/, renders/, cache/, temp/) ficam numa pasta
`bebezao-cuts-dados/` ao lado do executável — portátil, igual à pasta
contida do Windows; se ali não der p/ escrever, cai p/ a pasta de
dados do usuário. ui/, presets/ e assets/fonts/ embutidos são
copiados p/ a pasta de dados na primeira abertura (ui sempre
atualiza junto com o executável; presets/fontes só entram se
faltarem, p/ não apagar ajuste do usuário). ffmpeg/ffprobe embutidos
(bin/ dentro do onefile) são apontados via FFMPEG_BIN/FFPROBE_BIN.

Uso: bebezao-cuts [--host 127.0.0.1] [--port 8765] [--no-browser]
     BEBEZAO_DATA_DIR=/caminho  (força a pasta de dados)
"""
from __future__ import annotations

import os
import shutil
import sys
import threading
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _resource_root() -> Path:
    """Raiz dos arquivos embutidos (onefile) ou do repo (dev)."""
    meipass = getattr(sys, "_MEIPASS", None)
    return Path(meipass) if meipass else ROOT


def _data_dir() -> Path:
    forced = os.environ.get("BEBEZAO_DATA_DIR")
    if forced:
        return Path(forced)
    if getattr(sys, "frozen", False):
        beside = Path(sys.executable).resolve().parent / "bebezao-cuts-dados"
        try:
            beside.mkdir(parents=True, exist_ok=True)
            probe = beside / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return beside
        except OSError:
            if os.name == "nt":
                base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
            else:
                base = Path(os.environ.get("XDG_DATA_HOME")
                            or Path.home() / ".local" / "share")
            return base / "bebezao-cuts"
    return ROOT


def _seed(src: Path, dst: Path, overwrite: bool) -> None:
    if not src.is_dir():
        return
    for item in src.rglob("*"):
        if not item.is_file() or "__pycache__" in item.parts:
            continue
        target = dst / item.relative_to(src)
        if overwrite or not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def _prepare() -> None:
    resources = _resource_root()
    data = _data_dir()
    data.mkdir(parents=True, exist_ok=True)
    os.environ["BEBEZAO_DATA_DIR"] = str(data)
    if resources != data:
        _seed(resources / "ui", data / "ui", overwrite=True)
        _seed(resources / "presets", data / "presets", overwrite=False)
        _seed(resources / "assets", data / "assets", overwrite=False)
    exe = ".exe" if os.name == "nt" else ""
    for var, name in (("FFMPEG_BIN", f"ffmpeg{exe}"),
                      ("FFPROBE_BIN", f"ffprobe{exe}")):
        bundled = resources / "bin" / name
        if bundled.is_file() and not os.environ.get(var):
            os.environ[var] = str(bundled)


def main() -> None:
    # extras.py chama [sys.executable, "-m", "yt_dlp"] quando não há
    # yt-dlp no PATH; congelado, sys.executable é este executável, então
    # ele mesmo precisa responder como módulo yt_dlp.
    if sys.argv[1:3] == ["-m", "yt_dlp"]:
        from yt_dlp import main as yt_dlp_main

        sys.argv = ["yt-dlp", *sys.argv[3:]]
        raise SystemExit(yt_dlp_main())

    no_browser = "--no-browser" in sys.argv
    sys.argv = [a for a in sys.argv if a != "--no-browser"]
    port = 8765
    for i, arg in enumerate(sys.argv):
        if arg == "--port" and i + 1 < len(sys.argv):
            try:
                port = int(sys.argv[i + 1])
            except ValueError:
                pass

    _prepare()
    if getattr(sys, "frozen", False) and not no_browser:
        threading.Timer(
            1.2, webbrowser.open, args=(f"http://127.0.0.1:{port}",)
        ).start()

    from scripts.server import main as server_main

    server_main()


if __name__ == "__main__":
    main()
