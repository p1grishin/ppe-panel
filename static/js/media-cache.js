/* IndexedDB works on ordinary LAN HTTP as well as HTTPS. Playback uses a complete Blob. */
(() => {
 'use strict';
 let opening;
 function open(){
   if(!window.indexedDB)return Promise.reject(new Error('Хранилище браузера недоступно'));
   if(opening)return opening;
   opening=new Promise((resolve,reject)=>{
     const request=indexedDB.open('ppe-panel-v2',1);
     request.onupgradeneeded=()=>{const db=request.result;db.createObjectStore('audio',{keyPath:'key'});db.createObjectStore('ink',{keyPath:'key'});};
     request.onsuccess=()=>{request.result.onversionchange=()=>request.result.close();resolve(request.result);};
     request.onerror=()=>reject(request.error);request.onblocked=()=>reject(new Error('Хранилище занято другой вкладкой'));
   });
   return opening;
 }
 async function get(store,key){const db=await open();return new Promise((resolve,reject)=>{const request=db.transaction(store,'readonly').objectStore(store).get(key);request.onsuccess=()=>resolve(request.result);request.onerror=()=>reject(request.error);});}
 async function put(store,item){const db=await open();return new Promise((resolve,reject)=>{const tx=db.transaction(store,'readwrite');tx.objectStore(store).put(item);tx.oncomplete=resolve;tx.onerror=()=>reject(tx.error);tx.onabort=()=>reject(tx.error);});}
 async function prune(keepKey){
   const db=await open();
   return new Promise(resolve=>{const tx=db.transaction('audio','readwrite'),store=tx.objectStore('audio'),r=store.getAll();r.onsuccess=()=>{const items=r.result.sort((a,b)=>(b.at||0)-(a.at||0));let total=0;for(const item of items){total+=item.size||0;if(item.key!==keepKey&&(items.indexOf(item)>=5||total>512*1048576))store.delete(item.key);}};tx.oncomplete=resolve;tx.onerror=resolve;});
 }
 async function load(info,{onProgress,signal}={}){
   if(!info?.sha256||!info.url||!info.size)throw new Error('Инструкция не назначена или файл отсутствует');
   const key=info.sha256;
   try{
     const cached=await get('audio',key);
     if(cached?.blob?.size===info.size){onProgress?.(100,info.size);return {blob:cached.blob,cached:true,persistent:true};}
   }catch{}
   const response=await fetch(info.url,{cache:'no-cache',signal});
   if(!response.ok)throw new Error(response.status===410?'Версия инструкции изменилась. Повторите загрузку.':'Аудиофайл недоступен (HTTP '+response.status+').');
   let blob;
   if(response.body?.getReader){
     const reader=response.body.getReader(),chunks=[];let loaded=0;
     try{for(;;){const {done,value}=await reader.read();if(done)break;chunks.push(value);loaded+=value.byteLength;if(loaded>info.size){await reader.cancel();throw new Error('Размер файла изменился во время загрузки');}onProgress?.(Math.min(99,loaded/info.size*100),loaded);}}
     finally{reader.releaseLock();}
     blob=new Blob(chunks,{type:info.mime||'audio/mpeg'});
   }else blob=await response.blob();
   if(blob.size!==info.size)throw new Error('Файл загружен не полностью. Повторите загрузку.');
   if(window.crypto?.subtle){const hash=await crypto.subtle.digest('SHA-256',await blob.arrayBuffer());const actual=Array.from(new Uint8Array(hash),b=>b.toString(16).padStart(2,'0')).join('');if(actual!==info.sha256)throw new Error('Не совпала контрольная сумма аудиофайла. Повторите загрузку.');}
   let persistent=true;
   try{await put('audio',{key,blob,size:blob.size,name:info.name,at:Date.now()});prune(key).catch(()=>{});}catch{persistent=false;}
   onProgress?.(100,blob.size);
   return {blob,cached:false,persistent};
 }
 window.PPEMedia={load,get,put};
})();
