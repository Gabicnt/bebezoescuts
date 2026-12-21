"""Geracao de legendas .ass com estetica minimalista (bounce, fade, escala vertical) e bloco opcional de CTA."""

from __future__ import annotations

import random
import re
import struct
import textwrap
import unicodedata
from pathlib import Path
from typing import Any, Optional


def read_font_family_name(font_path: Path) -> str:
    """Le o nome da familia tipografica diretamente da tabela 'name' de um arquivo TTF/OTF."""
    try:
        data = font_path.read_bytes()
        if len(data) < 12:
            return font_path.stem
        num_tables = struct.unpack(">H", data[4:6])[0]
        name_offset = 0
        for i in range(num_tables):
            off = 12 + i * 16
            if off + 16 > len(data):
                break
            tag = data[off : off + 4]
            if tag == b"name":
                name_offset = struct.unpack(">I", data[off + 8 : off + 12])[0]
                break
        if not name_offset or name_offset + 6 > len(data):
            return font_path.stem

        count, str_offset = struct.unpack(">HH", data[name_offset + 2 : name_offset + 6])
        storage_base = name_offset + str_offset
        candidates: dict[int, str] = {}

        for i in range(count):
            rec_off = name_offset + 6 + i * 12
            if rec_off + 12 > len(data):
                break
            platform_id, encoding_id, _, name_id, length, offset = struct.unpack(
                ">HHHHHH", data[rec_off : rec_off + 12]
            )
            if name_id not in (1, 16):
                continue
            s_start = storage_base + offset
            s_end = s_start + length
            if s_end > len(data):
                continue
            raw_bytes = data[s_start:s_end]
            if platform_id in (0, 3):
                decoded = raw_bytes.decode("utf-16-be", errors="ignore").strip("\x00").strip()
            else:
                decoded = raw_bytes.decode("latin-1", errors="ignore").strip("\x00").strip()
            if decoded and name_id not in candidates:
                candidates[name_id] = decoded

        return candidates.get(16) or candidates.get(1) or font_path.stem
    except OSError:
        return font_path.stem


def _fmt_ass_time(sec: float) -> str:
    sec = max(0.0, sec)
    cs_total = int(round(sec * 100))
    cs = cs_total % 100
    s_total = cs_total // 100
    s = s_total % 60
    m_total = s_total // 60
    m = m_total % 60
    h = m_total // 60
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape_ass_text(text: str) -> str:
    return (
        text.replace("\\", r"\\")
        .replace("{", r"\{")
        .replace("}", r"\}")
    )


def _wrap_short_phrase(text: str, max_chars: int) -> str:
    wrapped = textwrap.wrap(text.strip(), width=max(14, max_chars), break_long_words=False)
    if not wrapped:
        return text.strip()
    if len(wrapped) > 2:
        # Mantem no maximo 2 linhas curtas e equilibradas
        mid = len(text) // 2
        best_split = text.rfind(" ", 0, mid + 6)
        if best_split <= 0:
            best_split = text.find(" ", mid)
        if best_split > 0:
            return f"{_escape_ass_text(text[:best_split].strip())}\\N{_escape_ass_text(text[best_split + 1:].strip())}"
    return r"\N".join(_escape_ass_text(line) for line in wrapped[:2])


def _ass_colour(hexcolor: str, alpha: str = "00") -> str:
    """#RRGGBB -> &HAABBGGRR (cor de Style ASS). Inválido cai p/ branco."""
    h = str(hexcolor or "").strip().lstrip("#")
    if len(h) != 6 or any(c not in "0123456789abcdefABCDEF" for c in h):
        return "&H00FFFFFF"
    return f"&H{alpha}{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def _ass_colour_tag(hexcolor: str) -> str:
    """#RRGGBB -> &HBBGGRR& (tag \\c inline)."""
    return "&H" + _ass_colour(hexcolor)[4:] + "&"


