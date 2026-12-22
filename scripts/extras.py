"""Extras portados do Bebezão Cuts (nosso) para o fork do Açoguibo.

Só stdlib — o motor do fork continua sem dependência nova. Este módulo
é a ponte entre os dois mundos:

- ``load_style_presets``: lê os presets de estilo do nosso app
  (``presets/*.json`` do lyric-video-maker) e traduz para os ``params``
  que o ``render_engine`` do fork já entende (+ ``subtitle_mode`` /
  ``effects``, consumidos por ``subtitle_ass`` / ``ffmpeg_builder``).
- ``parse_lyrics_input`` / ``align_lyrics`` / ``cues_to_srt``: letra
  colada (txt/srt/lrc) casada com tempos palavra-a-palavra (Whisper),
  gerando o .srt que o fork consome.
- ``validate_youtube_url`` / ``youtube_import``: importação via
  yt-dlp *se estiver instalado* (erro claro se não estiver).
- ``render_plan``: cache em duas camadas (fundo × composição) —
  diz se o fundo pode ser reaproveitado e por quê.
- Helpers de segurança de upload: whitelist de extensão por pasta,
  teto de tamanho e nome seguro (sem path traversal).
"""

from __future__ import annotations

import difflib
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlparse

# ---------------------------------------------------------------------------
# Presets de estilo (nosso formato -> params do fork)
# ---------------------------------------------------------------------------

# Nosso font_size é px numa tela de 1080 de largura; o fork usa
# subtitle_size_pct (% da largura). 64px -> 5,93% ≈ default 5,8 do fork.
_REF_WIDTH = 1080.0
_REF_HEIGHT = 1920.0


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _effects_from_preset(data: dict[str, Any]) -> dict[str, Any]:
    """Normaliza os efeitos do preset nosso p/ o dict de ffmpeg_builder."""
    raw = data.get("effects") or {}
    eff: dict[str, Any] = {}

    def _num(key: str, default: float = 0.0) -> float:
        try:
            return float(raw.get(key, default) or 0)
        except (TypeError, ValueError):
            return default

    pixelate = int(_num("pixelate", 1))
    if pixelate > 1:
        eff["pixelate"] = int(_clamp(pixelate, 2, 8))
    if _num("sharpness") > 0:
        eff["sharpness"] = round(_clamp(_num("sharpness"), 0.0, 2.0), 3)
    if _num("noise") > 0:
        eff["noise"] = round(_clamp(_num("noise"), 0.0, 50.0), 1)
    soft_lowres = int(_num("soft_lowres", 1))
    if soft_lowres > 1:
        eff["soft_lowres"] = int(_clamp(soft_lowres, 2, 8))
    if _num("blur") > 0:
        eff["blur"] = round(_clamp(_num("blur"), 0.0, 30.0), 2)
    if _num("dream_grade") > 0:
        eff["dream_grade"] = round(_clamp(_num("dream_grade"), 0.0, 1.0), 3)
    if _num("light_vignette") > 0:
        eff["light_vignette"] = round(_clamp(_num("light_vignette"), 0.0, 1.0), 3)
    if _num("dark_grade") > 0:
        eff["dark_grade"] = round(_clamp(_num("dark_grade"), 0.0, 1.0), 3)
    if _num("rgb_shift") > 0:
        eff["rgb_shift"] = int(_clamp(_num("rgb_shift"), 1, 24))
    if raw.get("flash_beat"):
        eff["flash_beat"] = True
        eff["flash_intensity"] = round(_clamp(_num("flash_intensity", 0.18), 0.0, 0.5), 3)
    if raw.get("beat_boom"):
        eff["beat_boom"] = True
        eff["boom_intensity"] = round(_clamp(_num("boom_intensity", 0.06), 0.0, 0.15), 4)
    if raw.get("jump_cut"):
        eff["jump_cut"] = True
        eff["jump_factor"] = round(_clamp(_num("jump_factor", 2.0), 1.0, 4.0), 3)
    if raw.get("shake", data.get("shake")):
        eff["shake"] = True
    squash = str(data.get("squash") or raw.get("squash") or "none")
    if squash not in ("none", ""):
        eff["squash"] = squash
        try:
            eff["squash_intensity"] = round(
                _clamp(float(data.get("squash_intensity", 0.25)), 0.0, 0.5), 3)
        except (TypeError, ValueError):
            eff["squash_intensity"] = 0.25
    if data.get("zoom", raw.get("zoom")):
        eff["zoom"] = True
        if _num("zoom_amount") > 0:
            eff["zoom_amount"] = round(_clamp(_num("zoom_amount"), 0.0, 0.35), 3)
    return eff


