// Headless integration QA. Base tiles are replaced in memory; production assets stay unchanged.
const {spawn}=require('node:child_process');
const fs=require('node:fs'),path=require('node:path'),os=require('node:os'),http=require('node:http');
const assets=path.resolve(__dirname,'../../src/Cerberus.Desktop/Assets');
const out=path.resolve(__dirname,'../../.local/desktop-integration/visual-qa');fs.mkdirSync(out,{recursive:true});
const payload=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
const profile=fs.mkdtempSync(path.join(os.tmpdir(),'cerberus-visual-'));
const chrome=spawn(process.env.CERBERUS_CHROME||'C:/Program Files/Google/Chrome/Application/chrome.exe',['--headless=new','--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader','--no-first-run','--remote-debugging-pipe','--user-data-dir='+profile,'--disable-extensions'],{stdio:['ignore','ignore','ignore','pipe','pipe'],windowsHide:true});
const server=http.createServer((req,res)=>{
 const relative=decodeURIComponent(new URL(req.url,'http://localhost').pathname).replace(/^\//,'');const file=path.resolve(assets,relative);
 if(!file.startsWith(assets+path.sep)){res.writeHead(403).end();return;}
 if(file.endsWith('neutral-map-style.json')){res.setHeader('Content-Type','application/json');res.end(JSON.stringify({version:8,sources:{},layers:[{id:'background',type:'background',paint:{'background-color':'#edf1ee'}}]}));return;}
 fs.readFile(file,(err,data)=>{if(err){res.writeHead(404).end();return;}res.setHeader('Content-Type',({'.html':'text/html','.js':'application/javascript','.css':'text/css','.json':'application/json','.otf':'font/otf'})[path.extname(file)]||'application/octet-stream');res.end(data);});
});
let serial=0,buffer='',session;const pending=new Map(),errors=[];
chrome.on('error',error=>console.error(error));chrome.on('exit',code=>{if(code)console.error('Headless Chrome exited:',code);});
chrome.stdio[4].on('data',data=>{buffer+=data.toString('utf8');let end;while((end=buffer.indexOf('\0'))>=0){const p=JSON.parse(buffer.slice(0,end));buffer=buffer.slice(end+1);if(p.id){pending.get(p.id)?.(p);pending.delete(p.id);}if(p.method==='Runtime.exceptionThrown')errors.push(p.params.exceptionDetails);}});
function call(method,params={},sid=session){return new Promise((resolve,reject)=>{const id=++serial;const timer=setTimeout(()=>{pending.delete(id);reject(Error('Browser command timed out: '+method));},20000);pending.set(id,p=>{clearTimeout(timer);p.error?reject(Error(p.error.message)):resolve(p.result);});chrome.stdio[3].write(JSON.stringify({id,method,params,sessionId:sid})+'\0');});}
async function ev(expression){const r=await call('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});if(r.exceptionDetails)throw Error(r.exceptionDetails.exception?.description||r.exceptionDetails.text);return r.result.value;}
const ok=(v,msg)=>{if(!v)throw Error(msg);console.log('PASS '+msg);};
const wait=ms=>new Promise(r=>setTimeout(r,ms));
async function until(expression) {
 for(let i=0;i<100;i++){if(await ev(expression))return;await wait(75);}
 throw Error('Page did not reach expected state: '+expression);
}
async function shot(name){await ev('document.fonts.ready');await wait(70);const s=await call('Page.captureScreenshot',{captureBeyondViewport:false});fs.writeFileSync(path.join(out,name+'.png'),Buffer.from(s.data,'base64'));}
async function clickElement(selector){
 const point=await ev(`(()=>{const r=document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect();return {x:r.left+r.width/2,y:r.top+r.height/2};})()`);
 await call('Input.dispatchMouseEvent',{type:'mousePressed',...point,button:'left',clickCount:1});
 await call('Input.dispatchMouseEvent',{type:'mouseReleased',...point,button:'left',clickCount:1});
}

async function main(){
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));const origin='http://127.0.0.1:'+server.address().port;
 const {targetId}=await call('Target.createTarget',{url:'about:blank'},undefined);session=(await call('Target.attachToTarget',{targetId,flatten:true},undefined)).sessionId;
 await call('Runtime.enable');await call('Page.enable');await call('Emulation.setDeviceMetricsOverride',{width:1080,height:720,deviceScaleFactor:1,mobile:false});
 await call('Page.addScriptToEvaluateOnNewDocument',{source:'window.__posts=[];window.chrome=window.chrome||{};window.chrome.webview={postMessage:m=>window.__posts.push(m)};'});
 await call('Page.navigate',{url:origin+'/Maps/gallery.html'});await until('typeof window.setFlightCards==="function"');
 ok(await ev('getComputedStyle(document.querySelector(".record-gallery")).visibility==="hidden"'),'Real-case gallery cannot flash demo cards before host data');
 await ev('window.__maps=[];const OriginalMap=maplibregl.Map;maplibregl.Map=class extends OriginalMap{constructor(...args){super(...args);window.__maps.push(this);this.on("error",e=>(window.__mapErrors??=[]).push(e.error?.message))}}');
 await ev('window.setFlightCards('+JSON.stringify(payload.cards)+','+JSON.stringify(payload.selected)+')');
 await until('!!document.querySelector(".record-map canvas")');await until('!!document.querySelector(".flight-record-card[data-active=true] canvas.engine-card-route")');await wait(100);ok(await ev('(()=>{const c=document.querySelector(".flight-record-card[data-active=true] canvas.engine-card-route");return c&&c.dataset.pointCount>0&&c.getContext("2d").getImageData(0,0,c.width,c.height).data.some((v,i)=>i%4===3&&v>0)})()'),'Selected gallery card renders actual route pixels, including isolated samples');
 ok(await ev('document.querySelectorAll(".flight-record-card").length')===payload.cards.length,'Original carousel contains real engine sessions');
 ok(!await ev('document.body.innerText.includes("2026. 11. 18.")'),'No demo date in actual carousel');await shot('real-gallery');
 await call('Page.navigate',{url:origin+'/Flight/flight.html'});await until('typeof window.openEngineFlight==="function"');
 await ev('const OriginalMap=maplibregl.Map;maplibregl.Map=class extends OriginalMap{constructor(...args){super(...args);window.__flightMap=this;}}');
 await ev('window.openEngineFlight('+JSON.stringify(payload.cards)+','+JSON.stringify(payload.selected)+','+JSON.stringify(payload.events)+')');
 await until('!!document.querySelector(".fm-base-map canvas")');await wait(300);
 ok(await ev('FlightMap.listSessions().every(s=>s.actual&&!s.preview)'),'Flight picker uses evidence sessions exclusively');
 ok(await ev('document.querySelectorAll("[data-session-id]").length')===payload.cards.length,'Original flight selector keeps all real map sessions');
 await clickElement('[data-session-picker]');
 const pickerVisible=`(()=>{const list=document.querySelector('.flight-session-list'),r=list.getBoundingClientRect(),b=list.querySelector('[data-session-id]'),p=b.getBoundingClientRect();return !list.hidden&&r.top>=0&&r.bottom<=innerHeight&&r.left>=0&&r.right<=innerWidth&&b.contains(document.elementFromPoint(p.left+p.width/2,p.top+p.height/2));})()`;
 ok(await ev(pickerVisible),'Flight selector opens a visible, clickable list directly below the header');
 await shot('flight-session-picker');
 await clickElement('[data-session-picker]');
 ok(await ev('document.querySelector(".flight-session-list").hidden'),'Flight selector toggles closed on the second click');
 await clickElement('[data-session-picker]');
 await call('Input.dispatchKeyEvent',{type:'keyDown',key:'Escape',code:'Escape',windowsVirtualKeyCode:27});
 await call('Input.dispatchKeyEvent',{type:'keyUp',key:'Escape',code:'Escape',windowsVirtualKeyCode:27});
 ok(await ev('document.querySelector(".flight-session-list").hidden&&document.activeElement.matches("[data-session-picker]")'),'Escape closes the list and returns focus to its button');
 await clickElement('[data-session-picker]');
 await clickElement('.flight-heading h1');
 ok(await ev('document.querySelector(".flight-session-list").hidden'),'Clicking outside closes the flight list');
 await clickElement('[data-session-picker]');
 const chosenId=await ev('document.querySelector("[data-session-id]").dataset.sessionId');
 await clickElement('[data-session-id]');
 ok(await ev('window.__posts.some(m=>m.type==="session"&&m.id==='+JSON.stringify(chosenId)+')'),'Choosing a flight sends its actual session ID to the desktop host');
 await clickElement('[data-session-picker]');
 await ev('document.querySelector("[data-view=top]").click();document.querySelector("[data-adjust=fit]").click();');
 await ev('(()=>{const p=FlightMap.listSessions().find(s=>s.id==='+JSON.stringify(payload.selected)+').samples[0];const slider=document.querySelector("input[type=range]");slider.value=p.sec;slider.dispatchEvent(new Event("input"));})()');
 await wait(300);ok(!await ev('document.body.innerText.includes("NaN")||document.body.innerText.includes("UI 예시")||document.body.innerText.includes("flight_001.csv")'),'Flight details have no invented time, preview labels or sample source paths');
 await shot('real-flight');
 const boundsCheck=`(()=>{
   const labels=[...document.querySelectorAll('.fm-map-callouts>span:not([hidden])')].map(e=>e.getBoundingClientRect());
   const stage=document.querySelector('.fm-navigation').getBoundingClientRect(),inspector=document.querySelector('.flight-inspector').getBoundingClientRect();
   return labels.length>=4&&labels.every((a,i)=>a.left>=stage.left&&a.top>=stage.top&&a.right<=inspector.left&&a.bottom<=stage.bottom&&labels.slice(i+1).every(b=>a.right<=b.left||b.right<=a.left||a.bottom<=b.top||b.bottom<=a.top));
 })()`;
 const original=payload.cards.find(c=>c.id===payload.selected);
 const crowded={...original,id:'collision-case',durationSeconds:4,utc:true,baseTime:Date.parse('2026-10-19T04:00:00Z')/1000,startTime:'04:00:00',endTime:'04:00:04',date:'2026. 10. 19. · 기체 · UTC',samples:[
   [0,1].map((sec,i)=>({sec,recordId:i+1,latitude:37.4783655+i*.000001,longitude:126.8745499+i*.000001,alt:i?1:null})),
   [2,3,4].map((sec,i)=>({sec,recordId:i+3,latitude:37.4783655+i*.000001,longitude:126.8745499+i*.000001,alt:i===1?2:1}))
 ]};
 await ev('window.openEngineFlight('+JSON.stringify([crowded])+','+JSON.stringify(crowded.id)+',{})');
 await until('!!document.querySelector(".fm-base-map canvas")');
 await until(boundsCheck);
 ok(await ev(boundsCheck),'Nearby start, end, peak and resume callouts remain separate and outside the inspector');
 ok(await ev('!document.querySelector("[data-session-picker]").innerText.includes("UTC")&&document.querySelector(".flight-live-alt").textContent==="고도 미상"'),'Session header omits UTC and missing altitude is explicit');
 ok(await ev('document.querySelector(".selected-heading h3").textContent==="위치 기록"&&[...document.querySelectorAll(".compact-fields dt")].filter(e=>["경도","위도"].includes(e.textContent)).length===2'),'Position details use separate longitude and latitude rows');
 for(const [width,height] of [[900,650],[1440,900]]){
   await call('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});
   await ev('document.querySelector("[data-view=top]").click();document.querySelector("[data-adjust=fit]").click()');
   await until(boundsCheck);ok(await ev(boundsCheck),'Callouts remain separated at '+width+' × '+height);
 }
 await shot('crowded-flight-labels');
 const hoverCase={...crowded,id:'hover-case',durationSeconds:2,endTime:'04:00:02',samples:[[
   {sec:0,recordId:1,latitude:37.4781,longitude:126.8743,alt:null},
   {sec:1,recordId:2,latitude:37.4783,longitude:126.8745,alt:0},
   {sec:2,recordId:3,latitude:37.4785,longitude:126.8747,alt:12}
 ]]};
 await ev('window.openEngineFlight('+JSON.stringify([hoverCase])+','+JSON.stringify(hoverCase.id)+',{})');
 await until('!!document.querySelector(".fm-base-map canvas")');
 ok(await ev('[...document.querySelectorAll("[data-view]")].map(e=>e.dataset.view).join(",")==="3d,top,satellite"'),'Flight modes are 3D, top view and satellite');
 await until('window.__flightMap.loaded()');
 await ev('document.querySelector("[data-view=top]").click()');await until('!window.__flightMap.isMoving()');await wait(100);
 const screenPoint=async point=>await ev(`(()=>{const p=window.__flightMap.project([${point.longitude},${point.latitude}]),r=window.__flightMap.getCanvas().getBoundingClientRect();return {x:r.left+p.x,y:r.top+p.y};})()`);
 const move=async point=>{const p=await screenPoint(point);await call('Input.dispatchMouseEvent',{type:'mouseMoved',...p});return p;};
 const selectedBefore=await ev('document.querySelector("input[type=range]").value');
 await move(hoverCase.samples[0][2]);
 await until('document.querySelector(".fm-current-label[data-hover=true]:not([hidden])")?.textContent.includes("고도 12 m")');
 ok(await ev('document.querySelector("input[type=range]").value')===selectedBefore,'Hover shows recorded altitude without changing selected playback time');
 await shot('flight-hover-altitude');
 await move(hoverCase.samples[0][0]);
 await until('document.querySelector(".fm-current-label[data-hover=true]:not([hidden])")?.textContent.includes("고도 미상")');
 ok(true,'Hover does not replace missing altitude with zero');
 let p=await move(hoverCase.samples[0][2]);
 await call('Input.dispatchMouseEvent',{type:'mousePressed',...p,button:'left',clickCount:1});
 await call('Input.dispatchMouseEvent',{type:'mouseReleased',...p,button:'left',clickCount:1});
 ok(await ev('document.querySelector("input[type=range]").value==="2"&&document.querySelector(".flight-live-alt").textContent==="고도 12 m"'),'Click still selects the route record and altitude');
 const centerBefore=await ev('JSON.stringify(window.__flightMap.getCenter())');
 await call('Input.dispatchMouseEvent',{type:'mousePressed',...p,button:'left',clickCount:1});
 await call('Input.dispatchMouseEvent',{type:'mouseMoved',x:p.x-65,y:p.y+25,button:'left',buttons:1});
 await until('!document.querySelector(".fm-inspect-readout").hidden&&document.querySelector(".fm-inspect-readout").textContent.includes("고도 12 m")');
 ok(true,'Altitude remains visible while the map is being dragged');
 await call('Input.dispatchMouseEvent',{type:'mouseReleased',x:p.x-65,y:p.y+25,button:'left',clickCount:1});
 await wait(100);
 ok(await ev('JSON.stringify(window.__flightMap.getCenter())')!==centerBefore&&await ev('document.querySelector("input[type=range]").value')==='2','Dragging pans the map without selecting another record');
 await move(hoverCase.samples[0][2]);
 await until('document.querySelector(".fm-current-label[data-hover=true]:not([hidden])")?.textContent.includes("고도 12 m")');
 ok(true,'Hover uses the moved map coordinates after panning');
 await ev('document.querySelector(\'[data-view="3d"]\').click()');await until('!window.__flightMap.isMoving()');await wait(100);
 await move(hoverCase.samples[0][1]);
 await until('document.querySelector(".fm-current-label[data-hover=true]:not([hidden])")?.textContent.includes("고도 0 m")');
 ok(true,'3D hover retains measured zero altitude');
 await call('Input.dispatchMouseEvent',{type:'mouseMoved',x:10,y:10});
 ok(await ev('document.querySelector(".fm-current-label").dataset.hover==="false"'),'Hover clears when the pointer leaves the map');
 const other=payload.cards.find(c=>c.id!==payload.selected);if(other){await ev('window.openEngineFlight('+JSON.stringify(payload.cards)+','+JSON.stringify(other.id)+',{})');await wait(200);ok(!await ev('document.body.innerText.includes("undefined")'),'A session without events renders without fabricated records');}
 ok(errors.length===0,'No browser JavaScript runtime exceptions');console.log('Browser visual checks passed.');
}
main().catch(e=>{console.error(e);console.error(errors.map(e=>e.exception?.description||e.text));process.exitCode=1;}).finally(async()=>{await call('Browser.close',{},undefined).catch(()=>{});server.close();});
