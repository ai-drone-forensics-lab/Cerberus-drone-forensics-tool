(() => {
  'use strict';

  const width = 1800;
  const height = 1000;
  const metresPerPixel = .2;
  const startTime = 14 * 3600 + 5 * 60 + 12;
  const duration = 875;
  const gapStart = 418;
  const gapEnd = 520;


  let dispose = () => {};
  let requestedSample = null;
  const sessionViews = new Map();
  const previewSessions = new Map();
  const evidenceSessionId = 'flight-evidence-01';

  // Positions use a fictional local survey grid. The two arrays are independent observations.
  const keyframes = [
    [
      [0, 395, 600, 0], [36, 468, 581, 16], [68, 532, 541, 31],
      [112, 563, 418, 47], [158, 661, 391, 57], [197, 735, 327, 62],
      [245, 821, 331, 66], [284, 915, 277, 73], [333, 1053, 283, 77],
      [374, 1109, 247, 81], [418, 1214, 258, 85]
    ],
    [
      [520, 1374, 358, 79], [555, 1340, 420, 77], [603, 1222, 456, 72],
      [646, 1140, 547, 66], [690, 1012, 563, 60], [735, 872, 603, 56],
      [789, 751, 645, 42], [831, 610, 628, 28], [875, 465, 655, 0]
    ]
  ];

  function sampleSegment(frames) {
    const rows = [];
    frames.slice(1).forEach((frame, index) => {
      const from = frames[index];
      for (let sec = from[0]; sec < frame[0]; sec += 8) {
        const ratio = (sec - from[0]) / (frame[0] - from[0]);
        rows.push({
          sec,
          x: from[1] + ratio * (frame[1] - from[1]),
          y: from[2] + ratio * (frame[2] - from[2]),
          alt: Math.round(from[3] + ratio * (frame[3] - from[3]))
        });
      }
    });
    const [sec, x, y, alt] = frames[frames.length - 1];
    rows.push({sec, x, y, alt});
    return rows;
  }

  const segments = keyframes.map(sampleSegment);
  const samples = segments.flat();
  const peak = Math.max(...samples.map(p => p.alt));
  const telemetryPath = 'aircraft/logs/flight_001.csv';
  const telemetryHeader = [
    '# Synthetic case CBR-2026-018',
    '# 2026-11-18 UTC, local grid relative to takeoff',
    'time,flight,aircraft,state,fix,E_m,N_m,relative_alt_m'
  ];

  function localGrid(sample) {
    return {
      east: Number(((sample.x - 395) * metresPerPixel).toFixed(1)),
      north: Number(((600 - sample.y) * metresPerPixel).toFixed(1))
    };
  }

  function clock(offset) {
    const seconds = startTime + offset;
    return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
      .map(n => String(n).padStart(2, '0')).join(':');
  }

  if (window.CaseFilePreviews) {
    const rows = samples.map(sample => {
      const {east, north} = localGrid(sample);
      const state = sample.sec === duration ? 'landed' : 'airborne';
      return [clock(sample.sec), 'F-01', 'HX-DEMO-01', state, 'valid', east, north, sample.alt].join(',');
    });
    window.CaseFilePreviews[telemetryPath] = [...telemetryHeader, ...rows].join('\n');
  }

  function at(second) {
    if (second > gapStart && second < gapEnd) return null;
    return samples.findLast(p => p.sec <= second);
  }

  const timeSeconds = value => value.split(':').reduce((sum,part)=>sum*60+Number(part),0);
  function sessionClock(start,offset){
    const seconds=(timeSeconds(start)+Math.round(offset))%86400;
    return [Math.floor(seconds/3600),Math.floor(seconds/60)%60,seconds%60].map(value=>String(value).padStart(2,'0')).join(':');
  }
  function coordinateAt(center,east,north){
    return [center[0]+east/(111320*Math.cos(center[1]*Math.PI/180)),center[1]+north/111320];
  }
  function registerPreviewSessions(cards){
    previewSessions.clear();
    cards.forEach(card=>{
      const durationSeconds=(timeSeconds(card.endTime)-timeSeconds(card.startTime)+86400)%86400;
      const distances=[0];
      card.points.slice(1).forEach((point,index)=>distances.push(distances[index]+Math.hypot(point[0]-card.points[index][0],point[1]-card.points[index][1])));
      const length=distances.at(-1),maxAlt=parseFloat(card.altitude);
      // Only UI fixtures receive generated timing and altitude; evidence samples remain untouched.
      const route=card.points.map(([east,north],index)=>{
        const fraction=distances[index]/length;
        return {sec:Math.round(fraction*durationSeconds),east,north,alt:Math.round(maxAlt*Math.sin(Math.PI*fraction)**.8)};
      });
      const highest=route.reduce((a,b)=>a.alt>=b.alt?a:b);
      const clock=offset=>sessionClock(card.startTime,offset);
      const events=[[route[0],'start','이륙 확인'],[highest,'peak','최고 고도'],[route.at(-1),'end','착륙 확인']].map(([sample,key,title])=>({id:card.id+'-'+key,sec:sample.sec,time:clock(sample.sec),title,source:'예시'}));
      previewSessions.set(card.id,{...card,preview:true,durationSeconds,segments:[route],samples:route,events,clock,
        coordinate:sample=>coordinateAt(card.center,sample.east,sample.north),
        localGrid:sample=>({east:Number((sample.east-route[0].east).toFixed(1)),north:Number((sample.north-route[0].north).toFixed(1))}),
        at:second=>route.findLast(point=>point.sec<=second),routeSegments:[card.points]});
    });
  }
  function evidenceSession(){
    const routeSegments=segments.map(group=>group.map(point=>{const {east,north}=localGrid(point);return [east,north];}));
    const distance=routeSegments.reduce((total,group)=>total+group.slice(1).reduce((sum,point,index)=>sum+Math.hypot(point[0]-group[index][0],point[1]-group[index][1]),0),0);
    return {id:evidenceSessionId,model:'HOVERAir X1 Pro',date:'2026. 11. 18.',startTime:clock(0),endTime:clock(duration),
      duration:'14분 35초',altitude:peak+' m',distance:Math.round(distance)+' m',center:[127.0358,37.5431],
      preview:false,durationSeconds:duration,segments,samples,clock,localGrid,at,routeSegments,points:routeSegments.flat(),
      coordinate:sample=>{const {east,north}=localGrid(sample);return coordinateAt([127.0358,37.5431],east,north);},
      events:window.Analysis.events.filter(event=>event.flight==='F-01'&&event.time>=clock(0)&&event.time<=clock(duration))};
  }
  const engineSessions=new Map();let engineCaseKey=null;
  function registerEngineSessions(cards,events={},caseKey=""){
    if(engineCaseKey!==caseKey){sessionViews.clear();requestedSample=null;engineCaseKey=caseKey;}
    engineSessions.clear();
    for(const card of cards){
      const groups=card.samples.filter(g=>g.length),samples=groups.flat();
      if(!samples.length)continue;
      const clock=second=>card.utc?new Date((card.baseTime+second)*1000).toISOString().slice(11,23):'UTC 미확정';
      engineSessions.set(card.id,{...card,actual:true,preview:false,segments:groups,samples,clock,events:events[card.id]||[],
        coordinate:p=>[p.longitude,p.latitude],localGrid:p=>({east:(p.longitude-samples[0].longitude)*111320*Math.cos(p.latitude*Math.PI/180),north:(p.latitude-samples[0].latitude)*111320}),
        at:second=>{const group=groups.find(g=>second>=g[0].sec&&second<=g.at(-1).sec);if(!group)return null;
          let low=0,high=group.length;while(low<high){const mid=(low+high)>>>1;if(group[mid].sec<=second)low=mid+1;else high=mid;}return group[low-1]||null;}});
    }
  }
  function listSessions(){
    if(App.state.mode==='engine')return [...engineSessions.values()];
    const key=session=>session.date.match(/\d+/g).map((part,index)=>index?part.padStart(2,'0'):part).join('-')+'T'+session.startTime;
    return [evidenceSession(),...previewSessions.values()].sort((a,b)=>key(a).localeCompare(key(b)));
  }
  function openSession(id,focus='picker'){
    if(App.state.mode==='engine'){if(engineSessions.has(id))post({type:'session',id});return engineSessions.has(id);}
    if(App.state.mode!=='demo'||!listSessions().some(session=>session.id===id))return false;
    const url=new URL(location.href);url.searchParams.set('flight',id);url.hash='flight';
    if(url.href!==location.href)history.pushState(null,'',url);
    App.go('flight','none');
    const target=document.querySelector(focus==='picker'?'[data-session-picker]':'[data-session-step="'+focus+'"]');
    (target&&!target.disabled?target:document.querySelector('[data-session-picker]'))?.focus({preventScroll:true});
    return true;
  }

  function mapMarkup(compact) {
    return `<div class="fm-stage ${compact ? 'fm-compact' : 'fm-full'}">
      <canvas aria-label="로컬 동·북 거리 좌표계에 표시한 F-01 비행 궤적. 이륙과 착륙 지점 및 위치 기록이 끊긴 구간을 표시합니다."></canvas>
      <div class="fm-map-id">LOCAL E/N <span>·</span> 상대 위치 (m)</div>
      <div class="fm-north" aria-label="북쪽">N<i></i></div>
      ${compact ? '' : '<div class="fm-key"><span class="fm-key-line"></span> 관측 궤적 <span class="fm-key-gap"></span> 기록 공백</div>'}
      <div class="fm-grid-origin" title="지도의 왼쪽 아래 모서리에서 측정한 로컬 좌표"></div>
      <div class="fm-scale"><b></b><span></span></div>
      ${compact ? '' : `<div class="fm-tools">
        <button type="button" data-map-action="plus" aria-label="지도 확대" title="확대">+</button>
        <button type="button" data-map-action="minus" aria-label="지도 축소" title="축소">−</button>
        <button type="button" data-map-action="home" aria-label="지도 초기 위치" title="초기 위치">⌖</button>
      </div>`}
    </div>`;
  }

  function initMap(host, compact, onSelect) {
    host.innerHTML = mapMarkup(compact);
    const stage = host.firstElementChild;
    const canvas = stage.querySelector('canvas');
    const ctx = canvas.getContext('2d');
    const scaleBar = stage.querySelector('.fm-scale');
    const chartFont = getComputedStyle(stage).fontFamily;
    let zoom = 1;
    let cx = width / 2, cy = height / 2;
    let scale = 1, cw = 1, ch = 1;
    let cursor = null, dragging = null;
    let disposed = false;

    const centerX = () => (cw - (compact ? 0 : 330)) / 2;
    const pixel = (x, y) => [(x - cx) * scale + centerX(), (y - cy) * scale + ch / 2];
    const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

    function redraw() {
      if (disposed || !ctx) return;
      const box = stage.getBoundingClientRect();
      if (!box.width || !box.height) return;
      cw = box.width; ch = box.height;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.round(cw * dpr);
      canvas.height = Math.round(ch * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      // Fit the sampled extent with room for labels on every side.
      scale = Math.min((cw - (compact ? 0 : 330)) / 1250, (ch - 150) / 720) * zoom;
      if (zoom === 1) { cx = 865; cy = 464; }
      const halfX = Math.min(width / 2, centerX() / scale);
      const halfY = Math.min(height / 2, ch / scale / 2);
      cx = clamp(cx, halfX, width - halfX);
      cy = clamp(cy, halfY, height - halfY);
      const paper = ctx.createLinearGradient(0, 0, cw, ch);
      paper.addColorStop(0, '#f3f4f0');
      paper.addColorStop(.55, '#e6e9df');
      paper.addColorStop(1, '#e7dece');
      ctx.fillStyle = paper;
      ctx.fillRect(0, 0, cw, ch);
      drawGrid();
      drawTrack();
      const corner = localGrid({x:cx - cw/(2*scale),y:cy + ch/(2*scale)});
      stage.querySelector('.fm-grid-origin').textContent = `E ${Math.round(corner.east)}   N ${Math.round(corner.north)} m`;
      const metreWidth = 1 / metresPerPixel * scale;
      const distance = [2, 5, 10, 20, 25, 50, 100].filter(m => m * metreWidth <= 66).pop() || 1;
      scaleBar.querySelector('b').style.width = `${distance * metreWidth}px`;
      scaleBar.querySelector('span').textContent = `${distance} m`;
    }

    function drawGrid() {
      const interval = zoom > 2.8 ? 10 : zoom > 1.4 ? 25 : 50;
      const stride = interval / metresPerPixel;
      const offsetX = 395 % stride, offsetY = 600 % stride;
      ctx.save();
      ctx.fillStyle = '#89937b40';
      for (let x = 395 % (stride/5); x <= width; x += stride/5) {
        for (let y = 600 % (stride/5); y <= height; y += stride/5) {
          const [sx,sy] = pixel(x,y);
          ctx.fillRect(sx-.55,sy-.55,1.1,1.1);
        }
      }
      ctx.strokeStyle = '#8a957b28';
      ctx.lineWidth = .55;
      ctx.beginPath();
      for (let x = offsetX; x <= width; x += stride) {
        const [sx] = pixel(x, 0);
        ctx.moveTo(sx, 0); ctx.lineTo(sx, ch);
      }
      for (let y = offsetY; y <= height; y += stride) {
        const [, sy] = pixel(0, y);
        ctx.moveTo(0, sy); ctx.lineTo(cw, sy);
      }
      ctx.stroke();

      ctx.fillStyle = '#6d6551';
      ctx.shadowColor = 'transparent';
      ctx.font = '11px ' + chartFont;
      ctx.textBaseline = 'middle';
      ctx.textAlign = 'center';
      for (let x = offsetX; x <= width; x += stride) {
        const [sx] = pixel(x, 0);
        if (sx < 142 || sx > cw-58) continue;
        ctx.fillText(String(Math.round((x-395)*metresPerPixel)), sx, 11);
      }
      ctx.textAlign = 'left';
      for (let y = offsetY; y <= height; y += stride) {
        const [, sy] = pixel(0, y);
        if (sy < 45 || sy > ch-45) continue;
        ctx.fillText(String(Math.round((600-y)*metresPerPixel)), 7, sy-5);
      }
      ctx.restore();
    }

    function drawTrack() {
      ctx.save();
      ctx.lineJoin = 'round'; ctx.lineCap = 'round';
      for (const segment of segments) {
        ctx.beginPath();
        segment.forEach((p,index) => {
          const [x,y] = pixel(p.x,p.y);
          if (index === 0) ctx.moveTo(x,y); else ctx.lineTo(x,y);
        });
        ctx.strokeStyle = '#faf6e9'; ctx.lineWidth = 4;ctx.stroke();
        ctx.strokeStyle = '#775632'; ctx.lineWidth = compact ? 1.6 : 2.1; ctx.stroke();

        for (let i = 5; i < segment.length-1; i += 8) {
          const [x,y] = pixel(segment[i].x,segment[i].y);
          ctx.beginPath();ctx.arc(x,y,2.2,0,2*Math.PI);
          ctx.fillStyle = '#b07a38';ctx.fill();ctx.strokeStyle='#fff9e5';ctx.lineWidth=.9;ctx.stroke();
        }
      }
      for (const p of [segments[0].at(-1),segments[1][0]]) {
        const [x,y] = pixel(p.x,p.y);
        ctx.beginPath();ctx.arc(x,y,3.8,0,2*Math.PI);
        ctx.fillStyle = '#f5f0e2';ctx.fill();
        ctx.strokeStyle = '#514a37';ctx.lineWidth = 1.5;ctx.stroke();
      }
      drawGap();
      endpoint(samples[0], window.daftTranslate?.('이륙')??'이륙', -1);
      endpoint(samples.at(-1), window.daftTranslate?.('착륙')??'착륙', 1);
      if (cursor) {
        const [x,y] = pixel(cursor.x,cursor.y);
        ctx.strokeStyle = '#6a5133';ctx.lineWidth=1;
        ctx.beginPath();ctx.arc(x,y,9,0,Math.PI*2);ctx.stroke();
        ctx.fillStyle = '#f8cf89';ctx.strokeStyle = '#423a28';ctx.lineWidth=1.2;
        ctx.beginPath();ctx.arc(x,y,3.5,0,Math.PI*2);ctx.fill();ctx.stroke();
      }
      ctx.restore();
    }

    function endpoint(p, label, dir) {
      const [x,y] = pixel(p.x,p.y);
      if (x < -4 || x > cw+4 || y < -4 || y > ch+4) return;
      const dirX = (dir < 0 && x < 85) || (dir > 0 && cw-x < 85) ? -dir : dir;
      const dirY = dir < 0 && y < 70 ? 1 : dir > 0 && y > ch-65 ? -1 : dir;
      const bendX = x + dirX * 15;
      const tipX = bendX + dirX * (cw < 410 ? 40 : 61);
      const tipY = y + dirY * (cw < 410 ? 21 : 32);

      ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(bendX,tipY);ctx.lineTo(tipX,tipY);
      ctx.strokeStyle='#f7f2e4';ctx.lineWidth=2;ctx.stroke();
      ctx.strokeStyle='#716749';ctx.lineWidth=.8;ctx.stroke();
      ctx.beginPath();ctx.arc(x,y,5,0,2*Math.PI);ctx.fillStyle='#d6a466';ctx.fill();
      ctx.strokeStyle='#4d402b';ctx.lineWidth=1.1;ctx.stroke();
      ctx.beginPath();ctx.arc(x,y,1.25,0,2*Math.PI);ctx.fillStyle='#392e20';ctx.fill();

      ctx.textAlign = dirX < 0 ? 'left' : 'right';
      ctx.textBaseline = 'alphabetic';
      ctx.fillStyle = '#37372c'; ctx.strokeStyle = '#f7f2e4'; ctx.lineWidth = 2.8;
      ctx.font = '600 13px ' + chartFont;
      ctx.strokeText(label,tipX,tipY-5);ctx.fillText(label,tipX,tipY-5);
      ctx.fillStyle = '#695b42';ctx.font = '11px ' + chartFont;
      ctx.strokeText(clock(p.sec),tipX,tipY+12);ctx.fillText(clock(p.sec),tipX,tipY+12);
    }

    function drawGap() {
      if (cw < 460) return;
      const [endX,endY] = pixel(segments[0].at(-1).x,segments[0].at(-1).y);
      const [nextX,nextY] = pixel(segments[1][0].x,segments[1][0].y);
      const x = (endX+nextX)/2, y = (endY+nextY)/2-5;
      ctx.textAlign='center';ctx.font='12px ' + chartFont;
      ctx.strokeStyle='#f7f2e4';ctx.lineWidth=3.5;ctx.strokeText('102초 공백',x,y);
      ctx.fillStyle='#675c45';ctx.fillText('102초 공백',x,y);
    }
    function setZoom(next, anchorX = centerX(), anchorY = ch / 2) {
      const prev = zoom;
      zoom = clamp(next, 1, 5);
      cx += (anchorX - centerX()) / scale * (1 - prev / zoom);
      cy += (anchorY - ch / 2) / scale * (1 - prev / zoom);
      redraw();
    }

    if (!compact) {
      stage.querySelectorAll('.fm-tools button').forEach(button => button.onclick = () => {
        const action = button.dataset.mapAction;
        setZoom(action === 'home' ? 1 : zoom * (action === 'plus' ? 1.35 : 1/1.35));
      });
      canvas.addEventListener('wheel', event => {
        event.preventDefault();
        const rect = canvas.getBoundingClientRect();
        setZoom(zoom * (event.deltaY < 0 ? 1.14 : 1/1.14), event.clientX-rect.left,event.clientY-rect.top);
      }, {passive:false});
      canvas.onpointerdown = e => {
        dragging = {x:e.clientX,y:e.clientY,worldX:cx,worldY:cy,moved:false};
        canvas.setPointerCapture(e.pointerId);
      };
      canvas.onpointermove = e => {
        if (!dragging) return;
        const dx = e.clientX - dragging.x, dy = e.clientY - dragging.y;
        if (Math.hypot(dx,dy) > 4) dragging.moved = true;
        if (!dragging.moved || zoom === 1) return;
        cx = dragging.worldX - dx / scale;
        cy = dragging.worldY - dy / scale;
        redraw();
      };
      canvas.onpointercancel = () => { dragging = null; };
      canvas.onpointerup = e => {
        if (!dragging) return;
        if (!dragging.moved) {
          const box = canvas.getBoundingClientRect();
          const x = e.clientX - box.left, y = e.clientY - box.top;
          const nearest = samples.reduce((best,p) => {
            const [sx,sy] = pixel(p.x,p.y);
            const dist = Math.hypot(sx-x,sy-y);
            return dist < best.distance ? {p,distance:dist} : best;
          }, {p:null,distance:17});
          if (nearest.p) onSelect(nearest.p.sec);
        }
        dragging = null;
      };
    }
    const resize = new ResizeObserver(redraw);
    resize.observe(stage);
    document.fonts?.ready.then(redraw);

    redraw();
    return {
      cursor(p) {cursor=p;redraw();},
      remove() {disposed=true;resize.disconnect();}
    };
  }

  function initSpatialMap(host, onSelect, session) {
    return window.NavigationMap.create(host,{segments:session.segments,clock:session.clock,coordinate:session.coordinate,onSelect,
      evidence:session.actual,theme:host.closest('.flight-workbench')?.dataset.mapTone||'light'});
  }

  function cleanup() { dispose(); dispose = () => {}; }
  function localEmpty(root) {
    root.innerHTML = '<section class="panel fm-empty"><h2>위치 기록 대기 중</h2><p>등록한 폴더의 위치 기록을 분석하면 비행 궤적이 여기에 표시됩니다.</p><button class="btn" type="button">증거 폴더 확인</button></section>';
    root.querySelector('button').onclick = () => App.go('files');
  }

  function mount(container, options = {}) {
    cleanup();
    if (App.state.mode !== 'demo') { localEmpty(container); return; }
    const instance = initMap(container, options.compact !== false, () => {});
    dispose = () => instance.remove();
  }

  function viewTabs() {
    return `<div class="fm-view-controls" role="group" aria-label="궤적 보기 조절">
      <button type="button" data-canvas-mode="3d" aria-pressed="true">3D</button>
      <button type="button" data-canvas-mode="top" aria-pressed="false">상단 보기</button>
      <span class="fm-control-divider"></span><button type="button" data-canvas-action="out" aria-label="보기 축소">−</button><button type="button" data-canvas-action="in" aria-label="보기 확대">＋</button><button type="button" data-canvas-action="fit">화면 맞춤</button>
    </div>`;
  }

  function bindViewTabs(root, stopPlayback, spatial) {
    const frame = root.querySelector('.fm-flight');
    const satellite = root.querySelector('.fm-satellite');
    frame.dataset.view = 'plan';
    let mapMounted=false,mapReady=false;
    const modes=[...root.querySelectorAll('[data-canvas-mode]')];
    const actions=[...root.querySelectorAll('[data-canvas-action]')];
    function updateActions(){actions.forEach(button=>button.disabled=frame.dataset.view==='satellite'?!mapReady:!spatial);}
    modes.forEach(button=>button.onclick=()=>{
      stopPlayback();const mode=button.dataset.canvasMode;
      frame.dataset.view=mode==='map'?'satellite':'plan';
      modes.forEach(option=>option.setAttribute('aria-pressed',String(option===button)));
      if(mode==='map'&&!mapMounted){mapMounted=true;window.Satellite.mount(satellite,ready=>{mapReady=ready;updateActions();});}
      else if(mode!=='map')spatial?.view(mode);
      updateActions();
    });
    actions.forEach(button=>button.onclick=()=>{
      if(frame.dataset.view==='satellite')window.Satellite.control(button.dataset.canvasAction);
      else spatial?.adjust(button.dataset.canvasAction);
    });
    updateActions();
    return () => window.Satellite.cleanup();
  }

  const displayDate = value => App.esc(value.replace(/ · UTC$/, ''));

  function render(root) {
    cleanup();
    if(App.state.mode!=='demo'&&App.state.mode!=='engine'){localEmpty(root);return;}
    const sessions=listSessions(),requestedId=new URL(location.href).searchParams.get('flight');
    const session=sessions.find(item=>item.id===requestedId)||sessions.find(item=>item.id===evidenceSessionId)||sessions[0];if(!session){
      if(App.state.mode==='engine')root.innerHTML='<section class="panel fm-empty"><h2>표시할 비행 궤적이 없습니다.</h2><p>이 분석 결과에는 표시 가능한 위치 기록이 없습니다.</p></section>';
      else localEmpty(root);
      return;
    }
    const sessionIndex=sessions.indexOf(session),flightEvents=session.events;
    const initial=requestedSample?.sessionId===session.id?requestedSample:sessionViews.get(session.id);requestedSample=null;
    const {clock,at,samples,localGrid}=session,duration=session.durationSeconds,startTime=timeSeconds(session.startTime);
    const importantEvents=session.actual?flightEvents.slice(0,5):session.preview?flightEvents:['e06','e10','e11','e12'].map(id=>flightEvents.find(event=>event.id===id)).filter(Boolean);
    const mapTone='white-glass';
    // Retire the old dark-preview query without changing the selected case.
    const pageUrl=new URL(location.href);
    pageUrl.searchParams.delete('mapTheme');pageUrl.searchParams.set('flight',session.id);
    if(pageUrl.href!==location.href)history.replaceState(history.state,'',pageUrl);
    let second=initial?.seconds??(session.actual?samples[0].sec:0), selected=initial?initial.eventId:session.actual?null:session.preview?flightEvents[0].id:'e06', timer=null, tab=initial?.tab||'details', mapMode='3d';
    root.innerHTML=`<header class="work-heading flight-heading"><div><h1>비행 궤적</h1><span>${App.esc(session.model)}</span></div>
      <div class="flight-session-nav" role="group" aria-label="비행 세션 이동">
        <button class="flight-session-arrow" data-session-step="-1" aria-label="이전 비행" title="이전 비행" ${sessionIndex===0?'disabled':''}>${App.icon('chevron',14)}</button>
        <button class="flight-session-picker" data-session-picker aria-label="비행 선택" aria-haspopup="dialog" aria-expanded="false" aria-controls="flight-session-list">${App.icon('calendar',14)}<time>${displayDate(session.date)}</time><span>${session.startTime} – ${session.endTime}</span>${App.icon('chevron',12)}</button>
        <button class="flight-session-arrow" data-session-step="1" aria-label="다음 비행" title="다음 비행" ${sessionIndex===sessions.length-1?'disabled':''}>${App.icon('chevron',14)}</button>
        <div id="flight-session-list" class="flight-session-list" role="dialog" aria-label="비행 선택 목록" hidden><header><b>비행 선택</b><span>${sessions.length}개 ${session.actual?'기록 세션':'비행'} · 날짜순</span></header><div class="flight-session-options">${sessions.map(item=>`<button data-session-id="${item.id}" aria-pressed="${item.id===session.id}"><span><time>${displayDate(item.date)}</time><small>${item.startTime} – ${item.endTime}</small></span><span>${item.duration}</span>${App.icon('check',13)}</button>`).join('')}</div></div>
      </div></header>
      <section class="flight-workbench" data-map-tone="${mapTone}" data-flight-session="${session.id}" data-surface="base"><div class="flight-map-host"></div><div class="flight-satellite-host" hidden></div>
      <div class="flight-toolbar" role="group" aria-label="지도 조작"><button data-view="3d" aria-pressed="true">3D</button><button data-view="top" aria-pressed="false">상단 보기</button><button data-view="satellite" aria-pressed="false" title="Google 위성지도">위성</button><i></i><button data-adjust="out" aria-label="축소">−</button><button data-adjust="in" aria-label="확대">＋</button><button data-adjust="fit" aria-label="화면 맞춤">${App.icon('expand',14)}</button></div>
      <aside class="flight-inspector"><header><h2>비행 기록</h2></header><div class="glass-tabs" role="tablist" aria-label="비행 기록 보기"><button role="tab" data-record-view="details" aria-selected="true">선택 기록</button><button role="tab" data-record-view="events" aria-selected="false">이벤트</button></div><div class="flight-detail"></div></aside>
      <div class="flight-playback"><button data-play aria-label="재생">${App.icon('play',14)}</button><output>${clock(second)}</output><div class="flight-scrub"><input type="range" aria-label="재생 시각" min="0" max="${duration}" value="${second}"><div class="flight-scrub-times"><span>${clock(0)}</span><span>${clock(duration)}</span></div></div><span class="flight-live-alt" aria-label="현재 고도"></span><div class="flight-speed"><button type="button" class="flight-speed-trigger" popovertarget="flight-speed-menu" aria-label="재생 배속">8×</button><div id="flight-speed-menu" class="flight-speed-menu" popover="auto" role="group" aria-label="재생 배속 선택">${[1,8,32].map(value=>`<button type="button" data-speed="${value}" aria-pressed="${value===8}">${value}×</button>`).join('')}</div><input type="hidden" class="flight-speed-value" value="8"></div></div></section>`;
    const spatial=initSpatialMap(root.querySelector('.flight-map-host'),sec=>{stop();selected=null;sync(sec);selectTab('details');},session);
    const slider=root.querySelector('input[type=range]'),play=root.querySelector('[data-play]');if(session.actual)slider.step='any';
    slider.style.setProperty('--gap-start',session.actual||session.preview?'100%':gapStart/duration*100+'%');
    slider.style.setProperty('--gap-end',session.actual||session.preview?'100%':gapEnd/duration*100+'%');
    const eventSeconds=e=>e.sec??timeSeconds(e.time)-startTime;
    const picker=root.querySelector('[data-session-picker]'),pickerList=root.querySelector('.flight-session-list'),sessionControls=new AbortController();
    function closePicker(focus=false){pickerList.hidden=true;picker.setAttribute('aria-expanded','false');if(focus)picker.focus();}
    picker.onclick=()=>{const opening=pickerList.hidden;pickerList.hidden=!opening;picker.setAttribute('aria-expanded',String(opening));if(opening)pickerList.querySelector('[aria-pressed=true]')?.focus({preventScroll:true});};
    root.querySelectorAll('[data-session-id]').forEach(button=>button.onclick=()=>openSession(button.dataset.sessionId));
    root.querySelectorAll('[data-session-step]').forEach(button=>button.onclick=()=>{const next=sessions[sessionIndex+Number(button.dataset.sessionStep)];if(next)openSession(next.id,button.dataset.sessionStep);});
    document.addEventListener('pointerdown',event=>{if(!event.target.closest('.flight-session-nav'))closePicker();},{signal:sessionControls.signal});
    document.addEventListener('keydown',event=>{if(event.key==='Escape'&&!pickerList.hidden){event.preventDefault();closePicker(true);}},{signal:sessionControls.signal});
    const sampleLines = new Map(samples.map((point,index)=>[point,index+4]));
    let detailKey=null;
    function stop(){cancelAnimationFrame(timer);timer=null;play.innerHTML=App.icon('play',14);play.setAttribute('aria-label','재생');}
    function detail(){
      const event=flightEvents.find(e=>e.id===selected),point=at(second),exact=session.actual?event?.recordId===point?.recordId:session.preview||event?.path===telemetryPath;
      const key=[selected,point?.recordId??sampleLines.get(point),tab,point?null:clock(second)].join('|');
      if(key===detailKey)return;detailKey=key;
      const line=point?sampleLines.get(point):null;
      const origin=session.actual&&point&&!event?window.enginePointOrigins?.[point.recordId]:null;
      const path=session.actual?(event?.path||origin?.path||''):event?.path||telemetryPath,locator=session.actual?(event?.locator||origin?.locator||(point?'분석 기록':'')):event?.locator||(line?'line '+line:'');
      root.querySelector('.flight-detail').innerHTML=tab==='events'?`<div class="flight-event-list">${flightEvents.map(e=>`<button data-event="${e.id}" title="${App.esc(e.time+' · '+e.title)}" aria-pressed="${selected===e.id}"><time>${e.time}</time><span>${App.esc(e.title)}</span></button>`).join('')}</div>`:
        `<div class="selected-heading"><h3>${App.esc(event?.title||(point?'위치 기록':'위치 기록 없음'))}</h3><span>${App.esc(event?.source||(session.actual?session.source:'기체'))}</span></div><dl class="compact-fields"><div><dt>기록 시각</dt><dd>${event?.time||(point?clock(point.sec):clock(second))}</dd></div><div><dt>${session.actual?App.esc(session.heightBasis):'고도'}</dt><dd>${point&&(!event||exact)?point.alt==null?'—':Number(point.alt.toFixed(2))+' m':'—'}</dd></div><div><dt>${session.actual?'경도':'동쪽 거리'}</dt><dd>${point&&(!event||exact)?session.actual?point.longitude.toFixed(7):localGrid(point).east+' m':'—'}</dd></div><div><dt>${session.actual?'위도':'북쪽 거리'}</dt><dd>${point&&(!event||exact)?session.actual?point.latitude.toFixed(7):localGrid(point).north+' m':'—'}</dd></div></dl>
        ${event&&!exact&&point?'<p class="subtle-note">이 이벤트에는 위치값이 없습니다. 지도 표시는 가까운 시각의 기체 표본입니다.</p>':''}
        ${!point?'<p class="subtle-note">선택 시각에 연결 가능한 위치 기록 없음</p>':''}
        ${session.preview?'<div class="flight-origin flight-preview-origin"><div><span>UI 예시 비행</span></div><small>경로·시각·고도는 미리보기용 데이터입니다.</small></div>':`<div class="flight-origin"><div><span>원본 근거</span><span>${App.esc(locator)}</span></div><b>${App.esc(path.split('/').at(-1)||'원본 파일 미연결')}</b><small>${App.esc(path.split('/').slice(0,-1).join(' / '))}</small><button data-original title="${session.actual&&!path?'원본 증거 파일 경로가 연결되지 않았습니다.':'등록된 원본 파일의 해당 위치를 엽니다.'}" ${!locator||(session.actual&&!path)?'disabled':''}>원본 행 보기</button>${event?'<button data-timeline>타임라인에서 확인</button>':''}</div>`}
        <div class="flight-key-events"><span>주요 시점</span>${importantEvents.map(e=>`<button data-event="${e.id}" title="${App.esc(e.time+' · '+e.title)}" aria-pressed="${selected===e.id}"><time>${e.time}</time><span>${App.esc(e.id==='e10'?'공백 전 마지막 표본':e.title)}</span></button>`).join('')}</div>`;
      root.querySelectorAll('[data-event]').forEach(b=>b.onclick=()=>{stop();selected=b.dataset.event;sync(eventSeconds(flightEvents.find(e=>e.id===selected)));selectTab('details');});
      const original=root.querySelector('[data-original]');if(original)original.onclick=()=>Evidence.openPath(path,locator);
      const timeline=root.querySelector('[data-timeline]');if(timeline)timeline.onclick=()=>Analysis.showEvent(event.id);
    }
    function selectTab(value){tab=value;root.querySelectorAll('[data-record-view]').forEach(b=>b.setAttribute('aria-selected',String(b.dataset.recordView===tab)));detail();}
    function sync(value){second=Math.max(0,Math.min(duration,Number(value)));slider.value=second;root.querySelector('.flight-playback output').textContent=clock(second);const point=at(second);const altitude=root.querySelector('.flight-live-alt');altitude.textContent=point?.alt==null?'고도 미상':'고도 '+Number(point.alt.toFixed(2))+' m';altitude.title=point?.alt==null?'선택 시각에 고도 값이 없습니다.':session.heightBasis||'이륙 지점 기준';slider.style.setProperty('--progress',second/duration*100+'%');spatial.cursor(point);window.Satellite.cursor(point&&session.coordinate(point));detail();}
    root.querySelectorAll('[data-record-view]').forEach(b=>b.onclick=()=>selectTab(b.dataset.recordView));
    const workbench=root.querySelector('.flight-workbench'),satelliteHost=root.querySelector('.flight-satellite-host');let satelliteMounted=false;
    root.querySelectorAll('[data-view]').forEach(b=>b.onclick=()=>{stop();mapMode=b.dataset.view;root.querySelectorAll('[data-view]').forEach(x=>x.setAttribute('aria-pressed',String(x===b)));
      const satellite=mapMode==='satellite';workbench.dataset.surface=satellite?'satellite':'base';satelliteHost.hidden=!satellite;
      if(!satellite){spatial.view(mapMode);return;}
      if(satelliteMounted)return;satelliteMounted=true;
      // The Google view receives only the WGS84 coordinates already drawn on the base map.
      window.Satellite.mount(satelliteHost,()=>{},{segments:session.segments.map(group=>group.map(session.coordinate)),startLabel:session.actual?'첫 관측':'이륙',endLabel:session.actual?'마지막 관측':'착륙',
        padding:()=>({top:70,bottom:95,left:60,right:(root.querySelector('.flight-inspector')?.offsetWidth||0)+60})});
      window.Satellite.cursor(at(second)&&session.coordinate(at(second)));});
    root.querySelectorAll('[data-adjust]').forEach(b=>b.onclick=()=>mapMode==='satellite'?window.Satellite.control(b.dataset.adjust):spatial.adjust(b.dataset.adjust));
    slider.oninput=()=>{stop();selected=null;sync(slider.value);};
    play.onclick=()=>{if(timer){stop();return;}if(second>=duration)second=0;selected=null;play.innerHTML=App.icon('pause',14);play.setAttribute('aria-label','일시 정지');
      let previous=performance.now(),lastPaint=previous;
      const tick=now=>{const elapsed=(now-previous)/1000;previous=now;second=Math.min(duration,second+elapsed*Number(root.querySelector('.flight-speed-value').value));
        if(now-lastPaint>=50||second>=duration){sync(second);lastPaint=now;}
        if(second>=duration)stop();else timer=requestAnimationFrame(tick);};timer=requestAnimationFrame(tick);};
    sync(second);
    const speedTrigger=root.querySelector('.flight-speed-trigger'),speedMenu=root.querySelector('.flight-speed-menu');
    function paintSpeed(){const value=root.querySelector('.flight-speed-value').value;speedTrigger.textContent=value+'×';speedMenu.querySelectorAll('[data-speed]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.speed===value)));}
    speedTrigger.addEventListener('click',()=>{const rect=speedTrigger.getBoundingClientRect();speedMenu.style.left=Math.max(8,rect.right-82)+'px';speedMenu.style.top=Math.max(8,rect.top-132)+'px';paintSpeed();});
    speedMenu.querySelectorAll('[data-speed]').forEach(button=>button.onclick=()=>{root.querySelector('.flight-speed-value').value=button.dataset.speed;paintSpeed();speedMenu.hidePopover();speedTrigger.focus();});
    selectTab(tab);
    if(initial?.mapMode&&initial.mapMode!=='3d')root.querySelector(`[data-view="${initial.mapMode}"]`)?.click();
    if(initial?.speed)root.querySelector('.flight-speed-value').value=initial.speed;
    paintSpeed();
    dispose=()=>{sessionViews.set(session.id,{seconds:second,eventId:selected,tab,mapMode,speed:root.querySelector('.flight-speed-value').value});sessionControls.abort();stop();window.Satellite.cleanup();spatial.remove();};
  }

  function getSegments() {
    if (App.state.mode !== 'demo') return [];
    let line = telemetryHeader.length;
    return segments.map(segment => segment.map(sample => ({
      time: clock(sample.sec), seconds: sample.sec, ...localGrid(sample), relativeAltitude: sample.alt,
      path: telemetryPath, locator: 'line ' + (++line)
    })));
  }

  function showSample(seconds, eventId, byTime = false) {
    if (App.state.mode !== 'demo' || !samples.some(s => s.sec === seconds)) return false;
    const event = window.Analysis.events.find(row => row.id === eventId);
    if (!event) return false;
    requestedSample = {sessionId:evidenceSessionId,seconds, eventId, label: event.title + ' · ' + event.time + ' UTC · ' +
      (byTime ? '가장 가까운 위치 기록 ' + clock(seconds) + ' UTC (시각 연결)' : '원본에 기록된 위치 기록')};
    openSession(evidenceSessionId);
    return true;
  }

  window.FlightMap = {mount,render,cleanup,getSegments,showSample,registerPreviewSessions,registerEngineSessions,listSessions,openSession};
})();
