const $ = (id) => document.getElementById(id);

let currentJobId = null;
let evtSource = null;
let presetsMeta = {};
let userPresets = {};
let selectedAlignment = 5;
let animeRafId = null;
let animePreviewDirIdx = 0;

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

  $("diskBadge").textContent = `E:\\ livre: ${data.disk_free_gb} GB | CPUs: ${data.cpu_count}`;
  if (!$("threadsInput").dataset.touched) {
    $("threadsInput").value = data.default_threads;
  }

  presetsMeta = data.presets || {};
  userPresets = data.user_presets || {};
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
    rawList.innerHTML = '<span class="muted">Coloque videos em E:\\BebezaoCUTS\\brutos\\ ou envie acima.</span>';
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
  $("btnClearCache").onclick = async () => {
    await fetch("/api/clear-cache", { method: "POST" });
    $("logBox").textContent += "\n[OK] Cache e temp limpos em E:\\BebezaoCUTS.";
  };
  $("btnProfileP2").onclick = () => applyProfile("p2");
  $("btnProfileP1").onclick = () => applyProfile("p1");
function collectFormSettings() {
  return {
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
  };
}

function applyUserPreset(name) {
  const s = userPresets[name];
  if (!s) return;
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
}

  $("btnProfileAnime").onclick = () => applyProfile("anime");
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
      $("logBox").textContent += `\n[OK] Preset "${clean}" salvo em E:\\BebezaoCUTS\\presets.json.`;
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
    const rawVideos = [...$("rawVideosList").querySelectorAll("input:checked")].map((cb) => cb.value);
    const payload = {
      audio_file: $("audioFile").value,
      srt_file: $("srtFile").value,
      kick_file: $("kickFile").value,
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
    };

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
