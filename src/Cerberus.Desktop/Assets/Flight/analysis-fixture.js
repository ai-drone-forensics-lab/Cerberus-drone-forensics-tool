(() => {
  "use strict";

  const day = "2026-11-18";
  const file = {
    telemetry: "aircraft/logs/flight_001.csv",
    control: "aircraft/logs/controller.log",
    flight: "android/databases/flight.db",
    settings: "android/shared_prefs/settings.xml",
    account: "android/databases/account.db",
    media: "android/databases/media.db",
    transfer: "ios/Documents/transfer.json",
    photo: "aircraft/DCIM/IMG_0001.JPG"
  };

  function record(id, time, title, source, path, locator, raw, flight = null) {
    return { id, date: day, time, title, source, path, locator, raw, flight };
  }

  const events = [
    record("e01", "14:01:08", "계정 로그인 성공", "Android", file.account, "session · rowid 31", "account=demo-07  device=AND-01  result=success"),
    record("e02", "14:02:41", "기체와 단말 연결", "Android", file.flight, "connection · rowid 12", "account=demo-07  device=AND-01  aircraft=HX-DEMO-01  state=connected"),
    record("e03", "14:03:10", "추적 모드 설정 저장", "Android", file.settings, "flight_mode 항목", '<string name="flight_mode">follow</string>'),
    record("e04", "14:05:10", "이륙 요청", "Android", file.flight, "command · rowid 87", "request=R-17  session=A-31  aircraft=HX-DEMO-01  command=takeoff", "F-01"),
    record("e05", "14:05:11", "기체가 요청 수락", "기체", file.control, "line 24", "request=R-17  aircraft=HX-DEMO-01  ack=accepted", "F-01"),
    record("e06", "14:05:12", "이륙 확인", "기체", file.telemetry, "line 4", "flight=F-01  aircraft=HX-DEMO-01  state=airborne  fix=valid  E_m=0  N_m=0  relative_alt_m=0", "F-01"),
    record("e07", "14:08:35", "자동 추적 수행", "기체", file.control, "line 51", "flight=F-01  mode=follow  executor=onboard  state=tracking", "F-01"),
    record("e08", "14:10:24", "사진 촬영 요청", "Android", file.flight, "command · rowid 90", "request=R-21  session=A-31  command=capture  name=IMG_0001.JPG", "F-01"),
    record("e09", "14:10:25", "사진 파일 생성", "기체", file.photo, "EXIF · DateTimeOriginal", "DateTimeOriginal=2026:11:18 14:10:25  OffsetTimeOriginal=+09:00  ImageUniqueID=IMG-DEMO-01", "F-01"),
    record("e10", "14:12:10", "공백 전 마지막 위치 표본", "기체", file.telemetry, "line 60", "flight=F-01  state=airborne  fix=valid  E_m=163.8  N_m=68.4  relative_alt_m=85", "F-01"),
    record("e11", "14:13:52", "위치 기록 재개", "기체", file.telemetry, "line 61", "flight=F-01  state=airborne  fix=valid  E_m=195.8  N_m=48.4  relative_alt_m=79", "F-01"),
    record("e12", "14:19:47", "착륙 확인", "기체", file.telemetry, "line 109", "flight=F-01  aircraft=HX-DEMO-01  state=landed  fix=valid  E_m=14  N_m=-11  relative_alt_m=0", "F-01"),
    record("e13", "14:19:50", "단말 세션 종료", "Android", file.flight, "session · rowid 54", "session=A-31  aircraft=HX-DEMO-01  state=ended", "F-01"),
    record("e14", "14:21:17", "촬영물 다운로드 완료", "Android", file.media, "downloads · rowid 8", "image_id=IMG-DEMO-01  name=IMG_0001.JPG  status=complete"),
    record("e15", "14:23:58", "동일 파일명 수신 기록", "iOS", file.transfer, "$.receipts[0]", '{"name":"IMG_0001.JPG","direction":"receive","status":"complete","digest":null}'),
    record("e16", "14:24:06", "앱 세션 종료", "Android", file.account, "session · rowid 32", "account=demo-07  device=AND-01  result=sign_out")
  ];
  const byId = new Map(events.map(event => [event.id, event]));
  window.CaseFilePreviews = Object.fromEntries(Object.values(file).map(path => [
    path, events.filter(event => event.path === path)
      .map(event => `[${event.locator}]\n${day} ${event.time} +09:00\n${event.raw}`).join("\n\n")
  ]));

  const questions = window.AnalysisResults.questions;

  const sources = ["기체", "Android", "iOS"];
  const resetFilter = () => ({ startDate:"", endDate:"", from:"", to:"", source:"전체" });
  let filter = resetFilter();
  let selectedEvent = "e06";
  let rangeMode = "all";
  let anchorLabel = "";

  function escape(text) {
    return window.App.esc(String(text));
  }
  function sourceTag(source) {
    return `<span class="an-source an-src-${sources.indexOf(source)}">${escape(source)}</span>`;
  }
  function normalizedTime(value) {
    return value.length === 5 ? value + ":00" : value;
  }
  function instant(date,time) {
    return Date.parse(date + "T" + normalizedTime(time) + "+09:00") / 1000;
  }
  function kstParts(value) {
    const iso = new Date((value + 9*3600) * 1000).toISOString();
    return {date:iso.slice(0,10), time:iso.slice(11,19)};
  }
  function matches(event, interval) {
    const t = instant(event.date,event.time);
    return t >= interval[0] && t <= interval[1] && (filter.source === "전체" || event.source === filter.source);
  }
  function pathLink(event) {
    return `<button class="an-path" data-file="${escape(event.path)}" data-locator="${escape(event.locator)}" title="파일 탐색기에서 원본 위치 열기">${escape(event.path)}</button>`;
  }
  function showQuestion(id) {
    window.App.captureContext();
    if (!questions.some(q => q.id === id)) return;
    window.AnalysisResults.selectQuestion(id);
    window.App.go("analysis");
  }
  function showEvent(id) {
    window.App.captureContext();
    if (!byId.has(id)) return;
    selectedEvent = id;
    filter = resetFilter();
    rangeMode = "all";
    anchorLabel = "";
    window.App.go("timeline");
    openTimelineRecord(id);
  }
  function showRange(from, to, source = "전체") {
    const timeFormat = /^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$/;
    if (![from, to].every(value => typeof value === "string" && timeFormat.test(value))) return false;
    const start = normalizedTime(from), end = normalizedTime(to);
    if (end < start || !["전체", ...sources].includes(source)) return false;
    filter = { startDate:day, endDate:day, from:start, to:end, source };
    rangeMode = "custom";
    anchorLabel = "";
    window.App.go("timeline");
    document.querySelector("[data-time-results]")?.focus();
    return true;
  }

  const relationships = [
    { title: "기체·단말 연결", key: "기체 HX-DEMO-01", ids: ["e02", "e04", "e06"] },
    { title: "이륙 요청과 응답", key: "요청 R-17", ids: ["e04", "e05"] },
    { title: "촬영물 취급", key: "이미지 IMG-DEMO-01", ids: ["e09", "e14"] }
  ];
  function seconds(time) {
    const [h, m, s = 0] = time.split(":").map(Number);
    return h * 3600 + m * 60 + s;
  }
  function tickText(time, detailed) {
    const parts = [Math.floor(time / 3600), Math.floor(time / 60) % 60, time % 60];
    return parts.slice(0, detailed ? 3 : 2).map(value => String(value).padStart(2, "0")).join(":");
  }
  function relationshipPlot(groups) {
    if (!groups.length) return '<p class="an-no-data">이 범위에 공통 식별자로 연결되는 기록 쌍이 없습니다.</p>';
    return `<div class="an-sheet-scroll" tabindex="0" aria-label="공통 식별자를 공유하는 기록"><div class="an-wiring">${groups.map(group => `
      <div class="an-link-row"><div class="an-link-label"><strong>${escape(group.title)}</strong><small>${escape(group.key)}</small></div>
      <div class="an-nodes">${group.ids.map((id, index) => {
        const event = byId.get(id);
        const wire = index ? `<svg class="an-wire" aria-hidden="true" viewBox="0 0 48 40" preserveAspectRatio="none"><path d="${index % 2 ? "M0 12H23V28H48" : "M0 28H23V12H48"}"/></svg>` : "";
        return wire + `<button class="an-node ${index % 2 ? "low" : "high"}" data-record="${id}" aria-pressed="${id === selectedEvent}"><span class="an-node-meta"><b>${id.toUpperCase()}</b><time>${event.time}</time></span><strong>${escape(event.title)}</strong><small>${escape(event.source)} · ${escape(event.locator)}</small></button>`;
      }).join("")}</div></div>`).join("")}</div></div>`;
  }
  const readings = {
    e01: "demo-07 계정의 로그인 성공이 AND-01 단말에 기록됐습니다.",
    e02: "AND-01 단말의 연결 기록에 기체 식별자 HX-DEMO-01이 남아 있습니다.",
    e03: "앱 설정 파일에 추적 모드 값 follow가 저장돼 있습니다. 이전 값은 알 수 없습니다.",
    e04: "Android가 R-17 이륙 명령을 요청했습니다. 수락과 실제 이륙은 뒤이은 기체 기록에서 확인합니다.",
    e05: "기체가 R-17 요청을 수락했습니다. 이 응답만으로 이륙 시점은 확정되지 않습니다.",
    e06: "기체 상태가 airborne로 기록됐습니다. 이 표본의 동·북 상대좌표와 상대고도는 모두 0 m입니다.",
    e07: "기체 제어 로그는 추적 수행 주체를 onboard로 기록했습니다. 이 행에는 위치값이 없습니다.",
    e08: "Android가 R-21 촬영 요청을 기록했습니다. 사진 생성은 1초 뒤 기체 사진의 메타데이터에서 확인합니다.",
    e09: "기체 사진의 촬영 시각과 고유 ID가 남아 있습니다. 요청 시각과 촬영 시각은 별개의 근거입니다.",
    e10: "이 행 이후 102초 동안 기체 위치 표본이 없습니다. 누락 구간의 이동 경로는 알 수 없습니다.",
    e11: "102초 뒤 기체의 위치 기록이 다시 나타납니다. 이 행부터 두 번째 관측 구간이 시작됩니다.",
    e12: "기체가 landed 상태와 상대고도 0 m를 기록했습니다.",
    e13: "Android 세션의 종료 시각은 기체가 착륙을 기록한 때보다 3초 늦습니다.",
    e14: "Android 다운로드 기록의 이미지 ID가 기체 사진 ID와 일치하고 완료 상태로 남아 있습니다.",
    e15: "iOS에 같은 파일명의 수신 완료 기록이 있습니다. 해시가 없어 같은 내용인지 확인할 수 없습니다.",
    e16: "Android에서 demo-07 계정의 로그아웃이 기록됐습니다."
  };
  function eventDetail(event, nearby, exact) {
    if (!event) return "";
    const related = questions.filter(q => q.events.includes(event.id));
    const positionNote = event.path === file.telemetry ? "원본 행에 상대 위치 기록" : "이 기록에는 위치 표본 없음";
    const trackPoint = exact || nearby?.point;
    const raw = event.path === file.telemetry ? telemetryLine(event) : event.raw;
    const detailLabel = "선택 기록";
    return `<aside class="panel an-detail" tabindex="-1" aria-label="${detailLabel}"><span class="an-kicker">${detailLabel}</span>
      <div class="an-meta">${sourceTag(event.source)}<span class="an-mono">${event.id.toUpperCase()}</span></div>
      <h2>${escape(event.title)}</h2><p class="an-record-reading">${readings[event.id] || "기체가 이 시각에 기록한 동·북 상대좌표와 상대고도입니다."}</p><dl class="an-dl">
        <dt>기록 시각</dt><dd>${event.date} ${event.time} KST</dd>


        <dt>원본 경로</dt><dd>${pathLink(event)}</dd>
        <dt>원본 위치</dt><dd class="an-mono">${escape(event.locator)}</dd>
        ${nearby ? `<dt>시각 연결 표본</dt><dd>${nearby.point.time} KST · 사건보다 ${Math.abs(nearby.delta)}초 ${nearby.delta < 0 ? "앞선" : "뒤의"} 기체 표본<br><button class="an-path" data-file="${escape(nearby.point.path)}" data-locator="${escape(nearby.point.locator)}">표본 원본 · ${escape(nearby.point.locator)}</button></dd>` : ""}</dl>
      ${trackPoint ? `<button class="an-see-track" data-flight-point="${trackPoint.seconds}" data-by-time="${Boolean(nearby)}">${nearby ? "시각 연결 표본" : "관측 위치"} · 궤적에서 보기 ↗</button>` : ""}
      <details class="record-extra"><summary>원본값 발췌</summary><pre>${escape(raw)}</pre></details>
      ${related.length ? `<details class="record-extra"><summary>관련 분석</summary><div class="an-chips">${related.map(q => `<button data-an-question="${q.id}">${escape(q.title)}</button>`).join("")}</div></details>` : ""}</aside>`;
  }
  function recordRows(rows,showDate) {
    return rows.map(event => `<button class="an-record" data-record="${event.id}" aria-pressed="${event.id === selectedEvent}">
      <time>${showDate ? `<small>${event.date}</small>` : ""}${event.time}</time><span>${escape(event.title)}</span>${sourceTag(event.source)}</button>`).join("");
  }
  function nearbySample(event,flight) {
    if (!event || event.flight !== "F-01" || event.path === file.telemetry) return null;
    const observed = flight.groups.find(group => group[0].time <= event.time && event.time <= group.at(-1).time);
    if (!observed) return null;
    const instant = seconds(event.time);
    const distance = p => Math.abs(seconds(p.time) - instant);
    const point = observed.reduce((a,b) => distance(a) <= distance(b) ? a : b);
    return {point, delta:seconds(point.time) - instant};
  }

  function telemetryLine(point) {
    const line = Number(point.locator.split(" ")[1]);
    return window.CaseFilePreviews[point.path].split("\n")[line - 1];
  }
  const scopes = {all:"전체", pre:"비행 전", air:"비행 중", post:"비행 후", gap:"위치 공백"};

  function flightBounds() {
    const groups = window.FlightMap.getSegments();
    return {groups, start:seconds(groups[0][0].time), end:seconds(groups[1].at(-1).time),
      gapStart:seconds(groups[0].at(-1).time), gapEnd:seconds(groups[1][0].time)};
  }
  function timesForScope(id, flight) {
    const first = seconds(events[0].time), last = seconds(events.at(-1).time);
    if (id === "pre") return [first, flight.start - 1];
    if (id === "air") return [flight.start, flight.end];
    if (id === "post") return [flight.end + 1, last];
    if (id === "gap") return [flight.gapStart + 1, flight.gapEnd - 1];
    return [first,last];
  }
  function setScope(id, flight) {
    rangeMode = id;
    anchorLabel = "";
    filter = {...resetFilter(), source:filter.source};
    if (id !== "all") {
      const [first,last] = timesForScope(id,flight);
      filter.startDate = filter.endDate = day;
      filter.from = tickText(first,true);
      filter.to = tickText(last,true);
    }
  }
  function bounds(query) {
    if (!(query.startDate || query.endDate || query.from || query.to)) {
      const times = events.map(e=>instant(e.date,e.time));
      return [Math.min(...times),Math.max(...times)];
    }
    const start = query.startDate || query.endDate || day;
    const end = query.endDate || start;
    return [instant(start,query.from || "00:00:00"),instant(end,query.to || "23:59:59")];
  }
  const timelineGroups = [
    {title:"로그인·기체 연결", main:"e02", ids:["e01","e02","e03"]},
    {title:"이륙", main:"e06", ids:["e04","e05","e06"]},
    {title:"자동 추적", main:"e07", ids:["e07"]},
    {title:"촬영", main:"e09", ids:["e08","e09"]},
    {title:"위치 기록 공백", main:"e10", ids:["e10","e11"]},
    {title:"착륙", main:"e12", ids:["e12","e13"]},
    {title:"비행 후 파일 활동", main:"e14", ids:["e14","e15","e16"]}
  ];
  function timelinePicker(name,value,kind,label) {
    const id=`tl-picker-${name}`;
    return `<div class="tl-picker" data-picker="${kind}"><input type="hidden" name="${name}" value="${value}"><button type="button" class="tl-picker-trigger" popovertarget="${id}" aria-label="${label}" aria-haspopup="dialog"><span data-picker-value>${value}</span>${App.icon(kind==='date'?'calendar':'clock',15)}</button><div id="${id}" class="tl-glass-popover tl-${kind}-popover" popover="auto" role="dialog" aria-label="${label} 선택"></div></div>`;
  }
  function timelineFilter(interval) {
    const [first,last] = interval.map(kstParts);
    return `<div class="tl-filter-surface"><form class="tl-filter" data-time-form aria-label="타임라인 날짜와 시간 범위">
      <fieldset><legend>시작</legend>${timelinePicker('startDate',first.date,'date','시작 날짜')}${timelinePicker('from',first.time,'time','시작 시각')}</fieldset>
      <span class="tl-range-separator" aria-hidden="true">—</span>
      <fieldset><legend>종료</legend>${timelinePicker('endDate',last.date,'date','종료 날짜')}${timelinePicker('to',last.time,'time','종료 시각')}</fieldset>
      <div class="tl-source-field"><span>출처</span><div class="tl-picker" data-picker="source"><input type="hidden" name="source" value="${filter.source}"><button type="button" class="tl-picker-trigger" popovertarget="tl-picker-source" aria-label="출처" aria-haspopup="menu"><span data-picker-value>${filter.source}</span>${App.icon('chevron',13)}</button><div id="tl-picker-source" class="tl-glass-popover tl-source-popover" popover="auto" role="menu" aria-label="출처 선택">${['전체',...sources].map(s=>`<button type="button" role="menuitemradio" aria-checked="${s===filter.source}" data-source="${s}">${s}<span aria-hidden="true">${s===filter.source?'✓':''}</span></button>`).join('')}</div></div></div>
      <div class="tl-filter-actions"><button type="submit">범위 적용</button><button type="button" data-reset>전체 기록</button></div>
      <p class="tl-filter-error" role="alert" hidden></p>
    </form></div>`;
  }
  function bindTimelinePickers(root) {
    const pad=value=>String(value).padStart(2,'0');
    const dateText=date=>`${String(date.getFullYear()).padStart(4,'0')}-${pad(date.getMonth()+1)}-${pad(date.getDate())}`;
    root.querySelectorAll('[data-picker]').forEach(picker=>{
      const kind=picker.dataset.picker,input=picker.querySelector('input[type=hidden]'),trigger=picker.querySelector('.tl-picker-trigger'),popup=picker.querySelector('[popover]');
      let month=new Date(`${kind==='date'?input.value:day}T12:00:00`);
      function update(value){input.value=value;trigger.querySelector('[data-picker-value]').textContent=value;popup.hidePopover();trigger.focus({preventScroll:true});}
      function position(){
        const box=trigger.getBoundingClientRect();
        popup.style.left=`${Math.max(12,Math.min(box.left,innerWidth-popup.offsetWidth-12))}px`;
        popup.style.top=`${box.bottom+popup.offsetHeight+10<innerHeight?box.bottom+8:Math.max(12,box.top-popup.offsetHeight-8)}px`;
      }
      function calendar(focusDate){
        const year=month.getFullYear(),index=month.getMonth(),start=new Date(year,index,1,12);
        start.setDate(start.getDate()-start.getDay());
        const cells=Array.from({length:42},(_,i)=>{
          const date=new Date(start);date.setDate(start.getDate()+i);const value=dateText(date),current=value===input.value;
          return `<button type="button" data-date="${value}" class="${date.getMonth()!==index?'outside':''}" aria-label="${date.getFullYear()}년 ${date.getMonth()+1}월 ${date.getDate()}일" aria-pressed="${current}" tabindex="${value===(focusDate||input.value)?0:-1}">${date.getDate()}</button>`;
        }).join('');
        popup.innerHTML=`<header class="tl-calendar-head"><button type="button" data-month="-1" aria-label="이전 달">${App.icon('chevron',15)}</button><strong aria-live="polite">${year}년 ${index+1}월</strong><button type="button" data-month="1" aria-label="다음 달">${App.icon('chevron',15)}</button></header><div class="tl-weekdays" aria-hidden="true">${['일','월','화','수','목','금','토'].map(d=>`<span>${d}</span>`).join('')}</div><div class="tl-calendar-days">${cells}</div><footer><button type="button" data-record-day>기록 날짜</button><button type="button" data-dismiss>닫기</button></footer>`;
        if(!popup.querySelector('.tl-calendar-days [tabindex="0"]'))popup.querySelector('.tl-calendar-days button:not(.outside)').tabIndex=0;
        if(focusDate)popup.querySelector(`[data-date="${focusDate}"]`)?.focus({preventScroll:true});
      }
      popup.addEventListener('beforetoggle',event=>{
        if(event.newState!=='open')return;
        if(kind==='date'){month=new Date(`${input.value}T12:00:00`);calendar();}
        if(kind==='time'){
          const values=input.value.split(':');
          popup.innerHTML=`<header class="tl-time-head"><strong>${trigger.getAttribute('aria-label')}</strong><span>24시간</span></header><div class="tl-time-fields">${['시','분','초'].map((unit,i)=>`<label>${unit}<input type="number" form="tl-picker-draft" inputmode="numeric" min="0" max="${i?59:23}" step="1" value="${Number(values[i]||0)}" aria-label="${trigger.getAttribute('aria-label')} ${unit}" data-time-part></label>`).join('')}</div><footer><button type="button" data-dismiss>취소</button><button type="button" data-time-apply>시간 선택</button></footer>`;
        }
        requestAnimationFrame(position);
      });
      popup.addEventListener('click',event=>{
        const button=event.target.closest('button');if(!button)return;
        if('dismiss' in button.dataset){popup.hidePopover();trigger.focus({preventScroll:true});}
        if(button.dataset.date)update(button.dataset.date);
        if(button.dataset.month){month.setDate(1);month.setMonth(month.getMonth()+Number(button.dataset.month));calendar();popup.querySelector(`[data-month="${button.dataset.month}"]`).focus();}
        if('recordDay' in button.dataset){month=new Date(`${day}T12:00:00`);calendar(day);}
        if('timeApply' in button.dataset){
          const parts=[...popup.querySelectorAll('[data-time-part]')];
          const invalid=parts.find(part=>part.value===''||!part.checkValidity());
          if(invalid){invalid.reportValidity();invalid.focus();return;}
          update(parts.map(part=>pad(Number(part.value))).join(':'));
        }
        if(button.dataset.source){
          popup.querySelectorAll('[data-source]').forEach(option=>{const checked=option===button;option.setAttribute('aria-checked',checked);option.querySelector('span').textContent=checked?'✓':'';});
          update(button.dataset.source);
        }
      });
      popup.addEventListener('keydown',event=>{
        if(kind==='time'&&event.key==='Enter'){event.preventDefault();popup.querySelector('[data-time-apply]').click();}
        if(kind!=='date'||!event.target.dataset.date)return;
        const date=new Date(`${event.target.dataset.date}T12:00:00`),steps={ArrowLeft:-1,ArrowRight:1,ArrowUp:-7,ArrowDown:7};
        if(event.key in steps)date.setDate(date.getDate()+steps[event.key]);
        else if(event.key==='Home')date.setDate(date.getDate()-date.getDay());
        else if(event.key==='End')date.setDate(date.getDate()+6-date.getDay());
        else if(['PageUp','PageDown'].includes(event.key)){const target=date.getMonth()+(event.key==='PageUp'?-1:1),dayOfMonth=date.getDate();date.setDate(1);date.setMonth(target);date.setDate(Math.min(dayOfMonth,new Date(date.getFullYear(),date.getMonth()+1,0).getDate()));}
        else return;
        event.preventDefault();month=new Date(date);calendar(dateText(date));
      });
    });
  }
  function timelineSequence(rows,interval) {
    if(!rows.length)return '<div class="tl-empty" role="status"><strong>이 범위에 기록이 없습니다.</strong><p>날짜·시각 또는 출처를 변경해 조회하세요.</p></div>';
    // Fit the display axis to matching records, independently of the query range.
    const lo=instant(rows[0].date,rows[0].time), hi=instant(rows[rows.length-1].date,rows[rows.length-1].time);
    const span=Math.max(1,hi-lo), width=1200, cardWidth=276, inset=28;
    const xFor=e=>inset+(instant(e.date,e.time)-lo)/span*(width-inset*2);
    const groups=timelineGroups.map(group=>{
      const records=rows.filter(e=>group.ids.includes(e.id));
      const main=records.find(e=>e.id===group.main)||records[0];
      return records.length?{...group,records,main,title:records.some(e=>e.id===group.main)?group.title:main.title}:null;
    }).filter(Boolean).sort((a,b)=>instant(a.main.date,a.main.time)-instant(b.main.date,b.main.time));
    // Offset labels to avoid overlap while keeping every marker at its actual time.
    groups.forEach((group,i)=>{group.upper=i%2===0;group.x=xFor(group.main);group.left=Math.max(0,Math.min(width-cardWidth,group.x-cardWidth/2));});
    for(const upper of [true,false]){
      const lane=groups.filter(group=>group.upper===upper);
      lane.forEach((group,i)=>{if(i)group.left=Math.max(group.left,lane[i-1].left+cardWidth+16);});
      for(let i=lane.length-1;i>=0;i--)lane[i].left=Math.min(lane[i].left,i===lane.length-1?width-cardWidth:lane[i+1].left-cardWidth-16);
    }
    const tickCount=Math.min(80,Math.max(12,Math.floor(span/30)));
    const ticks=Array.from({length:tickCount},(_,i)=>{const x=inset+i/(tickCount-1)*(width-inset*2);return `<line x1="${x}" y1="195" x2="${x}" y2="205"/>`;}).join("");
    const finePoints=rows.map(e=>`<circle cx="${xFor(e)}" cy="282" r="2"/>`).join("");
    const leaders=groups.map(group=>{const center=group.left+cardWidth/2, turn=group.upper?270:306, end=group.upper?254:322;return `<path class="${group.records.some(e=>e.id===selectedEvent)?'selected':''}" d="M${group.x} 282V${turn}H${center}V${end}"/>`;}).join("");
    const cards=groups.map(group=>`<article class="tl-milestone ${group.upper?'upper':'lower'}${group.records.some(e=>e.id===selectedEvent)?' is-selected':''}" style="left:${group.left/width*100}%;width:${cardWidth/width*100}%">
      <button class="tl-main-event" data-record="${group.main.id}" aria-pressed="${group.main.id===selectedEvent}"><strong>${escape(group.title)}</strong></button>
      <div class="tl-sub-events">${group.records.map(e=>`<button class="tl-sub-event" data-record="${e.id}" aria-pressed="${e.id===selectedEvent}" title="${escape(e.source+' · '+e.title)}"><time>${e.time}</time><span>${escape(e.title)}<small>${escape(e.source)}</small></span></button>`).join("")}</div>
    </article>`).join("");
    const markers=groups.map(group=>`<button class="tl-axis-point" style="left:${group.x/width*100}%" data-record="${group.main.id}" aria-label="${escape(group.main.time+' '+group.title)}" aria-pressed="${group.records.some(e=>e.id===selectedEvent)}"></button>`).join("");
    const first=kstParts(lo),last=kstParts(hi);
    const axisLabel=point=>first.date===last.date?point.time:`${point.date} ${point.time}`;
    return `<div class="tl-scroll" tabindex="0" aria-label="주요 이벤트 시간축"><div class="tl-sequence"><svg viewBox="0 0 1200 570" preserveAspectRatio="none" aria-hidden="true"><g class="tl-ruler-ticks">${ticks}</g><path class="tl-axis" d="M28 282H1172"/><g class="tl-leaders">${leaders}</g><g class="tl-fine-points">${finePoints}</g></svg>${cards}${markers}<time class="tl-bound start">${axisLabel(first)}</time><time class="tl-bound end">${axisLabel(last)}</time></div></div>`;
  }
  function openTimelineRecord(id) {
    const event=byId.get(id);
    if(!event)return;
    selectedEvent=id;
    const trigger=document.activeElement;
    document.querySelector('.tl-record-dialog')?.remove();
    const modal=document.createElement('dialog');
    modal.className='tl-record-dialog';
    modal.setAttribute('aria-labelledby','tl-record-title');
    function draw(){
      modal.innerHTML=`<header><h2 id="tl-record-title">${escape(event.title)}</h2><button type="button" data-close aria-label="닫기">×</button></header><div><article><div class="tl-modal-heading"><strong>${escape(event.source)} · ${escape(event.title)}</strong><time>${event.time}</time></div><p>${escape(event.path)}<br>${escape(event.locator)}</p><pre>${escape(event.raw)}</pre></article></div><footer><button type="button" data-original="${id}">원문 보기</button></footer>`;
      modal.querySelector('[data-close]').onclick=()=>modal.close();
      modal.querySelectorAll('[data-original]').forEach(button=>button.onclick=()=>{
        const record=byId.get(button.dataset.original);
        modal.close();
        window.Evidence.openPath(record.path,record.locator);
      });
    }
    modal.addEventListener('close',()=>{modal.remove();if(trigger?.isConnected)trigger.focus({preventScroll:true});},{once:true});
    document.body.append(modal);draw();modal.showModal();
  }
  function timeline(root) {
    const interval=bounds(filter);
    const rows=events.filter(event=>matches(event,interval)).sort((a,b)=>instant(a.date,a.time)-instant(b.date,b.time));
    const detail=rows.find(event=>event.id===selectedEvent)||rows[0];
    selectedEvent=detail?.id||'';
    root.innerHTML=`<div class="an-work an-timeline tl-work"><header class="tl-page-head"><h2>사건 타임라인</h2><span>기록 시각 기준 · KST</span></header>
      ${timelineFilter(interval)}<section class="tl-story" aria-label="시간순 사건"><header class="tl-story-head"><h3 class="tl-sr-only" data-time-results tabindex="-1">시간순 기록</h3><span>${rows.length}개 기록${rangeMode==='window'?' · '+escape(anchorLabel):''}</span></header>
      ${timelineSequence(rows,interval)}</section></div>`;
    bindTimelinePickers(root);
    root.querySelector('[data-time-form]').onsubmit=function(event){
      event.preventDefault();
      const next=Object.fromEntries(new FormData(this));
      const [start,end]=bounds(next);
      if(!Number.isFinite(start)||!Number.isFinite(end)||start>end){
        const error=this.querySelector('[role=alert]');error.hidden=false;error.textContent='종료 날짜·시각은 시작보다 같거나 늦어야 합니다.';return;
      }
      filter=next;rangeMode='custom';anchorLabel='';
      render('timeline',root);root.querySelector('[data-time-results]').focus({preventScroll:true});
    };
  }

  function rawFields(event){
    if(event.raw.startsWith('{')){try{return JSON.parse(event.raw);}catch{}}
    return Object.fromEntries([...event.raw.matchAll(/(\w+)=([\s\S]*?)(?=\s+\w+=|$)/g)].map(m=>[m[1],m[2].trim()]));
  }
  function render(page, root) {
    if (window.App.state.mode !== "demo") {
      root.innerHTML = `<div class="panel an-empty"><h2>${page === "analysis" ? "기록 연결도" : "사건 타임라인"} · 기록 대기</h2><p>로컬 폴더의 기록을 표시하려면 엔진 분석 결과가 필요합니다. 등록한 파일과 폴더는 파일 탐색기에서 확인할 수 있습니다.</p><button class="btn" data-open-files>파일 탐색기 열기</button></div>`;
      root.querySelector("[data-open-files]").onclick = () => window.App.go("files");
      return;
    }
    if (page === "analysis") { window.AnalysisResults.render(root); return; }
    timeline(root);
    root.querySelector(".an-work").onclick = event => {
      const button = event.target.closest("button");
      if (!button) return;
      const data = button.dataset;
      if (data.file) return window.Evidence.openPath(data.file,data.locator);
      if (data.jump) return showEvent(data.jump);
      if ("flightPoint" in data) return window.FlightMap.showSample(Number(data.flightPoint),selectedEvent,data.byTime==="true");
      if (data.anQuestion && page!=="analysis") return showQuestion(data.anQuestion);
      const openedRelations = Boolean(root.querySelector(".an-relations")?.open);
      const openDetail = false;
      const timelineScroll = root.querySelector(".tl-scroll")?.scrollLeft || 0;
      let focus;
      if (data.anQuestion) {
        return showQuestion(data.anQuestion);
      } else if (data.record) {
        return openTimelineRecord(data.record);
      } else if (data.scope) {
        setScope(data.scope,flightBounds());focus=`[data-scope="${data.scope}"]`;
      } else if (data.cluster) {
        const first=byId.get(data.cluster), last=byId.get(data.clusterEnd);
        filter={startDate:first.date,endDate:last.date,from:first.time,to:last.time,source:first.source};
        rangeMode="custom";selectedEvent=first.id;focus="[data-time-results]";
      } else if (data.window) {
        const anchor=byId.get(selectedEvent), span=Number(data.window), time=instant(anchor.date,anchor.time);
        const start=kstParts(time-span), end=kstParts(time+span);
        filter={...filter,startDate:start.date,endDate:end.date,from:start.time,to:end.time};
        rangeMode="window";
        anchorLabel=`${anchor.title} 전후 ${span===120?"2분":"30초"}`;
        focus="[data-time-results]";
      } else if ("reset" in data) {
        filter=resetFilter();rangeMode="all";anchorLabel="";focus='[data-time-results]';
      } else return;
      render(page,root);
      const timelineScroller=root.querySelector(".tl-scroll");
      if(timelineScroller)timelineScroller.scrollLeft=timelineScroll;
      const relations=root.querySelector(".an-relations");
      if(relations && openedRelations) relations.open=true;
      if(openDetail) {
        const panel=root.querySelector(openDetail?".an-detail":".an-answer");
        panel?.setAttribute("tabindex","-1");panel?.focus({preventScroll:true});panel?.scrollIntoView({block:"nearest"});
      } else root.querySelector(focus)?.focus({preventScroll:true});
    };
  }
  window.Analysis = { events, questions, render, showEvent, showQuestion, showRange,
    reviewCount:()=>window.AnalysisResults.reviewCount(),
    snapshot:()=>({filter:{...filter},selectedEvent,rangeMode,anchorLabel,investigation:window.AnalysisResults.snapshot()}),
    restore:value=>{if(value){filter={...value.filter};selectedEvent=value.selectedEvent;window.AnalysisResults.restore(value.investigation);rangeMode=value.rangeMode;anchorLabel=value.anchorLabel;}}
  };
})();
