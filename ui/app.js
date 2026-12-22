const $ = (id) => document.getElementById(id);

let currentJobId = null;
let evtSource = null;
let presetsMeta = {};
let userPresets = {};
let selectedAlignment = 5;
let animeRafId = null;
let animePreviewDirIdx = 0;

// Estado do Editor de Cortes (estilo TikTok Studio)
let exState = {
  video: "",
  duration: 0,
  fps: 24,
  totalFrames: 1,
  ranges: [],
  dragging: false,
  movedDuringDrag: false,
  dragStartX: 0,
  dragStartFrame: 0,
  dragCurFrame: 0,
  markInFrame: null,
};

const ANIME_PREVIEW_DIRS = [
  { label: "Esq → Dir", ax: -1, ay: 0, bx: 1, by: 0 },
  { label: "Dir → Esq", ax: 1, ay: 0, bx: -1, by: 0 },
  { label: "Cima → Baixo", ax: 0, ay: -1, bx: 0, by: 1 },
  { label: "Diag ↘", ax: -0.85, ay: -0.85, bx: 0.85, by: 0.85 },
];

const ALIGN_POS_MAP = {
  7: { xPct: 8, yMode: "top", tx: 0, ty: 0, text: "left" },
  8: { xPct: 50, yMode: "top", tx: -50, ty: 0, text: "center" },
  9: { xPct: 92, yMode: "top", tx: -100, ty: 0, text: "right" },
  4: { xPct: 8, yMode: "mid", tx: 0, ty: -50, text: "left" },
  5: { xPct: 50, yMode: "mid", tx: -50, ty: -50, text: "center" },
  6: { xPct: 92, yMode: "mid", tx: -100, ty: -50, text: "right" },
  1: { xPct: 8, yMode: "bot", tx: 0, ty: -100, text: "left" },
  2: { xPct: 50, yMode: "bot", tx: -50, ty: -100, text: "center" },
  3: { xPct: 92, yMode: "bot", tx: -100, ty: -100, text: "right" },
};

function updateGreenPreview() {
  const box = $("subGreenPreview");
  const sample = $("subPreviewSample");
  const presetCfg = presetsMeta[$("presetKey").value];

  if (presetCfg) {
    const is45 = presetCfg.aspect === "4:5";
    box.style.aspectRatio = is45 ? "4 / 5" : "9 / 16";
    box.style.width = is45 ? "168px" : "132px";
    $("previewResLabel").textContent = `${presetCfg.width}x${presetCfg.height} • ${presetCfg.aspect}`;
  }

  const pos = ALIGN_POS_MAP[selectedAlignment] || ALIGN_POS_MAP[5];
  const isMiddleRow = selectedAlignment >= 4 && selectedAlignment <= 6;
  const posPct = Math.max(5, Math.min(45, Number($("subtitlePosPct").value) || 14));

  let topPct = 50;
  if (pos.yMode === "top") topPct = posPct;
  else if (pos.yMode === "bot") topPct = 100 - posPct;

  $("subtitlePosPct").disabled = isMiddleRow;
  $("posNote").textContent = isMiddleRow ? "(centro vertical exato)" : "(distancia da borda)";

  const fontChoice = $("subtitleFont").value || "Comic Sans MS";
  sample.style.fontFamily = fontChoice.endsWith(".ttf") || fontChoice.endsWith(".otf")
    ? '"Comic Sans MS", sans-serif'
    : `"${fontChoice}", sans-serif`;
  sample.textContent = $("subtitleLowercase").checked ? "sua legenda aqui" : "Sua Legenda Aqui";
  const sy = Number($("subtitleScaleY").value) || 1.1;
  const szPct = Number($("subtitleSizePct").value) || 5.8;

  sample.style.left = `${pos.xPct}%`;
  sample.style.top = `${topPct}%`;
  sample.style.fontSize = `${Math.max(10, Math.round(szPct * 2.1))}px`;
  sample.style.transform = `translate(${pos.tx}%, ${pos.ty}%) scaleY(${sy})`;
  sample.style.textAlign = pos.text;
}

function setSubtitleAlignment(align) {
  selectedAlignment = Number(align) || 5;
  document.querySelectorAll("#subPosGrid .pos-cell").forEach((cell) => {
    cell.classList.toggle("active", Number(cell.dataset.align) === selectedAlignment);
  });
  updateGreenPreview();
}

function setSelectOptions(selectEl, items, emptyLabel = null) {
  const prev = selectEl.value;
  selectEl.innerHTML = "";
  if (emptyLabel !== null) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = emptyLabel;
    selectEl.appendChild(opt);
  }
  for (const item of items) {
    const opt = document.createElement("option");
    opt.value = typeof item === "string" ? item : item.value;
    opt.textContent = typeof item === "string" ? item : item.label;
    selectEl.appendChild(opt);
  }
  if (prev && [...selectEl.options].some((o) => o.value === prev)) {
    selectEl.value = prev;
  }
}

async function loadLibrary() {
  const res = await fetch("/api/library");
  const data = await res.json();

  $("diskBadge").textContent = `Livre: ${data.disk_free_gb} GB | CPUs: ${data.cpu_count}`;
  if ($("dataDirLabel") && data.base_dir) $("dataDirLabel").textContent = data.base_dir;
  if (typeof proOnLibrary === "function") proOnLibrary(data);
  if (!$("threadsInput").dataset.touched) {
    $("threadsInput").value = data.default_threads;
  }

  presetsMeta = data.presets || {};
  userPresets = data.user_presets || {};
  const exCounts = data.exclusions_counts || {};
  const presetItems = Object.entries(presetsMeta).map(([value, cfg]) => ({
    value,
    label: cfg.label,
  }));
  setSelectOptions($("presetKey"), presetItems);
  setSelectOptions($("userPresetSelect"), Object.keys(userPresets), "Meus Presets Salvos...");
  updateGreenPreview();

  setSelectOptions($("audioFile"), data.audios, data.audios.length ? null : "(nenhum audio em musicas\\)");
  setSelectOptions($("srtFile"), data.srts, "(sem legenda .srt)");
  setSelectOptions($("kickFile"), data.audios, "(usar audio principal como guia)");
  if ($("sfxFile")) setSelectOptions($("sfxFile"), data.audios, "(sem SFX gerado)");
  setSelectOptions($("exVideoSelect"), data.raw_videos, data.raw_videos.length ? null : "(nenhum vídeo em brutos\\)");
  setSelectOptions($("coverFile"), data.covers, "(sem imagem de capa)");

  const fontItems = [
    { value: "Comic Sans MS", label: "Comic Sans MS (Padrao Projeto 2)" },
    { value: "Arial", label: "Arial" },
    { value: "Trebuchet MS", label: "Trebuchet MS" },
    ...data.fonts.map((f) => ({ value: f, label: `${f} (assets\\)` })),
  ];
  setSelectOptions($("subtitleFont"), fontItems);

  // Videos brutos (checkboxes)
  const rawList = $("rawVideosList");
  const prevChecked = new Set([...rawList.querySelectorAll("input:checked")].map((i) => i.value));
  rawList.innerHTML = "";
  if (!data.raw_videos.length) {
    rawList.innerHTML = '<span class="muted">Coloque vídeos na pasta brutos/ dos dados ou envie acima.</span>';
  } else {
    for (const v of data.raw_videos) {
      const lbl = document.createElement("label");
      lbl.className = "chip-item";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.value = v;
      if (prevChecked.has(v)) cb.checked = true;
      lbl.appendChild(cb);
      lbl.appendChild(document.createTextNode(v));
      const cnt = exCounts[v] || 0;
      const cutBtn = document.createElement("button");
      cutBtn.type = "button";
      cutBtn.className = "chip-cut-btn";
      cutBtn.title = "Abrir no Editor de Cortes";
      cutBtn.textContent = cnt > 0 ? `✂ ${cnt}` : "✂";
      cutBtn.onclick = (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        $("exVideoSelect").value = v;
        openExclusionTimeline(v);
        $("editorSection").scrollIntoView({ behavior: "smooth", block: "start" });
      };
      lbl.appendChild(cutBtn);
      rawList.appendChild(lbl);
    }
  }

  // Renders recentes
  const ul = $("recentRenders");
  ul.innerHTML = "";
  if (!data.renders.length) {
    ul.innerHTML = '<li class="muted">Nenhum render salvo ainda.</li>';
  } else {
    for (const r of data.renders) {
      const li = document.createElement("li");
      li.innerHTML = `<span>${r.name} <small class="muted">(${r.size_mb} MB)</small></span>`;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-mini";
      btn.textContent = "Ver";
      btn.onclick = () => {
        $("previewPlayer").src = r.url;
        $("previewInfo").textContent = `Reproduzindo: ${r.name}`;
      };
      li.appendChild(btn);
      ul.appendChild(li);
    }
  }
}

async function uploadFiles(inputEl) {
  const folder = inputEl.dataset.folder;
  const files = [...inputEl.files];
  if (!files.length) return;
  for (const file of files) {
    $("jobStage").textContent = `Enviando ${file.name} para ${folder}\\...`;
    await fetch(`/api/upload?folder=${encodeURIComponent(folder)}&filename=${encodeURIComponent(file.name)}`, {
      method: "POST",
      body: file,
    });
  }
  inputEl.value = "";
  await loadLibrary();
  $("jobStage").textContent = "Arquivos atualizados.";
}

function getAnimeSpeedLabel(pct) {
  if (pct <= 0) return "Sem movimento";
  if (pct <= 30) return "Lento / suave";
  if (pct <= 60) return "Equilibrado";
  if (pct <= 84) return "Rapido";
  return "Muito rapido";
}

function computeAnimePreviewParams(overscan, speedPct) {
  const baseOv = Math.max(1.05, Math.min(1.6, Number(overscan) || 1.18));
  const pct = Math.max(0, Math.min(100, Number(speedPct) || 0));
  if (pct <= 0) return { effOverscan: baseOv, travelX: 0, travelY: 0 };
  const u = pct / 100;
  const effOverscan = Math.min(1.65, baseOv + Math.max(0, u - 0.5) * 0.28);
  const travelX = Math.min(0.98, u * 0.98);
  const travelY = Math.min(0.98, u <= 0.5 ? u * 1.4 : 0.7 + (u - 0.5) * 0.56);
  return { effOverscan, travelX, travelY };
}

function updateAnimeSpeedUI() {
  const pct = Math.max(0, Math.min(100, Number($("animeSpeedPct").value) || 0));
  $("animeSpeedVal").textContent = String(pct);
  $("animeSpeedTag").textContent = getAnimeSpeedLabel(pct);
  document.querySelectorAll(".btn-speed-chip").forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.speed) === pct);
  });
}

function drawAnimeMotionFrame(nowMs) {
  const panel = $("animeMotionPanel");
  if (!panel || panel.hidden) {
    animeRafId = null;
    return;
  }

  const canvas = $("animePanCanvas");
  const ctx = canvas.getContext("2d");
  const W = canvas.width;
  const H = canvas.height;

  const pct = Math.max(0, Math.min(100, Number($("animeSpeedPct").value) || 0));
  const curve = $("animeCurve").value || "linear";
  const overscan = Number($("animeOverscan").value) || 1.18;
  const dir = ANIME_PREVIEW_DIRS[animePreviewDirIdx % ANIME_PREVIEW_DIRS.length];
  const { effOverscan, travelX, travelY } = computeAnimePreviewParams(overscan, pct);

  // Ciclo visual proporcional a velocidade (0% parado; 100% ciclo mais curto e amplo)
  const cycleSec = pct <= 0 ? 2.0 : Math.max(0.75, 2.5 - (pct / 100) * 1.65);
  const holdSec = 0.28;
  const totalSec = cycleSec + holdSec * 2;
  const tCycle = ((nowMs / 1000) % totalSec);

  let rawP = 0;
  let phaseLabel = "Ponto A (inicial)";
  if (pct <= 0) {
    rawP = 0.5;
    phaseLabel = "0% • Parado no centro";
  } else if (tCycle < holdSec) {
    rawP = 0;
    phaseLabel = "Ponto A (inicial)";
  } else if (tCycle < holdSec + cycleSec) {
    rawP = (tCycle - holdSec) / cycleSec;
    phaseLabel = `Em movimento (${Math.round(rawP * 100)}%)`;
  } else {
    rawP = 1;
    phaseLabel = "Ponto B (final)";
  }

  let easedP = rawP;
  if (pct > 0) {
    if (curve === "ease_out") easedP = 1 - Math.pow(1 - rawP, 2.2);
    else if (curve === "ease_in_out") easedP = 0.5 * (1 - Math.cos(Math.PI * rawP));
  }

  $("animePhaseBadge").textContent = phaseLabel;
  $("animeTravelSummary").textContent = pct <= 0
    ? "Sem deslocamento"
    : `Folga ${effOverscan.toFixed(2)}x • ${dir.label}`;

  ctx.clearRect(0, 0, W, H);

  // Fundo sutil de grade
  ctx.fillStyle = "#0c111b";
  ctx.fillRect(0, 0, W, H);
  ctx.strokeStyle = "rgba(255,255,255,0.04)";
  ctx.lineWidth = 1;
  for (let gx = 20; gx < W; gx += 20) {
    ctx.beginPath(); ctx.moveTo(gx, 0); ctx.lineTo(gx, H); ctx.stroke();
  }
  for (let gy = 20; gy < H; gy += 20) {
    ctx.beginPath(); ctx.moveTo(0, gy); ctx.lineTo(W, gy); ctx.stroke();
  }

  // Moldura tracejada vermelha = quadro inteiro 16:9 com overscan (igual ao desenho do usuario)
  const padX = 16;
  const padY = 18;
  const srcW = W - padX * 2;
  const srcH = H - padY * 2;

  ctx.save();
  ctx.setLineDash([7, 5]);
  ctx.strokeStyle = "#ff3b3b";
  ctx.lineWidth = 2;
  ctx.strokeRect(padX, padY, srcW, srcH);
  ctx.restore();

  // Dimensao da janela verde (4:5 ou 9:16 dentro da moldura)
  const presetCfg = presetsMeta[$("presetKey").value];
  const dstAspect = presetCfg && presetCfg.aspect === "9:16" ? 9 / 16 : 4 / 5;
  const cropH = srcH / effOverscan;
  const cropW = Math.min(srcW * 0.85, cropH * dstAspect);

  const availX = Math.max(0, srcW - cropW);
  const availY = Math.max(0, srcH - cropH);

  const posFor = (u) => {
    const cxNorm = dir.ax + (dir.bx - dir.ax) * u;
    const cyNorm = dir.ay + (dir.by - dir.ay) * u;
    const x = padX + (availX / 2) * (1 + travelX * cxNorm);
    const y = padY + (availY / 2) * (1 + travelY * cyNorm);
    return { x, y };
  };

  const pA = posFor(0);
  const pB = posFor(1);
  const pCur = pct <= 0 ? { x: padX + availX / 2, y: padY + availY / 2 } : posFor(easedP);

  // Linha tracejada ligando centro do Ponto A ao centro do Ponto B
  if (pct > 0) {
    const aCx = pA.x + cropW / 2;
    const aCy = pA.y + cropH / 2;
    const bCx = pB.x + cropW / 2;
    const bCy = pB.y + cropH / 2;
    ctx.save();
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = "rgba(167, 139, 250, 0.7)";
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(aCx, aCy);
    ctx.lineTo(bCx, bCy);
    ctx.stroke();
    ctx.restore();

    // Marcadores A e B
    ctx.font = "bold 10px sans-serif";
    ctx.fillStyle = "#ff8585";
    ctx.fillText("A", aCx - 4, aCy - 6);
    ctx.fillStyle = "#86efac";
    ctx.fillText("B", bCx - 4, bCy - 6);
  }

  // Janela verde (Area recortada do clipe)
  ctx.fillStyle = "rgba(30, 230, 0, 0.78)";
  ctx.fillRect(pCur.x, pCur.y, cropW, cropH);
  ctx.strokeStyle = "#86efac";
  ctx.lineWidth = 2;
  ctx.strokeRect(pCur.x, pCur.y, cropW, cropH);

  // Texto discreto dentro da janela verde
  ctx.fillStyle = "#042600";
  ctx.font = "bold 10px sans-serif";
  ctx.textAlign = "center";
  ctx.fillText(presetCfg ? presetCfg.aspect : "4:5", pCur.x + cropW / 2, pCur.y + 15);
  ctx.textAlign = "left";

  // Alvo central (circulo vermelho + ponto vermelho igual ao desenho)
  const targetX = padX + srcW / 2;
  const targetY = padY + srcH / 2;
  ctx.strokeStyle = "#ff2424";
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.arc(targetX, targetY, 16, 0, Math.PI * 2);
  ctx.stroke();
  ctx.fillStyle = "#ff2424";
  ctx.beginPath();
  ctx.ellipse(targetX, targetY, 4.5, 3.2, 0, 0, Math.PI * 2);
  ctx.fill();

  animeRafId = requestAnimationFrame(drawAnimeMotionFrame);
}

