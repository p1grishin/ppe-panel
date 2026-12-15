/* The instruction player is independent of this admin-only notification channel. */
(() => {
 'use strict';
 class AlertSound {
   constructor({getData,onState}){
     this.getData=getData;this.onState=onState;this.id=PPE.id();this.queue=[];this.buffers=new Map();this.recent=new Map();this.warnings=new Set();this.armed=false;this.playing=false;this.departed=false;
     this.prefKey='ppe_sound_wanted_201';this.leaseKey='ppe_sound_leader_201';
     try{this.wanted=localStorage.getItem(this.prefKey)!=='0';}catch{this.wanted=true;}
     this.gesture=event=>{
       if(event.target.closest?.('[data-sound-control],#enableSound,#testGlobalSound'))return;
       if(this.wanted&&(!this.armed||this.context?.state!=='running'))this.enable({manual:false}).catch(()=>{});
     };
     for(const type of ['pointerdown','keydown','click'])document.addEventListener(type,this.gesture,true);
     this.timer=setInterval(()=>{if(!this.departed&&this.armed&&this.wanted){this.owns();this.notify();}},2500);
     window.addEventListener('storage',event=>{
       if(event.key===this.prefKey){try{this.wanted=localStorage.getItem(this.prefKey)!=='0';}catch{}if(!this.wanted)this.silence();else this.restore();}
       if(event.key===this.leaseKey&&!this.isOwner())this.silence(false);
       this.notify();
     });
     window.addEventListener('pagehide',()=>{this.departed=true;this.silence();});
     window.addEventListener('pageshow',()=>{this.departed=false;this.restore();});
     document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible')this.restore();});
     this.notify();
     this.restore();
   }
   lease(){try{return JSON.parse(localStorage.getItem(this.leaseKey)||'null');}catch{return null;}}
   isOwner(){const lease=this.lease();return !lease||lease.id===this.id||lease.until<Date.now();}
   owns(force=false){if(!force&&!this.isOwner())return false;try{localStorage.setItem(this.leaseKey,JSON.stringify({id:this.id,until:Date.now()+7000}));}catch{}return true;}
   release(){if(this.lease()?.id===this.id){try{localStorage.removeItem(this.leaseKey);}catch{}}}
   restore(){
     if(this.departed||!this.wanted||!this.isOwner()){this.notify();return;}
     this.enable({manual:false}).catch(()=>{});
   }
   notify(){
     this.state=!this.wanted?'muted':!this.isOwner()?'other':!this.armed||this.context?.state!=='running'?'blocked':'ready';
     this.onState?.(this.state);
   }
   silence(disarm=true){this.queue=[];try{this.current?.stop();}catch{}if(disarm)this.armed=false;this.release();}
   async enable({manual=false}={}){
     this.wanted=true;
     if(manual){try{localStorage.setItem(this.prefKey,'1');}catch{}this.owns(true);}
     if(this.enabling){
       // Retry resume inside the gesture even if an autoplay attempt is pending.
       if(this.context&&this.context.state!=='running'){try{this.context.resume().catch(()=>{});}catch{}}
       return this.enabling;
     }
     this.enabling=(async()=>{
       try{
         const Context=window.AudioContext||window.webkitAudioContext;
         if(!Context)throw new Error('Браузер не поддерживает звуковой канал оповещений');
         if(!this.context||this.context.state==='closed'){this.context=new Context();this.context.onstatechange=()=>this.notify();}
         if(this.context.state!=='running'){
           let timer;
           try{await Promise.race([this.context.resume(),new Promise((_resolve,reject)=>{timer=setTimeout(()=>reject(new Error('Нажмите кнопку включения звука')),1800);})]);}finally{clearTimeout(timer);}
         }
         await Promise.resolve();
         if(this.context.state!=='running')throw new Error('Звук пока не разрешён браузером');
         if(!this.wanted||this.departed)return;
         this.armed=true;this.owns(manual);this.notify();
         this.drain();
       }catch(error){this.armed=false;this.notify();if(manual)PPE.toast(error.message,'warning');throw error;}
       finally{this.enabling=null;}
     })();
     return this.enabling;
   }
   async toggle(){
     if(!this.armed||!this.wanted||this.context?.state!=='running'||!this.isOwner()){await this.enable({manual:true});return;}
     this.wanted=false;try{localStorage.setItem(this.prefKey,'0');}catch{}this.silence();this.notify();
   }
   async tone(volume=.3){
     if(!this.context||this.context.state!=='running')return;
     const oscillator=this.context.createOscillator(),gain=this.context.createGain();
     oscillator.type='sine';oscillator.frequency.value=780;gain.gain.value=Math.min(.14,volume*.16);
     oscillator.connect(gain);gain.connect(this.context.destination);
     await new Promise(resolve=>{let timer;const done=()=>{clearTimeout(timer);resolve();};oscillator.onended=done;timer=setTimeout(done,1000);oscillator.start();oscillator.stop(this.context.currentTime+.22);});
   }
   async buffer(url){
     if(!this.buffers.has(url)){
       const promise=(async()=>{
         const controller=new AbortController();const timer=setTimeout(()=>controller.abort(),8000);
         try{const response=await fetch(url,{cache:'force-cache',signal:controller.signal});if(!response.ok)throw new Error('HTTP '+response.status);return await this.context.decodeAudioData(await response.arrayBuffer());}
         finally{clearTimeout(timer);}
       })();
       this.buffers.set(url,promise);
       promise.catch(()=>this.buffers.delete(url));
     }
     return this.buffers.get(url);
   }
   enqueueEvent(event){
     const data=this.getData();if(!data)return;
     const definition=data.event_types.find(d=>d.code===event.type_code);
     if(!definition?.sound_file)return; // An empty setting intentionally means silence.
     if(!this.armed||!this.wanted||!this.owns()){this.notify();return;}
     const previous=this.recent.get(event.type_code)||0;
     if(!event.repeat_of&&Date.now()-previous<1000)return;
     this.recent.set(event.type_code,Date.now());
     const media=data.media.find(m=>m.category==='sounds'&&m.name===definition.sound_file);
     const item={url:media?.url||'',tone:definition.sound_file==='@tone',name:definition.sound_file,volume:Math.max(0,Math.min(1,(definition.volume??.7)*(data.notifications.default_volume??.7))),critical:event.severity==='critical'};
     if(item.critical){this.queue.unshift(item);try{this.current?.stop();}catch{}}else this.queue.push(item);
     this.queue=this.queue.slice(0,30);this.drain();
   }
   async test(name,volume=.7){
     await this.enable({manual:true});
     const data=this.getData(),files=data?.media.filter(m=>m.category==='sounds')||[];
     if(!name){
       const definition=data?.event_types.find(d=>d.enabled&&d.sound_file!=='@tone'&&files.some(m=>m.name===d.sound_file));
       const media=files.find(m=>m.name===definition?.sound_file)||files[0];
       if(!media){PPE.toast('Для проверки загрузите звуковой файл в разделе «Кнопки, события и звуки».','warning');return;}
       name=media.name;if(definition)volume=definition.volume??volume;
     }
     if(name==='@tone'){await this.tone(volume);return;}
     const media=files.find(m=>m.name===name);
     if(!media){PPE.toast('Звуковой файл не найден','warning');return;}
     this.queue.unshift({url:media.url,name,volume:Math.max(0,Math.min(1,volume*(data.notifications.default_volume??.7)))});this.drain();
   }
   async drain(){
     if(this.playing||!this.queue.length||!this.armed||!this.wanted)return;
     if(!this.owns()){this.queue=[];this.notify();return;}
     this.playing=true;
     const item=this.queue.shift();
     try{
       if(item.tone){await this.tone(item.volume);return;}
       if(!item.url)throw new Error('Файл отсутствует');
       const buffer=await this.buffer(item.url);
       if(!this.armed||!this.wanted||!this.isOwner())return;
       const source=this.context.createBufferSource(),gain=this.context.createGain();source.buffer=buffer;gain.gain.value=item.volume;source.connect(gain);gain.connect(this.context.destination);this.current=source;
       await new Promise(resolve=>{let timer;const done=()=>{clearTimeout(timer);resolve();};source.onended=done;timer=setTimeout(()=>{try{source.stop();}catch{}done();},30500);source.start(0,0,Math.min(buffer.duration,30));});
     }catch(error){
       if(this.armed&&this.wanted&&this.isOwner()){
         if(!this.warnings.has(item.name)){this.warnings.add(item.name);PPE.toast('Не удалось воспроизвести сигнал. Проверьте файл и настройки звука.','warning',10000);}
       }
     }finally{this.current=null;this.playing=false;setTimeout(()=>this.drain(),120);}
   }
 }
 window.PPE.AlertSound=AlertSound;
})();
