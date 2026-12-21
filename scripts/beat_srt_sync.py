"""Analise de .srt, deteccao leve de kick/beat em Python puro e planejamento de cortes limpos."""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
from array import array
from pathlib import Path
from typing import Any

from scripts.config import DIRS
from scripts.media_analyzer import (
    build_clean_subtakes,
    detect_scene_cuts,
    load_video_exclusions,
    subtract_exclusions,
)
from scripts.process_utils import resolve_ffmpeg_binaries, run_command

_SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})"
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _to_seconds(h: str, m: str, s: str, ms: str) -> float:
    ms_padded = ms.ljust(3, "0")[:3]
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms_padded) / 1000.0


def parse_srt(srt_path: Path, audio_start: float = 0.0, target_duration: float = 0.0) -> list[dict[str, Any]]:
    """Le arquivo .srt, ajusta para o ponto inicial da musica e normaliza para o video."""
    try:
        raw = srt_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raw = srt_path.read_text(encoding="latin-1", errors="replace")

    blocks = re.split(r"\r?\n\s*\r?\n", raw.strip())
    cues: list[dict[str, Any]] = []

    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue

        time_line_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), -1)
        if time_line_idx == -1:
            continue

        match = _SRT_TIME_RE.search(lines[time_line_idx])
        if not match:
            continue

        start = _to_seconds(*match.groups()[:4])
        end = _to_seconds(*match.groups()[4:])
        text_lines = lines[time_line_idx + 1 :]
        text = " ".join(_HTML_TAG_RE.sub("", t).strip() for t in text_lines).strip()
        text = re.sub(r"\s+", " ", text)
        if not text:
            continue

        rel_start = start - audio_start
        rel_end = end - audio_start

        if rel_end <= 0.02:
            continue
        rel_start = max(0.0, rel_start)
        if target_duration > 0:
            if rel_start >= target_duration - 0.02:
                continue
            rel_end = min(target_duration, rel_end)

        if rel_end - rel_start >= 0.08:
            cues.append(
                {
                    "start": round(rel_start, 3),
                    "end": round(rel_end, 3),
                    "text": text,
                }
            )

    cues.sort(key=lambda c: c["start"])
    return cues


def _audio_cache_path(audio_path: Path, audio_start: float, duration: float, is_kick_stem: bool) -> Path:
    stat = audio_path.stat()
    raw = f"{audio_path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{audio_start:.3f}|{duration:.3f}|{int(is_kick_stem)}"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]
    return DIRS["cache_audio"] / f"beats_{digest}.json"


def detect_kick_onsets(
    audio_path: Path,
    audio_start: float = 0.0,
    duration: float = 0.0,
    is_kick_stem: bool = False,
    min_gap: float = 0.30,
    sensitivity: float = 1.35,
    threads: int = 2,
    priority_mode: str = "below_normal",
) -> list[float]:
    """Detecta pulsos de kick/batida em Python puro usando pipe PCM mono 8kHz do FFmpeg."""
    cache_file = _audio_cache_path(audio_path, audio_start, duration, is_kick_stem)
    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(cached.get("onsets"), list):
                return cached["onsets"]
        except (OSError, json.JSONDecodeError):
            pass

    ffmpeg, _ = resolve_ffmpeg_binaries()
    sample_rate = 8000
    lowpass_hz = 200 if is_kick_stem else 145

    cmd = [ffmpeg, "-hide_banner", "-v", "error", "-threads", str(max(1, threads))]
    if audio_start > 0:
        cmd += ["-ss", f"{audio_start:.3f}"]
    cmd += ["-i", str(audio_path)]
    if duration > 0:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += [
        "-vn",
        "-af",
        f"lowpass=f={lowpass_hz}",
        "-f",
        "s16le",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "pipe:1",
    ]

    res = run_command(cmd, priority_mode=priority_mode, check=True, capture_text=False)
    pcm_bytes = res.stdout or b""
    samples = array("h")
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    samples.frombytes(pcm_bytes[:usable])

    hop = 160  # 20ms por janela a 8000Hz
    energies: list[float] = []
    for idx in range(0, len(samples) - hop + 1, hop):
        acc = 0.0
        for s in samples[idx : idx + hop]:
            acc += s * s
        energies.append(math.sqrt(acc / hop))

    if len(energies) < 5:
        return []

    flux = [0.0]
    for i in range(1, len(energies)):
        flux.append(max(0.0, energies[i] - energies[i - 1]))

    win = 15  # ~0.6s total (15 para tras + 15 para frente)
    min_frames_gap = max(1, int(min_gap / 0.02))
    onsets: list[float] = []
    last_frame = -min_frames_gap

    max_flux = max(flux) or 1.0
    noise_floor = max_flux * 0.08

    for i in range(1, len(flux) - 1):
        if i - last_frame < min_frames_gap:
            continue
        if flux[i] < noise_floor:
            continue
        if not (flux[i] >= flux[i - 1] and flux[i] > flux[i + 1]):
            continue

        lo = max(0, i - win)
        hi = min(len(flux), i + win + 1)
        window_vals = flux[lo:hi]
        mean_v = sum(window_vals) / len(window_vals)
        var_v = sum((v - mean_v) ** 2 for v in window_vals) / len(window_vals)
        thresh = mean_v + sensitivity * math.sqrt(var_v)

        if flux[i] > thresh:
            onsets.append(round(i * 0.02, 3))
            last_frame = i

    try:
        cache_file.write_text(json.dumps({"onsets": onsets}, indent=2), encoding="utf-8")
    except OSError:
        pass
    return onsets