function toggleAnimePanel() {
  const isAnime = $("framingMode").value === "anime_pan";
  $("animeMotionPanel").hidden = !isAnime;
  if (isAnime && !animeRafId) {
    animeRafId = requestAnimationFrame(drawAnimeMotionFrame);
  } else if (!isAnime && animeRafId) {
    cancelAnimationFrame(animeRafId);
    animeRafId = null;
  }
}

function applyProfile(kind) {
  if (kind === "p2") {
    $("presetKey").value = "4_5_turbo_360";
    $("fpsSelect").value = "24";
    $("framingMode").value = "fit_soft_stretch";
    $("syncMode").value = "srt";
    $("transitionMode").value = "cut_bounce";
    $("microBounceMs").value = "110";
    $("vignetteStrength").value = "0.45";
    $("vigVal").textContent = "0.45";
    $("antiDirtyCut").checked = true;
    $("subtitleFont").value = "Comic Sans MS";
    $("subtitleLowercase").checked = true;
    $("subtitleScaleY").value = "1.10";
    $("scaleYVal").textContent = "1.10";
    $("ctaMode").value = "off";
  } else if (kind === "anime") {
    $("presetKey").value = "9_16_turbo";
    $("fpsSelect").value = "30";
    $("framingMode").value = "anime_pan";
    $("animeDirections").value = "all";
    $("animeCurve").value = "linear";
    $("animeOverscan").value = "1.18";
    $("animeSpeedPct").value = "50";
    updateAnimeSpeedUI();
    $("syncMode").value = "kick";
    $("minCutDur").value = "0.55";
    $("maxCutDur").value = "2.2";
    $("transitionMode").value = "cut_bounce";
    $("microBounceMs").value = "90";
    $("vignetteStrength").value = "0.35";
    $("vigVal").textContent = "0.35";
    $("antiDirtyCut").checked = true;
    $("ctaMode").value = "outro";
    $("ctaOutroTrigger").value = "after_last_srt";
  } else {
    $("presetKey").value = "9_16_turbo";
    $("fpsSelect").value = "30";
    $("framingMode").value = "cover_smart";
    $("syncMode").value = "kick";
    $("minCutDur").value = "0.65";
    $("transitionMode").value = "cut_bounce";
    $("microBounceMs").value = "100";
    $("vignetteStrength").value = "0.25";
    $("vigVal").textContent = "0.25";
    $("ctaMode").value = "outro";
    $("ctaOutroTrigger").value = "after_last_srt";
  }
  toggleAnimePanel();
  updateGreenPreview();
}

// ================= EDITOR DE CORTES (ESTILO TIKTOK STUDIO) =================
function fmtTimeShort(sec) {
  const s = Math.max(0, sec);
  const mm = Math.floor(s / 60);
  const ss = Math.floor(s % 60);
  return `${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}`;
}

function fmtTimecodeFF(sec, fps) {
  const s = Math.max(0, sec);
  const mm = Math.floor(s / 60);
  const ss = Math.floor(s % 60);
  const ff = Math.min(Math.max(0, Math.round(fps) - 1), Math.floor((s - Math.floor(s)) * fps));
  return `${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}:${String(ff).padStart(2, "0")}`;
}

async function openExclusionTimeline(videoRel) {
  if (!videoRel) return;
  $("exVideoBadge").textContent = "Carregando...";
  try {
    const res = await fetch(`/api/raw-timeline?video=${encodeURIComponent(videoRel)}`);
    if (!res.ok) {
      $("exVideoBadge").textContent = `Erro HTTP ${res.status}`;
      return;
    }
    const info = await res.json();
    exState.video = info.video;
    exState.duration = info.duration;
    exState.fps = info.fps;
    exState.totalFrames = info.total_frames;
    exState.ranges = (info.exclusions || []).map((r) => ({ ...r }));
    exState.markInFrame = null;

    $("exVideoBadge").textContent = `${info.fps} fps • ${info.width}x${info.height} • Snap Frame`;
    $("editorEmptyState").hidden = true;
    $("exTimelineWrap").hidden = false;

    const player = $("rawEditorPlayer");
    if (player.dataset.loadedVideo !== info.video) {
      player.pause();
      player.src = info.video_url;
      player.dataset.loadedVideo = info.video;
      $("btnPlayPause").textContent = "▶ Play";
    }
    updateEditorPlayheadUI(0);
    renderTimelineRuler();
    renderExclusionZones();
  } catch (_) {
    $("exVideoBadge").textContent = "Erro de conexão";
  }
}

function updateEditorPlayheadUI(curSec) {
  const dur = Math.max(0.01, exState.duration);
  const pct = Math.max(0, Math.min(100, (curSec / dur) * 100));
  $("exPlayhead").style.left = `${pct}%`;
  $("ttTimecode").textContent = `${fmtTimecodeFF(curSec, exState.fps)} / ${fmtTimecodeFF(dur, exState.fps)}`;
}

function seekEditorToFrame(frame) {
  const f = Math.max(0, Math.min(exState.totalFrames, frame));
  const ts = Math.min(Math.max(0, exState.duration - 0.01), f / Math.max(1, exState.fps));
  const player = $("rawEditorPlayer");
  player.currentTime = ts;
  updateEditorPlayheadUI(ts);
}

function renderTimelineRuler() {
  const ruler = $("exRuler");
  ruler.innerHTML = "";
  const steps = 6;
  for (let i = 0; i <= steps; i++) {
    const frac = i / steps;
    const sec = exState.duration * frac;
    const frame = Math.round(exState.totalFrames * frac);
    const tick = document.createElement("span");
    tick.className = "ex-ruler-tick";
    tick.style.left = `${frac * 100}%`;
    if (i === 0) tick.style.transform = "translateX(0)";
    else if (i === steps) tick.style.transform = "translateX(-100%)";
    tick.textContent = `${fmtTimeShort(sec)} (f${frame})`;
    ruler.appendChild(tick);
  }
}

function mergeRanges(ranges) {
  const sorted = [...ranges]
    .filter((r) => r.end_frame > r.start_frame)
    .sort((a, b) => a.start_frame - b.start_frame);
  const out = [];
  for (const r of sorted) {
    if (out.length && r.start_frame <= out[out.length - 1].end_frame) {
      const prev = out[out.length - 1];
      prev.end_frame = Math.max(prev.end_frame, r.end_frame);
      prev.end = prev.end_frame / exState.fps;
    } else {
      out.push({
        start_frame: r.start_frame,
        end_frame: r.end_frame,
        start: r.start_frame / exState.fps,
        end: r.end_frame / exState.fps,
      });
    }
  }
  return out;
}

function renderExclusionZones() {
  exState.ranges = mergeRanges(exState.ranges);
  const layer = $("exZonesLayer");
  const chips = $("exZonesChips");
  layer.innerHTML = "";
  chips.innerHTML = "";

  const totalF = Math.max(1, exState.totalFrames);
  let discardedSec = 0;

  exState.ranges.forEach((r, idx) => {
    const leftPct = (r.start_frame / totalF) * 100;
    const widthPct = ((r.end_frame - r.start_frame) / totalF) * 100;
    discardedSec += r.end - r.start;

    const div = document.createElement("div");
    div.className = "ex-zone";
    div.style.left = `${leftPct}%`;
    div.style.width = `${widthPct}%`;
    if (widthPct > 8) {
      const lbl = document.createElement("span");
      lbl.className = "ex-zone-label";
      lbl.textContent = "NÃO ENTRA";
      div.appendChild(lbl);
    }
    layer.appendChild(div);

    const chip = document.createElement("span");
    chip.className = "ex-zone-chip";
    chip.innerHTML = `<span>${fmtTimeShort(r.start)} - ${fmtTimeShort(r.end)} (f${r.start_frame}-f${r.end_frame})</span>`;
    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.textContent = "×";
    delBtn.title = "Remover zona";
    delBtn.onclick = () => {
      exState.ranges.splice(idx, 1);
      renderExclusionZones();
    };
    chip.appendChild(delBtn);
    chips.appendChild(chip);
  });

  const usableSec = Math.max(0, exState.duration - discardedSec);
  $("exStats").textContent =
    `Duração Total: ${fmtTimeShort(exState.duration)} | Descartado: ${fmtTimeShort(discardedSec)} | Aproveitável: ${fmtTimeShort(usableSec)}`;
}

function clientXToSnappedFrame(clientX) {
  const rect = $("exTrack").getBoundingClientRect();
  const frac = Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)));
  return Math.round(frac * exState.totalFrames);
}

function setupExclusionTrackEvents() {
  const track = $("exTrack");
  const player = $("rawEditorPlayer");

  player.addEventListener("timeupdate", () => updateEditorPlayheadUI(player.currentTime));
  player.addEventListener("ended", () => {
    $("btnPlayPause").textContent = "▶ Play";
  });

  $("btnPlayPause").onclick = () => {
    if (!exState.video) return;
    if (player.paused) {
      player.play();
      $("btnPlayPause").textContent = "⏸ Pause";
    } else {
      player.pause();
      $("btnPlayPause").textContent = "▶ Play";
    }
  };

  $("btnStepBack").onclick = () => {
    if (!exState.video) return;
    player.pause();
    $("btnPlayPause").textContent = "▶ Play";
    const curFrame = Math.round(player.currentTime * exState.fps);
    seekEditorToFrame(curFrame - 1);
  };

  $("btnStepFwd").onclick = () => {
    if (!exState.video) return;
    player.pause();
    $("btnPlayPause").textContent = "▶ Play";
    const curFrame = Math.round(player.currentTime * exState.fps);
    seekEditorToFrame(curFrame + 1);
  };

  $("btnMarkIn").onclick = () => {
    if (!exState.video) return;
    const curFrame = Math.round(player.currentTime * exState.fps);
    exState.markInFrame = curFrame;
    $("exMarkStatus").textContent = `Início marcado no frame ${curFrame} (${fmtTimeShort(curFrame / exState.fps)}). Vá até o fim e clique em "] Fim & Bloquear".`;
  };

  $("btnMarkOut").onclick = () => {
    if (!exState.video) return;
    if (exState.markInFrame === null) {
      $("exMarkStatus").textContent = "Marque primeiro o [ Início ou arraste na barra abaixo.";
      return;
    }
    const curFrame = Math.round(player.currentTime * exState.fps);
    const f0 = Math.min(exState.markInFrame, curFrame);
    const f1 = Math.max(exState.markInFrame, curFrame);
    if (f1 - f0 >= 2) {
      exState.ranges.push({
        start_frame: f0,
        end_frame: f1,
        start: f0 / exState.fps,
        end: f1 / exState.fps,
      });
      renderExclusionZones();
      $("exMarkStatus").textContent = `Trecho bloqueado: f${f0} -> f${f1}. Clique em "Salvar Cortes" para gravar.`;
    }
    exState.markInFrame = null;
  };

  track.addEventListener("mousedown", (e) => {
    if (!exState.video || e.button !== 0) return;
    player.pause();
    $("btnPlayPause").textContent = "▶ Play";
    const frame = clientXToSnappedFrame(e.clientX);
    exState.dragging = true;
    exState.movedDuringDrag = false;
    exState.dragStartX = e.clientX;
    exState.dragStartFrame = frame;
    exState.dragCurFrame = frame;
    seekEditorToFrame(frame);
  });

  window.addEventListener("mousemove", (e) => {
    if (!exState.dragging) return;
    if (Math.abs(e.clientX - exState.dragStartX) > 5) {
      exState.movedDuringDrag = true;
      $("exDragBox").hidden = false;
    }
    exState.dragCurFrame = clientXToSnappedFrame(e.clientX);
    if (exState.movedDuringDrag) {
      updateDragBoxVisual();
    }
    seekEditorToFrame(exState.dragCurFrame);
  });

  window.addEventListener("mouseup", () => {
    if (!exState.dragging) return;
    exState.dragging = false;
    $("exDragBox").hidden = true;
    if (exState.movedDuringDrag) {
      const f0 = Math.min(exState.dragStartFrame, exState.dragCurFrame);
      const f1 = Math.max(exState.dragStartFrame, exState.dragCurFrame);
      if (f1 - f0 >= Math.max(2, Math.round(exState.fps * 0.2))) {
        exState.ranges.push({
          start_frame: f0,
          end_frame: f1,
          start: f0 / exState.fps,
          end: f1 / exState.fps,
        });
        renderExclusionZones();
      }
    }
  });
}

