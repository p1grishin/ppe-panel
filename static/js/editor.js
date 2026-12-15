'use strict';

const fieldIdInput = document.getElementById('fieldIdInput');
const fieldLabelInput = document.getElementById('fieldLabelInput');
const fieldTypeSelect = document.getElementById('fieldTypeSelect');
const fieldColsInput = document.getElementById('fieldColsInput');
const colsBlock = document.getElementById('colsBlock');

const btnAddField = document.getElementById('btnAddField');
const btnDeleteField = document.getElementById('btnDeleteField');
const btnSaveTemplate = document.getElementById('btnSaveTemplate');
const btnStartRect = document.getElementById('btnStartRect');
const btnCreateRequiredFields = document.getElementById('btnCreateRequiredFields');

const fieldsList = document.getElementById('fieldsList');
const statusEl = document.getElementById('editorStatus');

const canvasWrap = document.getElementById('canvasWrap');
const canvasStage = document.getElementById('canvasStage');
const templateImage = document.getElementById('templateImage');
const overlayCanvas = document.getElementById('overlayCanvas');

let template = null;
let defaultTemplate = null;
let activeFieldId = '';
let drawMode = false;

let imgW = 0;
let imgH = 0;
let scale = 1;
let panX = 0;
let panY = 0;

let isPanning = false;
let panStart = null;
let activePointer = null;

let rectDraft = null;
let isDraggingRect = false;

/* =========================
   required fields preset
========================= */
const REQUIRED_FIELDS = [
  { id: 'region_code',        label: 'Код региона',       type: 'grid', cols: 2 },
  { id: 'organization_code',  label: 'Код образовательной организации', type: 'grid', cols: 6 },
  { id: 'ppe_code',           label: 'Код ППЭ',           type: 'grid', cols: 4 },
  { id: 'class_code',         label: 'Класс',             type: 'grid', cols: 3 },
  { id: 'room_number',        label: 'Номер аудитории',   type: 'grid', cols: 4 },
  { id: 'subject_code',       label: 'Код предмета',      type: 'grid', cols: 2 },
  { id: 'subject_short_name', label: 'Название предмета', type: 'grid', cols: 3 },
  { id: 'exam_date_dd',       label: 'Дата проведения ДД', type: 'grid', cols: 2 },
  { id: 'exam_date_mm',       label: 'Дата проведения ММ', type: 'grid', cols: 2 },
  { id: 'exam_date_yy',       label: 'Дата проведения ГГ', type: 'grid', cols: 2 },
];

const REQUIRED_FIELD_IDS = new Set(REQUIRED_FIELDS.map(f => f.id));

function isRequiredFieldId(fieldId) {
  return REQUIRED_FIELD_IDS.has(String(fieldId || '').trim());
}

/* =========================
   helpers
========================= */
function setStatus(msg){
  if (statusEl) statusEl.textContent = msg || '';
  if(/измен|добавлен|удал|создано|координаты сохранены/i.test(msg||''))window.PPEAdmin?.setDirty(true);
}

async function fetchJSON(url){ return await window.PPE.api(url); }
async function postJSON(url, data){ const result=await window.PPE.api(url,{method:'POST',body:data}); if(result.revision && template)template.revision=result.revision;window.PPEAdmin?.setDirty(false);return result; }
const escapeHtml = window.PPE.escape;

function normTemplate(t){
  if(!t || typeof t !== 'object') t = {};
  if(!Array.isArray(t.fields)) t.fields = [];
  if(!t.image) t.image = 'main.png';
  if(!t.image_size || typeof t.image_size !== 'object'){
    t.image_size = { w: 0, h: 0 };
  }
  return t;
}

function clamp(v, min, max){
  return Math.max(min, Math.min(max, v));
}

function getActiveField(){
  return (template.fields || []).find(f => f.id === activeFieldId) || null;
}

function ensureFieldDefaults(f){
  if (typeof f.id !== 'string') f.id = String(f.id || '');
  if (typeof f.label !== 'string') f.label = String(f.label || f.id || '');

  if (typeof f.type !== 'string') f.type = 'grid';
  if (f.type !== 'grid' && f.type !== 'draw') f.type = 'grid';

  if (f.type === 'grid') {
    f.cols = Math.max(1, parseInt(f.cols ?? 2, 10) || 2);
  }

  f.x1 = Number.isFinite(Number(f.x1)) ? Number(f.x1) : 0;
  f.y1 = Number.isFinite(Number(f.y1)) ? Number(f.y1) : 0;
  f.x2 = Number.isFinite(Number(f.x2)) ? Number(f.x2) : 0;
  f.y2 = Number.isFinite(Number(f.y2)) ? Number(f.y2) : 0;

  return f;
}