def plan_cut_timeline(
    target_duration: float,
    srt_cues: list[dict[str, Any]],
    kick_times: list[float],
    sync_mode: str = "srt",
    min_cut_dur: float = 0.85,
    max_cut_dur: float = 3.60,
) -> list[tuple[float, float]]:
    """Gera a linha do tempo de cortes [ (t0, t1), ... ] cobrindo 0 -> target_duration."""
    if target_duration <= 0.2:
        return []

    candidates: list[float] = [0.0]

    if sync_mode in ("srt", "hybrid") and srt_cues:
        for cue in srt_cues:
            candidates.append(cue["start"])

    if sync_mode == "kick" and kick_times:
        candidates.extend(kick_times)
    elif sync_mode == "hybrid" and kick_times:
        # Em modo hibrido, usa kicks apenas onde ha espacos longos sem troca de frase
        srt_pts = sorted({0.0, *(c["start"] for c in srt_cues), target_duration})
        for idx in range(len(srt_pts) - 1):
            a, b = srt_pts[idx], srt_pts[idx + 1]
            if (b - a) >= max(min_cut_dur * 2.0, max_cut_dur * 0.75):
                for kt in kick_times:
                    if a + min_cut_dur <= kt <= b - min_cut_dur:
                        candidates.append(kt)

    # Filtra e ordena respeitando min_cut_dur
    cleaned: list[float] = [0.0]
    for t in sorted(candidates):
        if min_cut_dur <= t <= target_duration - min_cut_dur:
            if t - cleaned[-1] >= min_cut_dur:
                cleaned.append(round(t, 3))

    # Subdivide trechos muito longos (> max_cut_dur) para manter dinamismo
    final_pts: list[float] = [0.0]
    pts_with_end = cleaned + [round(target_duration, 3)]
    for i in range(len(pts_with_end) - 1):
        a, b = pts_with_end[i], pts_with_end[i + 1]
        if a > final_pts[-1] + 0.05:
            final_pts.append(a)
        span = b - a
        if span > max_cut_dur:
            chunks = max(2, int(math.ceil(span / max_cut_dur)))
            step = span / chunks
            for c_idx in range(1, chunks):
                sub_t = round(a + c_idx * step, 3)
                if sub_t - final_pts[-1] >= min_cut_dur and b - sub_t >= min_cut_dur * 0.7:
                    final_pts.append(sub_t)

    final_pts.append(round(target_duration, 3))

    segments: list[tuple[float, float]] = []
    for i in range(len(final_pts) - 1):
        s, e = final_pts[i], final_pts[i + 1]
        if e - s > 0.05:
            segments.append((round(s, 3), round(e, 3)))
    return segments