function updateDragBoxVisual() {
  const f0 = Math.min(exState.dragStartFrame, exState.dragCurFrame);
  const f1 = Math.max(exState.dragStartFrame, exState.dragCurFrame);
  const totalF = Math.max(1, exState.totalFrames);
  const box = $("exDragBox");
  box.style.left = `${(f0 / totalF) * 100}%`;
  box.style.width = `${((f1 - f0) / totalF) * 100}%`;
}

async function saveCurrentExclusions() {
  if (!exState.video) return;
  const res = await fetch("/api/exclusions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      video: exState.video,
      fps: exState.fps,
      total_frames: exState.totalFrames,
      duration: exState.duration,
      ranges: exState.ranges,
    }),
  });
  if (res.ok) {
    const data = await res.json();
    exState.ranges = data.exclusions || [];
    renderExclusionZones();
    $("exMarkStatus").textContent = `Salvo em exclusions/${data.file}!`;
    $("logBox").textContent += `\n[OK] Exclusões de "${exState.video}" salvas.`;
    loadLibrary();
  }
}

// ================= PROGRESSO SSE =================
function updateJobUI(state) {
  $("jobStage").textContent = state.stage || "--";
  $("jobPct").textContent = `${state.progress ?? 0}%`;
  $("progressBar").style.width = `${state.progress ?? 0}%`;
  $("jobEta").textContent = state.eta_seconds != null ? `ETA: ${state.eta_seconds.toFixed(1)}s` : "ETA: --";
  $("jobStatusBadge").textContent = state.status;

  if (Array.isArray(state.logs)) {
    const box = $("logBox");
    box.textContent = state.logs.join("\n");
    box.scrollTop = box.scrollHeight;
  }

  const running = state.status === "queued" || state.status === "running";
  $("btnRender").disabled = running;
  $("btnRender").textContent = running
    ? `Renderizando… ${state.progress ?? 0}%` : "Renderizar Video";
  $("btnRender").style.setProperty("--render-pct", `${state.progress ?? 0}%`);
  $("btnRender").classList.toggle("rendering", running);
  $("btnCancel").disabled = !running;

  if (state.status === "done" && state.output_url) {
    $("previewPlayer").src = state.output_url;
    $("previewInfo").textContent = `Render concluido: ${state.output_file}`;
    loadLibrary();
  }
}

function attachEvents(jobId) {
  if (evtSource) evtSource.close();
  evtSource = new EventSource(`/api/jobs/${jobId}/events`);
  evtSource.onmessage = (ev) => {
    const state = JSON.parse(ev.data);
    updateJobUI(state);
    if (["done", "error", "cancelled"].includes(state.status)) {
      evtSource.close();
      evtSource = null;
    }
  };
  evtSource.onerror = async () => {
    if (evtSource) evtSource.close();
    const res = await fetch(`/api/jobs/${jobId}`);
    if (res.ok) updateJobUI(await res.json());
  };
}

document.addEventListener("DOMContentLoaded", () => {
  loadLibrary();

  $("threadsInput").addEventListener("input", () => {
    $("threadsInput").dataset.touched = "1";
  });
  $("vignetteStrength").addEventListener("input", (e) => {
    $("vigVal").textContent = Number(e.target.value).toFixed(2);
  });
  $("subtitleScaleY").addEventListener("input", (e) => {
    $("scaleYVal").textContent = Number(e.target.value).toFixed(2);
    updateGreenPreview();
  });
  ["presetKey", "subtitleFont", "subtitleSizePct", "subtitlePosPct", "subtitleLowercase"].forEach((id) => {
    $(id).addEventListener("input", updateGreenPreview);
    $(id).addEventListener("change", updateGreenPreview);
  });
  document.querySelectorAll("#subPosGrid .pos-cell").forEach((cell) => {
    cell.addEventListener("click", () => setSubtitleAlignment(cell.dataset.align));
  });
  setSubtitleAlignment(5);

  $("btnRefresh").onclick = loadLibrary;
  $("btnOpenRenders").onclick = () => fetch("/api/open-renders", { method: "POST" });
  (() => { const b = $("btnClearCache"); let t = null; const label = b.textContent;
    const cancel = () => { clearTimeout(t); t = null; b.classList.remove("holding"); b.textContent = label; };
    b.addEventListener("pointerdown", () => { b.classList.add("holding"); b.textContent = "Segure pra limpar…";
      t = setTimeout(async () => { cancel();
        await fetch("/api/clear-cache", { method: "POST" });
        $("logBox").textContent += "\n[OK] Cache e temp limpos.";
        if (typeof schedulePlan === "function") schedulePlan(); }, 800); });
    ["pointerup", "pointerleave", "pointercancel"].forEach((e) => b.addEventListener(e, cancel));
  })();
  $("btnProfileP2").onclick = () => applyProfile("p2");
  $("btnProfileP1").onclick = () => applyProfile("p1");
function collectFormSettings() {
  return {
    audio_start: Number($("audioStart").value),
    target_duration: Number($("targetDuration").value),
    preset_key: $("presetKey").value,
    fps: Number($("fpsSelect").value),
    framing_mode: $("framingMode").value,
    anime_directions: $("animeDirections").value,
    anime_frequency: $("animeFrequency").value,
    anime_curve: $("animeCurve").value,
    anime_overscan: Number($("animeOverscan").value),
    anime_speed_pct: Number($("animeSpeedPct").value),
    threads: Number($("threadsInput").value),
    priority_mode: $("priorityMode").value,
    seed: Number($("seedInput").value),
    sync_mode: $("syncMode").value,
    min_cut_dur: Number($("minCutDur").value),
    max_cut_dur: Number($("maxCutDur").value),
    transition_mode: $("transitionMode").value,
    micro_bounce_ms: Number($("microBounceMs").value),
    vignette_strength: Number($("vignetteStrength").value),
    anti_dirty_cut: $("antiDirtyCut").checked,
    margin_after_cut: Number($("marginAfterCut").value),
    margin_before_cut: Number($("marginBeforeCut").value),
    subtitle_font: $("subtitleFont").value,
    subtitle_lowercase: $("subtitleLowercase").checked,
    subtitle_size_pct: Number($("subtitleSizePct").value),
    subtitle_scale_y: Number($("subtitleScaleY").value),
    subtitle_pos_pct: Number($("subtitlePosPct").value),
    subtitle_alignment: selectedAlignment,
    subtitle_bounce_ms: Number($("subtitleBounceMs").value),
    subtitle_fade_out_ms: Number($("subtitleFadeOutMs").value),
    cta_mode: $("ctaMode").value,
    cta_outro_trigger: $("ctaOutroTrigger").value,
    cta_outro_dur: Number($("ctaOutroDur").value),
    cta_text: $("ctaText").value,
    ...collectNewParams(),
  };
}

function applyUserPreset(name) {
  const s = userPresets[name];
  if (!s) return;
  if (s.audio_start != null) $("audioStart").value = s.audio_start;
  if (s.target_duration != null) $("targetDuration").value = s.target_duration;
  if (s.preset_key) $("presetKey").value = s.preset_key;
  if (s.fps) $("fpsSelect").value = String(s.fps);
  if (s.framing_mode) $("framingMode").value = s.framing_mode;
  if (s.anime_directions) $("animeDirections").value = s.anime_directions;
  if (s.anime_frequency) $("animeFrequency").value = s.anime_frequency;
  if (s.anime_curve) $("animeCurve").value = s.anime_curve;
  if (s.anime_overscan != null) $("animeOverscan").value = s.anime_overscan;
  if (s.anime_speed_pct != null) {
    $("animeSpeedPct").value = s.anime_speed_pct;
    updateAnimeSpeedUI();
  }
  if (s.threads != null) $("threadsInput").value = s.threads;
  if (s.priority_mode) $("priorityMode").value = s.priority_mode;
  if (s.seed != null) $("seedInput").value = s.seed;
  if (s.sync_mode) $("syncMode").value = s.sync_mode;
  if (s.min_cut_dur != null) $("minCutDur").value = s.min_cut_dur;
  if (s.max_cut_dur != null) $("maxCutDur").value = s.max_cut_dur;
  if (s.transition_mode) $("transitionMode").value = s.transition_mode;
  if (s.micro_bounce_ms != null) $("microBounceMs").value = s.micro_bounce_ms;
  if (s.vignette_strength != null) {
    $("vignetteStrength").value = s.vignette_strength;
    $("vigVal").textContent = Number(s.vignette_strength).toFixed(2);
  }
  if (s.anti_dirty_cut != null) $("antiDirtyCut").checked = Boolean(s.anti_dirty_cut);
  if (s.margin_after_cut != null) $("marginAfterCut").value = s.margin_after_cut;
  if (s.margin_before_cut != null) $("marginBeforeCut").value = s.margin_before_cut;
  if (s.subtitle_font) $("subtitleFont").value = s.subtitle_font;
  if (s.subtitle_lowercase != null) $("subtitleLowercase").checked = Boolean(s.subtitle_lowercase);
  if (s.subtitle_size_pct != null) $("subtitleSizePct").value = s.subtitle_size_pct;
  if (s.subtitle_scale_y != null) {
    $("subtitleScaleY").value = s.subtitle_scale_y;
    $("scaleYVal").textContent = Number(s.subtitle_scale_y).toFixed(2);
  }
  if (s.subtitle_pos_pct != null) $("subtitlePosPct").value = s.subtitle_pos_pct;
  if (s.subtitle_alignment != null) setSubtitleAlignment(s.subtitle_alignment);
  if (s.subtitle_bounce_ms != null) $("subtitleBounceMs").value = s.subtitle_bounce_ms;
  if (s.subtitle_fade_out_ms != null) $("subtitleFadeOutMs").value = s.subtitle_fade_out_ms;
  if (s.cta_mode) $("ctaMode").value = s.cta_mode;
  if (s.cta_outro_trigger) $("ctaOutroTrigger").value = s.cta_outro_trigger;
  if (s.cta_outro_dur != null) $("ctaOutroDur").value = s.cta_outro_dur;
  if (s.cta_text != null) $("ctaText").value = s.cta_text;
  toggleAnimePanel();
  updateGreenPreview();
  applyNewParams(s);
}

  $("btnProfileAnime").onclick = () => applyProfile("anime");
  // Editor de Cortes (upstream Açoguibo): player 206 + descarte de trechos
  $("exVideoSelect").addEventListener("change", (e) => {
    if (e.target.value) openExclusionTimeline(e.target.value);
  });
  $("btnClearExclusions").onclick = () => { exState.ranges = []; renderExclusionZones(); };
  $("btnSaveExclusions").onclick = saveCurrentExclusions;
  setupExclusionTrackEvents();

  $("btnApplyPreset").onclick = () => {
    const name = $("userPresetSelect").value;
    if (name && userPresets[name]) applyUserPreset(name);
  };
  $("userPresetSelect").addEventListener("change", (e) => {
    if (e.target.value) applyUserPreset(e.target.value);
  });
  $("btnSavePreset").onclick = async () => {
    const suggested = $("projectName").value.trim() || "meu_preset";
    const name = window.prompt("Nome do preset:", suggested);
    if (!name || !name.trim()) return;
    const clean = name.trim();
    const res = await fetch("/api/user-presets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: clean, settings: collectFormSettings() }),
    });
    if (res.ok) {
      const data = await res.json();
      userPresets = data.user_presets || {};
      setSelectOptions($("userPresetSelect"), Object.keys(userPresets), "Meus Presets Salvos...");
      $("userPresetSelect").value = clean;
      $("logBox").textContent += `\n[OK] Preset "${clean}" salvo na pasta de dados.`;
    }
  };
  $("btnDeletePreset").onclick = async () => {
    const name = $("userPresetSelect").value;
    if (!name) return;
    const res = await fetch("/api/user-presets/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    if (res.ok) {
      const data = await res.json();
      userPresets = data.user_presets || {};
      setSelectOptions($("userPresetSelect"), Object.keys(userPresets), "Meus Presets Salvos...");
      $("logBox").textContent += `\n[OK] Preset "${name}" removido.`;
    }
  };
  $("framingMode").addEventListener("change", toggleAnimePanel);
  $("animeSpeedPct").addEventListener("input", updateAnimeSpeedUI);
  document.querySelectorAll(".btn-speed-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("animeSpeedPct").value = btn.dataset.speed;
      updateAnimeSpeedUI();
    });
  });
  $("btnAnimePreviewDir").addEventListener("click", () => {
    animePreviewDirIdx = (animePreviewDirIdx + 1) % ANIME_PREVIEW_DIRS.length;
    $("btnAnimePreviewDir").textContent = `Dir: ${ANIME_PREVIEW_DIRS[animePreviewDirIdx].label}`;
  });
  updateAnimeSpeedUI();
  toggleAnimePanel();

  document.querySelectorAll('input[type="file"][data-folder]').forEach((inp) => {
    inp.addEventListener("change", () => uploadFiles(inp));
  });

  $("btnCancel").onclick = async () => {
    if (!currentJobId) return;
    await fetch(`/api/jobs/${currentJobId}/cancel`, { method: "POST" });
  };

  $("renderForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = collectRenderPayload();

    $("btnRender").disabled = true;
    $("logBox").textContent = "Iniciando job de render...";
    const res = await fetch("/api/render", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) {
      $("logBox").textContent = `Erro: ${data.error || "falha ao iniciar"}`;
      $("btnRender").disabled = false;
      return;
    }
    currentJobId = data.job_id;
    attachEvents(currentJobId);
  });
});

