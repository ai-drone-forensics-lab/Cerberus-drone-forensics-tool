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
    window.CaseFilePreviews[telemetryPath] = [
      '# Synthetic case CBR-2026-018',
      '# 2026-11-18 KST, local grid relative to takeoff',
      'time,flight,aircraft,state,fix,E_m,N_m,relative_alt_m',
      ...rows
    ].join('\n');
  }

  function at(second) {
    if (second > gapStart && second < gapEnd) return null;
    return samples.findLast(p => p.sec <= second);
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
    const swatch = document.createElement('canvas');
    swatch.width = swatch.height = 6;
    const brush = swatch.getContext('2d');
    brush.strokeStyle = '#9b763a58';
    brush.lineWidth = .8;
    brush.beginPath();
    brush.moveTo(0,6);brush.lineTo(6,0);
    brush.stroke();
    const hatch = ctx?.createPattern(swatch,'repeat');
    let zoom = 1;
    let cx = width / 2, cy = height / 2;
    let scale = 1, cw = 1, ch = 1;
    let cursor = null, dragging = null;
    let disposed = false;

    const pixel = (x, y) => [(x - cx) * scale + cw / 2, (y - cy) * scale + ch / 2];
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
      scale = Math.min(cw / 1450, ch / 720) * zoom;
      if (zoom === 1) { cx = 865; cy = 464; }
      const halfX = Math.min(width / 2, cw / scale / 2);
      const halfY = Math.min(height / 2, ch / scale / 2);
      cx = clamp(cx, halfX, width - halfX);
      cy = clamp(cy, halfY, height - halfY);
      ctx.fillStyle = '#f5f0e2';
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
      ctx.fillStyle = '#9b927058';
      for (let x = 395 % (stride/5); x <= width; x += stride/5) {
        for (let y = 600 % (stride/5); y <= height; y += stride/5) {
          const [sx,sy] = pixel(x,y);
          ctx.fillRect(sx-.55,sy-.55,1.1,1.1);
        }
      }
      ctx.strokeStyle = '#a1967b89';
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
      ctx.font = '10px "IBM Plex Mono", Consolas, monospace';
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
        ctx.strokeStyle = '#ba945628'; ctx.lineWidth = compact ? 19 : 23; ctx.stroke();
        ctx.strokeStyle = hatch; ctx.lineWidth = compact ? 19 : 23; ctx.stroke();
        ctx.strokeStyle = '#fcf5df'; ctx.lineWidth = 3.8;ctx.stroke();
        ctx.strokeStyle = '#8c592a'; ctx.lineWidth = compact ? 2 : 2.2; ctx.stroke();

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
      endpoint(samples[0], '이륙', -1);
      endpoint(samples.at(-1), '착륙', 1);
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
      ctx.font = '650 12px "Malgun Gothic", sans-serif';
      ctx.strokeText(label,tipX,tipY-5);ctx.fillText(label,tipX,tipY-5);
      ctx.fillStyle = '#695b42';ctx.font = '10px "IBM Plex Mono", Consolas, monospace';
      ctx.strokeText(clock(p.sec),tipX,tipY+12);ctx.fillText(clock(p.sec),tipX,tipY+12);
    }

    function drawGap() {
      if (cw < 460) return;
      const [endX,endY] = pixel(segments[0].at(-1).x,segments[0].at(-1).y);
      const [nextX,nextY] = pixel(segments[1][0].x,segments[1][0].y);
      const x = (endX+nextX)/2, y = (endY+nextY)/2-5;
      ctx.textAlign='center';ctx.font='11px "Malgun Gothic", sans-serif';
      ctx.strokeStyle='#f7f2e4';ctx.lineWidth=3.5;ctx.strokeText('102초 공백',x,y);
      ctx.fillStyle='#675c45';ctx.fillText('102초 공백',x,y);
    }
    function setZoom(next, anchorX = cw / 2, anchorY = ch / 2) {
      const prev = zoom;
      zoom = clamp(next, 1, 5);
      cx += (anchorX - cw / 2) / scale * (1 - prev / zoom);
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

    redraw();
    return {
      cursor(p) {cursor=p;redraw();},
      remove() {disposed=true;resize.disconnect();}
    };
  }

  function cleanup() { dispose(); dispose = () => {}; }
  function localEmpty(root) {
    root.innerHTML = '<section class="panel fm-empty"><h2>위치 표본 대기 중</h2><p>등록한 폴더의 위치 기록을 분석하면 비행 궤적이 여기에 표시됩니다.</p><button class="btn" type="button">증거 폴더 확인</button></section>';
    root.querySelector('button').onclick = () => App.go('files');
  }

  function mount(container, options = {}) {
    cleanup();
    if (App.state.mode !== 'demo') { localEmpty(container); return; }
    const instance = initMap(container, options.compact !== false, () => {});
    dispose = () => instance.remove();
  }

  const viewTabs = '<div class="fm-tabbar" role="group" aria-label="지도 보기"><button type="button" data-view="plan" aria-pressed="true">평면도</button><button type="button" data-view="satellite" aria-pressed="false">Google 위성영상</button></div>';

  function bindViewTabs(root, stopPlayback) {
    const frame = root.querySelector('.fm-flight');
    const satellite = root.querySelector('.fm-satellite');
    frame.dataset.view = 'plan';
    root.querySelectorAll('button[data-view]').forEach(button => {
      button.onclick = () => {
        const view = button.dataset.view;
        if (frame.dataset.view === view) return;
        stopPlayback();
        frame.dataset.view = view;
        root.querySelectorAll('button[data-view]').forEach(option =>
          option.setAttribute('aria-pressed', String(option.dataset.view === view)));
        if (view === 'satellite') {
          window.Satellite.mount(satellite);
        } else {
          window.Satellite.cleanup();
        }
      };
    });
    return () => {
      if (frame.dataset.view === 'satellite') window.Satellite.cleanup();
    };
  }

  function render(root) {
    cleanup();
    if (App.state.mode !== 'demo') {
      root.innerHTML = `<div class="fm-flight fm-local"><section class="panel fm-main">${viewTabs}<div class="fm-map-host"></div><div class="fm-satellite"></div></section></div>`;
      localEmpty(root.querySelector('.fm-map-host'));
      dispose = bindViewTabs(root,() => {});
      return;
    }
    root.innerHTML = `<div class="fm-flight">
      <section class="panel fm-main">
        <header class="fm-hdr"><div><h2>F-01 <span>·</span> HOVER X1 Pro</h2><p>2026.11.18 &nbsp; ${clock(0)} – ${clock(duration)} KST</p></div></header>
        ${viewTabs}<div class="fm-map-host"></div><div class="fm-satellite"></div>
        <div class="fm-playback">
          <div class="fm-play-row"><button class="btn primary" type="button" data-play>재생</button>
            <output class="fm-current-time"></output>
            <label class="fm-speed">배속 <select aria-label="재생 배속"><option value="1">1×</option><option value="8" selected>8×</option><option value="32">32×</option></select></label>
          </div>
          <input class="fm-seek" aria-label="비행 재생 시각" type="range" min="0" max="${duration}" value="0" step="1">
          <div class="fm-time-ends"><span>${clock(0)}</span><span>${clock(duration)} KST</span></div>
        </div>
      </section>
      <section class="panel fm-readout">
        <header><h2>위치 표본</h2><span data-status></span></header>
        <dl><div><dt>최근 표본 시각</dt><dd data-field="sample"></dd></div><div><dt>이륙점 기준 동·북 거리</dt><dd data-field="position"></dd></div><div><dt>이륙점 기준 높이</dt><dd data-field="height"></dd></div></dl>
        <h3>주요 시점</h3><div class="fm-stops"></div>
        <p class="fm-note">합성 기록 ${samples.length}개 · 최고 상대 높이 ${peak} m</p>
        <button type="button" class="btn fm-evidence">원본 파일 보기</button>
      </section>
    </div>`;
    const range = root.querySelector('.fm-seek');
    root.querySelector('.fm-evidence').onclick = () => window.Evidence.openPath(telemetryPath);
    const play = root.querySelector('[data-play]');
    const speed = root.querySelector('select');
    const stops = [[0,'이륙'],[gapStart,'공백 전 마지막 표본'],[gapEnd,'위치 수신 재개'],[duration,'착륙']];
    let second = 0, timer = null, lastTick = 0, remainder = 0;
    const freeze = () => {clearInterval(timer);timer=null;play.textContent='재생';};
    const map = initMap(root.querySelector('.fm-map-host'),false,s => {freeze();sync(s);});
    function sync(value) {
      second = value;
      range.value = second;
      range.setAttribute('aria-valuetext', clock(second)+' KST');
      root.querySelector('.fm-current-time').textContent = clock(second) + ' KST';
      const sample = at(second);
      map.cursor(sample);
      const status = root.querySelector('[data-status]');
      status.textContent = sample ? '관측됨' : '기록 공백 · 102초';
      status.classList.toggle('fm-warning',!sample);
      root.querySelector('[data-field="sample"]').textContent = sample ? clock(sample.sec) : '위치 기록 없음';
      const coord = sample && localGrid(sample);
      root.querySelector('[data-field="position"]').textContent = coord ? `E ${coord.east} / N ${coord.north} m` : '—';
      root.querySelector('[data-field="height"]').textContent = sample ? sample.alt + ' m' : '—';
    }
    root.querySelector('.fm-stops').innerHTML = stops.map(([s,title]) =>
      `<button type="button" data-sec="${s}"><time>${clock(s)}</time><span>${title}</span></button>`).join('');
    root.querySelectorAll('[data-sec]').forEach(button => button.onclick = () => {freeze();sync(Number(button.dataset.sec));});
    range.oninput = () => {freeze();sync(Number(range.value));};
    play.onclick = () => {
      if (timer) {freeze();return;}
      if (second === duration) sync(0);
      lastTick = performance.now();remainder=0;play.textContent='일시 정지';
      timer = setInterval(() => {
        const now = performance.now();
        remainder += (now-lastTick)/1000 * Number(speed.value);lastTick = now;
        const step = Math.floor(remainder);
        if (!step) return;
        remainder -= step;
        sync(Math.min(duration,second+step));
        if (second === duration) freeze();
      },95);
    };
    sync(0);
    const closeView = bindViewTabs(root,freeze);
    dispose = () => {freeze();map.remove();closeView();};
  }

  function getSegments() {
    if (App.state.mode !== 'demo') return [];
    return segments.map(segment => segment.map(sample => ({
      time: clock(sample.sec), seconds: sample.sec, ...localGrid(sample), relativeAltitude: sample.alt
    })));
  }

  window.FlightMap = {mount,render,cleanup,getSegments};
})();
