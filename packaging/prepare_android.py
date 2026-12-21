"""Prepara o APK: copia o app p/ dentro do projeto Android.

Copia scripts/, ui/, presets/ e assets/ p/
android/app/src/main/python/bebezao/ — a mesma árvore do desktop,
sem duplicar código no repo (cópia gerada, fora do git).
"""
from __future__ import annotations

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DST = ROOT / "android" / "app" / "src" / "main" / "python" / "bebezao"


def main() -> None:
    if DST.exists():
        shutil.rmtree(DST)
    DST.mkdir(parents=True)
    for name in ("scripts", "ui", "presets", "assets"):
        shutil.copytree(ROOT / name, DST / name,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    print(f"Android: app copiado p/ {DST}")


if __name__ == "__main__":
    main()