def _semantic_tokens(text: str) -> list[tuple[str, bool]]:
    """Palavras com destaque editorial marcado como **palavra**.

    O destaque é semântico (verbo/mudança/consequência do roteiro),
    não karaokê: palavra comum nunca acende só por estar sendo falada.
    """
    tokens: list[tuple[str, bool]] = []
    highlighted = False
    for raw in text.replace("\n", " ").split():
        starts = raw.startswith("**")
        ends = raw.endswith("**") and len(raw) > 4
        word = raw.strip("*")
        if starts:
            highlighted = True
        if word:
            tokens.append((word, highlighted))
        if ends:
            highlighted = False
    return tokens


def _word_times(cue: dict[str, Any], count: int) -> tuple[list[float], list[float]]:
    """Tempos por palavra: reais (cue['words']) ou proporcionais ao tamanho."""
    timed = cue.get("words") or []
    if len(timed) == count:
        return ([float(w["start"]) for w in timed],
                [float(w["end"]) for w in timed])
    words = cue["text"].replace("\n", " ").split()
    weights = [len(w.strip("*")) + 2 +
               (5 if w.rstrip("*")[-1:] in ".?!" else
                2 if w.rstrip("*")[-1:] in ",:;" else 0) for w in words]
    total = sum(weights) or 1
    starts, ends, acc = [], [], 0.0
    span = float(cue["end"]) - float(cue["start"])
    for weight in weights:
        starts.append(float(cue["start"]) + span * acc / total)
        acc += weight
        ends.append(float(cue["start"]) + span * acc / total)
    return starts, ends


def _semantic_dialogues(
    cue: dict[str, Any], *, pos_tag: str, lowercase: bool,
    primary_tag: str, highlight_tag: str, max_words_chunk: int,
    pulse: bool,
) -> list[str]:
    """Chunks progressivos: palavra entra uma a uma, ** ganha cor.

    ``pulse`` (semantic) também escala a palavra destacada;
    progressive destaca só na cor.
    """
    raw = cue["text"].lower() if lowercase else cue["text"]
    tokens = _semantic_tokens(raw)
    if not tokens or cue["end"] <= cue["start"]:
        return []
    starts, ends = _word_times(cue, len(tokens))
    max_words = max(2, min(6, int(max_words_chunk or 4)))

    chunks: list[list[int]] = []
    current: list[int] = []
    for i, (word, _) in enumerate(tokens):
        current.append(i)
        if len(current) >= max_words or word[-1:] in ".?!:;":
            chunks.append(current)
            current = []
    if current:
        chunks.append(current)

    out: list[str] = []
    for chunk in chunks:
        break_before = (len(chunk) + 1) // 2
        for pos, idx in enumerate(chunk):
            pieces: list[str] = []
            for j, visible_idx in enumerate(chunk[:pos + 1]):
                word, marked = tokens[visible_idx]
                if j == break_before:
                    pieces.append(r"\N")
                elif j:
                    pieces.append(" ")
                if marked:
                    scale = (r"\fscx100\fscy100\t(0,140,\fscx108\fscy108)"
                             if pulse else "")
                    pieces.append(
                        rf"{{\c{highlight_tag}{scale}}}{_escape_ass_text(word)}"
                        rf"{{\c{primary_tag}\fscx100\fscy100}}")
                else:
                    pieces.append(_escape_ass_text(word))
            start = starts[idx]
            end = (starts[chunk[pos + 1]] if pos + 1 < len(chunk)
                   else ends[chunk[-1]])
            if end <= start:
                end = start + 0.08
            out.append(
                f"Dialogue: 2,{_fmt_ass_time(start)},{_fmt_ass_time(end)},"
                f"Lyric,,0,0,0,,{pos_tag}{''.join(pieces)}")
    return out


# Lyric kinetic (preset "I won't"): cada palavra entra pulando num ponto
# da tela, construindo a linha. Slots em fração da tela (x/1080, y/1920
# do original) p/ escalar p/ qualquer width/height. Seed fixa:
# mesmo render, mesmo resultado.
_KINETIC_SLOTS = [
    (300, 780), (760, 840), (540, 960), (280, 1080), (780, 1140),
    (540, 760), (300, 960), (780, 980), (540, 1160), (430, 860),
]
_KINETIC_COLOURS = ["&HFFFFFF&", "&HFFE500&", "&H4DD9FF&",
                    "&HD97AFF&", "&H6EFF9D&"]
