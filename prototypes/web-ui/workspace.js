(() => {
  "use strict";
  const routes = {
    dashboard: ["대시보드","사건 대시보드","layout"],
    intake: ["증거 등록","증거 등록","inbox"],
    files: ["파일 탐색기","파일 탐색기","folders"],
    timeline: ["사건 타임라인","사건 타임라인","timeline"],
    flight: ["비행 궤적","비행 궤적","route"],
    analysis: ["분석 질문","분석 질문","network"]
  };
  const symbols = {
    layout:'<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
    inbox:'<path d="M4 5h16l2 11v4H2v-4zM3 15h5l2 3h4l2-3h5M12 7v6m-3-3 3 3 3-3"/>',
    folders:'<path d="M3 5h7l2 3h9v12H3zM1 2h8"/>',folder:'<path d="M3 5h7l2 3h9v12H3z"/>',
    file:'<path d="M5 2h9l5 5v15H5zM14 2v6h5M8 12h8m-8 4h6"/>',
    timeline:'<path d="M6 3v18m6-15h8m-8 6h5m-5 6h8"/><circle cx="6" cy="6" r="2"/><circle cx="6" cy="16" r="2"/>',
    route:'<circle cx="5" cy="6" r="2"/><circle cx="19" cy="18" r="2"/><path d="M7 6h8a4 4 0 0 1 0 8H9a2 2 0 0 0 0 4h8"/>',
    network:'<rect x="9" y="2" width="6" height="5" rx="1"/><rect x="2" y="16" width="6" height="5" rx="1"/><rect x="16" y="16" width="6" height="5" rx="1"/><path d="M12 7v5M5 16v-4h14v4"/>',
    briefcase:'<rect x="2" y="7" width="20" height="14" rx="2"/><path d="M8 7V4h8v3M2 12c6 3 14 3 20 0M10 13h4"/>',
    chevrons:'<path d="m8 9 4-4 4 4m-8 6 4 4 4-4"/>',chevron:'<path d="m9 5 7 7-7 7"/>',
    clock:'<circle cx="12" cy="12" r="9"/><path d="M12 7v6l4 2"/>',monitor:'<rect x="2" y="3" width="20" height="14" rx="1.5"/><path d="M12 17v4m-5 0h10"/>',
    plus:'<path d="M12 4v16M4 12h16"/>',expand:'<path d="M14 3h7v7m0-7-8 8M10 21H3v-7m0 7 8-8"/>',
    layers:'<path d="m12 2 10 5-10 5L2 7zM2 12l10 5 10-5M2 17l10 5 10-5"/>',
    drone:'<circle cx="5" cy="5" r="3"/><circle cx="19" cy="5" r="3"/><circle cx="5" cy="19" r="3"/><circle cx="19" cy="19" r="3"/><path d="m6 6 12 12m0-12L6 18"/><rect x="9" y="9" width="6" height="6" rx="2"/>',
    list:'<path d="M8 5h13M8 12h13M8 19h13M3 5h1m-1 7h1m-1 7h1"/>',
    alert:'<path d="M11 3 2 19h20L13 3zM12 8v5m0 3v1"/>',activity:'<path d="M2 12h5l3-8 5 16 3-8h4"/>',
    flag:'<path d="M5 22V3m0 1c5-4 8 4 15 0v10c-7 4-10-4-15 0"/>',
    clockback:'<path d="M3 11a9 9 0 1 1 2 7M3 4v7h7M12 7v6l4 2"/>',
    compass:'<circle cx="12" cy="12" r="9"/><path d="m16 8-2 6-6 2 2-6z"/>',
    camera:'<rect x="2" y="6" width="20" height="15" rx="2"/><path d="m6 6 2-3h8l2 3"/><circle cx="12" cy="13" r="4"/>',
    user:'<circle cx="12" cy="8" r="4"/><path d="M4 21v-2a8 8 0 0 1 16 0v2"/>',
    settings:'<path d="M3 6h7m4 0h7M3 12h12m4 0h2M3 18h3m4 0h11"/><circle cx="12" cy="6" r="2"/><circle cx="17" cy="12" r="2"/><circle cx="8" cy="18" r="2"/>',
    control:'<path d="M8 7h8c3 0 4 2 5 8s-2 7-5 2H8c-3 5-6 4-5-2s2-8 5-8zM6 12h5m-2.5-2.5v5M16 12h1m1 2h1"/>',
    menu:'<path d="M3 5h18M3 12h18M3 19h18"/>',close:'<path d="m5 5 14 14M19 5 5 19"/>',
    calendar:'<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 2v6m10-6v6M3 10h18"/>',
    pin:'<path d="M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0z"/><circle cx="12" cy="10" r="2"/>',
    search:'<circle cx="10" cy="10" r="6"/><path d="m15 15 6 6"/>',check:'<path d="m4 12 5 5L20 6"/>',
    database:'<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14a8 3 0 0 0 16 0V5M4 12a8 3 0 0 0 16 0"/>',
    book:'<path d="M4 3h15v18H5c-3 0-3-5 0-5h14M7 7h8"/>',
    play:'<path d="m7 3 14 9-14 9z"/>',pause:'<path d="M7 4v16M17 4v16"/>',
    hash:'<path d="m10 2-4 20M18 2l-4 20M3 9h18M2 15h18"/>',
    target:'<circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="2"/><path d="M12 1v4m0 14v4M1 12h4m14 0h4"/>'
  };
  const aliases={grid:'layout','layout-dashboard':'layout',dashboard:'layout',map:'compass','map-pin':'pin','git-branch':'network',link:'network','user-round':'user',users:'user',smartphone:'monitor',archive:'inbox','file-text':'file',image:'camera',aircraft:'drone',flight:'drone',position:'pin',media:'camera',identity:'user',app:'settings',gaps:'alert','triangle-alert':'alert',warning:'alert',filter:'settings',refresh:'clockback',folderOpen:'folder','folder-open':'folder','chevron-right':'chevron',chart:'activity'};
  function esc(value){return String(value??'').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));}
  function icon(name,size=18){return '<svg aria-hidden="true" focusable="false" width="'+Number(size)+'" height="'+Number(size)+'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">'+(symbols[name]||symbols[aliases[name]]||symbols.file)+'</svg>';}
  const $=id=>document.getElementById(id);
  const state={mode:'demo',page:'dashboard'};
  const caseName=()=>state.mode==='demo'?'HOVER X1 Pro 비행 조사':'로컬 증거 조사';
  const caseId=()=>state.mode==='demo'?'CBR–2026–018':'LOCAL';
  const eventList=()=>state.mode==='demo'?window.Analysis.events:[];
  const descriptions={
    intake:'제조사 플러그인과 출처를 지정하고 조사할 폴더를 등록합니다.',
    files:'작업 폴더의 디렉터리 구조와 파일의 출처를 확인합니다.',
    timeline:'조사 기간의 활동을 시간순으로 확인하고 원본 기록을 추적합니다.',
    flight:'비행 중 기록된 위치와 관측이 끊긴 구간을 확인합니다.',
    analysis:'여덟 가지 분석 질문에서 관련 기록과 판단 근거를 확인합니다.'
  };

  const ink = {'기체':'#9d652d','Android':'#686f55','iOS':'#82969a'};
  const view = {chart:'bars', tab:'overview', source:'전체'};

  function groupedRecords(events) {
    const groups = Array.from({length:13}, (_,i) => {
      const start = '14:'+String(i*2).padStart(2,'0');
      const end = '14:'+String(i*2+1).padStart(2,'0');
      return {start:start+':00',end:end+':59',label:start,counts:{'기체':0,'Android':0,'iOS':0}};
    });
    events.forEach(e => {
      const group = groups.find(g=>e.time>=g.start && e.time<=g.end);
      if(group)group.counts[e.source]++;
    });
    return groups;
  }
  function activityPlot(events) {
    const groups=groupedRecords(events);
    const series=Object.keys(ink).filter(s=>view.source==='전체'||view.source===s);
    const total=g=>series.reduce((n,s)=>n+g.counts[s],0);
    const maximum=Math.max(4,...groups.map(total));
    const x=i=>39+i*47, y=n=>130-n*100/maximum;
    const grid=[0,1,2,3,4].map(k=>{
      const v=k*maximum/4;
      return `<line x1="27" y1="${y(v)}" x2="624" y2="${y(v)}" stroke="#e0ddd2"/><text x="15" y="${y(v)+4}" text-anchor="end">${Number(v.toFixed(1))}</text>`;
    }).join('');
    const lines = view.chart==='lines'?series.map(s=>{
      const points=groups.map((g,i)=>`${x(i)},${y(g.counts[s])}`).join(' ');
      return `<polygon points="${x(0)},130 ${points} ${x(12)},130" fill="${ink[s]}" opacity=".10"/><polyline points="${points}" fill="none" stroke="${ink[s]}" stroke-width="2"/>`;
    }).join(''):'';
    const bars=groups.map((g,i)=>{
      let acc=0;
      const segments=series.map(s=>{
        const h=g.counts[s]*100/maximum; acc+=g.counts[s];
        return `<rect x="${x(i)-8}" y="${y(acc)}" width="16" height="${h}" fill="${ink[s]}"/>`;
      }).join('');
      const summary=series.map(s=>`${s} ${g.counts[s]}건`).join(', ');
      return `<g class="plot-bin" data-bin="${i}" tabindex="0" role="button" aria-label="${g.start}부터 ${g.end}, ${summary}. 기록 보기"><title>${g.label} · ${summary}</title><rect class="hit" x="${x(i)-16}" y="14" width="32" height="118"/>${view.chart==='bars'?segments:''}${i%2===0?`<text x="${x(i)}" y="151" text-anchor="middle">${g.label}</text>`:''}</g>`;
    }).join('');
    return `<svg class="activity-svg" viewBox="0 0 638 160" preserveAspectRatio="none" role="group" aria-label="2분 동안 발생한 출처별 활동 기록 수">${grid}${lines}${bars}</svg>`;
  }
  function counts(info,events){
    const values=[['증거 출처',info.sourceCount,'개','intake'],['증거 파일',info.fileCount,'개','files'],['식별된 비행',new Set(events.map(e=>e.flight).filter(Boolean)).size,'회','flight'],['활동 기록',events.length,'건','timeline']];
    return `<div class="summary-values">${values.map(([title,n,unit,p])=>`<button data-go="${p}"><span>${title}</span><strong>${n}<small>${unit}</small></strong></button>`).join('')}</div>`;
  }
  function timelineBand(events){
    const anchors=events.filter(e=>['e01','e06','e09','e11','e12','e16'].includes(e.id));
    return `<section class="sheet-panel band-panel"><header class="sheet-heading"><h2>사건 흐름</h2><button class="plain-link" data-go="timeline">타임라인 열기 ${icon('chevron',12)}</button></header>${anchors.length?`<div class="band-scroll"><div class="time-band">${anchors.map((e,i)=>{
      const [h,m,s]=e.time.split(':').map(Number);
      const pct=5+((h-14)*3600+m*60+s)/1500*88;
      return `<button style="--x:${pct}%;--c:${ink[e.source]}" class="band-anchor ${i%2?'low':'high'}" data-dash-event="${e.id}"><i></i><span><time>${e.time}</time><b>${esc(e.title)}</b></span></button>`;
    }).join('')}</div></div>`:'<p class="empty-note">분석된 사건 기록이 없습니다.</p>'}</section>`;
  }
  function sourceTable(info,events){
    if(!info.sourceCount)return '<p class="empty-note">등록한 증거 출처가 없습니다.</p>';
    return `<table class="source-table"><thead><tr><th>출처</th><th>파일</th><th>기록</th></tr></thead><tbody>${info.sources.map(s=>{
      const n=events.filter(e=>e.source===s.label).length;
      return `<tr><td><button class="source-open" ${state.mode==='demo'?`data-source-folder="${esc(s.key)}"`:'data-local-folder="'+esc(s.key)+'"'}><i style="--c:${ink[s.label]||'#9b998a'}"></i>${esc(s.label)}</button></td><td>${s.count}</td><td>${n}</td></tr>`;
    }).join('')}</tbody></table>`;
  }
  function sourceComparison(info,events){
    const rows=info.sources.map(source=>{
      const observed=events.filter(e=>e.source===source.label);
      return `<tr><th>${esc(source.label)}</th><td>${source.count}</td><td>${observed.length}</td><td>${observed[0]?.time||'—'}</td><td>${observed.at(-1)?.time||'—'}</td></tr>`;
    }).join('');
    return `<section class="sheet-panel compare-sheet"><header class="sheet-heading"><h2>출처별 관측 범위</h2><span>KST</span></header><div class="compare-scroll"><table><thead><tr><th>출처</th><th>파일</th><th>기록</th><th>첫 기록</th><th>마지막 기록</th></tr></thead><tbody>${rows}</tbody></table></div></section>`;
  }
  function dashboard(root){
    const events=eventList(), demo=state.mode==='demo', info=window.Evidence.getSummary();
    const filtered=events.filter(e=>view.source==='전체'||e.source===view.source);
    const scopeTabs=`<div class="desk-tabs" role="tablist" aria-label="대시보드 보기"><button type="button" role="tab" data-desk-tab="overview" aria-selected="${view.tab==='overview'}">사건 개요</button><button type="button" role="tab" data-desk-tab="sources" aria-selected="${view.tab==='sources'}">출처 비교</button></div>`;
    const index=`<section class="sheet-panel"><header class="sheet-heading"><h2>분석 질문</h2><span>8개 항목</span></header><div class="question-index">${window.Analysis.questions.map((q,i)=>`<button data-dash-question="${q.id}"><span>${String(i+1).padStart(2,'0')}</span>${esc(q.title)}${icon('chevron',12)}</button>`).join('')}</div></section>`;
    const filterControl=`<label class="source-select">출처 <select id="dash-source" aria-label="활동 차트의 출처">${['전체',...Object.keys(ink)].map(s=>`<option${s===view.source?' selected':''}>${s}</option>`).join('')}</select></label>`;
    const plot=`<section class="sheet-panel chart-panel"><header class="sheet-heading"><h2>시간대별 활동</h2><div class="switch-group" aria-label="차트 표시 방식">${[['bars','막대'],['lines','선']].map(([k,v])=>`<button data-chart="${k}" aria-pressed="${k===view.chart}">${v}</button>`).join('')}</div></header>${demo?`<div class="plot-tools"><span class="plot-meta">2026. 11. 18.　/　2분 간격</span>${filterControl}</div>${activityPlot(events)}<div class="plot-foot">${Object.keys(ink).map(s=>`<span><i style="--c:${ink[s]}"></i>${s}</span>`).join('')}<small>${filtered.length}건 · KST</small></div>`:'<p class="empty-note">분석 엔진의 활동 기록을 기다리는 중입니다.</p>'}</section>`;
    const breakdown=`<section class="sheet-panel"><header class="sheet-heading"><h2>증거 출처</h2><button class="plain-link" data-go="intake">등록 관리 ${icon('chevron',12)}</button></header>${sourceTable(info,events)}</section>`;
    const archives=view.tab==='sources'?`<section class="sheet-panel"><header class="sheet-heading"><h2>출처별 파일</h2></header><div class="file-index">${[...new Set(filtered.map(e=>e.path))].map(p=>`<button data-source-folder="${esc(p)}">${icon('file',15)}<span>${esc(p)}</span>${icon('chevron',12)}</button>`).join('')||'<p class="empty-note">파일 탐색기에서 등록한 로컬 폴더를 확인하세요.</p>'}</div></section>`:'';
    root.innerHTML=scopeTabs+`<div class="dash-sheet">${counts(info,events)}<div class="desk-columns"><div>${view.tab==='sources'?sourceComparison(info,events):''}${plot}${view.tab==='overview'?timelineBand(events):archives}</div><aside>${breakdown}${index}</aside></div></div>`;
    root.querySelector('.desk-tabs').onkeydown=e=>{
      const tab=e.target.closest('[data-desk-tab]');
      if(!tab||!['ArrowLeft','ArrowRight','Home','End'].includes(e.key))return;
      e.preventDefault();
      view.tab=e.key==='Home'?'overview':e.key==='End'?'sources':view.tab==='overview'?'sources':'overview';
      dashboard(root);
      root.querySelector('[data-desk-tab="'+view.tab+'"]').focus();
    };
    const select=$('dash-source'); if(select)select.onchange=()=>{view.source=select.value;dashboard(root);$('dash-source').focus({preventScroll:true});};
    root.querySelectorAll('[data-bin]').forEach(el=>{
      const open=()=>{const bin=groupedRecords(events)[Number(el.dataset.bin)];window.Analysis.showRange(bin.start,bin.end,view.source);};
      el.onclick=open; el.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();open();}};
    });
  }
  function updateSourceTree(){
    const demo=state.mode==='demo';
    const info=window.Evidence.getSummary();
    $('source-tree').innerHTML=`<div class="nav-label">증거 디렉터리</div><button class="tree-root" data-go="files">${icon('folders',16)}${esc(info.workspaceName)}</button><div class="tree-branches">${info.sources.map(s=>`<button ${demo?`data-source-folder="${esc(s.key)}"`:'data-local-folder="'+esc(s.key)+'"'}>${icon('folder',14)}<span>${esc(s.name)}</span></button>`).join('')}</div>`;
  }
  document.addEventListener('evidence-folder-change',updateSourceTree);
  function render(){
    window.FlightMap.cleanup();
    const p=state.page, route=routes[p], demo=state.mode==='demo';
    document.body.dataset.page=p;
    $('nav').innerHTML=[['작업 공간',['dashboard','intake','files']],['분석 도구',['timeline','flight','analysis']]].map(([label,pages])=>`<div class="nav-group"><span class="nav-label">${label}</span>${pages.map(key=>`<a href="#${key}" class="nav-link${p===key?' active':''}" ${p===key?'aria-current="page"':''}>${icon(routes[key][2],17)}<span>${routes[key][0]}</span></a>`).join('')}</div>`).join('');
    updateSourceTree();
    $('case-id-side').textContent=caseId();
    $('case-mode').innerHTML='<i></i>'+(demo?'예시 사건':'로컬 증거');
    $('context-line').innerHTML=`작업 공간 <span>/</span> ${esc(caseId())} <span>/</span> ${route[0]}`;
    $('page-title').textContent=p==='dashboard'?caseName():route[1];
    $('page-description').textContent=p==='dashboard'?(demo?'2026년 11월 18일　·　14:01:08 – 14:24:06 KST':'사용자가 지정한 증거 폴더'):descriptions[p];
    $('page-actions').innerHTML=p==='dashboard'?`<button class="btn primary" data-go="intake">${icon('plus',15)}증거 등록</button>`:'';
    document.title='CERBERUS · '+route[1];
    const root=$('content');root.replaceChildren();
    if(p==='dashboard')dashboard(root);
    else if(p==='files'||p==='intake')window.Evidence.render(p,root);
    else if(p==='flight')window.FlightMap.render(root);
    else window.Analysis.render(p,root);
  }
  function setMenu(open){document.body.classList.toggle('menu-open',open);$('nav-scrim').hidden=!open;document.querySelector('.menu-trigger').setAttribute('aria-expanded',String(open));}
  function go(p,historyMode='push'){
    if(!Object.hasOwn(routes,p))p='dashboard';
    if(location.hash!=='#'+p&&historyMode!=='none')history[historyMode==='replace'?'replaceState':'pushState'](null,'','#'+p);
    if(p==='intake')state.mode='local';
    state.page=p;setMenu(false);render();window.scrollTo(0,0);
    if(historyMode==='push')$('workspace').focus({preventScroll:true});
  }
  function setMode(mode){if(!['demo','local'].includes(mode))return;state.mode=mode;if(mode==='demo'&&state.page==='intake'){go('dashboard');return;}render();}
  window.App={state,go,setMode,esc,icon};
  function caseDialog(){
    $('case-options').innerHTML=[['demo','예시 사건','CBR–2026–018 · HOVER X1 Pro 비행 조사'],['local','로컬 증거','이 브라우저에서 선택한 증거 폴더']].map(([mode,title,sub])=>'<button type="button" class="case-option" data-mode="'+mode+'">'+icon(mode==='demo'?'briefcase':'folder')+'<span><b>'+title+'</b><small>'+sub+'</small></span>'+(state.mode===mode?icon('check'):'')+'</button>').join('');
    $('case-dialog').showModal();
  }
  document.addEventListener('click',e=>{
    const el=e.target.closest('[data-go],[data-dash-event],[data-dash-question],[data-chart],[data-desk-tab],[data-source-folder],[data-local-folder],[data-action="case"],[data-mode],.nav-link,.brand,.menu-trigger,#nav-scrim');if(!el)return;
    if(el.matches('.nav-link,.brand')){e.preventDefault();go(el.hash.slice(1));}
    else if(el.matches('.menu-trigger,#nav-scrim'))setMenu(!document.body.classList.contains('menu-open'));
    else if(el.dataset.go)go(el.dataset.go);
    else if(el.dataset.dashEvent)window.Analysis.showEvent(el.dataset.dashEvent);
    else if(el.dataset.chart){view.chart=el.dataset.chart;dashboard($('content'));document.querySelector('[data-chart="'+view.chart+'"]').focus({preventScroll:true});}
    else if(el.dataset.deskTab){view.tab=el.dataset.deskTab;dashboard($('content'));document.querySelector('[data-desk-tab="'+view.tab+'"]').focus({preventScroll:true});}
    else if(el.dataset.sourceFolder)window.Evidence.openPath(el.dataset.sourceFolder);
    else if(el.dataset.localFolder)window.Evidence.openLocalFolder(el.dataset.localFolder);
    else if(el.dataset.dashQuestion)window.Analysis.showQuestion(el.dataset.dashQuestion);
    else if(el.dataset.action==='case')caseDialog();
    else if(el.dataset.mode){$('case-dialog').close();setMode(el.dataset.mode);}
  });
  window.addEventListener('popstate',()=>go(location.hash.slice(1),'none'));
  document.addEventListener('keydown',e=>{if(e.key==='Escape')setMenu(false);});
  document.querySelectorAll('[data-icon]').forEach(el=>el.innerHTML=icon(el.dataset.icon,el.classList.contains('case-chevron')?13:16));
  go(location.hash.slice(1)||'dashboard','replace');
})();
