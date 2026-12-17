'use strict';

let boardState=null,boardSocket=null,watchSocket=null,boardSession=0,bootedDrawing=false,inkLoaded=false;
let refreshBoardTimer,inkSaveTimer,flashTimer,refreshRunning=false,refreshAgain=false;
let activeAudioHash='',activeAudioName='',activeAudioUrl=null,audioLoading=null,audioController=null,pendingAudio=null;
let audioState='none',audioGeneration=0;
const jobs=new Map();
const boardRoom=new URLSearchParams(location.search).get('room')?.trim()||'';
const block=document.getElementById('boardBlock');
const blockReason=document.getElementById('boardBlockReason');
const statusButtons=document.getElementById('statusButtons');
const requestButtons=document.getElementById('requestButtons');
const specialLayer=document.getElementById('specialMenu');
const audioStatus=document.getElementById('audioStatus');
const audioProgress=document.getElementById('audioProgress');
const retryAudio=document.getElementById('retryAudio');
let focusBeforeSpecial=null;

function flash(text,kind='success',duration=5000){
 statusToast.textContent=text;statusToast.classList.remove('is-error','is-working');
 if(kind==='error')statusToast.classList.add('is-error');
 if(kind==='working')statusToast.classList.add('is-working');
 statusToast.classList.add('is-show');clearTimeout(flashTimer);
 flashTimer=setTimeout(()=>statusToast.classList.remove('is-show'),duration);
}
function connectionState(state){
 const node=document.getElementById('boardConnection');
 const label=state==='online'?'Связь со штабом установлена':state==='offline'?'Нет связи со штабом':'Подключение к штабу';
 node.className='board-lamp '+(state==='online'?'online':state==='offline'?'offline':'connecting');
 node.title=label;node.setAttribute('aria-label',label);
}
function setServerTime(value){const date=Date.parse(value);if(Number.isFinite(date))serverOffset=date-Date.now();}
// The clock follows Moscow server time rather than the workstation time zone.
formatClock=function(){return new Intl.DateTimeFormat('ru-RU',{timeZone:'Europe/Moscow',hour:'2-digit',minute:'2-digit'}).format(new Date(Date.now()+serverOffset));};

