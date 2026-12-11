# CERBERUS WPF 팀 테스트 안내

## 포함 범위

- `src/Cerberus.Desktop`: 증거 등록, 실제 단계별 진행 화면, 대시보드, 파일 탐색기/DB·원문·HEX 뷰어, 사건 타임라인, 비행 궤적, 기록 연결도.
- `src/Cerberus.EngineClient`: Python 자식 프로세스 실행·종료, NDJSON 진행 이벤트와 결과 수신. 현재 HTTP/job polling 구현이 아닙니다.
- `eng/desktop_bridge.py`: 외부 엔진의 기존 Python 인터페이스를 호출하는 내부 어댑터.
- `src/Cerberus.Contracts`: 기존 자리 유지. 승인되지 않은 계약이나 생성 DTO를 임의로 추가하지 않습니다.
- `Assets`: WPF가 실제 사용하는 글꼴·배경·MapLibre·합성 데모와 라이선스/출처. 원래 웹 UI는 수정하지 않습니다.

## 실행 환경

Windows 10 build 19041 이상 또는 Windows 11, **.NET 10 SDK**, **Microsoft Edge WebView2 Runtime**이 필요합니다.
지도는 WPF 안의 WebView2/MapLibre로 표시합니다. 온라인 배경 지도·위성·지형 자원은 네트워크가 필요합니다.
비행 궤적의 `위성` 보기는 Google Maps JavaScript API를 사용합니다. `DAFT_GOOGLE_MAPS_API_KEY` 환경 변수에 API 키를 등록한 뒤 프로그램을 다시 실행합니다.
키에 웹사이트 제한을 걸 때는 `https://cerberus-flight.example/*`를 허용합니다. 키가 없으면 안내 문구만 표시하고 Google에 요청하지 않습니다.
주 창은 모니터 작업 영역보다 커지지 않습니다. 화면 배율이 커서 작업 영역이 최소 배치 크기(1100×740)보다 작으면 화면 전체를 같은 비율로 줄여 표시합니다.
분석 DB 조회와 WPF 화면은 Python 없이 열 수 있습니다. NuGet restore에는 인터넷이 필요합니다.

```powershell
git switch feat/162-wpf-team-testing
dotnet build Cerberus.slnx
./eng/run-desktop.ps1
```

등록 화면의 작은 오른쪽 화살표는 **합성 데모**입니다. 실제 데이터 테스트 결과와 혼동하지 마세요.
이미 분석된 결과는 왼쪽 아래 `분석 결과 열기`에서 Analysis DB/JSON을 선택하거나 아래 명령으로 엽니다.

## 내 분석 폴더 또는 DB 열기

가장 간단한 배치:

```text
D:/my-case/
  analysis.sqlite3
  common.sqlite3
```

```powershell
./eng/run-desktop.ps1 -OpenAnalysis 'D:/my-case'
./eng/run-desktop.ps1 -OpenAnalysis 'D:/my-case/analysis.sqlite3' -Page timeline
```

폴더 또는 DB 입력은 가장 최근의 **완료된 analysis_run**을 선택하고,
기종은 실제 `flight_session.model`에서 읽습니다. 데이터가 없으면 예시를 채우지 않습니다.
현재 지원은 **Analysis SQLite user_version=5** 및 UI가 사용하는 `norm_record`,
`flight_session`, `event`, `action`, `session_link`, `identity_obs` 등과 호환되는 스키마입니다.
**다른 형식의 임의 DB는 지원하지 않습니다.** Common은 해당 Analysis가 실제 입력으로 사용한 파일이어야 합니다.
SHA-256, 완료 상태, 엔진 버전, 실행별 집계를 확인하며 입력 DB를 수정하거나 마이그레이션하지 않습니다.
대용량 Common 파일의 해시 검증은 시간이 걸릴 수 있습니다.

파일들이 별도 위치에 있거나 특정 실행을 선택하려면 다음 JSON을 직접 만드세요.
실제 파일의 해시는 `(Get-FileHash -Algorithm SHA256 '파일경로').Hash`로 구할 수 있습니다.

```json
{
  "commonDatabase": "common.sqlite3",
  "analysisDatabase": "analysis.sqlite3",
  "analysisRunId": 1,
  "commonSha256": "<실제 Common SHA-256 64자리>",
  "analysisSha256": "<실제 Analysis SHA-256 64자리>",
  "engineVersion": "<analysis_run.engine_version 값>",
  "manufacturer": "HOVERAir",
  "model": "X1 Pro",
  "provenance": "팀원이 생성한 분석 결과",
  "sourceFolders": {
    "aircraft": "evidence/aircraft",
    "android": "evidence/android",
    "ios": "evidence/ios"
  }
}
```

