"""Ponto de entrada do executável (PyInstaller onefile, Linux/Windows).

Clique duplo: sobe o server local e abre o navegador na interface.
Os dados (musicas/, brutos/, renders/, cache/, temp/) ficam numa pasta
`bebezao-cuts-dados/` ao lado do executável — portátil; se ali não der
p/ escrever, cai p/ a pasta de dados do usuário.

Atualização de arquivos oficiais (presets/assets): um manifesto com
SHA-256 do que foi semeado fica em `.bebezao-official-manifest.json`
na pasta de dados. Arquivo oficial que o usuário não mexeu atualiza
junto com o executável; arquivo mexido é preservado. Sem manifesto
(instalação antiga), o arquivo diferente é guardado em
`presets/.backup-<data>/` antes de atualizar — correção de preset
chega sem apagar ajuste de ninguém. Oficial que saiu do executável é
aposentado: sem ajuste, some da pasta de dados; com ajuste, fica como
arquivo do usuário. ui/ sempre atualiza.

Startup: se já houver um Bebezão saudável na porta, reusa (abre o
navegador e sai, sem matar processo nenhum); se a porta estiver com
outro programa, tenta as próximas. O navegador só abre depois que
/api/health responde.

Uso: bebezao-cuts [--host 127.0.0.1] [--port 8765] [--no-browser]
     BEBEZAO_DATA_DIR=/caminho  (força a pasta de dados)
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MANIFEST_NAME = ".bebezao-official-manifest.json"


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


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(131072), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _seed_overwrite(src: Path, dst: Path) -> None:
    if not src.is_dir():
        return
    for item in src.rglob("*"):
        if not item.is_file() or "__pycache__" in item.parts:
            continue
        target = dst / item.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)


def _seed_official(resources: Path, data: Path) -> dict[str, int]:
    """Presets/assets oficiais com manifesto; devolve contadores."""
    manifest_path = data / MANIFEST_NAME
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            manifest = {}
    except (OSError, ValueError):
        manifest = {}
    had_manifest = bool(manifest)
    counts = {"copied": 0, "updated": 0, "preserved": 0, "backed_up": 0,
              "removed": 0}
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bundled: set[str] = set()
    folders_present: set[str] = set()
    for folder in ("presets", "assets"):
        src_root = resources / folder
        if not src_root.is_dir():
            continue
        folders_present.add(folder)
        for item in sorted(src_root.rglob("*")):
            if not item.is_file() or "__pycache__" in item.parts:
                continue
            rel = f"{folder}/{item.relative_to(src_root).as_posix()}"
            bundled.add(rel)
            target = data / rel
            bundled_hash = _sha256(item)
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target)
                manifest[rel] = bundled_hash
                counts["copied"] += 1
                continue
            current_hash = _sha256(target)
            if current_hash == bundled_hash:
                manifest[rel] = bundled_hash
                continue
            if had_manifest and manifest.get(rel) not in (None, current_hash):
                # Usuário mexeu depois da semeadura: preserva o dele.
                counts["preserved"] += 1
                continue
            if not had_manifest:
                # Instalação antiga sem manifesto: guarda o arquivo
                # atual antes de atualizar o oficial.
                backup = data / folder / f".backup-{stamp}" / item.relative_to(src_root)
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup)
                counts["backed_up"] += 1
            shutil.copy2(item, target)
            manifest[rel] = bundled_hash
            counts["updated"] += 1
    # Oficial aposentado (saiu do executável): sem ajuste do usuário,
    # remove da pasta de dados; com ajuste, vira arquivo dele.
    for rel, seeded_hash in list(manifest.items()):
        if rel in bundled or rel.split("/")[0] not in folders_present:
            continue
        target = data / rel
        if target.is_file():
            if _sha256(target) == seeded_hash:
                target.unlink()
                counts["removed"] += 1
            else:
                counts["preserved"] += 1
        del manifest[rel]
    if not had_manifest and "presets" in folders_present:
        # Instalação antiga sem manifesto: preset de estilo (sem
        # "settings") que não vem mais no executável vai p/ backup,
        # p/ não continuar aparecendo na lista. Preset salvo pelo
        # usuário (com "settings") não é tocado.
        for item in sorted((data / "presets").glob("*.json")):
            if f"presets/{item.name}" in bundled:
                continue
            try:
                payload = json.loads(item.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(payload, dict) and "settings" not in payload:
                backup = data / "presets" / f".backup-{stamp}" / item.name
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(item), str(backup))
                counts["backed_up"] += 1
                counts["removed"] += 1
    try:
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
    except OSError:
        pass
    return counts


def _prepare() -> Path:
    resources = _resource_root()
    data = _data_dir()
    data.mkdir(parents=True, exist_ok=True)
    os.environ["BEBEZAO_DATA_DIR"] = str(data)
    if resources.resolve() != data.resolve():
        _seed_overwrite(resources / "ui", data / "ui")
        counts = _seed_official(resources, data)
        if any(counts[k] for k in ("updated", "backed_up", "preserved",
                                   "removed")):
            print(
                "Arquivos oficiais: "
                f"{counts['updated']} atualizado(s), "
                f"{counts['removed']} aposentado(s) removido(s), "
                f"{counts['preserved']} ajuste(s) seu(s) preservado(s), "
                f"{counts['backed_up']} backup(s) em presets/.backup-*"
            )
    exe = ".exe" if os.name == "nt" else ""
    for var, name in (("FFMPEG_BIN", f"ffmpeg{exe}"),
                      ("FFPROBE_BIN", f"ffprobe{exe}")):
        bundled = resources / "bin" / name
        if bundled.is_file() and not os.environ.get(var):
            os.environ[var] = str(bundled)
    return data


def _health(host: str, port: int, timeout: float = 2.0) -> dict | None:
    try:
        with urllib.request.urlopen(
            f"http://{host}:{port}/api/health", timeout=timeout
        ) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    return data if isinstance(data, dict) and data.get("app") == "bebezao-cuts" else None


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def _choose_port(host: str, wanted: int) -> tuple[int, bool]:
    """(porta, reusar_instancia_existente)."""
    if _health(host, wanted):
        return wanted, True
    for port in range(wanted, wanted + 30):
        if _port_free(host, port):
            return port, False
    return wanted, False


def _open_when_healthy(host: str, port: int) -> None:
    for _ in range(60):
        if _health(host, port, timeout=1.0):
            webbrowser.open(f"http://{host}:{port}")
            return
        time.sleep(0.5)
    print(
        f"O Bebezão não respondeu em http://{host}:{port} em 30s. "
        "Veja o erro acima nesta janela; feche e abra de novo."
    )


def main() -> None:
    # extras.py chama [sys.executable, "-m", "yt_dlp"] quando não há
    # yt-dlp no PATH; congelado, sys.executable é este executável, então
    # ele mesmo precisa responder como módulo yt_dlp.
    if sys.argv[1:3] == ["-m", "yt_dlp"]:
        from yt_dlp import main as yt_dlp_main

        sys.argv = ["yt-dlp", *sys.argv[3:]]
        raise SystemExit(yt_dlp_main())

    no_browser = "--no-browser" in sys.argv
    argv = [a for a in sys.argv if a != "--no-browser"]
    host, port = "127.0.0.1", 8765
    for i, arg in enumerate(argv):
        if arg == "--port" and i + 1 < len(argv):
            try:
                port = int(argv[i + 1])
            except ValueError:
                pass
        if arg == "--host" and i + 1 < len(argv):
            host = argv[i + 1]

    data = _prepare()
    chosen, reuse = _choose_port(host, port)
    if reuse:
        print(f"Bebezão Cuts já está rodando em http://{host}:{chosen}; reusando.")
        if not no_browser:
            webbrowser.open(f"http://{host}:{chosen}")
        return
    if chosen != port:
        print(f"Porta {port} ocupada por outro programa; usando {chosen}.")
        # Reescreve --port p/ o server subir na porta escolhida.
        if "--port" in argv:
            argv[argv.index("--port") + 1] = str(chosen)
        else:
            argv += ["--port", str(chosen)]
    sys.argv = argv
    print(f"Pasta de dados: {data}")
    if getattr(sys, "frozen", False) and not no_browser:
        threading.Thread(
            target=_open_when_healthy, args=(host, chosen), daemon=True
        ).start()

    from scripts.server import main as server_main

    server_main()


if __name__ == "__main__":
    main()