/* ===== UI/UX Bebezão Cuts (fork Gabicnt): temas + select iOS =====
   Só camada visual: IDs, payload e endpoints do motor intactos. */
const UI_KEY = "bebezao-ui";
function uiPrefs(){try{return JSON.parse(localStorage.getItem(UI_KEY)||"{}")}catch(e){return{}}}
function saveUi(patch){const n={...uiPrefs(),...patch};localStorage.setItem(UI_KEY,JSON.stringify(n));applyUi(n)}
function applyUi(p=uiPrefs()){
  const q=new URLSearchParams(location.search);
  document.documentElement.dataset.theme=q.get("theme")||p.theme||"ios-modern";
  document.documentElement.dataset.appearance=q.get("appearance")||p.appearance||"auto";
  document.documentElement.dataset.anim=p.anim===false?"off":"on";
  document.documentElement.dataset.density=p.compact?"compact":"normal";
  if(p.accent)document.documentElement.style.setProperty("--user-accent",p.accent);
  else document.documentElement.style.removeProperty("--user-accent");
  document.querySelectorAll("[data-theme-choice]").forEach(b=>b.classList.toggle("selected",b.dataset.themeChoice===document.documentElement.dataset.theme));
  document.querySelectorAll("[data-appearance-choice]").forEach(b=>b.classList.toggle("selected",b.dataset.appearanceChoice===document.documentElement.dataset.appearance));
  document.querySelectorAll("[data-accent]").forEach(b=>b.classList.toggle("selected",(b.dataset.accent||"")===(p.accent||"")));
  $("cfgAnim").checked=p.anim!==false; $("cfgCompact").checked=!!p.compact;
  if(p.accent)$("accentCustom").value=p.accent;
}
$("configBtn").addEventListener("click",()=>{applyUi();$("configDialog").showModal()});
document.querySelectorAll("[data-theme-choice]").forEach(b=>b.addEventListener("click",()=>saveUi({theme:b.dataset.themeChoice})));
document.querySelectorAll("[data-accent]").forEach(b=>b.addEventListener("click",()=>saveUi({accent:b.dataset.accent||""})));
$("accentCustom").addEventListener("input",e=>saveUi({accent:e.target.value}));
$("cfgAnim").addEventListener("change",e=>saveUi({anim:e.target.checked}));
$("cfgCompact").addEventListener("change",e=>saveUi({compact:e.target.checked}));
$("cfgReset").addEventListener("click",()=>{localStorage.removeItem(UI_KEY);applyUi({})});
applyUi();
if(new URLSearchParams(location.search).get("config")==="1")$("configDialog").showModal();

const iosSelectBtns=new Map(); let iosSheetSel=null;
function iosSelectTitle(sel){
  const f=sel.closest(".field");
  const lab=f&&f.querySelector(":scope > label");
  if(lab){const t=lab.textContent.trim().replace(/\s+/g," "); if(t)return t}
  return sel.getAttribute("aria-label")||"Escolher";
}
function syncIosSelects(){
  iosSelectBtns.forEach((btn,sel)=>{
    const opt=sel.selectedOptions[0];
    const txt=opt?opt.textContent.trim():"—";
    const val=btn.querySelector(".iosSelectVal");
    if(val.textContent!==txt)val.textContent=txt;
    btn.setAttribute("aria-label",iosSelectTitle(sel)+": "+txt);
  });
}
function closeIosSheet(){
  const sheet=$("iosSheet"),back=$("iosSheetBackdrop");
  if(sheet.hidden)return;
  sheet.classList.remove("show");back.classList.remove("show");sheet.style.transform="";
  setTimeout(()=>{sheet.hidden=true;back.hidden=true},340);iosSheetSel=null;
}
function openIosSheet(sel){
  iosSheetSel=sel;
  const sheet=$("iosSheet"),back=$("iosSheetBackdrop"),list=$("iosSheetList");
  $("iosSheetTitle").textContent=iosSelectTitle(sel);list.innerHTML="";
  [...sel.options].forEach(opt=>{
    const b=document.createElement("button");b.type="button";
    b.className="iosSheetOpt"+(opt.selected?" selected":"");
    b.setAttribute("role","option");b.setAttribute("aria-selected",opt.selected?"true":"false");
    const span=document.createElement("span");span.textContent=opt.textContent.trim();
    const check=document.createElement("span");check.className="check";check.textContent="✓";
    b.append(span,check);
    b.addEventListener("click",()=>{
      if(sel.value!==opt.value){sel.value=opt.value;
        sel.dispatchEvent(new Event("input",{bubbles:true}));
        sel.dispatchEvent(new Event("change",{bubbles:true}));}
      syncIosSelects();closeIosSheet();
    });
    list.appendChild(b);
  });
  sheet.hidden=false;back.hidden=false;sheet.style.transform="";
  requestAnimationFrame(()=>requestAnimationFrame(()=>{
    sheet.classList.add("show");back.classList.add("show");
    const selEl=list.querySelector(".iosSheetOpt.selected");
    if(selEl)selEl.scrollIntoView({block:"center"});
  }));
}
function initIosSelects(){
  document.querySelectorAll("select").forEach(sel=>{
    if(iosSelectBtns.has(sel))return;
    if(sel.closest(".pro-editor"))return; // Manual: select nativo de editor, sem sheet iOS
    const btn=document.createElement("button");btn.type="button";btn.className="iosSelectBtn";
    btn.setAttribute("aria-haspopup","listbox");
    btn.innerHTML='<span class="iosSelectVal"></span><svg width="11" height="16" viewBox="0 0 11 16" fill="none" aria-hidden="true"><path d="M2 5.5 5.5 2 9 5.5M2 10.5 5.5 14 9 10.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
    sel.classList.add("nativeHidden");sel.setAttribute("aria-hidden","true");sel.tabIndex=-1;
    sel.after(btn);iosSelectBtns.set(sel,btn);
    btn.addEventListener("click",e=>{e.preventDefault();openIosSheet(sel)});
    new MutationObserver(syncIosSelects).observe(sel,{childList:true});
    sel.addEventListener("change",syncIosSelects);
  });
  syncIosSelects();
}
initIosSelects();
$("iosSheetBackdrop").addEventListener("click",closeIosSheet);
$("iosSheetCancel").addEventListener("click",closeIosSheet);
addEventListener("keydown",e=>{if(e.key==="Escape")closeIosSheet()});
(function(){
  const sheet=$("iosSheet"),grab=$("iosSheetGrab");let startY=null,dy=0;
  grab.addEventListener("pointerdown",e=>{startY=e.clientY;dy=0;sheet.style.transition="none";grab.setPointerCapture(e.pointerId)});
  grab.addEventListener("pointermove",e=>{if(startY==null)return;dy=Math.max(0,e.clientY-startY);sheet.style.transform="translateY("+dy+"px)"});
  const end=()=>{if(startY==null)return;sheet.style.transition="";sheet.style.transform="";if(dy>70)closeIosSheet();startY=null;dy=0};
  grab.addEventListener("pointerup",end);grab.addEventListener("pointercancel",end);
})();

/* ===== Port Bebezão (nosso) -> fork Açoguibo: preset de estilo, Letra,
   YouTube, legenda/efeitos/enquadramento, preview vivo, tab bar.
   Só UI: motor/IDs/payload atuais preservados; params novos somados. */
let stylePresets = {};
let currentStylePreset = "";
let applyingStylePreset = false;
let subsRows = [];
let savedSrtFile = "";
let livePreviewLine = "sua legenda aqui";
const KINETIC_PALETTE = ["#ffd60a", "#64d2ff", "#ff6482", "#30d158", "#bf5af2", "#ff9f0a"];
const EMOJI_MAP = { noite: " 🌙", lua: " 🌙", estrada: " 🛣️", rua: " 🛣️",
  "coração": " ❤️", amor: " ❤️", fogo: " 🔥", correndo: " 🏃", chuva: " 🌧️",
  estrela: " ⭐", sonho: " 💭", "você": " 💜" };
function emojiFor(text) {
  const w = String(text).toLowerCase().replace(/[^\p{L}\s]/gu, "").split(/\s+/);
  for (const t of w) if (EMOJI_MAP[t]) return EMOJI_MAP[t];
  return "";
}
const num = (id, d = 0) => { const v = Number($(id)?.value); return Number.isFinite(v) ? v : d; };

function collectNewParams() {
  const p = {
    style_preset: currentStylePreset || null,
    subtitle_mode: $("subtitleMode")?.value || "normal",
    subtitle_color: $("subtitleColor")?.value || "#ffffff",
    highlight_color: $("highlightColor")?.value || "#ffd60a",
    kinetic_colors: !!$("kineticColors")?.checked,
    kinetic_emoji: !!$("kineticEmoji")?.checked,
    max_words_chunk: num("maxWordsChunk", 4),
    effects: {
      pixelate: num("fxPixelate", 1), sharpness: num("fxSharpness"),
      grain: num("fxGrain"), flash: num("fxFlash"), jump: num("fxJump"),
      boom: num("fxBoom"), squash: num("fxSquash"),
      dark: num("fxDark"), rgb: num("fxRgb"),
      shake: !!$("fxShake")?.checked, zoom: !!$("fxZoom")?.checked,
    },
    manual_x: num("manualX", 0.5), manual_y: num("manualY", 0.5),
    manual_zoom: num("manualZoom", 1), manual_stretch: num("manualStretch", 1),
    framing_manual: {
      frame: !!$("manualFrameToggle")?.checked, zoom: !!$("manualZoomToggle")?.checked,
      stretch: !!$("manualStretchToggle")?.checked, subtitle: !!$("manualSubToggle")?.checked,
    },
    yolo_center: !!$("yoloCenter")?.checked,
  };
  const subs = readSubsTable();
  if (subs.length) p.subtitles = subs;
  if (savedSrtFile) p.saved_srt_file = savedSrtFile;
  if (typeof proPayload === "function") {
    const pro = proPayload();
    if (pro) p.pro_timeline = pro;
  }
  return p;
}

function collectRenderPayload() {
  const rawVideos = [...$("rawVideosList").querySelectorAll("input:checked")].map((cb) => cb.value);
  return {
    audio_file: $("audioFile").value,
    srt_file: $("srtFile").value,
    kick_file: $("kickFile").value,
    sfx_file: $("sfxFile")?.value || "",
    project_name: $("projectName").value,
    audio_start: Number($("audioStart").value),
    target_duration: Number($("targetDuration").value),
    raw_videos: rawVideos,
    preset_key: $("presetKey").value,
    fps: Number($("fpsSelect").value),
    framing_mode: $("framingMode").value,
    anime_directions: $("animeDirections").value,
    anime_frequency: $("animeFrequency").value,
    anime_curve: $("animeCurve").value,
    anime_overscan: Number($("animeOverscan").value),
    anime_speed_pct: Number($("animeSpeedPct").value),
    threads: Number($("threadsInput").value),
    priority_mode: $("priorityMode").value,
    seed: Number($("seedInput").value),
    sync_mode: $("syncMode").value,
    min_cut_dur: Number($("minCutDur").value),
    max_cut_dur: Number($("maxCutDur").value),
    transition_mode: $("transitionMode").value,
    micro_bounce_ms: Number($("microBounceMs").value),
    vignette_strength: Number($("vignetteStrength").value),
    anti_dirty_cut: $("antiDirtyCut").checked,
    margin_after_cut: Number($("marginAfterCut").value),
    margin_before_cut: Number($("marginBeforeCut").value),
    subtitle_font: $("subtitleFont").value,
    subtitle_lowercase: $("subtitleLowercase").checked,
    subtitle_size_pct: Number($("subtitleSizePct").value),
    subtitle_scale_y: Number($("subtitleScaleY").value),
    subtitle_pos_pct: Number($("subtitlePosPct").value),
    subtitle_alignment: selectedAlignment,
    subtitle_bounce_ms: Number($("subtitleBounceMs").value),
    subtitle_fade_out_ms: Number($("subtitleFadeOutMs").value),
    cta_mode: $("ctaMode").value,
    cta_outro_trigger: $("ctaOutroTrigger").value,
    cover_file: $("coverFile").value,
    track_title: $("trackTitle").value,
    artist_name: $("artistName").value,
    cta_text: $("ctaText").value,
    cta_outro_dur: Number($("ctaOutroDur").value),
    ...collectNewParams(),
  };
}

/* Aplica params (preset de estilo ou user preset) nos campos existentes
   e nos novos. Aceita nomes do payload atual e os novos do backend. */
