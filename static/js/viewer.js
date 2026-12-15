'use strict';

const sheetFrame = document.getElementById('sheetFrame');
const stage = document.getElementById('stage');

const bgImg = document.getElementById('bg');
const ink = document.getElementById('ink');
const overlay = document.getElementById('overlay');
const examAudio = document.getElementById('examAudio');

const clockBar = document.getElementById('clockBar');
const timePad = document.getElementById('timePad');

const btnPrintStarted = document.getElementById('btnPrintStarted');
const btnPrintFinished = document.getElementById('btnPrintFinished');
const btnExamFinished = document.getElementById('btnExamFinished');
const btnListeningFinished = document.getElementById('btnListeningFinished');

const btnExtraPrint = document.getElementById('btnExtraPrint');
const btnTechSpec = document.getElementById('btnTechSpec');
const btnHeadPpeGek = document.getElementById('btnHeadPpeGek');

const statusToast = document.getElementById('statusToast');

const btnFullscreen = document.getElementById('btnFullscreen');
const btnToolPen = document.getElementById('btnToolPen');
const btnToolEraser = document.getElementById('btnToolEraser');

let template = null;
let fields = [];
let imgW = 2067;
let imgH = 1070;
let activeTool = 'pen';
let serverOffset = 0;


/* =========================
   helpers
========================= */
async function fetchJSON(url) {
  const r = await fetch(url, { cache: 'no-store' });
  if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`);
  return await r.json();
}

function waitImageLoaded(imgEl) {
  return new Promise((resolve, reject) => {
    if (imgEl.complete && imgEl.naturalWidth) return resolve();
    imgEl.onload = () => resolve();
    imgEl.onerror = () => reject(new Error('Не удалось загрузить изображение: ' + imgEl.src));
  });
}

function clamp(v, a, b) {
  return Math.max(a, Math.min(b, v));
}

function cssVar(name, fallback) {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}

function getPenPx() {
  const raw = cssVar('--side-pad-pen', '6px');
  const n = parseFloat(raw);
  return Number.isFinite(n) ? n : 6;
}

function getEraserPx() {
  const raw = cssVar('--side-pad-eraser', '18px');
  const n = parseFloat(raw);
  return Number.isFinite(n) ? n : 18;
}

/* =========================
   tool buttons
========================= */
function setActiveTool(tool) {
  activeTool = tool === 'eraser' ? 'eraser' : 'pen';
  btnToolPen?.classList.toggle('is-active', activeTool === 'pen');
  btnToolEraser?.classList.toggle('is-active', activeTool === 'eraser');
}

function bindToolButtons() {
  btnToolPen?.addEventListener('click', () => setActiveTool('pen'));
  btnToolEraser?.addEventListener('click', () => setActiveTool('eraser'));
  setActiveTool('pen');
}

/* =========================
   clock
========================= */
function formatClock() {
  const d = new Date(Date.now() + serverOffset);
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  return `${hh}:${mm}`;
}

function tickClock() {
  if (clockBar) clockBar.textContent = formatClock();
}

/* =========================
   stage fit
========================= */
function getFrameInnerBox() {
  const rect = sheetFrame.getBoundingClientRect();
  const cs = getComputedStyle(sheetFrame);

  const padL = parseFloat(cs.paddingLeft) || 0;
  const padR = parseFloat(cs.paddingRight) || 0;
  const padT = parseFloat(cs.paddingTop) || 0;
  const padB = parseFloat(cs.paddingBottom) || 0;

  return {
    innerW: Math.max(100, rect.width - padL - padR),
    innerH: Math.max(100, rect.height - padT - padB),
  };
}

function fitStageToFrame() {
  if (!sheetFrame || !stage) return;

  const { innerW, innerH } = getFrameInnerBox();

  const scale = Math.min(innerW / imgW, innerH / imgH);
  const stageW = imgW * scale;
  const stageH = imgH * scale;

  const tx = Math.round((innerW - stageW) / 2);
  const ty = Math.round((innerH - stageH) / 2);

  stage.style.transform = `translate(${tx}px, ${ty}px) scale(${scale})`;
}

function setStageSize() {
  ink.width = imgW;
  ink.height = imgH;
  overlay.style.width = imgW + 'px';
  overlay.style.height = imgH + 'px';
  bgImg.style.width = imgW + 'px';
  bgImg.style.height = imgH + 'px';
  fitStageToFrame();
}

/* =========================
   template normalize
========================= */
function normalizeTemplate(t) {
  if (!t || typeof t !== 'object') t = {};
  if (!Array.isArray(t.fields)) t.fields = [];
  if (!t.image) t.image = 'main.png';

  for (const f of t.fields) {
    if (!f || typeof f !== 'object') continue;
    if (!f.id) f.id = 'field_' + Math.random().toString(16).slice(2, 8);
    if (!f.label) f.label = f.id;

    if (!f.type) {
      if (f.kind === 'draw' || f.draw_allowed === true) f.type = 'draw';
      else f.type = 'grid';
    }

    f.x1 = clamp(Number(f.x1 ?? 0.1), 0, 1);
    f.y1 = clamp(Number(f.y1 ?? 0.1), 0, 1);
    f.x2 = clamp(Number(f.x2 ?? 0.2), 0, 1);
    f.y2 = clamp(Number(f.y2 ?? 0.2), 0, 1);

    if (f.x2 < f.x1) [f.x1, f.x2] = [f.x2, f.x1];
    if (f.y2 < f.y1) [f.y1, f.y2] = [f.y2, f.y1];

    if (f.type === 'grid') {
      const cols = parseInt(f.cols ?? f.columns ?? 10, 10);
      f.cols = clamp(Number.isFinite(cols) ? cols : 10, 1, 80);
    } else {
      delete f.cols;
    }
  }

  return t;
}

/* =========================
   draw helpers
========================= */
function setupStrokeContext(ctx) {
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  ctx.lineWidth = activeTool === 'eraser' ? getEraserPx() : getPenPx();
}

function drawSegment(ctx, x1, y1, x2, y2) {
  setupStrokeContext(ctx);

  if (activeTool === 'eraser') {
    ctx.save();
    ctx.globalCompositeOperation = 'destination-out';
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.stroke();
    ctx.restore();
    return;
  }

  ctx.save();
  ctx.globalCompositeOperation = 'source-over';
  ctx.strokeStyle = 'rgba(0,0,0,0.85)';
  ctx.beginPath();
  ctx.moveTo(x1, y1);
  ctx.lineTo(x2, y2);
  ctx.stroke();
  ctx.restore();
}

function clampPointToField(ix, iy, field, width, height) {
  if (!field) return { x: ix, y: iy };

  const minX = field.x1 * width;
  const maxX = field.x2 * width;
  const minY = field.y1 * height;
  const maxY = field.y2 * height;

  return {
    x: Math.max(minX, Math.min(maxX, ix)),
    y: Math.max(minY, Math.min(maxY, iy)),
  };
}

/* =========================
   main drawing
========================= */
function bindMainInkDrawing() {
  const ctx = ink.getContext('2d', { alpha: true });

  let down = false;
  let activeField = null;
  let last = null;

  function eventToImageXY(e) {
    const r = bgImg.getBoundingClientRect();
    const x = e.clientX - r.left;
    const y = e.clientY - r.top;

    const ix = (x / r.width) * imgW;
    const iy = (y / r.height) * imgH;

    return {
      ix,
      iy,
      nx: ix / imgW,
      ny: iy / imgH,
    };
  }

  function getDrawFields() {
    return (fields || []).filter(f => f && f.type === 'draw');
  }

  function getDrawFieldAt(nx, ny) {
    for (const f of getDrawFields()) {
      if (nx >= f.x1 && nx <= f.x2 && ny >= f.y1 && ny <= f.y2) return f;
    }
    return null;
  }

  ink.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    const p = eventToImageXY(e);
    const field = getDrawFieldAt(p.nx, p.ny);
    if (!field) return;

    try { ink.setPointerCapture(e.pointerId); } catch (_) {}

    down = true;
    activeField = field;
    const clamped = clampPointToField(p.ix, p.iy, activeField, imgW, imgH);
    last = { x: clamped.x, y: clamped.y };
  }, { passive: false });

  ink.addEventListener('pointermove', (e) => {
    if (!down || !activeField || !last) return;
    e.preventDefault();

    const events = typeof e.getCoalescedEvents === 'function' ? e.getCoalescedEvents() : [e];
    for (const ev of events) {
      const p = eventToImageXY(ev);
      const clamped = clampPointToField(p.ix, p.iy, activeField, imgW, imgH);
      drawSegment(ctx, last.x, last.y, clamped.x, clamped.y);
      last = { x: clamped.x, y: clamped.y };
    }
  }, { passive: false });

  function endPointer(e) {
    if (!down) return;
    e.preventDefault();
    down = false;
    activeField = null;
    last = null;
  }

  ink.addEventListener('pointerup', e => { endPointer(e); scheduleInkSave(); }, { passive: false });
  ink.addEventListener('pointercancel', endPointer, { passive: false });
}

/* =========================
   left pad
========================= */
function initTimePad() {
  const ctx = timePad.getContext('2d', { alpha: true });

  function resize() {
    const wrap = timePad.parentElement;
    const r = wrap.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;

    const tmp = document.createElement('canvas');
    tmp.width = timePad.width;
    tmp.height = timePad.height;
    tmp.getContext('2d').drawImage(timePad, 0, 0);

    timePad.width = Math.max(1, Math.round(r.width * dpr));
    timePad.height = Math.max(1, Math.round(r.height * dpr));

    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, r.width, r.height);

    if (tmp.width && tmp.height) {
      ctx.drawImage(tmp, 0, 0, tmp.width / dpr, tmp.height / dpr);
    }
  }

  new ResizeObserver(resize).observe(timePad.parentElement);
  resize();

  let down = false;
  let last = null;

  function pos(e) {
    const rr = timePad.getBoundingClientRect();
    return { x: e.clientX - rr.left, y: e.clientY - rr.top };
  }

  timePad.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    down = true;
    try { timePad.setPointerCapture(e.pointerId); } catch (_) {}
    last = pos(e);
  }, { passive: false });

  timePad.addEventListener('pointermove', (e) => {
    if (!down || !last) return;
    e.preventDefault();
    const p = pos(e);
    drawSegment(ctx, last.x, last.y, p.x, p.y);
    last = p;
  }, { passive: false });

  function end(e) {
    if (!down) return;
    e.preventDefault();
    down = false;
    last = null;
  }

  timePad.addEventListener('pointerup', e => { end(e); scheduleInkSave(); }, { passive: false });
  timePad.addEventListener('pointercancel', end, { passive: false });
}


function clearOverlay() {
  overlay.innerHTML = '';
}

function renderGridText(values, fields, systemValues = {}) {
  clearOverlay();

  for (const f of (fields || [])) {
    if (!f || f.type !== 'grid') continue;

    const cols = Math.max(1, Math.min(80, parseInt(f.cols ?? 10, 10) || 10));

    const rawValue =
      Object.prototype.hasOwnProperty.call(systemValues, f.id)
        ? systemValues[f.id]
        : values?.[f.id];

    const text = String(rawValue ?? '').slice(0, cols);

    const x = Math.round(f.x1 * imgW);
    const y = Math.round(f.y1 * imgH);
    const w = Math.round((f.x2 - f.x1) * imgW);
    const h = Math.round((f.y2 - f.y1) * imgH);

    const box = document.createElement('div');
    box.style.position = 'absolute';
    box.style.left = x + 'px';
    box.style.top = y + 'px';
    box.style.width = w + 'px';
    box.style.height = h + 'px';
    box.style.display = 'grid';
    box.style.gridTemplateColumns = `repeat(${cols}, 1fr)`;
    box.style.alignItems = 'center';
    box.style.justifyItems = 'center';
    box.style.pointerEvents = 'none';

    const fontPx = Math.max(10, Math.floor(h * 0.72));
    box.style.fontFamily = 'Arial, sans-serif';
    box.style.fontWeight = '700';
    box.style.fontSize = fontPx + 'px';
    box.style.color = 'rgba(0,0,0,0.85)';
    box.style.lineHeight = '1';

    for (let i = 0; i < cols; i++) {
      const cell = document.createElement('div');
      cell.style.width = '100%';
      cell.style.height = '100%';
      cell.style.display = 'flex';
      cell.style.alignItems = 'center';
      cell.style.justifyContent = 'center';
      cell.textContent = text[i] ? text[i] : '';
      box.appendChild(cell);
    }

    overlay.appendChild(box);
  }
}

function formatRusDate(value) {
  if (!value) return '';
  const s = String(value).trim();

  let m = s.match(/^(\d{2})[.\-](\d{2})[.\-](\d{4})$/);
  if (m) return `${m[1]}.${m[2]}.${m[3]}`;

  m = s.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (m) return `${m[3]}.${m[2]}.${m[1]}`;

  return s;
}

function renderMetaToLeft(meta) {
  const orgCard = document.getElementById('orgCard');
  if (orgCard) orgCard.hidden = meta?.organization_in_grid === true;
  const orgEl = document.getElementById('orgText');
  if (orgEl) orgEl.textContent = String(meta?.org_text ?? '');

  const dateEl = document.getElementById('resultDateText');
  if (dateEl) dateEl.textContent = formatRusDate(meta?.results_date ?? '');
}

