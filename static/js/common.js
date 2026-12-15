(() => {
 'use strict';
 const escape = value => String(value ?? '').replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 function toast(message,kind='success',duration=5000){
   const host=document.getElementById('toastHost');
   if(!host) return;
   const node=document.createElement('div');node.className='toast '+kind;node.textContent=message;
   host.append(node);while(host.children.length>4)host.firstElementChild.remove();
   setTimeout(()=>node.remove(),duration);
 }
 async function api(url,options={}){
   const controller=new AbortController();const timeout=setTimeout(()=>controller.abort(),options.timeout||20000);
   const headers=new Headers(options.headers||{});
   const token=document.querySelector('meta[name="csrf-token"]')?.content;
   if(token)headers.set('X-CSRF-Token',token);
   let body=options.body;
   if(body!==undefined && !(body instanceof FormData) && typeof body!=='string'){headers.set('Content-Type','application/json');body=JSON.stringify(body);}
   try{
     const response=await fetch(url,{...options,body,headers,signal:controller.signal,cache:'no-store',credentials:'same-origin'});
     const json=await response.json().catch(()=>null);
     if(!response.ok||!json||json.ok===false){
       if(response.status===401 && document.body.classList.contains('adminBody')){window.dispatchEvent(new CustomEvent('ppe-auth-expired'));}
       const error=new Error(json?.error || 'Сервер не подтвердил действие (HTTP '+response.status+').');error.status=response.status;throw error;
     }
     return json;
   }catch(error){
     if(error.name==='AbortError')throw new Error('Ответ сервера не получен. Повторите через 10 секунд.');
     if(error instanceof TypeError)throw new Error('Нет связи с сервером. Повторите через 10 секунд.');
     throw error;
   }finally{clearTimeout(timeout);}
 }
 class Realtime {
   constructor({url,onMessage,onState}){this.url=url;this.onMessage=onMessage;this.onState=onState;this.attempt=0;this.stopped=false;this.lastMessage=0;this.connect();this.wake=()=>{if(!this.stopped && (!this.ws||this.ws.readyState>1))this.reconnect(0);};window.addEventListener('online',this.wake);document.addEventListener('visibilitychange',this.wake);}
   connect(){
     if(this.stopped)return;
     clearTimeout(this.retryTimer);this.onState?.('connecting');
     let path=typeof this.url==='function'?this.url():this.url;
     try{this.ws=new WebSocket((location.protocol==='https:'?'wss://':'ws://')+location.host+path);}catch{this.reconnect();return;}
     const ws=this.ws;
     ws.onopen=()=>{this.attempt=0;this.lastMessage=Date.now();this.onState?.('online');this.pingTimer=setInterval(()=>{if(Date.now()-this.lastMessage>45000){ws.close();return;}this.send({type:'ping',...(this.pingData?.()||{})});},15000);};
     ws.onmessage=event=>{this.lastMessage=Date.now();let data;try{data=JSON.parse(event.data);}catch{return;}Promise.resolve(this.onMessage?.(data)).catch(e=>console.error('Realtime handler',e));};
     ws.onerror=()=>{};
     ws.onclose=event=>{clearInterval(this.pingTimer);if(this.stopped)return;this.onState?.('offline');if(event.code===4401){this.onState?.('unauthorized');return;}if(event.code===4403)this.onState?.('assignment');this.reconnect();};
   }
   reconnect(delay){if(this.stopped)return;clearTimeout(this.retryTimer);this.retryTimer=setTimeout(()=>this.connect(),delay??Math.min(15000,800*2**Math.min(this.attempt++,5))+Math.random()*400);}
   send(data){if(this.ws?.readyState===WebSocket.OPEN)this.ws.send(JSON.stringify(data));}
   stop(){this.stopped=true;clearTimeout(this.retryTimer);clearInterval(this.pingTimer);this.ws?.close();window.removeEventListener('online',this.wake);document.removeEventListener('visibilitychange',this.wake);}
 }
 function time(value,seconds=false){if(!value)return '—';const date=new Date(value);return Number.isNaN(date.getTime())?'—':new Intl.DateTimeFormat('ru-RU',{timeZone:'Europe/Moscow',hour:'2-digit',minute:'2-digit',...(seconds?{second:'2-digit'}:{})}).format(date);}
 function dateTime(value){if(!value)return '—';const date=new Date(value);return Number.isNaN(date.getTime())?'—':new Intl.DateTimeFormat('ru-RU',{timeZone:'Europe/Moscow',day:'2-digit',month:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit'}).format(date);}
 function id(){return globalThis.crypto?.randomUUID?.() || 'm_'+Date.now().toString(36)+'_'+Math.random().toString(36).slice(2)+'_'+Math.random().toString(36).slice(2);}
 window.PPE={api,toast,escape,Realtime,time,dateTime,id};
})();
