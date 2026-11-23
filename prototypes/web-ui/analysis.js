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

  const questions = [
    {
      id: "flight", title: "비행 식별", icon: "drone", question: "기체와 단말 기록은 같은 비행에 속하는가?",
      summary: "기체의 F-01과 Android 세션 A-31은 같은 기체 식별자와 이륙 요청 R-17을 공유한다.",
      scope: "기체에서 확인한 비행 구간은 14:05:12부터 14:19:47까지다. Android의 세션 종료 시각은 착륙보다 3초 늦다.",
      events: ["e02", "e04", "e05", "e06", "e12", "e13"], status: "연결 근거 확인"
    },
    {
      id: "identity", title: "사용자와 장치 관계 분석", icon: "network", question: "어떤 계정·단말·기체가 연결되는가?",
      summary: "demo-07 계정의 로그인과 AND-01 단말에서 HX-DEMO-01 기체에 연결한 기록이 이어진다.",
      scope: "로그에는 단말을 실제로 조작한 사람의 식별 정보와 외부 조종기의 연결 근거가 없다. 실사용자와 조종기 귀속은 미확정이다.",
      events: ["e01", "e02", "e04"], status: "일부 확인"
    },
    {
      id: "app", title: "앱 사용과 설정 분석", icon: "settings", question: "언제 로그인했고 어떤 기능과 설정을 사용했는가?",
      summary: "로그인 후 추적 모드 설정이 저장됐다. 앱에서는 이륙과 촬영을 요청했고, 비행 후 로그아웃했다.",
      scope: "설정 파일은 저장된 값 follow를 보여 준다. 이전 값과 설정 변경 주체는 이 파일만으로 확인하기 어렵다.",
      events: ["e01", "e03", "e04", "e08", "e16"], status: "일부 확인"
    },
    {
      id: "activity", title: "활동과 사건 재구성", icon: "timeline", question: "비행 전후 활동과 주요 사건은 어떤 순서로 이어졌는가?",
      summary: "로그인·연결 뒤 이륙 요청과 기체 응답이 이어진다. 비행 중 촬영이 있었고 착륙 후 파일을 다운로드했다.",
      scope: "각 기록은 한국 표준시(KST)로 표시했다. 시간순 인접성만으로 사건 사이의 인과관계를 확정할 수 없다.",
      events: ["e01", "e04", "e05", "e06", "e09", "e12", "e14", "e16"], status: "순서 확인"
    },
    {
      id: "media", title: "촬영물과 파일 활동 분석", icon: "image", question: "어떤 촬영물이 있으며 전송·다운로드 이력은 어디까지 확인되는가?",
      summary: "F-01 비행 중 IMG_0001.JPG가 생성됐다. Android 다운로드 기록은 기체 사진과 동일한 이미지 식별자를 포함한다.",
      scope: "iOS 수신 기록에는 같은 파일명만 남아 있다. 해시가 없어 동일 콘텐츠 및 전송 경로는 미확정이다. 삭제 이력도 확보되지 않았다.",
      events: ["e08", "e09", "e14", "e15"], status: "일부 확인"
    },
    {
      id: "position", title: "위치와 궤적 재구성", icon: "map", question: "어느 구간에서 이동·이륙·착륙을 확인할 수 있는가?",
      summary: "이륙·착륙 시점의 유효 위치 표본이 있다. 비행 중간의 위치 기록 공백을 기준으로 궤적이 두 구간으로 나뉜다.",
      scope: "14:12:10과 14:13:52 사이에는 102초간 유효 위치 표본이 없다. 해당 구간의 이동 경로는 미확정이다.",
      events: ["e06", "e10", "e11", "e12"], status: "부분 궤적"
    },
    {
      id: "control", title: "제어 관여 분석", icon: "activity", question: "앱의 요청과 기체 내부 수행을 어떻게 구분할 수 있는가?",
      summary: "앱에서 보낸 이륙 요청 R-17은 기체의 수락 기록과 연결된다. 추적 수행 시점에는 기체 내부 제어기(onboard)가 기록됐다.",
      scope: "요청 기록은 앱에서 명령을 보냈다는 근거다. 개별 조종 입력과 실제 조작자는 이 기록으로 특정하기 어렵다.",
      events: ["e04", "e05", "e06", "e07"], status: "동작별 확인"
    },
    {
      id: "gaps", title: "기록의 공백과 불일치 검토", icon: "alert", question: "기록이 비는 구간과 출처별 시각 차이는 어디인가?",
      summary: "기체 위치 로그에는 102초의 공백이 있다. 기체 착륙과 Android 세션 종료의 기록 시각에는 3초 차이가 있다.",
      scope: "공백의 원인은 미확정이다. 착륙과 세션 종료는 서로 다른 사건으로, 두 값의 차이만으로 단말 시계 오차를 산정할 수 없다.",
      events: ["e10", "e11", "e12", "e13"], status: "원인 미확정"
    }
  ];

  const sources = ["기체", "Android", "iOS"];
  const resetFilter = () => ({ date: day, from: "", to: "", source: "전체" });
  let filter = resetFilter();
  let selectedEvent = "e06";
  let selectedQuestion = "flight";
  let diagram = "time";

  function escape(text) {
    return window.App.esc(String(text));
  }
  function sourceTag(source) {
    return `<span class="an-source an-src-${sources.indexOf(source)}">${escape(source)}</span>`;
  }
  function normalizedTime(value) {
    return value.length === 5 ? value + ":00" : value;
  }
  function matches(event) {
    return (!filter.date || event.date === filter.date)
      && (!filter.from || event.time >= normalizedTime(filter.from))
      && (!filter.to || event.time <= normalizedTime(filter.to))
      && (filter.source === "전체" || event.source === filter.source);
  }
  function pathLink(event) {
    return `<button class="an-path" data-file="${escape(event.path)}" data-locator="${escape(event.locator)}" title="파일 탐색기에서 원본 위치 열기">${escape(event.path)}</button>`;
  }
  function showQuestion(id) {
    if (!questions.some(q => q.id === id)) return;
    selectedQuestion = id;
    window.App.go("analysis");
  }
  function showEvent(id) {
    if (!byId.has(id)) return;
    selectedEvent = id;
    filter = resetFilter();
    diagram = "time";
    window.App.go("timeline");
  }
  function showRange(from, to, source = "전체") {
    const timeFormat = /^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$/;
    if (![from, to].every(value => typeof value === "string" && timeFormat.test(value))) return false;
    const start = normalizedTime(from), end = normalizedTime(to);
    if (end < start || !["전체", ...sources].includes(source)) return false;
    filter = { ...resetFilter(), from: start, to: end, source };
    diagram = "time";
    window.App.go("timeline");
    document.querySelector("[data-time-results]")?.focus();
    return true;
  }

  const milestones = ["e01", "e04", "e06", "e09", "e11", "e12", "e15"];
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
  function timePlot(rows, picks) {
    const first = seconds(filter.from || rows[0].time);
    const last = seconds(filter.to || rows[rows.length - 1].time);
    const step = [1, 5, 15, 60, 120, 300, 900, 1800, 3600, 10800].find(unit => (last - first) / unit <= 7) || 14400;
    const min = Math.floor(first / step) * step;
    const max = Math.max(min + step, Math.ceil(last / step) * step);
    const position = time => 42 + 916 * (time - min) / (max - min);
    const flags = picks.map((event, index) => ({event, top: index % 2 === 0, x: position(seconds(event.time))}));
    for (const top of [true, false]) {
      const side = flags.filter(flag => flag.top === top);
      let left = 79;
      for (const flag of side) {
        flag.label = Math.max(flag.x, left);
        left = flag.label + 170;
      }
      let right = 921;
      for (const flag of side.reverse()) {
        flag.label = Math.min(flag.label, right);
        right = flag.label - 170;
      }
    }
    let ticks = "", marks = "";
    for (let time = min; time <= max; time += step) {
      const x = position(time);
      marks += `<path class="an-tick" d="M${x} 110v9"/>`;
      ticks += `<span class="an-tick-label" style="left:${x / 10}%">${tickText(time, step < 60)}</span>`;
    }
    const leaders = flags.map(({x, label, top, event}) => {
      const y = top ? 48 : 173;
      return `<g class="an-leader${event.id === selectedEvent ? " chosen" : ""}"><path d="M${x} 110 V${top ? 78 : 147} L${label} ${top ? 65 : 159} V${y}"/><circle cx="${x}" cy="110" r="3.2"/></g>`;
    }).join("");
    const buttons = flags.map(({event, label, top}) => `<button data-record="${event.id}" aria-pressed="${event.id === selectedEvent}" class="an-flag ${top ? "an-upper" : "an-lower"}" style="left:${label / 10}%"><time>${event.time}</time><strong>${escape(event.title)}</strong></button>`).join("");
    return `<div class="an-sheet-scroll" tabindex="0" aria-label="시각에 비례한 사건 도식"><div class="an-plot">
      <svg aria-hidden="true" viewBox="0 0 1000 230" preserveAspectRatio="none"><path class="an-axis" d="M23 110 H976 l-5 -3 m5 3 -5 3"/>${marks}${leaders}</svg>${ticks}${buttons}</div></div>`;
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
  function overview(rows) {
    const available = new Set(rows.map(e => e.id));
    const picks = rows.length <= 7 ? rows : rows.filter(e => milestones.includes(e.id));
    const toggles = `<div class="an-toggle" aria-label="사건 도식 선택">
      <button data-diagram="time" aria-pressed="${diagram === "time"}">시간순</button>
      <button data-diagram="links" aria-pressed="${diagram === "links"}">근거 연결</button></div>`;
    const links = relationships.map(group => ({...group, ids: group.ids.filter(id => available.has(id))})).filter(group => group.ids.length >= 2);
    const chart = rows.length ? (diagram === "time" ? timePlot(rows, picks) : relationshipPlot(links)) : "";
    return `<section class="panel an-section"><header class="an-head"><h2>사건 전체 흐름</h2>${toggles}</header>
      ${rows.length ? chart : '<p class="an-no-data">선택한 범위에 표시할 사건이 없습니다.</p>'}</section>`;
  }

  function filterForm() {
    return `<form class="an-filter panel" data-time-form><label>조회 날짜 <input type="date" name="date" value="${filter.date}"></label>
      <label>시작 시각 <input type="time" step="1" name="from" value="${filter.from}"></label>
      <label>종료 시각 <input type="time" step="1" name="to" value="${filter.to}"></label>
      <label>출처 <select name="source">${["전체", ...sources].map(s => `<option${filter.source === s ? " selected" : ""}>${s}</option>`).join("")}</select></label>
      <div class="an-actions"><button class="btn primary" type="submit">범위 적용</button><button class="btn" type="button" data-reset>초기화</button></div>
      <p class="an-error" role="alert" hidden></p></form>`;
  }
  function eventDetail(event) {
    if (!event) return "";
    const related = questions.filter(q => q.events.includes(event.id));
    return `<aside class="panel an-detail" tabindex="-1" aria-label="선택한 기록 상세"><span class="an-kicker">선택한 기록</span>
      <div class="an-meta">${sourceTag(event.source)}<span class="an-mono">${event.id.toUpperCase()}</span></div>
      <h2>${escape(event.title)}</h2><dl class="an-dl">
        <dt>기록 시각</dt><dd>${event.date} ${event.time} KST</dd>
        <dt>비행 회차</dt><dd>${event.flight || "비행 전후 활동"}</dd>
        <dt>원본 경로</dt><dd>${pathLink(event)}</dd>
        <dt>원본 위치</dt><dd class="an-mono">${escape(event.locator)}</dd></dl>
      <h3>원본값 발췌</h3><pre>${escape(event.raw)}</pre>
      <h3>관련 분석</h3><div class="an-chips">${related.map(q => `<button data-an-question="${q.id}">${escape(q.title)}</button>`).join("")}</div></aside>`;
  }
  function recordRows(rows) {
    return rows.map(event => `<button class="an-record" data-record="${event.id}" aria-pressed="${event.id === selectedEvent}">
      <time>${event.time}</time><span>${escape(event.title)}</span>${sourceTag(event.source)}</button>`).join("");
  }
  function timeline(root) {
    const rows = events.filter(matches);
    if (rows.length && !rows.some(event => event.id === selectedEvent)) selectedEvent = rows[0].id;
    root.innerHTML = `<div class="an-work">${filterForm()}${overview(rows)}
      <div class="an-split"><section class="panel an-section"><header class="an-head"><h2 data-time-results tabindex="-1">시간대별 기록</h2><span class="an-count">${rows.length}건 · KST</span></header>
      <div class="an-columns"><span>기록 시각</span><span>사건</span><span>출처</span></div>
      <div class="an-register">${recordRows(rows) || '<p class="an-no-data">이 시간대와 출처에 해당하는 기록이 없습니다.</p>'}</div></section>
      ${eventDetail(rows.length && byId.get(selectedEvent))}</div></div>`;
    root.querySelector("[data-time-form]").onsubmit = function(event) {
      event.preventDefault();
      const data = new FormData(this);
      const start = data.get("from"), end = data.get("to");
      if (start && end && normalizedTime(end) < normalizedTime(start)) {
        const error = this.querySelector("[role=alert]");
        error.textContent = "종료 시각을 시작 시각과 같거나 늦게 지정하세요.";
        error.hidden = false;
        return;
      }
      filter = Object.fromEntries(data);
      render("timeline", root);
    };
  }
  function questionView(root) {
    const q = questions.find(item => item.id === selectedQuestion);
    const rows = q.events.map(id => byId.get(id));
    root.innerHTML = `<div class="an-work"><div class="an-question-split"><nav class="panel an-index" aria-label="분석 기능 목록">
      <header class="an-head"><h2>분석 항목</h2><span class="an-count">8개</span></header>
      ${questions.map(item => `<button class="an-topic" data-an-question="${item.id}" aria-pressed="${q.id === item.id}">${window.App.icon(item.icon, 17)}<span>${escape(item.title)}</span></button>`).join("")}</nav>
      <article class="panel an-answer"><div class="an-answer-top"><span class="an-kicker">${escape(q.title)}</span><span class="an-status">${escape(q.status)}</span></div>
      <h2>${escape(q.question)}</h2><p class="an-finding">${escape(q.summary)}</p>
      <div class="an-limits"><h3>확인 범위</h3><p>${escape(q.scope)}</p></div>
      <header class="an-evidence-head"><h3>판단 근거</h3><span class="an-count">${rows.length}건</span></header>
      <ol class="an-support">${rows.map(event => `<li><div class="an-support-info"><time>${event.time}</time>${sourceTag(event.source)}</div><button class="an-support-event" data-jump="${event.id}">${escape(event.title)}</button><div class="an-locator">${pathLink(event)} <span>${escape(event.locator)}</span></div></li>`).join("")}</ol></article></div></div>`;
  }
  function render(page, root) {
    if (window.App.state.mode !== "demo") {
      root.innerHTML = `<div class="panel an-empty"><h2>분석 결과 대기</h2><p>로컬 폴더의 기록을 표시하려면 엔진 분석 결과가 필요합니다. 등록한 파일과 폴더는 파일 탐색기에서 확인할 수 있습니다.</p><button class="btn" data-open-files>파일 탐색기 열기</button></div>`;
      root.querySelector("[data-open-files]").onclick = () => window.App.go("files");
      return;
    }
    if (page === "timeline") timeline(root);
    else questionView(root);
    root.querySelector(".an-work").onclick = event => {
      const button = event.target.closest("button");
      if (!button) return;
      const data = button.dataset;
      if (data.file) return window.Evidence.openPath(data.file, data.locator);
      if (data.jump) return showEvent(data.jump);
      if (data.anQuestion && page !== "analysis") return showQuestion(data.anQuestion);
      if (data.anQuestion) selectedQuestion = data.anQuestion;
      else if (data.record) selectedEvent = data.record;
      else if (data.diagram) diagram = data.diagram;
      else if ("reset" in data) filter = resetFilter();
      else return;
      render(page, root);
      if (window.matchMedia("(max-width:760px)").matches && (data.record || data.anQuestion)) {
        const detail = root.querySelector(data.record ? ".an-detail" : ".an-answer");
        detail.scrollIntoView({block: "start"});
        if (data.record) detail.focus({preventScroll: true});
        return;
      }
      const selector = data.anQuestion ? "[data-an-question]" : data.record ? "[data-record]" : data.diagram ? "[data-diagram]" : "[data-reset]";
      const focusTarget = [...root.querySelectorAll(selector)].find(element => element.className === button.className && Object.entries(data).every(([key, value]) => element.dataset[key] === value));
      if (focusTarget) focusTarget.focus({preventScroll: true});
    };
  }
  window.Analysis = { events, questions, render, showEvent, showQuestion, showRange };
})();