# Emoji só quando a palavra combina (nada de emoji aleatório).
_KINETIC_EMOJI = {
    "noite": "🌙", "lua": "🌙", "estrela": "⭐", "estrelas": "⭐",
    "ceu": "☁️", "sonho": "💭", "sonhos": "💭", "amor": "❤️",
    "coracao": "❤️", "fogo": "🔥", "estrada": "🛣️", "rua": "🛣️",
    "correndo": "🏃", "corre": "🏃", "velocidade": "💨", "carro": "🚗",
    "chuva": "🌧️", "sol": "☀️", "mar": "🌊", "dinheiro": "💸",
    "musica": "🎵", "danca": "💃", "festa": "🎉", "casa": "🏠",
    "cidade": "🌆", "morte": "💀", "vida": "🌱", "olhos": "👀",
    "beijo": "💋", "lagrima": "💧", "lagrimas": "💧", "sangue": "🩸",
    "night": "🌙", "moon": "🌙", "star": "⭐", "love": "❤️",
    "heart": "❤️", "fire": "🔥", "road": "🛣️", "run": "🏃",
    "running": "🏃", "rain": "🌧️", "sun": "☀️", "dream": "💭",
}


def _emoji_for(word: str) -> str:
    key = unicodedata.normalize("NFKD", word.lower())
    key = "".join(c for c in key if not unicodedata.combining(c))
    return _KINETIC_EMOJI.get(re.sub(r"[^a-z]", "", key), "")


def _kinetic_dialogues(
    cues: list[dict[str, Any]], *, width: int, height: int,
    base_font_px: int, lowercase: bool, primary_tag: str,
    kinetic_colors: bool, kinetic_emoji: bool, outro_start: float,
) -> list[str]:
    rng = random.Random(42)
    sx, sy = width / 1080.0, height / 1920.0
    out: list[str] = []
    for line_i, cue in enumerate(cues):
        raw = cue["text"].lower() if lowercase else cue["text"]
        words = [w.strip("*") for w in raw.split() if w.strip("*")]
        if not words or cue["end"] <= cue["start"] or cue["start"] >= outro_start - 0.05:
            continue
        starts, _ = _word_times({**cue, "text": " ".join(words)}, len(words))
        slots = _KINETIC_SLOTS[:]
        rng.shuffle(slots)
        w_end = min(float(cue["end"]) + 0.12, outro_start)
        for i, word in enumerate(words):
            w_start = starts[i]
            if w_start >= w_end:
                continue
            x = int(round(slots[i % len(slots)][0] * sx))
            y = int(round(slots[i % len(slots)][1] * sy))
            half = int(round((90 + len(word) * 34) * sx))
            x = min(max(x, half), max(half, width - half))
            rel = 1.36 if len(word) <= 3 else 1.14 if len(word) <= 5 else 0.89
            size = max(10, int(base_font_px * rel * rng.uniform(0.9, 1.15)))
            angle = rng.choice([-7, -4, -2, 0, 2, 4, 7])
            colour = (_KINETIC_COLOURS[(line_i + i) % len(_KINETIC_COLOURS)]
                      if kinetic_colors and i % 3 == 2 else primary_tag)
            dx = int(round(rng.choice([-36, -18, 0, 18, 36]) * sx))
            dy = int(round(rng.choice([-24, 0, 24]) * sy))
            text = _escape_ass_text(word)
            if kinetic_emoji and _emoji_for(word):
                text += " " + _emoji_for(word)
            effect = (
                rf"{{\an5\pos({x},{y})\fs{size}\frz{angle}\c{colour}"
                rf"\fscx0\fscy0\t(0,110,\fscx118\fscy118)"
                rf"\t(110,190,\fscx100\fscy100)"
                rf"\move({x},{y},{x + dx},{y + dy},190,"
                rf"{max(300, int((w_end - w_start) * 1000))})\fad(0,140)}}")
            out.append(
                f"Dialogue: 2,{_fmt_ass_time(w_start)},{_fmt_ass_time(w_end)},"
                f"Lyric,,0,0,0,,{effect}{text}")
    return out