def assign_clean_clips(
    timeline: list[tuple[float, float]],
    raw_videos: list[Path],
    anti_dirty_cut: bool = True,
    scene_threshold: float = 0.32,
    margin_after_cut: float = 0.45,
    margin_before_cut: float = 0.35,
    threads: int = 2,
    priority_mode: str = "below_normal",
    seed: int = 42,
    on_status: Any = None,
) -> list[dict[str, Any]]:
    """Mapeia cada corte da timeline para um trecho limpo dos videos brutos."""
    if not raw_videos:
        raise ValueError("Nenhum video bruto encontrado para montar a edicao.")

    catalog: list[dict[str, Any]] = []
    for idx, vpath in enumerate(raw_videos):
        if on_status:
            on_status(f"Analisando cortes originais ({idx + 1}/{len(raw_videos)}): {vpath.name}")
        if anti_dirty_cut:
            info = detect_scene_cuts(vpath, threshold=scene_threshold, threads=threads, priority_mode=priority_mode)
            meta = info["meta"]
            cuts = info["cuts"]
        else:
            from scripts.media_analyzer import probe_media

            meta = probe_media(vpath, priority_mode=priority_mode)
            cuts = []

        if not meta.get("has_video") or meta.get("duration", 0.0) < 0.4:
            continue

        takes = build_clean_subtakes(
            duration=meta["duration"],
            scene_cuts=cuts,
            margin_after_cut=margin_after_cut,
            margin_before_cut=margin_before_cut,
            min_take_len=0.55,
        )

        # Aplica zonas excluidas da Timeline de Descarte antes da selecao de clipes
        ex_data = load_video_exclusions(vpath)
        ex_ranges = ex_data.get("ranges") or []
        if ex_ranges:
            before_sec = sum(tk[1] - tk[0] for tk in takes)
            takes = subtract_exclusions(takes, ex_ranges, min_take_len=0.55)
            after_sec = sum(tk[1] - tk[0] for tk in takes)
            if on_status:
                on_status(
                    f"Exclusoes aplicadas em {vpath.name}: {len(ex_ranges)} zona(s) bloqueada(s), {after_sec:.1f}s uteis (de {before_sec:.1f}s)"
                )

        if takes:
            catalog.append(
                {
                    "path": vpath,
                    "meta": meta,
                    "takes": takes,
                    "take_cursor": 0,
                    "offset_in_take": 0.0,
                }
            )

    if not catalog:
        raise ValueError("Nenhum video bruto valido com duracao suficiente foi encontrado.")

    eff_seed = seed if (seed and seed > 0) else random.SystemRandom().randint(1, 9_999_999)
    rng = random.Random(eff_seed)
    order = list(range(len(catalog)))
    rng.shuffle(order)
    order_pos = 0
    last_video_idx = -1

    # Rastreia janelas ja usadas por video para forcar saltos aleatorios distantes
    for entry in catalog:
        entry["used_windows"] = []
        entry["last_start"] = None
        entry["total_clean"] = sum(max(0.0, tk[1] - tk[0]) for tk in entry["takes"])

    assignments: list[dict[str, Any]] = []
    for seg_idx, (out_start, out_end) in enumerate(timeline):
        need_dur = round(out_end - out_start, 3)

        # Escolhe proximo video evitando repetir o mesmo video em cortes consecutivos quando ha >= 2 videos
        chosen_idx = order[order_pos % len(order)]
        order_pos += 1
        if len(catalog) > 1 and chosen_idx == last_video_idx:
            chosen_idx = order[order_pos % len(order)]
            order_pos += 1

        # Procura um video que tenha takes >= need_dur
        selected_idx = chosen_idx
        eligible_takes: list[tuple[float, float]] = []
        for attempt in range(len(catalog)):
            idx_try = (chosen_idx + attempt) % len(catalog)
            if len(catalog) > 1 and idx_try == last_video_idx and attempt < len(catalog) - 1:
                continue
            cand_takes = [tk for tk in catalog[idx_try]["takes"] if (tk[1] - tk[0]) >= need_dur]
            if cand_takes:
                selected_idx = idx_try
                eligible_takes = cand_takes
                break

        entry = catalog[selected_idx]
        if eligible_takes:
            # Amostra varios pontos aleatorios ponderando pela duracao de cada take limpo
            weights = [max(0.05, (tk[1] - tk[0]) - need_dur + 0.05) for tk in eligible_takes]
            used_wins = entry["used_windows"]
            last_st = entry["last_start"]
            min_jump = min(14.0, max(3.5, entry["total_clean"] * 0.12))

            best_cand = None
            best_score = -1e18
            for _ in range(45):
                tk_start, tk_end = rng.choices(eligible_takes, weights=weights, k=1)[0]
                max_st = tk_end - need_dur
                cand = tk_start if max_st <= tk_start else rng.uniform(tk_start, max_st)

                # Penaliza sobreposicao com trechos ja usados e proximidade com o corte imediatamente anterior
                overlap_pen = 0.0
                for u0, u1 in used_wins:
                    ov = min(cand + need_dur + 1.5, u1 + 1.5) - max(cand - 1.5, u0 - 1.5)
                    if ov > 0:
                        overlap_pen += 100.0 + ov * 10.0

                jump_bonus = 0.0
                if last_st is not None:
                    dist = abs(cand - last_st)
                    if dist < min_jump:
                        jump_bonus -= (min_jump - dist) * 15.0
                    else:
                        jump_bonus += min(dist, 40.0) * 0.5

                score = jump_bonus - overlap_pen + rng.uniform(0.0, 2.0)
                if score > best_score:
                    best_score = score
                    best_cand = cand

            src_start = round(best_cand if best_cand is not None else eligible_takes[0][0], 3)
            clip_dur = need_dur
            speed_factor = 1.0
            used_wins.append((src_start, src_start + clip_dur))
            entry["last_start"] = src_start
        else:
            # Nenhum take >= need_dur: usa ponto aleatorio dentro do maior take disponivel
            longest = max(entry["takes"], key=lambda tk: tk[1] - tk[0])
            avail = max(0.3, longest[1] - longest[0])
            clip_dur = min(need_dur, avail)
            slack = max(0.0, avail - clip_dur)
            src_start = round(longest[0] + (rng.uniform(0.0, slack) if slack > 0.05 else 0.0), 3)
            speed_factor = need_dur / clip_dur if avail < need_dur else 1.0
            entry["last_start"] = src_start

        last_video_idx = selected_idx
        assignments.append(
            {
                "index": seg_idx,
                "out_start": out_start,
                "out_end": out_end,
                "duration": need_dur,
                "src_path": entry["path"],
                "src_start": src_start,
                "src_take_dur": round(clip_dur, 3),
                "speed_factor": round(min(2.5, speed_factor), 4),
                "src_width": entry["meta"]["width"],
                "src_height": entry["meta"]["height"],
            }
        )

    return assignments


