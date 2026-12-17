const {api,toast,escape:esc,time,dateTime}=window.PPE;
const A=window.PPEAdmin;
const content=document.getElementById('adminContent');
const titles={dashboard:'Штаб экзамена',rooms:'Кабинеты и день экзамена','room-registry':'Реестр кабинетов',subjects:'Предметы и инструкции',events:'Кнопки, события и звуки',appearance:'Настройки панели',journal:'Журнал событий',updates:'Обновление'};
let page=document.body.dataset.page==='sounds'?'events':document.body.dataset.page;
let presetPreview=null,presetFile=null,presetSequence=0;
let draft=null,modalReturnFocus=null,dayImportPreview=null,dayImportSequence=0;
let dayImportFiles=[];
const journalHistory=new Map(),journalLoads=new Set(),journalVersions=new Map();
let roomErrors=new Map();
const filters={search:'',requestState:'new',subject:'',journalKind:'',catalogKind:'all',catalogSearch:''};
const stateLabel={new:'Новое',done:'Выполнено',cancelled:'Отменена'};
const kindLabel={status:'Статус экзамена',request:'Заявка',service:'Служебная отметка'};
const colors={blue:'#477bd0',green:'#29a179',amber:'#cc9a42',red:'#d65366',purple:'#8b64c7'};
const clone=x=>JSON.parse(JSON.stringify(x));
const opts=(items,value)=>items.map(([v,label])=>`<option value="${esc(v)}"${String(v)===String(value)?' selected':''}>${esc(label)}</option>`).join('');
const btn=(label,action,cls='btn',attrs='')=>`<button type="button" class="${cls}" data-action="${action}" ${attrs}>${label}</button>`;
const preparationPages=['rooms','room-registry','subjects','events'];
function heading(title,description,actions=''){
 const label=`<span class="unsaved-label" id="unsavedLabel" ${A.dirty?'':'hidden'}>Не сохранено</span>`;
 if(preparationPages.includes(page)){
   const tabs=[['rooms','День и кабинеты'],['room-registry','Реестр кабинетов'],['subjects','Предметы и инструкции'],['events','Кнопки, события и звуки']];
   const active=A.data.session.id===A.data.active_session_id;
   const daybar=page==='rooms'?`<div class="prep-daybar"><label>Редактируемый день ${sessionSelect()}</label><div class="actions">${btn('Новый день','new-session')}${btn('Импорт PDF','import-day')}${actions}${btn(active?'✓ Активный день':'Сделать активным','activate-session',active?'btn btn-success':'btn btn-primary',`id="activateDay" ${active||A.dirty?'disabled':''}`)}</div><div class="day-danger-actions">${btn('Очистить день','clear-day','btn btn-small')}${btn('Удалить день','delete-day','btn btn-danger btn-small',active?'disabled title="Сначала сделайте активным другой день"':'')}</div></div>`:`<div class="shared-toolbar actions">${actions}<span class="inline-text">Общий справочник для всех дней</span></div>`;
   return `<div class="page-head prep-head"><div><h1>${page==='rooms'?'Подготовка экзамена':esc(title)}${label}</h1><p class="muted">${page==='rooms'?'Выберите день, подготовьте кабинеты и включите его кнопкой «Сделать активным».':esc(description)}</p></div></div><nav class="prep-tabs" aria-label="Подготовка экзамена">${tabs.map(([key,name])=>`<a href="/admin/${key}" data-nav="${key}" class="${page===key?'active':''}">${name}</a>`).join('')}</nav>${daybar}`;
 }
 return `<div class="page-head"><div><h1>${esc(title)}${label}</h1><p class="muted">${esc(description)}</p></div><div class="actions">${actions}</div></div>`;
}
function card(title,description,body,actions='',className=''){return `<section class="card${className?' '+esc(className):''}"><div class="card-head"><div><h2>${esc(title)}</h2>${description?`<p>${esc(description)}</p>`:''}</div><div class="actions">${actions}</div></div>${body}</section>`;}
function empty(title,text=''){return `<div class="empty"><strong>${esc(title)}</strong>${esc(text)}</div>`;}
function field(label,name,value='',type='text',extra=''){return `<label class="field">${esc(label)}<input type="${type}" name="${esc(name)}" value="${esc(value)}" ${extra}></label>`;}
function sessionSelect(){return `<select id="sessionSelect" aria-label="День экзамена">${opts(A.data.sessions.map(s=>[s.id,s.name+(s.id===A.data.active_session_id?' · текущий':'')]),A.data.session.id)}</select>`;}
function audioOptions(category,value){const files=A.data.media.filter(m=>m.category===category);const missing=value&&!files.some(m=>m.name===value);return opts([['',category==='instructions'?'Без инструкции':'Без звука'],...(missing&&value!=='@tone'?[[value,value+' — файл отсутствует']]:[]),...(category==='sounds'?[['@tone','Короткий сигнал']]:[]),...files.map(m=>[m.name,m.name])],value);}
function badge(label,color='blue'){return `<span class="badge badge-${esc(color)}">${esc(label)}</span>`;}
function requestBadge(state){return badge(stateLabel[state]||state,({new:'amber',done:'green',cancelled:'muted'})[state]);}
function markDirty(){A.setDirty(true);document.getElementById('unsavedLabel')?.removeAttribute('hidden');}
function selectNav(){if(A.data)document.getElementById('headerPanelLinks').href='/api/panel-links';document.querySelectorAll('[data-nav]').forEach(n=>n.classList.toggle('active',n.dataset.nav===page||n.dataset.nav==='rooms'&&preparationPages.includes(page)));document.title=(titles[page]||'ППЭ ИП')+' — ППЭ ИП';document.getElementById('sidebar').classList.remove('open');}
async function navigate(target,push=true){
 if(!titles[target])return;
 if(A.dirty&&!confirm('Есть несохранённые изменения. Перейти без сохранения?'))return;
 A.setDirty(false);document.getElementById('remoteWarning').hidden=true;page=target;draft=null;document.body.dataset.page=target;
 if(push)history.pushState({page},'', '/admin/'+target);
 if(target==='dashboard'){A.selectedSession=null;if(A.data?.session.id!==A.data?.active_session_id)await A.refresh(true);}
 else if(preparationPages.includes(target)&&A.preparedSessionId&&A.data?.session.id!==A.preparedSessionId){A.selectedSession=A.preparedSessionId;await A.refresh(true);}
 selectNav();render();window.scrollTo({top:0});
}
document.addEventListener('click',event=>{const nav=event.target.closest('[data-nav]');if(!nav||nav.dataset.nav==='template-editor'||event.ctrlKey||event.metaKey)return;event.preventDefault();navigate(nav.dataset.nav).catch(error=>toast(error.message,'error'));});
window.addEventListener('popstate',()=>{navigate(location.pathname.split('/').pop(),false).catch(error=>toast(error.message,'error'));});
function ensureDraft(){
 if(draft)return;
 if(page==='rooms'){
   draft={items:A.data.rooms.map(r=>({room:r.number,subject_id:r.subject_id||'',extra_minutes:r.extra_minutes||0,organization_ids:clone(r.organization_ids||[]),class_code:r.class_code,class_category:r.class_category,import_details:clone(r.import_details||{})})),meta:clone(A.data.session.meta),values:clone(A.data.session.values),session_id:A.data.session.id};
   if(!Object.prototype.hasOwnProperty.call(draft.meta,'results_dates')){
     draft.meta.results_dates=Object.fromEntries(resultsDateGroups().map(g=>[g.key,draft.meta.results_date||'']));
     draft.meta.results_date='';
   }
 }
 if(page==='room-registry')draft=(A.data.room_registry||[]).map(row=>({...clone(row),original_number:row.number}));
 if(page==='subjects')draft=clone(A.data.subjects);
 if(page==='events')draft={...clone(A.data.notifications),items:clone(A.data.event_types)};
 if(page==='appearance')draft=clone(A.data.ui);
}
function presenceCell(room){
 const p=A.data.presence?.[room.number];
 const online=A.data.session.id===A.data.active_session_id&&p&&Date.now()+(A.clockOffset||0)-new Date(p.last_seen).getTime()<45000;
 const media=A.data.media.find(m=>m.category==='instructions'&&m.name===room.audio_file);
 const stale=p&&p.audio_state==='ready'&&media&&p.audio_version!==media.sha256;
 const label=stale?'Новая версия':({ready:'Готово',loading:'Загрузка',missing:'Нет файла',error:'Ошибка',none:'—',unknown:'Проверка'})[p?.audio_state]||'—';
 const detail=stale?'Подготавливается новая версия инструкции':p?.audio_details||'Аудиоинструкция';
 return `<span class="presence-dot ${online?'online':''}" title="${online?'Панель подключена':'Панель не подключена'}" aria-label="${online?'На связи':'Нет связи'}"></span><span class="instruction-chip ${p?.audio_state==='error'?'error':p?.audio_state==='ready'&&!stale?'ready':''}" title="${esc(detail)}">${online?esc(label):'Нет связи'}</span>`;
}
function metrics(){
 const rooms=A.data.rooms;
 const online=rooms.filter(r=>{const p=A.data.presence?.[r.number];return p&&Date.now()+(A.clockOffset||0)-new Date(p.last_seen).getTime()<45000;}).length;
 const list=[['Аудитории',rooms.length,'#6287d7'],['На связи',online,'#3cae87'],['Новых обращений',A.data.requests.filter(r=>r.state==='new').length,'#d4a04d'],['Завершили экзамен',rooms.filter(r=>r.statuses.exam_finished||
     ((A.data.table_columns||[]).includes('exam_finished')&&r.allowed_codes.includes('exam_finished')&&r.hq_marks?.includes('exam_finished'))).length,'#8d76c7']];
 return `<div class="metric-grid">${list.map(([label,value,accent])=>`<div class="metric-card" style="--accent:${accent}"><div class="metric-label">${label}</div><div class="metric-value">${value}</div></div>`).join('')}</div>`;
}
function requestTable(){
 const items=A.data.requests.filter(r=>(filters.requestState==='all'||r.state===filters.requestState)).sort((a,b)=>(b.severity==='critical')-(a.severity==='critical')||b.event_id-a.event_id);
 if(!items.length)return empty(filters.requestState==='new'?'Новых обращений нет':'Записей нет','Сообщения появятся автоматически.');
 return `<div class="request-cards">${items.map(r=>`<article class="request-card ${r.severity==='critical'?'is-critical':''}"><div class="request-card-head"><strong>Аудитория ${esc(r.room)}</strong>${requestBadge(r.state)}</div><div class="request-label">${esc(r.label)}</div><div class="request-time" title="${esc(dateTime(r.occurred_at))}">${time(r.occurred_at,true)} <span data-age="${esc(r.occurred_at)}" data-active="${r.state==='new'}"></span></div><div class="actions">${r.state==='new'?btn('✓ Выполнено','request-state','btn btn-success',`data-id="${r.id}" data-state="done" data-revision="${r.revision}"`)+btn('Отменить','request-state','btn btn-quiet btn-small',`data-id="${r.id}" data-state="cancelled" data-revision="${r.revision}"`):btn('Вернуть','request-state','btn btn-small',`data-id="${r.id}" data-state="new" data-revision="${r.revision}"`)}${btn('История','request-audit','btn btn-quiet btn-small',`data-id="${r.id}"`)}</div></article>`).join('')}</div>`;
}
function statusCell(room,definition,archive){
 const code=definition.code, recorded=room.statuses[code];
 if(recorded)return `<span class="state-value" title="${esc(dateTime(recorded.occurred_at))}">✓ ${time(recorded.occurred_at)}</span>`;
 if(!room.allowed_codes.includes(code))return '<span class="state-na" title="Статус для этой аудитории не требуется">Нет</span>';
 if(archive||definition.kind==='request'||A.data.session.id!==A.data.active_session_id)return '<span class="state-empty">—</span>';
 const checked=room.hq_marks?.includes(code);
 return `<button type="button" class="hq-mark" data-room="${esc(room.number)}" data-code="${esc(code)}"
    aria-label="Аудитория ${esc(room.number)}, ${esc(definition.label)}" aria-pressed="${checked}">${checked?'✓':'—'}</button>`;
}
window.addEventListener('ppe:hq-mark',({detail:room})=>{
 if(page!=='dashboard')return;
 const row=document.querySelector('#roomsTable [data-presence-room="'+CSS.escape(room.number)+'"]')?.parentElement;
 if(!row)return;
 for(const button of row.querySelectorAll('.hq-mark')){
   const checked=room.hq_marks?.includes(button.dataset.code);
   button.setAttribute('aria-pressed',String(checked));
   button.textContent=checked?'✓':'—';
 }
 document.getElementById('metrics').innerHTML=metrics();
});
content.addEventListener('click',async event=>{
 const button=event.target.closest('#roomsTable .hq-mark');
 if(!button||button.disabled||page!=='dashboard')return;
 const body={session_id:A.data.session.id,revision:A.data.revision,room:button.dataset.room,
             code:button.dataset.code,checked:button.getAttribute('aria-pressed')!=='true'};
 button.disabled=true;
 try{
   const result=await api('/api/admin/hq-mark',{method:'POST',body});
   A.applyHQMark(result.item);
 }catch(error){
   if(error.status!==409)toast(error.message,'error');
   await A.refresh().catch(()=>{});
 }finally{button.disabled=false;}
});
content.addEventListener('click',async event=>{
 const button=event.target.closest('#roomsTable .hq-time-reset');
 if(!button||button.disabled||page!=='dashboard')return;
 const {session,active_session_id,rooms}=A.data;
 const room=rooms.find(r=>r.number===button.dataset.room);
 const timing=room?.timing;
 if(session.id!==active_session_id||!timing?.start||timing.seq!==Number(button.dataset.seq))return;
 const body={session_id:session.id,board_epoch:session.board_epoch,room:room.number,subject_id:room.subject_id,seq:timing.seq};
 if(!confirm(`Сбросить время экзамена в аудитории ${room.number} (${time(timing.start)} – ${time(timing.end)})?\n\nНачало и окончание исчезнут в штабе и на панелях этой аудитории. Организатор сможет запустить отсчёт заново.`))return;
 button.disabled=true;
 try{
   const result=await api('/api/admin/exam-time/reset',{method:'POST',body});
   A.applyExamTime(result);
   toast(`Аудитория ${room.number} — время экзамена сброшено`);
 }catch(error){
   toast(error.status===409?'Время или назначение уже изменилось. Проверьте строку аудитории.':error.message,'error');
   await A.refresh().catch(()=>{});
 }finally{button.disabled=false;}
});
function examTimeCells(room,archive){
 const timing=room.timing;
 if(!timing?.start)return archive?'<td>—</td>':'<td>—</td><td>—</td>';
 const next=timing.start.slice(0,10)!==timing.end.slice(0,10)?' +1':'';
 const reset=archive||A.data.session.id!==A.data.active_session_id?'':`<button type="button" class="hq-time-reset" data-room="${esc(room.number)}" data-seq="${timing.seq}" title="Сбросить время экзамена" aria-label="Сбросить время экзамена в аудитории ${esc(room.number)}">×</button>`;
 const period=`<td class="exam-period" title="Основное время ${timing.duration_minutes} мин, дополнительное ${timing.extra_minutes} мин">${reset}${time(timing.start)} – ${time(timing.end)}${next}</td>`;
 return period+(archive?'':room.statuses.exam_finished?'<td>—</td>':`<td class="exam-left" data-exam-end="${esc(timing.end)}"></td>`);
}
function updateExamRemaining(){
 const now=Date.now()+(A.clockOffset||0);
 for(const el of document.querySelectorAll('[data-exam-end]')){
   const minutes=Math.max(0,Math.ceil((Date.parse(el.dataset.examEnd)-now)/60000));
   el.textContent=[Math.floor(minutes/60),minutes%60].map(n=>String(n).padStart(2,'0')).join(':');
 }
}
setInterval(updateExamRemaining,1000);
window.addEventListener('ppe:exam-time',()=>{if(page==='dashboard'&&document.getElementById('roomsTable'))updateDashboard();});
function roomsTable(archive=false){
 const rooms=A.data.rooms;
 const columns=A.data.event_types.filter(d=>d.show_in_table&&((A.data.table_columns||[]).includes(d.code)||A.data.rooms.some(r=>r.statuses[d.code])));
 const short={print_started:'Печать: начало',print_finished:'Печать: конец',exam_started:'Экзамен начат',exam_finished:'Экзамен завершён',listening_finished:'Аудирование',materials_exported:'Экспорт'};
 if(!rooms.length)return empty('Аудитории не найдены','Добавьте назначения в подготовке экзамена.');
 return `<div class="table-wrap"><table class="table hq-room-table"><thead><tr><th>Аудитория / предмет</th>${archive?'':'<th>Панель / инструкция</th>'}${archive?'<th>Начало – окончание</th>':'<th>Начало – окончание</th><th>Осталось</th>'}${columns.map(d=>`<th title="${esc(d.label)}">${esc(short[d.code]||d.label)}</th>`).join('')}${archive?'':'<th></th>'}</tr></thead><tbody>${rooms.map(r=>`<tr><td class="room-cell"><span class="room-primary"><span class="room-number">${esc(r.number)}</span><span class="room-subject" title="${esc(r.full_name||'Предмет не назначен')}">${esc((r.short_name||r.full_name||'—')+(r.room_role==='preparation'?' · подг.':r.room_role==='conduct'?' · пров.':''))}</span></span></td>${archive?'':`<td data-presence-room="${esc(r.number)}">${presenceCell(r)}</td>`}${examTimeCells(r,archive)}${columns.map(d=>`<td class="state-cell">${statusCell(r,d,archive)}</td>`).join('')}${archive?'':`<td><a class="board-open" href="/?room=${encodeURIComponent(r.number)}" target="_blank" rel="noopener" title="Открыть панель аудитории ${esc(r.number)}" aria-label="Открыть панель ${esc(r.number)}">↗</a></td>`}</tr>`).join('')}</tbody></table></div>`;
}
let roomObserver;
function fitRoomRows(){
 updateExamRemaining();
 const wrap=document.querySelector('#roomsTable .table-wrap'),table=wrap?.querySelector('table');if(!table)return;
 const height=wrap.clientHeight||wrap.getBoundingClientRect().height;
 const head=table.tHead?.offsetHeight||32;
 const count=Math.max(20,table.tBodies[0]?.rows.length||0);
 const size=Math.max(20,Math.min(38,Math.floor((height-head)/count)));
 table.style.setProperty('--hq-row-size',size+'px');
 table.style.setProperty('--hq-row-font',Math.max(10,Math.min(13,size*.42))+'px');
}
function dashboard(){
 A.mountAlerts?.(null);
 content.innerHTML=heading('Штаб экзамена','Активный день. Для смены дня откройте «Подготовка экзамена».')+`<div id="metrics">${metrics()}</div><div class="dashboard-grid"><section class="card room-card"><div class="card-head"><h2>Аудитории</h2><span class="muted">${A.data.rooms.length} назначено</span></div><div id="roomsTable">${roomsTable()}</div></section><aside class="card request-panel"><div class="card-head"><h2>Обращения</h2><select id="requestFilter" class="table-select" aria-label="Фильтр обращений">${opts([['new','Новые'],['done','Выполненные'],['cancelled','Отменённые'],['all','Все']],filters.requestState)}</select></div><div class="request-panel-scroll"><div id="requestsTable">${requestTable()}</div><div class="incoming-heading">Сообщения из аудиторий</div><div id="dashboardAlerts"></div></div><div class="card-footer"><a href="/admin/journal" data-nav="journal">Журнал событий</a><a href="/api/backup">Резервная копия</a></div></aside></div>`;
 A.mountAlerts?.(document.getElementById('dashboardAlerts'));updateAges();fitRoomRows();
 roomObserver?.disconnect();roomObserver=new ResizeObserver(fitRoomRows);roomObserver.observe(document.getElementById('roomsTable'));
}
function updateDashboard(){
 if(page!=='dashboard')return;
 const selector=document.getElementById('sessionSelect');
 if(selector)selector.innerHTML=opts(A.data.sessions.map(s=>[s.id,s.name+(s.id===A.data.active_session_id?' · текущий':'')]),A.data.session.id);
 document.getElementById('metrics').innerHTML=metrics();
 document.getElementById('requestsTable').innerHTML=requestTable();
 const host=document.getElementById('roomsTable'),prev=host.querySelector('.table-wrap');
 const left=prev?.scrollLeft||0,top=prev?.scrollTop||0;
 host.innerHTML=roomsTable();
 updateAges();fitRoomRows();
 host.querySelector('.table-wrap')?.scrollTo(left,top);
}
function updatePresence(){
 if(!A.data||page!=='dashboard')return;
 for(const node of document.querySelectorAll('[data-presence-room]')){const room=A.data.rooms.find(r=>r.number===node.dataset.presenceRoom);if(room)node.innerHTML=presenceCell(room);}
 const m=document.getElementById('metrics');if(m)m.innerHTML=metrics();
}
function updateAges(){document.querySelectorAll('[data-age]').forEach(n=>{if(n.dataset.active!=='true'){n.textContent='';return;}const minutes=Math.max(0,Math.floor((Date.now()-new Date(n.dataset.age))/60000));n.textContent=minutes?`Ожидание ${minutes} мин`:'Только что';});}
setInterval(()=>{updateAges();updatePresence();},15000);
const roleLabels={standard:'Обычная',written:'Письменная часть',preparation:'Подготовка',conduct:'Проведение',computer:'Компьютерная'};
const examLabels={ege:'ЕГЭ',oge:'ОГЭ',custom:'Свой вариант'};
const coreStatuses=['print_started','print_finished','listening_finished','exam_started','exam_finished'];
const statusShort={print_started:'Печать: начало',print_finished:'Печать: конец',listening_finished:'Аудирование',exam_started:'Начало экзамена',exam_finished:'Завершение экзамена'};
function baseStatuses(subject){return subject.default_status_codes||A.data.catalog?.items.find(p=>p.preset_key===subject.preset_key)?.status_codes||['print_started','print_finished','exam_started','exam_finished',...(subject.profile==='listening'?['listening_finished']:[])];}
function selectedStatuses(subject){return subject.status_codes??baseStatuses(subject);}
function subjectGroups(){
 const result=new Map();
 for(const subject of A.data.subjects){
   const oral=subject.preset_key&&['preparation','conduct'].includes(subject.room_role);
   const key=oral?'oral_'+subject.exam_kind+'_'+subject.code:subject.id;
   const preset=A.data.catalog?.items.find(p=>p.preset_key===subject.preset_key);
   if(!result.has(key))result.set(key,{key,label:oral?(preset?.full_name||subject.full_name).replace(/\s*\((?:проведение|подготовка)\)/,''):subject.full_name,code:subject.code,items:[]});
   result.get(key).items.push(subject);
 }
 for(const group of result.values())group.items.sort((a,b)=>(a.room_role==='conduct')-(b.room_role==='conduct'));
 return [...result.values()];
}

