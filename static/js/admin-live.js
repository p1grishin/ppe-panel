(() => {
 'use strict';
 const {api,escape:esc,toast,time,dateTime,Realtime}=PPE;
 const A=window.PPEAdmin={data:null,selectedSession:null,dirty:false,cursor:0};
 let socket,refreshTimer,hasSnapshot=false;
 const known=new Set(),cards=new Map();
 const host=document.getElementById('alertHost');
 const expires=new Map();
 const sound=new PPE.AlertSound({getData:()=>A.audioConfig||A.data,onState:status=>{
   A.soundState=status;
   const button=document.getElementById('enableSound');
   button.className='btn sound-control sound-'+status;
   button.textContent=({blocked:'Разрешить звук',muted:'Звук выключен',ready:'Звук включён',other:'Звук в другой вкладке'})[status];
   button.title=status==='ready'?'Нажмите, чтобы выключить звук':status==='other'?'Нажмите, чтобы озвучивать сообщения здесь':status==='blocked'?'Браузер ожидает разрешения звука. Нажмите, чтобы разрешить оповещения.':'Нажмите, чтобы включить звуковые оповещения';
   button.setAttribute('aria-pressed',String(status==='ready'));
   window.dispatchEvent(new CustomEvent('ppe:sound',{detail:status}));
 }});
 A.sound=sound;
 A.testSound=(name,volume=.7)=>sound.test(name,volume);
 function playEvent(event){sound.enqueueEvent(event);}
 A.mountAlerts=slot=>{(slot||document.body).appendChild(host);host.classList.toggle('is-docked',!!slot);renderCards();};
 async function acknowledge(id){
   try{await api('/api/events/'+id+'/seen',{method:'POST'});cards.delete(Number(id));renderCards();}
   catch{}finally{expires.delete(Number(id));}
 }
 function renderCards(){
   const docked=host.classList.contains('is-docked');
   const items=[...cards.values()].filter(item=>!docked||!item.request).sort((a,b)=>(b.severity==='critical')-(a.severity==='critical')||(b.notice_id||b.id)-(a.notice_id||a.id));
   host.innerHTML=items.slice(0,docked?3:4).map(item=>{
     const req=item.request;
     if(!req&&!expires.has(item.id))expires.set(item.id,setTimeout(()=>acknowledge(item.id),12000));
     return `<div class="alert-card severity-${esc(item.severity)}" data-alert="${item.id}"><div class="alert-head"><strong>Аудитория ${esc(item.room)}</strong>${!req?`<button type="button" class="icon-button" data-seen="${item.id}" aria-label="Скрыть сообщение">×</button>`:'<span class="badge badge-amber">Новое</span>'}</div><p>${esc(item.label)}</p><small>${item.repeat_of?'Повторное оповещение · ':''}${esc(time(item.occurred_at,true))}</small>${req?`<div class="actions"><button type="button" class="btn btn-success" data-complete-request="${esc(req.id)}" data-revision="${req.revision}">Выполнено</button><button type="button" class="btn btn-quiet btn-small" data-cancel-request="${esc(req.id)}" data-revision="${req.revision}">Отменить</button></div>`:''}</div>`;
   }).join('')+(items.length>(docked?3:4)?`<a class="alert-more" href="/admin/journal">Ещё сообщений: ${items.length-(docked?3:4)}</a>`:'');
 }
 function updateHeader(){
   if(!A.data)return;
   const live=A.liveData||A.data;
   const selected=A.data.session.id===live.active_session_id?live.session:A.data.session;
   const code=String(live.active_ppe_code||selected?.meta?.ppe_code||live.header_ppe_code||'').trim();
   const brand=document.getElementById('sidebarPpeCode');if(brand)brand.textContent=code?'ППЭ № '+code:'ППЭ';
   document.getElementById('currentDayLabel').textContent=live.sessions.find(s=>s.id===live.active_session_id)?.name||'День экзамена';
   const links=document.getElementById('headerPanelLinks');
   links.href='/api/panel-links';
   const count=(A.liveData||A.data).requests.filter(r=>r.state==='new').length;
   const node=document.getElementById('navRequestCount');node.textContent=count;node.hidden=!count;
 }
 function emit(){updateHeader();window.dispatchEvent(new CustomEvent('ppe:data',{detail:A.data}));}
 function setData(data){
   if(data.server_time)A.clockOffset=Date.parse(data.server_time)-Date.now();
   A.data=data;if(data.session.id===data.active_session_id)A.liveData=data;A.audioConfig=A.liveData||data;
   const live=A.liveData||data;
   A.cursor=Math.max(A.cursor,data.cursor||0);
   for(const event of data.events)known.add(event.id);
   for(const [key,item] of cards){
     if(item.session_id!==live.active_session_id)cards.delete(key);
     if(!item.request && !(live.unseen_events||[]).some(e=>e.id===item.id))cards.delete(key);
     if(item.request && !live.requests.some(r=>r.id===item.request.id&&r.state==='new'))cards.delete(key);
   }
   for(const request of live.requests.filter(r=>r.state==='new'))cards.set(request.event_id,{...request,id:request.event_id,request});
   for(const event of live.unseen_events||[])cards.set(event.id,event);
   renderCards();emit();
 }
 A.refresh=async(force=false)=>{
   let data;
   try{data=await api('/api/admin/bootstrap'+(A.selectedSession?'?session_id='+A.selectedSession:''));}
   catch(error){if(error.status!==404||!A.selectedSession)throw error;A.selectedSession=null;A.preparedSessionId=null;A.dirty=false;data=await api('/api/admin/bootstrap');toast('Выбранный день удалён. Открыт активный день.','warning');}
   A.liveData=data.session.id!==data.active_session_id?await api('/api/admin/bootstrap'):data;
   A.audioConfig=A.liveData||data;
   if(A.dirty&&!force){document.getElementById('remoteWarning').hidden=false;A.pendingData=data;updateHeader();return data;}
   if(force){A.dirty=false;document.getElementById('remoteWarning').hidden=true;}
   setData(data);return data;
 };
 A.setDirty=value=>{A.dirty=value;window.dispatchEvent(new CustomEvent('ppe:dirty',{detail:value}));};
 A.selectSession=async id=>{A.selectedSession=Number(id)||null;await A.refresh(true);};
 A.applyHQMark=item=>{
   for(const data of new Set([A.data,A.liveData])){
     if(!data||data.session.id!==item.session_id||data.revision!==item.revision)continue;
     const room=data.rooms.find(r=>r.number===item.room);
     if(!room||room.hq_mark_seq>=item.seq)continue;
     room.hq_mark_seq=item.seq;
     room.hq_marks=item.marks.filter(code=>!room.statuses[code]);
     if(data===A.data)window.dispatchEvent(new CustomEvent('ppe:hq-mark',{detail:room}));
   }
 };
 A.applyExamTime=message=>{
   let changed=false;
   for(const data of new Set([A.data,A.liveData])){
     if(!data||data.session.id!==message.session_id||data.session.board_epoch!==message.board_epoch)continue;
     const room=data.rooms.find(r=>r.number===message.room&&r.subject_id===message.subject_id);
     if(!room||(room.timing?.seq||0)>=message.timing.seq)continue;
     room.timing=message.timing;
     if(message.reset_event&&room.statuses.exam_started?.id===message.reset_event)delete room.statuses.exam_started;
     changed=true;
   }
   if(message.reset_event&&cards.delete(message.reset_event))renderCards();
   if(changed)window.dispatchEvent(new CustomEvent('ppe:exam-time'));
 };
 function applyEvent(event,request){
   if(!A.data||known.has(event.id))return;
   known.add(event.id);A.cursor=Math.max(A.cursor,event.id);
   if(known.size>5000){for(const id of [...known].sort((a,b)=>a-b).slice(0,1000))known.delete(id);}
   const targets=[...new Set([A.data,A.liveData].filter(Boolean))].filter(d=>d.session.id===event.session_id);
   for(const data of targets){
     data.events=[event,...data.events.filter(e=>e.id!==event.id)].slice(0,200);
     if(request){const current=data.requests.find(r=>r.id===request.id);if(!current||current.revision<=request.revision)data.requests=[request,...data.requests.filter(r=>r.id!==request.id)];}
     else{const room=data.rooms.find(r=>r.number===event.room);if(room&&!event.repeat_of&&event.action!=='cancelled'){
       room.statuses[event.type_code]=event;
       room.hq_marks=(room.hq_marks||[]).filter(code=>code!==event.type_code);
     }}
   }
   if(event.session_id===A.data.active_session_id){
     if(event.action==='cancelled'){if(request)cards.delete(request.event_id);cards.set(event.id,{...event,request:null});}
     else if(request){if(request.state==='new')cards.set(request.event_id,{...event,id:request.event_id,notice_id:event.id,request});else cards.delete(request.event_id);}
     else cards.set(event.id,event);
     if(event.action==='cancelled'||!request||request.state==='new')playEvent(event);
   }
   renderCards();if(event.session_id===A.data.session.id)emit();else updateHeader();
 }
 function applyRequest(request){
   if(!A.data)return;
   const targets=[...new Set([A.data,A.liveData].filter(Boolean))].filter(d=>d.session.id===request.session_id);
   for(const data of targets){const current=data.requests.find(r=>r.id===request.id);if(!current||current.revision<=request.revision)data.requests=[request,...data.requests.filter(r=>r.id!==request.id)];}
   if(request.session_id===A.data.active_session_id){if(request.state==='new')cards.set(request.event_id,{...request,id:request.event_id,request});else cards.delete(request.event_id);}
   renderCards();if(request.session_id===A.data.session.id)emit();else updateHeader();
 }
 function state(value){
   const node=document.getElementById('adminConnection');node.className='connection-badge '+value;
   node.querySelector('span').textContent=({online:'Связь установлена',connecting:'Подключение',offline:'Нет связи',unauthorized:'Нужен вход'})[value]||value;
   document.getElementById('connectionWarning').hidden=value==='online';
   if(value==='unauthorized')window.dispatchEvent(new CustomEvent('ppe-auth-expired'));
 }
 A.connection=()=>socket?.ws?.readyState===WebSocket.OPEN;
 document.getElementById('enableSound').addEventListener('click',()=>sound.toggle().catch(()=>{}));
 document.getElementById('testGlobalSound').addEventListener('click',()=>sound.test().catch(()=>{}));
 document.getElementById('headerPanelLinks').addEventListener('click',event=>{
   if(!A.data)return;
   if(!A.data.room_registry?.length){event.preventDefault();toast('Добавьте и сохраните кабинеты в реестре кабинетов.','warning');}
   else if(document.body.dataset.page==='room-registry'&&A.dirty){event.preventDefault();toast('Сначала сохраните реестр кабинетов.','warning');}
 });
 document.getElementById('logoutButton').addEventListener('click',async()=>{try{await api('/admin/logout',{method:'POST'});socket?.stop();location.href='/admin';}catch(e){toast(e.message,'error');}});
 document.getElementById('menuToggle').addEventListener('click',()=>document.getElementById('sidebar').classList.toggle('open'));
 document.getElementById('reloadRemote').addEventListener('click',()=>{if(!A.dirty||confirm('Загрузить серверные данные и отменить несохранённые изменения?'))A.refresh(true).catch(e=>toast(e.message,'error'));});
 host.addEventListener('click',async event=>{
   const seen=event.target.closest('[data-seen]'),done=event.target.closest('[data-complete-request]'),cancel=event.target.closest('[data-cancel-request]');
   if(seen){seen.disabled=true;await acknowledge(Number(seen.dataset.seen));return;}
   const button=done||cancel;if(!button)return;
   if(cancel&&!confirm('Отменить заявку?'))return;
   button.disabled=true;
   try{const response=await api('/api/requests/update',{method:'POST',body:{id:done?done.dataset.completeRequest:cancel.dataset.cancelRequest,state:done?'done':'cancelled',revision:Number(button.dataset.revision)}});applyRequest(response.item);toast(done?'Заявка выполнена':'Заявка отменена');}
   catch(error){toast(error.message,'error');button.disabled=false;A.refresh().catch(()=>{});}
 });
 window.addEventListener('beforeunload',event=>{if(A.dirty){event.preventDefault();event.returnValue='';}});
 let authShown=false;
 window.addEventListener('ppe-auth-expired',()=>{if(authShown)return;authShown=true;socket?.stop();const warning=document.getElementById('connectionWarning');warning.hidden=false;warning.innerHTML='Сеанс администратора завершён. <a href="/admin">Войти снова</a>';toast('Сеанс завершён. Изменения не сохранены. Войдите снова.','error',15000);});
 (async()=>{
   try{await A.refresh();}catch(e){toast(e.message,'error',10000);}
   socket=new Realtime({url:'/ws/admin',onState:state,onMessage:async message=>{
     if(message.server_time)A.clockOffset=Date.parse(message.server_time)-Date.now();
     if(message.type==='exam.time')return A.applyExamTime(message);
     if(message.type==='display.changed'||message.type==='snapshot'){
       window.dispatchEvent(new CustomEvent('ppe:display',{detail:message.display||message.data.display}));
     }
     if(message.type==='snapshot'){
       A.audioConfig=message.data;A.liveData=message.data;
       const previous=A.cursor;
       const selectedOther=A.selectedSession && A.selectedSession!==message.data.session.id;
       const missed=[];
       if(hasSnapshot && previous<message.data.cursor){
         let after=previous;
         for(;;){const page=await api('/api/events?after='+after+'&session_id='+message.data.session.id);missed.push(...page.items);if(!page.has_more)break;after=page.next_cursor;}
       }
       if(selectedOther)await A.refresh();else if(!A.dirty)setData(message.data);
       hasSnapshot=true;updateHeader();
       // Snapshot restores state; sound only covers genuinely missed, still-relevant events.
       for(const event of missed){
         const request=message.data.requests.find(r=>r.event_id===(event.repeat_of||event.id));
         if(!request||request.state==='new')playEvent(event);
       }
     }else if(message.type==='event')applyEvent(message.event,message.request);
     else if(message.type==='hq.mark')A.applyHQMark(message.item);
     else if(message.type==='request.updated')applyRequest(message.request);
     else if(message.type==='event.seen'){cards.delete(message.event_id);clearTimeout(expires.get(message.event_id));expires.delete(message.event_id);renderCards();}
     else if(message.type==='presence'||message.type==='pong'){if(A.data){A.data.presence=message.presence||A.data.presence;window.dispatchEvent(new CustomEvent('ppe:presence'));}}
     else if(message.type==='session.changed'){window.dispatchEvent(new CustomEvent('ppe:day-action',{detail:message}));if(message.action==='delete'&&A.selectedSession===message.session_id){A.selectedSession=null;A.preparedSessionId=null;A.setDirty(false);}await A.refresh();}
     else if(message.type==='config.changed'){clearTimeout(refreshTimer);refreshTimer=setTimeout(()=>A.refresh().catch(e=>toast(e.message,'error')),150);}
   }});
 })();
})();