def _preset_cost(params: dict[str, Any], eff: dict[str, Any]) -> str:
    """Custo legível do preset p/ o seletor (o que muda no render)."""
    score = 0
    motivos: list[str] = []
    if params.get("preset_key") == "9_16_final":
        score += 1
        motivos.append("1080×1920")
    if int(params.get("fps") or 30) >= 60:
        score += 2
        motivos.append("60 fps")
    for key, label in (("pixelate", "pixelate"), ("beat_boom", "boom no beat"),
                       ("flash_beat", "flash no beat"), ("jump_cut", "jump cut"),
                       ("shake", "shake"), ("noise", "grão"),
                       ("dark_grade", "grade escura"), ("rgb_shift", "RGB shift"),
                       ("soft_lowres", "baixa resolução suave"), ("blur", "blur"),
                       ("dream_grade", "grade azul/verde"),
                       ("light_vignette", "vinheta clara"),
                       ("sharpness", "nitidez"), ("squash", "squash")):
        if eff.get(key):
            score += 1
            motivos.append(label)
    nivel = "leve" if score <= 1 else "médio" if score <= 3 else "pesado"
    detalhe = ", ".join(motivos) if motivos else "sem efeitos de fundo"
    return f"{nivel} — {detalhe}"


def _map_preset(slug: str, data: dict[str, Any]) -> dict[str, Any]:
    style = data.get("subtitle_style") or {}
    raw_eff = data.get("effects") or {}
    eff = _effects_from_preset(data)

    # Qualidade: final por padrão (aplicar estilo não rebaixa o render);
    # turbo só se o preset pedir explicitamente. preset_key_turbo vai
    # junto p/ a UI oferecer a prévia rápida do mesmo estilo.
    if data.get("preset_key") in ("9_16_final", "9_16_turbo", "1_1_final", "4_5_final"):
        preset_key = str(data["preset_key"])
    elif data.get("turbo"):
        preset_key = "9_16_turbo"
    else:
        preset_key = "9_16_final"

    try:
        fps = int(raw_eff.get("fps") or data.get("fps") or 30)
    except (TypeError, ValueError):
        fps = 30
    fps = int(_clamp(fps, 24, 60))

    cut_mode = str(data.get("cut_mode") or "beat")
    # beat/shake cortam no ritmo (kick) respeitando a frase -> hybrid;
    # scene (notícia/foto) corta na frase -> srt.
    sync_mode = "srt" if cut_mode == "scene" else "hybrid"
    try:
        min_cut = float(data.get("min_cut", 0.5))
    except (TypeError, ValueError):
        min_cut = 0.5
    min_cut = round(_clamp(min_cut, 0.35, 10.0), 3)
    max_cut = round(_clamp(min_cut * 4.0, min_cut + 0.4, 6.0), 3)

    # Legenda ("none" = sem legenda nenhuma)
    if str(style.get("subtitle_mode") or data.get("subtitle_mode") or "").lower() in ("none", "off", "sem_legenda"):
        subtitle_mode = "none"
    elif str(style.get("subtitle_mode") or "").startswith("motion-"):
        subtitle_mode = str(style["subtitle_mode"])
    elif style.get("kinetic") or raw_eff.get("kinetic_lyric"):
        subtitle_mode = "kinetic"
    elif style.get("semantic_highlight"):
        subtitle_mode = "semantic"
    else:
        subtitle_mode = "normal"
    try:
        font_px = float(style.get("font_size", 64))
    except (TypeError, ValueError):
        font_px = 64.0
    size_pct = round(_clamp(font_px / _REF_WIDTH * 100.0, 2.0, 22.0), 2)
    try:
        scale_y = float(style["scale_y"]) / 100.0 if "scale_y" in style else 1.10
    except (TypeError, ValueError):
        scale_y = 1.10
    position = str(style.get("position") or "middle")
    halign = str(style.get("alignment") or "center")
    try:
        margin_v = float(style.get("margin_v", 60))
    except (TypeError, ValueError):
        margin_v = 60.0
    # Nosso "middle" com margin_v grande (notícia: 420) é meio-baixo;
    # no fork isso é alignment 2 + pos_pct a partir de baixo.
    if position == "middle" and margin_v >= 200:
        alignment, pos_pct = 2, round(margin_v / _REF_HEIGHT * 100.0, 1)
    else:
        row = {"bottom": 0, "middle": 1, "top": 2}.get(position, 1)
        col = {"left": 1, "center": 2, "right": 3}.get(halign, 2)
        alignment = row * 3 + col
        pos_pct = round(_clamp(margin_v / _REF_HEIGHT * 100.0, 2.0, 40.0), 1) \
            if position != "middle" else 14.0

    try:
        vignette = float(data.get("vignette_strength",
                                  0.75 if "void" in slug else 0.45))
    except (TypeError, ValueError):
        vignette = 0.45

    params: dict[str, Any] = {
        "preset_key": preset_key,
        "preset_key_turbo": "9_16_turbo",
        "fps": fps,
        "sync_mode": sync_mode,
        "min_cut_dur": min_cut,
        "max_cut_dur": max_cut,
        "framing_mode": "cover_smart",
        "transition_mode": "cut_bounce",
        "vignette_strength": round(_clamp(vignette, 0.0, 1.0), 3),
        "subtitle_font": str(style.get("font_name") or "Comic Sans MS"),
        "subtitle_size_pct": size_pct,
        "subtitle_scale_y": round(_clamp(scale_y, 0.7, 1.8), 3),
        "subtitle_alignment": alignment,
        "subtitle_pos_pct": pos_pct,
        # Notícia/kinetic preservam a caixa do texto; lyric normal é
        # minúscula (estética do fork).
        "subtitle_lowercase": subtitle_mode == "normal",
        "subtitle_mode": subtitle_mode,
        "subtitle_color": str(style.get("color") or "#FFFFFF"),
        "outline_color": str(style.get("outline_color") or "#000000"),
        "highlight_color": str(style.get("highlight_color") or "#FFD200"),
        "kinetic_colors": bool(style.get("kinetic_colors",
                                         raw_eff.get("kinetic_colors", False))),
        "kinetic_emoji": bool(style.get("kinetic_emoji",
                                        raw_eff.get("kinetic_emoji", True))),
        "max_words_chunk": int(_clamp(
            float(style.get("max_words_per_chunk", 4) or 4), 2, 6)),
        "effects": eff,
    }
    return {
        "name": str(data.get("name") or slug),
        "description": str(data.get("description") or ""),
        "cost": _preset_cost(params, eff),
        "params": params,
    }