function hasArea(f){
  return Number(f.x2) > Number(f.x1) && Number(f.y2) > Number(f.y1);
}

function localToNorm(x, y){
  return {
    nx: clamp(x / imgW, 0, 1),
    ny: clamp(y / imgH, 0, 1),
  };
}

function screenToLocal(clientX, clientY){
  const r = canvasWrap.getBoundingClientRect();
  const sx = clientX - r.left;
  const sy = clientY - r.top;

  const x = (sx - panX) / scale;
  const y = (sy - panY) / scale;

  return {
    x: clamp(x, 0, imgW),
    y: clamp(y, 0, imgH),
  };
}

function updateStageTransform(){
  templateImage.style.transform = `translate(${panX}px, ${panY}px) scale(${scale})`;
  overlayCanvas.style.transform = `translate(${panX}px, ${panY}px) scale(${scale})`;
}

function fitToCanvas(){
  if (!imgW || !imgH) return;

  const wrapRect = canvasWrap.getBoundingClientRect();
  const sx = wrapRect.width / imgW;
  const sy = wrapRect.height / imgH;
  scale = Math.min(sx, sy);

  const fittedW = imgW * scale;
  const fittedH = imgH * scale;

  panX = Math.round((wrapRect.width - fittedW) / 2);
  panY = Math.round((wrapRect.height - fittedH) / 2);

  updateStageTransform();
  drawOverlay();
}

function updateFormByActiveField(){
  const field = getActiveField();

  if (!field){
    fieldIdInput.value = '';
    fieldLabelInput.value = '';
    fieldTypeSelect.value = 'grid';
    fieldColsInput.value = '2';
    colsBlock.style.display = '';
    fieldIdInput.readOnly = false;
    return;
  }

  fieldIdInput.value = field.id || '';
  fieldLabelInput.value = field.label || '';
  fieldTypeSelect.value = field.type || 'grid';
  fieldColsInput.value = String(field.cols ?? 2);
  colsBlock.style.display = field.type === 'grid' ? '' : 'none';

  fieldIdInput.readOnly = isRequiredFieldId(field.id);
}

function renderFieldsList(){
  fieldsList.innerHTML = '';

  for (const f of template.fields){
    ensureFieldDefaults(f);

    const card = document.createElement('div');
    card.dataset.fieldId=f.id;
    card.className = 'fieldCard' + (f.id === activeFieldId ? ' is-active' : '');

    const areaText = hasArea(f)
      ? `область: ${f.x1.toFixed(3)}, ${f.y1.toFixed(3)} → ${f.x2.toFixed(3)}, ${f.y2.toFixed(3)}`
      : 'область ещё не задана';

    card.innerHTML = `
      <div class="fieldTitle">${escapeHtml(f.label || f.id)}</div>
      <div class="fieldMeta">
        id: ${escapeHtml(f.id)}<br>
        type: ${f.type}${f.type === 'grid' ? ` • cols: ${f.cols}` : ''}<br>
        ${areaText}
      </div>
    `;

    card.addEventListener('click', () => {
      activeFieldId = f.id;
      renderFieldsList();
      updateFormByActiveField();
      drawOverlay();
      setStatus(`Выбрано поле: ${f.label || f.id}`);
    });

    fieldsList.appendChild(card);
  }
}