`external-analysis.json`으로 저장합니다. 파일 경로는 JSON 기준 상대 경로나 절대 경로가 가능합니다.
`sourceFolders`는 선택 사항입니다. 실제로 가진 출처만 넣으세요. `selectedSessionId`로 특정 궤적 세션을 선택할 수도 있습니다.

```powershell
./eng/run-desktop.ps1 -OpenAnalysis 'D:/my-case/external-analysis.json' -Page analysis
```

DB만 열면 파일 탐색기는 비어 있는 것이 정상입니다. 증거 폴더가 DB 안에 포함되어 있는 것은 아닙니다.
`sourceFolders`를 지정하면 탐색기·원문 보기가 연결됩니다. 해당 폴더는 사용자가 선택한 로컬 경로이며
DB와의 관계를 자동 인증하거나 증거 수집·해시 등록을 소급 수행하지 않습니다.
DB의 논리 경로와 폴더 구조가 다르면 원문 링크가 해석되지 않을 수 있습니다.

## 내 증거 폴더로 처음부터 분석

**이 UI PR은 엔진 전체 구현을 포함하지 않습니다.** `main`의 엔진 골격만으로 새 분석을 실행할 수는 없습니다.
엔진 담당자가 제공한 완성된 체크아웃과 그 체크아웃의 의존성이 설치된 Python 환경을 준비하세요.
기존 엔진/DB 변경을 이 PR에 섞지 않습니다. Python 버전은 엔진의 `pyproject.toml`을 따릅니다
(현재 로컬 HOVER 검증 환경은 Python 3.14).

```powershell
./eng/configure-desktop.ps1 `
  -Python 'D:/engine/engine/.venv/Scripts/python.exe' `
  -EngineRoot 'D:/engine'
```

Analysis 구현을 별도 체크아웃에서 제공받았다면 `-AnalysisRoot 'D:/analysis-engine'`을 추가합니다.
원래 엔진에 analysis runner가 이미 있으면 같은 root를 사용해야 합니다.
PR #159는 `develop` 기반이고 #160은 #154 위에 쌓인 별도 PR입니다. 아직 원격 merge 전이므로
#160만 체크아웃하면 #159까지 들어 있다고 가정하지 마세요. 엔진 담당자가 #153/#154/#159/#160을
통합·검증한 작업 트리를 `EngineRoot`로 사용하거나, 승인된 순서대로 본인의 엔진 작업 브랜치에
merge한 뒤 엔진 테스트를 실행하세요. 이 UI PR은 엔진 PR을 merge하지 않습니다.
이번 검증은 공개 #159 `8897a897`·#160 `47d52050`이 들어 있는 로컬 통합 트리를 사용했습니다.

설정은 Git에서 제외되는 `.local/desktop-engine.json`에 저장되고, 기존 설정은 백업합니다.
`CERBERUS_ENGINE_CONFIG`로 다른 설정 파일을 지정할 수 있습니다.

필요한 엔진 인터페이스:

- `CaseSession`, `EvidenceInput/open_inputs`, `PluginRegistry`, detection/prepared parsing targets.
- 공개 PR #159·#160 기준의 `plugins/hover_x1_pro/{parsing,mapping,normalization,loading}` 구조. Desktop 어댑터가 공개 mapping/normalization/CommonStore를 호출합니다. 파싱과 매핑은 스트리밍으로 겹치며 첫 매핑 기록 수신 시 Mapping 단계를 보고합니다.
- 이전 로컬 확장 구조도 지원하며, 이 구조의 pipeline에는 progress 콜백이 필요합니다.
- `cerberus_engine.analysis.runner.run_analysis` 및 완료된 schema 5~8 Analysis DB.
- 엔진 체크아웃의 plugins 및 DB migrations, 해당 엔진의 Python 의존성.

현재 새 증거 분석 브리지는 **HOVERAir X1 Pro, DJI, Potensic ATOM 2, FIMI X8 SE**의 공개 플러그인 workflow를 지원합니다.
각 플러그인이 실제 설치된 호환 엔진을 설정해야 합니다. FIMI는 현재 플러그인의 X8 SE 2022 V2 범위를 따릅니다.
누락된 엔진 기능을 가짜 진행률로 대체하지 않습니다. 공개 PR 구조는 자체 progress 콜백을 요구하지 않습니다.