function applyNewParams(s) {
  if (!s || typeof s !== "object") return;
  const set = (id, v) => { if (v != null && $(id)) $(id).value = v; };
  const chk = (id, v) => { if (v != null && $(id)) $(id).checked = !!v; };
  set("presetKey", s.preset_key); set("fpsSelect", s.fps != null ? String(s.fps) : null);
  set("framingMode", s.framing_mode); set("animeDirections", s.anime_directions);
  set("animeFrequency", s.anime_frequency); set("animeCurve", s.anime_curve);
  set("animeOverscan", s.anime_overscan);
  if (s.anime_speed_pct != null) { set("animeSpeedPct", s.anime_speed_pct); updateAnimeSpeedUI(); }
  set("syncMode", s.sync_mode); set("minCutDur", s.min_cut_dur); set("maxCutDur", s.max_cut_dur);
  set("transitionMode", s.transition_mode); set("microBounceMs", s.micro_bounce_ms);
  if (s.vignette_strength != null) { set("vignetteStrength", s.vignette_strength); $("vigVal").textContent = Number(s.vignette_strength).toFixed(2); }
  chk("antiDirtyCut", s.anti_dirty_cut);
  set("subtitleFont", s.subtitle_font); chk("subtitleLowercase", s.subtitle_lowercase);
  set("subtitleSizePct", s.subtitle_size_pct);
  if (s.subtitle_scale_y != null) { set("subtitleScaleY", s.subtitle_scale_y); $("scaleYVal").textContent = Number(s.subtitle_scale_y).toFixed(2); }
  set("subtitlePosPct", s.subtitle_pos_pct);
  if (s.subtitle_alignment != null) setSubtitleAlignment(s.subtitle_alignment);
  set("subtitleBounceMs", s.subtitle_bounce_ms); set("subtitleFadeOutMs", s.subtitle_fade_out_ms);
  set("ctaMode", s.cta_mode); set("ctaOutroTrigger", s.cta_outro_trigger);
  set("ctaOutroDur", s.cta_outro_dur); set("ctaText", s.cta_text);
  set("subtitleMode", s.subtitle_mode ?? (s.kinetic ? "kinetic" : null));
  set("subtitleColor", s.subtitle_color); set("highlightColor", s.highlight_color);
  chk("kineticColors", s.kinetic_colors); chk("kineticEmoji", s.kinetic_emoji);
  set("maxWordsChunk", s.max_words_chunk);
  const fx = s.effects || {};
  set("fxPixelate", fx.pixelate); set("fxSharpness", fx.sharpness);
  set("fxGrain", fx.grain ?? fx.noise);
  set("fxFlash", fx.flash ?? (fx.flash_beat ? Math.round((fx.flash_intensity ?? 0.18) / 0.36 * 100) : null));
  set("fxJump", fx.jump ?? (fx.jump_cut ? Math.round(((fx.jump_factor ?? 2) - 1) * 50) : null));
  set("fxBoom", fx.boom ?? (fx.beat_boom ? Math.round((fx.boom_intensity ?? 0.06) / 0.12 * 100) : null));
  set("fxSquash", typeof fx.squash === "number" ? fx.squash
    : fx.squash ? Math.round((fx.squash_intensity ?? 0.25) * 200) : null);
  set("fxDark", fx.dark ?? (fx.dark_grade != null ? Math.round(fx.dark_grade * 100) : null));
  set("fxRgb", fx.rgb ?? (fx.rgb_shift != null ? Math.round(fx.rgb_shift / 12 * 100) : null));
  chk("fxShake", fx.shake); chk("fxZoom", fx.zoom);
  set("manualX", s.manual_x); set("manualY", s.manual_y);
  set("manualZoom", s.manual_zoom); set("manualStretch", s.manual_stretch);
  chk("yoloCenter", s.yolo_center);
  const fm = s.framing_manual || {};
  chk("manualFrameToggle", fm.frame ?? (s.manual_x != null || s.manual_y != null ? true : null));
  chk("manualZoomToggle", fm.zoom ?? (s.manual_zoom != null ? true : null));
  chk("manualStretchToggle", fm.stretch ?? (s.manual_stretch != null ? true : null));
  chk("manualSubToggle", fm.subtitle);
  syncManualToggles(); syncRangeVals(); toggleAnimePanel(); updateGreenPreview(); updateLivePreview();
  if (typeof syncIosSelects === "function") syncIosSelects();
}

function syncRangeVals() {
  document.querySelectorAll("[data-val-for]").forEach((el) => {
    const inp = $(el.dataset.valFor); if (!inp) return;
    const v = Number(inp.value);
    el.textContent = inp.step && inp.step.includes(".") ? v.toFixed(2) : String(v);
  });
}
function syncManualToggles() {
  const map = { manualFrameToggle: ["manualX", "manualY"], manualZoomToggle: ["manualZoom"], manualStretchToggle: ["manualStretch"] };
  for (const [t, ids] of Object.entries(map)) ids.forEach((id) => { if ($(id)) $(id).disabled = !$(t)?.checked; });
}

/* --- Preset de estilo: descrição + custo, lembrar último --- */
async function loadStylePresets() {
  const desc = $("stylePresetDesc"), sel = $("stylePresetSelect");
  try {
    const r = await fetch("/api/style-presets");
    if (!r.ok) throw new Error(r.status);
    const data = await r.json();
    stylePresets = data.presets || data || {};
    if (Array.isArray(stylePresets)) stylePresets = Object.fromEntries(stylePresets.map((p) => [p.slug || p.id, p]));
    for (const [slug, p] of Object.entries(stylePresets)) {
      const o = document.createElement("option");
      o.value = slug; o.textContent = p.name || slug; sel.appendChild(o);
    }
    desc.classList.remove("skeleton");
    const last = localStorage.getItem("bebezao-last-style-preset");
    if (last && stylePresets[last]) { sel.value = last; applyStylePreset(last); }
    else desc.textContent = "Escolha um preset ou ajuste na mão (Personalizado).";
  } catch (e) {
    desc.classList.remove("skeleton");
    desc.textContent = "Presets de estilo indisponíveis (backend sem /api/style-presets ainda). Ajuste na mão.";
  }
  if (typeof syncIosSelects === "function") syncIosSelects();
}
function applyStylePreset(slug) {
  const p = stylePresets[slug]; if (!p) return;
  applyingStylePreset = true;
  currentStylePreset = slug;
  $("stylePresetDesc").textContent = p.description || "";
  const cost = $("stylePresetCost");
  if (p.cost != null && p.cost !== "") { cost.hidden = false; cost.textContent = `Custo: ${p.cost}`; }
  else cost.hidden = true;
  applyNewParams(p.params || p);
  try { localStorage.setItem("bebezao-last-style-preset", slug); } catch (e) {}
  applyingStylePreset = false;
  schedulePlan();
}

/* --- Preview vivo no monitor (aprox., sem renderizar) --- */
function previewSubtitleHtml() {
  let text = livePreviewLine || "sua legenda aqui";
  if ($("subtitleLowercase")?.checked) text = text.toLowerCase();
  const mode = $("subtitleMode")?.value || "normal";
  if (mode === "none") return "";
  const words = text.split(/\s+/).filter(Boolean);
  const maxW = Math.max(1, num("maxWordsChunk", 4));
  const esc = (t) => t.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const hl = $("highlightColor")?.value || "#ffd60a";
  let shown = words, html;
  if (mode === "kinetic") {
    shown = words.slice(0, Math.max(1, Math.min(maxW, words.length)));
    html = shown.map((w, i) => {
      const col = $("kineticColors")?.checked ? KINETIC_PALETTE[i % KINETIC_PALETTE.length]
        : (i === shown.length - 1 ? hl : "");
      return col ? `<span style="color:${col}">${esc(w)}</span>` : esc(w);
    }).join(" ");
    if ($("kineticEmoji")?.checked) html += esc(emojiFor(text));
  } else if (mode === "semantic") {
    shown = words.slice(0, maxW);
    html = shown.map((w, i) => i === shown.length - 1 ? `<span style="color:${hl}">${esc(w)}</span>` : esc(w)).join(" ");
  } else if (mode.startsWith("motion-")) {
    const unit = mode === "motion-letters" ? [...text] : words;
    const cls = mode === "motion-lines" ? "motion-line"
      : mode === "motion-elastic" ? "motion-elastic" : "motion-unit";
    html = unit.map((w, i) =>
      `<span class="${cls}" style="animation-delay:${(i * 0.09).toFixed(2)}s">${esc(w)}</span>`
    ).join(mode === "motion-letters" ? "" : " ");
  } else if (mode === "progressive") {
    shown = words.slice(0, Math.min(words.length, maxW + 2));
    html = esc(shown.join(" "));
  } else html = esc(text);
  return html;
}
function updateLivePreview() {
  const box = $("livePreview"); if (!box) return;
  const presetCfg = presetsMeta[$("presetKey")?.value];
  box.style.aspectRatio = presetCfg?.aspect === "4:5" ? "4 / 5" : "9 / 16";
  const bg = $("livePreviewBg"), txt = $("livePreviewText");
  const mx = $("manualFrameToggle")?.checked ? num("manualX", .5) : .5;
  const my = $("manualFrameToggle")?.checked ? num("manualY", .5) : .5;
  const zoom = ($("manualZoomToggle")?.checked ? num("manualZoom", 1) : 1) * ($("fxZoom")?.checked ? 1.12 : 1);
  const stretch = $("manualStretchToggle")?.checked ? num("manualStretch", 1) : 1;
  const squash = num("fxSquash") / 100;
  bg.style.transform = `translate(${(0.5 - mx) * 18}%, ${(0.5 - my) * 18}%) scale(${zoom * (1 + squash * .12)}, ${zoom * stretch * (1 - squash * .12)})`;
  const pix = num("fxPixelate", 1);
  const dark = num("fxDark") / 100;
  const presetFx = stylePresets[currentStylePreset]?.params?.effects || {};
  const dream = Number(presetFx.dream_grade || 0);
  const softBlur = Number(presetFx.blur || 0) / 2 + (presetFx.soft_lowres > 1 ? presetFx.soft_lowres * .45 : 0);
  bg.style.filter = `contrast(${1 + num("fxSharpness") / 160 + dark * .25 - dream * .10}) brightness(${1 - dark * .28 + dream * .05}) saturate(${1.15 - dark * .55 + dream * .45}) hue-rotate(${dream * 8}deg)${pix > 1 ? ` blur(${Math.min(2.4, pix * .32)}px)` : softBlur ? ` blur(${softBlur}px)` : ""}`;
  box.style.boxShadow = presetFx.light_vignette
    ? `inset 0 0 ${Math.round(45 + presetFx.light_vignette * 90)}px rgba(225,246,255,${0.35 + presetFx.light_vignette * .45})`
    : "";
  bg.classList.toggle("fx-shake", !!$("fxShake")?.checked);
  bg.classList.toggle("fx-boom", num("fxBoom") > 0);
  bg.classList.toggle("fx-jump", num("fxJump") > 0);
  $("livePreviewGrain").style.opacity = String(num("fxGrain") / 130);
  $("livePreviewFlash").style.opacity = String(num("fxFlash") / 320);
  txt.innerHTML = previewSubtitleHtml();
  txt.style.color = $("subtitleColor")?.value || "#fff";
  const pos = ALIGN_POS_MAP[selectedAlignment] || ALIGN_POS_MAP[5];
  const posPct = Math.max(5, Math.min(45, num("subtitlePosPct", 14)));
  txt.style.left = `${pos.xPct}%`;
  txt.style.top = `${pos.yMode === "top" ? posPct : pos.yMode === "bot" ? 100 - posPct : 50}%`;
  txt.style.textAlign = pos.text;
  txt.style.transform = `translate(${pos.tx}%, ${pos.ty}%) scaleY(${num("subtitleScaleY", 1.1)})`;
  txt.style.fontSize = `${Math.max(13, num("subtitleSizePct", 5.8) * 3.4)}px`;
  const fontChoice = $("subtitleFont")?.value || "sans-serif";
  txt.style.fontFamily = /\.(ttf|otf)$/i.test(fontChoice) ? '"Comic Sans MS", sans-serif' : `"${fontChoice}", sans-serif`;
  const fxOn = [];
  if (pix > 1) fxOn.push(`pixelate ${pix}x`);
  if (presetFx.soft_lowres > 1) fxOn.push("baixa resolução suave");
  if (presetFx.blur) fxOn.push("blur");
  if (presetFx.dream_grade) fxOn.push("azul/verde");
  if (presetFx.light_vignette) fxOn.push("vinheta clara");
  if (num("fxSharpness")) fxOn.push("nitidez");
  if (num("fxGrain")) fxOn.push("grão");
  if (num("fxFlash")) fxOn.push("flash");
  if (num("fxJump")) fxOn.push("salto");
  if (num("fxBoom")) fxOn.push("boom");
  if (num("fxSquash")) fxOn.push("squash");
  if ($("fxShake")?.checked) fxOn.push("shake");
  if ($("fxZoom")?.checked) fxOn.push("zoom");
  if ($("yoloCenter")?.checked) fxOn.push("YOLO centro");
  const presetName = currentStylePreset ? (stylePresets[currentStylePreset]?.name || currentStylePreset) : "Personalizado";
  $("livePreviewCap").textContent = `Preset: ${presetName} · legenda ${$("subtitleMode")?.value || "normal"}` +
    (fxOn.length ? ` · efeitos: ${fxOn.join(", ")}` : "") + " · aproximação, sem renderizar.";
  const sample = $("subPreviewSample");
  if (sample) { sample.innerHTML = previewSubtitleHtml(); sample.style.color = $("subtitleColor")?.value || "#fff"; }
}