# Motion de legenda inspirado nas categorias do BadFX (Words/Lines/
# Letters + easings Sine/Cubic/Expo/Elastic). Implementação própria:
# BadFX é plugin proprietário gratuito (conta + packs pagos), não é
# open source — nenhum asset/código dele é usado aqui. Só o princípio
# de composição: unidade de animação (palavra/linha/letra), stagger
# sincronizado com a fala e curva de easing por entrada.
MOTION_MODES = ("motion-words", "motion-lines", "motion-letters",
                "motion-elastic")


def _motion_dialogues(
    cue: dict[str, Any], *, mode: str, ass_align: int,
    pos_x: int, pos_y: int, height: int, lowercase: bool,
    primary_tag: str, highlight_tag: str, fade_out_ms: int,
    max_chars: int,
) -> list[str]:
    raw = cue["text"].lower() if lowercase else cue["text"]
    tokens = _semantic_tokens(raw)
    if not tokens or cue["end"] <= cue["start"]:
        return []
    starts, ends = _word_times(cue, len(tokens))
    base = rf"{{\an{ass_align}\pos({pos_x},{pos_y})}}"
    out: list[str] = []

    def dialogue(start: float, end: float, body: str) -> None:
        if end <= start:
            end = start + 0.08
        out.append(
            f"Dialogue: 2,{_fmt_ass_time(start)},{_fmt_ass_time(end)},"
            f"Lyric,,0,0,0,,{body}")

    if mode == "motion-lines":
        # Linha inteira sobe desfocada e assenta (ease-out expo via
        # aceleração <1 no \t), saída curta.
        dy = max(18, int(round(height * 0.035)))
        wrapped = _wrap_short_phrase(
            " ".join(w for w, _ in tokens), max_chars=max_chars)
        fx = (rf"{{\an{ass_align}"
              rf"\move({pos_x},{pos_y + dy},{pos_x},{pos_y},0,340)"
              rf"\fad(120,{fade_out_ms})\blur7\t(0,340,0.35,\blur0)"
              rf"\fscx94\fscy94\t(0,340,0.35,\fscx100\fscy100)}}")
        dialogue(float(cue["start"]), float(cue["end"]), fx + wrapped)
        return out

    # Palavras/letras: prefixo centralizado crescendo (reserva
    # invisível deixaria o começo torto na tela).
    units: list[tuple[str, bool, float, float]] = []
    if mode == "motion-letters":
        for (word, marked), ws, we in zip(tokens, starts, ends):
            letters = list(word)
            step = (we - ws) / max(1, len(letters))
            for li, ch in enumerate(letters):
                units.append((ch, marked, ws + li * step,
                              ws + (li + 1) * step))
            units.append((" ", marked, we, we))
        if units:
            units.pop()
    else:
        for (word, marked), ws, we in zip(tokens, starts, ends):
            units.append((word, marked, ws, we))

    # Quebra de linha estável no meio (mesma regra dos chunks).
    break_at = None
    if mode != "motion-letters" and len(units) > 4:
        break_at = (len(units) + 1) // 2

    for pos, (_, _, u_start, _) in enumerate(units):
        if units[pos][0] == " ":
            continue
        pieces: list[str] = []
        for j, (text, marked, _, _) in enumerate(units[:pos + 1]):
            if break_at is not None and j == break_at:
                pieces.append(r"\N")
            elif j and mode != "motion-letters":
                pieces.append(" ")
            colour = highlight_tag if marked else primary_tag
            if j < pos:
                pieces.append(rf"{{\c{colour}\alpha&H00&}}"
                              f"{_escape_ass_text(text)}")
            elif j == pos:
                if mode == "motion-elastic":
                    anim = (r"\fscx0\fscy0\t(0,150,0.4,\fscx128\fscy128)"
                            r"\t(150,240,1.6,\fscx92\fscy92)"
                            r"\t(240,340,0.5,\fscx100\fscy100)")
                elif mode == "motion-letters":
                    anim = (r"\fscx40\fscy40"
                            r"\t(0,200,0.35,\fscx112\fscy112)"
                            r"\t(200,300,0.6,\fscx100\fscy100)")
                else:  # motion-words: expo, sem bounce
                    anim = (r"\fscx62\fscy62"
                            r"\t(0,300,0.3,\fscx100\fscy100)")
                pieces.append(
                    rf"{{\c{colour}\alpha&H00&{anim}}}"
                    f"{_escape_ass_text(text)}"
                    r"{\fscx100\fscy100}")
        nxt = [u[2] for u in units[pos + 1:] if u[0] != " "]
        end = nxt[0] if nxt else float(cue["end"])
        dialogue(u_start, end, base + "".join(pieces))
    return out


