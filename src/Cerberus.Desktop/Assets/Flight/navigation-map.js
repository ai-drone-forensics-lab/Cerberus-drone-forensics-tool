(() => {
  'use strict';

  // The map and elevated path share MapLibre's Mercator camera matrix.
  function create(host, {segments, coordinate, clock, onSelect, evidence=false, theme='light'}) {
    const dark=theme==='dark', whiteGlass=theme==='white-glass';
    const palette=whiteGlass?{
      route:'#354f70',title:'#323d49',detail:'#86919c',leader:'#7c8fa04d',
      ground:'#7c8fa02b',height:'#7c8fa04d',cursor:'#354f70',cursorFill:'#354f7008',cursorRing:'#354f7022'
    }:dark?{
      route:'#7594ca',title:'#edf1f3',detail:'#bec8ce',leader:'#bdc9d16e',
      ground:'#a6b8c243',height:'#91a7ba50',cursor:'#b6cff5',cursorFill:'#81a8e60a',cursorRing:'#93b4e637'
    }:{
      route:'#252525',title:'#222222',detail:'#5d5d5d',leader:'#77777780',
      ground:'#77777738',height:'#77777750',cursor:'#202020',cursorFill:'#3333330b',cursorRing:'#33333335'
    };
    host.innerHTML = `<div class="fm-stage fm-full fm-navigation">
      <div class="fm-base-map" aria-label="실제 지도 위의 3D 비행 궤적"></div>
      <canvas class="fm-nav-overlay" aria-hidden="true"></canvas>
      <div class="fm-map-callouts" aria-hidden="true" ${dark||whiteGlass?'':'hidden'}>
        <span class="fm-endpoint-label" data-route-start hidden>이륙</span>
        <span class="fm-endpoint-label" data-route-end hidden>착륙</span>
        <span class="fm-endpoint-label" data-route-peak hidden>최고점</span>
        <span class="fm-endpoint-label" data-route-resume hidden>기록 재개</span>
        <span class="fm-current-label" hidden><time></time><span></span></span>
      </div>
      <div class="fm-inspect-readout" hidden></div>
      <div class="fm-camera-hint"><span>왼쪽 드래그: 지도 이동</span><span>Shift+왼쪽 드래그: 3D 회전</span><span>휠: 확대·축소</span></div>
      <div class="fm-map-status" role="status">지도를 불러오는 중입니다.</div>
      <button class="fm-compass" type="button" aria-label="북쪽으로 정렬"><span>N</span><i></i></button>
    </div>`;
    const stage = host.firstElementChild;
    const overlay = stage.querySelector('.fm-nav-overlay'), ctx = overlay.getContext('2d');
    const routeCache = document.createElement('canvas');
    let routeCacheKey = '';
    const status = stage.querySelector('.fm-map-status');
    const inspectReadout = stage.querySelector('.fm-inspect-readout');
    const compass = stage.querySelector('.fm-compass');
    const startLabel=stage.querySelector('[data-route-start]'),endLabel=stage.querySelector('[data-route-end]'),currentLabel=stage.querySelector('.fm-current-label');
    const peakLabel=stage.querySelector('[data-route-peak]'),resumeLabel=stage.querySelector('[data-route-resume]');
    const font = getComputedStyle(stage).fontFamily;
    let map, matrix, offline=false, loadingTimeout, disposed = false, current = null, hovered = null, mode = '3d', drag = null, hits = [];
    let width = 1, height = 1, loaded = false, labelsEnabled = true, groundEnabled = true;
    const clamp = (n, a, b) => Math.max(a, Math.min(b, n));
    const fail = () => {if(map&&!loaded&&!offline){offline=true;map.setStyle({version:8,sources:{},layers:[{id:'background',type:'background',paint:{'background-color':'#f1f3f4'}}]});}status.hidden=false;status.textContent=map?'배경 지도 연결 없음 · 관측 좌표 표시':'지도 렌더러를 불러오지 못했습니다.';status.style.cssText='top:auto;bottom:80px;font-size:10px';};
    if (!window.maplibregl) { fail(); return {cursor(){},view(){},adjust(){},labels(){},ground(){},remove(){}}; }
    const points = segments.map(segment => segment.map(sample => {
      const [lng, lat] = coordinate(sample);
      return {sample, lng, lat, alt:sample.alt??0,
        world:sample.alt==null?null:maplibregl.MercatorCoordinate.fromLngLat([lng, lat],sample.alt),
        ground:maplibregl.MercatorCoordinate.fromLngLat([lng, lat],0)};
    }));
    const all = points.flat(), first = all[0], last = all.at(-1);
    overlay.dataset.cursorIcon='drone';
    const bySample = new Map(all.map(point => [point.sample, point]));
    const neighbors = new Map();
    for (const segment of points) segment.forEach((point, index) => neighbors.set(point, {adjacent:segment[index+1]||segment[index-1],last:index===segment.length-1}));
    overlay.dataset.pointCount=all.length;overlay.dataset.segmentCount=segments.length;overlay.dataset.heightCount=all.filter(p=>p.sample.alt!=null).length;
    if(evidence)overlay.dataset.gapCount=all.filter(p=>['gap','missing','reset','time_reverse'].includes(p.sample.breakBefore)).length;
    const knownHeights=all.filter(p=>p.sample.alt!=null);
    const peak = knownHeights.length?knownHeights.reduce((a,b) => a.alt >= b.alt ? a : b):all[0];
    const resume=points[1]?.[0],milestones=[first,last,peak,resume].filter(Boolean),heightPoints=[peak,resume].filter(point=>point&&point.sample.alt!=null);
    if(whiteGlass){
      [[startLabel,first,evidence?'첫 관측':'이륙'],[endLabel,last,evidence?'마지막 관측':'착륙'],[peakLabel,peak.sample.alt==null?null:peak,'최고점'],[resumeLabel,resume,'기록 재개']].filter(([,point])=>point).forEach(([element,point,title])=>{
        element.innerHTML=`<b>${title}</b><small>${clock(point.sample.sec)} · ${point.sample.alt==null?'고도 미상':Number(point.alt.toFixed(2))+' m'}</small>`;
      });
    }
    const bounds = all.reduce((b,p) => b.extend([p.lng,p.lat]), new maplibregl.LngLatBounds());
    function fit(animate = true) {
      const vertical = Math.min(95, stage.clientHeight * .2);
      const inspector=host.closest('.flight-workbench')?.querySelector('.flight-inspector');
      const right=inspector?inspector.offsetWidth+75:85;
      map.fitBounds(bounds, {padding:{left:85,right,top:whiteGlass&&mode==='3d'?140:vertical,bottom:whiteGlass?110:vertical},
        pitch:mode==='3d'?(whiteGlass?46:55):0,bearing:mode==='3d'?(whiteGlass?-17:-28):0,maxZoom:evidence?21:whiteGlass?17.9:18.4,duration:animate?450:0});
    }
    function project(world) {
      if (!matrix || !world) return null;
      const {x,y,z} = world, m = matrix;
      const w = m[3]*x + m[7]*y + m[11]*z + m[15];
      if (w <= 0) return null;
      return [(m[0]*x+m[4]*y+m[8]*z+m[12])/w*width/2+width/2,
        height/2-(m[1]*x+m[5]*y+m[9]*z+m[13])/w*height/2];
    }
    function path(list, ground, color, thickness, dash = []) {
      ctx.beginPath(); let started = false;
      list.forEach(point => {const p=project(ground?point.ground:point.world); if(!p){started=false;return;} if(started)ctx.lineTo(...p);else ctx.moveTo(...p);started=true;});
      ctx.strokeStyle=color;ctx.lineWidth=thickness;ctx.setLineDash(dash);ctx.stroke();ctx.setLineDash([]);
    }
    function dot(p, radius = 3, highlight = false) {
      ctx.save();
      if((dark||whiteGlass)&&highlight){ctx.shadowColor=whiteGlass?'#83a5d150':'#81aaff66';ctx.shadowBlur=whiteGlass?4:7;}
      ctx.beginPath();ctx.arc(p[0],p[1],radius,0,Math.PI*2);ctx.fillStyle=dark&&highlight?'#a8c4ee':palette.route;ctx.fill();
      ctx.restore();
    }
    function label(point, title, dx, dy) {
      const p=project(mode==='top'?point.ground:point.world);if(!p)return;
      const detailText=`${clock(point.sample.sec)} · ${point.sample.alt==null?'고도 미상':Number(point.alt.toFixed(2))+' m'}`,align=dx<0?'right':'left';
      ctx.font=`600 12px ${font}`;const titleWidth=ctx.measureText(title).width;
      ctx.font=`400 11px ${font}`;const textWidth=Math.max(titleWidth,ctx.measureText(detailText).width);
      const x=clamp(p[0]+dx,align==='right'?textWidth+12:12,align==='right'?width-12:width-textWidth-12),y=clamp(p[1]+dy,60,height-65);
      ctx.beginPath();ctx.moveTo(...p);ctx.lineTo(x+(dx<0?6:-6),y+8);ctx.strokeStyle=palette.leader;ctx.lineWidth=.55;ctx.stroke();
      ctx.textAlign=align;ctx.textBaseline='bottom';ctx.fillStyle=palette.title;ctx.font=`600 12px ${font}`;ctx.fillText(title,x,y);
      ctx.font=`400 11px ${font}`;ctx.fillStyle=palette.detail;ctx.textBaseline='top';ctx.fillText(detailText,x,y+5);
    }
    function updateCallouts(){
      const inspector=host.closest('.flight-workbench')?.querySelector('.flight-inspector');
      const right=width-(inspector?inspector.offsetWidth+42:12);
      const occupied=[];
      const anchors=[...milestones,bySample.get(current),hovered].filter(Boolean)
        .map(point=>project(mode==='top'||point.sample.alt==null?point.ground:point.world)).filter(Boolean);
      const position=(element,point,dx,dy)=>{
        const p=point&&project(mode==='top'||point.sample.alt==null?point.ground:point.world);
        element.hidden=!p||p[0]<0||p[0]>right||p[1]<0||p[1]>height;
        if(element.hidden)return;
        const boxWidth=element.offsetWidth,boxHeight=element.offsetHeight;
        const minX=12,maxX=right-boxWidth,minY=58,maxY=height-boxHeight-90;
        if(maxX<minX||maxY<minY){element.hidden=true;return;}
        const candidates=[];
        const add=(x,y)=>candidates.push({x:clamp(x,minX,maxX),y:clamp(y,minY,maxY)});
        add(p[0]+dx,p[1]+dy);
        // Measure rendered labels; fixed offsets cannot separate nearby milestones.
        for(const distance of [14,40,80,130,190]){
          add(p[0]+distance,p[1]-boxHeight/2);
          add(p[0]-boxWidth-distance,p[1]-boxHeight/2);
          add(p[0]-boxWidth/2,p[1]-boxHeight-distance);
          add(p[0]-boxWidth/2,p[1]+distance);
        }
        for(let y=minY;y<=maxY;y+=boxHeight+8)
          for(let x=minX;x<=maxX;x+=boxWidth+8)add(x,y);
        const available=candidates.filter(a=>occupied.every(b=>
          a.x+boxWidth+8<=b.x||b.x+b.width+8<=a.x||a.y+boxHeight+8<=b.y||b.y+b.height+8<=a.y)&&
          anchors.every(([x,y])=>x<a.x-8||x>a.x+boxWidth+8||y<a.y-8||y>a.y+boxHeight+8));
        const distance=a=>Math.hypot(a.x+boxWidth/2-p[0],a.y+boxHeight/2-p[1]);
        available.sort((a,b)=>distance(a)-distance(b));
        const chosen=available[0];
        if(!chosen){element.hidden=true;return;}
        element.style.transform=`translate(${chosen.x}px,${chosen.y}px)`;
        occupied.push({...chosen,width:boxWidth,height:boxHeight});
        const x=clamp(p[0],chosen.x,chosen.x+boxWidth),y=clamp(p[1],chosen.y,chosen.y+boxHeight);
        ctx.beginPath();ctx.moveTo(...p);ctx.lineTo(x,y);ctx.strokeStyle=palette.leader;ctx.lineWidth=.8;ctx.stroke();
      };
      const selected=hovered||bySample.get(current);
      currentLabel.hidden=!selected||(!hovered&&milestones.includes(selected));
      currentLabel.dataset.hover=String(!!hovered);
      if(!currentLabel.hidden){
        currentLabel.querySelector('time').textContent=clock(selected.sample.sec);
        currentLabel.querySelector('span').textContent=selected.sample.alt==null?'고도 미상':`고도 ${Number(selected.alt.toFixed(2))} m`;
        // Give the inspected point priority over nearby milestone labels.
        if(hovered)position(currentLabel,selected,15,-41);
      }
      position(startLabel,first,whiteGlass?-106:-50,whiteGlass?-48:-29);
      position(endLabel,last,14,13);
      position(peakLabel,peak.sample.alt==null?null:peak,14,whiteGlass?-52:-32);
      position(resumeLabel,resume,14,14);
      if(!currentLabel.hidden&&!hovered)position(currentLabel,selected,15,-41);
    }
    const eligibleMapLabel=layer=>!(/poi|housenumber|shield/.test(layer.id))&&(whiteGlass?/highway-name-major|label_(town|city)|water_name/.test(layer.id):!dark||/^label_(city|town|village)(_|$)/.test(layer.id));
    function paint() {
      if (disposed || !matrix || !ctx) return;
      width=stage.clientWidth;height=stage.clientHeight;
      const dpr=Math.min(devicePixelRatio||1,2);
      if(overlay.width!==Math.round(width*dpr)||overlay.height!==Math.round(height*dpr)){
        overlay.width=Math.round(width*dpr);overlay.height=Math.round(height*dpr);
      }
      ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,width,height);
      ctx.lineCap='round';ctx.lineJoin='round';
      const cacheKey = [width,height,dpr,mode,groundEnabled,...matrix].join(',');
      if (routeCacheKey === cacheKey) ctx.drawImage(routeCache,0,0,width,height);
      else {
      if(mode==='3d'&&groundEnabled){
        if(!dark&&!whiteGlass)points.forEach(segment=>path(segment,true,palette.ground,.6,[2,5]));
        heightPoints.forEach(p=>{const a=project(p.ground),b=project(p.world);if(!a||!b)return;ctx.beginPath();ctx.moveTo(...a);ctx.lineTo(...b);ctx.strokeStyle=palette.height;ctx.lineWidth=.55;ctx.stroke();});
      }
      // A missing interval has no inferred connecting line.
      points.forEach(segment=>path(segment,mode==='top',palette.route,whiteGlass?1.9:dark?1.75:1.35,evidence?[]:whiteGlass?[.1,4.4]:[]));
      hits=all.map(point=>({point,p:project(mode==='top'||point.sample.alt==null?point.ground:point.world)})).filter(hit=>hit.p);
      if(evidence)hits.forEach(hit=>dot(hit.p,1,false));
      milestones.forEach(point=>{const p=project(mode==='top'?point.ground:point.world);if(p)dot(p,2.6,point===first);});
      if(!dark&&!whiteGlass){label(first,'이륙',-20,-35);label(last,'착륙',18,36);label(peak,'최고점',20,-36);if(resume)label(resume,'기록 재개',20,27);}
      routeCache.width=overlay.width;routeCache.height=overlay.height;routeCache.getContext('2d').drawImage(overlay,0,0);routeCacheKey=cacheKey;
      }
      if(drag?.moved){
        const rect=canvas.getBoundingClientRect();
        let distance=17;
        for(const hit of hits){const next=Math.hypot(hit.p[0]-(drag.lastX-rect.left),hit.p[1]-(drag.lastY-rect.top));if(next<distance){hovered=hit.point;distance=next;}}
      }
      inspectReadout.hidden=!hovered;
      if(hovered)inspectReadout.textContent=`확인 지점 · ${clock(hovered.sample.sec)} · ${hovered.sample.alt==null?'고도 미상':'고도 '+Number(hovered.alt.toFixed(2))+' m'}`;
      if(dark||whiteGlass)updateCallouts();
      if(hovered){
        const p=project(mode==='top'||hovered.sample.alt==null?hovered.ground:hovered.world);
        if(p){dot(p,3.5,true);ctx.beginPath();ctx.arc(...p,7,0,Math.PI*2);ctx.strokeStyle=palette.cursor;ctx.lineWidth=1;ctx.stroke();}
        if(!dark&&!whiteGlass)label(hovered,'마우스 위치',18,-35);
      }
      if(current){
        const point=bySample.get(current),p=point&&project(mode==='top'||point.sample.alt==null?point.ground:point.world);
        if(p){
          const ground=project(point.ground);
          if(mode==='3d'&&groundEnabled&&point.alt>0&&ground&&!heightPoints.includes(point)){ctx.beginPath();ctx.moveTo(...ground);ctx.lineTo(...p);ctx.strokeStyle=palette.height;ctx.lineWidth=.55;ctx.setLineDash(dark||whiteGlass?[]:[2,4]);ctx.stroke();ctx.setLineDash([]);}
          ctx.beginPath();ctx.arc(...p,8,0,Math.PI*2);ctx.fillStyle=palette.cursorFill;ctx.fill();
          ctx.beginPath();ctx.arc(...p,8,0,Math.PI*2);ctx.strokeStyle=palette.cursorRing;ctx.lineWidth=.5;ctx.stroke();
          const neighbor=neighbors.get(point),adjacent=neighbor?.adjacent,q=adjacent?project(mode==='top'?adjacent.ground:adjacent.world):null;
          const direction=q?Math.atan2((q[1]-p[1])*(neighbor.last?-1:1),(q[0]-p[0])*(neighbor.last?-1:1))+Math.PI/2:0;
          ctx.save();ctx.translate(...p);ctx.rotate(direction);ctx.strokeStyle=palette.cursor;ctx.fillStyle=palette.cursor;ctx.lineWidth=1.2;
          ctx.beginPath();ctx.moveTo(-5,-5);ctx.lineTo(5,5);ctx.moveTo(5,-5);ctx.lineTo(-5,5);ctx.stroke();
          for(const x of [-5,5])for(const y of [-5,5]){ctx.beginPath();ctx.arc(x,y,2.7,0,Math.PI*2);ctx.stroke();}
          ctx.fillRect(-2,-3,4,6);ctx.beginPath();ctx.arc(0,-4.5,1,0,Math.PI*2);ctx.fill();ctx.restore();
          if(!dark&&!whiteGlass&&!milestones.includes(point))label(point,'선택 시점',18,-35);
        }
      }
      compass.querySelector('i').style.transform=`rotate(${-map.getBearing()}deg)`;
    }
    try {
      map = new maplibregl.Map({container:stage.querySelector('.fm-base-map'),
        style:'neutral-map-style.json',center:bounds.getCenter(),
        zoom:17.1,pitch:55,bearing:-28,maxPitch:75,attributionControl:false,renderWorldCopies:false});
    } catch { fail(); return {cursor(){},view(){},adjust(){},labels(){},ground(){},remove(){}}; }
    map.addControl(new maplibregl.AttributionControl({compact:true}),whiteGlass?'bottom-right':'top-left');
    map.dragPan.disable();map.dragRotate.disable();map.doubleClickZoom.disable();
    const canvas=map.getCanvas();canvas.setAttribute('aria-label','비행 지도. 궤적 위에 마우스를 올리면 시각과 고도 표시, 왼쪽 또는 휠 버튼 드래그로 이동, Shift와 왼쪽 드래그로 3D 회전과 기울기 조절, 휠 스크롤로 확대·축소, 궤적 점을 누르면 기록을 선택합니다.');
    loadingTimeout=setTimeout(()=>{if(!loaded&&!disposed)fail();},6000);
    map.on('load',()=>{
      if(disposed)return;
      loaded=true;clearTimeout(loadingTimeout);status.hidden=!offline;
      if(whiteGlass){
        map.getStyle().layers.forEach(layer=>{
          const id=layer.id;
          if(layer.type==='background')map.setPaintProperty(id,'background-color','#f1f3f4');
          if(layer.type==='fill'){
            const color=/water/.test(id)?'#dce5ed':/park|wood/.test(id)?'#e8ece9':/building/.test(id)?'#e2e6e8':'#f1f3f4';
            map.setPaintProperty(id,'fill-color',color);
            map.setPaintProperty(id,'fill-opacity',/building/.test(id)?.55:1);
            if(layer.paint?.['fill-outline-color'])map.setPaintProperty(id,'fill-outline-color',color);
          }
          if(layer.type==='line'){
            if(/casing|railway|boundary|aeroway/.test(id)){map.setLayoutProperty(id,'visibility','none');return;}
            const major=/major|motorway/.test(id);
            map.setPaintProperty(id,'line-color',/water/.test(id)?'#dce5ed':major?'#ffffff':'#fafbfc');
            map.setPaintProperty(id,'line-opacity',major?.85:.6);
          }
        });
      }
      if(dark){
        map.getStyle().layers.forEach(layer=>{
          const id=layer.id;
          if(layer.type==='background')map.setPaintProperty(id,'background-color','#30373b');
          if(layer.type==='fill'){
            const color=/water/.test(id)?'#293337':/park|wood/.test(id)?'#2e3636':/building/.test(id)?'#353d41':'#30373b';
            map.setPaintProperty(id,'fill-color',color);
            if(/building/.test(id))map.setPaintProperty(id,'fill-opacity',.4);
            if(layer.paint?.['fill-outline-color'])map.setPaintProperty(id,'fill-outline-color',color);
          }
          if(layer.type==='line'){
            if(/casing|railway|boundary|aeroway/.test(id)){map.setLayoutProperty(id,'visibility','none');return;}
            const major=/major|motorway/.test(id);
            map.setPaintProperty(id,'line-color',major?'#59656e':'#47545c');
            map.setPaintProperty(id,'line-opacity',major?.4:.24);
            map.setPaintProperty(id,'line-width',major?1.2:.65);
          }
        });
      }
      // Keep map labels subordinate to the flight path.
      map.getStyle().layers.filter(layer=>layer.type==='symbol').forEach(layer=>{
        if(!eligibleMapLabel(layer))map.setLayoutProperty(layer.id,'visibility','none');
        else {map.setLayoutProperty(layer.id,'visibility',labelsEnabled?'visible':'none');map.setPaintProperty(layer.id,'text-opacity',whiteGlass?.66:dark?.4:.7);map.setPaintProperty(layer.id,'text-color',whiteGlass?'#a0a9b1':dark?'#86939c':'#888888');if(dark||whiteGlass)map.setPaintProperty(layer.id,'text-halo-width',0);}
      });
      map.addLayer({id:'cerberus-elevated-route',type:'custom',renderingMode:'3d',render(gl,args){matrix=args.defaultProjectionData.mainMatrix;paint();}});
      fit(false);
      const attribution=stage.querySelector('details.maplibregl-ctrl-attrib');
      if(attribution){
        attribution.open=false;
        attribution.classList.remove('maplibregl-compact-show');
        const toggle=attribution.querySelector('summary');
        toggle.setAttribute('aria-label','지도 저작권 정보');
        toggle.title='지도 저작권 정보';
      }
    });
    map.on('error',()=>{if(!loaded)fail();});
    map.on('move',()=>{if(!drag){hovered=null;canvas.style.cursor='';}paint();});
    compass.onclick=()=>map.easeTo({bearing:0,duration:350});
    // Suppress browser autoscroll while the wheel button pans the map.
    canvas.addEventListener('mousedown',event=>{if(event.button===1)event.preventDefault();});
    const finishDrag=event=>{
      drag=null;canvas.style.cursor='';
      if(canvas.hasPointerCapture(event.pointerId))canvas.releasePointerCapture(event.pointerId);
    };
    const nearestPoint=event=>{
      const rect=canvas.getBoundingClientRect(),x=event.clientX-rect.left,y=event.clientY-rect.top;
      let nearest=null,distance=17;
      for(const hit of hits){const next=Math.hypot(hit.p[0]-x,hit.p[1]-y);if(next<distance){nearest=hit.point;distance=next;}}
      return nearest;
    };
    canvas.addEventListener('pointerdown',event=>{
      if(event.button!==0&&event.button!==1)return;
      canvas.dataset.pointerFocus='true';
      hovered=nearestPoint(event)||bySample.get(current)||null;paint();
      drag={button:event.button,rotate:event.shiftKey&&event.button===0&&mode==='3d',x:event.clientX,y:event.clientY,lastX:event.clientX,lastY:event.clientY,bearing:map.getBearing(),pitch:map.getPitch(),moved:false};
      if(event.button===1)event.preventDefault();
      canvas.style.cursor='grabbing';
      canvas.setPointerCapture(event.pointerId);
    });
    canvas.addEventListener('pointermove',event=>{
      if(!drag){
        const next=nearestPoint(event);canvas.style.cursor=next?'pointer':'';
        if(next!==hovered){hovered=next;paint();}
        return;
      }
      const dx=event.clientX-drag.x,dy=event.clientY-drag.y;
      if(Math.hypot(dx,dy)>4)drag.moved=true;
      if(!drag.rotate&&drag.moved){
        event.preventDefault();
        map.panBy([drag.lastX-event.clientX,drag.lastY-event.clientY],{duration:0});
        drag.lastX=event.clientX;drag.lastY=event.clientY;
      }else if(drag.rotate&&drag.moved)map.jumpTo({bearing:drag.bearing+dx*.3,pitch:clamp(drag.pitch-dy*.22,12,75)});
    });
    canvas.addEventListener('pointerup',event=>{
      if(drag?.button===0&&!drag.moved){const nearest=nearestPoint(event);if(nearest)onSelect(nearest.sample.sec);}
      finishDrag(event);
    });
    canvas.addEventListener('pointerleave',()=>{if(!drag){hovered=null;canvas.style.cursor='';paint();}});
    canvas.addEventListener('pointercancel',finishDrag);
    canvas.addEventListener('lostpointercapture',()=>{drag=null;canvas.style.cursor='';});
    canvas.addEventListener('blur',()=>{delete canvas.dataset.pointerFocus;});
    canvas.addEventListener('keydown',event=>{
      canvas.dataset.pointerFocus='false';
      if(mode!=='3d'||!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home'].includes(event.key))return;
      event.preventDefault();event.stopImmediatePropagation();
      if(event.key==='Home')fit();else map.jumpTo({bearing:map.getBearing()+(event.key==='ArrowRight'?8:event.key==='ArrowLeft'?-8:0),pitch:clamp(map.getPitch()+(event.key==='ArrowUp'?5:event.key==='ArrowDown'?-5:0),12,75)});
    },true);
    const observer=new ResizeObserver(()=>{if(!disposed){map.resize();paint();}});observer.observe(stage);
    const fontReady=()=>{if(!disposed)paint();};document.fonts?.ready.then(fontReady);
    return {
      cursor(sample){current=sample;paint();},
      view(next){mode=next==='top'?'top':'3d';fit();},
      adjust(action){if(action==='fit')fit();else map.zoomTo(map.getZoom()+(action==='in'?.5:-.5),{duration:250});},
      labels(enabled){labelsEnabled=enabled;if(loaded)map.getStyle().layers.filter(layer=>layer.type==='symbol'&&eligibleMapLabel(layer)).forEach(layer=>map.setLayoutProperty(layer.id,'visibility',enabled?'visible':'none'));},
      ground(enabled){groundEnabled=enabled;paint();},
      remove(){disposed=true;clearTimeout(loadingTimeout);observer.disconnect();map.remove();}
    };
  }
  window.NavigationMap = {create};
})();
