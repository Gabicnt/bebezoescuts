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
    manual_x: float = 0.0,
    manual_y: float = 0.0,
    manual_zoom: float = 1.0,
    manual_stretch: float = 1.0,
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
    manual_filter = ""
    mz = max(1.0, min(4.0, float(manual_zoom or 1.0)))
    ms = max(0.5, min(2.0, float(manual_stretch or 1.0)))
    mx = max(-1.0, min(1.0, float(manual_x or 0.0)))
    my = max(-1.0, min(1.0, float(manual_y or 0.0)))
    if mz > 1.001 or abs(ms - 1.0) > 0.001 or mx or my:
        # Enquadramento manual (port Bebezão): zoom/esticar + deslocar janela.
        sw = int(round(dst_w * mz * ms)); sw += sw % 2
        sh = int(round(dst_h * mz)); sh += sh % 2
        sw = max(sw, dst_w); sh = max(sh, dst_h)
        manual_filter = (
            f"scale={sw}:{sh}:flags=lanczos,setsar=1,"
            f"crop={dst_w}:{dst_h}:x='(iw-ow)/2*(1+{mx:.3f})':y='(ih-oh)/2*(1+{my:.3f})'"
        )
    if "[bg]" in framing:
        # blur_pad usa grafo composto; separa via filter_complex
        prefix = f"[0:v]{','.join(vf_chain)}," if vf_chain else "[0:v]"
        suffix = (f",{manual_filter}" if manual_filter else "") + f",fps={fps},format=yuv420p[vout]"
        filter_arg = ["-filter_complex", f"{prefix}{framing}{suffix}", "-map", "[vout]"]
    else:
        vf_chain.append(framing)
        if manual_filter:
            vf_chain.append(manual_filter)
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


def _thin_times(times: list[float], cap: int = 48) -> list[float]:
    """Limita nº de termos nas expressões (beat a cada ~0,5s em vídeo
    longo geraria expressão gigante); afina uniformemente."""
    clean = sorted({round(float(t), 3) for t in times if float(t) >= 0})
    if len(clean) <= cap:
        return clean
    step = len(clean) / cap
    return [clean[int(i * step)] for i in range(cap)]


def _pulse_expr(beats: list[float], decay: float = 0.09) -> str:
    """1,0 no beat decaindo p/ 0 (soma de exponenciais, teto ~1)."""
    terms = "+".join(
        f"exp(-max(0,t-{b:.3f})/{decay:.3f})*gte(t,{b:.3f})" for b in beats)
    return f"min(1,{terms})" if terms else "0"


def _zoom_keyframe_expr(keyframes: Any) -> str:
    """Fator de zoom piecewise a partir de keyframes da Timeline Pro.

    [{time, value, easing}] -> expressao ffmpeg em t (segundos):
    antes do 1o segura o valor, entre dois interpola (linear /
    ease_in_out senoidal / step = segura ate o proximo), depois do
    ultimo segura. Teto de 64 keyframes p/ expressao nao explodir.
    """
    pts: list[tuple[float, float, str]] = []
    if isinstance(keyframes, list):
        for item in keyframes[:64]:
            if not isinstance(item, dict):
                continue
            try:
                t = max(0.0, float(item.get("time", 0.0)))
                v = max(1.0, min(3.0, float(item.get("value", 1.0))))
            except (TypeError, ValueError):
                continue
            easing = str(item.get("easing") or "linear").lower()
            pts.append((round(t, 3), round(v, 3),
                        easing if easing in ("linear", "ease_in_out", "step") else "linear"))
    pts.sort()
    if not pts or all(v <= 1.001 for _t, v, _e in pts):
        return ""
    expr = f"{pts[-1][1]:.3f}"
    for (t0, v0, easing), (t1, v1, _e1) in reversed(list(zip(pts, pts[1:]))):
        span = max(0.001, t1 - t0)
        if easing == "step":
            seg = f"{v0:.3f}"
        elif easing == "ease_in_out":
            seg = (f"({v0:.3f}+({v1 - v0:+.3f})*"
                   f"(0.5*(1-cos(PI*min(1,max(0,(t-{t0:.3f})/{span:.3f}))))))")
        else:
            seg = (f"({v0:.3f}+({v1 - v0:+.3f})*"
                   f"min(1,max(0,(t-{t0:.3f})/{span:.3f})))")
        expr = f"if(lt(t,{t1:.3f}),{seg},{expr})"
    if pts[0][0] > 0:
        expr = f"if(lt(t,{pts[0][0]:.3f}),{pts[0][1]:.3f},{expr})"
    return f"({expr})"


