(() => {
  'use strict';

  const evidenceSessionId = 'flight-evidence-01';
  const reviewKey = 'cerberus:demo:investigation-review:v2';
  // These findings describe the synthetic evidence fixture, not uploaded evidence.
  const questions = [
    {
      id: 'control', title: '이륙 명령', icon: 'activity', question: '단말의 이륙 요청을 기체가 수락했는가?',
      answer: '이륙 요청 R-17과 기체의 수락 기록이 연결됩니다.', kind: 'linked',
      summary: '요청과 응답의 요청 ID·기체 ID가 모두 일치합니다. 이어서 같은 기체의 이륙 상태가 기록돼 있습니다.',
      events: ['e04', 'e05', 'e06'], figure: 'command',
      claims: [
        ['linked', 'Android 요청과 기체 수락의 요청 ID R-17, 기체 ID HX-DEMO-01이 일치합니다.', ['e04', 'e05']],
        ['observed', '14:05:12에 기체 상태 airborne가 기록됐습니다. 이 상태 행 자체에는 요청 ID가 없습니다.', ['e06']]
      ],
      limit: '명령 수락과 이후 이륙 상태는 확인되지만, 개별 조종 입력이나 실제 조작자는 확인되지 않습니다.',
      missing: '입력 이력과 조작자 식별 근거가 현재 분석 자료에 없습니다.',
      next: '조종 입력 로그와 단말 사용 기록을 확보해 해당 요청 시점과 대조합니다.', action: ['event', 'e04', '요청 시점 확인']
    },
    {
      id: 'identity', title: '계정·단말 연결', icon: 'network', question: '이 기체에 연결된 계정과 단말은 무엇인가?',
      answer: 'demo-07 계정 · AND-01 단말 · HX-DEMO-01 기체의 연결 기록이 있습니다.', kind: 'observed',
      summary: '로그인 기록과 기체 연결 기록에 같은 계정·단말 식별자가 있습니다. 계정과 실제 조작자의 동일성은 별도 확인이 필요합니다.',
      events: ['e01', 'e02'], figure: 'identity',
      claims: [
        ['observed', '기체 연결 행에 계정 demo-07, 단말 AND-01, 기체 HX-DEMO-01이 함께 기록됐습니다.', ['e02']],
        ['linked', '앞선 로그인 행의 account·device 값도 동일합니다.', ['e01', 'e02']],
        ['unknown', '이 기록만으로 실제 조작자나 기체 소유자를 특정할 수 없습니다.', []]
      ],
      limit: '계정 로그인과 단말 연결은 사람의 신원 또는 실제 조종 행위와 동일한 의미가 아닙니다.',
      missing: '실사용자 확인 자료와 별도 조종기 연결 기록이 포함돼 있지 않습니다.',
      next: '단말 확보 정보, 계정 귀속 자료, 별도 조종기 로그를 함께 확인합니다.', action: ['event', 'e02', '연결 시점 확인']
    },
    {
      id: 'flight', title: '비행·세션 대응', icon: 'drone', question: '기체 비행 F-01에 연결되는 앱 세션은 무엇인가?',
      answer: '앱 세션 A-31을 기체 비행 F-01과 연결할 근거가 있습니다.', kind: 'linked',
      summary: 'A-31의 요청 R-17이 기체에서 수락됐고, 같은 기체가 F-01의 이륙·착륙 상태를 기록했습니다.',
      events: ['e04', 'e05', 'e06', 'e12', 'e13'], figure: 'flight',
      claims: [
        ['linked', 'A-31 → 요청 R-17 → 기체 HX-DEMO-01 → 비행 F-01 순서로 식별자를 대조했습니다.', ['e04', 'e05', 'e06']],
        ['observed', '기체 비행은 14:05:12–14:19:47, 앱 세션 종료는 14:19:50으로 기록됐습니다.', ['e06', 'e12', 'e13']]
      ],
      limit: 'A-31과 F-01은 서로 다른 시스템의 식별자입니다. 기체 ID 일치만으로 모든 세션 기록을 이 비행에 포함할 수는 없습니다.',
      missing: '동시 연결 단말이나 다른 세션을 배제할 전체 세션 목록은 현재 발췌 자료에 없습니다.',
      next: '전체 세션에서 같은 기체·시간대의 중복 요청을 조회해 연결 후보를 검토합니다.', action: ['question', 'control', '요청·수락 근거 확인']
    },
    {
      id: 'app', title: '자동 추적 수행', icon: 'settings', question: '자동 추적이 실제 수행된 시점은 언제인가?',
      answer: '14:08:35에 기체 내부의 자동 추적 수행이 기록됐습니다.', kind: 'observed',
      summary: '기체 로그의 mode=follow, executor=onboard, state=tracking이 수행 근거입니다. 설정에 follow가 저장된 사실과 구분해 표시합니다.',
      events: ['e03', 'e07'], figure: 'mode',
      claims: [
        ['observed', '기체 로그에서 14:08:35의 자동 추적 상태와 onboard 수행 주체가 확인됩니다.', ['e07']],
        ['observed', '앱 설정의 저장 값도 follow입니다. 이 값만으로 수행 여부를 판단하지 않습니다.', ['e03']],
        ['unknown', '자동 추적의 시작·종료 시각과 전체 비행 중 수동·자동 비율은 산정할 수 없습니다.', []]
      ],
      limit: '한 시점의 상태 기록을 전체 비행의 제어 방식으로 확장하지 않습니다.',
      missing: '연속된 모드 전환 이력과 조종 입력 기록이 현재 분석 자료에 없습니다.',
      next: '모드 진입·종료 로그를 확보해 자동 추적 구간을 확정합니다.', action: ['event', 'e07', '수행 시점 확인']
    },
    {
      id: 'activity', title: '촬영 요청·생성', icon: 'image', question: '앱의 촬영 요청에 대응하는 사진이 있는가?',
      answer: '촬영 요청과 같은 파일명의 사진을 연결할 후보 근거가 있습니다.', kind: 'candidate',
      summary: '14:10:24의 촬영 요청은 IMG_0001.JPG를 지정합니다. 해당 사진의 EXIF 촬영 시각은 14:10:25로, 비행 구간 안에 있습니다.',
      events: ['e08', 'e09'], figure: 'capture',
      claims: [
        ['observed', '앱에 촬영 요청 R-21이 있고, 사진 EXIF에 촬영 시각과 이미지 ID가 있습니다.', ['e08', 'e09']],
        ['candidate', '파일명이 같고 기록 시각이 1초 차이입니다. 사진에는 R-21이 없어 요청·결과의 직접 대응은 미확정입니다.', ['e08', 'e09']]
      ],
      limit: 'EXIF 시각은 촬영 메타데이터이며 파일시스템 생성 시각과 구분합니다. 비행 중 촬영됐다는 사실만으로 촬영 위치나 대상을 특정할 수 없습니다.',
      missing: 'R-21의 촬영 응답과 이미지 ID를 함께 가진 기록이 없습니다.',
      next: '카메라 응답 로그에서 요청 ID와 이미지 ID의 대응을 확인합니다.', action: ['file', 'e09', '사진 근거 보기']
    },
    {
      id: 'media', title: '촬영물 다운로드', icon: 'folder', question: '촬영물은 어느 단말에 내려받아졌고 같은 파일인가?',
      answer: 'Android에는 같은 이미지 ID의 다운로드 완료 기록이 있습니다.', kind: 'linked',
      summary: '기체 사진과 Android 기록의 IMG-DEMO-01이 일치합니다. iOS는 같은 파일명만 있어 별도의 연결 후보로 남깁니다.',
      events: ['e09', 'e14', 'e15'], figure: 'media',
      claims: [
        ['linked', '기체 사진 ImageUniqueID와 Android 다운로드 image_id가 IMG-DEMO-01로 일치합니다.', ['e09', 'e14']],
        ['observed', 'Android와 iOS에 각각 완료 상태의 다운로드·수신 기록이 있습니다.', ['e14', 'e15']],
        ['candidate', 'iOS는 IMG_0001.JPG라는 파일명만 일치합니다. Android에서 직접 전송됐다는 근거는 없습니다.', ['e15']],
        ['unknown', '단말별 파일의 바이트 동일성, 실제 전송 경로, 이후 삭제 여부는 확인되지 않았습니다.', []]
      ],
      limit: '이미지 ID 일치는 메타데이터 연결 근거입니다. 파일 내용의 동일성을 검증한 결과는 아닙니다.',
      missing: '단말별 수신 파일의 내용·해시와 전송 상대 식별자가 없습니다. iOS 기록의 digest는 null입니다.',
      next: '각 단말의 수신 파일을 확보해 해시를 비교하고 전송 상대·삭제 이력을 확인합니다.', action: ['file', 'e15', 'iOS 수신 근거 보기']
    },
    {
      id: 'position', title: '이동 경로·공백', icon: 'map', question: '실제 위치 기록으로 복원할 수 있는 비행 구간은 어디인가?',
      answer: '위치 표본은 두 구간에 있으며, 중간 102초의 이동 경로는 알 수 없습니다.', kind: 'observed',
      summary: '이륙부터 14:12:10까지, 14:13:52부터 착륙까지 표본이 있습니다. 공백 양 끝의 좌표를 이어 실제 경로로 간주하지 않습니다.',
      events: ['e06', 'e10', 'e11', 'e12'], figure: 'coverage',
      claims: [
        ['observed', '14:12:10의 마지막 표본과 14:13:52의 재개 표본 간 간격은 102초입니다.', ['e10', 'e11']],
        ['observed', '이륙·착륙 위치는 이륙점 기준의 로컬 동·북 좌표로 기록돼 있습니다.', ['e06', 'e12']],
        ['unknown', '공백 중 경로와 공백 원인은 미확정입니다. 다른 출처의 이벤트만으로 경로를 채울 수 없습니다.', []]
      ],
      limit: '현재 좌표는 로컬 E/N입니다. 예시 지도에 배치한 기준점으로 실제 주소나 특정 지역 방문 여부를 판단할 수 없습니다.',
      missing: '공백 구간의 유효 위치 표본과 원인 진단 기록, 실제 지도에 대응할 절대 좌표 근거가 없습니다.',
      next: 'GNSS·수신 상태 로그와 단말 위치 기록을 확보해 같은 구간을 대조합니다.', action: ['map', evidenceSessionId, '비행 궤적에서 확인']
    },
    {
      id: 'gaps', title: '출처별 시각 검증', icon: 'clock', question: '출처 간 시각 차이를 시계 오차로 보정할 수 있는가?',
      answer: '현재 기록만으로 출처 간 시계 오차를 산정할 수 없습니다.', kind: 'unknown',
      summary: '요청과 수락은 다른 단계의 사건이며, 착륙과 세션 종료도 다른 사건입니다. 표시 시각의 차이를 그대로 시계 오차로 사용할 수 없습니다.',
      events: ['e04', 'e05', 'e08', 'e09', 'e12', 'e13'], figure: 'clock',
      claims: [
        ['observed', 'R-17 요청·수락의 표시 시각은 1초, 착륙·세션 종료는 3초 차이입니다.', ['e04', 'e05', 'e12', 'e13']],
        ['unknown', '동일한 순간을 기록한 기준 사건과 시계 동기화 근거가 없어 지연·오차를 분리할 수 없습니다.', []]
      ],
      limit: '이 예시 기록은 KST로 표시합니다. 같은 시간대 표시는 장치 시계의 동기화를 뜻하지 않습니다. 시각 보정은 적용하지 않았습니다.',
      missing: '원시 타임스탬프의 단위·시간대와 동기화 로그, 여러 출처에서 관측한 동일 기준 사건이 필요합니다.',
      next: '공통 기준 사건을 여러 쌍 확보해 고정 오프셋과 시간에 따른 변화를 검토합니다.', action: ['event', 'e12', '착륙·종료 시점 확인']
    }
  ];

  function context() {
    const url = new URL(location.href), sessions = window.FlightMap.listSessions();
    const requested = url.searchParams.get('flight') || evidenceSessionId;
    const session = sessions.find(item => item.id === requested);
    const all = url.searchParams.get('analysisScope') === 'case';
    return { sessions, session, all, id: all ? 'case' : requested, ready: all || session?.id === evidenceSessionId };
  }
  function setScope(id) {
    const url = new URL(location.href);
    if (id === 'case') url.searchParams.set('analysisScope', 'case');
    else { url.searchParams.delete('analysisScope'); url.searchParams.set('flight', id); }
    history.pushState(null, '', url);
  }
  function scopeControl(ctx) {
    const label = ctx.all ? '사건 전체' : ctx.session ? `${ctx.session.date}  ${ctx.session.startTime} – ${ctx.session.endTime}` : '알 수 없는 비행';
    return `<details class="ir-scope"><summary aria-label="기록 범위 선택">${icon('calendar', 15)}<span>${esc(label)}</span>${icon('chevron', 12)}</summary>
      <div class="ir-scope-menu" role="group" aria-label="기록 범위 목록"><button data-ir-scope="case" aria-pressed="${ctx.all}"><strong>사건 전체</strong><small>관련 기록이 있는 비행과 분석 범위 확인</small></button>${ctx.sessions.map(s => `<button data-ir-scope="${s.id}" aria-pressed="${ctx.id === s.id}"><strong>${s.date}<span>${s.preview ? '궤적 예시' : '분석 기록 있음'}</span></strong><small>${s.startTime} – ${s.endTime}</small></button>`).join('')}</div></details>`;
  }
const connections={
 identity:{category:'식별 · 기체 식별값',value:'HX-DEMO-01',subtitle:'기체 응답과 Android 연결 기록에 같은 값이 있습니다.',ids:['e05','e02'],verdict:'원문의 aircraft 값이 일치합니다. Android 연결 행에는 계정 demo-07과 단말 AND-01도 함께 기록돼 있습니다.',limit:'기체 식별값의 일치가 실제 조작자·소유자의 동일성을 뜻하지는 않습니다. iOS의 대응 기체 식별값은 이 예시 발췌에서 확인되지 않습니다.'},
 account:{category:'식별 · 같은 연결 행의 계정과 단말',value:'demo-07 · AND-01',subtitle:'Android의 로그인·연결 행에서 확인되는 값입니다.',ids:['e01','e02'],verdict:'계정·단말·기체 식별값이 같은 Android 연결 행에 함께 있습니다. 서로 다른 출처에서 계정 값이 일치한 결과와는 구분합니다.',limit:'이 발췌에는 계정 이메일과 iOS 단말 식별값이 없습니다. 계정 식별값만으로 실제 사람을 특정할 수 없습니다.'},
 request:{category:'요청 및 제어 주체 · 요청–응답',value:'R-17',subtitle:'Android의 takeoff 요청 ↔ 기체의 accepted 응답',ids:['e04','e05'],verdict:'요청 식별값 R-17과 대상 기체 HX-DEMO-01이 모두 일치합니다. 요청한 명령과 기체의 수락을 함께 확인할 수 있습니다.',limit:'수락 응답은 모든 조종 입력의 실행이나 실제 조작자의 신원까지 입증하지 않습니다. 요청 식별값은 이 예시에서 연결을 돕는 원문 값입니다.'},
 action:{category:'행위 · 저장 설정과 수행 상태',value:'follow',subtitle:'모드 값은 같지만, 각 기록이 말하는 사실은 다릅니다.',ids:['e03','e07'],weak:true,verdict:'Android에는 follow 설정이 저장돼 있습니다. 기체에는 mode=follow와 state=tracking이 함께 있어 해당 기록의 추적 수행을 확인할 수 있습니다.',limit:'설정 값의 일치만으로 요청과 실행의 인과관계, 전체 비행의 자동 추적 여부를 확정하지 않습니다.'},
 control:{category:'요청 및 제어 주체 · 수행 주체',value:'onboard',subtitle:'기체 내부에서 수행된 것으로 기록돼 있습니다.',ids:['e07'],verdict:'기체 로그의 executor=onboard는 실행 주체를 나타냅니다. 같은 행의 mode=follow, state=tracking과 함께 읽습니다.',limit:'이 값은 사람의 신원이 아닙니다. 수동 입력 여부·조작자 확인에는 별도 입력 기록이 필요합니다.'},
 media:{category:'촬영물 · 미디어 식별자',value:'IMG-DEMO-01',subtitle:'기체 사진 ↔ Android 다운로드 기록',ids:['e09','e14'],verdict:'기체 EXIF의 ImageUniqueID와 Android의 image_id가 일치합니다. Android 기록은 다운로드 완료 상태입니다.',limit:'메타데이터의 미디어 식별값 일치입니다. 파일 바이트의 동일성은 검증하지 않았고, iOS에는 이 미디어 ID가 없습니다.'},
 filename:{category:'촬영물 · 파일명 연결 후보',value:'IMG_0001.JPG',subtitle:'세 출처에서 이름이 같고, iOS는 이 값만 연결됩니다.',ids:['e09','e14','e15'],weak:true,verdict:'iOS 수신 기록의 파일명만 같습니다. IMG-DEMO-01과 직접 연결하거나 Android에서 iOS로 전송됐다고 판단할 근거는 없습니다.',limit:'iOS의 digest는 null입니다. 수신 파일의 내용·해시와 전송 상대 기록을 확보해야 동일성과 전달 관계를 더 확인할 수 있습니다.'}
};
Object.assign(connections.identity,{value:'같은 기체의 연결 기록',subtitle:'두 출처의 동일 기체 식별값을 ‘기체 A’로 표시했습니다.'});
Object.assign(connections.request,{value:'이륙 요청과 수락',subtitle:'Android의 이륙 요청과 기체의 수락 응답이 연결됩니다.'});
Object.assign(connections.action,{value:'자동 추적 수행',subtitle:'기체에 실제 추적 수행 상태가 기록돼 있습니다.',ids:['e07'],weak:false,verdict:'기체 로그에 자동 추적 모드, 기체 내부 실행, 추적 수행 상태가 함께 기록돼 있습니다. 이 노드는 저장 설정이 아닌 수행 기록을 나타냅니다.'});
Object.assign(connections.media,{value:'사진 촬영 · 다운로드',subtitle:'촬영 사진과 다운로드 기록의 동일 미디어 식별값을 ‘사진 1’로 표시했습니다.'});
Object.assign(connections.filename,{value:'같은 이름의 사진 수신',subtitle:'사진 이름만 같아 iOS 기록은 별도 후보로 연결됩니다.'});
connections.takeoff={category:'기체 · 행위',value:'이륙',subtitle:'기체의 이륙 상태 기록입니다.',ids:['e06'],verdict:'기체 상태에 airborne가 기록돼 있습니다. 이륙 요청 수락 기록과 구분해 실제 상태를 표시합니다.',limit:'이 상태 행에는 요청 식별값이 없습니다. 같은 기체의 이후 상태이며 요청·응답의 직접 식별값 일치와 구분합니다.'};
connections.landing={category:'기체 · 행위',value:'착륙',subtitle:'기체의 착륙 상태 기록입니다.',ids:['e12'],verdict:'기체 로그의 landed 상태로 착륙 기록을 확인합니다.',limit:'단말 앱의 세션 종료와는 다른 행위입니다.'};
connections.capture={category:'기체 · 행위',value:'사진 촬영',subtitle:'기체 사진 파일에 촬영 메타데이터가 있습니다.',ids:['e09'],verdict:'사진 EXIF의 촬영 정보와 미디어 식별값이 확인됩니다.',limit:'촬영 대상을 특정하거나 사진 파일의 내용 동일성을 검증한 결과는 아닙니다.'};
connections.login={category:'Android · 행위',value:'계정 로그인',subtitle:'Android에 로그인 성공 기록이 있습니다.',ids:['e01'],verdict:'계정과 단말 값이 포함된 로그인 성공 기록입니다.',limit:'계정 로그인은 실제 사람의 신원 확인과 구분됩니다.'};
connections.pairing={category:'Android · 행위',value:'기체 연결',subtitle:'계정·단말·기체가 같은 연결 행에 기록됐습니다.',ids:['e02'],verdict:'Android의 연결 상태가 connected로 기록돼 있습니다.',limit:'연결 상태는 모든 조종 행위의 수행을 의미하지 않습니다.'};
connections.download={category:'Android · 행위',value:'사진 다운로드',subtitle:'사진의 다운로드 완료 기록입니다.',ids:['e14'],verdict:'미디어 식별값과 파일명, 완료 상태가 함께 기록돼 있습니다.',limit:'다운로드 기록과 실제 파일 바이트 확보·검증은 구분합니다.'};
connections.receive={category:'iOS · 행위',value:'사진 수신',subtitle:'iOS의 파일 수신 완료 기록입니다.',ids:['e15'],weak:true,verdict:'사진 이름과 수신 완료 상태는 확인됩니다. 기체·Android의 미디어 식별값은 이 기록에 없습니다.',limit:'파일명만 같은 후보이며, 전송 상대나 동일 파일 여부는 확인되지 않았습니다.'};
connections.missingIdentity={category:'iOS · 식별',value:'대응 식별값 미확인',subtitle:'이 예시에서 연결에 쓸 식별값이 없습니다.',ids:[],verdict:'현재 iOS 발췌는 파일 수신 기록입니다. 대응 기체·계정·단말 식별값을 임의로 만들지 않습니다.',limit:'전체 iOS 원본에 관련 기록이 없다는 의미는 아닙니다.'};
connections.missingRequest={category:'iOS · 요청 및 제어 주체',value:'요청 기록 미확인',subtitle:'이 예시에는 명령·응답 기록이 없습니다.',ids:[],verdict:'대응 요청이나 제어 주체를 확인할 기록이 없어 연결선을 만들지 않습니다.',limit:'기록 미확인은 해당 행위가 없었다는 결론과 다릅니다.'};
connections.aircraft={category:'출처 · 기체',value:'기체에 남은 기록',subtitle:'이륙 · 자동 추적 · 사진 촬영 · 착륙',ids:['e06','e07','e09','e12'],verdict:'실제 기체 상태와 사진 메타데이터를 중심으로 표시했습니다.',limit:'원문 식별값과 세부 상태는 각 근거에서 확인할 수 있습니다.'};
connections.android={category:'출처 · Android',value:'Android에 남은 기록',subtitle:'로그인 · 기체 연결 · 이륙 요청 · 사진 다운로드',ids:['e01','e02','e04','e14'],verdict:'단말에서 요청한 일과 실제로 남은 연결·다운로드 기록을 구분합니다.',limit:'요청 값만으로 기체 동작의 수행을 확정하지 않습니다.'};
connections.ios={category:'출처 · iOS',value:'iOS에 남은 기록',subtitle:'사진 수신',ids:['e15'],weak:true,verdict:'현재 발췌는 파일 수신 기록입니다. 파일명만 같은 후보 관계를 표시합니다.',limit:'다른 출처의 미디어 식별값과 직접 연결되지 않습니다.'};




const nodes=[],edges=[],labels=[];
function node(id,x,y,w,text,type='value',key=''){nodes.push({id,x,y,w,text,type,key})}
function edge(d,type='branch',group=''){edges.push({d,type,group})}
function branch(a,b,lane){const p=nodes.find(n=>n.id===a),q=nodes.find(n=>n.id===b);const x1=p.x+p.w,x2=q.x,y1=p.y,y2=q.y,m=lane??(x1+x2)/2;
 if(y1===y2){edge(`M${x1} ${y1} H${x2}`);return}
 const sign=Math.sign(y2-y1),r=Math.min(12,Math.abs(y2-y1)/2,(x2-x1)/4);
 edge(`M${x1} ${y1} H${m-r} Q${m} ${y1} ${m} ${y1+sign*r} V${y2-sign*r} Q${m} ${y2} ${m+r} ${y2} H${x2}`);
}
function connect(a,b,lane,key,text,lx){const p=nodes.find(n=>n.id===a),q=nodes.find(n=>n.id===b),r=Math.min(15,(q.y-p.y)/2);edge(`M${p.x+p.w} ${p.y} H${lane-r} Q${lane} ${p.y} ${lane} ${p.y+r} V${q.y-r} Q${lane} ${q.y} ${lane-r} ${q.y} H${q.x+q.w}`,key==='filename'?'weak':'match',key);labels.push({x:lx,y:(p.y+q.y)/2,text,weak:key==='filename'});}
node('start',30,310,58,'기록','root');node('root',122,310,100,'선택 비행','root');branch('start','root');
[['id',78,'식별'],['act',254,'행위'],['req',469,'요청·제어'],['media',590,'촬영물']].forEach(([id,y,text])=>{node(id,285,y,108,text,'category');branch('root',id)});

node('id-a',465,42,210,'기체 · 기체 A','shared','identity');node('id-d',465,85,210,'Android · 기체 A','shared','identity');node('id-i',465,128,210,'iOS · 식별값 미확인','empty','missingIdentity');['id-a','id-d','id-i'].forEach(id=>branch('id',id));
connect('id-a','id-d',805,'identity','기체 식별값 일치',900);

node('as',465,218,78,'기체','value','aircraft');node('ds',465,326,100,'Android','value','android');node('is',465,400,78,'iOS','value','receive');['as','ds','is'].forEach(id=>branch('act',id));
[['a1',165,'이륙','takeoff'],['a2',200,'자동 추적','action'],['a3',235,'사진 촬영','capture'],['a4',270,'착륙','landing']].forEach(([id,y,text,key])=>{node(id,655,y,105,text,'value',key);branch('as',id)});
[['d1',296,'로그인','login'],['d2',331,'기체 연결','pairing'],['d3',366,'사진 다운로드','download']].forEach(([id,y,text,key])=>{node(id,855,y,140,text,'value',key);branch('ds',id,795)});
node('i1',655,400,105,'사진 수신','value','receive');branch('is','i1');

node('rq',465,448,210,'Android · 이륙 요청','shared','request');node('ac',465,490,210,'기체 · 이륙 수락','shared','request');branch('req','rq');branch('req','ac');connect('rq','ac',805,'request','요청–수락 · ID 일치',910);

node('p1',465,548,210,'기체 · 사진 1','shared','media');node('p2',465,590,210,'Android · 사진 1','shared','media');node('p3',465,632,210,'iOS · 같은 이름의 사진','candidate','filename');['p1','p2','p3'].forEach(id=>branch('media',id));
connect('p1','p2',805,'media','미디어 ID 일치',895);connect('p2','p3',870,'filename','파일명만 일치',963);

const members={identity:['id-a','id-d'],request:['rq','ac'],media:['p1','p2'],filename:['p2','p3']};

  let selected = null, zoom = 1;
  const esc = value => window.App.esc(String(value));
  const icon = (name, size = 16) => window.App.icon(name, size);
  const eventById = id => window.Analysis.events.find(event => event.id === id);
  const legacyKeys = {control:'request', identity:'account', flight:'aircraft', app:'action', activity:'capture', media:'media'};
  function selectQuestion(id) { selected = legacyKeys[id] || null; }
  function reviewCount() {
    try {
      const reviews = JSON.parse(localStorage.getItem(reviewKey) || '{}');
      return questions.filter(q => reviews[`${context().id}:${q.id}`]?.checked).length;
    } catch { return 0; }
  }
  function graphMarkup(ctx) { return `<svg class="flow" viewBox="0 0 1080 660" xmlns="http://www.w3.org/2000/svg" role="group" aria-label="식별 행위 요청 제어 촬영물 기록 연결도"><defs><linearGradient id="rm-node-glass" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="white" stop-opacity=".64"/><stop offset="1" stop-color="white" stop-opacity=".29"/></linearGradient><filter id="rm-node-shadow" x="-15%" y="-60%" width="130%" height="220%"><feDropShadow dx="0" dy="2" stdDeviation="3" flood-color="#6a8797" flood-opacity=".055"/></filter></defs>${edges.map(e=>`<path class="${e.type==='match'?'match-path':e.type==='weak'?'weak-path':'branch'}" ${e.group?`data-group="${e.group}"`:''} d="${e.d}"/>`).join('')}${labels.map(l=>`<g class="wire-label ${l.weak?'weak':''}" transform="translate(${l.x} ${l.y})"><rect x="${-l.text.length*6.7/2-8}" y="-9" width="${l.text.length*6.7+16}" height="18" rx="9"/><text y="4">${esc(l.text)}</text></g>`).join('')}${nodes.map(n=>`<g class="node ${n.type}" data-node="${n.id}" ${n.key?`data-key="${n.key}" role="button" tabindex="0" aria-label="${esc(n.text)} 근거 보기"`:''} transform="translate(${n.x} ${n.y})"><rect class="surface" y="-14" width="${n.w}" height="28" rx="14"/><text x="${n.w/2}" y="5">${esc(n.id === 'root' && ctx.all ? '사건 기록' : n.text)}</text></g>`).join('')}</svg>`; }
  function emptyMarkup(ctx) {
    return `<section class="rm-empty"><span>${icon('network', 28)}</span><h2>연결할 기록이 아직 없습니다</h2><p>${ctx.session ? '선택한 비행에는 궤적 예시만 있습니다. 출처별 분석 기록이 연결되면 여기에 표시됩니다.' : '선택한 비행을 찾을 수 없습니다. 다른 비행을 선택해 주세요.'}</p><div><button data-ir-scope="${evidenceSessionId}">기록이 있는 비행 보기</button>${ctx.session ? `<button data-rm-flight="${esc(ctx.session.id)}">선택한 비행 궤적</button>` : ''}</div></section>`;
  }
  function render(root) {
    const ctx = context();
    root.innerHTML = `<section class="record-map-page">
      <header class="rm-heading"><h1>기록 연결도</h1>${scopeControl(ctx)}</header>
      ${ctx.ready ? `<section class="stage" aria-label="기록 마인드맵"><header class="stage-head"><h2>공통 항목 연결</h2><div class="tools"><div class="legend" aria-label="연결선 의미"><span><i></i>분류 가지</span><span><i class="match"></i>값·요청 연결</span><span><i class="weak"></i>파일명 후보</span></div><div class="zoom"><button data-rm-zoom="out" aria-label="축소">−</button><button data-rm-zoom="fit" aria-label="기본 크기로">100%</button><button data-rm-zoom="in" aria-label="확대">＋</button></div></div></header><div class="canvas" tabindex="0" aria-label="기록 연결도 캔버스">${graphMarkup(ctx)}</div></section><footer class="caption"><span>기체 A · 사진 1은 예시 기록의 표시 이름입니다.</span><span>기록을 누르면 연결 근거와 원문을 확인할 수 있습니다.</span></footer>` : emptyMarkup(ctx)}
      <dialog class="rm-dialog" aria-labelledby="rm-detail-title"><header class="rm-detail-head"><div><small data-rm-category></small><h2 id="rm-detail-title"></h2><p data-rm-subtitle></p></div><button data-rm-close aria-label="근거 닫기">${icon('close', 18)}</button></header><div class="rm-detail-body"></div></dialog>
    </section>`;
    const host = root.querySelector('.record-map-page'), dialog = host.querySelector('.rm-dialog');
    let lastTrigger = null;
    const clearHighlight = () => host.querySelectorAll('.related').forEach(el => el.classList.remove('related'));
    function highlight(key) {
      clearHighlight();
      if (!members[key]) return;
      members[key].forEach(id => host.querySelector(`[data-node="${id}"]`)?.classList.add('related'));
      host.querySelector(`[data-group="${key}"]`)?.classList.add('related');
    }
    function resize() {
      const svg = host.querySelector('.flow'); if (!svg) return;
      svg.style.width = 960 * zoom + 'px'; svg.style.height = 574 * zoom + 'px';
      host.querySelector('[data-rm-zoom="fit"]').textContent = Math.round(zoom * 100) + '%';
      host.querySelector('[data-rm-zoom="out"]').disabled = zoom <= 1;
      host.querySelector('[data-rm-zoom="in"]').disabled = zoom >= 2;
    }
    function openDetail(key, trigger) {
      const c = connections[key]; if (!c || !ctx.ready) return;
      selected = key; lastTrigger = trigger;
      host.querySelector('[data-rm-category]').textContent = c.category;
      host.querySelector('#rm-detail-title').textContent = c.value;
      host.querySelector('[data-rm-subtitle]').textContent = c.subtitle;
      const rows = c.ids.map(eventById).filter(Boolean);
      host.querySelector('.rm-detail-body').innerHTML = `<p class="rm-verdict ${c.weak ? 'rm-candidate' : ''}">${esc(c.verdict)}</p><div class="rm-records">${rows.map(e => `<article class="rm-record"><header><strong>${esc(e.source)} · ${esc(e.title)}</strong><time>${esc(e.time)}</time></header><p>${esc(e.path)}</p><small>${esc(e.locator)}</small><details><summary>기록 발췌 펼치기</summary><pre>${esc(e.raw)}</pre></details><div class="rm-record-actions"><button data-rm-original="${e.id}">원문 보기 ${icon('expand', 12)}</button><button data-rm-event="${e.id}">타임라인에서 확인 ${icon('chevron', 12)}</button></div></article>`).join('')}</div><details class="rm-limit"><summary>판단 범위</summary><p>${esc(c.limit)}</p></details>`;
      dialog.showModal(); host.querySelector('.rm-detail-body').scrollTop = 0;
      host.querySelector('[data-rm-close]').focus();
    }
    function closeDetail() {
      selected = null; dialog.close(); lastTrigger?.focus({preventScroll:true});
    }
    dialog.addEventListener('cancel', event => {event.preventDefault(); closeDetail();});
    dialog.addEventListener('click', event => {if (event.target === dialog) {const r = dialog.getBoundingClientRect(); if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) closeDetail();}});
    host.onclick = event => {
      host.querySelectorAll('.ir-scope[open]').forEach(el => {if (!el.contains(event.target)) el.open = false;});
      const node = event.target.closest('[data-key]');
      if (node) return openDetail(node.dataset.key, node);
      const button = event.target.closest('button'); if (!button) return;
      const data = button.dataset;
      if (data.irScope) { selected = null; zoom = 1; setScope(data.irScope); render(root); root.querySelector('.ir-scope summary').focus(); }
      else if ('rmClose' in data) closeDetail();
      else if (data.rmOriginal) {const e = eventById(data.rmOriginal); if(e) window.Evidence.openPath(e.path, e.locator);}
      else if (data.rmEvent) window.Analysis.showEvent(data.rmEvent);
      else if (data.rmFlight) {window.App.captureContext(); window.FlightMap.openSession(data.rmFlight);}
      else if (data.rmZoom) {zoom = data.rmZoom === 'fit' ? 1 : Math.max(1, Math.min(2, zoom + (data.rmZoom === 'in' ? .25 : -.25))); resize(); if(data.rmZoom === 'fit') host.querySelector('.canvas').scrollTo(0,0);}
    };
    host.onkeydown = event => {
      const node = event.target.closest('[data-key]');
      if (node && ['Enter', ' '].includes(event.key)) {event.preventDefault(); openDetail(node.dataset.key, node);}
      if (event.key === 'Escape' && !dialog.open) host.querySelectorAll('.ir-scope[open]').forEach(el => {el.open = false; el.querySelector('summary').focus();});
    };
    host.querySelectorAll('.node[data-key]').forEach(el => {
      el.onpointerenter = el.onfocus = () => highlight(el.dataset.key);
      el.onpointerleave = el.onblur = clearHighlight;
    });
    host.querySelector('.ir-scope').addEventListener('focusout', event => {if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false;});
    resize();
    if (ctx.ready && selected) openDetail(selected, host.querySelector(`[data-key="${selected}"]`));
  }
  window.AnalysisResults = {questions, render, selectQuestion, reviewCount,
    snapshot: () => ({selected, scope: context().id, zoom}),
    restore: value => {
      if (!value) return;
      selected = Object.hasOwn(connections, value.selected) ? value.selected : legacyKeys[value.selected] || null;
      zoom = Math.max(1, Math.min(2, Number(value.zoom) || 1));
      const url = new URL(location.href);
      if(value.scope === 'case') url.searchParams.set('analysisScope', 'case');
      else {url.searchParams.delete('analysisScope'); url.searchParams.set('flight', value.scope || evidenceSessionId);}
      history.replaceState(null, '', url);
    }
  };
})();