앱에서 제조사/기종 → 실제 기체·Android·iOS 폴더 → 증거와 분리된 작업 공간을 선택하고
`사건 분석 시작`을 누릅니다. 탐지부터 Analysis DB 검증까지 완료되어야 대시보드로 이동합니다.
`#`, `?`, `%`가 없는 작업 공간 경로를 사용하세요(현행 엔진의 SQLite URI 제한).
원본 입력을 덮어쓰지 않으며 새로운 `CERBERUS_<시각>_<난수>/case`에 저장합니다.
오류는 진행 화면과 `_desktop/engine.log`에서 확인합니다. 앱 종료는 자식 프로세스를 취소합니다.

## 화면에서 확인할 내용

1. 실제 입력 출처와 기종, 기간·집계가 자신의 데이터와 일치하는지 확인합니다.
2. 타임라인은 UTC가 확정된 의미 있는 사건 관측만 표시합니다. 내부 getter·JSON 응답은 메인 카드에서 제외합니다.
3. 요청 응답 기록을 수락·실행 성공으로 단정하지 않습니다. 원래 원문과 연결 보류는 상세 근거에 남습니다.
4. 궤적은 선택된 실제 위치 표본과 분절 경계를 보존합니다. 공백을 임의로 연결하지 않고 상대시계에 UTC를 생성하지 않습니다.
5. 기록 연결도의 출처 간 선은 실제 엔진 근거를 사용합니다. 자료가 없는 iOS 행동이나 요청/실행 관계를 생성하지 않습니다.
6. DB만 열었을 때는 파일 집계가 미등록이고, 폴더를 지정한 경우 실제 파일 탐색과 DB/원문/HEX를 확인합니다.

## 자동 검증

```powershell
./eng/run-desktop.ps1 -Check
dotnet run --project tests/desktop/Cerberus.Desktop.Smoke -- --verify-portability
```

기본 smoke는 합성 입력으로 등록·탐색·글꼴·컨트롤·레이아웃 등을 검증합니다.
portability 검증은 작은 임시 DB로 폴더/DB/상대경로 JSON 열기, 실행별 집계,
해시 오류·미완료 실행·스키마 불일치·Common 누락 거부와 읽기 전용 동작을 검증합니다.
`--verify-narrative`, `--verify-connections`, `--verify-track-ui` 등은 개발 중 HOVER 보고서용
세션 번호와 기대값을 사용하는 선택적 회귀 검사이므로 임의의 팀원 DB에는 적용하지 마세요.
실제 엔진 e2e는 완성된 엔진 설정 및 `CERBERUS_TEST_SOURCE`가 있을 때만 `--engine-integration`으로 실행합니다.
Python 브리지 통합 검사는 `CERBERUS_ENGINE_CONFIG`를 설정한 뒤 해당 엔진 Python으로
`tests/desktop/test_desktop_bridge.py -v`를 실행합니다. 작은 합성 iOS/Android 입력을 실제 엔진에 넣어
완료·진행 단계·다중 출처 Common 추가·원본 보존·실패 처리를 검증합니다.

## 배포용 빌드

```powershell
dotnet publish src/Cerberus.Desktop -c Release -r win-x64 --self-contained true -o .local/publish
```

배포할 때는 EXE 하나만 복사하지 말고 publish 폴더 전체를 전달하세요. 지도/글꼴/합성 fixture 등 자원이 필요합니다.
WebView2 Runtime은 별도로 설치되어 있어야 합니다. DB 조회만 할 때 엔진은 필요하지 않습니다.
새 분석도 실행하려면 UI 저장소에서 실행하거나 `CERBERUS_REPOSITORY`를 `eng/desktop_bridge.py`가 있는
UI 체크아웃으로 지정하고 엔진 설정을 제공하세요. 개발자 PC의 절대 경로나 DB는 코드에 포함하지 않습니다.


## #164: 다른 기종 표시와 원문 연결

기종별 문구에 없는 UTC 이벤트도 공통 사건 유형으로 표시합니다. 원문 숫자 코드는
임의의 상태로 해석하지 않으며, 엔진이 제공한 코드북 label은 설명으로만 사용합니다.
반복 관측을 묶어도 근거 이벤트 ID는 모두 유지합니다. 실제 타임라인에는 UTC 날짜를 표시하고,
지도와 타임라인 모두 gap/missing/reset/time_reverse 경계를 구분해 유지합니다.

현재 Desktop의 **새 분석 연결**은 기존 출처별 폴더 선택을 그대로 사용합니다. Atom2/FIMI도 등록한 폴더를
실제 엔진에 전달합니다. Atom2 ZIP을 풀지 않고 선택 폴더 안에 둔 입력도 검증했습니다. 폴더 밖의
아카이브 파일을 직접 선택하거나 같은 출처의 여러 루트를 선택하는 별도 UI는 추가하지 않았습니다.