def build_black_segment_command(
    ffmpeg_bin: str,
    out_path: Path,
    target_dur: float,
    dst_w: int,
    dst_h: int,
    fps: int,
    threads: int,
) -> list[str]:
    """Segmento preto (buraco na Timeline Pro entre clipes)."""
    return [
        ffmpeg_bin, "-y", "-hide_banner", "-v", "error",
        "-threads", str(max(1, threads)),
        "-f", "lavfi",
        "-i", f"color=c=black:s={dst_w}x{dst_h}:r={fps}:d={max(0.1, target_dur):.3f}",
        "-an", "-t", f"{max(0.1, target_dur):.3f}",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "15",
        "-pix_fmt", "yuv420p", str(out_path),
    ]


def _build_effects_chain(
    effects: dict[str, Any],
    beat_times: Optional[list[float]],
    segment_durations: list[float],
    width: int,
    height: int,
    total_duration: float,
) -> str:
    """Cadeia de efeitos de fundo (antes da legenda: letra limpa).

    Chaves (formato dos presets do Bebezão): pixelate (int>1),
    dark_grade/dream_grade/light_vignette (0..1), soft_lowres, blur,
    rgb_shift (px), sharpness, noise,
    flash_beat/flash_intensity, beat_boom/
    boom_intensity, jump_cut/jump_factor, shake/shake_amplitude,
    squash/squash_intensity, zoom/zoom_amount. Sem efeito ativo
    devolve "" (comando idêntico ao original). Pulsos usam
    beat_times; sem ele, os inícios dos segmentos (cortes no beat);
    beat_times=[] desliga pulso (shake vira contínuo).
    """
    def _num(key: str, default: float = 0.0) -> float:
        try:
            return float(effects.get(key, default) or 0)
        except (TypeError, ValueError):
            return default

    def _on(key: str) -> bool:
        v = effects.get(key)
        return bool(v) and v != "none"

    boundaries: list[float] = []
    acc = 0.0
    for dur in segment_durations[:-1]:
        acc += float(dur)
        boundaries.append(round(acc, 3))
    beats = _thin_times(beat_times if beat_times is not None
                        else [0.0, *boundaries])
    pulse = _pulse_expr(beats)

    parts: list[str] = []

    # Squash anamórfico: deforma o conteúdo, canvas continua width×height.
    squash = str(effects.get("squash") or "none")
    if squash in ("compress_h", "stretch_h"):
        inten = max(0.0, min(0.5, _num("squash_intensity", 0.25)))
        sx, sy = (1.0 - inten, 1.0 + inten) if squash == "compress_h" \
            else (1.0 + inten, 1.0 - inten)
        tw = int(width * sx) // 2 * 2
        th = int(height * sy) // 2 * 2
        pw, ph = max(width, tw), max(height, th)
        parts.append(
            f"scale={tw}:{th},pad={pw}:{ph}:({pw}-iw)/2:({ph}-ih)/2:black,"
            f"crop={width}:{height}:({pw}-{width})/2:({ph}-{height})/2,setsar=1")

    # Shake: crop deslocado senoidal (amplitude modulada pelo pulso).
    if _on("shake"):
        amp = int(max(2, min(16, _num("shake_amplitude", 6))))
        env = pulse if beats else "1"
        parts.append(
            f"crop=w={width - 2 * amp}:h={height - 2 * amp}:"
            f"x='{amp}+{amp}*sin(t*47)*({env})':"
            f"y='{amp}+{amp}*cos(t*39)*({env})',"
            f"pad={width}:{height}:{amp}:{amp}:black")

    # Zoom lento + boom + jump num scale/crop só (eval=frame).
    factor_terms: list[str] = []
    if _on("zoom"):
        amount = max(0.0, min(0.35, _num("zoom_amount", 0.12)))
        if amount > 0:
            if 1 < len(segment_durations) <= 32 and boundaries:
                # Reinicia a cada segmento: t local = t - início do trecho.
                expr = "0"
                for b in boundaries:
                    expr = f"max({expr},{b:.3f}*gte(t,{b:.3f}))"
                local = f"(t-({expr}))"
                seg_dur = max(0.1, total_duration / len(segment_durations))
                factor_terms.append(
                    f"(1+{amount:.3f}*min(1,{local}/{seg_dur:.3f}))")
            else:
                factor_terms.append(
                    f"(1+{amount:.3f}*min(1,t/{max(0.1, total_duration):.3f}))")
    if _on("beat_boom") and beats:
        boom = max(0.0, min(0.15, _num("boom_intensity", 0.06)))
        if boom > 0:
            factor_terms.append(f"(1+{boom:.4f}*({pulse}))")
    if _on("jump_cut") and boundaries:
        # Alterna o enquadramento a cada corte (punch in/out), sem
        # depender de beat_times: índice do segmento via soma de gte.
        jump = max(0.0, min(0.18, (_num("jump_factor", 2.0) - 1.0) * 0.06))
        if jump > 0:
            idx_expr = "+".join(f"gte(t,{b:.3f})" for b in _thin_times(boundaries, 64))
            factor_terms.append(f"(1+{jump:.4f}*mod({idx_expr},2))")
    kf_expr = _zoom_keyframe_expr(effects.get("pro_zoom_keyframes"))
    if kf_expr:
        factor_terms.append(kf_expr)
    if factor_terms:
        factor = "*".join(factor_terms)
        parts.append(
            f"scale=w='trunc(iw*({factor})/2)*2':"
            f"h='trunc(ih*({factor})/2)*2':eval=frame,"
            f"crop={width}:{height}")

    # Pixelate PSX: reduz e amplia com neighbor (pixel blocado).
    pixelate = int(_num("pixelate", 1))
    if pixelate > 1:
        pixelate = min(8, pixelate)
        small_w = max(2, (width // pixelate) // 2 * 2)
        small_h = max(2, (height // pixelate) // 2 * 2)
        parts.append(
            f"scale={small_w}:{small_h}:flags=neighbor,"
            f"scale={width}:{height}:flags=neighbor")

    # Baixa resolução suave (dreamy/lo-fi): reduz e amplia com bilinear,
    # diferente do pixelate neighbor/PSX. Blur depois apaga detalhe fino.
    soft_lowres = int(_num("soft_lowres", 1))
    if soft_lowres > 1:
        soft_lowres = min(8, soft_lowres)
        small_w = max(2, (width // soft_lowres) // 2 * 2)
        small_h = max(2, (height // soft_lowres) // 2 * 2)
        parts.append(
            f"scale={small_w}:{small_h}:flags=bilinear,"
            f"scale={width}:{height}:flags=bilinear")
    blur = max(0.0, min(30.0, _num("blur")))
    if blur > 0:
        parts.append(f"gblur=sigma={blur:.2f}:steps=2")

    # Grade dreamy azul/verde: lava contraste, satura e empurra sombras
    # p/ azul e meios-tons p/ verde/ciano (referência lyric lo-fi).
    dream = max(0.0, min(1.0, _num("dream_grade")))
    if dream > 0:
        parts.append(
            f"eq=brightness={0.045 * dream:.3f}:contrast={1 - 0.10 * dream:.3f}"
            f":saturation={1 + 0.45 * dream:.3f},"
            f"colorbalance=rs={-0.10 * dream:.3f}:gs={0.04 * dream:.3f}"
            f":bs={0.22 * dream:.3f}:rm={-0.06 * dream:.3f}"
            f":gm={0.10 * dream:.3f}:bm={0.10 * dream:.3f}"
            f":rh={-0.04 * dream:.3f}:gh={0.05 * dream:.3f}"
            f":bh={0.12 * dream:.3f}")

    # Vinheta clara: inverte, aplica vinheta escura e inverte de volta,
    # clareando bordas/cantos em vez de escurecer.
    light_vig = max(0.0, min(1.0, _num("light_vignette")))
    if light_vig > 0:
        angle = 3.14159 * (0.10 + light_vig * 0.24)
        parts.append(f"negate,vignette=angle={angle:.4f}:eval=init,negate")

    # Grade escura aesthetic: escurece, contraste sobe, cor dessatura.
    grade = max(0.0, min(1.0, _num("dark_grade")))
    if grade > 0:
        parts.append(
            f"eq=brightness={-0.10 * grade:.3f}:contrast={1 + 0.25 * grade:.3f}"
            f":saturation={1 - 0.45 * grade:.3f}")
    # Aberração cromática glitch (canais R/B deslocados em sentidos opostos).
    rgb = int(max(0, min(24, _num("rgb_shift"))))
    if rgb > 0:
        parts.append(f"rgbashift=rh={rgb}:bh={-rgb}")

    # Nitidez antes do grão (senão o unsharp amplifica o ruído).
    sharp = max(0.0, min(2.0, _num("sharpness")))
    if sharp > 0:
        parts.append(f"unsharp=5:5:{sharp:.2f}:5:5:0.0")
    noise = max(0.0, min(50.0, _num("noise")))
    if noise > 0:
        parts.append(f"noise=alls={noise:.0f}:allf=t+u")

    # Flash no beat: eq com enable nas janelas dos beats.
    if _on("flash_beat") and beats:
        flash = max(0.0, min(0.5, _num("flash_intensity", 0.18)))
        if flash > 0:
            windows = "+".join(f"between(t,{b:.3f},{b + 0.12:.3f})"
                               for b in beats)
            parts.append(f"eq=brightness={flash:.3f}:enable='{windows}'")

    return ",".join(parts)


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
    effects: Optional[dict[str, Any]] = None,
    beat_times: Optional[list[float]] = None,
    sfx_clips: Optional[list[dict[str, Any]]] = None,
) -> list[str]:
    """Monta comando final de composicao (concat/xfade + vinheta + legenda ASS + capa/CTA + audio).

    effects/beat_times (opcionais, formato dos presets do Bebezão):
    pixelate, sharpness, noise, flash_beat, beat_boom, jump_cut,
    shake, squash, zoom — aplicados no fundo, antes da legenda.
    Sem effects, o comando é idêntico ao original.
    """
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

    # SFX da Timeline Pro: entradas extras depois da capa, mixadas no
    # audio principal com atraso/volume proprios (sem SFX, nada muda).
    sfx = [s for s in (sfx_clips or []) if isinstance(s, dict) and s.get("path")]
    sfx_first_idx = (cover_idx + 1) if cover_idx >= 0 else (audio_idx + 1)
    for clip in sfx:
        cmd += ["-i", str(clip["path"])]

    # 1. Vinheta por cima da imagem (antes da legenda/CTA para manter texto nitido)
    if vignette_strength > 0.01:
        angle = 3.14159 * (0.12 + min(1.0, vignette_strength) * 0.26)
        filter_parts.append(f"{v_cur}vignette=angle={angle:.4f}:eval=init[v_vig]")
        v_cur = "[v_vig]"

    # 1.5. Efeitos de fundo (pixelate/boom/flash/...) antes da legenda
    if effects:
        chain = _build_effects_chain(
            effects, beat_times, segment_durations, width, height,
            total_duration)
        if chain:
            filter_parts.append(f"{v_cur}{chain}[v_fx]")
            v_cur = "[v_fx]"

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
    fonts_dir = assets_dir / "fonts"
    fonts_esc = escape_filter_path(fonts_dir if fonts_dir.is_dir() else assets_dir)
    filter_parts.append(f"{v_cur}ass={ass_filename}:fontsdir='{fonts_esc}',format=yuv420p[v_final]")

    audio_map = f"{audio_idx}:a"
    if sfx:
        filter_parts.append(
            f"[{audio_idx}:a]atrim=0:{total_duration:.3f},asetpts=PTS-STARTPTS[a_main]")
        labels = ["[a_main]"]
        for i, clip in enumerate(sfx):
            try:
                start = max(0.0, float(clip.get("start", 0.0)))
                dur = max(0.05, min(120.0, float(clip.get("duration", 1.0))))
                volume = max(0.0, min(2.0, float(clip.get("volume", 0.8))))
            except (TypeError, ValueError):
                start, dur, volume = 0.0, 1.0, 0.8
            delay_ms = int(round(start * 1000))
            filter_parts.append(
                f"[{sfx_first_idx + i}:a]atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,"
                f"volume={volume:.3f},adelay={delay_ms}|{delay_ms}[a_sfx{i}]")
            labels.append(f"[a_sfx{i}]")
        filter_parts.append(
            f"{''.join(labels)}amix=inputs={len(labels)}:duration=first:"
            "dropout_transition=0:normalize=0[a_final]")
        audio_map = "[a_final]"

    cmd += [
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        "[v_final]",
        "-map",
        audio_map,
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