function dateISO(value){const m=/^(\d{2})\.(\d{2})\.(\d{4})$/.exec(value||'');return m?`${m[3]}-${m[2]}-${m[1]}`:'';}
function dateWidget(label,name,value='',extra=''){
 return `<label class="field date-field">${esc(label)}<span class="date-widget"><input type="text" name="${esc(name)}" value="${esc(value)}" data-date-text inputmode="numeric" maxlength="10" placeholder="ДД.ММ.ГГГГ" autocomplete="off" ${extra}><span class="date-calendar"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><rect x="3" y="5" width="18" height="16" rx="3"/><path d="M7 2v6M17 2v6M3 11h18M7 15h3M14 15h3"/></svg><input type="date" data-date-picker value="${dateISO(value)}" aria-label="Выбрать дату: ${esc(label)}"></span></span></label>`;
}
function resultsDateGroups(){
 const assigned=new Set(draft.items.map(row=>row.subject_id));
 return subjectGroups().filter(group=>group.items.some(subject=>assigned.has(subject.id)));
}
function resultsDatesCard(){
 return card('Дата ознакомления с результатами','', '<div id="resultsDates" class="card-body results-dates-list" aria-live="polite"></div>','','results-dates-card');
}
function renderResultsDates(){
 const target=document.getElementById('resultsDates');if(!target)return;
 const groups=resultsDateGroups(),dates=draft.meta.results_dates;
 target.innerHTML=groups.length?groups.map(group=>dateWidget(group.code+' · '+group.label,
   'results_date_'+group.key,Object.prototype.hasOwnProperty.call(dates,group.key)?dates[group.key]:'',
   `data-results-key="${esc(group.key)}"`)).join(''):empty('Предметы ещё не назначены','Выберите предметы для аудиторий — здесь появятся их даты.');
}
function maskDate(input){
 const before=input.value,position=input.selectionStart??before.length,count=before.slice(0,position).replace(/\D/g,'').length;
 const digits=before.replace(/\D/g,'').slice(0,8);input.value=digits.slice(0,2)+(digits.length>2?'.'+digits.slice(2,4):'')+(digits.length>4?'.'+digits.slice(4):'');
 let cursor=0,n=0;while(cursor<input.value.length&&n<count){if(/\d/.test(input.value[cursor]))n++;cursor++;}try{input.setSelectionRange(cursor,cursor);}catch{}
 const picker=input.closest('.date-widget')?.querySelector('[data-date-picker]');if(picker)picker.value=dateISO(input.value);
}
function organizations(){return draft.meta.organizations||(draft.meta.organizations=[]);}
function renderOrganizations(){
 const target=document.getElementById('organizationTable');if(!target)return;
 target.innerHTML=organizations().length?`<table class="table organizations-table"><thead><tr><th>Школа / номер</th><th>Код организации</th><th></th></tr></thead><tbody>${organizations().map((o,i)=>`<tr><td><input class="table-input" data-organization-index="${i}" data-field="name" value="${esc(o.name)}" placeholder="Название школы" aria-label="Школа ${i+1}"></td><td><input class="table-input" data-organization-index="${i}" data-field="code" value="${esc(o.code)}" placeholder="Код" aria-label="Код школы ${i+1}"></td><td>${btn('×','remove-organization','icon-button',`data-index="${i}" aria-label="Удалить школу"`)}</td></tr>`).join('')}</tbody></table>`:empty('Школ пока нет','Добавьте школы, затем выберите их теги в строках аудиторий.');
}
function organizationTags(row,index){return organizations().map(o=>{const selected=(row.organization_ids||[]).includes(o.id);return `<button type="button" class="organization-tag ${selected?'selected':''}" data-action="toggle-organization" data-index="${index}" data-org-id="${esc(o.id)}" aria-pressed="${selected}" title="${esc(o.name+(o.code?' — '+o.code:''))}">${esc(o.name||o.code)}</button>`;}).join('')||'<span class="inline-text">Добавьте школы выше</span>';}
function schoolReview(row,index){
 if(!row.import_details?.school_review)return '';
 return `<div class="school-review"><span>Сверьте школы с ведомостью перемещения</span><label class="check-label"><input type="checkbox" data-schools-checked="${index}" ${row.schools_checked?'checked':''} ${row.organization_ids.length?'':'disabled'}>Школы проверены</label></div>`;
}
function toggleOrganization(button){
 const row=draft.items[Number(button.dataset.index)],id=button.dataset.orgId;
 if(!row||!organizations().some(o=>o.id===id))return;
 const offsets=[];
 for(let node=button.parentElement;node;node=node.parentElement){
   if(node.scrollHeight>node.clientHeight||node.scrollWidth>node.clientWidth)offsets.push({node,top:node.scrollTop,left:node.scrollLeft});
 }
 const top=window.scrollY,left=window.scrollX;
 const restore=()=>{
   if(!button.isConnected)return;
   for(const offset of offsets)if(offset.node.isConnected){offset.node.scrollTop=offset.top;offset.node.scrollLeft=offset.left;}
   if(window.scrollY!==top||window.scrollX!==left)window.scrollTo({top,left,behavior:'auto'});
 };
 const ids=new Set(row.organization_ids||[]),selected=!ids.has(id);
 if(selected)ids.add(id);else ids.delete(id);
 row.organization_ids=[...ids];
 const check=button.closest('td')?.querySelector('[data-schools-checked]');
 if(check){row.schools_checked=false;check.checked=false;check.disabled=!ids.size;}
 button.classList.toggle('selected',selected);
 button.setAttribute('aria-pressed',String(selected));
 markDirty();restore();requestAnimationFrame(restore);
}
function validateRoomDraft(){
 roomErrors.clear();const seen=new Map();
 draft.items.forEach((row,i)=>{const room=row.room.trim();if(!room)roomErrors.set(i,'Введите номер аудитории');else if(seen.has(room)){roomErrors.set(i,'Номер повторяется');roomErrors.set(seen.get(room),'Номер повторяется');}else seen.set(room,i);});
 if(roomErrors.size){renderRoomRows();const index=roomErrors.keys().next().value;document.querySelector(`[data-room-index="${index}"][data-field="room"]`)?.focus();throw new Error('Проверьте выделенные номера аудиторий: '+roomErrors.get(index)+'.');}
 const empty=organizations().findIndex(o=>!o.name.trim()&&!o.code.trim());if(empty>=0){document.querySelector(`[data-organization-index="${empty}"]`)?.focus();throw new Error('Укажите школу в строке '+(empty+1)+' или удалите пустую строку.');}
}
function minuteTotal(subject,extra){
 const base=subject?.duration_minutes;
 if(!base)return 'Вручную';
 const total=Number(base)+Number(extra||0);
 return Number.isInteger(total)&&total>=base&&total<1440?'Всего '+total+' мин':'Проверьте время';
}
function renderRoomRows(){
 renderResultsDates();
 const target=document.getElementById('roomDraftTable');if(!target)return;
 const groups=subjectGroups();
 target.innerHTML=draft.items.length?`<div class="table-wrap"><table class="table room-assignment-table"><colgroup><col class="room-number-column"><col class="room-subject-column"><col class="room-role-column"><col class="room-class-column"><col class="room-time-column"><col class="room-schools-column"><col class="room-audio-column"><col class="room-actions-column"></colgroup><thead><tr><th>Кабинет</th><th>Предмет</th><th>Тип аудитории</th><th>Класс</th><th>Доп. время, мин</th><th>Школы на плакате</th><th>Инструкция</th><th></th></tr></thead><tbody>${draft.items.map((r,i)=>{
   const subject=A.data.subjects.find(x=>x.id===r.subject_id),group=groups.find(g=>g.items.some(x=>x.id===r.subject_id));
   const ready=subject?.audio_file&&A.data.media.some(m=>m.category==='instructions'&&m.name===subject.audio_file);
   return `<tr><td><select class="table-select ${roomErrors.has(i)?'input-invalid':''}" data-room-index="${i}" data-field="room" aria-label="Номер кабинета" aria-invalid="${roomErrors.has(i)}"><option value="">Выберите</option>${(A.data.room_registry||[]).map(item=>`<option value="${esc(item.number)}" ${r.room===item.number?'selected':''} ${draft.items.some((row,index)=>index!==i&&row.room===item.number)?'disabled':''}>${esc(item.number)}</option>`).join('')}</select>${roomErrors.has(i)?`<span class="field-error">${esc(roomErrors.get(i))}</span>`:''}</td><td><select class="table-select" data-room-group="${i}" aria-label="Предмет кабинета">${opts([['','Выберите предмет'],...groups.map(g=>[g.key,g.code+' · '+g.label])],group?.key||'')}</select>${!subject&&r.import_details?.subject_code?`<small class="import-field-note">Из PDF: ${esc(r.import_details.subject_code)} · ${esc(r.import_details.subject_name||'уточните предмет')}</small>`:''}</td><td>${group?.items.length>1?`<select class="table-select room-role-select" data-room-role="${i}" aria-label="Тип аудитории">${opts(group.items.map(x=>[x.id,roleLabels[x.room_role]]),r.subject_id)}</select>`:`<span class="room-role-label">${esc(roleLabels[subject?.room_role]||'—')}</span>`}</td><td class="room-class-cell"><input class="table-input" data-room-class="${i}" value="${esc(r.class_code??draft.meta.class_code??'')}" maxlength="3" aria-label="Класс аудитории ${esc(r.room)}">${r.class_category?.startsWith('ВП')?`<small title="Обозначение из ведомости; на бланке поле пустое">${esc(r.class_category)}</small>`:r.import_details?.class_missing?'<small class="import-field-note">Не найден</small>':''}</td><td><input type="number" step="1" min="0" max="1439" class="table-input" data-room-index="${i}" data-field="extra_minutes" aria-label="Дополнительное время, мин, аудитория ${esc(r.room)}" value="${esc(r.extra_minutes??0)}"><small class="time-total">${minuteTotal(subject,r.extra_minutes)}</small></td><td>${schoolReview(r,i)}<div class="organization-tags">${organizationTags(r,i)}</div></td><td>${!subject?badge('Нет предмета','amber'):!subject.audio_file?badge('Не назначена','muted'):ready?badge('Готова','green'):badge('Нет файла','amber')}</td><td>${btn('Удалить','remove-room','btn btn-quiet btn-small',`data-index="${i}"`)}</td></tr>`;
 }).join('')}</tbody></table></div>`:empty('Нет назначений на этот день',(A.data.room_registry||[]).length?'Выберите кабинеты и предметы.':'Сначала добавьте номера в реестр кабинетов.');
}
let displayConfig=null;
const displayPending=new Map();
const displayLabels={audio:'Аудиоинструкции',statuses:'Кнопки статусов',calls:'Кнопки вызова',auto_time:'Автоматический расчёт времени'};
function syncDisplay(config){
 if(config&&(!displayConfig||config.seq>=displayConfig.seq))displayConfig=config;
 for(const el of content.querySelectorAll('[data-display]')){
   const key=el.dataset.display;
   el.disabled=displayPending.has(key);
   el.checked=displayPending.get(key)??displayConfig?.[key]??true;
 }
}
window.addEventListener('ppe:display',event=>syncDisplay(event.detail));
function displayControls(){
 syncDisplay(A.data.display);
 const switches=Object.entries(displayLabels).map(([key,label])=>
   `<label><input type="checkbox" data-display="${key}" ${(displayPending.get(key)??displayConfig?.[key]??true)?'checked':''} ${displayPending.has(key)?'disabled':''}>${label}</label>`).join('');
 return card('Отображение в аудиториях','Изменения сразу видны во всех аудиториях и сохраняются для следующих дней.',
   `<div class="display-switches">${switches}</div>`,'','display-controls');
}
async function changeDisplay(el){
 const key=el.dataset.display,visible=el.checked;
 displayPending.set(key,visible);
 syncDisplay();
 try{
   const data=await api('/api/display-config',{method:'POST',body:{key,visible}});
   syncDisplay(data.display);
 }catch(error){toast(error.message,'error');}
 finally{displayPending.delete(key);syncDisplay();}
}
function rooms(){
 ensureDraft();const meta=draft.meta;
 const systemIds=new Set(['region_code','organization_code','ppe_code','class_code','room_number','subject_code','subject_short_name','exam_date_dd','exam_date_mm','exam_date_yy']);
 const extra=(A.data.template.fields||[]).filter(f=>f.type==='grid'&&!systemIds.has(f.id));
 content.innerHTML=heading('День и кабинеты','',btn('Сохранить изменения','save-rooms','btn btn-primary'))+displayControls()+`<div class="day-settings-layout">`+card('Параметры экзамена','',`<div class="card-body"><div class="day-code-fields">${[['Код региона','region_code'],['Код ППЭ','ppe_code'],['Класс','class_code']].map(([label,key])=>field(label,key,meta[key]||'','text',`data-meta="${key}"`)).join('')}</div><div class="day-date-fields">${dateWidget('Дата экзамена','exam_date',meta.exam_date||'','data-meta="exam_date"')}</div>${extra.length?`<details><summary>Дополнительные поля бланка</summary><div class="field-grid">${extra.map(f=>field(f.label||f.id,f.id,draft.values[f.id]||'','text',`data-value-id="${esc(f.id)}" maxlength="${f.cols}"`)).join('')}</div></details>`:''}</div>`)+card('Школы и коды','Выберите нужные школы тегами для каждой аудитории.',`<div id="organizationTable" class="school-directory-scroll" role="region" aria-label="Школы и коды" tabindex="0"></div><div class="card-footer">${btn('+ Добавить школу','add-organization','btn btn-small')}</div>`)+resultsDatesCard()+`</div>`+((A.data.import_drafts||[]).length?`<div class="notice import-pending-notice"><span><strong>Данные из PDF требуют номера аудитории: ${A.data.import_drafts.length}.</strong> Найденные сведения сохранены.</span>${btn('Уточнить данные','review-import-drafts','btn btn-small')}</div>`:'')+card('Назначения аудиторий','Выберите кабинеты из общего реестра. Теги школ попадут на плакат аудитории.',`<div id="roomDraftTable"></div><div class="card-footer actions">${btn('+ Назначить кабинет','add-room','btn',draft.items.length>=(A.data.room_registry||[]).length?'disabled':'')}<a class="btn btn-quiet" href="/admin/room-registry" data-nav="room-registry">Реестр кабинетов</a></div>`);
 renderOrganizations();renderRoomRows();
}
function renderRegistryRows(){
 const target=document.getElementById('registryGrid');if(!target)return;
 const pencil='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m15 5 4 4M4 20l4-1L20 7a2.8 2.8 0 0 0-4-4L4 15l-1 6Z"/></svg>';
 const trash='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7"/></svg>';
 target.innerHTML=draft.length?draft.map((item,i)=>`<div class="registry-room"><div class="registry-room-input"><input class="table-input" data-registry-index="${i}" value="${esc(item.number)}" maxlength="40" aria-label="Номер кабинета ${i+1}" placeholder="Номер" ${item.original_number!==undefined?'readonly':''}><div class="registry-room-actions">${btn(pencil,'edit-registry-room','icon-button registry-edit',`data-index="${i}" aria-label="Изменить номер кабинета ${esc(item.number||String(i+1))}" title="Изменить номер кабинета"`)}${btn(trash,'remove-registry-room','icon-button registry-delete',`data-index="${i}" aria-label="Удалить кабинет ${esc(item.number||String(i+1))}" ${item.assignments?'disabled title="Сначала уберите назначения кабинета на экзамены"':'title="Удалить кабинет"'}`)}</div></div><span class="subtext">${item.assignments?'Назначений по дням: '+item.assignments:'Можно назначать на любой день'}</span></div>`).join(''):empty('Реестр пока пуст','Добавьте номера кабинетов заранее.');
}
function registry(){
 ensureDraft();
 content.innerHTML=heading('Реестр кабинетов','Общий список для всех дней. Ярлыки для всего реестра доступны в верхней панели.',btn('Сохранить реестр','save-registry','btn btn-primary'))+card('Кабинеты','Карандаш — изменить номер во всех днях. Назначения и история сохранятся. После переименования скачайте новые ярлыки.',`<div class="card-body registry-grid" id="registryGrid"></div><div class="card-footer">${btn('+ Добавить кабинет','add-registry-room')}</div>`);
 renderRegistryRows();
}
function statusChips(subject){
 return selectedStatuses(subject).map(code=>{const d=A.data.event_types.find(d=>d.code===code);return d?`<span class="status-chip ${d.enabled?'':'is-off'}" title="${esc(d.enabled?d.label:'Выключено в каталоге событий: '+d.label)}">${esc(statusShort[code]||d.label)}${d.enabled?'':' · выкл.'}</span>`:'';}).join('')||'<span class="muted">Статусы не выбраны</span>';
}
function durationInput(subject,i){
 return `<input class="table-input subject-duration" type="number" min="1" step="1" max="1439" aria-label="Длительность, мин, ${esc(subject.full_name)}" data-subject-index="${i}" data-field="duration_minutes" value="${esc(subject.duration_minutes??'')}" placeholder="—">`;
}
function renderSubjectRows(){
 const el=document.getElementById('subjectDraftTable');if(!el)return;
 const query=filters.catalogSearch.toLowerCase();
 const rows=draft.map((subject,index)=>({subject,index})).filter(({subject:x})=>(filters.catalogKind==='all'||x.exam_kind===filters.catalogKind)&&(!query||(x.full_name+' '+x.code+' '+(roleLabels[x.room_role]||'')).toLowerCase().includes(query)));
 el.innerHTML=rows.length?`<div class="table-wrap catalog-table-wrap"><table class="table catalog-table"><thead><tr><th>Предмет</th><th>Аудитория</th><th>Длительность, мин</th><th>Статусы панели</th><th>Аудиоинструкция</th><th></th></tr></thead><tbody>${rows.map(({subject:x,index:i})=>`<tr data-catalog-row="${esc(x.id)}"><td><div class="subject-title"><span class="subject-code">${esc(x.code||'—')}</span><div><strong>${esc(x.full_name)}</strong><span class="subtext">${esc(examLabels[x.exam_kind]||'Свой вариант')} · на бланке: ${esc(x.short_name||'—')}</span></div></div></td><td><span class="role-badge role-${esc(x.room_role)}">${esc(roleLabels[x.room_role]||'Обычная')}</span></td><td>${durationInput(x,i)}</td><td><div class="status-chips">${statusChips(x)}</div></td><td><select class="table-select catalog-audio-select" data-subject-index="${i}" data-field="audio_file" aria-label="Инструкция: ${esc(x.full_name)}">${audioOptions('instructions',x.audio_file)}</select><span class="subtext">${esc(x.audio_group_label||A.data.catalog?.audio_groups[x.audio_group]||'Индивидуальная инструкция')}</span></td><td>${btn('Настроить','subject-statuses','btn btn-small',`data-index="${i}"`)}</td></tr>`).join('')}</tbody></table></div>`:empty('Предметы не найдены','Измените поиск или фильтр.');
}
function renderAudioGroups(){
 const labels={...(A.data.catalog?.audio_groups||{})};for(const subject of draft)if(subject.audio_group)labels[subject.audio_group]=subject.audio_group_label||labels[subject.audio_group]||subject.audio_group;const groups=Object.entries(labels);
 return `<details class="audio-group-details"><summary>Назначить одну инструкцию группе предметов</summary><p class="muted">Выберите файл один раз: он будет назначен всем вариантам этой группы. Индивидуальные назначения можно менять в таблице выше.</p><div class="audio-group-grid">${groups.map(([key,name])=>{const rows=draft.filter(s=>s.audio_group===key);const values=[...new Set(rows.map(s=>s.audio_file||''))];return `<label class="field">${esc(name)} <small>${rows.length} вариантов</small><select data-audio-group="${esc(key)}">${values.length>1?'<option value="__mixed__" selected>Разные назначения</option>':''}${audioOptions('instructions',values.length===1?values[0]:'')}</select></label>`;}).join('')}</div></details>`;
}
function mediaTable(category){
 const items=A.data.media.filter(m=>m.category===category);
 return items.length?`<div class="table-wrap"><table class="table"><thead><tr><th>Файл</th><th>Размер</th><th>Прослушивание</th><th></th></tr></thead><tbody>${items.map(m=>`<tr><td><span class="media-name">${esc(m.name)}</span></td><td>${(m.size/1048576).toFixed(2)} МБ</td><td><audio controls preload="none" class="media-audio" src="${esc(m.url)}"></audio></td><td>${btn('Удалить','delete-media','btn btn-quiet btn-small',`data-category="${category}" data-name="${esc(m.name)}"`)}</td></tr>`).join('')}</tbody></table></div>`:empty('Файлы ещё не загружены','MP3, WAV, OGG, M4A, AAC, FLAC · до 256 МБ.');
}
function upload(category){
 const instructions=category==='instructions';
 return `<div class="card-body upload-row"><label class="file-picker" for="upload-${category}"><span class="btn">${instructions?'Выбрать аудио или ZIP':'Выбрать аудиофайл'}</span><span id="filename-${category}" class="file-picker-name">Файл не выбран</span><input class="file-input-native" type="file" id="upload-${category}" accept=".mp3,.wav,.ogg,.m4a,.aac,.flac${instructions?',.zip':''}" aria-label="${instructions?'Аудиофайл или ZIP-архив':'Аудиофайл'}"></label>${btn('Загрузить','upload-media','btn btn-primary',`data-category="${category}"`)}<span class="inline-text">${instructions?'Аудио до 256 МБ · ZIP до 512 МБ':'До 256 МБ'}</span>${instructions?'<label class="check-label zip-replace" id="zipOptions" hidden><input type="checkbox" id="zipReplace">Заменять совпадающие файлы</label>':''}</div>`;
}
function subjects(){
 ensureDraft();
 const disabled=A.data.event_types.filter(d=>!d.enabled&&coreStatuses.includes(d.code));
 const tabs=[['all','Все'],['ege','ЕГЭ'],['oge','ОГЭ'],['custom','Свои']];
 content.innerHTML=heading('Предметы и инструкции','Готовые наборы статусов и инструкции для каждого типа аудитории.',btn('Сохранить справочник','save-subjects','btn btn-primary'))+`<div class="catalog-filters">${tabs.map(([key,label])=>btn(`${label} <span>${draft.filter(x=>key==='all'||x.exam_kind===key).length}</span>`,'catalog-filter','catalog-filter '+(filters.catalogKind===key?'active':''),`data-kind="${key}"`)).join('')}</div><details class="catalog-extra"><summary>Пресет и обмен справочником</summary><div class="actions">${btn('Пресет 2026','load-preset')}${btn('Импорт JSON','import-subjects')}${btn('Экспорт','export-subjects')}</div></details>`+(disabled.length?`<div class="notice catalog-notice">Выключены для всех панелей: <strong>${esc(disabled.map(d=>d.label).join(', '))}</strong>. <a href="/admin/events" data-nav="events">Настроить события</a></div>`:'')+card('Предметы и типы аудиторий','',`<div id="subjectDraftTable"></div><div class="card-footer">${btn('+ Свой предмет','add-subject')}</div>`)+card('Аудиоинструкции','Можно загрузить одну запись или ZIP с набором инструкций, затем назначить их предметам.',upload('instructions')+renderAudioGroups()+mediaTable('instructions'))+`<input type="file" id="subjectImport" accept="application/json,.json" hidden>`;
 renderSubjectRows();
}
function events(){
 ensureDraft();
 const placements=[['control','Управление'],['call','Вызов'],['special','Специальное меню']];
 const rows=draft.items.map((d,i)=>`<tr><td><span class="color-dot" style="background:${colors[d.color]}"></span> <strong>${esc(d.label)}</strong><span class="subtext">${esc(kindLabel[d.kind])}</span></td><td>${d.system_event?'<span class="inline-text">Уведомление системы</span>':`<select class="table-select" data-event-index="${i}" data-field="placement" aria-label="Расположение: ${esc(d.label)}">${opts(placements,d.placement)}</select>`}</td><td>${d.system_event?'<span class="inline-text">Отмена с панели</span>':`<label class="event-check"><input type="checkbox" data-event-index="${i}" data-field="enabled" ${d.enabled?'checked':''}>Включено</label><label class="event-check"><input type="checkbox" data-event-index="${i}" data-field="show_in_table" ${d.show_in_table?'checked':''} ${d.kind==='request'?'disabled':''}>Столбец штаба</label>`}</td><td><select class="table-select event-audio-select" data-sound-index="${i}" data-field="sound_file" aria-label="Звук: ${esc(d.label)}">${audioOptions('sounds',d.sound_file)}</select></td><td><input class="table-input volume-input" type="number" min="0" max="100" data-sound-index="${i}" data-field="volume" value="${Math.round(d.volume*100)}" aria-label="Громкость: ${esc(d.label)}"></td><td>${btn('▶','test-sound','btn btn-small',`data-index="${i}" aria-label="Проверить звук: ${esc(d.label)}"`)}${btn('Настроить','edit-event','btn btn-small',`data-code="${esc(d.code)}"`)}<span class="subtext">${esc(({info:'Обычный',warning:'Внимание',critical:'Срочный'})[d.severity])}</span></td></tr>`).join('');
 content.innerHTML=heading('Кнопки, события и звуки','Расположение, доступность и звуковое сопровождение в одном разделе.',`${btn('+ Создать событие','new-event')}${btn('Сохранить изменения','save-events','btn btn-primary')}${btn('Экспорт пресета','export-events')}`)+card('Каталог событий','Приоритет влияет на очередь: срочное сообщение поднимается выше и его сигнал прерывает текущий. Цвет настраивается отдельно.',`<div class="table-wrap"><table class="table events-table"><thead><tr><th>Событие</th><th>Расположение</th><th>Показывать</th><th>Звук</th><th>Громкость, %</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>`)+card('Общие настройки','Меню специальных действий открывается скрытым неподвижным удержанием.',`<div class="card-body field-grid two">${field('Удержание, секунд','hold',draft.hold_seconds,'number','min="3" max="15" data-notification="hold_seconds"')}${field('Общая громкость, %','volume',Math.round(draft.default_volume*100),'number','min="0" max="100" data-notification="default_volume"')}</div>`)+card('Библиотека сигналов','Загрузите файл и выберите его в строке события.',upload('sounds')+mediaTable('sounds'));
}
const uiLabels={'side-title':['Заголовки слева','Размер заголовков информационных блоков.'],'org-body':['Коды образовательных организаций','Размер основного текста.'],'date-body':['Дата ознакомления','Размер текста даты.'],'clock-font':['Часы','Размер цифр часов.'],'gap':['Расстояние между блоками','Отступы рабочего пространства.'],'left-w':['Ширина левой колонки','Информационные блоки слева от бланка.'],'bottom-h':['Минимальная высота нижней панели','Кнопки и управление аудио.'],'side-pad-pen':['Толщина карандаша','Толщина линии на рукописных областях.'],'side-pad-eraser':['Толщина ластика','Размер области стирания.']};
function appearance(){
 ensureDraft();
 content.innerHTML=heading('Настройки панели','Размеры рассчитаны на интерактивную панель; изменения применяются без перезагрузки.',`${btn('Сбросить размеры','reset-ui')}${btn('Сохранить настройки','save-ui','btn btn-primary')}`)+card('Размеры и инструменты','Все значения в пикселях.',`<div class="card-body">${Object.entries(uiLabels).map(([key,[label,desc]])=>`<div class="settings-row"><div><strong>${label}</strong><p>${desc}</p></div><input type="number" min="1" max="2000" value="${parseFloat(draft[key])||1}" data-ui="${key}" aria-label="${label}, пикселей"></div>`).join('')}</div>`)+card('Предпросмотр панели','Откройте конкретную аудиторию. Функции отправки на ней работают как на обычной панели.',`<div class="card-body actions"><select id="previewRoom" class="table-select" style="width:auto">${opts(A.data.rooms.map(r=>[r.number,'Аудитория '+r.number]),A.data.rooms[0]?.number)}</select>${btn('Открыть панель ↗','preview-board')}</div>`);
}
function mergeEvents(...lists){return [...new Map(lists.flat().map(e=>[e.id,e])).values()].sort((a,b)=>b.id-a.id);}
async function loadJournalHistory(id){
 if(journalLoads.has(id))return;journalLoads.add(id);const generation=journalVersions.get(id)||0;
 try{
   let after=0;const items=[];
   for(;;){const response=await api('/api/events?after='+after+'&session_id='+id);if(!Array.isArray(response.items))throw new Error('Не удалось загрузить историю дня');items.push(...response.items);if(!response.has_more)break;if(response.next_cursor<=after)throw new Error('Ошибка продолжения истории');after=response.next_cursor;}
   if((journalVersions.get(id)||0)!==generation)return;
   journalHistory.set(id,mergeEvents(items));
   if(window.document?.body&&page==='journal'&&A.data.session.id===id){A.data.events=mergeEvents(A.data.events,items);journal();}
 }catch(error){if(window.document?.body&&page==='journal'&&A.data.session.id===id){const node=document.getElementById('journalHistoryState');if(node)node.textContent=error.message;}}
 finally{if((journalVersions.get(id)||0)===generation)journalLoads.delete(id);}
}
function journalEventTable(items){return items.length?`<div class="table-wrap"><table class="table"><thead><tr><th>Время</th><th>Аудитория</th><th>Событие</th></tr></thead><tbody>${items.map(e=>`<tr class="${e.action==='cancelled'?'history-cancelled':''}"><td>${esc(dateTime(e.occurred_at))}</td><td><strong>${esc(e.room)}</strong></td><td>${e.action==='cancelled'?badge('Отмена','amber')+' ':''}${esc(e.label)}</td></tr>`).join('')}</tbody></table></div>`:empty('Событий нет');}
function journal(){
 const id=A.data.session.id,cached=journalHistory.get(id);
 if(cached){A.data.events=mergeEvents(cached,A.data.events);journalHistory.set(id,A.data.events);}
 const statuses=A.data.events.filter(e=>e.kind!=='request'&&e.action!=='cancelled'),alerts=A.data.events.filter(e=>e.kind==='request'||e.action==='cancelled');
 content.innerHTML=heading('Журнал событий','Архив выбранного дня. Просмотр не переключает панели.')+`<div class="journal-daybar"><label>День экзамена ${sessionSelect()}</label><span id="journalHistoryState" class="inline-text">${cached?'Вся история дня загружена':'Загружается полная история дня…'}</span></div>`+card('Итоги по аудиториям','Статусы и время их первоначальной передачи.',roomsTable(true))+card('История статусов и отметок',statuses.length+' записей',journalEventTable(statuses))+card('История вызовов и отмен',alerts.length+' записей',journalEventTable(alerts))+card('Обращения выбранного дня','Состояние и обработка заявок.',A.data.requests.length?`<div class="table-wrap"><table class="table"><thead><tr><th>Аудитория</th><th>Обращение</th><th>Состояние</th><th>Создано</th><th>Обработано</th><th>Кем</th></tr></thead><tbody>${A.data.requests.map(r=>`<tr><td>${esc(r.room)}</td><td>${esc(r.label)}</td><td>${requestBadge(r.state)}</td><td>${esc(dateTime(r.occurred_at))}</td><td>${esc(dateTime(r.done_at))}</td><td>${esc(r.actor||'—')}</td></tr>`).join('')}</tbody></table></div>`:empty('Обращений нет'));
 if(!cached&&!journalLoads.has(id))loadJournalHistory(id);
}
function render(){if(!A.data)return;A.mountAlerts?.(null);ensureDraft();({dashboard,rooms,'room-registry':registry,subjects,events,appearance,journal,updates:()=>window.PPEUpdates(content)}[page]||dashboard)();}
window.addEventListener('ppe:data',()=>{if(!A.data)return;if(page==='dashboard'&&document.getElementById('metrics'))updateDashboard();else if(!A.dirty){draft=null;render();}});
window.addEventListener('ppe:presence',updatePresence);

