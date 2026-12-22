"""Testes da Timeline Pro + correcoes do executavel (sem rede/render pesado)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "packaging"))

from scripts.ffmpeg_builder import _zoom_keyframe_expr, build_final_compose_command
from scripts.pro_timeline import normalize_pro_timeline


class ProTimelineTest(unittest.TestCase):
    def test_overlap_rejected_and_clamps(self) -> None:
        with self.assertRaises(ValueError):
            normalize_pro_timeline(
                {
                    "enabled": True,
                    "video_clips": [
                        {"source": "a.mp4", "start": 0, "duration": 3},
                        {"source": "b.mp4", "start": 2, "duration": 3},
                    ],
                }
            )
        pro = normalize_pro_timeline(
            {
                "enabled": True,
                "video_clips": [
                    {"source": "a.mp4", "start": 0, "duration": 3, "speed": 99}
                ],
                "zoom_keyframes": [
                    {"time": 0, "value": 1},
                    {"time": 3, "value": 9, "easing": "bogus"},
                ],
                "sfx": [{"source": "s.mp3", "start": 1, "duration": 1, "volume": 9}],
                "captions": [{"start": 0, "end": 2, "text": "oi"}],
            }
        )
        self.assertTrue(pro["enabled"])
        self.assertEqual(pro["video_clips"][0]["speed"], 4.0)
        self.assertEqual(pro["zoom_keyframes"][1]["value"], 3.0)
        self.assertEqual(pro["zoom_keyframes"][1]["easing"], "linear")
        self.assertEqual(pro["sfx"][0]["volume"], 2.0)
        self.assertEqual(pro["duration"], 3.0)

    def test_disabled_is_empty(self) -> None:
        self.assertFalse(normalize_pro_timeline({"enabled": False})["enabled"])
        self.assertFalse(normalize_pro_timeline(None)["enabled"])
        self.assertFalse(normalize_pro_timeline({"enabled": True})["enabled"])

    def test_zoom_expr_and_sfx_filter(self) -> None:
        expr = _zoom_keyframe_expr(
            [
                {"time": 0, "value": 1.0, "easing": "linear"},
                {"time": 2, "value": 1.5, "easing": "step"},
                {"time": 4, "value": 1.2},
            ]
        )
        self.assertIn("if(lt(t,2.000)", expr)
        self.assertEqual(_zoom_keyframe_expr([{"time": 0, "value": 1.0}]), "")

        cmd = build_final_compose_command(
            ffmpeg_bin="ffmpeg",
            concat_file=Path("concat.txt"),
            segment_paths=[Path("seg_000.mp4")],
            segment_durations=[4.0],
            audio_path=Path("musica.mp3"),
            audio_start=0,
            total_duration=4.0,
            ass_filename="subs.ass",
            assets_dir=Path("assets"),
            out_path=Path("out.mp4"),
            width=360,
            height=640,
            fps=30,
            crf=23,
            preset="veryfast",
            audio_bitrate="192k",
            threads=2,
            vignette_strength=0,
            effects={
                "pro_zoom_keyframes": [
                    {"time": 0, "value": 1.0},
                    {"time": 4, "value": 1.4},
                ]
            },
            sfx_clips=[
                {"path": Path("whoosh.mp3"), "start": 1.5, "duration": 0.8, "volume": 0.7}
            ],
        )
        joined = " ".join(cmd)
        self.assertIn("whoosh.mp3", joined)
        self.assertIn("adelay=1500|1500", joined)
        self.assertIn("amix=inputs=2", joined)
        self.assertIn("[a_final]", cmd)
        self.assertIn("eval=frame", joined)


class WhisperExternalTest(unittest.TestCase):
    def test_probe_and_transcribe_with_fake_module(self) -> None:
        from scripts.whisper_external import _probe_python, transcribe_external

        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "faster_whisper.py"
            fake.write_text(
                "class _W:\n"
                "    start, end, word = 0.0, 0.5, ' oi'\n"
                "class _Seg:\n"
                "    start, end, text, words = 0.0, 0.5, 'oi', [_W()]\n"
                "class WhisperModel:\n"
                "    def __init__(self, *a, **k): pass\n"
                "    def transcribe(self, *a, **k): return [_Seg()], None\n",
                encoding="utf-8",
            )
            env = dict(os.environ)
            env["PYTHONPATH"] = tmp + os.pathsep + env.get("PYTHONPATH", "")
            old = os.environ.get("PYTHONPATH")
            os.environ["PYTHONPATH"] = env["PYTHONPATH"]
            try:
                self.assertEqual(_probe_python(sys.executable), "faster-whisper")
                words = transcribe_external(
                    sys.executable, Path(tmp) / "a.wav", "pt", "oi", "tiny"
                )
            finally:
                if old is None:
                    os.environ.pop("PYTHONPATH", None)
                else:
                    os.environ["PYTHONPATH"] = old
            self.assertEqual(words[0]["text"], " oi")


class LauncherSeedTest(unittest.TestCase):
    def test_official_preset_updates_and_preserves_user_edit(self) -> None:
        import launcher

        with tempfile.TemporaryDirectory() as tmp:
            resources = Path(tmp) / "res"
            data = Path(tmp) / "data"
            (resources / "presets").mkdir(parents=True)
            (data / "presets").mkdir(parents=True)
            (resources / "presets" / "oficial.json").write_text('{"v":2}', encoding="utf-8")
            (data / "presets" / "oficial.json").write_text('{"v":1}', encoding="utf-8")

            # Sem manifesto (instalacao antiga): atualiza + backup.
            counts = launcher._seed_official(resources, data)
            self.assertEqual((data / "presets" / "oficial.json").read_text(), '{"v":2}')
            self.assertEqual(counts["backed_up"], 1)
            self.assertTrue(list((data / "presets").glob(".backup-*/oficial.json")))

            # Usuario mexeu depois: preserva mesmo com oficial novo.
            (data / "presets" / "oficial.json").write_text('{"meu":1}', encoding="utf-8")
            (resources / "presets" / "oficial.json").write_text('{"v":3}', encoding="utf-8")
            counts = launcher._seed_official(resources, data)
            self.assertEqual((data / "presets" / "oficial.json").read_text(), '{"meu":1}')
            self.assertEqual(counts["preserved"], 1)

            # Nao mexeu (volta ao oficial semeado): atualiza.
            (data / "presets" / "oficial.json").write_text('{"v":2}', encoding="utf-8")
            counts = launcher._seed_official(resources, data)
            self.assertEqual((data / "presets" / "oficial.json").read_text(), '{"v":3}')
            self.assertEqual(counts["updated"], 1)

    def test_retired_official_preset_is_removed(self) -> None:
        import launcher

        with tempfile.TemporaryDirectory() as tmp:
            resources = Path(tmp) / "res"
            data = Path(tmp) / "data"
            (resources / "presets").mkdir(parents=True)
            (data / "presets").mkdir(parents=True)
            (resources / "presets" / "oficial.json").write_text('{"v":2}', encoding="utf-8")
            (data / "presets" / "oficial.json").write_text('{"v":2}', encoding="utf-8")
            (data / "presets" / "aposentado.json").write_text('{"v":1}', encoding="utf-8")
            (data / "presets" / "meu.json").write_text(
                '{"name": "meu", "settings": {}}', encoding="utf-8")
            launcher._seed_official(resources, data)

            # Oficial sai do executável: some da pasta de dados, o
            # preset do usuário (com "settings") fica.
            (resources / "presets" / "oficial.json").unlink()
            counts = launcher._seed_official(resources, data)
            self.assertFalse((data / "presets" / "oficial.json").exists())
            self.assertEqual(counts["removed"], 1)
            self.assertTrue((data / "presets" / "meu.json").exists())

    def test_retired_official_with_user_edit_is_preserved(self) -> None:
        import launcher

        with tempfile.TemporaryDirectory() as tmp:
            resources = Path(tmp) / "res"
            data = Path(tmp) / "data"
            (resources / "presets").mkdir(parents=True)
            (data / "presets").mkdir(parents=True)
            (resources / "presets" / "oficial.json").write_text('{"v":2}', encoding="utf-8")
            launcher._seed_official(resources, data)
            (data / "presets" / "oficial.json").write_text('{"meu":1}', encoding="utf-8")
            (resources / "presets" / "oficial.json").unlink()
            counts = launcher._seed_official(resources, data)
            self.assertEqual(
                (data / "presets" / "oficial.json").read_text(), '{"meu":1}')
            self.assertEqual(counts["preserved"], 1)
            self.assertEqual(counts["removed"], 0)

    def test_legacy_install_retires_style_preset_to_backup(self) -> None:
        import launcher

        with tempfile.TemporaryDirectory() as tmp:
            resources = Path(tmp) / "res"
            data = Path(tmp) / "data"
            (resources / "presets").mkdir(parents=True)
            (data / "presets").mkdir(parents=True)
            (resources / "presets" / "oficial.json").write_text('{"v":2}', encoding="utf-8")
            # Sem manifesto: estilo aposentado + preset do usuário.
            (data / "presets" / "aposentado.json").write_text('{"v":1}', encoding="utf-8")
            (data / "presets" / "meu.json").write_text(
                '{"name": "meu", "settings": {}}', encoding="utf-8")
            counts = launcher._seed_official(resources, data)
            self.assertFalse((data / "presets" / "aposentado.json").exists())
            self.assertTrue(
                list((data / "presets").glob(".backup-*/aposentado.json")))
            self.assertTrue((data / "presets" / "meu.json").exists())
            self.assertEqual(counts["removed"], 1)


class RenderQueueTest(unittest.TestCase):
    def test_queue_is_sequential(self) -> None:
        os.environ.setdefault("BEBEZAO_DATA_DIR", tempfile.mkdtemp())
        from scripts import server

        order: list[str] = []
        lock = threading.Lock()

        def fake_runner(params, state, on_update=None):
            with lock:
                order.append(f"start:{params['project_name']}")
            time.sleep(0.05)
            state.status = "done"
            with lock:
                order.append(f"end:{params['project_name']}")

        old = server.RENDER_RUNNER
        server.RENDER_RUNNER = fake_runner
        try:
            a = server.enqueue_render({"project_name": "a"})
            b = server.enqueue_render({"project_name": "b"})
            deadline = time.time() + 5
            while time.time() < deadline and b.status != "done":
                time.sleep(0.02)
            self.assertEqual(a.status, "done")
            self.assertEqual(b.status, "done")
            self.assertEqual(order, ["start:a", "end:a", "start:b", "end:b"])
        finally:
            server.RENDER_RUNNER = old


if __name__ == "__main__":
    unittest.main()


class ManualThumbTest(unittest.TestCase):
    """Frame do preview/miniatura do Manual (/api/pro/thumb)."""

    def test_thumb_frame_and_traversal(self) -> None:
        import shutil
        import subprocess

        if not shutil.which("ffmpeg"):
            self.skipTest("sem ffmpeg")
        from scripts import server
        from scripts.config import DIRS

        raw = DIRS["brutos"] / "thumb-test.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
             "-i", "testsrc2=size=320x240:rate=10:duration=2",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", str(raw)],
            check=True)
        try:
            thumb = server._pro_thumb("thumb-test.mp4", 0.5)
            self.assertIsNotNone(thumb)
            self.assertGreater(thumb.stat().st_size, 1000)
            self.assertIsNone(server._pro_thumb("../ui/index.html", 0))
            self.assertIsNone(server._pro_thumb("nao-existe.mp4", 0))
        finally:
            raw.unlink(missing_ok=True)


class AutoProjectTest(unittest.TestCase):
    def test_zoom_jump_boom_become_keyframes(self) -> None:
        from scripts.render_engine import _generated_zoom_keyframes

        segments = [(0.0, 1.0), (1.0, 2.0), (2.0, 3.0)]
        kfs, represented = _generated_zoom_keyframes(
            segments,
            {"zoom": True, "zoom_amount": 0.12, "jump_cut": True,
             "jump_factor": 2.0, "beat_boom": True, "boom_intensity": 0.06},
            [1.0, 2.0], 3.0)
        self.assertEqual(represented, {"zoom", "jump_cut", "beat_boom"})
        self.assertTrue(kfs)
        self.assertGreater(max(k["value"] for k in kfs), 1.1)
        # sem efeito de zoom: nenhum keyframe, nada representado
        kfs, represented = _generated_zoom_keyframes(segments, {}, [], 3.0)
        self.assertEqual(kfs, [])
        self.assertEqual(represented, set())

    def test_generate_from_auto_params(self) -> None:
        import shutil
        import subprocess

        if not shutil.which("ffmpeg"):
            self.skipTest("sem ffmpeg")
        from scripts import render_engine
        from scripts.config import DIRS

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for name in ("musicas", "brutos", "presets"):
                (base / name).mkdir()
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                 "-i", "sine=frequency=440:duration=6",
                 str(base / "musicas" / "musica.wav")], check=True)
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                 "-i", "sine=frequency=1200:duration=1",
                 str(base / "musicas" / "whoosh.wav")], check=True)
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                 "-i", "testsrc2=size=360x640:rate=30:duration=8",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p",
                 str(base / "brutos" / "clipe.mp4")], check=True)
            (base / "musicas" / "legenda.srt").write_text(
                "1\n00:00:00,000 --> 00:00:01,500\nprimeira frase\n\n"
                "2\n00:00:01,500 --> 00:00:03,000\nsegunda frase\n",
                encoding="utf-8")
            saved = {k: DIRS[k] for k in ("musicas", "brutos", "presets")}
            DIRS.update({k: base / k for k in saved})
            try:
                result = render_engine.generate_auto_project({
                    "audio_file": "musica.wav",
                    "srt_file": "legenda.srt",
                    "sfx_file": "whoosh.wav",
                    "project_name": "teste-auto",
                    "target_duration": 3,
                    "raw_videos": ["clipe.mp4"],
                    "sync_mode": "srt",
                    "min_cut_dur": 0.85,
                    "max_cut_dur": 3.6,
                    "anti_dirty_cut": False,
                    "seed": 7,
                    "effects": {"zoom": True},
                })
            finally:
                DIRS.update(saved)
            pro = result["pro_timeline"]
            self.assertTrue(pro["enabled"])
            self.assertGreaterEqual(len(pro["video_clips"]), 2)
            self.assertEqual(pro["video_clips"][0]["start"], 0)
            self.assertTrue(all(c["source"] == "clipe.mp4"
                                for c in pro["video_clips"]))
            self.assertEqual(len(pro["captions"]), 2)
            self.assertTrue(pro["zoom_keyframes"])
            # SFX em cada fronteira de corte (menos o primeiro clipe)
            self.assertEqual(len(pro["sfx"]), len(pro["video_clips"]) - 1)
            self.assertTrue(all(s["source"] == "whoosh.wav" for s in pro["sfx"]))
            # snapshot sem perder parametros e sem zoom duplicado
            self.assertEqual(result["params"]["audio_file"], "musica.wav")
            self.assertEqual(result["params"]["project_name"], "teste-auto")
            self.assertFalse(result["params"]["effects"]["zoom"])
            # timeline gerada passa na validacao do render
            normalize_pro_timeline(pro)


class DentroDoSeuCoracaoPresetTest(unittest.TestCase):
    def test_preset_maps_dreamy_effects_and_lowercase_caption(self) -> None:
        from scripts.extras import load_style_presets
        from scripts.ffmpeg_builder import _build_effects_chain

        preset = load_style_presets(ROOT / "presets")["dentro-do-seu-coracao"]
        params = preset["params"]
        self.assertEqual(params["subtitle_mode"], "normal")
        self.assertTrue(params["subtitle_lowercase"])
        self.assertEqual(params["subtitle_size_pct"], 8.52)
        self.assertEqual(params["vignette_strength"], 0.0)
        self.assertEqual(params["effects"]["soft_lowres"], 4)
        self.assertEqual(params["effects"]["blur"], 5.0)
        self.assertEqual(params["effects"]["dream_grade"], 0.72)
        self.assertEqual(params["effects"]["light_vignette"], 0.55)

        chain = _build_effects_chain(
            params["effects"], [], [10.0], 1080, 1920, 10.0)
        self.assertIn("scale=270:480:flags=bilinear", chain)
        self.assertIn("gblur=sigma=5.00", chain)
        self.assertIn("colorbalance=", chain)
        self.assertIn("negate,vignette=", chain)
        self.assertNotIn("flags=neighbor", chain)