/* --- Plano de render/cache (backend decide o custo) --- */
let planTimer = null;
function schedulePlan() { clearTimeout(planTimer); planTimer = setTimeout(refreshPlan, 600); }
async function refreshPlan() {
  try {
    const body = { audio_file: $("audioFile")?.value, srt_file: $("srtFile")?.value,
      preset_key: $("presetKey")?.value, fps: num("fpsSelect", 30), ...collectNewParams() };
    const r = await fetch("/api/render/plan", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (!r.ok) return;
    const data = await r.json();
    const badge = $("planBadge");
    badge.textContent = { cached: "pronto no cache", compose: "só legenda/card",
      full: "render completo", unavailable: "sem renderizar" }[data.plan] || data.plan || "preview";
    $("planMsg").textContent = data.message || data.cost || "";
  } catch (e) { /* backend ainda sem plano: preview segue */ }
}

/* --- Letra: parse txt/srt/lrc, tabela editável, sync/save/export --- */
function parseSrtTime(t) {
  const m = String(t).trim().match(/(?:(\d+):)?(\d{1,2}):(\d{2})[,.](\d{1,3})/);
  return m ? (+(m[1] || 0)) * 3600 + (+m[2]) * 60 + (+m[3]) + (+m[4].padEnd(3, "0")) / 1000 : 0;
}
function parseLyricsFile(name, text) {
  if (/\.srt$/i.test(name) || text.includes("-->")) {
    return text.replace(/\r/g, "").split(/\n\s*\n/).map((block) => {
      const lines = block.split("\n").filter(Boolean);
      const tl = lines.find((l) => l.includes("-->")); if (!tl) return null;
      const [a, b] = tl.split("-->");
      return { start: parseSrtTime(a), end: parseSrtTime(b),
        text: lines.filter((l) => l !== tl && !/^\d+$/.test(l.trim())).join(" ") };
    }).filter((r) => r && r.text);
  }
  if (/\.lrc$/i.test(name) || /\[\d{1,2}:\d{2}/.test(text)) {
    const rows = [];
    for (const line of text.split(/\r?\n/)) {
      const m = line.match(/\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\](.*)/);
      if (m && m[4].trim()) rows.push({ start: (+m[1]) * 60 + (+m[2]) + (+(m[3] || 0).padEnd(3, "0")) / 1000, end: 0, text: m[4].trim() });
    }
    rows.forEach((r, i) => { r.end = rows[i + 1] ? rows[i + 1].start : r.start + 3; });
    return rows;
  }
  return text.split(/\r?\n/).map((t) => t.trim()).filter(Boolean)
    .map((t, i) => ({ start: i * 3, end: i * 3 + 3, text: t }));
}
function renderSubsTable() {
  const tb = $("subsTableBody"); tb.innerHTML = "";
  subsRows.forEach((r, i) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td><input type="number" step="0.01" min="0" value="${(+r.start || 0).toFixed(2)}" aria-label="Início"></td>
      <td><input type="number" step="0.01" min="0" value="${(+r.end || 0).toFixed(2)}" aria-label="Fim"></td>
      <td><input type="text" aria-label="Texto"></td>
      <td><button type="button" class="btn btn-mini" aria-label="Remover linha">×</button></td>`;
    const [startIn, endIn, textIn] = tr.querySelectorAll("input");
    textIn.value = r.text || "";
    const sync = () => { subsRows[i] = { start: +startIn.value || 0, end: +endIn.value || 0, text: textIn.value }; };
    [startIn, endIn, textIn].forEach((inp) => inp.addEventListener("input", () => {
      sync(); livePreviewLine = textIn.value; updateLivePreview();
    }));
    tr.addEventListener("click", () => {
      tb.querySelectorAll("tr").forEach((x) => x.classList.remove("active"));
      tr.classList.add("active"); livePreviewLine = textIn.value; updateLivePreview();
    });
    tr.querySelector("button").addEventListener("click", (e) => {
      e.stopPropagation(); subsRows.splice(i, 1); renderSubsTable();
    });
    tb.appendChild(tr);
  });
}
function readSubsTable() {
  return subsRows.filter((r) => (r.text || "").trim())
    .map((r) => ({ start: +r.start || 0, end: +r.end || 0, text: r.text.trim() }));
}
function srtText(rows) {
  const fmt = (t) => { const ms = Math.round((+t || 0) * 1000);
    const p = (n, l = 2) => String(n).padStart(l, "0");
    return `${p(Math.floor(ms / 3600000))}:${p(Math.floor(ms / 60000) % 60)}:${p(Math.floor(ms / 1000) % 60)},${p(ms % 1000, 3)}`; };
  return rows.map((r, i) => `${i + 1}\n${fmt(r.start)} --> ${fmt(r.end)}\n${r.text}\n`).join("\n");
}
function initLyrics() {
  $("lyricsFile").addEventListener("change", async (e) => {
    const f = e.target.files[0]; if (!f) return;
    const text = await f.text();
    subsRows = parseLyricsFile(f.name, text);
    if (/\.txt$/i.test(f.name)) $("lyricsText").value = text;
    else $("lyricsText").value = subsRows.map((r) => r.text).join("\n");
    renderSubsTable();
    if (subsRows[0]) { livePreviewLine = subsRows[0].text; updateLivePreview(); }
    $("lyricsMsg").textContent = `${subsRows.length} linha(s) de ${f.name} na tabela.`;
    e.target.value = "";
  });
  $("btnLyricsSync").addEventListener("click", async () => {
    const lyrics = $("lyricsText").value.trim();
    if (!lyrics) { $("lyricsMsg").textContent = "Cole a letra primeiro (uma linha por verso)."; return; }
    const btn = $("btnLyricsSync"); btn.disabled = true;
    $("lyricsMsg").textContent = "Whisper ouvindo e sincronizando… (pode demorar no 1º uso)";
    try {
      const r = await fetch("/api/lyrics/sync", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ lyrics, audio_file: $("audioFile")?.value, language: $("lyricsLang").value }) });
      const data = await r.json().catch(() => ({}));
      if (!r.ok || data.error) { $("lyricsMsg").textContent = "Erro: " + (data.error || `HTTP ${r.status}`); return; }
      subsRows = (data.subtitles || data.lines || []).map((x) => ({
        start: x.start ?? x.start_time ?? 0, end: x.end ?? x.end_time ?? 0, text: x.text || "" }));
      renderSubsTable();
      if (subsRows[0]) { livePreviewLine = subsRows[0].text; updateLivePreview(); }
      $("lyricsMsg").textContent = `Sincronizado: ${data.count ?? subsRows.length} linhas na tabela. Confira e salve/exporte o .srt.`;
    } catch (err) { $("lyricsMsg").textContent = "Erro de rede ao sincronizar."; }
    finally { btn.disabled = false; }
  });
  $("btnSubsAdd").addEventListener("click", () => {
    const last = subsRows[subsRows.length - 1];
    subsRows.push({ start: last ? +last.end || 0 : 0, end: (last ? +last.end || 0 : 0) + 3, text: "" });
    renderSubsTable();
  });
  $("btnSubsSave").addEventListener("click", async () => {
    const rows = readSubsTable();
    if (!rows.length) { $("lyricsMsg").textContent = "Tabela vazia: sincronize ou adicione linhas."; return; }
    const name = $("subsFileName").value.trim() || "letra.srt";
    try {
      const r = await fetch("/api/subtitles/save", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ file: name, filename: name, subtitles: rows, srt: srtText(rows) }) });
      const data = await r.json().catch(() => ({}));
      if (!r.ok || data.error) { $("lyricsMsg").textContent = "Erro ao salvar: " + (data.error || `HTTP ${r.status}`); return; }
      savedSrtFile = data.file || data.filename || name;
      $("lyricsMsg").textContent = `Salvo: ${savedSrtFile} (${rows.length} linhas).`;
      await loadLibrary();
      if ([...$("srtFile").options].some((o) => o.value === savedSrtFile)) {
        $("srtFile").value = savedSrtFile;
        $("srtFile").dispatchEvent(new Event("change", { bubbles: true }));
      }
    } catch (err) { $("lyricsMsg").textContent = "Erro de rede ao salvar."; }
  });
  $("btnSubsExport").addEventListener("click", () => {
    const rows = readSubsTable();
    if (savedSrtFile) { window.open(`/api/subtitles/export?file=${encodeURIComponent(savedSrtFile)}`); return; }
    if (!rows.length) { $("lyricsMsg").textContent = "Nada pra exportar ainda."; return; }
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([srtText(rows)], { type: "text/plain" }));
    a.download = $("subsFileName").value.trim() || "letra.srt"; a.click();
    URL.revokeObjectURL(a.href);
    $("lyricsMsg").textContent = "Exportado direto da tabela (salve antes pra exportar pelo servidor).";
  });
}

/* --- YouTube: importar áudio/vídeo com progresso --- */
function initYoutube() {
  $("btnYtImport").addEventListener("click", async () => {
    const url = $("ytUrl").value.trim(), kind = $("ytKind").value;
    if (!url) { $("ytStatus").textContent = "Cole a URL do YouTube."; return; }
    const btn = $("btnYtImport"); btn.disabled = true;
    $("ytTrack").hidden = false; $("ytProgressBar").style.width = "5%";
    $("ytStatus").textContent = "Importando…";
    try {
      const r = await fetch("/api/youtube/import", { method: "POST",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ url, kind }) });
      const data = await r.json().catch(() => ({}));
      if (!r.ok || data.error) { $("ytStatus").textContent = "Erro: " + (data.error || `HTTP ${r.status}`); return; }
      const jobId = data.job_id || data.id;
      if (!jobId || data.status === "done") {
        $("ytProgressBar").style.width = "100%";
        $("ytStatus").textContent = `Pronto${data.file ? ": " + data.file : ""}.`;
        await loadLibrary(); return;
      }
      for (let i = 0; i < 240; i++) {
        await new Promise((res) => setTimeout(res, 1500));
        let st = null;
        for (const u of [`/api/youtube/import/status?job_id=${encodeURIComponent(jobId)}`,
                         `/api/youtube/status?job_id=${encodeURIComponent(jobId)}`]) {
          const sr = await fetch(u).catch(() => null);
          if (sr && sr.ok) { st = await sr.json().catch(() => null); break; }
        }
        if (!st) continue;
        const pct = st.progress ?? st.pct;
        if (pct != null) $("ytProgressBar").style.width = `${Math.min(100, pct)}%`;
        $("ytStatus").textContent = st.stage || st.message || st.status || "Importando…";
        if (["done", "error", "cancelled"].includes(st.status)) {
          if (st.status === "done") { $("ytProgressBar").style.width = "100%"; await loadLibrary(); }
          $("ytStatus").textContent = st.status === "done"
            ? `Pronto${st.file ? ": " + st.file : ""}.` : "Erro: " + (st.error || st.status);
          break;
        }
      }
    } catch (err) { $("ytStatus").textContent = "Erro de rede ao importar."; }
    finally { btn.disabled = false; }
  });
}

/* --- Abas Automático / Manual: fluxos separados, sem misturar controles.
   Automático = etapas + monitor de sempre. Manual = editor de timeline
   com áudio/formato/render próprios. --- */
function setMode(mode) {
  mode = mode === "manual" ? "manual" : "auto";
  document.body.dataset.mode = mode;
  $("autoView").hidden = mode !== "auto";
  $("manualView").hidden = mode !== "manual";
  document.querySelectorAll("[data-mode]").forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === mode);
    b.setAttribute("aria-selected", String(b.dataset.mode === mode));
  });
  document.querySelectorAll("[data-mode-tab]").forEach((b) =>
    b.classList.toggle("active", b.dataset.modeTab === mode));
  try { localStorage.setItem("bebezao-mode", mode); } catch (e) {}
  if (mode === "manual" && typeof proRender === "function") proRender();
  window.scrollTo({ top: 0 });
}
function initModeTabs() {
  document.querySelectorAll("[data-mode]").forEach((b) =>
    b.addEventListener("click", () => setMode(b.dataset.mode)));
  setMode(localStorage.getItem("bebezao-mode") === "manual" ? "manual" : "auto");
}

/* --- Tab bar flutuante (mobile): Automático/Manual + atalhos do Automático --- */
function initTabBar() {
  const bar = $("tabBar"); if (!bar) return;
  bar.querySelectorAll("[data-mode-tab]").forEach((b) =>
    b.addEventListener("click", () => setMode(b.dataset.modeTab)));
  bar.querySelectorAll("[data-tab]").forEach((b) =>
    b.addEventListener("click", () => {
      setMode("auto");
      $(b.dataset.tab)?.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
    }));
}

/* --- Aparência Auto/Claro/Escuro (vale p/ todos os temas) --- */
document.querySelectorAll("[data-appearance-choice]").forEach((b) =>
  b.addEventListener("click", () => saveUi({ appearance: b.dataset.appearanceChoice })));

/* --- Ligação geral: manual vira Personalizado, preview/plano vivos --- */
const STYLE_CONTROLS = ["presetKey", "fpsSelect", "framingMode", "syncMode", "subtitleMode",
  "subtitleColor", "highlightColor", "kineticColors", "kineticEmoji", "maxWordsChunk",
  "fxPixelate", "fxSharpness", "fxGrain", "fxFlash", "fxJump", "fxBoom", "fxSquash",
  "fxShake", "fxZoom", "manualX", "manualY", "manualZoom", "manualStretch", "yoloCenter",
  "subtitleFont", "subtitleSizePct", "subtitleScaleY", "subtitlePosPct", "subtitleLowercase",
  "vignetteStrength", "ctaMode"];
STYLE_CONTROLS.forEach((id) => {
  const el = $(id); if (!el) return;
  el.addEventListener("input", () => {
    if (!applyingStylePreset && currentStylePreset) {
      const base = stylePresets[currentStylePreset]?.name || currentStylePreset;
      currentStylePreset = ""; $("stylePresetSelect").value = "";
      $("stylePresetDesc").textContent = `Personalizado (base: ${base}).`;
      $("stylePresetCost").hidden = true;
      if (typeof syncIosSelects === "function") syncIosSelects();
    }
    syncRangeVals(); updateLivePreview(); schedulePlan();
  });
});
document.querySelectorAll(".manual-toggle").forEach((t) =>
  t.addEventListener("change", () => { syncManualToggles(); updateLivePreview(); schedulePlan(); }));
document.querySelectorAll("#subPosGrid .pos-cell").forEach((c) =>
  c.addEventListener("click", () => setTimeout(updateLivePreview, 0)));
$("stylePresetSelect").addEventListener("change", (e) => {
  if (e.target.value) applyStylePreset(e.target.value);
  else { currentStylePreset = ""; $("stylePresetDesc").textContent = "Ajustes manuais."; $("stylePresetCost").hidden = true; }
});
syncManualToggles(); syncRangeVals();
initLyrics(); initYoutube(); initTabBar();
loadStylePresets();
setTimeout(() => { updateLivePreview(); schedulePlan(); }, 800);

/* ===== Manual: editor de timeline (V1, legenda, zoom keyframes, SFX) =====
   Aba separada do Automático: controles, áudio/formato e render próprios;
   nada daqui entra no payload do Automático. Estado local + localStorage;
   payload vai em pro_timeline e o backend valida/clampa
   (scripts/pro_timeline.py). Preview: clipe sob o playhead (vídeo ou
   frame do bruto via /api/pro/thumb) + legenda ativa + zoom interpolado. */
const PRO_KEY = "bebezao-pro-timeline";
const PRO_PROJECT_KEY = "bebezao-pro-project";
let proState = { enabled: false, video_clips: [], captions: [], zoom_keyframes: [], sfx: [] };
let proProject = null; // {params, source, generated_at} do Automático
let proSel = null; // {kind: video|caption|zoom|sfx, index}
let proPlayhead = 0;
let proPlaying = false;
let proPlayRaf = null;
let proPlayStartedAt = 0;
let proPlayStartedFrom = 0;
let proPreviewClipKey = "";

function proLoad() {
  try {
    const saved = JSON.parse(localStorage.getItem(PRO_KEY) || "null");
    if (saved && typeof saved === "object") proState = { ...proState, ...saved };
    const project = JSON.parse(localStorage.getItem(PRO_PROJECT_KEY) || "null");
    if (project && typeof project === "object" && project.params) proProject = project;
  } catch (e) { /* estado novo */ }
}
function proSaveProject() {
  try {
    if (proProject) localStorage.setItem(PRO_PROJECT_KEY, JSON.stringify(proProject));
    else localStorage.removeItem(PRO_PROJECT_KEY);
  } catch (e) {}
}
function proSyncManualFields() {
  const params = proProject?.params;
  if (!params) return;
  if ($("manualAudio") && params.audio_file) $("manualAudio").value = params.audio_file;
  if ($("manualProject")) $("manualProject").value = params.project_name || "";
  if ($("manualPreset") && params.preset_key) $("manualPreset").value = params.preset_key;
  if ($("manualFps") && params.fps) $("manualFps").value = String(params.fps);
}
function proSave() {
  try { localStorage.setItem(PRO_KEY, JSON.stringify(proState)); } catch (e) {}
}
function proContentDuration() {
  let end = 0;
  for (const c of proState.video_clips) end = Math.max(end, c.start + c.duration);
  for (const c of proState.captions) end = Math.max(end, c.end);
  for (const s of proState.sfx) end = Math.max(end, s.start + s.duration);
  for (const k of proState.zoom_keyframes) end = Math.max(end, k.time);
  return end;
}
function proDuration() { // largura da régua (conteúdo + respiro)
  return Math.max(10, Math.ceil(proContentDuration() + 2));
}
function proThumbUrl(source, t) {
  return `/api/pro/thumb?source=${encodeURIComponent(source)}&t=${Math.max(0, t).toFixed(1)}`;
}
function proPx() { return Number($("proPxPerSec")?.value) || 48; }
function proFmt(t) {
  const m = Math.floor(t / 60), s = t - m * 60;
  return `${String(m).padStart(2, "0")}:${s.toFixed(1).padStart(4, "0")}`;
}
function proZoomAt(t) {
  const kfs = [...proState.zoom_keyframes].sort((a, b) => a.time - b.time);
  if (!kfs.length) return 1;
  if (t <= kfs[0].time) return kfs[0].value;
  for (let i = 0; i < kfs.length - 1; i++) {
    const a = kfs[i], b = kfs[i + 1];
    if (t < b.time) {
      if (a.easing === "step") return a.value;
      const u = Math.min(1, Math.max(0, (t - a.time) / Math.max(0.001, b.time - a.time)));
      const e = a.easing === "ease_in_out" ? 0.5 * (1 - Math.cos(Math.PI * u)) : u;
      return a.value + (b.value - a.value) * e;
    }
  }
  return kfs[kfs.length - 1].value;
}
function proPayload() {
  // Só a aba Manual renderiza timeline; no Automático ela nem entra.
  if (document.body.dataset.mode !== "manual") return null;
  if (!proState.video_clips.length) return null;
  const out = JSON.parse(JSON.stringify(proState));
  out.enabled = true;
  return out;
}
function proOnLibrary(data) {
  if ($("proRawSelect")) setSelectOptions($("proRawSelect"), data.raw_videos || [],
    (data.raw_videos || []).length ? null : "(nenhum bruto)");
  if ($("proSfxSelect")) setSelectOptions($("proSfxSelect"), data.audios || [],
    (data.audios || []).length ? null : "(nenhum áudio em musicas/)");
  if ($("manualAudio")) setSelectOptions($("manualAudio"), data.audios || [],
    (data.audios || []).length ? null : "(nenhum áudio em musicas/)");
  if ($("manualPreset") && data.presets) setSelectOptions($("manualPreset"),
    Object.entries(data.presets).map(([value, cfg]) => ({ value, label: cfg.label })));
  proSyncManualFields();
  if (typeof syncIosSelects === "function") syncIosSelects();
}

function proClipEl(kind, item, index, label) {
  const el = document.createElement("div");
  el.className = `pro-clip pro-clip-${kind}` +
    (proSel && proSel.kind === kind && proSel.index === index ? " selected" : "");
  const start = kind === "zoom" ? item.time : item.start;
  const dur = kind === "caption" ? item.end - item.start
    : kind === "zoom" ? 0 : item.duration;
  el.style.left = `${start * proPx()}px`;
  if (kind === "zoom") {
    el.title = `zoom ${item.value}x em ${proFmt(item.time)}`;
    el.innerHTML = "<span>◆</span>";
  } else {
    el.style.width = `${Math.max(18, dur * proPx())}px`;
    el.innerHTML = `<span class="pro-clip-label"></span>` +
      (kind === "video" ? `<span class="pro-clip-dur">${dur.toFixed(1)}s · ${item.speed}x</span>` : "") +
      `<span class="pro-trim" title="Arraste p/ ajustar a duração"></span>`;
    el.querySelector(".pro-clip-label").textContent = label;
    if (kind === "video" && item.source) {
      el.style.backgroundImage =
        `linear-gradient(rgba(38,58,78,.55),rgba(38,58,78,.55)),url("${proThumbUrl(item.source, item.source_start || 0)}")`;
    }
    el.title = `${label} · ${proFmt(start)} +${dur.toFixed(1)}s`;
  }
  el.dataset.kind = kind;
  el.dataset.index = String(index);
  el.addEventListener("pointerdown", (ev) => proDragStart(ev, kind, index, el));
  return el;
}

function proRender() {
  if (!$("proTimeline")) return;
  const dur = proDuration();
  const width = Math.max(320, dur * proPx());
  const labelW = document.querySelector(".pro-track-label")?.offsetWidth || 118;
  $("proTimeline").style.width = `${width + labelW}px`;
  $("proTimeline").style.setProperty("--pro-px", `${proPx()}px`);
  if ($("proSummary")) $("proSummary").textContent =
    `${proState.video_clips.length} clipes · ${proState.captions.length} legendas · ` +
    `${proState.zoom_keyframes.length} keyframes · ${proState.sfx.length} SFX · ${proContentDuration().toFixed(1)}s`;
  const ruler = $("proRuler");
  ruler.innerHTML = "";
  ruler.style.width = `${width}px`;
  const step = proPx() >= 80 ? 1 : proPx() >= 36 ? 2 : 5;
  for (let t = 0; t <= dur; t += step) {
    const tick = document.createElement("span");
    tick.className = "pro-tick";
    tick.style.left = `${t * proPx()}px`;
    tick.textContent = proFmt(t);
    ruler.appendChild(tick);
  }
  const lanes = {
    video: $("proLaneVideo"), caption: $("proLaneCaption"),
    zoom: $("proLaneZoom"), sfx: $("proLaneSfx"),
  };
  for (const lane of Object.values(lanes)) {
    lane.innerHTML = "";
    lane.style.width = `${width}px`;
  }
  proState.video_clips.forEach((c, i) =>
    lanes.video.appendChild(proClipEl("video", c, i, c.label || c.source)));
  proState.captions.forEach((c, i) =>
    lanes.caption.appendChild(proClipEl("caption", c, i, c.text)));
  proState.zoom_keyframes.forEach((k, i) =>
    lanes.zoom.appendChild(proClipEl("zoom", k, i, `${k.value}x`)));
  proState.sfx.forEach((s, i) =>
    lanes.sfx.appendChild(proClipEl("sfx", s, i, s.label || s.source)));
  proRenderInspector();
  proSyncPreview();
  proSave();
}

function proItem(kind, index) {
  return { video: proState.video_clips, caption: proState.captions,
           zoom: proState.zoom_keyframes, sfx: proState.sfx }[kind]?.[index];
}

function proRenderInspector() {
  const item = proSel ? proItem(proSel.kind, proSel.index) : null;
  $("proInspectorEmpty").hidden = !!item;
  $("proInspectorFields").hidden = !item;
  if (!item) return;
  const kind = proSel.kind;
  document.querySelectorAll("[data-insp]").forEach((el) => {
    el.hidden = el.dataset.insp !== kind;
  });
  $("proInspLabel").value = kind === "caption" ? item.text
    : kind === "zoom" ? `zoom ${item.value}x` : (item.label || item.source || "");
  $("proInspLabel").disabled = kind === "zoom";
  $("proInspStart").value = kind === "zoom" ? item.time : item.start;
  $("proInspDuration").value = kind === "caption" ? (item.end - item.start).toFixed(2)
    : kind === "zoom" ? 0 : item.duration;
  $("proInspDuration").disabled = kind === "zoom";
  if (kind === "video") {
    $("proInspSourceStart").value = item.source_start;
    $("proInspSpeed").value = item.speed;
  }
  if (kind === "zoom") {
    $("proInspZoom").value = item.value;
    $("proInspEasing").value = item.easing || "linear";
  }
  if (kind === "sfx") $("proInspVolume").value = item.volume;
}

function proSnapTime(t, excludeKind, excludeIndex) {
  if (!$("proSnap")?.checked) return Math.max(0, t);
  const points = [0, proPlayhead];
  proState.video_clips.forEach((c, i) => {
    if (excludeKind === "video" && i === excludeIndex) return;
    points.push(c.start, c.start + c.duration);
  });
  proState.captions.forEach((c) => points.push(c.start, c.end));
  proState.sfx.forEach((s) => points.push(s.start, s.start + s.duration));
  let best = t, bestDist = 8 / proPx();
  for (const p of points) {
    if (Math.abs(p - t) < bestDist) { best = p; bestDist = Math.abs(p - t); }
  }
  return Math.max(0, Math.round(best * 100) / 100);
}

function proDragStart(ev, kind, index, el) {
  ev.preventDefault();
  proSel = { kind, index };
  const item = proItem(kind, index);
  if (!item) return;
  const trimming = ev.target.classList.contains("pro-trim");
  const startX = ev.clientX;
  const origStart = kind === "zoom" ? item.time : item.start;
  const origDur = kind === "caption" ? item.end - item.start
    : kind === "zoom" ? 0 : item.duration;
  const move = (e) => {
    const dt = (e.clientX - startX) / proPx();
    if (trimming && kind !== "zoom") {
      const dur = Math.max(0.1, Math.round((origDur + dt) * 100) / 100);
      if (kind === "caption") item.end = item.start + dur;
      else item.duration = dur;
    } else {
      const t = proSnapTime(origStart + dt, kind, index);
      if (kind === "zoom") item.time = t;
      else if (kind === "caption") { const d = item.end - item.start; item.start = t; item.end = t + d; }
      else item.start = t;
    }
    proRender();
  };
  const up = () => {
    window.removeEventListener("pointermove", move);
    window.removeEventListener("pointerup", up);
    proSortAll();
    proRender();
  };
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", up);
  proRender();
}

function proSortAll() {
  const selItem = proSel ? proItem(proSel.kind, proSel.index) : null;
  proState.video_clips.sort((a, b) => a.start - b.start);
  proState.captions.sort((a, b) => a.start - b.start);
  proState.zoom_keyframes.sort((a, b) => a.time - b.time);
  proState.sfx.sort((a, b) => a.start - b.start);
  if (selItem && proSel) {
    const list = { video: proState.video_clips, caption: proState.captions,
                   zoom: proState.zoom_keyframes, sfx: proState.sfx }[proSel.kind];
    proSel.index = list.indexOf(selItem);
  }
}

function proSyncPreview() {
  const dur = proDuration();
  proPlayhead = Math.max(0, Math.min(dur, proPlayhead));
  const playhead = $("proPlayhead");
  const labelW = document.querySelector(".pro-track-label")?.offsetWidth || 92;
  if (playhead) playhead.style.left = `${labelW + proPlayhead * proPx()}px`;
  if ($("proTime")) $("proTime").textContent = `${proFmt(proPlayhead)} / ${proFmt(proContentDuration())}`;
  const zoom = proZoomAt(proPlayhead);
  if ($("proZoomReadout")) $("proZoomReadout").textContent = `zoom ${zoom.toFixed(2)}x`;
  const cap = proState.captions.find((c) => proPlayhead >= c.start && proPlayhead < c.end);
  const capEl = $("proPreviewCaption");
  if (capEl) {
    capEl.hidden = !cap;
    capEl.textContent = cap ? cap.text : "";
  }
  const video = $("proPreview");
  if (!video) return;
  video.style.transform = `scale(${zoom})`;
  const poster = $("proPreviewPoster");
  if (poster) poster.style.transform = `scale(${zoom})`;
  const clip = proState.video_clips.find(
    (c) => proPlayhead >= c.start && proPlayhead < c.start + c.duration);
  const empty = $("proPreviewEmpty");
  if (empty) {
    empty.hidden = !!clip;
    empty.textContent = proState.video_clips.length
      ? "Sem clipe no playhead (buraco vira preto no render)."
      : "Timeline vazia — adicione um clipe na barra abaixo.";
  }
  if (!clip) {
    if (proPreviewClipKey !== "") { video.pause(); video.removeAttribute("src"); video.load(); }
    if (poster) { poster.hidden = true; poster.removeAttribute("src"); }
    proPreviewClipKey = "";
    return;
  }
  // Frame do bruto por baixo do vídeo: se o navegador não tiver o codec
  // (ex.: WebKitGTK sem H.264), o preview mostra o frame em vez de preto.
  if (poster) {
    const wantPoster = proThumbUrl(clip.source,
      clip.source_start + (proPlayhead - clip.start) * clip.speed);
    if (poster.dataset.src !== wantPoster) {
      poster.dataset.src = wantPoster;
      poster.src = wantPoster;
    }
    poster.hidden = video.readyState >= 2 && video.videoWidth > 0 && !video.error;
  }
  const key = `${clip.source}@${clip.start}`;
  const wantTime = clip.source_start + (proPlayhead - clip.start) * clip.speed;
  if (key !== proPreviewClipKey) {
    proPreviewClipKey = key;
    video.src = `/brutos/${clip.source.split("/").map(encodeURIComponent).join("/")}`;
    video.playbackRate = clip.speed;
    const seek = () => { try { video.currentTime = wantTime; } catch (e) {} };
    video.addEventListener("loadedmetadata", seek, { once: true });
    video.addEventListener("canplay", seek, { once: true });
  } else if (!proPlaying && Math.abs(video.currentTime - wantTime) > 0.25) {
    video.currentTime = wantTime;
  }
  if (proPlaying && video.paused) video.play().catch(() => {});
  if (!proPlaying && !video.paused) video.pause();
}

function proSetPlaying(on) {
  proPlaying = on;
  $("proPlay").textContent = on ? "⏸" : "▶";
  if (on) {
    if (proPlayhead >= proContentDuration() - 0.05) proPlayhead = 0;
    proPlayStartedAt = performance.now();
    proPlayStartedFrom = proPlayhead;
    const tick = () => {
      if (!proPlaying) return;
      proPlayhead = proPlayStartedFrom + (performance.now() - proPlayStartedAt) / 1000;
      if (proPlayhead >= proContentDuration()) { proPlayhead = proContentDuration(); proSetPlaying(false); }
      proSyncPreview();
      if (proPlaying) proPlayRaf = requestAnimationFrame(tick);
    };
    proPlayRaf = requestAnimationFrame(tick);
  } else if (proPlayRaf) {
    cancelAnimationFrame(proPlayRaf);
  }
  proSyncPreview();
}

async function proRefreshQueue() {
  const list = $("proQueueList");
  if (!list) return;
  try {
    const data = await (await fetch("/api/render/queue")).json();
    const jobs = data.jobs || [];
    if (!jobs.length) {
      list.innerHTML = '<li class="pro-queue-empty">Fila vazia. Um render por vez; o resto espera aqui.</li>';
      return;
    }
    list.innerHTML = "";
    for (const job of jobs) {
      const li = document.createElement("li");
      const label = job.status === "queued" || job.queue_position > 0
        ? `fila #${job.queue_position}` : job.status;
      li.innerHTML = `<span><b></b> <small></small></span>`;
      li.querySelector("b").textContent = job.project_name || job.job_id;
      li.querySelector("small").textContent =
        `${label} · ${job.stage || ""} · ${Math.round(job.progress || 0)}%` +
        (job.error ? ` · ${job.error}` : "");
      if (job.output_url) {
        const btn = document.createElement("button");
        btn.type = "button"; btn.className = "pro-btn"; btn.textContent = "Ver";
        btn.onclick = () => window.open(job.output_url, "_blank");
        li.appendChild(btn);
      }
      if (["queued", "running"].includes(job.status) || job.queue_position > 0) {
        const btn = document.createElement("button");
        btn.type = "button"; btn.className = "pro-btn"; btn.textContent = "Cancelar";
        btn.onclick = async () => {
          await fetch(`/api/jobs/${job.job_id}/cancel`, { method: "POST" });
          proRefreshQueue();
        };
        li.appendChild(btn);
      }
      list.appendChild(li);
    }
  } catch (e) { /* server fora: mantem lista */ }
}