function drawOverlay(){
  if (!template) return;
  const ctx = overlayCanvas.getContext('2d');
  ctx.clearRect(0, 0, overlayCanvas.width, overlayCanvas.height);

  ctx.lineWidth = 2 / scale;
  ctx.font = `${16 / scale}px Arial`;

  for (const f of template.fields){
    ensureFieldDefaults(f);

    if (!hasArea(f)) continue;

    const x = f.x1 * imgW;
    const y = f.y1 * imgH;
    const w = (f.x2 - f.x1) * imgW;
    const h = (f.y2 - f.y1) * imgH;

    const active = f.id === activeFieldId;

    ctx.strokeStyle = active
      ? 'rgba(255,0,0,0.98)'
      : (f.type === 'draw'
          ? 'rgba(255,120,60,0.95)'
          : 'rgba(70,130,255,0.88)');

    ctx.lineWidth = active ? (3 / scale) : (2 / scale);
    ctx.setLineDash(active ? [10 / scale, 6 / scale] : [8 / scale, 5 / scale]);
    ctx.strokeRect(x, y, w, h);
    ctx.setLineDash([]);

    if (!document.getElementById('showFieldLabels')?.checked) continue;
    const title = `${f.label || f.id} (${f.id})`;
    const tw = ctx.measureText(title).width;
    const tx = x;
    const ty = Math.max(18 / scale, y - 6 / scale);

    ctx.fillStyle = 'rgba(255,255,255,0.86)';
    ctx.fillRect(tx - 2 / scale, ty - 14 / scale, tw + 6 / scale, 18 / scale);
    ctx.fillStyle = active ? 'rgba(190,0,0,0.95)' : 'rgba(0,0,0,0.72)';
    ctx.fillText(title, tx, ty);
  }

  if (rectDraft){
    const x = Math.min(rectDraft.x1, rectDraft.x2);
    const y = Math.min(rectDraft.y1, rectDraft.y2);
    const w = Math.abs(rectDraft.x2 - rectDraft.x1);
    const h = Math.abs(rectDraft.y2 - rectDraft.y1);

    ctx.strokeStyle = 'rgba(255,0,0,0.98)';
    ctx.lineWidth = 3 / scale;
    ctx.setLineDash([10 / scale, 6 / scale]);
    ctx.strokeRect(x, y, w, h);
    ctx.setLineDash([]);
  }
}

document.getElementById('showFieldLabels')?.addEventListener('change',drawOverlay);

function syncActiveFieldFromForm(){
  const field = getActiveField();
  if (!field) return;

  const oldId = field.id;
  const isRequired = isRequiredFieldId(oldId);

  field.id = isRequired ? oldId : fieldIdInput.value.trim();
  field.label = fieldLabelInput.value.trim();
  field.type = fieldTypeSelect.value;
  field.cols = Math.max(1, parseInt(fieldColsInput.value || '2', 10) || 2);

  activeFieldId = field.id || oldId;
  colsBlock.style.display = field.type === 'grid' ? '' : 'none';

  renderFieldsList();
  drawOverlay();
}

function createFieldFromForm(){
  let idx = 1;
  let newId = `field_${idx}`;

  const existingIds = new Set((template.fields || []).map(f => String(f.id || '').trim()));

  while (existingIds.has(newId)) {
    idx += 1;
    newId = `field_${idx}`;
  }

  const field = {
    id: newId,
    label: 'Новое поле',
    type: 'grid',
    cols: 2,
    x1: 0,
    y1: 0,
    x2: 0,
    y2: 0,
  };

  template.fields.push(field);
  activeFieldId = field.id;

  renderFieldsList();
  updateFormByActiveField();
  drawOverlay();
  setStatus('Создано новое поле');fieldsList.querySelector('.is-active')?.scrollIntoView?.({block:'nearest'});
}

function deleteActiveField(){
  const field = getActiveField();
  if (!field){
    alert('Сначала выбери поле');
    return;
  }

  const ok = confirm(`Удалить поле "${field.label || field.id}"?`);
  if (!ok) return;

  template.fields = template.fields.filter(f => f.id !== field.id);
  activeFieldId = template.fields[0]?.id || '';

  renderFieldsList();
  updateFormByActiveField();
  drawOverlay();
  setStatus('Поле удалено');
}

function createRequiredFields(){
  if (!template) return;
  const existingIds = new Set((template.fields || []).map(f => f.id));
  const requiredToAdd = REQUIRED_FIELDS.filter(f => !existingIds.has(f.id));
  const defaults = new Map((template.image === defaultTemplate?.image
    ? defaultTemplate.fields : []).map(f => [f.id, f]));
  let positioned = 0;
  for (const field of template.fields) {
    const preset = defaults.get(field.id);
    if (isRequiredFieldId(field.id) && !hasArea(field) && preset && hasArea(preset)) {
      Object.assign(field, {type:preset.type, cols:preset.cols,
        x1:preset.x1, y1:preset.y1, x2:preset.x2, y2:preset.y2});
      positioned++;
    }
  }
  const prepared = requiredToAdd.map(f => ({
    x1:0, y1:0, x2:0, y2:0, ...f, ...defaults.get(f.id),
  }));
  if (!prepared.length && !positioned) {
    setStatus('Все обязательные поля уже существуют');
    return;
  }
  template.fields.push(...prepared);

  activeFieldId = activeFieldId || template.fields[0]?.id || '';

  renderFieldsList();
  updateFormByActiveField();
  drawOverlay();
  window.PPEAdmin?.setDirty(true);
  setStatus(`Создано обязательных полей: ${prepared.length}; размечено существующих: ${positioned}`);
}