function setAudioStatus(text,state){audioStatus.textContent=text;audioStatus.className='audio-status '+(state||'');}
function playable(audio){return new Promise((resolve,reject)=>{
 let timer;
 const clear=()=>{clearTimeout(timer);audio.removeEventListener('canplay',ready);audio.removeEventListener('error',failed);};
 const ready=()=>{clear();resolve();};const failed=()=>{clear();reject(new Error('Браузер не смог воспроизвести этот аудиоформат. Загрузите MP3 или WAV.'));};
 timer=setTimeout(()=>{clear();reject(new Error('Не удалось подготовить аудио к воспроизведению.'));},20000);
 audio.addEventListener('canplay',ready);audio.addEventListener('error',failed);audio.load();
});}
async function loadInstruction(info,force=false){
 if(info?.sha256===activeAudioHash&&audioState==='ready'&&!force)return;
 if(info?.sha256===audioLoading&&!force)return;
 if(!examAudio.paused&&!examAudio.ended&&activeAudioUrl){
   if(info?.sha256===activeAudioHash)return;
   pendingAudio=info||{none:true};document.getElementById('applyPendingAudio').hidden=false;
   setAudioStatus('Назначена новая инструкция. Текущая запись продолжает воспроизводиться.','ready');return;
 }
 pendingAudio=null;document.getElementById('applyPendingAudio').hidden=true;
 const generation=++audioGeneration;
 audioController?.abort();audioController=null;
 if(!info){
   if(activeAudioUrl)URL.revokeObjectURL(activeAudioUrl);activeAudioUrl=null;activeAudioHash='';activeAudioName='';audioLoading=null;
   examAudio.removeAttribute('src');examAudio.load();audioProgress.hidden=true;retryAudio.hidden=true;
   const assignedName=boardState?.meta?.active_audio;
   audioState=assignedName?'missing':'none';
   setAudioStatus(assignedName?'Инструкция ещё не загружена в штабе':'Инструкция не назначена',assignedName?'missing':'');
   examAudio.classList.add('is-loading');return;
 }
 audioLoading=info.sha256;audioState='loading';activeAudioName=info.name;
 audioController=new AbortController();const timeout=setTimeout(()=>audioController?.abort(),300000);
 examAudio.pause();examAudio.classList.add('is-loading');retryAudio.hidden=true;audioProgress.hidden=false;audioProgress.value=0;
 setAudioStatus('Предварительная загрузка инструкции…');
 let objectUrl;
 try{
   const result=await PPEMedia.load(info,{signal:audioController.signal,onProgress:(percent,bytes)=>{
     if(generation!==audioGeneration)return;
     audioProgress.value=percent;setAudioStatus('Загрузка '+Math.round(percent)+'% · '+(bytes/1048576).toFixed(1)+' МБ');
   }});
   if(generation!==audioGeneration)return;
   objectUrl=URL.createObjectURL(result.blob);
   examAudio.src=objectUrl;examAudio.preload='auto';await playable(examAudio);
   if(generation!==audioGeneration){URL.revokeObjectURL(objectUrl);return;}
   if(activeAudioUrl)URL.revokeObjectURL(activeAudioUrl);
   activeAudioUrl=objectUrl;objectUrl=null;activeAudioHash=info.sha256;activeAudioName=info.name;audioState='ready';
   examAudio.classList.remove('is-loading');audioProgress.hidden=true;
   setAudioStatus('✓ Инструкция готова · '+(result.cached?'из хранилища браузера':result.persistent?'сохранена в браузере':'в памяти вкладки'),'ready');
 }catch(error){
   if(generation!==audioGeneration)return;
   audioState='error';activeAudioHash='';audioProgress.hidden=true;retryAudio.hidden=false;
   setAudioStatus(error.name==='AbortError'?'Загрузка прервана. Повторите, когда связь восстановится.':error.message,'error');
 }finally{clearTimeout(timeout);if(objectUrl)URL.revokeObjectURL(objectUrl);if(generation===audioGeneration)audioLoading=null;}
}
retryAudio.addEventListener('click',async()=>{try{await refreshBoard();await loadInstruction(boardState?.audio,true);}catch(error){setAudioStatus(error.message,'error');}});
document.getElementById('applyPendingAudio').addEventListener('click',()=>{
 if(!pendingAudio)return;
 if(examAudio.currentTime>0&&!examAudio.ended&&!confirm('Остановить текущую инструкцию и подготовить новую?'))return;
 examAudio.pause();const next=pendingAudio;pendingAudio=null;loadInstruction(next.none?null:next,true);
});
examAudio.addEventListener('ended',()=>{if(pendingAudio){const next=pendingAudio;pendingAudio=null;loadInstruction(next.none?null:next,true);}});

function inkKey(){return boardState?'session-'+boardState.session_id+'-room-'+boardRoom+(boardState.board_epoch?'-epoch-'+boardState.board_epoch:''):null;}
function asBlob(canvas){return new Promise(resolve=>canvas.toBlob(resolve,'image/png'));}
function scheduleInkSave(){
 if(!inkLoaded||!boardState)return;clearTimeout(inkSaveTimer);
 const key=inkKey();
 inkSaveTimer=setTimeout(async()=>{try{const main=await asBlob(ink),time=await asBlob(timePad);await PPEMedia.put('ink',{key,main,time,width:imgW,height:imgH,at:Date.now()});}catch{}},250);
}
async function restoreInk(){
 inkLoaded=false;
 try{
   const item=await PPEMedia.get('ink',inkKey());
   async function draw(blob,canvas){if(!blob)return;const url=URL.createObjectURL(blob);try{const image=new Image();image.src=url;await waitImageLoaded(image);const context=canvas.getContext('2d');context.save();context.setTransform(1,0,0,1,0,0);context.drawImage(image,0,0,canvas.width,canvas.height);context.restore();}finally{URL.revokeObjectURL(url);}}
   if(item){await draw(item.main,ink);await draw(item.time,timePad);}
 }catch{}
 inkLoaded=true;
}
function clearInk(){ink.getContext('2d').clearRect(0,0,ink.width,ink.height);const c=timePad.getContext('2d');c.save();c.setTransform(1,0,0,1,0,0);c.clearRect(0,0,timePad.width,timePad.height);c.restore();}