function initPro() {
  if (!$("proSection")) return;
  proLoad();
  $("proPxPerSec").addEventListener("input", proRender);
  const jumpClip = (dir) => {
    const starts = proState.video_clips.map((c) => c.start).sort((x, y) => x - y);
    const target = dir > 0
      ? starts.find((t) => t > proPlayhead + 0.01)
      : [...starts].reverse().find((t) => t < proPlayhead - 0.01);
    proPlayhead = target != null ? target : (dir > 0 ? proContentDuration() : 0);
    proSyncPreview();
  };
  $("proPrev").onclick = () => jumpClip(-1);
  $("proNext").onclick = () => jumpClip(1);
  $("proPlay").onclick = () => proSetPlaying(!proPlaying);
  $("proStop").onclick = () => { proSetPlaying(false); proPlayhead = 0; proSyncPreview(); };
  $("proRuler").addEventListener("pointerdown", (ev) => {
    const rect = $("proRuler").getBoundingClientRect();
    proPlayhead = Math.max(0, (ev.clientX - rect.left) / proPx());
    proSyncPreview();
  });
  const endOfVideo = () => proState.video_clips.reduce(
    (m, c) => Math.max(m, c.start + c.duration), 0);
  $("proAddClip").onclick = () => {
    const source = $("proRawSelect").value;
    if (!source) { $("proMsg").textContent = "Envie um vídeo bruto primeiro."; return; }
    proState.video_clips.push({
      source, start: Math.round(endOfVideo() * 100) / 100, duration: 3,
      source_start: 0, speed: 1, label: source.split("/").pop(),
    });
    proSel = { kind: "video", index: proState.video_clips.length - 1 };
    proRender();
  };
  $("proAutoCuts").onclick = () => {
    const pool = $("proRawSelect").value ? [$("proRawSelect").value] : [];
    if (!pool.length) { $("proMsg").textContent = "Envie um vídeo bruto primeiro."; return; }
    const total = Math.max(3, Number($("proAutoTotal").value) || 20);
    const cut = Math.max(0.3, Number($("proAutoCut").value) || 0.9);
    proState.video_clips = [];
    let t = 0, i = 0;
    while (t < total - 0.01) {
      const dur = Math.min(cut, total - t);
      const source = pool[i % pool.length];
      proState.video_clips.push({
        source, start: Math.round(t * 100) / 100, duration: Math.round(dur * 100) / 100,
        source_start: Math.round((i * cut) % 20 * 100) / 100, speed: 1,
        label: source.split("/").pop(),
      });
      t += dur; i++;
    }
    $("proMsg").textContent = `${proState.video_clips.length} cortes gerados — arraste/ajuste na mão.`;
    proRender();
  };
  $("proAddCaption").onclick = () => {
    proState.captions.push({
      start: Math.round(proPlayhead * 100) / 100,
      end: Math.round((proPlayhead + 2) * 100) / 100, text: "nova legenda",
    });
    proSel = { kind: "caption", index: proState.captions.length - 1 };
    proSortAll(); proRender();
  };
  $("proAddKeyframe").onclick = () => {
    proState.zoom_keyframes.push({
      time: Math.round(proPlayhead * 100) / 100,
      value: Math.round(proZoomAt(proPlayhead) * 100) / 100 || 1.2,
      easing: "linear",
    });
    if (proState.zoom_keyframes.length === 1) proState.zoom_keyframes[0].value = 1.2;
    proSortAll();
    proSel = { kind: "zoom", index: proState.zoom_keyframes.length - 1 };
    proRender();
  };
  $("proAddSfx").onclick = () => {
    const source = $("proSfxSelect").value;
    if (!source) { $("proMsg").textContent = "Envie um áudio (SFX) em musicas/ primeiro."; return; }
    proState.sfx.push({
      source, start: Math.round(proPlayhead * 100) / 100, duration: 1,
      volume: 0.8, label: source.split("/").pop(),
    });
    proSel = { kind: "sfx", index: proState.sfx.length - 1 };
    proRender();
  };
  $("proSplit").onclick = () => {
    const idx = proState.video_clips.findIndex(
      (c) => proPlayhead > c.start + 0.05 && proPlayhead < c.start + c.duration - 0.05);
    if (idx < 0) { $("proMsg").textContent = "Playhead não está dentro de um clipe."; return; }
    const clip = proState.video_clips[idx];
    const leftDur = Math.round((proPlayhead - clip.start) * 100) / 100;
    const right = {
      ...clip,
      start: Math.round(proPlayhead * 100) / 100,
      duration: Math.round((clip.duration - leftDur) * 100) / 100,
      source_start: Math.round((clip.source_start + leftDur * clip.speed) * 100) / 100,
    };
    clip.duration = leftDur;
    proState.video_clips.splice(idx + 1, 0, right);
    proSel = { kind: "video", index: idx + 1 };
    proRender();
  };
  $("proDuplicate").onclick = () => {
    if (!proSel) return;
    const item = proItem(proSel.kind, proSel.index);
    if (!item) return;
    const copy = JSON.parse(JSON.stringify(item));
    if (proSel.kind === "zoom") copy.time += 1;
    else if (proSel.kind === "caption") { const d = copy.end - copy.start; copy.start = copy.end; copy.end = copy.start + d; }
    else copy.start += copy.duration;
    ({ video: proState.video_clips, caption: proState.captions,
       zoom: proState.zoom_keyframes, sfx: proState.sfx })[proSel.kind].push(copy);
    proSortAll(); proRender();
  };
  $("proDelete").onclick = () => {
    if (!proSel) return;
    ({ video: proState.video_clips, caption: proState.captions,
       zoom: proState.zoom_keyframes, sfx: proState.sfx })[proSel.kind]
      .splice(proSel.index, 1);
    proSel = null;
    proRender();
  };
  const insp = (id, apply) => $(id).addEventListener("input", (e) => {
    if (!proSel) return;
    const item = proItem(proSel.kind, proSel.index);
    if (item) { apply(item, e.target); proSortAll(); proRender(); }
  });
  insp("proInspLabel", (item, el) => {
    if (proSel.kind === "caption") item.text = el.value;
    else item.label = el.value;
  });
  insp("proInspStart", (item, el) => {
    const t = Math.max(0, Number(el.value) || 0);
    if (proSel.kind === "zoom") item.time = t;
    else if (proSel.kind === "caption") { const d = item.end - item.start; item.start = t; item.end = t + d; }
    else item.start = t;
  });
  insp("proInspDuration", (item, el) => {
    const d = Math.max(0.1, Number(el.value) || 0.1);
    if (proSel.kind === "caption") item.end = item.start + d;
    else if (proSel.kind !== "zoom") item.duration = d;
  });
  insp("proInspSourceStart", (item, el) => { item.source_start = Math.max(0, Number(el.value) || 0); });
  insp("proInspSpeed", (item, el) => { item.speed = Math.min(4, Math.max(0.25, Number(el.value) || 1)); });
  insp("proInspZoom", (item, el) => { item.value = Math.min(3, Math.max(1, Number(el.value) || 1)); });
  insp("proInspEasing", (item, el) => { item.easing = el.value; });
  insp("proInspVolume", (item, el) => { item.volume = Math.min(2, Math.max(0, Number(el.value) || 0)); });
  $("proEnqueue").onclick = async () => {
    const pro = proPayload();
    if (!pro) { $("proMsg").textContent = "Adicione pelo menos um clipe na V1."; return; }
    const payload = {
      ...(proProject?.params || {}),
      audio_file: $("manualAudio").value,
      project_name: $("manualProject").value || "manual",
      preset_key: $("manualPreset").value || undefined,
      fps: Number($("manualFps").value) || 30,
      audio_start: proProject?.params?.audio_start ?? 0,
      target_duration: Math.max(3, proContentDuration()),
      raw_videos: [...new Set(proState.video_clips.map((c) => c.source))],
      pro_timeline: pro,
    };
    if (!payload.audio_file) { $("proMsg").textContent = "Escolha o áudio no topo do Manual."; return; }
    const res = await fetch("/api/render", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    $("proMsg").textContent = res.ok
      ? `Na fila: ${payload.project_name || "render"} (posição ${data.queue_position || 1}).`
      : `Erro: ${data.error || "falha ao enfileirar"}`;
    proRefreshQueue();
  };
  document.addEventListener("keydown", (e) => {
    if (document.body.dataset.mode !== "manual") return;
    if (/INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || "")) return;
    if (e.code === "Space") { e.preventDefault(); proSetPlaying(!proPlaying); }
    else if (e.key === "Delete" || e.key === "Backspace") { if (proSel) $("proDelete").click(); }
    else if (e.key === "s" || e.key === "S") $("proSplit").click();
    else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault();
      const step = (e.shiftKey ? 1 : 0.1) * (e.key === "ArrowRight" ? 1 : -1);
      proPlayhead = Math.max(0, Math.min(proContentDuration(), proPlayhead + step));
      proSyncPreview();
    }
    else if (e.key === "Home") { proPlayhead = 0; proSyncPreview(); }
  });
  // Preview: vídeo sem codec/erro -> fica o frame (poster) por baixo.
  const pv = $("proPreview");
  const syncPoster = () => {
    const poster = $("proPreviewPoster");
    if (poster && poster.src) {
      poster.hidden = pv.readyState >= 2 && pv.videoWidth > 0 && !pv.error;
    }
  };
  pv.addEventListener("loadeddata", syncPoster);
  pv.addEventListener("canplay", syncPoster);
  pv.addEventListener("error", syncPoster, true);
  const syncProjectField = (id, key, cast) => {
    $(id)?.addEventListener("change", () => {
      if (!proProject?.params) return;
      proProject.params[key] = cast ? cast($(id).value) : $(id).value;
      proSaveProject();
    });
  };
  syncProjectField("manualAudio", "audio_file");
  syncProjectField("manualProject", "project_name");
  syncProjectField("manualPreset", "preset_key");
  syncProjectField("manualFps", "fps", Number);
  $("btnBackAuto")?.addEventListener("click", () => setMode("auto"));
  $("btnOpenManual")?.addEventListener("click", async () => {
    const btn = $("btnOpenManual");
    if (proState.video_clips.length && !confirm(
      "Substituir a timeline atual do Manual pelo projeto gerado " +
      "destes parâmetros do Automático?")) return;
    const params = collectRenderPayload();
    delete params.pro_timeline;
    btn.disabled = true;
    const label = btn.textContent;
    btn.textContent = "Gerando projeto…";
    try {
      const res = await fetch("/api/project/from-auto", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ params }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "falha ao gerar o projeto");
      proState = { ...data.pro_timeline, enabled: true };
      proProject = { params: data.params, source: "auto",
                     generated_at: new Date().toISOString() };
      proSel = null;
      proPlayhead = 0;
      proSave();
      proSaveProject();
      proSyncManualFields();
      setMode("manual");
      const s = data.summary || {};
      $("proMsg").textContent =
        `Projeto do Automático: ${s.video_clips || 0} clipes · ` +
        `${s.captions || 0} legendas · ${s.zoom_keyframes || 0} keyframes · ` +
        `${s.sfx || 0} SFX — edite e renderize, ou volte sem perder nada.` +
        ((data.warnings || []).length ? " " + data.warnings.join(" ") : "");
      proRender();
    } catch (err) {
      $("logBox").textContent = `Erro ao gerar projeto p/ o Manual: ${err.message}`;
    } finally {
      btn.disabled = false;
      btn.textContent = label;
    }
  });
  proRender();
  proRefreshQueue();
  setInterval(proRefreshQueue, 3000);
}
initPro();
initModeTabs(); // depois do Manual existir (proRender)
