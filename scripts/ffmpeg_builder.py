"""Construtor de filtros FFmpeg para normalizacao de clipes, micro-bounces, vinheta e CTA."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional


def escape_filter_path(path: Path | str) -> str:
    """Escapa caminho do Windows para uso seguro dentro de argumentos de filtro FFmpeg."""
    s = str(path).replace("\\", "/")
    s = s.replace(":", "\\:")
    s = s.replace("'", "\\'")
    return s


def compute_anime_motion_params(
    overscan: float = 1.18,
    speed_pct: float = 50.0,
) -> tuple[float, float, float]:
    """Converte velocidade (0..100%) e overscan base em (eff_overscan, travel_x, travel_y).

    - 0% = sem movimento (janela fixa no centro).
    - 50% = velocidade equilibrada (preserva o ritmo vertical suave e horizontal fluido).
    - 100% = muito rapido (maximiza o percurso e amplia o overscan para mais pixels/segundo).
    """
    base_overscan = max(1.05, min(1.60, float(overscan)))
    pct = max(0.0, min(100.0, float(speed_pct)))
    if pct <= 0.0:
        return base_overscan, 0.0, 0.0

    u = pct / 100.0
    # Acima de 50%, amplia levemente a folga de escala para dar mais amplitude em alta velocidade
    eff_overscan = min(1.65, base_overscan + max(0.0, u - 0.50) * 0.28)
    # Horizontal: escala linearmente de ~0 a 0.98 da margem disponivel
    travel_x = min(0.98, u * 0.98)
    # Vertical: mantem o ritmo suave em ~50% (travel ~0.70) e vai ate 0.98 em 100%
    travel_y = min(0.98, (u * 1.40) if u <= 0.50 else (0.70 + (u - 0.50) * 0.56))
    return round(eff_overscan, 4), round(travel_x, 4), round(travel_y, 4)


def _build_anime_pan_filter(
    dst_w: int,
    dst_h: int,
    target_dur: float,
    motion: dict[str, Any],
    curve: str = "linear",
    overscan: float = 1.18,
    travel: float = 0.75,
    speed_pct: Optional[float] = None,
) -> str:
    """Etapa 2 (Modo Anime): escala com folga (overscan) e desliza janela A->B antes do crop final."""
    dur = max(0.10, target_dur)

    if speed_pct is not None:
        eff_overscan, travel_x, travel_y = compute_anime_motion_params(overscan=overscan, speed_pct=speed_pct)
    else:
        eff_overscan = max(1.05, min(1.60, overscan))
        eff_travel = max(0.0, min(0.98, travel))
        travel_x = eff_travel
        travel_y = eff_travel

    scale_w = int(round(dst_w * eff_overscan))
    scale_h = int(round(dst_h * eff_overscan))
    scale_w += scale_w % 2
    scale_h += scale_h % 2

    if travel_x <= 0.0 and travel_y <= 0.0:
        return (
            f"scale={scale_w}:{scale_h}:force_original_aspect_ratio=increase:flags=lanczos,setsar=1,"
            f"crop={dst_w}:{dst_h}:(iw-ow)/2:(ih-oh)/2"
        )

    p_expr = f"min(1,max(0,t/{dur:.3f}))"
    if curve == "ease_out":
        e_expr = f"(1-pow(1-{p_expr},2.2))"
    elif curve == "ease_in_out":
        e_expr = f"(0.5*(1-cos(PI*{p_expr})))"
    else:
        e_expr = p_expr

    ax = float(motion.get("ax", -1.0))
    ay = float(motion.get("ay", 0.0))
    bx = float(motion.get("bx", 1.0))
    by = float(motion.get("by", 0.0))
    dx = bx - ax
    dy = by - ay

    x_expr = f"'min(iw-{dst_w},max(0,(iw-{dst_w})/2*(1+{travel_x:.3f}*({ax:.3f}+({dx:+.3f})*{e_expr}))))'"
    y_expr = f"'min(ih-{dst_h},max(0,(ih-{dst_h})/2*(1+{travel_y:.3f}*({ay:.3f}+({dy:+.3f})*{e_expr}))))'"

    return (
        f"scale={scale_w}:{scale_h}:force_original_aspect_ratio=increase:flags=lanczos,setsar=1,"
        f"crop={dst_w}:{dst_h}:x={x_expr}:y={y_expr}"
    )


def build_framing_filter(
    src_w: int,
    src_h: int,
    dst_w: int,
    dst_h: int,
    framing_mode: str = "cover_smart",
    micro_bounce_ms: int = 110,
    target_dur: float = 1.0,
    motion: Optional[dict[str, Any]] = None,
    anime_curve: str = "linear",
    anime_overscan: float = 1.18,
    anime_travel: float = 0.75,
    anime_speed_pct: Optional[float] = None,
) -> str:
    """Monta filtro de enquadramento (9:16 ou 4:5) na Etapa 2 + movimento anime A->B + micro-bounce."""
    parts: list[str] = []

    if framing_mode == "anime_pan" and motion is not None:
        parts.append(
            _build_anime_pan_filter(
                dst_w=dst_w,
                dst_h=dst_h,
                target_dur=target_dur,
                motion=motion,
                curve=anime_curve,
                overscan=anime_overscan,
                travel=anime_travel,
                speed_pct=anime_speed_pct,
            )
        )
    elif framing_mode == "fit_soft_stretch":
        # Preserva sujeito misturando crop moderado (ate 45% da diferenca) + preenchimento suave
        if src_w > 0 and src_h > 0:
            src_ar = src_w / src_h
            dst_ar = dst_w / dst_h
            if abs(src_ar - dst_ar) > 0.05:
                blend_ar = src_ar + (dst_ar - src_ar) * 0.45
                if src_ar > dst_ar:
                    crop_w = f"'min(iw,trunc(ih*{blend_ar:.4f}/2)*2)'"
                    parts.append(f"crop={crop_w}:ih:(iw-ow)/2:0")
                else:
                    crop_h = f"'min(ih,trunc(iw/{blend_ar:.4f}/2)*2)'"
                    parts.append(f"crop=iw:{crop_h}:0:(ih-oh)*0.38")
        parts.append(f"scale={dst_w}:{dst_h}:flags=lanczos,setsar=1")
    elif framing_mode == "blur_pad":
        # Fundo desfocado + quadro inteiro centralizado
        parts.append(
            f"split=2[bg][fg];"
            f"[bg]scale={dst_w}:{dst_h}:force_original_aspect_ratio=increase,"
            f"crop={dst_w}:{dst_h},boxblur=20:2[bg_blur];"
            f"[fg]scale={dst_w}:{dst_h}:force_original_aspect_ratio=decrease:flags=lanczos[fg_fit];"
            f"[bg_blur][fg_fit]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
    else:
        # cover_smart: escala cobrindo o quadro e recorta com vies superior (0.38) para nao cortar rostos
        parts.append(
            f"scale={dst_w}:{dst_h}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={dst_w}:{dst_h}:(iw-ow)/2:(ih-oh)*0.38,setsar=1"
        )

    if micro_bounce_ms > 0:
        b_sec = max(0.05, micro_bounce_ms / 1000.0)
        # Zoom suave de 1.055 -> 1.000 nos primeiros ~0.11s da entrada do corte
        parts.append(
            f"scale=w='trunc({dst_w}*(1+0.055*max(0,1-t/{b_sec:.3f}))/2)*2':"
            f"h='trunc({dst_h}*(1+0.055*max(0,1-t/{b_sec:.3f}))/2)*2':eval=frame,"
            f"crop={dst_w}:{dst_h}"
        )

    return ",".join(parts)


def build_segment_command(
    ffmpeg_bin: str,
    src_path: Path,
    out_path: Path,
    src_start: float,
    src_take_dur: float,
    target_dur: float,
    speed_factor: float,
    src_w: int,
    src_h: int,
    dst_w: int,
    dst_h: int,
    fps: int,
    framing_mode: str,
    micro_bounce_ms: int,
    threads: int,
    motion: Optional[dict[str, Any]] = None,
    anime_curve: str = "linear",
    anime_overscan: float = 1.18,
    anime_travel: float = 0.75,
    anime_speed_pct: Optional[float] = None,
) -> list[str]:
    """Gera comando FFmpeg para normalizar um unico segmento curto em E:\\temp."""
    vf_chain: list[str] = []
    if abs(speed_factor - 1.0) > 0.01:
        vf_chain.append(f"setpts={speed_factor:.4f}*PTS")
    if framing_mode == "anime_pan":
        # Normaliza FPS antes da janela deslizante para economizar CPU e sincronizar o contador t
        vf_chain.append(f"fps={fps}")

    framing = build_framing_filter(
        src_w=src_w,
        src_h=src_h,
        dst_w=dst_w,
        dst_h=dst_h,
        framing_mode=framing_mode,
        micro_bounce_ms=micro_bounce_ms,
        target_dur=target_dur,
        motion=motion,
        anime_curve=anime_curve,
        anime_overscan=anime_overscan,
        anime_travel=anime_travel,
        anime_speed_pct=anime_speed_pct,
    )
    if "[bg]" in framing:
        # blur_pad usa grafo composto; separa via filter_complex
        prefix = f"[0:v]{','.join(vf_chain)}," if vf_chain else "[0:v]"
        suffix = f",fps={fps},format=yuv420p[vout]"
        filter_arg = ["-filter_complex", f"{prefix}{framing}{suffix}", "-map", "[vout]"]
    else:
        vf_chain.append(framing)
        if framing_mode != "anime_pan":
            vf_chain.append(f"fps={fps}")
        vf_chain.append("format=yuv420p")
        filter_arg = ["-vf", ",".join(vf_chain)]

    return [
        ffmpeg_bin,
        "-y",
        "-hide_banner",
        "-v",
        "error",
        "-threads",
        str(max(1, threads)),
        "-ss",
        f"{src_start:.3f}",
        "-t",
        f"{src_take_dur:.3f}",
        "-i",
        str(src_path),
        "-an",
        *filter_arg,
        "-t",
        f"{target_dur:.3f}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "15",
        "-g",
        str(max(12, fps // 2)),
        "-pix_fmt",
        "yuv420p",
        str(out_path),
    ]


def build_final_compose_command(
    ffmpeg_bin: str,
    concat_file: Path,
    segment_paths: list[Path],
    segment_durations: list[float],
    audio_path: Path,
    audio_start: float,
    total_duration: float,
    ass_filename: str,
    assets_dir: Path,
    out_path: Path,
    width: int,
    height: int,
    fps: int,
    crf: int,
    preset: str,
    audio_bitrate: str,
    threads: int,
    vignette_strength: float = 0.45,
    transition_mode: str = "cut_bounce",
    cta_mode: str = "off",
    cover_path: Optional[Path] = None,
    cta_outro_dur: float = 2.8,
    outro_start: Optional[float] = None,
) -> list[str]:
    """Monta comando final de composicao (concat/xfade + vinheta + legenda ASS + capa/CTA + audio)."""
    cmd: list[str] = [
        ffmpeg_bin,
        "-y",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-progress",
        "pipe:1",
        "-threads",
        str(max(1, threads)),
    ]

    filter_parts: list[str] = []
    use_xfade = transition_mode == "xfade_micro" and len(segment_paths) > 1
    xfade_dur = 0.10

    if use_xfade:
        for seg in segment_paths:
            cmd += ["-i", seg.name]
        audio_idx = len(segment_paths)
        cover_idx = audio_idx + 1 if (cover_path and cta_mode in ("outro", "overlay")) else -1

        cur_label = "0:v"
        acc_offset = 0.0
        for idx in range(1, len(segment_paths)):
            acc_offset = max(0.05, acc_offset + segment_durations[idx - 1] - xfade_dur)
            next_label = f"xf{idx}"
            filter_parts.append(
                f"[{cur_label}][{idx}:v]xfade=transition=fade:duration={xfade_dur:.2f}:offset={acc_offset:.3f}[{next_label}]"
            )
            cur_label = next_label
        v_cur = f"[{cur_label}]"
    else:
        cmd += ["-f", "concat", "-safe", "0", "-i", concat_file.name]
        audio_idx = 1
        cover_idx = 2 if (cover_path and cta_mode in ("outro", "overlay")) else -1
        v_cur = "[0:v]"

    if audio_start > 0:
        cmd += ["-ss", f"{audio_start:.3f}"]
    cmd += ["-t", f"{total_duration:.3f}", "-i", str(audio_path)]

    if cover_idx >= 0 and cover_path is not None:
        cmd += ["-loop", "1", "-t", f"{total_duration:.3f}", "-i", str(cover_path)]

    # 1. Vinheta por cima da imagem (antes da legenda/CTA para manter texto nitido)
    if vignette_strength > 0.01:
        angle = 3.14159 * (0.12 + min(1.0, vignette_strength) * 0.26)
        filter_parts.append(f"{v_cur}vignette=angle={angle:.4f}:eval=init[v_vig]")
        v_cur = "[v_vig]"

    outro_st = outro_start if outro_start is not None else max(0.0, total_duration - cta_outro_dur)

    # 2. Fundo escurecido no outro (se modo outro)
    if cta_mode == "outro":
        filter_parts.append(
            f"{v_cur}drawbox=x=0:y=0:w=iw:h=ih:color=black@0.68:t=fill:enable='gte(t,{outro_st:.3f})'[v_scrim]"
        )
        v_cur = "[v_scrim]"

    # 3. Capa opcional (overlay antes da legenda/ASS)
    if cover_idx >= 0:
        if cta_mode == "outro":
            cover_sz = max(96, int(round(width * 0.36)))
            cover_sz -= cover_sz % 2
            cx = (width - cover_sz) // 2
            cy = int(round(height * 0.22))
            filter_parts.append(
                f"[{cover_idx}:v]scale={cover_sz}:{cover_sz}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={cover_sz}:{cover_sz},format=rgba,"
                f"fade=t=in:st={outro_st:.3f}:d=0.28:alpha=1[cov_img]"
            )
            filter_parts.append(
                f"{v_cur}[cov_img]overlay=x={cx}:y={cy}:shortest=1:enable='gte(t,{outro_st:.3f})'[v_cov]"
            )
            v_cur = "[v_cov]"
        elif cta_mode == "overlay":
            pad = max(12, int(round(width * 0.045)))
            cover_sz = max(36, int(round(width * 0.13)))
            cover_sz -= cover_sz % 2
            filter_parts.append(
                f"[{cover_idx}:v]scale={cover_sz}:{cover_sz}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={cover_sz}:{cover_sz},format=rgba,"
                f"fade=t=in:st=0:d=0.25:alpha=1[cov_img]"
            )
            filter_parts.append(
                f"{v_cur}[cov_img]overlay=x={pad}:y={pad}:shortest=1[v_cov]"
            )
            v_cur = "[v_cov]"

    # 4. Legenda ASS + textos de CTA (via caminho relativo ao cwd para evitar problemas de ':' no Windows)
    fonts_esc = escape_filter_path(assets_dir)
    filter_parts.append(f"{v_cur}ass={ass_filename}:fontsdir='{fonts_esc}',format=yuv420p[v_final]")

    cmd += [
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        "[v_final]",
        "-map",
        f"{audio_idx}:a",
        "-t",
        f"{total_duration:.3f}",
        "-r",
        str(fps),
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        audio_bitrate,
        "-movflags",
        "+faststart",
        str(out_path),
    ]
    return cmd
