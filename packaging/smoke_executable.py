#!/usr/bin/env python3
"""Smoke profundo do executavel (CI Linux/Windows).

Sobe o executavel numa pasta de dados temporaria, confere health
(ffmpeg embutido, whisper_detail), UI com aba Pro, segunda abertura
reusando a instancia (sem matar a primeira), preset oficial antigo
atualizando com backup e um render curto de verdade pela Timeline
Pro (clipe + legenda + keyframe de zoom + SFX) ate sair o .mp4.

Uso: python packaging/smoke_executable.py dist/bebezao-cuts[.exe]
     [--ffmpeg bin/ffmpeg] [--port 8019]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path


def http_json(url: str, payload: dict | None = None, timeout: float = 10):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"} if data else {},
        method="POST" if data else "GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def wait_health(port: int, proc: subprocess.Popen, timeout: float = 60) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise SystemExit(f"executavel morreu no startup (codigo {proc.returncode})")
        try:
            _status, health = http_json(f"http://127.0.0.1:{port}/api/health", timeout=2)
            if health.get("app") == "bebezao-cuts":
                return health
        except Exception:
            time.sleep(0.5)
    raise SystemExit("health nao respondeu em 60s")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("executable")
    parser.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or "ffmpeg")
    parser.add_argument("--port", type=int, default=8019)
    args = parser.parse_args()
    exe = str(Path(args.executable).resolve())

    with tempfile.TemporaryDirectory(prefix="bebezao-smoke-") as tmp:
        data = Path(tmp) / "dados"
        # Preset oficial velho sem manifesto: tem que atualizar + backup.
        (data / "presets").mkdir(parents=True)
        (data / "presets" / "noticia-limpa.json").write_text('{"velho": true}', encoding="utf-8")
        env = dict(os.environ, BEBEZAO_DATA_DIR=str(data))
        proc = subprocess.Popen(
            [exe, "--no-browser", "--port", str(args.port)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        try:
            health = wait_health(args.port, proc)
            assert health["ffmpeg"] and health["ffprobe"], f"ffmpeg embutido falhou: {health}"
            assert "whisper_detail" in health, "health sem whisper_detail"
            assert Path(health["data_dir"]).resolve() == data.resolve(), health["data_dir"]
            print("health ok:", health["ffmpeg_detail"], health["whisper_detail"])

            with urllib.request.urlopen(f"http://127.0.0.1:{args.port}/", timeout=10) as resp:
                ui = resp.read().decode("utf-8", "replace")
            assert "proSection" in ui and "Timeline multitrilha" in ui, "UI sem aba Manual"
            assert 'data-mode="auto"' in ui and 'data-mode="manual"' in ui, "UI sem abas Automático/Manual"
            assert "Automático" in ui and "Manual" in ui, "abas sem nome"
            assert "btnOpenManual" in ui and "Gerar e editar no Manual" in ui, \
                "UI sem botão de gerar projeto p/ o Manual"
            assert "btnBackAuto" in ui and "sfxFile" in ui, \
                "UI sem voltar ao Automático / SFX nos cortes"
            print("UI com abas Automático/Manual ok")

            preset = json.loads((data / "presets" / "noticia-limpa.json").read_text(encoding="utf-8"))
            assert preset != {"velho": True}, "preset oficial nao atualizou"
            assert list((data / "presets").glob(".backup-*/noticia-limpa.json")), "sem backup do preset"
            print("preset oficial atualizado com backup ok")

            # Segunda abertura: reusa, sai sozinha e NAO mata a primeira.
            second = subprocess.run(
                [exe, "--no-browser", "--port", str(args.port)],
                env=env, capture_output=True, text=True, timeout=60,
            )
            assert second.returncode == 0, second.stdout[-500:]
            assert proc.poll() is None, "segunda abertura matou a instancia"
            _s, health2 = http_json(f"http://127.0.0.1:{args.port}/api/health")
            assert health2["instance_id"] == health["instance_id"]
            print("segunda abertura reusou sem matar ok")

            # Midia sintetica + render curto pela timeline do Manual.
            (data / "musicas").mkdir(exist_ok=True)
            (data / "brutos").mkdir(exist_ok=True)
            subprocess.run(
                [args.ffmpeg, "-y", "-v", "error", "-f", "lavfi",
                 "-i", "sine=frequency=440:duration=4", str(data / "musicas" / "musica.wav")],
                check=True,
            )
            subprocess.run(
                [args.ffmpeg, "-y", "-v", "error", "-f", "lavfi",
                 "-i", "sine=frequency=1200:duration=1", str(data / "musicas" / "whoosh.wav")],
                check=True,
            )
            subprocess.run(
                [args.ffmpeg, "-y", "-v", "error", "-f", "lavfi",
                 "-i", "testsrc2=size=360x640:rate=30:duration=6",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", str(data / "brutos" / "clipe.mp4")],
                check=True,
            )
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{args.port}/api/pro/thumb?source=clipe.mp4&t=1", timeout=20) as resp:
                frame = resp.read()
            assert resp.headers.get_content_type() == "image/jpeg" and len(frame) > 1000, "thumb do Manual falhou"
            print("thumb do preview Manual ok", len(frame), "bytes")

            # Fluxo Mateus: Automático gera projeto editável p/ o Manual.
            (data / "musicas" / "legenda.srt").write_text(
                "1\n00:00:00,000 --> 00:00:01,500\nprimeira frase\n\n"
                "2\n00:00:01,500 --> 00:00:03,000\nsegunda frase\n",
                encoding="utf-8")
            _s, generated = http_json(
                f"http://127.0.0.1:{args.port}/api/project/from-auto",
                {"params": {
                    "audio_file": "musica.wav",
                    "srt_file": "legenda.srt",
                    "sfx_file": "whoosh.wav",
                    "project_name": "smoke-auto-manual",
                    "target_duration": 3,
                    "preset_key": "9_16_turbo",
                    "raw_videos": ["clipe.mp4"],
                    "sync_mode": "srt",
                    "min_cut_dur": 0.85,
                    "anti_dirty_cut": False,
                    "seed": 7,
                    "effects": {"zoom": True},
                }},
            )
            pro = generated["pro_timeline"]
            assert len(pro["video_clips"]) >= 2, pro
            assert len(pro["captions"]) == 2, pro
            assert pro["zoom_keyframes"], pro
            assert len(pro["sfx"]) == len(pro["video_clips"]) - 1, pro
            assert generated["params"]["effects"]["zoom"] is False, generated
            print("projeto do Automático gerado ok:", generated["summary"])

            # Renderiza a timeline gerada com o snapshot de parâmetros.
            _s, job = http_json(
                f"http://127.0.0.1:{args.port}/api/render",
                {**generated["params"], "pro_timeline": pro},
            )
            job_id = job["job_id"]
            deadline = time.time() + 240
            state: dict = {}
            while time.time() < deadline:
                _s, state = http_json(f"http://127.0.0.1:{args.port}/api/jobs/{job_id}")
                if state["status"] in ("done", "error", "cancelled"):
                    break
                time.sleep(1)
            assert state.get("status") == "done", f"render Pro falhou: {state}"
            out = Path(state["output_file"])
            assert out.is_file() and out.stat().st_size > 10_000, out
            _s, queue = http_json(f"http://127.0.0.1:{args.port}/api/render/queue")
            assert any(j["job_id"] == job_id for j in queue["jobs"])
            print(f"render Pro ok: {out.name} ({out.stat().st_size} bytes)")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    print("SMOKE OK")


if __name__ == "__main__":
    main()