def load_style_presets(presets_dir: Path | str) -> dict[str, dict[str, Any]]:
    """Lê ``*.json`` do nosso formato -> {slug: {name, description, cost, params}}.

    ``params`` já vem nos nomes do fork (preset_key, fps, sync_mode,
    min/max_cut_dur, subtitle_*, subtitle_mode, effects) p/ a UI só
    mesclar no payload do render. JSON quebrado é ignorado (não derruba
    a lista inteira); pasta inexistente devolve {}.
    """
    folder = Path(presets_dir)
    out: dict[str, dict[str, Any]] = {}
    if not folder.is_dir():
        return out
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            out[path.stem] = _map_preset(path.stem, data)
    return out


# ---------------------------------------------------------------------------
# Letra colada -> cues (txt / srt / lrc + alinhamento com Whisper)
# ---------------------------------------------------------------------------

def _parse_srt_time(s: str) -> float:
    m = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)", s.strip())
    if not m:
        raise ValueError(f"Tempo SRT inválido: {s!r}")
    h, mi, sec, ms = map(int, m.groups())
    return h * 3600 + mi * 60 + sec + ms / 1000.0


def _srt_cues(text: str) -> list[dict[str, Any]]:
    cues: list[dict[str, Any]] = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = [ln for ln in block.strip().splitlines() if ln.strip()]
        time_line = next((ln for ln in lines if "-->" in ln), None)
        if not time_line:
            continue
        a, b = time_line.split("-->", 1)
        txt = " ".join(lines[lines.index(time_line) + 1:]).strip()
        if txt:
            cues.append({"start": _parse_srt_time(a),
                         "end": _parse_srt_time(b), "text": txt})
    return sorted(cues, key=lambda c: c["start"])