`sourceFolders`는 실제 폴더 연결이고, `evidenceLinks`는 Common 기록을 Evidence 파일 목록에
대응시키는 별도 설정입니다. 원문 링크가 필요하면 아래 항목을 결과 manifest에 추가합니다.

```json
{
  "sourceFolders": { "aircraft": "extracted-aircraft", "ios": "extracted-ios" },
  "evidenceLinks": [
    {
      "inputSourceId": "<Evidence input_source의 실제 UUID>",
      "evidenceDatabase": "evidence/<입력 UUID>.sqlite3",
      "rootKey": "aircraft",
      "logicalPrefix": "volume-0001/ATOM_001"
    },
    {
      "inputSourceId": "<iOS 입력 UUID>",
      "evidenceDatabase": "evidence/<iOS 입력 UUID>.sqlite3",
      "rootKey": "ios"
    }
  ]
}
```

Evidence DB의 입력 UUID·파일 UUID를 Common 참조와 대조합니다. `logicalPrefix`는 사용자가
확인한 정확한 경로 접두사만 제거합니다. 파일명 검색이나 임의의 아카이브 경로 추측은 하지 않습니다.
`.` 접두사는 정리하고 상위 폴더 이동 및 절대 경로는 거부합니다. Evidence DB만 연결해도
논리 경로와 중첩 locator를 확인할 수 있지만 실제 파일이 없으면 원문 버튼은 비활성입니다.
파일 폴더를 연결하면 탐색기에 연결된 각 폴더의 실제 파일 수를 증거 카드에 표시합니다.
폴더와 재분석 지점은 집계에서 제외하며, 접근할 수 없는 항목은 불완전 집계로 표시합니다.
이 집계는 로컬 파일 수이며 Evidence DB 등록·해시 검증 완료를 의미하지 않습니다.
실제 원본 파일을 공유하지 않았다면 DB 안의 파일 목록에서 원문 내용을 복원할 수 없습니다.

파일 선택 시 지원하지 않는 표 보기·원문 보기 버튼은 비활성화됩니다. SQLite와 CSV/TSV는
지원 가능한 경우 표를 표시하고, 텍스트는 원문을 표시합니다. 바이너리·이미지는 텍스트 원문을
활성화하지 않으며 기존 HEX·미디어 미리보기를 사용합니다. 빈 파일과 손상된 DB도 검사합니다.
`--verify-evidence-modes`로 임시 파일을 이용한 WPF 집계·보기 모드 회귀 검사를 실행할 수 있습니다.

HEX는 고정 폭 글꼴로 오프셋, 00~0F 바이트 열, 디코딩 텍스트를 정렬합니다.
본문과 다른 보기의 기존 글꼴은 유지합니다. DJI 입력에는 플랫폼 선택 없이 Android와 iOS의
키/IV 메모 파일을 각각 선택할 수 있습니다. 키 메모의 경로는 해당 플랫폼의 DJI 실행 어댑터로 전달되며 키/IV 바이트는 요청·결과 JSON에 기록하지 않습니다.
HOVER·DJI·Atom2·FIMI 새 분석을 지원합니다.

실행 중 로딩 화면의 **분석 중지**는 엔진 취소 토큰으로 연결됩니다. 엔진 프로세스와 자식 프로세스의
종료를 기다린 후 등록 화면으로 돌아갈 수 있으며, 생성된 파일은 삭제하지 않습니다.
중지한 분석을 완료 결과로 표시하지 않습니다.

등록 화면에서 **분석 결과 열기**로 Analysis DB, 외부 결과 JSON, Desktop의 `desktop-result.json`을
열 수 있습니다. **결과 폴더 열기**는 외부 결과 폴더 또는 Desktop 사건의 상위 폴더/`case`를 받습니다.
Desktop 결과는 보존된 `_desktop/request.json`을 사용하며, 완료 상태와 DB 해시 검증을 통과해야
대시보드를 표시합니다. 분석을 다시 실행하지 않습니다.
`--verify-workflow-ui`는 중지와 DJI 입력을 검사하며, 뒤에 실제 외부 결과 JSON 경로를 추가하면
실제 결과 열기와 Desktop 저장 결과 경로도 함께 검사합니다.

```powershell
dotnet run --project tests/desktop/Cerberus.Desktop.Smoke -- --verify-cross-model
```