function applyRectToActiveField(showStatus = true){
  const field = getActiveField();
  if (!field){
    alert('Сначала выбери поле');
    return false;
  }

  if (!rectDraft){
    alert('Сначала выдели область');
    return false;
  }

  const x1 = Math.min(rectDraft.x1, rectDraft.x2);
  const y1 = Math.min(rectDraft.y1, rectDraft.y2);
  const x2 = Math.max(rectDraft.x1, rectDraft.x2);
  const y2 = Math.max(rectDraft.y1, rectDraft.y2);

  if ((x2 - x1) < 4 || (y2 - y1) < 4){
    alert('Слишком маленькая область');
    return false;
  }

  const p1 = localToNorm(x1, y1);
  const p2 = localToNorm(x2, y2);

  field.x1 = p1.nx;
  field.y1 = p1.ny;
  field.x2 = p2.nx;
  field.y2 = p2.ny;

  rectDraft = null;
  drawMode = false;

  renderFieldsList();
  updateFormByActiveField();
  drawOverlay();

  if (showStatus) {
    setStatus(`Координаты сохранены в поле: ${field.label || field.id}`);
  }

  return true;
}

/* =========================
   interactions
========================= */
fieldTypeSelect?.addEventListener('change', () => {
  colsBlock.style.display = fieldTypeSelect.value === 'grid' ? '' : 'none';
  if (getActiveField()) syncActiveFieldFromForm();
});

fieldIdInput?.addEventListener('input', () => {
  if (getActiveField()) syncActiveFieldFromForm();
});

fieldLabelInput?.addEventListener('input', () => {
  if (getActiveField()) syncActiveFieldFromForm();
});

fieldColsInput?.addEventListener('input', () => {
  if (getActiveField()) syncActiveFieldFromForm();
});

btnAddField?.addEventListener('click', createFieldFromForm);
btnDeleteField?.addEventListener('click', deleteActiveField);
btnCreateRequiredFields?.addEventListener('click', createRequiredFields);

btnStartRect?.addEventListener('click', () => {
  const field = getActiveField();
  if (!field){
    alert('Сначала выбери поле');
    return;
  }

  drawMode = true;
  rectDraft = null;
  setStatus(`Режим выделения: ${field.label || field.id}`);
  drawOverlay();
});

canvasWrap?.addEventListener('pointerdown', (e) => {
  if(activePointer!==null || !template || !imgW)return;
  const pan=e.button===1 || e.button===0&&(e.shiftKey||window.__spaceDown);
  if(!pan && (e.button!==0||!drawMode))return;
  e.preventDefault();
  activePointer=e.pointerId;
  canvasWrap.setPointerCapture?.(e.pointerId);
  if (pan) {
    isPanning = true;
    panStart = {
      clientX: e.clientX,
      clientY: e.clientY,
      baseX: panX,
      baseY: panY,
    };
    canvasWrap.style.cursor = 'grabbing';
    return;
  }

  if (!drawMode) return;

  const p = screenToLocal(e.clientX, e.clientY);

  rectDraft = {
    x1: p.x,
    y1: p.y,
    x2: p.x,
    y2: p.y,
  };
  isDraggingRect = true;
  drawOverlay();
});

window.addEventListener('pointermove', (e) => {
  if(e.pointerId!==activePointer)return;
  if (isPanning && panStart){
    const dx = e.clientX - panStart.clientX;
    const dy = e.clientY - panStart.clientY;

    panX = panStart.baseX + dx;
    panY = panStart.baseY + dy;

    updateStageTransform();
    drawOverlay();
    return;
  }

  if (!isDraggingRect || !rectDraft) return;

  const p = screenToLocal(e.clientX, e.clientY);
  rectDraft.x2 = p.x;
  rectDraft.y2 = p.y;
  drawOverlay();
});