def parse_lyrics_input(text: str) -> list[str]:
    """Letra colada -> linhas (1 linha = 1 legenda).

    Aceita letra pura, .srt colado (tempos ignorados — quem manda é a
    sincronização nova) e .lrc (carimbos [mm:ss] removidos). Linhas de
    seção ([Refrão], (intro)) e vazias são descartadas. Marcações
    **palavra** são preservadas (destaque semântico).
    """
    text = (text or "").strip()
    if not text:
        return []
    if "-->" in text:
        return [c["text"] for c in _srt_cues(text)]
    lines: list[str] = []
    for raw in text.splitlines():
        line = re.sub(r"\[\d{1,2}:\d{2}(?:[.:]\d{1,3})?\]", "", raw).strip()
        # tags de metadado LRC: [ti:...], [ar:...], [offset:...]
        line = re.sub(r"^\[(?:ti|ar|al|by|offset|length|re|ve):.*\]$", "", line).strip()
        if not line or re.fullmatch(r"[\[\(].*[\]\)]", line):
            continue
        lines.append(line)
    return lines


def _norm_token(word: str) -> str:
    w = unicodedata.normalize("NFKD", word.lower().strip("*"))
    w = "".join(c for c in w if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", w)


def align_lyrics(lines: list[str],
                 words: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Casa a letra pronta com tempos palavra-a-palavra (Whisper).

    O texto final é o da letra do usuário; o Whisper só diz ONDE cada
    palavra cai. Palavras iguais viram âncoras (SequenceMatcher) e os
    buracos são interpolados. ``words``: [{text|word, start, end}].
    Devolve (cues [{start,end,text}], {matched, total}).
    """
    lyric_tokens: list[tuple[int, str]] = []
    for li, line in enumerate(lines):
        for tok in line.split():
            lyric_tokens.append((li, _norm_token(tok)))
    heard = [(_norm_token(str(w.get("text", w.get("word", "")))),
              float(w["start"]), float(w["end"]))
             for w in words if _norm_token(str(w.get("text", w.get("word", ""))))]
    if not lyric_tokens:
        raise ValueError("Cole a letra primeiro (uma linha por verso).")
    if not heard:
        raise ValueError("Não achei palavras no áudio — confira o vocal/mix.")

    a = [t for _, t in lyric_tokens]
    b = [t for t, _, _ in heard]
    anchors: dict[int, int] = {}
    for block in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_matching_blocks():
        for k in range(block.size):
            anchors[block.a + k] = block.b + k

    times: list[Optional[tuple[float, float]]] = [None] * len(a)
    for li_idx, wi in anchors.items():
        times[li_idx] = (heard[wi][1], heard[wi][2])
    anchor_idx = sorted(anchors)
    avg_dur = 0.35
    if anchor_idx:
        durs = [heard[anchors[i]][2] - heard[anchors[i]][1] for i in anchor_idx]
        avg_dur = max(0.12, sum(durs) / len(durs))
    for i in range(len(a)):
        if times[i] is not None:
            continue
        prev = max((j for j in anchor_idx if j < i), default=None)
        nxt = min((j for j in anchor_idx if j > i), default=None)
        if prev is not None and nxt is not None:
            t0, t1 = times[prev][1], times[nxt][0]  # type: ignore[index]
            frac = (i - prev) / (nxt - prev)
            start = t0 + (t1 - t0) * frac
            times[i] = (start, start + max(0.12, (t1 - t0) / (nxt - prev)))
        elif prev is not None:
            start = times[prev][1] + avg_dur * (i - prev - 1)  # type: ignore[index]
            times[i] = (start, start + avg_dur)
        elif nxt is not None:
            end = max(0.0, times[nxt][0] - avg_dur * (nxt - i - 1))  # type: ignore[index]
            times[i] = (max(0.0, end - avg_dur), end)
        else:
            t0, t1 = heard[0][1], heard[-1][2]
            start = t0 + (t1 - t0) * i / len(a)
            times[i] = (start, start + max(0.12, (t1 - t0) / len(a)))

    cues: list[dict[str, Any]] = []
    for li, line in enumerate(lines):
        idx = [i for i, (l, _) in enumerate(lyric_tokens) if l == li]
        if not idx:
            continue
        start = times[idx[0]][0]  # type: ignore[index]
        end = times[idx[-1]][1] + 0.15  # type: ignore[index]
        cues.append({"start": round(max(0.0, start), 3),
                     "end": round(max(end, start + 0.3), 3),
                     "text": line.strip()})
    for i in range(len(cues) - 1):
        if cues[i]["end"] > cues[i + 1]["start"]:
            cues[i]["end"] = round(max(cues[i]["start"] + 0.2,
                                       cues[i + 1]["start"]), 3)
    return cues, {"matched": len(anchors), "total": len(a)}


def _fmt_srt_time(t: float) -> str:
    h, r = divmod(max(0.0, t), 3600)
    m, s = divmod(r, 60)
    return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int(round((s % 1) * 1000)):03d}"


def cues_to_srt(cues: list[dict[str, Any]]) -> str:
    """Cues [{start,end,text}] -> texto .srt (formato que o fork lê)."""
    out = []
    for i, c in enumerate(sorted(cues, key=lambda x: x["start"]), 1):
        out.append(f"{i}\n{_fmt_srt_time(float(c['start']))} --> "
                   f"{_fmt_srt_time(float(c['end']))}\n{str(c['text']).strip()}\n")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# YouTube (yt-dlp opcional)
# ---------------------------------------------------------------------------

_YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com",
             "music.youtube.com", "youtube-nocookie.com",
             "www.youtube-nocookie.com", "youtu.be", "www.youtu.be"}
_YT_ID = re.compile(r"^[A-Za-z0-9_-]{6,20}$")
MAX_YOUTUBE_SECONDS = 30 * 60


def validate_youtube_url(url: str) -> str:
    """Valida e normaliza p/ https://www.youtube.com/watch?v=<id>.

    Recusa playlist pura e qualquer host fora do YouTube. Link de vídeo
    dentro de playlist (watch?v=..&list=..) é aceito e a playlist é
    descartada — importa só aquele vídeo. Levanta ValueError c/ motivo.
    """
    raw = (url or "").strip()
    if not raw:
        raise ValueError("Cole o link do YouTube primeiro.")
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if host not in _YT_HOSTS:
        raise ValueError("Isso não é um link do YouTube.")
    qs = parse_qs(parsed.query)
    video_id = ""
    path = parsed.path.strip("/")
    if host.endswith("youtu.be"):
        video_id = path.split("/")[0] if path else ""
    elif path == "watch":
        video_id = (qs.get("v") or [""])[0]
    elif path.split("/")[0] in ("shorts", "live", "embed", "v") and "/" in path:
        video_id = path.split("/")[1]
    elif path == "playlist" or "list" in qs:
        raise ValueError("Playlist não vale — cole o link de um vídeo só.")
    if not _YT_ID.match(video_id or ""):
        raise ValueError("Não achei o vídeo nesse link do YouTube.")
    return f"https://www.youtube.com/watch?v={video_id}"


def is_youtube_url(url: str) -> bool:
    try:
        validate_youtube_url(url)
        return True
    except ValueError:
        return False


def youtube_import(kind: str, url: str, dest_dir: Path | str,
                   progress_cb: Optional[Callable[[float], None]] = None,
                   timeout: float = 1800.0) -> Path:
    """Baixa do YouTube com yt-dlp: kind='audio' -> mp3, 'video' -> mp4 ≤720p.

    Recusa playlist e vídeo com mais de 30 min (--match-filter).
    progress_cb recebe 0..100. Sem yt-dlp instalado, RuntimeError com
    instrução clara (nada de traceback cru p/ a UI). Devolve o Path
    do arquivo baixado dentro de dest_dir (musicas/ ou brutos/).
    """
    clean_url = validate_youtube_url(url)
    kind_norm = str(kind or "").strip().lower()
    if kind_norm in ("audio", "musica", "música", "mp3"):
        is_audio = True
    elif kind_norm in ("video", "vídeo", "bruto", "mp4"):
        is_audio = False
    else:
        raise ValueError("Tipo de importação inválido: use 'audio' ou 'video'.")
    exe = shutil.which("yt-dlp")
    if exe:
        base_cmd = [exe]
    elif importlib.util.find_spec("yt_dlp") is not None:
        # Android/Chaquopy: yt-dlp vem como módulo pip, sem executável.
        base_cmd = [sys.executable, "-m", "yt_dlp"]
    else:
        raise RuntimeError(
            "yt-dlp não está instalado — instale com 'pip install yt-dlp' "
            "(ou baixe o executável) e tente de novo.")
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    before = {p.name for p in dest.iterdir() if p.is_file()}

    cmd = base_cmd + ["--no-playlist", "--newline", "--no-warnings",
           "--match-filter", f"duration <= {MAX_YOUTUBE_SECONDS}",
           "--max-filesize", "2G",
           "-o", str(dest / "%(title).80s-%(id)s.%(ext)s")]
    if is_audio:
        cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "192K"]
    else:
        cmd += ["-f", "bv*[height<=720]+ba/b[height<=720]",
                "--merge-output-format", "mp4"]
    if os.environ.get("FFMPEG_BIN"):
        cmd += ["--ffmpeg-location", os.environ["FFMPEG_BIN"]]
    cmd.append(clean_url)

    tail: list[str] = []
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            tail.append(line.strip())
            tail = tail[-12:]
            if progress_cb:
                m = re.search(r"\[download\]\s+(\d+(?:\.\d+)?)%", line)
                if m:
                    progress_cb(_clamp(float(m.group(1)), 0.0, 100.0))
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise RuntimeError("Download do YouTube demorou demais e foi cancelado.")
    if proc.returncode != 0:
        joined = " ".join(tail)
        if "match" in joined.lower() or "duration" in joined.lower():
            raise RuntimeError("Vídeo com mais de 30 minutos — importa um trecho menor.")
        raise RuntimeError("yt-dlp falhou: " + (tail[-1] if tail else "erro desconhecido"))

    wanted = {".mp3"} if is_audio else {".mp4", ".mkv", ".webm"}
    new_files = [p for p in dest.iterdir()
                 if p.is_file() and p.name not in before
                 and p.suffix.lower() in wanted]
    if not new_files:
        raise RuntimeError("Download terminou mas não achei o arquivo "
                           "(vídeo maior que 30 min é recusado).")
    if progress_cb:
        progress_cb(100.0)
    return max(new_files, key=lambda p: p.stat().st_mtime)


# ---------------------------------------------------------------------------
# Cache de render em duas camadas (fundo × composição)
# ---------------------------------------------------------------------------

# Fundo = o pesado (segmentos/cortes/efeitos). Composição = o leve
# (legenda/fonte/CTA/capa/vinheta/áudio final). Chave desconhecida cai
# no fundo (conservador: só reaproveita quando tem certeza).
_BG_KEYS = {
    "preset_key", "preset_key_turbo", "fps", "sync_mode", "min_cut_dur",
    "max_cut_dur", "raw_videos", "audio_file", "srt_file", "kick_file",
    "audio_start", "target_duration", "framing_mode", "anime_curve",
    "anime_directions", "anime_overscan", "anime_speed_pct",
    "anime_travel_pct", "anime_frequency", "micro_bounce_ms",
    "transition_mode", "seed", "anti_dirty_cut", "scene_threshold",
    "margin_after_cut", "margin_before_cut", "effects", "beat_times",
}
_COMPOSE_KEYS = {
    "subtitle_font", "subtitle_size_pct", "subtitle_scale_y",
    "subtitle_pos_pct", "subtitle_alignment", "subtitle_lowercase",
    "subtitle_bounce_ms", "subtitle_fade_in_ms", "subtitle_fade_out_ms",
    "subtitle_mode", "subtitle_color", "outline_color", "highlight_color",
    "kinetic_colors", "kinetic_emoji", "max_words_chunk",
    "vignette_strength", "cta_mode", "cover_file", "cta_outro_dur",
    "cta_outro_trigger", "track_title", "artist_name", "cta_text",
}
_IGNORE_KEYS = {"threads", "priority_mode", "project_name"}


def _fingerprint_value(key: str, value: Any) -> Any:
    """Arquivo -> [caminho, tamanho, mtime]; srt -> só os tempos das cues.

    Trocar o TEXTO da legenda sem mexer nos tempos não muda os cortes,
    então não invalida o fundo; trocar os tempos, sim.
    """
    if isinstance(value, (list, tuple)):
        return [_fingerprint_value(key, v) for v in value]
    if isinstance(value, dict):
        return {k: _fingerprint_value(k, v) for k, v in sorted(value.items())}
    if isinstance(value, str) and key in ("raw_videos", "audio_file",
                                          "srt_file", "kick_file", "cover_file"):
        p = Path(value)
        if key == "srt_file" and p.is_file():
            try:
                times = re.findall(r"(\d+:\d+:\d+[,.]\d+)\s*-->",
                                   p.read_text(encoding="utf-8", errors="ignore"))
                return [value, times]
            except OSError:
                pass
        try:
            st = p.stat()
            return [value, st.st_size, st.st_mtime_ns]
        except OSError:
            return [value, None, None]
    return value


def _layer_hashes(params: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    bg: dict[str, str] = {}
    comp: dict[str, str] = {}
    for key, value in sorted((params or {}).items()):
        if key in _IGNORE_KEYS:
            continue
        raw = json.dumps(_fingerprint_value(key, value), sort_keys=True,
                         ensure_ascii=False, default=str).encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()[:16]
        (comp if key in _COMPOSE_KEYS else bg)[key] = digest
    return bg, comp


def _combined(per_key: dict[str, str]) -> str:
    raw = json.dumps(per_key, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def render_plan(params: dict[str, Any], state_file: Path | str,
                update_state: bool = False) -> dict[str, Any]:
    """Compara params com o último render salvo em state_file (JSON).

    Devolve {bg_hash, compose_hash, reaproveita_fundo,
    reaproveita_final, mudou_fundo, mudou_composicao, motivo}.
    Não grava estado por padrão (render pode falhar no meio) — depois
    do render dar certo, chame save_render_state() ou passe
    update_state=True.
    """
    bg, comp = _layer_hashes(params)
    bg_hash, comp_hash = _combined(bg), _combined(comp)
    prev: dict[str, Any] = {}
    state_path = Path(state_file)
    if state_path.is_file():
        try:
            prev = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            prev = {}
    prev_bg = prev.get("bg_keys") or {}
    prev_comp = prev.get("compose_keys") or {}
    mudou_fundo = sorted(k for k in set(bg) | set(prev_bg)
                         if bg.get(k) != prev_bg.get(k))
    mudou_comp = sorted(k for k in set(comp) | set(prev_comp)
                        if comp.get(k) != prev_comp.get(k))
    reaproveita_fundo = bool(prev) and not mudou_fundo
    reaproveita_final = reaproveita_fundo and not mudou_comp
    if not prev:
        motivo = "sem render anterior salvo — render completo"
    elif reaproveita_final:
        motivo = "nada mudou — vídeo final vem do cache, nada renderiza"
    elif reaproveita_fundo:
        motivo = ("só a composição mudou (" + ", ".join(mudou_comp) +
                  ") — fundo reaproveitado, só legenda/CTA/áudio de novo")
    else:
        motivo = ("o fundo mudou (" + ", ".join(mudou_fundo) +
                  ") — segmentos e efeitos renderizam de novo")
    plan = {
        "bg_hash": bg_hash,
        "compose_hash": comp_hash,
        "reaproveita_fundo": reaproveita_fundo,
        "reaproveita_final": reaproveita_final,
        "mudou_fundo": mudou_fundo,
        "mudou_composicao": mudou_comp,
        "motivo": motivo,
    }
    if update_state:
        save_render_state(params, state_file)
    return plan


def save_render_state(params: dict[str, Any], state_file: Path | str) -> Path:
    """Grava o estado do render que deu certo (p/ o próximo render_plan)."""
    bg, comp = _layer_hashes(params)
    path = Path(state_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "bg_hash": _combined(bg), "compose_hash": _combined(comp),
        "bg_keys": bg, "compose_keys": comp,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Segurança de upload (whitelist + teto por pasta)
# ---------------------------------------------------------------------------

_MB = 1024 * 1024
UPLOAD_RULES: dict[str, dict[str, Any]] = {
    "musicas": {"extensions": {".mp3", ".m4a", ".wav", ".aac", ".flac",
                               ".ogg", ".srt", ".lrc", ".txt"},
                "max_bytes": 200 * _MB},
    "brutos": {"extensions": {".mp4", ".mov", ".mkv", ".webm", ".avi",
                              ".m4v", ".png", ".jpg", ".jpeg", ".webp"},
               "max_bytes": 2 * 1024 * _MB},
    "assets": {"extensions": {".png", ".jpg", ".jpeg", ".webp",
                              ".ttf", ".otf", ".srt"},
               "max_bytes": 50 * _MB},
}


def upload_limits() -> dict[str, dict[str, Any]]:
    """Regras serializáveis p/ a UI mostrar antes do upload."""
    return {folder: {"extensions": sorted(r["extensions"]),
                     "max_bytes": r["max_bytes"]}
            for folder, r in UPLOAD_RULES.items()}


def safe_upload_filename(name: str) -> str:
    """Nome seguro: sem pasta/traversal, sem caractere estranho, sem oculto."""
    base = Path(str(name or "")).name
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base).strip().strip(".")
    return cleaned or "arquivo"


def validate_upload(folder: str, filename: str,
                    size: Optional[int] = None) -> str:
    """Valida pasta/extensão/teto e devolve o nome seguro p/ gravar.

    Levanta ValueError com motivo legível (p/ devolver 400 na UI).
    """
    rules = UPLOAD_RULES.get(str(folder or ""))
    if rules is None:
        raise ValueError(f"Pasta de upload inválida: {folder!r}")
    safe = safe_upload_filename(filename)
    ext = Path(safe).suffix.lower()
    if ext not in rules["extensions"]:
        raise ValueError(
            f"Extensão {ext or '(nenhuma)'} não aceita em {folder} — "
            f"vale: {', '.join(sorted(rules['extensions']))}")
    if size is not None:
        if size <= 0:
            raise ValueError("Arquivo vazio.")
        if size > rules["max_bytes"]:
            raise ValueError(
                f"Arquivo maior que o teto de {folder} "
                f"({rules['max_bytes'] // _MB} MB).")
    return safe


def resolve_within(base_dir: Path | str, filename: str) -> Path:
    """Caminho final garantido dentro de base_dir (anti path traversal)."""
    base = Path(base_dir).resolve()
    dest = (base / safe_upload_filename(filename)).resolve()
    if dest.parent != base:
        raise ValueError("Nome de arquivo tenta sair da pasta de destino.")
    return dest