실제 Atom2 재검증 전용 `--verify-atom164 <manifest>`는 #164 제공 DB의 고정 집계와
621개 UTC 이벤트 보존, 다섯 missing 경계, 원문 부재 처리 및 native WPF/WebView2를 검사합니다.
다른 사건 DB에 이 고정 집계 검사를 적용하지 마세요.

## 원문 위치와 새 Analysis 결과

- `--verify-origin-navigation`은 단독 CR이 있는 LF 기준 로그, 바이트 우선 선택, 앞뒤 페이지,
  SQLite INTEGER PRIMARY KEY 행 선택, CAMLinux 원본의 HEX 열기와 원본 불변을 검증합니다.
- 원문 위치는 바이트 범위가 있으면 그 위치를 우선합니다. LF 기준 줄 번호는 바이트 위치가 없을 때
  사용합니다. 파일 전체의 절대 페이지로 이동하므로 해당 위치 앞뒤를 탐색할 수 있습니다.
- `.bin`은 원래 바이트를 HEX로 엽니다. 플러그인이 복호화/변환한 줄 번호를 원본 텍스트 줄로 가장하지 않습니다.
- 궤적 위치 표본은 이벤트 유무와 별도로 그 표본의 source_record_id에서 실제 원본을 연결합니다.
  다른 이벤트를 선택했을 때 가까운 표본의 원본을 해당 이벤트의 원본으로 표시하지 않습니다.
- Analysis 스키마 5~8을 읽기 전용으로 지원하며 새 버전의 필수 테이블·열을 검사합니다.
  DB를 열면서 migration을 실행하지 않습니다. 미지원 버전이나 불완전 스키마는 거부합니다.
- 스키마 6 이상은 타임라인/연결도의 **관측·사건 근거**에서 상태 구간·RC·관측 흐름을,
  7 이상은 보고 측정값을, 8은 사건 평가를 페이지별로 확인합니다. 항목을 더블 클릭하면 원본,
  규칙 버전, 부족한 근거와 한계를 봅니다. 관측·후보·근거 부족을 실행 확정으로 승격하지 않습니다.
- 현재 호환 검증 엔진은 #153/#154/#159/#160 궤적 수정, #175 Windows 폴더 등록 수정,
  #170/#176/#180/#182 관측·평가 및 #168 DJI가 통합된 트리입니다. 미병합 엔진 PR을
  이 Desktop PR에서 병합하거나 완료 처리하지 않습니다. 각 엔진 PR의 승인과 병합은 별도입니다.
- Windows 폴더 등록에는 #175가 포함된 엔진을 사용하세요. 구형 로컬 스냅샷을 계속 참조하면
  UI만 업데이트해도 디렉터리 크기 오탐 수정이 적용되지 않습니다.

## 이슈 종료 판단

- #162: WPF 및 팀 결과 검증 기능과 HOVER/DJI 실행 경로를 구현·검증했습니다. PR #163 검토·병합 후 종료 대상입니다.
- #164: 타임라인 누락·원본 연결·집계·날짜·끊김 표시를 반영했습니다. Atom2 새 분석도 공개 플러그인 처리 경로에 연결했습니다.
  기존 폴더 입력과 폴더 안의 ZIP을 검증했습니다. 파일 직접 선택과 Atom2 추가 SD 입력은 #189에서 확장합니다.
- #169: LF/바이트 원문 위치, SQLite 행 선택, 앞뒤 페이지, 바이너리 HEX 열기, 독립 위치 표본의
  원본 연결과 확장 locator 표시를 수정했습니다. 원본 무변경 및 native WPF/WebView2 회귀 검사 후 PR #163 종료 대상입니다.
- #174: 엔진 PR #175로 이미 종료됐습니다. Desktop 실행 설정도 그 수정이 포함된 엔진을 가리켜야 합니다.
- #148/#152/#155/#156/#157/#158 및 #167/#171/#179/#181: 해당 엔진 PR의 검토·병합 상태로 판단합니다.
  로컬 통합 실행이나 Desktop의 소비 호환 검증만으로 이 엔진 이슈들을 종료하지 않습니다.
- 실제 Atom2 Common DB를 새 엔진 0.10.0 / 스키마 8로 재분석해 기존 60,570 기록·26 세션·644 이벤트·47 행동을
  유지하고 상태 구간 130개, RC 축 16개, 관측 흐름 1,103개, 사건 평가 30개를 확인했습니다. 보고 측정값은 0개이며
  부재를 새로 채우지 않습니다. 원본 Common DB 해시는 유지됐습니다.