def generate_ass_file(
    out_path: Path,
    cues: list[dict[str, Any]],
    width: int,
    height: int,
    total_duration: float,
    font_name: str = "Comic Sans MS",
    lowercase: bool = True,
    font_size_pct: float = 5.8,
    scale_y: float = 1.10,
    vertical_pos_pct: float = 14.0,
    alignment: int = 5,
    bounce_ms: int = 115,
    fade_in_ms: int = 90,
    fade_out_ms: int = 150,
    cta_mode: str = "off",
    track_title: str = "",
    artist_name: str = "",
    cta_text: str = "Ouça no Spotify",
    cta_outro_dur: float = 2.8,
    outro_start: Optional[float] = None,
    has_cover: bool = False,
    subtitle_mode: str = "normal",
    highlight_color: str = "#FFD200",
    kinetic_colors: bool = False,
    kinetic_emoji: bool = True,
    max_words_chunk: int = 4,
    subtitle_color: str = "#FFFFFF",
    outline_color: Optional[str] = None,
) -> Path:
    """Escreve um arquivo .ass estilizado (legendas com mapa 3x3 + identidade/CTA opcional).

    subtitle_mode: "normal" (idêntico ao comportamento original),
    "semantic"/"progressive" (chunks progressivos, destaque **palavra**
    em highlight_color), "kinetic" (palavra por palavra em slots
    escalados p/ width/height; cores/emoji opcionais) ou motion-*
    (palavras/linhas/letras/elástico, stagger + easing, layout fixo).
    outline_color=None mantém o contorno translúcido original.
    """
    if subtitle_mode not in ("normal", "semantic", "progressive",
                             "kinetic") + MOTION_MODES:
        subtitle_mode = "normal"
    lyric_colour = _ass_colour(subtitle_color)
    outline_colour = _ass_colour(outline_color) if outline_color else "&H78000000"
    base_font_px = max(14, int(round(width * (font_size_pct / 100.0))))
    margin_lr = max(16, int(round(width * 0.08)))
    ass_align = alignment if 1 <= alignment <= 9 else 5

    eff_pos_pct = vertical_pos_pct
    if cta_mode == "overlay" and ass_align in (7, 8, 9) and eff_pos_pct < 20.0:
        eff_pos_pct = 20.0

    margin_v = 0 if ass_align in (4, 5, 6) else max(10, int(round(height * (eff_pos_pct / 100.0))))
    outline_px = round(max(1.0, width * 0.0028), 2)
    shadow_px = round(max(1.5, width * 0.0048), 2)
    scale_y_pct = max(70, min(400, int(round(scale_y * 100))))

    title_px = max(15, int(round(width * 0.052)))
    artist_px = max(12, int(round(width * 0.038)))
    cta_px = max(12, int(round(width * 0.036)))

    ov_title_px = max(13, int(round(width * 0.040)))
    ov_artist_px = max(11, int(round(width * 0.031)))
    ov_cta_px = max(10, int(round(width * 0.028)))

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
ScaledBorderAndShadow: yes
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Lyric,{font_name},{base_font_px},{lyric_colour},{lyric_colour},{outline_colour},&H90000000,0,0,0,0,100,{scale_y_pct},0,0,1,{outline_px},{shadow_px},{ass_align},{margin_lr},{margin_lr},{margin_v},1
Style: OutroTitle,Arial,{title_px},&H00FFFFFF,&H00FFFFFF,&H80000000,&H90000000,-1,0,0,0,100,100,0,0,1,{outline_px},{shadow_px},5,24,24,10,1
Style: OutroArtist,Arial,{artist_px},&H00D4D4D4,&H00FFFFFF,&H80000000,&H90000000,0,0,0,0,100,100,0,0,1,{outline_px},{shadow_px},5,24,24,10,1
Style: OutroCTA,Arial,{cta_px},&H000A0A0A,&H000A0A0A,&H0060D71D,&H0060D71D,-1,0,0,0,100,100,0,0,1,0,0,5,24,24,10,1
Style: OvTitle,Arial,{ov_title_px},&H00FFFFFF,&H00FFFFFF,&H90000000,&H90000000,-1,0,0,0,100,100,0,0,1,{outline_px},{shadow_px},4,10,10,10,1
Style: OvArtist,Arial,{ov_artist_px},&H00E0E0E0,&H00FFFFFF,&H90000000,&H90000000,0,0,0,0,100,100,0,0,1,{outline_px},{shadow_px},4,10,10,10,1
Style: OvCTA,Arial,{ov_cta_px},&H000A0A0A,&H000A0A0A,&H0060D71D,&H0060D71D,-1,0,0,0,100,100,0,0,1,0,0,5,10,10,10,1
Style: DrawShape,Arial,10,&H0060D71D,&H0060D71D,&H0060D71D,&H0060D71D,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    lines: list[str] = [header.rstrip("\n")]
    max_chars = 24 if width < 600 else 28

    t1 = max(25, int(round(bounce_ms * 0.55)))
    t2 = max(t1 + 25, bounce_ms)
    sy_low = max(60, int(round(scale_y_pct * 0.86)))
    sy_high = min(450, int(round(scale_y_pct * 1.07)))

    # Coordenadas exatas de ancora ASS para garantir alinhamento pixel-a-pixel (ex.: 5 = centro absoluto)
    if ass_align in (1, 4, 7):
        pos_x = margin_lr
    elif ass_align in (3, 6, 9):
        pos_x = width - margin_lr
    else:
        pos_x = width // 2

    if ass_align in (7, 8, 9):
        pos_y = margin_v
    elif ass_align in (4, 5, 6):
        pos_y = height // 2
    else:
        pos_y = height - margin_v

    if cta_mode == "outro":
        eff_outro_start = outro_start if outro_start is not None else max(0.0, total_duration - cta_outro_dur)
    else:
        eff_outro_start = total_duration + 10.0

    if subtitle_mode == "kinetic":
        lines.extend(_kinetic_dialogues(
            cues, width=width, height=height, base_font_px=base_font_px,
            lowercase=lowercase,
            primary_tag=_ass_colour_tag(subtitle_color),
            kinetic_colors=kinetic_colors, kinetic_emoji=kinetic_emoji,
            outro_start=eff_outro_start))
        cues = []

    for cue in cues:
        c_start = cue["start"]
        c_end = cue["end"]
        if cta_mode == "outro":
            # Esconde legenda suavemente caso a outro comece antes do fim de alguma frase
            if c_start >= eff_outro_start - 0.05:
                continue
            c_end = min(c_end, eff_outro_start)
        if c_end - c_start < 0.08:
            continue

        if subtitle_mode in MOTION_MODES:
            lines.extend(_motion_dialogues(
                {**cue, "end": c_end}, mode=subtitle_mode,
                ass_align=ass_align, pos_x=pos_x, pos_y=pos_y,
                height=height, lowercase=lowercase,
                primary_tag=_ass_colour_tag(subtitle_color),
                highlight_tag=_ass_colour_tag(highlight_color),
                fade_out_ms=fade_out_ms, max_chars=max_chars))
            continue

        if subtitle_mode in ("semantic", "progressive"):
            lines.extend(_semantic_dialogues(
                {**cue, "end": c_end},
                pos_tag=f"{{\\an{ass_align}\\pos({pos_x},{pos_y})"
                        f"\\fad({fade_in_ms},{fade_out_ms})}}",
                lowercase=lowercase,
                primary_tag=_ass_colour_tag(subtitle_color),
                highlight_tag=_ass_colour_tag(highlight_color),
                max_words_chunk=max_words_chunk,
                pulse=subtitle_mode == "semantic"))
            continue

        raw_txt = cue["text"].lower() if lowercase else cue["text"]
        wrapped = _wrap_short_phrase(raw_txt, max_chars=max_chars)

        if bounce_ms > 0:
            fx = (
                f"{{\\an{ass_align}\\pos({pos_x},{pos_y})"
                f"\\fad({fade_in_ms},{fade_out_ms})"
                f"\\fscx86\\fscy{sy_low}"
                f"\\t(0,{t1},0.6,\\fscx107\\fscy{sy_high})"
                f"\\t({t1},{t2},0.7,\\fscx100\\fscy{scale_y_pct})}}"
            )
        else:
            fx = f"{{\\an{ass_align}\\pos({pos_x},{pos_y})\\fad({fade_in_ms},{fade_out_ms})}}"

        lines.append(
            f"Dialogue: 2,{_fmt_ass_time(c_start)},{_fmt_ass_time(c_end)},Lyric,,0,0,0,,{fx}{wrapped}"
        )

    # Bloco de Identidade e CTA (Modo Outro - Projeto 1)
    if cta_mode == "outro" and (track_title or artist_name or cta_text):
        s_str = _fmt_ass_time(eff_outro_start)
        e_str = _fmt_ass_time(total_duration)
        cx = width // 2
        base_y = int(round(height * (0.60 if has_cover else 0.44)))

        if track_title:
            lines.append(
                f"Dialogue: 4,{s_str},{e_str},OutroTitle,,0,0,0,,"
                f"{{\\pos({cx},{base_y})\\fad(260,120)}}{_escape_ass_text(track_title)}"
            )
        if artist_name:
            ay = base_y + int(round(title_px * 1.15))
            lines.append(
                f"Dialogue: 4,{s_str},{e_str},OutroArtist,,0,0,0,,"
                f"{{\\pos({cx},{ay})\\fad(260,120)}}{_escape_ass_text(artist_name)}"
            )
        if cta_text:
            pill_w = min(int(width * 0.78), max(int(width * 0.44), int(len(cta_text) * cta_px * 0.62 + cta_px * 1.8)))
            pill_h = int(round(cta_px * 1.95))
            py = base_y + int(round(title_px * 2.65))
            px0 = cx - pill_w // 2
            py0 = py - pill_h // 2
            r = min(pill_h // 2, 18)
            x1, y1 = px0 + pill_w, py0 + pill_h
            # Desenha pilula verde Spotify arredondada via ASS drawing
            pill_vec = (
                f"m {px0 + r} {py0} "
                f"l {x1 - r} {py0} b {x1} {py0} {x1} {py0} {x1} {py0 + r} "
                f"l {x1} {y1 - r} b {x1} {y1} {x1} {y1} {x1 - r} {y1} "
                f"l {px0 + r} {y1} b {px0} {y1} {px0} {y1} {px0} {y1 - r} "
                f"l {px0} {py0 + r} b {px0} {py0} {px0} {py0} {px0 + r} {py0}"
            )
            lines.append(
                f"Dialogue: 3,{s_str},{e_str},DrawShape,,0,0,0,,"
                f"{{\\pos(0,0)\\fad(300,120)\\p1}}{pill_vec}{{\\p0}}"
            )
            lines.append(
                f"Dialogue: 5,{s_str},{e_str},OutroCTA,,0,0,0,,"
                f"{{\\pos({cx},{py})\\fad(300,120)}}{_escape_ass_text(cta_text)}"
            )

    # Bloco de Identidade e CTA (Modo Overlay discreto no topo)
    elif cta_mode == "overlay" and (track_title or artist_name or cta_text):
        s_str = _fmt_ass_time(0.0)
        e_str = _fmt_ass_time(total_duration)
        pad = max(12, int(round(width * 0.045)))
        cover_sz = int(round(width * 0.13)) if has_cover else 0
        text_x = pad + (cover_sz + max(8, pad // 2) if has_cover else 0)
        card_h = max(cover_sz + 8, int(round(ov_title_px * 3.1)))
        card_y0 = pad
        card_w = width - pad * 2
        r = 12
        x0, y0, x1, y1 = pad - 6, card_y0 - 4, pad + card_w + 6, card_y0 + card_h + 4
        bg_vec = (
            f"m {x0 + r} {y0} l {x1 - r} {y0} b {x1} {y0} {x1} {y0} {x1} {y0 + r} "
            f"l {x1} {y1 - r} b {x1} {y1} {x1} {y1} {x1 - r} {y1} "
            f"l {x0 + r} {y1} b {x0} {y1} {x0} {y1} {x0} {y1 - r} "
            f"l {x0} {y0 + r} b {x0} {y0} {x0} {y0} {x0 + r} {y0}"
        )
        lines.append(
            f"Dialogue: 3,{s_str},{e_str},DrawShape,,0,0,0,,"
            f"{{\\pos(0,0)\\1c&H00000000&\\3c&H00000000&\\1a&H6E&\\fad(200,200)\\p1}}{bg_vec}{{\\p0}}"
        )
        if track_title:
            lines.append(
                f"Dialogue: 4,{s_str},{e_str},OvTitle,,0,0,0,,"
                f"{{\\pos({text_x},{card_y0 + int(card_h * 0.30)})\\fad(200,200)}}{_escape_ass_text(track_title)}"
            )
        if artist_name:
            lines.append(
                f"Dialogue: 4,{s_str},{e_str},OvArtist,,0,0,0,,"
                f"{{\\pos({text_x},{card_y0 + int(card_h * 0.68)})\\fad(200,200)}}{_escape_ass_text(artist_name)}"
            )
        if cta_text:
            pill_w = min(int(width * 0.42), max(int(width * 0.24), int(len(cta_text) * ov_cta_px * 0.60 + ov_cta_px * 1.4)))
            pill_h = int(round(ov_cta_px * 1.9))
            cx = width - pad - pill_w // 2
            cy = card_y0 + card_h // 2
            px0, py0, px1, py1 = cx - pill_w // 2, cy - pill_h // 2, cx + pill_w // 2, cy + pill_h // 2
            pr = min(pill_h // 2, 12)
            p_vec = (
                f"m {px0 + pr} {py0} l {px1 - pr} {py0} b {px1} {py0} {px1} {py0} {px1} {py0 + pr} "
                f"l {px1} {py1 - pr} b {px1} {py1} {px1} {py1} {px1 - pr} {py1} "
                f"l {px0 + pr} {py1} b {px0} {py1} {px0} {py1} {px0} {py1 - pr} "
                f"l {px0} {py0 + pr} b {px0} {py0} {px0} {py0} {px0 + pr} {py0}"
            )
            lines.append(
                f"Dialogue: 4,{s_str},{e_str},DrawShape,,0,0,0,,"
                f"{{\\pos(0,0)\\fad(200,200)\\p1}}{p_vec}{{\\p0}}"
            )
            lines.append(
                f"Dialogue: 5,{s_str},{e_str},OvCTA,,0,0,0,,"
                f"{{\\pos({cx},{cy})\\fad(200,200)}}{_escape_ass_text(cta_text)}"
            )

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path