function finishPointer(e,cancelled=false){
  if(activePointer===null || e&&e.pointerId!==activePointer)return;
  if (isDraggingRect && rectDraft) {
    isDraggingRect = false;
    if(cancelled)rectDraft=null;else applyRectToActiveField(true);
  }

  isDraggingRect = false;
  isPanning = false;
  panStart = null;
  const pointer=activePointer;activePointer=null;
  try{canvasWrap.releasePointerCapture?.(pointer);}catch{}
  canvasWrap.style.cursor = '';
  drawOverlay();
}
window.addEventListener('pointerup',e=>finishPointer(e));
window.addEventListener('pointercancel',e=>finishPointer(e,true));
canvasWrap.addEventListener('lostpointercapture',e=>finishPointer(e,true));
canvasWrap.addEventListener('auxclick',e=>{if(e.button===1)e.preventDefault();});
templateImage.addEventListener('dragstart',e=>e.preventDefault());
document.getElementById('btnFitCanvas')?.addEventListener('click',fitToCanvas);

canvasWrap?.addEventListener('wheel', (e) => {
  e.preventDefault();
  if(isPanning)return;

  const rect = canvasWrap.getBoundingClientRect();
  const mx = e.clientX - rect.left;
  const my = e.clientY - rect.top;

  const prevScale = scale;
  const factor = e.deltaY < 0 ? 1.08 : 0.92;
  scale = clamp(scale * factor, 0.15, 8);

  panX = mx - ((mx - panX) / prevScale) * scale;
  panY = my - ((my - panY) / prevScale) * scale;

  updateStageTransform();
  drawOverlay();
}, { passive: false });

window.addEventListener('keydown', (e) => {
  if(e.target.closest?.('input,textarea,select,[contenteditable="true"]'))return;
  if (e.code === 'Space') {
    e.preventDefault();
    window.__spaceDown = true;
    if (canvasWrap) canvasWrap.style.cursor = 'grab';
  }
});

window.addEventListener('keyup', (e) => {
  if (e.code === 'Space') {
    window.__spaceDown = false;
    if (canvasWrap) canvasWrap.style.cursor = '';
  }
});
window.addEventListener('blur',()=>{window.__spaceDown=false;finishPointer(null,true);canvasWrap.style.cursor='';});

btnSaveTemplate?.addEventListener('click', async () => {
  try{
    setStatus('Сохранение...');
    const resp = await postJSON('/api/template', template);
    if (resp && resp.ok === false) {
      throw new Error(resp.error || 'save failed');
    }
    setStatus('Шаблон сохранён');
  }catch(e){
    window.PPE.toast('Ошибка сохранения шаблона: ' + e.message,'error');
  }
});

/* =========================
   boot
========================= */
async function boot(){
  setStatus('Загрузка шаблона...');

  const [current, defaults] = await Promise.all([
    fetchJSON('/api/template'), fetchJSON('/api/template/defaults'),
  ]);
  template = normTemplate(current);
  defaultTemplate = normTemplate(defaults);
  template.fields = (template.fields || []).map(ensureFieldDefaults);

  const src = `/static/img/${encodeURIComponent(template.image || 'main.png')}`;
  templateImage.onload = () => {
    imgW = templateImage.naturalWidth;
    imgH = templateImage.naturalHeight;

    overlayCanvas.width = imgW;
    overlayCanvas.height = imgH;

    templateImage.style.width = `${imgW}px`;
    templateImage.style.height = `${imgH}px`;
    overlayCanvas.style.width = `${imgW}px`;
    overlayCanvas.style.height = `${imgH}px`;

    fitToCanvas();
    renderFieldsList();
    updateFormByActiveField();
    drawOverlay();
    setStatus('Шаблон загружен');
  };

  templateImage.src = src;

  activeFieldId = template.fields[0]?.id || '';
  renderFieldsList();
  updateFormByActiveField();
}

boot().catch(e => {
  console.error(e);
  window.PPE.toast(e.message,'error');
});
for(const element of [fieldIdInput,fieldLabelInput,fieldTypeSelect,fieldColsInput]){
  element?.addEventListener('input',()=>window.PPEAdmin?.setDirty(true));
}
window.addEventListener('ppe:data', event=>{
  if(!template || window.PPEAdmin?.dirty || template.revision===event.detail.revision)return;
  const local={...template};delete local.revision;
  if(JSON.stringify(local)===JSON.stringify(event.detail.template)){template.revision=event.detail.revision;return;}
  boot().catch(error=>window.PPE.toast(error.message,'error'));
});