- 스키마 6/7 호환은 원본 스키마 5 결과의 별도 사본에 엔진 migration을 적용한 구형 실행 결과로 확인했습니다.
  스키마 8은 새 엔진의 실제 재분석 결과이며, 읽기 전용 UI는 어느 버전에서도 migration을 실행하지 않습니다.
- Atom2 실제 원본 전체는 이번 환경에 없으므로 #169의 바이트/줄/SQLite와 이벤트 없는 위치 표본 문제는
  이슈의 조건을 재현하는 독립 합성 파일·DB 및 live WebView2로 확인했습니다. 실제 취득 DJI 자료의 정확성도 별도 검증 범위입니다.

## Atom2 / FIMI 새 사건 실행

- 기존 제조사·기종과 기체/Android/iOS 입력을 고른 후 작업 폴더에서 **사건 분석 시작**을 누릅니다.
  실제 증거 등록·SHA-256·탐지·플러그인 파싱/매핑/정규화·Common 적재·Analysis DB 생성과 검증 뒤 대시보드가 열립니다.
- Atom2는 `plugins.potensic_atom2.processing.process_input`을 입력별로 호출합니다. 이 공개 함수는
  작업 소유권과 스냅샷을 재확인하므로 선행 UI 탐지 후 내부에서 탐지를 다시 검증합니다. Common 적재는 한 번씩 수행합니다.
- FIMI는 `plugins.fimi_x8_se.pipeline.process_prepared_inputs`에 준비된 출처 전체를 함께 전달합니다.
  acquisition scope, Android/iOS 시각 오차 기준, 물리 근거와 관측 계약은 플러그인 기본 동작을 따릅니다.
  제조사·플랫폼만으로 UTC나 사건 행동을 새로 만들어 붙이지 않습니다. 현재 검증은 #173 플러그인과 스키마 8 엔진입니다.
- 두 공개 함수는 내부 단계별 실시간 progress 콜백이 없습니다. **파싱**에는 내부 매핑·정규화·Common 적재까지
  묶여 실행됨을 표시하며, 매핑/정규화/Common 단계는 함수 반환 후 완료 확인으로 보고합니다. 진행률을 추정하지 않습니다.
- 처리 실패, 미완료 탐지, 사용 가능한 타깃/기록 부재는 완료 결과로 열지 않습니다. 플러그인의 PARTIAL과
  정규화 실패·거부 수는 결과의 partial 표시로 전달합니다. 중지는 기존 엔진 프로세스 트리 취소 경로를 사용합니다.
- 엔진이 연 아카이브의 가상 내부 경로는 원본 폴더 경로와 다를 수 있습니다. 새 Desktop 실행은
  Evidence 파일 ID와 보존된 엔진 작업 파일을 연결하여 컨테이너 내부도 탐색합니다.
- `CERBERUS_ENGINE_CONFIG`를 설정하고 `python -m unittest discover -s tests/desktop -p test_desktop_manufacturers.py -v`로
  합성 원본의 Atom2 3출처·ZIP 포함 폴더, FIMI 3출처, 실패 처리와 입력 무변경을 검증합니다.
- `--engine-integration`은 `CERBERUS_TEST_MANUFACTURER`, `CERBERUS_TEST_MODEL`, `CERBERUS_TEST_SOURCE`와
  선택적 `CERBERUS_TEST_INPUTS`(aircraft/android/ios 경로의 JSON 객체)로 실제 WPF 시작 경로를 검증합니다.
  테스트의 합성 입력을 실제 취득 사건 전체의 분석 정확성 검증으로 해석하지 마세요.

## 파일 입력 및 Atom2 SD (#189, 명세 5.2)

- 기체/Android/iOS의 기존 폴더 버튼 옆 **파일 선택**으로 ZIP, TAR, TAR.GZ, IMG 또는 개별 파일을
  선택합니다. 외부에서 복호화해 제공한 파일도 선택할 수 있지만 실제 파서가 인식하는 구조여야 합니다.
  취소하면 이전 경로를 유지합니다. 확장자 필터는 제조사별 파서나 모든 이미지 파일시스템 지원을 보장하지 않습니다.
- `Potensic` → `ATOM 2`를 선택한 뒤에만 선택 사항인 **SD** 행이 나타납니다. 폴더/파일/해제와 전체 경로
  툴팁을 제공하며, SD만 선택해 시작해도 됩니다. 모델·제조사를 바꾸면 SD 선택을 지웁니다.
  DJI FlightRecord와 플랫폼별 키/IV 메모 입력은 기존 조건과 동작을 유지합니다.