function placementOf(d){return d.placement||(d.panel_group==='special'?'special':d.kind==='request'?'call':'control');}
let holdGesture=null,blockedHoldClick=null;
function cancelHold(){if(holdGesture)clearTimeout(holdGesture.timer);holdGesture=null;}
function showSpecial(){
 if(!boardState)return;
 const defs=boardState.event_types.filter(d=>placementOf(d)==='special');
 if(!defs.length){flash('Специальные действия не настроены','working');return;}
 focusBeforeSpecial=document.activeElement;specialLayer.hidden=false;renderSpecial();document.getElementById('closeSpecial').focus();
}
function closeSpecial(){specialLayer.hidden=true;focusBeforeSpecial?.focus?.();}
document.getElementById('closeSpecial').addEventListener('click',closeSpecial);
specialLayer.addEventListener('click',event=>{if(event.target===specialLayer)closeSpecial();});
document.addEventListener('keydown',event=>{if(event.key==='Escape'&&!specialLayer.hidden)closeSpecial();if(!specialLayer.hidden&&event.key==='Tab'){const list=[...specialLayer.querySelectorAll('button:not(:disabled)')];if(event.shiftKey&&document.activeElement===list[0]){event.preventDefault();list.at(-1)?.focus();}else if(!event.shiftKey&&document.activeElement===list.at(-1)){event.preventDefault();list[0]?.focus();}}});
// Hidden, stationary long press: mouse and touch, including the drawing canvas.
// Playback controls and the service dialog retain their own normal gestures.
document.addEventListener('pointerdown',event=>{
 if(event.button>0 || !boardState || !block.hidden || !specialLayer.hidden)return;
 if(event.target.closest('#examTimeTitle,#timeDialog,audio,input,select,textarea,[contenteditable="true"]'))return;
 if(holdGesture){cancelHold();return;}
 if(event.isPrimary===false)return;
 const gesture={target:event.target,id:event.pointerId,x:event.clientX,y:event.clientY,consumed:false};
 holdGesture=gesture;
 gesture.timer=setTimeout(()=>{
   if(holdGesture!==gesture)return;
   gesture.consumed=true;
   showSpecial();
 },Number(boardState.notifications.hold_seconds||5)*1000);
},true);
document.addEventListener('pointermove',event=>{
 if(holdGesture?.id===event.pointerId && Math.hypot(event.clientX-holdGesture.x,event.clientY-holdGesture.y)>20)cancelHold();
},true);
document.addEventListener('pointerup',event=>{
 if(holdGesture?.id!==event.pointerId)return;
 if(holdGesture.consumed)blockedHoldClick={target:holdGesture.target,until:Date.now()+1200};
 cancelHold();
 setTimeout(renderButtons,0);
},true);
document.addEventListener('click',event=>{
 if(blockedHoldClick && Date.now()<blockedHoldClick.until && (blockedHoldClick.target===event.target||blockedHoldClick.target.contains?.(event.target))){
   event.preventDefault();event.stopImmediatePropagation();blockedHoldClick=null;
 }
},true);
document.addEventListener('pointercancel',cancelHold,true);
document.addEventListener('contextmenu',event=>{if(holdGesture)event.preventDefault();},true);
window.addEventListener('blur',cancelHold);
document.addEventListener('visibilitychange',()=>{if(document.hidden)cancelHold();});

