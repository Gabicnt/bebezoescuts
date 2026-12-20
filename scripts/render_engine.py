"""Orquestrador em etapas do render (Analise -> Cortes Limpos -> Composicao Final -> Limpeza E:\\temp)."""

from __future__ import annotations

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
from scripts.config import DIRS, QUALITY_PRESETS, VIDEO_EXTENSIONS, ensure_directories_and_env
from scripts.ffmpeg_builder import build_final_compose_command, build_segment_command
from scripts.media_analyzer import probe_media
from scripts.process_utils import (
    cleanup_temp_dir,
    resolve_ffmpeg_binaries,
    run_command,
    run_ffmpeg_with_progress,
)
from scripts.subtitle_ass import generate_ass_file, read_font_family_name


def _sanitize_slug(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", name.strip()).strip("._-")
    return cleaned or "projeto"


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

        # Parametros basicos
        preset_key = params.get("preset_key", "4_5_turbo_360")
        preset = QUALITY_PRESETS.get(preset_key, QUALITY_PRESETS["4_5_turbo_360"])

        width = int(preset["width"])
        height = int(preset["height"])
        fps = int(params.get("fps") or preset["fps"])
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
            raise FileNotFoundError(f"Legenda .srt nao encontrada: {srt_path}")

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
        if not raw_videos:
            raise ValueError("Nenhum video bruto encontrado em E:\\BebezaoCUTS\\brutos.")

        audio_meta = probe_media(audio_path, priority_mode=priority_mode)
        audio_start = max(0.0, float(params.get("audio_start", 0.0) or 0.0))
        req_duration = float(params.get("target_duration", 0.0) or 0.0)
        avail_audio = max(1.0, audio_meta["duration"] - audio_start)
        target_duration = round(min(avail_audio, req_duration) if req_duration > 0 else min(avail_audio, 30.0), 3)

        state.add_log(
            f"Preset: {preset['label']} | FPS: {fps} | Threads FFmpeg: {threads} | Prioridade: {priority_mode}"
        )
        state.add_log(f"Audio: {audio_path.name} (inicio {audio_start:.1f}s, duracao alvo {target_duration:.1f}s)")
        notify()

        # Etapa 1: Analise SRT + Kick + Anti-corte-sujo (5% -> 28%)
        state.stage = "Analisando legenda, ritmo e cortes seguros"
        state.progress = 8.0
        notify()

        srt_cues = parse_srt(srt_path, audio_start=audio_start, target_duration=target_duration) if srt_path else []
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
        state.add_log(f"Linha do tempo planejada: {len(timeline)} cortes limpos")
        state.progress = 15.0
        notify()

        transition_mode = str(params.get("transition_mode", "cut_bounce"))
        xfade_overlap = 0.10 if (transition_mode == "xfade_micro" and len(timeline) > 1) else 0.0

        def _on_scene_status(msg: str) -> None:
            state.add_log(msg)
            notify()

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
        sample_cuts = ", ".join(f"{a['src_path'].stem}@{a['src_start']:.1f}s" for a in assignments[:6])
        state.add_log(f"Cortes aleatorios ({len(assignments)}x): {sample_cuts}{'...' if len(assignments) > 6 else ''}")
        framing_mode = str(params.get("framing_mode", "cover_smart"))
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

        total_segs = len(assignments)
        for idx, seg in enumerate(assignments):
            if state.cancel_requested:
                raise RuntimeError("Render cancelado pelo usuario.")

            extra = xfade_overlap if idx < total_segs - 1 else 0.0
            seg_dur = round(seg["duration"] + extra, 3)
            seg_out = job_temp_dir / f"seg_{idx:03d}.mp4"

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
            resolved_font = read_font_family_name(font_path) if font_path.exists() else "Comic Sans MS"
        else:
            resolved_font = font_choice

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
        )

        proj_name = _sanitize_slug(str(params.get("project_name") or audio_path.stem))
        ts_label = time.strftime("%Y%m%d_%H%M%S")
        out_filename = f"{proj_name}_{preset_key}_{ts_label}.mp4"
        out_path = DIRS["renders"] / out_filename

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