- 공개 생성 DTO와 DB migration은 바꾸지 않습니다. 기존 private Desktop `sourceFolders` 객체는 호환을 위해
  이름을 유지하되 파일 경로도 받습니다. 선택적 `additionalInputs`에 다음 값을 추가합니다.

  ```json
  { "key": "aircraft-sd", "role": "aircraft", "path": "D:/case/sd.img", "acquisitionSource": "SD card" }
  ```

  `key`는 Desktop 탐색기 루트 구분이며 플랫폼 enum이 아닙니다. 같은 케이스에 엔진의 `open_inputs`를
  입력마다 호출하여 별도 UUID·Evidence DB·원본 URI를 보존합니다. 기체와 SD 결과를 같은 Common에 각각
  적재한 뒤 Analysis를 한 번 실행합니다. 동일 물리 경로의 중복 선택은 오류로 거부합니다.
- 플랫폼 선택은 `EvidenceInput.user_selected_platform` 참고 정보로만 전달합니다. `source_platform`을
  UI에서 강제하지 않으며 `sd` 플랫폼을 만들지 않습니다. 확인값 또는 NULL은 엔진 판정 결과를 따릅니다.
  `acquisition_source`는 기존 자유 텍스트 필드의 `SD card`이며 기존 SD 탐지 규칙으로 인식됩니다.
- UI는 파일을 자체 전개하지 않습니다. 목록·준비는 엔진의 iLEAPP FileSeeker 경로, 이미지 접근은 dfVFS 경로를
  사용합니다. 링크·내부 아카이브 순서·원본/작업 위치·전개 실패·미열거 이력과 형식/앱/펌웨어 버전 판정도
  엔진의 책임입니다. Desktop에서 이 값을 추정하거나 누락을 성공으로 바꾸지 않습니다.
- 탐색기는 엔진 Evidence 목록·부모 파일 ID로 압축·이미지 내부 계층을 구성합니다. 아래의 작업 사본
  보존 연결이 있는 실행은 내부 파일을 집계하고 열며, 없는 기존 결과는 물리 파일 탐색을 유지합니다.
- 손상 압축, 판독 불가 이미지, 공간 예산 초과 등은 엔진 오류를 로딩 화면에 전달합니다. 선택 가능과
  제조사별 처리 가능은 다릅니다. 특히 DJI Fly는 기존 공개 runner의 입력·키 요구사항을 따르며, iOS runner의
  폴더 전용 경로 등 엔진이 지원하지 않는 조합을 UI가 임의 해제하여 우회하지 않습니다.
- 합성 Atom2 입력으로 폴더, ZIP, TAR, TAR.GZ, 개별 SRT, dfVFS FAT12 이미지의 등록→탐지→Common→Analysis를
  검증합니다. SD 단독 폴더/이미지, 기체 ZIP+SD 이미지의 UUID/원본 URI/매체 정보/Common 파일 참조 분리를
  확인하며 한글·공백 경로와 입력 SHA-256 무변경을 검사합니다. 손상 ZIP/IMG·미인식 파일은 실패해야 합니다.
  다른 이미지 형식·실제 취득 자료 전체에 대한 보장은 별도 검증이 필요합니다.
- `python -m unittest discover -s tests/desktop -p test_desktop_inputs.py -v`는 private transport 검증입니다.
  `CERBERUS_ENGINE_CONFIG`를 설정한 뒤 `test_desktop_input_formats.py`로 위 실제 엔진 검증을 실행합니다.
  Native `--verify-input-intake`는 파일 선택/취소/SD 조건/집계/실제 WPF 레이아웃을 확인합니다.
  `--engine-integration`에 `CERBERUS_TEST_ATOM_SD`를 추가하면 실제 사건 시작 경로에도 SD를 전달합니다.

## 엔진 작업 사본과 내부 파일 탐색

- 탐지/파싱이 끝나고 각 Common 적재가 반환된 뒤, CaseSession이 임시 파일을 정리하기 전에
  `eng/desktop_evidence_browser.py`가 기존 작업 파일을 사건의 `desktop-evidence/` 아래 보존합니다.
  같은 볼륨의 하드 링크를 사용하고, 미지원 파일시스템은 같은 볼륨 이동으로 대체합니다. UI 또는
  Desktop 어댑터에서 압축·이미지를 다시 읽어 전개하거나 큰 파일을 중복 복사하지 않습니다.