function callCancelLabel(code,label){return ({extra_print:'Отменить допечать',tech_spec:'Отменить вызов техспециалиста',head_ppe_gek:'Отменить вызов руководителя',super_specialist:'Отменить вызов старшего специалиста'})[code]||'Отменить вызов: '+label;}
function buttonMarkup(definition,special=false){
 const job=jobs.get(definition.code),recorded=boardState.statuses?.[definition.code],request=boardState.requests?.find(r=>r.type_code===definition.code&&r.state==='new');
 let note=recorded?'✓ '+PPE.time(recorded.occurred_at)+' · повторить':request?'Вызов отправлен':'';
 let label=request?callCancelLabel(definition.code,definition.label):definition.label;
 const waiting=job?.sending||job?.retryAt>Date.now();
 if(job?.sending)note=job.action==='cancel'?'Отменяем…':'Отправляем…';else if(job?.retryAt>Date.now())note='Повтор через '+Math.ceil((job.retryAt-Date.now())/1000)+' с';else if(job?.failed)note='Не подтверждено · повторить';
 return `<button type="button" class="${special?'special-event':'actionBtn'} ${recorded?'is-recorded':''} ${request?'is-cancel-action':''} ${job?.sending?'is-pending':''}" data-type="${PPE.escape(definition.code)}" data-color="${PPE.escape(definition.color)}" ${waiting?'disabled':''}>${PPE.escape(label)}${note?`<small>${PPE.escape(note)}</small>`:''}</button>`;
}
function renderSpecial(){document.getElementById('specialButtons').innerHTML=boardState.event_types.filter(d=>placementOf(d)==='special').map(d=>buttonMarkup(d,true)).join('');}
function renderButtons(){
 if(!boardState)return;
 if(!holdGesture||!statusButtons.contains(holdGesture.target))statusButtons.innerHTML=boardState.event_types.filter(d=>placementOf(d)==='control').map(d=>buttonMarkup(d)).join('');
 if(!holdGesture||!requestButtons.contains(holdGesture.target))requestButtons.innerHTML=boardState.event_types.filter(d=>placementOf(d)==='call').map(d=>buttonMarkup(d)).join('');
 if(!specialLayer.hidden)renderSpecial();
}
async function sendBoardEvent(code){
 if(!boardState)return;
 let job=jobs.get(code);
 if(job?.sending||job?.retryAt>Date.now())return;
 if(!job){const request=boardState.requests.find(r=>r.type_code===code&&r.state==='new');job={message_id:PPE.id(),session:boardState.session_id,action:request?'cancel':'submit',request_id:request?.id,revision:request?.revision,repeat:!!boardState.statuses?.[code]};jobs.set(code,job);}
 job.sending=true;job.failed=false;renderButtons();
 try{
   const response=await PPE.api(job.action==='cancel'?'/api/board/requests/cancel':'/api/board/events',{method:'POST',timeout:15000,body:{room:boardRoom,session_id:boardState.session_id,board_token:boardState.board_token,event_type:code,message_id:job.message_id,repeat_notice:job.repeat,request_id:job.request_id,revision:job.revision}});
   if(job.confirmed||jobs.get(code)!==job)return;
   if(response.accepted!==true||!response.event?.id)throw new Error('Сервер не подтвердил сохранение. Повторите через 10 секунд.');
   applyBoardEvent(response.event,response.request);jobs.delete(code);flash(response.action==='cancel_request'?(response.message||'Вызов отменён'):response.repeated?'Оповещение повторено':response.request?'Заявка отправлена':'Статус передан');
   if(!specialLayer.hidden)closeSpecial();
 }catch(error){
   if(job.confirmed||jobs.get(code)!==job)return;
   job.failed=true;job.retryAt=Date.now()+10000;
   flash('Не отправлено. '+error.message,'error',10000);
   if(error.status===409){jobs.delete(code);await refreshBoard().catch(()=>{});}else if(error.status===401)refreshBoard().catch(()=>{});
   const timer=setInterval(()=>{if(!jobs.has(code)){clearInterval(timer);return;}renderButtons();if(Date.now()>=job.retryAt)clearInterval(timer);},1000);
 }finally{job.sending=false;renderButtons();}
}
for(const host of [statusButtons,requestButtons,document.getElementById('specialButtons')])host.addEventListener('click',event=>{
 const button=event.target.closest('[data-type]');if(!button||button.disabled)return;
 sendBoardEvent(button.dataset.type);
});
function applyBoardEvent(event,request){
 if(!boardState||event.session_id!==boardState.session_id||event.room!==boardRoom)return;
 if(request){const current=(boardState.requests||[]).find(r=>r.id===request.id);if(!current||current.revision<=request.revision)boardState.requests=[request,...(boardState.requests||[]).filter(r=>r.id!==request.id)];}
 else if(!event.repeat_of&&event.action!=='cancelled'){boardState.statuses[event.type_code]=event;}
 renderButtons();
}