_ANIME_DIRECTION_SETS = {
    "all": [
        ("Esq → Dir", -1.0, 0.0, 1.0, 0.0),
        ("Dir → Esq", 1.0, 0.0, -1.0, 0.0),
        ("Cima → Baixo", 0.0, -1.0, 0.0, 1.0),
        ("Baixo → Cima", 0.0, 1.0, 0.0, -1.0),
        ("Diag ↘", -0.85, -0.85, 0.85, 0.85),
        ("Diag ↙", 0.85, -0.85, -0.85, 0.85),
        ("Diag ↗", -0.85, 0.85, 0.85, -0.85),
        ("Diag ↖", 0.85, 0.85, -0.85, -0.85),
    ],
    "horizontal": [
        ("Esq → Dir", -1.0, 0.0, 1.0, 0.0),
        ("Dir → Esq", 1.0, 0.0, -1.0, 0.0),
    ],
    "vertical": [
        ("Cima → Baixo", 0.0, -1.0, 0.0, 1.0),
        ("Baixo → Cima", 0.0, 1.0, 0.0, -1.0),
    ],
    "cardinal": [
        ("Esq → Dir", -1.0, 0.0, 1.0, 0.0),
        ("Dir → Esq", 1.0, 0.0, -1.0, 0.0),
        ("Cima → Baixo", 0.0, -1.0, 0.0, 1.0),
        ("Baixo → Cima", 0.0, 1.0, 0.0, -1.0),
    ],
}


def assign_anime_directions(
    assignments: list[dict[str, Any]],
    direction_pool: str = "all",
    frequency: str = "always",
    seed: int = 0,
) -> list[dict[str, Any]]:
    """Atribui vetores de movimento A(ax,ay)->B(bx,by) sem repetir a mesma direcao seguida."""
    eff_seed = seed if (seed and seed > 0) else random.SystemRandom().randint(1, 9_999_999)
    rng = random.Random(eff_seed + 7919)
    pool = list(_ANIME_DIRECTION_SETS.get(direction_pool, _ANIME_DIRECTION_SETS["all"]))

    bag: list[tuple[str, float, float, float, float]] = []
    last_label = ""
    last_dx = 0.0
    last_dy = 0.0

    for idx_seg, item in enumerate(assignments):
        should_move = True
        if frequency == "alternating":
            should_move = (idx_seg % 2 == 0)
        elif frequency == "random_50":
            should_move = rng.random() < 0.50
        elif frequency == "random_30":
            should_move = rng.random() < 0.30

        if not should_move:
            item["motion"] = None
            continue

        if not bag:
            bag = list(pool)
            rng.shuffle(bag)

        # Escolhe uma direcao que nao repita o mesmo sentido do corte anterior
        chosen_idx = 0
        for idx, cand in enumerate(bag):
            label, ax, ay, bx, by = cand
            dx = bx - ax
            dy = by - ay
            same_label = label == last_label
            # Evita ir para o mesmo lado no eixo dominante duas vezes seguidas
            same_x = dx != 0 and last_dx != 0 and (dx * last_dx > 0)
            same_y = dy != 0 and last_dy != 0 and (dy * last_dy > 0)
            if not same_label and not (same_x and (dy == 0 or same_y)):
                chosen_idx = idx
                break
        else:
            # Fallback para conjunto pequeno (ex.: horizontal 2 opcoes): so garante nao repetir o anterior
            for idx, cand in enumerate(bag):
                if cand[0] != last_label:
                    chosen_idx = idx
                    break

        label, ax, ay, bx, by = bag.pop(chosen_idx)
        last_label = label
        last_dx = bx - ax
        last_dy = by - ay

        item["motion"] = {
            "label": label,
            "ax": ax,
            "ay": ay,
            "bx": bx,
            "by": by,
        }

    return assignments
