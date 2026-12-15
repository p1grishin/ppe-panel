(() => {
  'use strict';
  const {api, escape:esc, toast} = window.PPE;
  const endpoint = '/api/admin/updates';
  const busyState = s => ['pending','installing'].includes(s);
  const url = name => name ? 'https://github.com/'+name : '';
  const button = (id, title, primary=false) =>
    `<button type="button" class="btn${primary?' btn-primary':''}" data-up="${id}">${esc(title)}</button>`;
  const titles = ['Проверить обновление приложения','Проверить обновление аудиоинструкций'];

  window.PPEUpdates = async content => {
    if (content.querySelector('#updateCenter')) return;
    content.innerHTML = `<div id="updateCenter">
      <div class="page-head"><div><h1>Обновление</h1>
      <p class="muted">Проверка и установка запускаются только по вашей команде.</p></div></div>
      <div class="card update-box" aria-busy="true">Загружаем настройки…</div></div>`;
    const root = content.querySelector('#updateCenter');
    const find = css => root.querySelector(css);
    let cfg, release, audio, waiting=false;
    const post = (action, data={}) => api(endpoint+'/'+action,{method:'POST',
        body:{repo:cfg.repo,...data}, timeout:action==='apply-audio'?1800000:60000});
    function notes(text) {
      if (!text) return '<p>Автор не добавил описание изменений.</p>';
      return '<div class="up-notes">'+esc(text).replace(/^- /gm,'• ')+'</div>';
    }
    function preview(plan) {
      const link = item => `<a href="${esc(item.url)}" target="_blank" rel="noopener noreferrer">Релиз ${esc(item.target)} ↗</a>`;
      if (!plan.newer) return 'Новых версий нет. '+link(plan);
      const steps=plan.steps, many=steps.length>1;
      const path=[plan.current,...steps.map(i=>i.target)].join(' → ');
      const rows=steps.map((item,i)=>`<details class="up-step" ${steps.length<=3||i===0?'open':''}>
        <summary>${many?'Шаг '+(i+1)+' · ':''}Версия ${esc(item.target)}</summary>
        ${notes(item.notes)}${link(item)}</details>`).join('');
      let action;
      if (plan.state!=='ready') {
        action=`<p>${esc(plan.state==='different_source'?plan.message:'Служба пока не готова. Повторите проверку через несколько секунд. Если проблема осталась, проверьте ppe-updater.')}</p>`;
      } else if (many && !plan.sequential) {
        action='<p>Сначала обновите ppe-updater до версии 2.1.5 или новее. Старая служба не поддерживает установку по порядку.</p>';
      } else {
        action=button('install',many?'Установить по порядку ('+steps.length+')':'Установить '+plan.target,true);
      }
      return `<strong>${esc(path)}</strong>`+rows+
        (many?'<p>Перед каждой версией сохраняется копия данных. При ошибке установка остановится на последней рабочей версии.</p>':'')+action;
    }
    function render() {
      const repo=cfg.repo;
      release=audio=null;
      const agent=cfg.state==='ready'?'Служба обновления готова':busyState(cfg.state)?'Идёт обновление':
        cfg.state==='different_source'?'Выбран другой источник':cfg.state==='error'?'Ошибка обновления':
        cfg.state==='done'?'Обновление завершено':'Служба обновления недоступна';
      find('.update-box').removeAttribute('aria-busy');
      find('.update-box').innerHTML = `
        <section><div class="up-row"><div><h2>Приложение <span class="up-version">v${esc(cfg.version)}</span></h2>
        <div class="up-service" data-state="${esc(cfg.state)}">${esc(agent)}</div>
        <p>Установка перезапустит сервер. Выберите время между экзаменами.</p></div>
        ${button('check',titles[0],true)}</div>
        ${cfg.notes?`<details class="up-current"><summary>Что изменилось в ${esc(cfg.version)}</summary>${notes(cfg.notes)}
        ${Object.entries(cfg.history||{}).map(([v,n])=>`<details class="up-older"><summary>Версия ${esc(v)}</summary>${notes(n)}</details>`).join('')}</details>`:''}
        <div id="up-app" class="up-result" role="status">${esc(cfg.message)}</div></section>
        <section><div class="up-row"><div><h2>Аудиоинструкции</h2>
        <p>Назначенные вручную записи сохранятся. Перезапуск не нужен.</p></div>
        ${button('audio',titles[1])}</div><div id="up-audio" class="up-result" role="status"></div></section>
        <section><details ${repo?'':'open'}><summary>Источник обновлений <span>${esc(repo||'Укажите репозиторий GitHub')}</span></summary>
        <label for="up-url">Адрес публичного репозитория</label>
        <div class="up-source"><input id="up-url" type="url" spellcheck="false" placeholder="https://github.com/owner/repo" value="${esc(url(repo))}">
        ${button('save','Сохранить',true)}${cfg.default?button('reset','По умолчанию'):''}</div>
        <p>Укажите доверенный источник для приложения и MP3. ${repo?`<a target="_blank" rel="noopener noreferrer" href="${esc(url(repo))}">Открыть на GitHub ↗</a>`:''}</p>
        <div id="up-source-status" class="up-result" role="status"></div></details></section>`;
      controls(false);
    }
    function controls(locked){
      const dirty = find('#up-url')?.value.trim()!==url(cfg.repo);
      for(const b of root.querySelectorAll('[data-up]')) {
        b.disabled=locked || waiting || (!['save','reset'].includes(b.dataset.up) && (!cfg.repo||dirty));
      }
      find('#up-url').disabled=locked||waiting;
    }
    async function watch(){
      if(waiting)return;
      waiting=true;
      controls(true);
      const start=Date.now();
      let lastSeen=start;
      const target=find('#up-app');
      target.textContent='Ожидаем готовности сервера. При перезапуске связь ненадолго прервётся.';
      while(root.isConnected && Date.now()-lastSeen<1800000){
        await new Promise(resolve=>setTimeout(resolve,3000));
        try {
          const next=await api(endpoint,{timeout:6000});
          if (!root.isConnected)return;
          if (busyState(next.state))lastSeen=Date.now();
          if (next.message)target.textContent=next.message;
          if (next.version!==cfg.version && !busyState(next.state)){location.reload();return;}
          if (['done','error','closed','unavailable'].includes(next.state) || (next.state==='ready' && Date.now()-start>15000)){
            cfg=next; waiting=false;render();return;
          }
          if (!next.state && Date.now()-start>45000)break;
        }catch(_){ /* Expected during container replacement. */ }
      }
      waiting=false; controls(false);
      target.textContent='Проверьте состояние контейнеров ppe-panel и ppe-updater и обновите страницу.';
    }
    root.addEventListener('input',()=>controls(false));
    root.addEventListener('click',async event=>{
      const b=event.target.closest('[data-up]');
      if(!b||b.disabled)return;
      const action=b.dataset.up;
      if(action==='retry'){root.remove();window.PPEUpdates(content);return;}
      const area=find(['audio','apply-audio'].includes(action)?'#up-audio':
          ['save','reset'].includes(action)?'#up-source-status':'#up-app');
      if(action==='install'&&!confirm('Установить '+release.steps.map(i=>i.target).join(' → ')+'? Сервер и подключённые панели временно потеряют связь. Продолжайте только после завершения работы.'))return;
      if(action==='apply-audio'&&!confirm('Обновить назначения для предметов ('+audio.changes.length+')? Изменения получат и открытые панели.'))return;
      controls(true);
      area.classList.remove('up-fail');
      area.textContent=action==='apply-audio'?'Загружаем и проверяем MP3…':action==='check'||action==='audio'?'Проверяем GitHub…':'Выполняем…';
      try {
        if(action==='save'||action==='reset'){
          cfg=await post('source',{repo:find('#up-url').value,reset:action==='reset'});
          render();toast('Источник обновлений сохранён.');
        } else if(action==='check'){
          release=await post(action);
          if (release.state!==cfg.state){cfg={...cfg,state:release.state,message:release.message};
            const keep=release;render();release=keep;controls(true);}
          find('#up-app').innerHTML=preview(release);
        } else if(action==='install'){
          await post('install',{confirm:true,token:release.token,image:release.image,target:release.target});watch();
        } else if(action==='audio'){
          audio=await post(action);
          const changed=audio.changes;
          const count=changed.filter(i=>i.kind==='replace').length;
          area.innerHTML=(changed.length?`<strong>Файлов для загрузки — ${audio.count} · ${(audio.size/1048576).toFixed(1)} МБ</strong>
            ${button('apply-audio','Скачать и назначить',true)}
            <details><summary>Новых назначений — ${changed.length-count}, замен — ${count}</summary>
            <ul>${changed.map(i=>`<li>${esc(i.title)} · ${esc(i.name)} · ${i.kind==='add'?'назначение':'замена'}</li>`).join('')}</ul></details>`:
            'Нет новых записей для ваших предметов.')+
            (audio.skipped.length?`<p>Сохранены ручные назначения — ${audio.skipped.length}.</p>`:'');
        } else if(action==='apply-audio'){
          const result=await post(action,{token:audio.token});
          area.textContent='Загружено файлов — '+result.count+'. Обновлено назначений — '+result.subjects+'.';
        }
      } catch(error) {
        area.classList.add('up-fail');area.textContent=error.message;
      } finally {controls(false);}
    });
    try{
      cfg=await api(endpoint);
      render();
      if(busyState(cfg.state))watch();
    }catch(error){
      find('.update-box').innerHTML=`<section>${esc(error.message)} ${button('retry','Повторить')}</section>`;
    }
  };
})();