function showBlock(message){blockReason.textContent=message;block.hidden=false;}
function connectWatch(){
 if(watchSocket)return;
 watchSocket=new PPE.Realtime({url:'/ws/watch',onState:connectionState,onMessage:message=>{if(message.type==='config.changed'||message.type==='watch.connected')refreshBoard().catch(()=>{});}});
}
function connectBoard(){
 if(!boardState)return;
 watchSocket?.stop();watchSocket=null;
 const identity=boardState.session_id+':'+(boardState.board_epoch||0);
 if(boardSocket&&boardSession===identity)return;
 boardSocket?.stop();boardSession=identity;
 boardSocket=new PPE.Realtime({url:()=>'/ws/board?room='+encodeURIComponent(boardRoom)+'&session_id='+boardState.session_id+'&token='+encodeURIComponent(boardState.board_token),onState:state=>{connectionState(state);if(state==='assignment')refreshBoard().catch(()=>{});},onMessage:message=>{
   if(message.server_time)setServerTime(message.server_time);
   if(message.type==='config.changed'||message.type==='board.connected'){clearTimeout(refreshBoardTimer);refreshBoardTimer=setTimeout(()=>refreshBoard().catch(()=>{}),150);}
   if(message.type==='exam.time')acceptExamTime(message);
   if(message.type==='display.changed')applyDisplay(message.display);
   if(message.type==='board.state'){
     applyBoardEvent(message.event,message.request);
     const code=message.request?.type_code||message.event.type_code;const job=jobs.get(code);
     if(job&&job.message_id===message.message_id){job.confirmed=true;jobs.delete(code);renderButtons();flash(message.event.action==='cancelled'?'Вызов отменён':message.event.repeat_of?'Оповещение повторено':message.request?'Заявка отправлена':'Статус передан');}
   }
   if(message.type==='request.updated'&&message.request.session_id===boardState.session_id&&message.request.room===boardRoom){const current=boardState.requests.find(r=>r.id===message.request.id);if(current&&current.revision>message.request.revision)return;boardState.requests=[message.request,...boardState.requests.filter(r=>r.id!==message.request.id)];renderButtons();if(message.request.state==='done')flash('Заявка выполнена');}
 }});
 boardSocket.pingData=()=>({audio_state:audioState,audio_name:activeAudioName,audio_version:activeAudioHash,audio_details:audioStatus.textContent});
}
const examTitle=document.getElementById('examTimeTitle');
const timeDialog=document.getElementById('timeDialog');
const timeEdit=document.getElementById('timeEdit');
const timeNotice=document.getElementById('examTimeNotice');
let autoTime=true,timeSending=false,timeHold=null,timeNoticeTimer;
function cancelTimeHold(){clearTimeout(timeHold);timeHold=null;}
function showExamTimes(){
 const record=boardState?.timing;
 const automatic=autoTime&&!!(record?.start||boardState?.duration_minutes);
 const visible=automatic&&!!record?.start;
 examTitle.disabled=!automatic||timeSending;
 examTitle.title=automatic?(visible?'Удерживайте 3 секунды, чтобы изменить время':'Нажмите, чтобы зафиксировать начало экзамена'):'Время можно записать от руки';
 timePad.hidden=automatic;
 document.getElementById('examTimes').hidden=!visible;
 document.getElementById('examStart').textContent=visible?PPE.time(record.start):'';
 document.getElementById('examEnd').textContent=visible?PPE.time(record.end)+(record.start.slice(0,10)!==record.end.slice(0,10)?' +1':''):'';
 if(!visible){cancelTimeHold();timeDialog.close();}
}
function acceptExamTime(msg){
 if(!boardState||boardRoom!==msg.room||msg.session_id!==boardState.session_id||
    boardState.subject_id!==msg.subject_id||msg.board_epoch!==boardState.board_epoch||
    (boardState.timing?.seq||0)>=msg.timing.seq)return;
 boardState.timing=msg.timing;
 if(msg.event)boardState.statuses.exam_started=msg.event;
 if(msg.reset_event&&boardState.statuses.exam_started?.id===msg.reset_event)delete boardState.statuses.exam_started;
 timeDialog.close();cancelTimeHold();showExamTimes();renderButtons();
}
async function sendExamTime(action,start){
 if(timeSending||!boardState||!autoTime)return;
 const body={room:boardRoom,session_id:boardState.session_id,board_token:boardState.board_token,
   subject_id:boardState.subject_id,seq:boardState.timing?.seq||0,action,start};
 timeSending=true;examTitle.disabled=true;timeNotice.hidden=true;
 try{
   const result=await PPE.api('/api/board/exam-time',{method:'POST',body,timeout:10000});
   acceptExamTime(result);
 }catch(error){
   timeDialog.close();timeNotice.hidden=false;timeNotice.textContent=error.message;
   clearTimeout(timeNoticeTimer);timeNoticeTimer=setTimeout(()=>timeNotice.hidden=true,6500);
   refreshBoard().catch(()=>{});
 }finally{timeSending=false;showExamTimes();}
}
function previewExamEnd(){
 const record=boardState?.timing;
 if(!record?.start)return;
 const [h,m]=timeEdit.value.split(':').map(Number);
 const total=timeEdit.validity.valid?h*60+m+record.duration_minutes+record.extra_minutes:NaN;
 document.getElementById('timePreview').textContent=Number.isFinite(total)?
   [Math.floor(total/60)%24,total%60].map(n=>String(n).padStart(2,'0')).join(':')+(total>=1440?' +1':''):'—';
}
function editExamTime(){
 const record=boardState?.timing;
 if(!record?.start||!autoTime||timeSending||timeDialog.open)return;
 timeEdit.value=PPE.time(record.start);
 document.getElementById('timeBreakdown').textContent='Аудитория '+boardRoom+' · '+record.duration_minutes+' мин'+(record.extra_minutes?' + '+record.extra_minutes+' мин':'');
 previewExamEnd();timeDialog.showModal();timeEdit.select();
}
examTitle.addEventListener('click',()=>{if(!timeDialog.open&&!boardState?.timing?.start)sendExamTime('start');});
examTitle.addEventListener('pointerdown',e=>{
 if(!boardState?.timing?.start||e.button!==0||!e.isPrimary)return;
 cancelTimeHold();timeHold=setTimeout(editExamTime,3000);
});
for(const type of ['pointerup','pointercancel','pointerleave','lostpointercapture'])examTitle.addEventListener(type,cancelTimeHold);
examTitle.addEventListener('contextmenu',e=>e.preventDefault());
examTitle.addEventListener('keydown',e=>{if(e.key==='F2')editExamTime();});
window.addEventListener('blur',cancelTimeHold);
document.addEventListener('visibilitychange',cancelTimeHold);
timeEdit.addEventListener('input',()=>{
 const digits=timeEdit.value.replace(/[^0-9]/g,'').slice(0,4);
 timeEdit.value=digits.length>2?digits.slice(0,2)+':'+digits.slice(2):digits;
 previewExamEnd();
});
document.getElementById('closeExamTime').onclick=()=>timeDialog.close();
document.getElementById('resetExamTime').onclick=()=>{
 if(confirm('Сбросить начало и окончание экзамена в аудитории '+boardRoom+'?'))sendExamTime('reset');
};
document.getElementById('timeCorrection').onsubmit=e=>{e.preventDefault();sendExamTime('correct',timeEdit.value);};