- `desktop-evidence/index.sqlite3`는 private Desktop 색인입니다. Evidence DB의 입력 UUID·파일 UUID,
  원래 부모 관계·내부 경로·기록 순서와 실제 보존 파일을 연결합니다. 공개 DB/계약은 변경하지 않습니다.
  색인은 임시 파일로 완성한 뒤 원자적으로 게시합니다. 원본·Common·Analysis 데이터는 바꾸지 않습니다.
- ZIP/TAR 등의 컨테이너는 폴더처럼 열리고, 원본 컨테이너 바이트는 별도 파일로 남습니다.
  이미지의 볼륨/파일시스템 계층 역시 dfVFS가 등록한 Evidence 목록을 사용합니다. 동일 이름 멤버는
  파일 ID와 별도 표시 경로로 구분하며, 기체·Android·iOS·SD가 서로 덮어쓰지 않습니다.
- 탐색기의 SQLite 표/원문/HEX/미디어 보기와 사건 기록의 원문 이동은 같은 파일 ID 연결을 사용합니다.
  집계도 같은 색인의 내부 파일을 셉니다. 전개 실패·메타데이터 전용·작업 사본 부재는 상태로 표시하고,
  없는 바이트를 정상 원문으로 바꾸지 않습니다. 원문 링크는 실제 바이트가 있을 때만 활성화됩니다.
- 시간은 엔진 메타데이터의 명시적인 UTC/오프셋이 있는 값만 UTC로 표시합니다. ZIP 등에서 지역 시각만
  제공하면 `UTC 미확정`으로 보존합니다. 대량 목록을 표시할 때 모든 파일을 다시 해시하지 않습니다.
- 기존 Desktop 결과에 색인이 없고 파일 입력이 등록되어 있으면, 결과 열기에서 엔진 `restore_input`으로
  등록된 작업 사본을 한 번 복원하고 위 색인을 만듭니다. 탐지·파싱·Common/Analysis 생성은 다시 하지 않습니다.
  이전 임시 사본이 정리된 경우에만 엔진이 기존 등록/해시 기준으로 원본을 다시 읽습니다. 원본 매체와
  호환 엔진 설정이 필요합니다. 복원은 별도 사건·Evidence DB 사본에서 수행하고, 보존된 작업 파일과
  private 색인만 원래 사건에 추가합니다. 기존 Evidence/Common/Analysis DB는 수정하지 않습니다.
- 작업 사본은 결과와 함께 보관하므로 사건 폴더의 용량에 포함됩니다. 색인만 다른 PC로 옮기면 바이트가
  따라오지 않습니다. 기존 외부 DB-only 결과는 원래의 Evidence/원본 연결 정책을 유지합니다.
- `test_desktop_evidence_browser.py`는 사본 보존·비 NTFS 이동·출처 분리·경로 이탈 거부를 검사합니다.
  실제 엔진 형식 검사는 `test_desktop_input_formats.py`에서 엔진 종료 후 내부 파일 보존도 확인합니다.
  `--verify-engine-browser <desktop-result.json>`는 합성 ZIP 내부 `preview.sqlite3`/SRT와 SD 이미지 MP4의
  실제 WPF 열기·표 표시·원문·HEX·Common 파일 ID 이동과 DB 해시 무변경을 확인하는 선택적 검증입니다.

### #190 완료 기준과 검증

- 목록은 Evidence `file_entry`의 입력/파일 UUID와 `parent_file_id`를 사용하며, 내용은 엔진이 만든
  작업 사본을 사용합니다. 컨테이너 자체는 `원본_파일명`으로 구분하고 내부 멤버는 원래 계층 아래 표시합니다.
- 중첩 ZIP → TAR → CPIO의 내부 경로와 실제 바이트를 엔진 통합 검사로 대조합니다. 이미지의
  `volume-0001/…` 계층을 보존하며, 표/원문/HEX 및 기존 원문 위치 선택을 같은 뷰어에서 검사합니다.
- 기체 ZIP, Android ZIP, iOS TAR, SD `.dd.001`을 함께 넣는 네 출처 구성은 합성 원본으로 검사합니다.
  이슈에 기재된 60,570건의 팀원 취득 자료를 이 검증에서 재사용했다고 주장하지 않습니다.
- 과거 결과 복원 검사는 엔진 작업 사본이 정리된 상황을 재현하고 원래 모든 Evidence/Common/Analysis DB와
  입력 컨테이너의 SHA-256을 전후 비교합니다. 새 사본의 복원 이력만 변경되며 원래 DB는 보존됩니다.
- 이슈 범위는 내부 탐색·원문 연결입니다. 같은 팀원 자료의 이전 5분 실행과 현재 시간을 비교하려면
  해당 실행의 입력 구성·로그가 별도로 필요합니다.