window.addEventListener('resize',fitRoomRows);
window.addEventListener('ppe:dirty',e=>{const label=document.getElementById('unsavedLabel');if(label)label.hidden=!e.detail;const activate=document.getElementById('activateDay');if(activate)activate.disabled=e.detail||A.data.session.id===A.data.active_session_id;});
function openModal(title,body){dayImportSequence++;dayImportPreview=null;dayImportFiles=[];modalReturnFocus=document.activeElement;document.getElementById('modalTitle').textContent=title;document.getElementById('modalBody').innerHTML=body;document.getElementById('modalLayer').hidden=false;document.querySelector('#modalLayer .modal').classList.remove('modal-import');setTimeout(()=>document.querySelector('#modalBody input, #modalBody select, #closeModal')?.focus(),0);}
function closeModal(){dayImportSequence++;dayImportPreview=null;dayImportFiles=[];document.getElementById('modalLayer').hidden=true;document.getElementById('modalBody').innerHTML='';modalReturnFocus?.focus?.();}
document.getElementById('closeModal').addEventListener('click',closeModal);
document.getElementById('modalLayer').addEventListener('click',e=>{if(e.target.id==='modalLayer')closeModal();});
document.addEventListener('keydown',e=>{const layer=document.getElementById('modalLayer');if(layer.hidden)return;if(e.key==='Escape')closeModal();if(e.key==='Tab'){const focusable=[...layer.querySelectorAll('button,input,select,textarea,a[href]')].filter(n=>!n.disabled);const first=focusable[0],last=focusable.at(-1);if(e.shiftKey&&document.activeElement===first){e.preventDefault();last?.focus();}else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first?.focus();}}});
function editEvent(code){
 const d=draft.items.find(d=>d.code===code)||{code:'',label:'',kind:'service',placement:'special',severity:'info',color:'blue',sound_file:'',volume:.7,enabled:true,show_in_table:true,sort_order:100};
 openModal(code?'Настройка события':'Новое событие',`<form id="eventForm" data-revision="${A.data.revision}"><div class="field-grid two">${field('Название события','label',d.label,'text','required maxlength="120"')}${field('Код латиницей','code',d.code,'text',`required pattern="[a-z][a-z0-9_]{1,63}" ${code?'readonly':''}`)}<label class="field">Тип<select name="kind" ${code?'disabled':''}>${opts(Object.entries(kindLabel),d.kind)}</select></label><label class="field">Расположение<select name="placement">${opts([['control','Управление'],['call','Вызов'],['special','Специальное меню']],d.placement||'special')}</select></label><label class="field">Приоритет<select name="severity">${opts([['info','Обычный'],['warning','Требует внимания'],['critical','Приоритетный']],d.severity)}</select></label><label class="field">Цвет<select name="color">${opts([['blue','Синий'],['green','Зелёный'],['amber','Янтарный'],['red','Красный'],['purple','Фиолетовый']],d.color)}</select></label><label class="field field-wide">Звук<select name="sound_file">${audioOptions('sounds',d.sound_file)}</select></label>${field('Громкость, %','volume',Math.round(d.volume*100),'number','min="0" max="100"')}${field('Порядок кнопки','sort_order',d.sort_order,'number','min="0" max="10000"')}<label class="check-label"><input name="enabled" type="checkbox" ${d.enabled?'checked':''}>Событие включено</label><label class="check-label"><input name="show_in_table" type="checkbox" ${d.show_in_table?'checked':''}>Отдельный столбец в штабе</label></div><div class="modal-actions">${btn('Отмена','close-modal')}<button class="btn btn-primary" type="submit">Применить в список</button></div><input type="hidden" name="original_kind" value="${esc(code?d.kind:'')}"></form>`);
}
function subjectStatuses(index){
 const subject=index<0?{id:'subject_'+PPE.id().replaceAll('-','').slice(-16),full_name:'',short_name:'',code:'',audio_file:'',profile:'standard',status_codes:null,exam_kind:'custom',room_role:'standard',preset_key:'',audio_group:''}:draft[index];
 const selected=selectedStatuses(subject),base=baseStatuses(subject);
 const candidates=subject.preset_key?[...new Set([...base,...selected.filter(c=>!coreStatuses.includes(c))])]:A.data.event_types.filter(d=>d.kind==='status').map(d=>d.code);
 const defs=A.data.event_types.filter(d=>candidates.includes(d.code)&&d.kind!=='request'&&d.placement!=='special');
 openModal(index<0?'Свой предмет':subject.full_name,`<form id="subjectForm" data-index="${index}"><div class="field-grid two">${field('Название','full_name',subject.full_name,'text','required maxlength="200"')}${field('Сокращение на бланке','short_name',subject.short_name,'text','maxlength="20"')}${field('Код предмета','code',subject.code,'text','maxlength="20"')}<label class="field">Экзамен<select name="exam_kind" ${subject.preset_key?'disabled':''}>${opts(Object.entries(examLabels),subject.exam_kind)}</select></label></div><p class="subject-modal-role">Тип аудитории: <strong>${esc(roleLabels[subject.room_role])}</strong></p><h3>Статусы панели</h3><label class="check-label"><input type="checkbox" name="automatic" ${subject.status_codes===null||JSON.stringify([...selected].sort())===JSON.stringify([...base].sort())?'checked':''}>Набор по пресету</label><div class="subject-status-options">${defs.map(d=>d.enabled?`<label class="check-label"><input type="checkbox" name="status_code" value="${esc(d.code)}" ${selected.includes(d.code)?'checked':''}>${esc(d.label)}</label>`:`<div class="disabled-status">○ ${esc(d.label)}<small>Выключено для всех в каталоге событий</small></div>`).join('')}</div><div class="field-grid two"><label class="field field-wide">Инструкция<select name="audio_file">${audioOptions('instructions',subject.audio_file)}</select></label></div><p class="muted">Для изменения общего звукового сигнала используйте «Кнопки, события и звуки».</p><div class="modal-actions">${index>=0?btn('Удалить предмет','remove-subject','btn btn-danger',`data-index="${index}"`):''}${btn('Отмена','close-modal')}<button type="submit" class="btn btn-primary">Применить в справочник</button></div></form>`);
}
async function showPreset(preset=A.data.catalog){
 if(A.dirty)throw new Error('Сохраните текущий справочник перед применением пресета.');
 presetFile=preset;presetPreview=null;
 openModal('Готовый пресет предметов',`<form id="presetForm"><p><strong>${esc(preset.title||'Импортированный пресет')}</strong> · ${esc(preset.version||'')}</p><p class="muted">Будут добавлены недостающие варианты. Существующие ID, назначения кабинетов и аудиофайлы сохранятся.</p><label class="check-label"><input id="presetReset" type="checkbox">Восстановить статусы и названия имеющихся предметов по пресету</label><div id="presetCounts" class="preset-counts">Подготовка предпросмотра…</div><div class="modal-actions">${btn('Скачать JSON пресета','export-preset')}${btn('Отмена','close-modal')}<button type="submit" class="btn btn-primary" disabled>Применить в форму</button></div></form>`);
 await refreshPresetPreview();
}
async function refreshPresetPreview(){
 const sequence=++presetSequence,form=document.getElementById('presetForm');if(!form)return;
 const button=form.querySelector('[type="submit"]');button.disabled=true;
 try{const response=await api('/api/subject-presets/preview',{method:'POST',body:{preset:presetFile,reset_defaults:document.getElementById('presetReset').checked}});if(sequence!==presetSequence||!form.isConnected)return;presetPreview=response;const c=response.counts;document.getElementById('presetCounts').textContent=`Будет добавлено: ${c.created}. Обновлено: ${c.updated}. Без изменений: ${c.unchanged}.`;button.disabled=false;}
 catch(error){if(form.isConnected)document.getElementById('presetCounts').textContent=error.message;}
}
function downloadJSON(value,name){const blob=new Blob([JSON.stringify(value,null,2)],{type:'application/json'}),url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
function newSession(){
 openModal('Подготовка нового дня',`<form id="newSessionForm">
 <div class="field-grid two">
   ${field('Название','name','','text','placeholder="Основной день экзамена"')}
   ${dateWidget('Дата экзамена','exam_date','','required')}
   <div class="field-wide new-day-options">
     <label class="check-label"><input type="checkbox" name="clone">Скопировать данные и назначения текущего дня</label>
     <label id="newDayActivation" class="check-label"><input type="checkbox" name="activate" checked>Сделать новый день активным</label>
   </div>
 </div>
 <div class="new-day-pdf">
   <div class="day-import-upload">
     <label class="file-picker"><input id="dayImportFiles" type="file" accept="application/pdf,.pdf" multiple><span>Добавить PDF</span></label>
     <span id="dayImportFileNames" class="muted">Необязательно · добавляйте PDF по очереди</span>
     ${btn('Проверить PDF','preview-day-import','btn btn-small','disabled')}
     ${btn('Убрать все','remove-new-day-pdf','btn btn-quiet btn-small','hidden')}
   </div>
   <p class="muted">Из PDF заполнятся дата, ППЭ, аудитории, предметы и школы. Данные текущего дня при этом не копируются.</p>
 </div>
 <div id="dayImportResult" aria-live="polite"></div>
 <div class="modal-actions new-day-actions">
   ${btn('Отмена','close-modal')}<button type="submit" id="createDayButton" class="btn btn-primary">Создать и активировать</button>
 </div></form>`);
}
function updateNewDayActivation(form){
 document.getElementById('createDayButton').textContent=form.elements.activate.checked?'Создать и активировать':'Создать день';
}
function syncNewDayPdfControls(hasFiles){
 const form=document.getElementById('newSessionForm');if(!form)return;
 const cloning=form.elements.clone,date=form.elements.exam_date,picker=form.querySelector('[data-date-picker]'),creating=document.getElementById('createDayButton');
 if(hasFiles&&form.dataset.fromPdf!=='true'){
   form.dataset.previousClone=String(cloning.checked);form.dataset.previousDate=date.value;
   cloning.checked=false;date.value='';if(picker)picker.value='';
 }
 if(!hasFiles&&form.dataset.fromPdf==='true'){
   cloning.checked=form.dataset.previousClone==='true';date.value=form.dataset.previousDate||'';if(picker)picker.value=dateISO(date.value);
 }
 form.dataset.fromPdf=String(hasFiles);if(!hasFiles)form.dataset.pdfChecking='false';cloning.disabled=hasFiles;date.readOnly=hasFiles&&(!!dayImportPreview?.meta.exam_date||form.dataset.pdfChecking==='true');if(picker)picker.disabled=date.readOnly;
 creating.disabled=hasFiles&&(!dayImportPreview?.new_session||!dayImportCanSave());
 updateNewDayActivation(form);
 const check=form.querySelector('[data-action="preview-day-import"]');check.disabled=!hasFiles||form.dataset.pdfChecking==='true';
 form.querySelector('[data-action="remove-new-day-pdf"]').hidden=!hasFiles;
}
function addDayImportFiles(files){
 const key=file=>JSON.stringify([file.name,file.size,file.lastModified]);
 const known=new Set(dayImportFiles.map(key)),added=[];
 for(const file of files){if(!known.has(key(file))){known.add(key(file));added.push(file);}}
 if(!added.length)return false;
 const combined=[...dayImportFiles,...added];
 if(combined.some(file=>!file.name.toLowerCase().endsWith('.pdf')))throw new Error('Выберите файлы в формате PDF.');
 if(combined.length>12||combined.some(file=>file.size>60*1048576)||combined.reduce((n,file)=>n+file.size,0)>200*1048576)throw new Error('До 12 PDF: до 60 МБ на файл и до 200 МБ за загрузку.');
 dayImportFiles=combined;
 return true;
}
function renderDayImportFiles(){
 const target=document.getElementById('dayImportFileNames');if(!target)return;
 target.innerHTML=dayImportFiles.length?`<span class="pdf-file-count">PDF: ${dayImportFiles.length}</span>`+dayImportFiles.map((file,index)=>`<span class="pdf-file-chip"><span>${esc(file.name)}</span>${btn('×','remove-day-import-file','pdf-file-remove',`data-index="${index}" aria-label="Убрать ${esc(file.name)}"`)}</span>`).join(''):document.getElementById('newSessionForm')?'Необязательно · добавляйте PDF по очереди':'Файлы не выбраны';
}
async function refreshDayImportFiles(){
 dayImportSequence++;dayImportPreview=null;
 renderDayImportFiles();document.getElementById('dayImportResult').innerHTML='';
 const form=document.getElementById('newSessionForm'),hasFiles=dayImportFiles.length>0;
 const button=document.querySelector('[data-action="preview-day-import"]');
 button.disabled=!hasFiles;button.textContent=form?'Проверить PDF':'Проверить файлы';
 if(form){
   form.dataset.pdfChecking='false';syncNewDayPdfControls(hasFiles);
   if(hasFiles)await previewDayImport(button);
   else document.querySelector('#modalLayer .modal').classList.remove('modal-import');
 }
}
function dayImportDecisions(){
 const decisions={};
 for(const node of document.querySelectorAll('[data-import-row]')){
   const level=node.querySelector('[data-import-class]');
   decisions[node.dataset.importRow]={include:node.querySelector('[data-import-include]').checked,room:node.querySelector('[data-import-room]').value.trim(),subject_id:node.querySelector('[data-import-subject]').value,class_code:level.value,class_reviewed:level.dataset.edited==='true',replace:node.querySelector('[data-import-replace]')?.checked||false};
 }
 return decisions;
}
function importRoomKey(value){return /^\d+$/.test(value)?value.replace(/^0+(?=\d)/,''):value;}
function dayImportCanSave(){
 if(!dayImportPreview)return false;
 if(dayImportPreview.metadata_only)return true;
 const selected=[...document.querySelectorAll('[data-import-row]')].filter(n=>n.querySelector('[data-import-include]').checked);
 return selected.length>0&&selected.every(n=>n.dataset.blocked!=='true');
}
function updateDayImportSelection(){
 const p=dayImportPreview;if(!p)return;
 let assigned=0,partial=0,pending=0,chosen=0;
 for(const node of document.querySelectorAll('[data-import-row]')){
   const row=p.rows.find(r=>r.key===node.dataset.importRow);if(!row)continue;
   const include=node.querySelector('[data-import-include]').checked;
   const number=node.querySelector('[data-import-room]').value.trim(),subject=node.querySelector('[data-import-subject]').value,level=node.querySelector('[data-import-class]');
   const classMissing=row.import_details.class_missing&&level.dataset.edited!=='true'&&level.value===row.class_code;
   const incomplete=!subject||classMissing||row.import_details.school_review||!row.schools.length||row.schools.some(o=>!o.name||!o.code);
   const old=(p.target_rooms||[]).find(r=>number&&importRoomKey(r.number)===importRoomKey(number));
   const changed=!!(old?.subject_id&&subject&&subject!==old.subject_id);
   const replacement=node.querySelector('[data-import-replace]'),replacementLabel=replacement.closest('label');
   replacementLabel.hidden=!changed;replacement.disabled=!!old?.has_history;
   replacementLabel.querySelector('span').textContent=old?.has_history?'Замена предмета недоступна: есть история':'Подтверждаю замену назначения';
   const blocked=!!row.blockers.length||(changed&&(!replacement.checked||replacement.disabled));
   node.dataset.blocked=String(blocked);
   node.classList.toggle('import-row-partial',include&&(incomplete||!number));
   const label=node.querySelector('[data-import-state]');
   label.textContent=!include?'Пропустится':blocked?'Требует выбора':!number?'Сохранится для уточнения':incomplete?'Добавится частично':row.status==='unchanged'?'Уже есть':row.status==='update'?'Дополнится':'Добавится полностью';
   label.className='badge badge-'+(!include?'muted':blocked||incomplete||!number?'amber':'green');
   const notes=row.issues.filter(v=>!(v.startsWith('Класс не найден')&&!classMissing)&&!(v.startsWith('Предмет или тип')&&subject)&&!(v.startsWith('Номер аудитории')&&number));
   node.querySelector('[data-import-notes]').innerHTML=notes.map(v=>'<small class="import-field-note">'+esc(v)+'</small>').join('');
   if(include){chosen++;if(!number)pending++;else{assigned++;if(incomplete)partial++;}}
 }
 const summary=document.getElementById('dayImportSelection');
 if(summary)summary.textContent=p.metadata_only?'Будет обновлён справочник школ.':`К сохранению: ${assigned} аудиторий${partial?' (частично: '+partial+')':''}${pending?'; для уточнения: '+pending:''}. Пропустить: ${p.rows.length-chosen}.`;
 const apply=document.querySelector('[data-action="apply-day-import"]');if(apply)apply.disabled=!dayImportCanSave();
 const form=document.getElementById('newSessionForm');
 if(form?.dataset.fromPdf==='true')form.querySelector('[type="submit"]').disabled=form.dataset.pdfChecking==='true'||!dayImportCanSave();
}
function dayImportResultMessage(result){
 if(result.metadata_only)return 'Справочник школ обновлён.';
 return `Сохранено аудиторий: ${result.imported}${result.partial?' (частично: '+result.partial+')':''}.${result.drafts?' Для уточнения сохранено: '+result.drafts+'.':''}${result.skipped?' Пропущено: '+result.skipped+'.':''}${result.ppe_change?' Код ППЭ изменён на '+result.ppe_change.to+'.':''}`;
}
async function saved(message){A.setDirty(false);draft=null;await A.refresh(true);toast(message);}
function confirmDayAction(operation){
 const day=A.data.session,remove=operation==='delete';
 if(remove&&day.id===A.data.active_session_id)throw new Error('Сначала сделайте активным другой день.');
 openModal(remove?'Удалить день?':'Очистить день?',`<form id="dayActionForm" data-operation="${operation}" data-session-id="${day.id}" data-revision="${A.data.revision}"><p class="day-action-name">${esc(day.name)}</p>${A.dirty?'<p class="notice">Несохранённые изменения формы будут отменены.</p>':''}<p>${remove?'День будет удалён вместе с назначениями аудиторий, статусами, обращениями и историей.':'Будут удалены назначения аудиторий, школы с кодами, дата ознакомления с результатами, статусы, обращения и история. Сам день и остальные параметры сохранятся.'}</p>${!remove&&day.id===A.data.active_session_id?'<p class="notice">Это активный день. Открытые панели покажут, что аудитории не назначены.</p>':''}<p class="muted">Общие справочники, аудиофайлы и шаблон бланка сохранятся. Перед действием автоматически создаётся резервная копия базы.</p><div class="modal-actions">${btn('Отмена','close-modal')}<button type="submit" class="btn btn-danger">${remove?'Удалить день':'Очистить день'}</button></div></form>`);
}
function showDayImport(){
 if(A.dirty)throw new Error('Сначала сохраните изменения дня.');
 openModal('Импорт экзаменационного дня',`<div class="day-import-target">${esc(A.data.session.name)}</div><p class="muted">Загрузите один или несколько PDF с формами ППЭ. Приложение объединит сведения из списков участников и протоколов. Найденные аудитории и школы добавятся к дню, недостающие поля можно заполнить вручную. Дата должна совпадать с выбранным днём. Код ППЭ можно обновить при импорте; предметы могут отличаться.</p><div class="day-import-upload"><label class="file-picker"><input id="dayImportFiles" type="file" accept="application/pdf,.pdf" multiple><span>Добавить PDF</span></label><span id="dayImportFileNames" class="muted">Файлы не выбраны</span>${btn('Проверить файлы','preview-day-import','btn btn-primary')}</div><div id="dayImportResult" aria-live="polite"></div>`);
 document.querySelector('#modalLayer .modal').classList.add('modal-import');
}
async function previewDayImport(button){
 const files=[...dayImportFiles];
 if(!files.length)throw new Error('Выберите PDF-файлы.');
 if(files.length>12||files.some(f=>f.size>60*1048576)||files.reduce((n,f)=>n+f.size,0)>200*1048576)throw new Error('До 12 PDF: до 60 МБ на файл и до 200 МБ за загрузку.');
 const sequence=++dayImportSequence,id=A.data.session.id,newDay=!!document.getElementById('newSessionForm');
 dayImportPreview=null;if(newDay){document.getElementById('newSessionForm').dataset.pdfChecking='true';syncNewDayPdfControls(true);}document.getElementById('dayImportResult').innerHTML='<div class="import-progress" role="status">Читаем формы и проверяем аудитории…</div>';
 const body=new FormData();for(const file of files)body.append('files',file);
 button.disabled=true;button.textContent='Проверка…';
 try{
   const response=await api(newDay?'/api/sessions/import/preview':'/api/sessions/'+id+'/import/preview',{method:'POST',body,timeout:300000});
   if(sequence!==dayImportSequence||!document.getElementById('dayImportResult'))return;
   setDayImportPreview(response);
 }catch(error){
   if(sequence!==dayImportSequence||!document.getElementById('dayImportResult'))return;
   document.getElementById('dayImportResult').innerHTML=`<div class="notice import-error">${esc(error.message)}</div>`;
   if(newDay){document.getElementById('newSessionForm').dataset.pdfChecking='false';syncNewDayPdfControls(true);}
   throw error;
 }finally{if(sequence===dayImportSequence&&button.isConnected){button.disabled=!dayImportFiles.length;button.textContent=newDay?'Проверить PDF':'Проверить файлы';}}
}
function setDayImportPreview(response){
 dayImportPreview=response;
 const form=document.getElementById('newSessionForm');
 if(form&&response.new_session){
   const date=form.querySelector('[name="exam_date"]');form.dataset.pdfChecking='false';date.value=response.meta.exam_date;
   const picker=form.querySelector('[data-date-picker]');if(picker)picker.value=dateISO(date.value);
   document.querySelector('#modalLayer .modal').classList.add('modal-import');syncNewDayPdfControls(true);
 }
 renderDayImportPreview();
}
function importPpeNotice(p){
 const options=p.ppe_options||[],change=p.ppe_change,other=p.other_ppe_files||[];
 return (options.length>1?`<div class="import-ppe-selector"><label>ППЭ из загруженных файлов<select id="dayImportPpe" aria-label="Выбор ППЭ для импорта">${opts(options.map(o=>[o.code,'ППЭ '+o.code+' · файлов: '+o.files]),p.meta.ppe_code)}</select></label><span id="dayImportReviewState" role="status">В этом импорте используются файлы выбранного ППЭ.</span></div>`:'')+(change?`<div class="ppe-change-notice"><strong>Смена ППЭ: ${esc(change.from)} → ${esc(change.to)}</strong><p>При применении импорта код ППЭ выбранного дня изменится на ${esc(change.to)}. ${p.session_id===A.data.active_session_id?'Открытые панели получат обновление автоматически.':'Панели будут использовать этот код после активации дня.'}</p></div>`:'')+(other.length?`<details class="import-files other-ppe-files"><summary>Файлы других ППЭ: ${other.length}</summary><ul>${other.map(f=>`<li>${esc(f.filename)} — ППЭ ${esc(f.ppe_code)}</li>`).join('')}</ul><p>Для их просмотра выберите соответствующий ППЭ выше.</p></details>`:'');
}
async function reviewDayImportPpe(select){
 const previous=dayImportPreview;if(!previous)return;
 const sequence=++dayImportSequence,form=document.getElementById('newSessionForm');dayImportPreview=null;
 for(const node of document.querySelectorAll('#dayImportResult input,#dayImportResult select,#dayImportResult button'))node.disabled=true;
 const state=document.getElementById('dayImportReviewState');if(state)state.textContent='Обновляем предпросмотр…';
 if(form){form.dataset.pdfChecking='true';syncNewDayPdfControls(true);}
 try{
   const response=await api('/api/sessions/import/review',{method:'POST',body:{token:previous.token,ppe_code:select.value}});
   if(sequence!==dayImportSequence||!document.getElementById('dayImportResult'))return;
   setDayImportPreview(response);
 }catch(error){
   if(sequence===dayImportSequence&&document.getElementById('dayImportResult')){setDayImportPreview(previous);toast(error.message,'error');}
 }
}
function renderDayImportPreview(){
 const p=dayImportPreview;if(!p)return;
 const rejected=p.rejected_files.map(f=>`<li><strong>${esc(f.filename)}</strong>: ${esc(f.reason)}</li>`).join('');
 const rows=p.rows.map(r=>{
   const source=r.import_sources.map(s=>`${s.file}, стр. ${s.page}${s.form?' · '+s.form:''}`).join('\n');
   return `<tr data-import-row="${esc(r.key)}" class="${r.blockers.length?'import-row-error':r.conflict?'import-row-conflict':''}">
   <td><input type="checkbox" data-import-include ${!r.conflict&&!r.blockers.length?'checked':''} ${r.blockers.length?'disabled':''} aria-label="Добавить аудиторию ${esc(r.room||'без номера')}"></td>
   <td><input class="import-room-input" data-import-room value="${esc(r.room)}" list="dayImportRooms" maxlength="40" placeholder="Номер" aria-label="Номер аудитории" title="${esc(source)}"></td>
   <td><small>${esc(examLabels[r.exam_kind]||'Вид экзамена не определён')} · ${esc(r.subject_code||'Код не найден')}${r.subject_name?' · '+esc(r.subject_name):''}</small><select data-import-subject aria-label="Предмет аудитории ${esc(r.room)}">${opts([['','Выбрать позже'],...r.subject_choices.map(s=>[s.id,s.label+(['preparation','conduct'].includes(s.role)?' · '+roleLabels[s.role]:'')])],r.subject_id)}</select>${r.old_subject?`<small>В дне: ${esc(r.old_subject)}</small>`:''}</td>
   <td><input class="import-class-input" data-import-class value="${esc(r.class_code)}" maxlength="3" placeholder="Пусто" aria-label="Класс аудитории ${esc(r.room)}">${r.class_category?.startsWith('ВП')?`<small>${esc(r.class_category)} · на бланке пусто</small>`:''}</td>
   <td>${r.schools.map(o=>`<span class="import-school">${esc(o.name||'Название не найдено')}${o.code?' — <strong>'+esc(o.code)+'</strong>':' <small class="import-field-note">Код не найден</small>'}</span>`).join('')||'<span class="muted">Выбрать после импорта</span>'}</td>
   <td><span data-import-state class="badge"></span><div data-import-notes></div>${r.conflict_reasons.map(v=>`<small class="import-field-note">${esc(v)}</small>`).join('')}${r.blockers.map(v=>`<small class="field-error">${esc(v)}</small>`).join('')}${r.partial?`<details class="import-row-sources"><summary>Источники</summary><small>${esc(source).replaceAll('\n','<br>')}</small></details>`:''}<label class="check-label import-replace" hidden><input type="checkbox" data-import-replace><span>Подтверждаю замену назначения</span></label></td></tr>`;
 }).join('');
 document.getElementById('dayImportResult').innerHTML=`${importPpeNotice(p)}<div class="import-summary"><strong>${esc(p.meta.exam_date||'Дата не найдена')} · ППЭ ${esc(p.meta.ppe_code||'не указан')}</strong><span>Принято файлов: ${p.accepted_files.length}. Найдено назначений: ${p.rows.length}. Новых школ: ${p.counts.organizations_added}.</span></div>
 <details class="import-files"><summary>Принятые файлы</summary><ul>${p.accepted_files.map(f=>`<li>${esc(f.filename)}${f.pages?' — '+f.pages+' стр.':''}, назначений: ${f.rooms}</li>`).join('')}</ul></details>
 ${rejected?`<div class="notice import-error"><strong>Эти файлы не будут применены</strong><ul>${rejected}</ul></div>`:''}
 ${p.warnings.length?`<details class="notice import-warnings"><summary>Замечания к источникам: ${p.warnings.length}</summary><ul>${p.warnings.map(w=>`<li>${esc(w)}</li>`).join('')}</ul></details>`:''}
 ${rows?`<datalist id="dayImportRooms">${(p.room_registry||[]).map(n=>`<option value="${esc(n)}"></option>`).join('')}</datalist><div class="table-wrap import-table-wrap"><table class="table import-table"><thead><tr><th>Добавить</th><th>Аудитория</th><th>Экзамен / предмет</th><th>Класс</th><th>Школы и коды</th><th>Результат</th></tr></thead><tbody>${rows}</tbody></table></div>`:'<p class="notice">В файле найден справочник школ. Назначения аудиторий можно добавить позднее.</p>'}
 <div id="dayImportSelection" class="import-selection-summary" aria-live="polite"></div>${p.new_session?'':`<div class="modal-actions">${btn('Отмена','close-modal')}${btn(p.ppe_change?'Добавить и сменить ППЭ':p.metadata_only?'Добавить школы':'Сохранить данные','apply-day-import','btn btn-primary')}</div>`}`;
 updateDayImportSelection();
}
async function reviewSavedImport(){
 if(A.dirty)throw new Error('Сначала сохраните изменения дня.');
 showDayImport();
 const response=await api('/api/sessions/'+A.data.session.id+'/import/drafts/preview');
 setDayImportPreview(response);
}
async function applyDayImport(button){
 const p=dayImportPreview;if(!p)throw new Error('Сначала проверьте PDF-файлы.');
 const decisions=dayImportDecisions();
 button.textContent='Добавление…';
 const result=await api('/api/sessions/'+p.session_id+'/import/apply',{method:'POST',body:{token:p.token,decisions,confirm_ppe_change:!!p.ppe_change},timeout:60000});
 closeModal();await saved(dayImportResultMessage(result));
}
window.addEventListener('ppe:day-action',event=>{const id=event.detail.session_id;journalVersions.set(id,(journalVersions.get(id)||0)+1);journalHistory.delete(id);journalLoads.delete(id);});
const actions={
 'import-day':()=>showDayImport(),
 'review-import-drafts':()=>reviewSavedImport(),
 'remove-new-day-pdf':()=>{dayImportFiles=[];document.getElementById('dayImportFiles').value='';return refreshDayImportFiles();},
 'remove-day-import-file':button=>{const index=Number(button.dataset.index);if(!Number.isInteger(index)||index<0||index>=dayImportFiles.length)return;dayImportFiles.splice(index,1);return refreshDayImportFiles();},
 'clear-day':()=>confirmDayAction('clear'),
 'delete-day':()=>confirmDayAction('delete'),
 'preview-day-import':button=>previewDayImport(button),
 'apply-day-import':button=>applyDayImport(button),
 'enable-sound':()=>A.sound.enable({manual:true}),
 'save-rooms':async()=>{validateRoomDraft();await api('/api/rooms',{method:'POST',body:{...draft,expected_revision:A.data.revision}});await saved('Данные и кабинеты сохранены. Панели получают обновление.');},
 'save-registry':async()=>{const numbers=draft.map(row=>row.number.trim());if(numbers.some(n=>!n)||new Set(numbers).size!==numbers.length)throw new Error('Заполните номера кабинетов без повторений.');const renamed=draft.some(row=>row.original_number!==undefined&&row.number.trim()!==row.original_number);await api('/api/room-registry',{method:'POST',body:{items:draft,expected_revision:A.data.revision}});await saved(renamed?'Номера изменены. Назначения и история сохранены. Скачайте новые ярлыки.':'Реестр кабинетов сохранён. Ярлыки доступны в верхней панели.');},
 'edit-registry-room':button=>{const input=document.querySelector(`[data-registry-index="${Number(button.dataset.index)}"]`);if(input){input.readOnly=false;input.focus({preventScroll:true});input.select();}},
 'add-registry-room':()=>{draft.push({number:'',assignments:0});markDirty();renderRegistryRows();document.querySelector(`[data-registry-index="${draft.length-1}"]`)?.focus();},
 'remove-registry-room':button=>{const index=Number(button.dataset.index);if(draft[index]?.assignments)throw new Error('Сначала уберите назначения кабинета на экзамены.');draft.splice(index,1);markDirty();renderRegistryRows();},
 'add-room':()=>{draft.items.push({room:'',subject_id:'',organization_ids:[]});markDirty();renderRoomRows();},
 'remove-room':button=>{draft.items.splice(Number(button.dataset.index),1);markDirty();renderRoomRows();},
 'add-subject':()=>subjectStatuses(-1),
 'remove-subject':button=>{if(!confirm('Удалить предмет из справочника? Назначенный кабинету предмет удалить нельзя.'))return;draft.splice(Number(button.dataset.index),1);markDirty();closeModal();subjects();},
 'save-subjects':async()=>{await api('/api/subjects',{method:'POST',body:{items:draft,expected_revision:A.data.revision}});await saved('Справочник сохранён. Панели обновляются.');},
 'subject-statuses':button=>subjectStatuses(Number(button.dataset.index)),
 'new-event':()=>editEvent(''),
 'edit-event':button=>editEvent(button.dataset.code),
 'close-modal':closeModal,
 'new-session':newSession,
 'add-organization':()=>{organizations().push({id:'org_'+PPE.id(),name:'',code:''});markDirty();renderOrganizations();const scroll=document.getElementById('organizationTable');scroll.scrollTop=scroll.scrollHeight;scroll.querySelector(`[data-organization-index="${organizations().length-1}"][data-field="name"]`)?.focus({preventScroll:true});},
 'remove-organization':button=>{const [item]=organizations().splice(Number(button.dataset.index),1);for(const row of draft.items){if(row.organization_ids?.includes(item.id))row.schools_checked=false;row.organization_ids=(row.organization_ids||[]).filter(id=>id!==item.id);}markDirty();renderOrganizations();renderRoomRows();},
 'toggle-organization':toggleOrganization,
 'export-events':()=>downloadJSON({schema_version:1,preset_id:'ppe-events-custom',version:'2026.3',notifications:{hold_seconds:draft.hold_seconds,default_volume:draft.default_volume},items:draft.items.map(d=>({...d,sound_file:d.sound_file==='@tone'?'@tone':''}))},'ppe-events-preset.json'),
 'catalog-filter':button=>{filters.catalogKind=button.dataset.kind;subjects();},
 'load-preset':()=>showPreset(),
 'export-preset':()=>downloadJSON(presetFile||A.data.catalog,'ppe-exams-2026.json'),
 'save-events':async()=>{await api('/api/event-settings',{method:'POST',body:{items:draft.items,notifications:{hold_seconds:draft.hold_seconds,default_volume:draft.default_volume},expected_revision:A.data.revision}});await saved('Кнопки, события и звуки сохранены');},
 'activate-session':async()=>{if(A.dirty)throw new Error('Сначала сохраните изменения дня.');await api('/api/sessions/'+A.data.session.id+'/activate',{method:'POST'});await saved('День сделан активным. Панели получают обновление.');},
 'request-state':async button=>{if(button.dataset.state==='cancelled'&&!confirm('Отменить заявку? Действие сохранится в истории.'))return;await api('/api/requests/update',{method:'POST',body:{id:button.dataset.id,state:button.dataset.state,revision:Number(button.dataset.revision)}});await A.refresh();toast('Состояние заявки обновлено');},
 'request-audit':async button=>{const r=await api('/api/audit/'+button.dataset.id);openModal('История обработки заявки',r.items.length?`<div>${r.items.map(x=>`<p><strong>${esc(stateLabel[x.action.replace('request.','')]||x.action)}</strong><br><span class="muted">${esc(x.actor)} · ${esc(dateTime(x.at))}</span></p>`).join('')}</div>`:empty('Действий пока нет','Импортированные заявки сохраняют состояние, подробной истории прежняя версия не содержала.'));},
 'upload-media':async button=>{
   const category=button.dataset.category,file=document.getElementById('upload-'+category).files?.[0];
   if(!file)throw new Error('Выберите файл');
   const zip=category==='instructions'&&file.name.toLowerCase().endsWith('.zip');
   if(!zip&&A.data.media.some(m=>m.category===category&&m.name===file.name)&&!confirm('Заменить файл с таким именем? Панели загрузят новую версию.'))return;
   const form=new FormData();form.append('file',file);form.append('expected_revision',String(A.data.revision));
   if(zip)form.append('replace_existing',document.getElementById('zipReplace').checked?'true':'false');
   button.textContent=zip?'Загрузка и распаковка…':'Загрузка…';
   const response=await api('/api/media/'+category+(zip?'/zip':''),{method:'POST',body:form,timeout:300000});
   A.data.media=response.files;A.data.revision=response.revision;if(A.audioConfig)A.audioConfig.media=response.files;
   render();toast(zip?`Добавлено: ${response.added}; заменено: ${response.replaced}${response.skipped?'; прочих файлов пропущено: '+response.skipped:''}`:'Аудиофайл загружен');
 },
 'delete-media':async button=>{if(A.dirty)throw new Error('Сначала сохраните изменения формы.');if(!confirm('Удалить аудиофайл?'))return;await api('/api/media/'+button.dataset.category+'/delete',{method:'POST',body:{name:button.dataset.name}});await A.refresh();toast('Файл удалён');},
 'test-sound':button=>{const d=draft.items[Number(button.dataset.index)];return A.testSound(d.sound_file,d.volume);},

 'save-ui':async()=>{await api('/api/ui-config',{method:'POST',body:{...draft,expected_revision:A.data.revision}});await saved('Размеры сохранены. Открытые панели обновлены.');},
 'reset-ui':async()=>{if(!confirm('Восстановить стандартные размеры панели?'))return;await api('/api/ui-config/reset',{method:'POST'});await saved('Размеры восстановлены');},
 'preview-board':()=>{const room=document.getElementById('previewRoom').value;if(room)window.open('/?room='+encodeURIComponent(room),'_blank','noopener');},
 'import-subjects':()=>document.getElementById('subjectImport').click(),
 'export-subjects':()=>{const blob=new Blob([JSON.stringify({items:draft},null,2)],{type:'application/json'});const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download='subjects.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);},

};
document.addEventListener('click',async event=>{
 const button=event.target.closest('[data-action]');if(!button||button.disabled||!actions[button.dataset.action])return;
 const action=actions[button.dataset.action];
 if(button.dataset.action==='preview-day-import'){
   event.preventDefault();
   try{await action(button);}catch(error){toast(error.message,'error',8000);}
   return;
 }
 if(['toggle-organization','edit-registry-room'].includes(button.dataset.action)){
   event.preventDefault();
   try{action(button);}catch(error){toast(error.message,'error',8000);}
   return;
 }
 const text=button.textContent;button.disabled=true;
 try{await action(button);}catch(error){toast(error.message,'error',8000);}finally{if(button.isConnected){button.disabled=false;button.textContent=text;}}
});
document.addEventListener('focusout',event=>{const el=event.target;if(el.dataset.registryIndex!==undefined&&draft?.[Number(el.dataset.registryIndex)]?.original_number!==undefined)el.readOnly=true;});
document.addEventListener('keydown',event=>{if(event.key==='Enter'&&event.target.dataset.registryIndex!==undefined){event.preventDefault();event.target.blur();}});
document.addEventListener('input',event=>{
 const el=event.target;
 if(el.closest('[data-import-row]')){if(el.matches('[data-import-class]'))el.dataset.edited='true';updateDayImportSelection();return;}
 if(el.matches('[data-date-text]'))maskDate(el);
 if(el.dataset.organizationIndex!==undefined){organizations()[Number(el.dataset.organizationIndex)][el.dataset.field]=el.value;markDirty();renderRoomRows();}
 if(el.id==='catalogSearch'){filters.catalogSearch=el.value;renderSubjectRows();return;}
 if(el.dataset.eventIndex!==undefined){const d=draft.items[Number(el.dataset.eventIndex)];d[el.dataset.field]=el.type==='checkbox'?el.checked:el.value;markDirty();}
 if(el.id==='dashSearch'){filters.search=el.value;updateDashboard();return;}
 if(el.id==='journalSearch'){filters.search=el.value;const pos=el.selectionStart;journal();const next=document.getElementById('journalSearch');next.focus();next.setSelectionRange(pos,pos);return;}
 if(!draft)return;
 if(el.dataset.resultsKey!==undefined){draft.meta.results_dates={...draft.meta.results_dates,[el.dataset.resultsKey]:el.value};markDirty();return;}
 if(el.dataset.roomClass!==undefined){draft.items[Number(el.dataset.roomClass)].class_code=el.value;if(draft.items[Number(el.dataset.roomClass)].import_details)draft.items[Number(el.dataset.roomClass)].import_details.class_missing=false;markDirty();}
 if(el.dataset.registryIndex!==undefined){draft[Number(el.dataset.registryIndex)].number=el.value;markDirty();}
 if(el.dataset.meta){draft.meta[el.dataset.meta]=el.value;markDirty();if(el.dataset.meta==='class_code')document.querySelectorAll('[data-room-class]').forEach(input=>{if(draft.items[Number(input.dataset.roomClass)].class_code==null)input.value=el.value;});}
 if(el.dataset.valueId){draft.values[el.dataset.valueId]=el.value;markDirty();}
 if(el.dataset.roomIndex!==undefined){
   const row=draft.items[Number(el.dataset.roomIndex)];
   row[el.dataset.field]=el.value;markDirty();
   if(el.dataset.field==='extra_minutes')el.nextElementSibling.textContent=minuteTotal(A.data.subjects.find(s=>s.id===row.subject_id),el.value);
 }
 if(el.dataset.subjectIndex!==undefined){draft[Number(el.dataset.subjectIndex)][el.dataset.field]=el.value;markDirty();}
 if(el.dataset.soundIndex!==undefined){draft.items[Number(el.dataset.soundIndex)][el.dataset.field]=el.dataset.field==='volume'?Number(el.value)/100:el.value;markDirty();}
 if(el.dataset.notification){draft[el.dataset.notification]=el.dataset.notification==='default_volume'?Number(el.value)/100:Number(el.value);markDirty();}
 if(el.dataset.ui){draft[el.dataset.ui]=el.value+'px';markDirty();}
});
document.addEventListener('change',async event=>{
 const el=event.target;
 if(el.matches('[data-display]')){await changeDisplay(el);return;}
 if(el.closest('[data-import-row]')){updateDayImportSelection();return;}
 if(el.dataset.schoolsChecked!==undefined){draft.items[Number(el.dataset.schoolsChecked)].schools_checked=el.checked;markDirty();return;}
 if(el.name==='activate'&&el.form?.id==='newSessionForm'){updateNewDayActivation(el.form);return;}
 if(el.id==='dayImportPpe'){await reviewDayImportPpe(el);return;}
 if(el.id==='dayImportFiles'){
   const files=[...el.files];el.value='';
   try{if(addDayImportFiles(files))await refreshDayImportFiles();}catch(error){toast(error.message,'error');}
   return;
 }
 if(el.matches('[data-date-picker]')){const text=el.closest('.date-widget').querySelector('[data-date-text]');const parts=el.value.split('-');text.value=parts.length===3?parts.reverse().join('.'):'';text.dispatchEvent(new Event('input',{bubbles:true}));}
 if(el.type==='file'&&el.id.startsWith('upload-')){const name=document.getElementById('filename-'+el.id.slice(7));if(name)name.textContent=el.files?.[0]?.name||'Файл не выбран';}
 if(el.id==='upload-instructions'){const options=document.getElementById('zipOptions');if(options)options.hidden=!el.files?.[0]?.name.toLowerCase().endsWith('.zip');}
 if(el.matches('[data-room-index][data-field="room"]')){draft.items[Number(el.dataset.roomIndex)].room=el.value;draft.items[Number(el.dataset.roomIndex)].extra_minutes=0;roomErrors.delete(Number(el.dataset.roomIndex));markDirty();renderRoomRows();}
 if(el.id==='sessionSelect'){try{if(A.dirty&&!confirm('Перейти к другому дню без сохранения?')){el.value=A.data.session.id;return;}draft=null;roomErrors.clear();if(page==='rooms')A.preparedSessionId=Number(el.value);await A.selectSession(el.value);render();}catch(error){toast(error.message,'error');el.value=A.data.session.id;}}
 if(el.id==='requestFilter'){filters.requestState=el.value;updateDashboard();}
 if(el.id==='subjectFilter'){filters.subject=el.value;updateDashboard();}
 if(el.id==='journalKind'){filters.journalKind=el.value;journal();}
 if(el.matches('[data-room-index][data-field="subject_id"]'))renderRoomRows();
 if(el.dataset.roomGroup!==undefined){draft.items[Number(el.dataset.roomGroup)].extra_minutes=0;const group=subjectGroups().find(g=>g.key===el.value);draft.items[Number(el.dataset.roomGroup)].subject_id=group?.items[0]?.id||'';markDirty();renderRoomRows();}
 if(el.dataset.roomRole!==undefined){draft.items[Number(el.dataset.roomRole)].extra_minutes=0;draft.items[Number(el.dataset.roomRole)].subject_id=el.value;markDirty();renderRoomRows();}
 if(el.dataset.audioGroup){if(el.value==='__mixed__')return;draft.filter(s=>s.audio_group===el.dataset.audioGroup).forEach(s=>s.audio_file=el.value);markDirty();renderSubjectRows();}
 if(el.id==='presetReset')refreshPresetPreview();
 if(el.form?.id==='subjectForm'&&el.name==='status_code')el.form.elements.automatic.checked=false;
 if(el.form?.id==='subjectForm'&&el.name==='automatic'&&el.checked){const index=Number(el.form.dataset.index),base=baseStatuses(index<0?{profile:'standard'}:draft[index]);el.form.querySelectorAll('[name="status_code"]').forEach(input=>input.checked=base.includes(input.value));}
 if(el.id==='subjectImport'&&el.files?.[0]){try{const data=JSON.parse(await el.files[0].text());if(data.schema_version){await showPreset(data);return;}if(!Array.isArray(data.items))throw new Error('В файле нужен массив items');draft=data.items.map(x=>({...x,exam_kind:x.exam_kind||'custom',room_role:x.room_role||'standard',profile:x.profile||'standard',status_codes:x.status_codes??null}));markDirty();subjects();toast('Справочник загружен в форму. Нажмите «Сохранить».');}catch(error){toast(error.message,'error');}}
});
document.addEventListener('submit',async event=>{
 const form=event.target;if(!['eventForm','subjectForm','presetForm','newSessionForm','dayActionForm'].includes(form.id))return;event.preventDefault();
 const button=form.querySelector('button[type="submit"]');button.disabled=true;const values=new FormData(form);
 try{
   if(form.id==='dayActionForm'){
     const id=Number(form.dataset.sessionId),action=form.dataset.operation;
     const result=await api('/api/sessions/'+id+'/'+action,{method:'POST',body:{confirm:true,expected_revision:Number(form.dataset.revision)}});
     window.dispatchEvent(new CustomEvent('ppe:day-action',{detail:{session_id:id,action}}));closeModal();
     if(action==='delete'){A.selectedSession=result.active_session_id;A.preparedSessionId=result.active_session_id;}
     await saved(action==='clear'?'День очищен. Школы и дата ознакомления с результатами удалены.':'День удалён.');
   }else if(form.id==='eventForm'){
     const payload=Object.fromEntries(values);payload.expected_revision=Number(form.dataset.revision);payload.kind=values.get('original_kind')||values.get('kind');payload.volume=Number(values.get('volume'))/100;payload.sort_order=Number(values.get('sort_order'));payload.enabled=values.has('enabled');payload.show_in_table=payload.kind!=='request'&&values.has('show_in_table');
     const original=draft.items.find(d=>d.code===payload.code);if(original?.system_event){payload.placement='special';payload.enabled=true;payload.show_in_table=false;}
     const index=draft.items.findIndex(d=>d.code===payload.code);const item={...(index<0?{}:draft.items[index]),...payload,placement:payload.placement,panel_group:payload.placement==='special'?'special':'normal'};if(index<0)draft.items.push(item);else draft.items[index]=item;markDirty();closeModal();events();toast('Изменения внесены в форму. Нажмите «Сохранить изменения».');
   }else if(form.id==='subjectForm'){
     const index=Number(form.dataset.index),subject=index<0?{id:'subject_'+PPE.id().replaceAll('-','').slice(-16),room_role:'standard',preset_key:'',audio_group:'',profile:'standard'}:{...draft[index]};
     const off=selectedStatuses(subject).filter(code=>A.data.event_types.some(d=>d.code===code&&!d.enabled));
     subject.full_name=values.get('full_name');subject.short_name=values.get('short_name');subject.code=values.get('code');subject.exam_kind=values.get('exam_kind')||subject.exam_kind||'custom';subject.audio_file=values.get('audio_file');subject.status_codes=values.has('automatic')?null:[...new Set([...values.getAll('status_code'),...off])];
     if(index<0)draft.push(subject);else draft[index]=subject;markDirty();closeModal();subjects();
   }else if(form.id==='presetForm'){
     if(!presetPreview)throw new Error('Дождитесь предпросмотра');if(presetPreview.revision!==A.data.revision)throw new Error('Справочник изменился. Откройте предпросмотр заново.');
     draft=presetPreview.items;markDirty();closeModal();subjects();toast('Пресет внесён в форму. Нажмите «Сохранить справочник».');
   }else if(form.id==='newSessionForm'){
     const fromPdf=form.dataset.fromPdf==='true';
     if(fromPdf&&!dayImportPreview?.new_session)throw new Error('Дождитесь проверки PDF или уберите выбранные файлы.');
     const body={name:values.get('name'),exam_date:values.get('exam_date'),activate:values.has('activate')};
     if(fromPdf)Object.assign(body,{token:dayImportPreview.token,decisions:dayImportDecisions()});
     else body.clone=values.has('clone');
     const result=await api(fromPdf?'/api/sessions/import/create':'/api/sessions',{method:'POST',body,timeout:60000});
     closeModal();draft=null;A.preparedSessionId=result.id;page='rooms';document.body.dataset.page=page;history.pushState({page},'','/admin/rooms');await A.selectSession(result.id);selectNav();render();toast((fromPdf?dayImportResultMessage(result)+' ':'')+(result.activated?'Новый день активен в штабе и на панелях.':'День создан без переключения панелей.'));
   }
 }catch(error){toast(error.message,'error');button.disabled=false;if(form.id==='newSessionForm'&&form.dataset.fromPdf==='true')syncNewDayPdfControls(true);}
});
selectNav();if(A.data)render();

document.addEventListener('click',event=>{const picker=event.target.closest('[data-date-picker]');if(picker){try{picker.showPicker?.();}catch{}}});