let displaySequence=-1;
function applyDisplay(config){
 if(!config||config.seq<displaySequence)return;
 displaySequence=config.seq;
 autoTime=config.auto_time!==false;
 showExamTimes();
 const bar=document.querySelector('.bottomBar');
 let count=0;
 for(const [key,selector] of Object.entries({audio:'.bottomAudio',statuses:'.bottomActions',calls:'.bottomCall'})){
   const block=bar.querySelector(selector);
   block.hidden=config[key]===false;
   if(!block.hidden)count++;
 }
 bar.hidden=count===0;
 bar.dataset.visible=count;
 // Keep the original confirmation position even when only statuses remain.
 const anchor=bar.querySelector('.bottomCall:not([hidden])')||
              bar.querySelector('.bottomActions:not([hidden])')||bar.querySelector('.bottomAudio');
 anchor.append(document.getElementById('statusToast'));
 if(bootedDrawing)requestAnimationFrame(fitStageToFrame);
}
let lastInkIdentity=null;
async function applyBoardData(data){
 setServerTime(data.server_time);
 if(!data.assigned){
   boardSocket?.stop();boardSocket=null;jobs.clear();clearTimeout(inkSaveTimer);clearInk();inkLoaded=false;examAudio.pause();closeSpecial();boardState=null;showExamTimes();showBlock(data.reason||'Кабинет не назначен. Уточните ссылку в штабе.');connectWatch();return;
 }
 const identity=data.session_id+':'+(data.board_epoch||0);
 const dayChanged=lastInkIdentity!==null&&identity!==lastInkIdentity;lastInkIdentity=identity;
 if(dayChanged||boardState?.subject_id!==data.subject_id||(data.timing?.seq||0)>(boardState?.timing?.seq||0)){
   timeDialog.close();cancelTimeHold();
 }
 else if(boardState?.revision===data.revision&&(boardState?.timing?.seq||0)>(data.timing?.seq||0)){
   data.timing=boardState.timing;
   if(boardState.statuses.exam_started)data.statuses.exam_started=boardState.statuses.exam_started;
   else delete data.statuses.exam_started;
 }
 const oldTemplate=template;boardState=data;block.hidden=true;
 applyDisplay(data.display||{seq:0});showExamTimes();
 for(const [key,value] of Object.entries(data.ui||{}))document.documentElement.style.setProperty('--'+key,value);
 template=normalizeTemplate(data.template);fields=template.fields||[];
 if(!bootedDrawing||oldTemplate?.image!==template.image){
   const previous=document.createElement('canvas');previous.width=ink.width;previous.height=ink.height;previous.getContext('2d').drawImage(ink,0,0);
   bgImg.src='/static/img/'+encodeURIComponent(template.image||'main.png');await waitImageLoaded(bgImg);
   imgW=bgImg.naturalWidth||2067;imgH=bgImg.naturalHeight||1070;setStageSize();
   if(bootedDrawing)ink.getContext('2d').drawImage(previous,0,0,imgW,imgH);
 }
 if(!bootedDrawing){bindMainInkDrawing();bootedDrawing=true;await restoreInk();}
 if(dayChanged){clearTimeout(inkSaveTimer);jobs.clear();clearInk();await restoreInk();flash('Данные экзамена обновлены','working',6000);}
 else if(!inkLoaded)await restoreInk();
 renderGridText(data.values,fields,data.system_values);
 renderMetaToLeft(data.meta);
 renderButtons();fitStageToFrame();requestAnimationFrame(fitStageToFrame);
 connectBoard();loadInstruction(data.audio).catch(error=>setAudioStatus(error.message,'error'));
}
async function refreshBoard(){
 if(refreshRunning){refreshAgain=true;return;}
 refreshRunning=true;
 try{const data=await PPE.api('/api/viewer-data?room='+encodeURIComponent(boardRoom));await applyBoardData(data);}
 catch(error){connectionState('offline');if(!boardState)showBlock(error.message);connectWatch();throw error;}
 finally{refreshRunning=false;if(refreshAgain){refreshAgain=false;refreshBoard().catch(()=>{});}}
}
document.getElementById('retryAssignment').addEventListener('click',()=>refreshBoard().catch(error=>flash(error.message,'error')));
btnFullscreen.addEventListener('click',async()=>{try{if(document.fullscreenElement)await document.exitFullscreen();else await document.documentElement.requestFullscreen();}catch{flash('Полноэкранный режим недоступен','error');}});
document.addEventListener('fullscreenchange',()=>{btnFullscreen.classList.toggle('is-fullscreen',!!document.fullscreenElement);btnFullscreen.setAttribute('aria-label',document.fullscreenElement?'Выйти из полного экрана':'Полный экран');requestAnimationFrame(fitStageToFrame);});
window.addEventListener('resize',()=>requestAnimationFrame(fitStageToFrame));
window.addEventListener('pagehide',()=>{if(activeAudioUrl)URL.revokeObjectURL(activeAudioUrl);});
tickClock();setInterval(tickClock,1000);bindToolButtons();initTimePad();refreshBoard().catch(()=>{});
