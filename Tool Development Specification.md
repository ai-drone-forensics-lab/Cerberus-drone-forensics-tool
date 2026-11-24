
## 1. 개요 및 문서 기준

본 문서는 기체·Android·iOS 추출본 등록부터 파싱, 공통항목 매핑, 정규화, Common DB 적재까지의 흐름과 분석 결과의 저장 구조를 설명한다. 아직 분석 엔진의 단계별 수행 조건과 알고리즘은 엔진 설계가 확정되지 않아 추가하지 않았다.

참조한 글은 아래 표에 정리되어있다.

| 원본 | 통합 범위 |
| --- | --- |
| A 입력·증거 및 개발 환경 | Evidence DB, 저장소 구조, Git 규칙 |
| B 탐지·파서 | Hover 샘플, 입력·탐지 기준, 플러그인 선택, 제조사별 파싱·매핑, 오류 |
| C 공통 데이터 | Common DB, JSONL과 DB 대응, 공통 검증·정규화 |
| D 분석·출력 | Analysis DB와 통합 ERD |
| 파싱 단계 1~12 | 입력·대상·실행·반환·저장의 설계 항목 |

**테이블·컬럼·키·제약에 관한 내용이 다른 절이나 예시와 충돌하면 4절의 채택 스키마를 따른다.**

최종 JSONL을 Common 적재기의 입력으로 사용한다는 통합 결정은 8·9절에 동일하게 적용한다.

파싱단계의 1~4번은 5절(기준 입력, 탐지, 플러그인 선택), 5·6·10번은 6절(파서 실행, 상태, 산출물 보존), 7·9번은 4절(DB 스키마)에 연결한다. 8번의 추출 필드와 반환 형식은 7·8절(플러그인)에서, 11·12번의 플러그인 규칙과 전달·적재는 7~9절(플러그인 및 정규화 값 Commom DB 적재)에서 각각 정리한다.

## 2. 디렉터리 구조 및 Git 규칙

### 2.1 목표 디렉터리 구조

```
cerberus-drone-forensics/
├─ src/                                  # .NET/WPF 영역. 궤적 탭 관련해서 무거워지면 추가
│  ├─ Cerberus.Desktop/                  # XAML, ViewModel, UI 상태
│  ├─ Cerberus.EngineClient/             # Python 실행·API 통신·상태 polling
│  └─ Cerberus.Contracts/                # 계약에서 생성한 C# DTO
│
├─ engine/                               # Python 엔진
│  ├─ pyproject.toml
│  ├─ uv.lock
│  ├─ .python-version
│  ├─ src/cerberus_engine/
│  │  ├─ api/                            # HTTP API, handshake, health
│  │  ├─ jobs/                           # 작업 상태·취소·재시도·복구
│  │  ├─ cases/                          # 사건 생성, 열기
│  │  ├─ evidence/                       # 입력 등록, 파일 목록, hash
│  │  ├─ workspaces/                     # 작업 사본 생성·정리
│  │  ├─ detection/                      # 제조사·형식·프로필 탐지
│  │  ├─ parsing/
│  │  │  ├─ runner/                      # ParsingTarget 실행
│  │  │  └─ readers/                     # SQLite/JSON/XML/plist/CSV/binary
│  │  ├─ mapping/                        # ② 공통 항목·분석 키 매핑
│  │  ├─ normalization/                  # ③ 시간·좌표·단위 정규화
│  │  ├─ analysis/
│  │  ├─ persistence/                    # Evidence/Common/Analysis DB
│  │  ├─ artifacts_store/                # 대형 결과·보고서
│  │  └─ plugin_runtime/                 # 로더, 검증, 플러그인 실행
│  └─ tests/
│     ├─ unit/
│     └─ integration/
│
├─ plugins/
│  ├─ hover_x1_pro/
│  ├─ potensic_atom2/
│  ├─ dji_neo/
│  ├─ dji_mavic_air2/
│  └─ fimi_x8_se/
│
├─ contracts/                            # WPF와 python 엔진이 참조하는 데이터 전송 기준
│  ├─ engine/v1/
│  │  ├─ openapi.yaml
│  │  ├─ schemas/
│  │  ├─ errors/
│  │  └─ examples/
│  └─ plugin/v1/
│     ├─ manifest.schema.json
│     ├─ parsing-target.schema.json
│     └─ output.schema.json
│
├─ database/
│  ├─ evidence/migrations/
│  ├─ common/migrations/
│  └─ analysis/migrations/
│
├─ tests/
│  ├─ contract/                          # C# DTO ↔ Python 모델 호환
│  └─ e2e/                               # WPF Client → Engine → DB까지의 전체 흐름 검사
│
├─ docs/
│  ├─ architecture/
│  ├─ contracts/
│  ├─ database/
│  └─ decisions/
│
├─ eng/                                  # 전체 build/test/package 명령
├─ .local/
|    ├─ workspace/                         # Git 제외
|  ├─ artifacts/                         # Git 제외
|  └─ CERBERUS_DATA/                     # Git 제외
├─ Cerberus.slnx
├─ global.json
└─ README.md
```

WPF와 Python 엔진을 나누는 목표 배치다. 탐지 결과를 받아 처리하는 공통 실행 흐름과 리더는 엔진에서 공유한다. 특정 제조사·형식의 판정 조건과 읽기·매핑 규칙은 해당 플러그인에 둔다.

### 2.2 브랜치·이슈·커밋·PR

- `main`은 빌드 가능한 상태로 유지한다. 변경은 작업 브랜치와 PR을 거쳐 반영하며 `main`에서 직접 푸시하거나 강제 푸시하지 않는다.
- 작업 브랜치는 최신 `main`에서 `<종류>/<이슈 번호>-<작업명>`으로 생성한다. 종류에는 다음과 같다
    
    ```
    feat/       일반 기능
    plugin/     제조사·기종 플러그인
    fix/        버그 수정
    refactor/   기능 변경 없는 구조 개선
    test/       테스트 추가
    docs/       문서 작업
    chore/      설정·빌드·CI 작업
    ```
    
    - 예시 : `plugin/42-dji-neo-flight-log`

브랜치는 반드시 최신 `main`에서 생성한다.

```bash
git switch main
git pull origin main
git switch -c plugin/42-dji-neo-flight-log
```

#### 2.2.1 이슈 작성 규칙

코드를 작성하기 전에 반드시 이슈를 하나 생성합니다. 오타 수정은 예외로 둘 수 있습니다.

모든 이슈에는 다음 내용을 작성합니다.

```
## 작업 목적
왜 필요한 작업인지 작성한다.

## 작업 범위
- 구현할 내용
- 수정할 디렉터리와 파일

## 완료 조건
- [ ] 구현 완료
- [ ] 테스트 작성
- [ ] 기존 테스트 통과
- [ ] 문서 또는 명세 반영

## 영향 범위
- [ ] Desktop
- [ ] Engine
- [ ] Contracts
- [ ] Database
- [ ] Plugin
- [ ] 기존 API 또는 스키마 변경
```

플러그인 이슈에는 다음 항목도 넣습니다.

- 대상 제조사와 기종
- 입력 파일 종류
- ParsingTarget
- 예상 출력 필드
- 테스트 fixture와 해시
- Contract 변경 여부

#### 2.2.2 커밋 규칙

<종류>(<영역>): <변경 내용>

예시:

```
feat(engine): 작업 취소 API 추가
feat(dji-neo): 비행 로그 파서 구현
fix(desktop): 엔진 연결 실패 처리
test(fimi-x8): 파싱 결과 테스트 추가
docs: Git 브랜치 규칙 작성
chore: Python 개발 환경 설정
```

#### 2.2.3 Pull Request 규칙

- 하나의 PR은 가급적 하나의 이슈만 처리한다.
- PR 제목도 커밋 형식을 따른다.
- 작업 중이라면 Draft PR을 먼저 열어도 된다.
- PR 본문에 `Closes #이슈번호`를 작성한다. → 이거 작성하면 연결된 이슈가 자동으로 닫힘!!
- 최소 1명의 승인을 받아야 한다.
- 작성자는 자신의 PR을 승인하지 않는다.
- 테스트가 실패한 PR은 병합하지 않는다.
- 리뷰 의견이 모두 해결된 뒤 Squash merge로 병합한다.

#### 2.2.4 병합 충돌 해결 규칙

PR에서 작업 브랜치와 `main` 브랜치 사이에 충돌이 발생하면 PR 작성자가 자신의 작업 브랜치에서 충돌을 해결한다. `main` 브랜치에서 직접 수정하거나 충돌 해결 커밋을 작성하지 않는다.

작업 브랜치에 최신 `main`을 반영할 때는 `merge` 방식을 사용하며, `rebase`는 사용하지 않는다. 최종 PR 병합은 GitHub의 `Squash and merge` 방식으로 진행한다.

#### 충돌 해결 절차

먼저 원격 저장소의 최신 정보를 가져온다.

```
git fetch origin
```

PR에 사용한 작업 브랜치로 이동한다.

```
git switch <작업-브랜치>
```

최신 `main`을 작업 브랜치에 병합한다.

```
git merge origin/main
```

충돌이 발생하면 다음 명령으로 충돌 파일을 확인한다.

```
git status
```

충돌 파일에는 다음과 같은 표시가 생성된다.

```
<<<<<<< HEAD
작업 브랜치의 내용
=======
main 브랜치의 내용
>>>>>>> origin/main
```

PR 작성자는 양쪽 변경 목적을 확인한 뒤 필요한 내용을 합치고, `<<<<<<<`, `=======`, `>>>>>>>` 표시를 모두 제거한다. 한쪽 내용을 기계적으로 선택하거나 다른 사람의 변경을 임의로 삭제하지 않는다.

수정한 파일을 스테이징하고 merge commit을 생성한다.

```
git add <해결한 파일>
git commit
```

충돌 해결 결과를 원격 작업 브랜치에 반영한다.

```
git push origin <작업-브랜치>
```

Contract, DB migration, 원본 해시 및 추적 정보처럼 공통 동작에 영향을 주는 충돌은 PR 작성자가 단독으로 결정하지 않고 관련 영역 담당자와 함께 해결한다.

#### 금지 사항

- `main` 브랜치에서 직접 충돌 해결
- 충돌 해결을 위한 `rebase` 사용
- `git push --force` 또는 `git push --force-with-lease` 사용
- 확인 없이 전체 파일에 `ours` 또는 `theirs` 적용
- 다른 작업자의 변경 사항 임의 삭제
- 이미 병합된 DB migration 수정 또는 삭제
- 생성된 DTO와 lock 파일을 원본 명세 확인 없이 수동 병합

모든 충돌과 테스트가 해결되면 GitHub에서 `Squash and merge` 방식으로 PR을 병합하고 작업 브랜치를 삭제한다.

### 2.3 실행 환경과 실행 방법

#### 2.3.1 요구 환경

| 항목 | 결정 |
| --- | --- |
| 통신 방식 | HTTP/1.1 REST API |
| 네트워크 범위 | `127.0.0.1` loopback 전용 |
| Python 서버 | FastAPI + Uvicorn |
| WPF 클라이언트 | `HttpClient` |
| 데이터 형식 | UTF-8 JSON |
| API 버전 | `/api/v1` |
| 계약 명세 | OpenAPI 3.1 |
| 대형 데이터 | API에 직접 포함하지 않고 artifact로 관리 |
| DB 접근 | Python 엔진만 접근 |
| 인증 | 엔진 실행마다 생성하는 임시 세션 토큰 |

#### 2.3.2 연결 구조 및 엔진 실행상태 절차

```
Cerberus.Desktop
        │
        ▼
IEngineClient
        │
        ▼
Cerberus.EngineClient
        │ HTTP/JSON
        ▼
127.0.0.1:<동적 포트>
        │
        ▼
Python FastAPI
        │
        ├─ Job Manager
        ├─ Detection
        ├─ Parsing
        ├─ Normalization
        ├─ Analysis
        └─ Database

1. WPF가 Python 엔진 프로세스를 실행한다.
2. Python 엔진은 127.0.0.1의 사용 가능한 포트에 바인딩한다.
3. Python 엔진은 준비 완료 정보를 표준 출력으로 전달한다.
4. EngineClient가 handshake API를 호출한다.
5. API와 Contract 버전이 호환되는지 확인한다.
6. 호환되면 UI를 활성화한다.
7. WPF 종료 시 진행 중인 작업을 정리하고 엔진을 종료한다.
```

## 3. 전체 처리 흐름

- 흐름도
    
    ```mermaid
    flowchart TB
        subgraph NET["WPF / .NET 프로세스"]
            VM["ViewModel"]
            IF["IEngineClient"]
            PM["EngineProcessManager"]
            HTTP["EngineApiClient"]
            POLL["JobPoller"]
            DTO["Cerberus.Contracts DTO"]
        end
    
        subgraph SPEC["언어 중립 계약"]
            OPENAPI["contracts/engine/v1/openapi.yaml"]
        end
    
        subgraph PY["Python 프로세스"]
            API["FastAPI Routes"]
            JOB["JobService"]
            DB1[("Evidence")]
            PIPE["Parsing → mapping → Normalization"]
            DB2[("Common")]
              ENGINE["ENGINE"]
            DB3[("Analysis")]
    
        end
    
        VM --> IF
        IF --> PM
        IF --> HTTP
        HTTP --> POLL
        HTTP --- DTO
    
        OPENAPI -. "C# DTO 생성" .-> DTO
        OPENAPI -. "Python API 검증" .-> API
    
        PM -->|"Python 프로세스 실행"| API
        HTTP -->|"HTTP + JSON\n127.0.0.1"| API
        API --> JOB
        JOB --> DB1
        DB1 --> PIPE
        PIPE --> DB2
        DB2 --> ENGINE
        ENGINE --> DB3
    ```
    

```
기체·Android·iOS 추출본 등록
  → 증거별 Evidence DB 및 원본 파일 목록 기록
  → 탐지, 프로필 결정, 파싱 대상 준비
  → 파싱 대상 하나의 실행 시도
  → ParsedRecord를 메모리로 매퍼에 전달
  → 매핑 후 첫 데이터 JSONL 생성
  → 필요한 값만 정규화하고 최종 JSONL 확정
  → 최종 JSONL을 읽어 공용 Common DB에 적재
  → 선택한 증거의 Common 실행을 분석하고 Analysis DB에 결과 저장
```

| 단계 | 담당 모듈과 책임 |
| --- | --- |
| 등록과 탐지 | Evidence 등록부가 입력과 파일 목록을 기록하고, 탐지부가 판정 근거와 선택한 대상을 연결한다. |
| 파싱 | 실행기가 준비 대상을 읽어 플러그인을 호출한다. 공통 리더가 자료의 기본 구조를 읽고, 플러그인이 원본 기록과 필드의 의미를 해석한다. |
| 매핑 | 제조사별 규칙으로 원본 필드를 공통 항목과 분석 키에 대응시킨다. 파싱 원형과 매핑 결과를 첫 데이터 JSONL에 보존한다. |
| 정규화와 적재 | 정규화 모듈이 필요한 관측만 변환한다. 적재기는 확정한 최종 JSONL을 읽어 4·9절의 기준으로 Common DB에 저장한다. |
| 분석과 조회 | 엔진이 선택한 Common 실행을 읽고 결과를 Analysis DB에 저장한다. 분석 결과와 보고서는 해당 `analysis_run_id`에 연결한다. |

하나의 처리 요청에는 하나의 증거를 사용한다. 공용 Common DB는 증거별 실행을 각각 저장하고, 분석에서는 선택한 증거에 속한 실행을 사용한다.

## 4. DB 스키마 및 통합 ERD

### 4.1 DB 구성과 명칭

- 등록된 증거(기체/Android/ios) 하나마다 Evidence DB 하나를 두고, 해당 DB에는 `input_source` 한 행을 둔다.
- 기체·Android·iOS 추출본은 각각 독립된 증거다. 같은 사건에 속한 증거 DB들은 `case_id`로 연결한다. Common DB에는 각 증거의 결과를 출처 참조와 함께 저장한다.
- 공통 적재 실행은 `common_run.common_run_id`, 분석 실행은 `analysis_run.analysis_run_id`, 이전 분석 실행 참조는 `previous_analysis_run_id`를 사용한다.

### 4.2 Evidence DB

Evidence DB 

파싱 단계(1~12) 

| 테이블 | 역할과 주요 참조 |
| --- | --- |
| `investigation_case` | 사건 번호, 이름, 저장 위치와 이력의 기준. `case_id`로 같은 사건을 식별한다. |
| `input_source` | 등록한 입력 자료 한 개. `input_source_id`를 사용하며, `source_kind`는 폴더·이미지·아카이브·파일 등 입력 형태를, `source_platform`은 확인한 출처 플랫폼을 나타낸다. |
| `file_entry` | 입력에 들어 있는 파일·디렉터리·하위 항목. `file_entry_id`, `logical_path`, `vfs_path_spec`, 접근 상태와 파일 해시로 원본을 추적한다. |
| `file_relation` | 대표 파일과 동반 파일 등 Evidence 파일 간 관계. |
| `parsing_target` | 채택한 프로필과 파싱할 파일 묶음의 근거. `target_id`로 식별한다. |
| `target_file` | 대상에 속한 파일, 역할과 필수 여부. `target_id`와 `file_entry_id`를 참조하며 `content_hash_snapshot`을 보존한다. |
| `parse_run` | **대상 하나의 실행 시도 한 건**. `parse_run_id`가 시도를, `target_id`가 대상을 가리킨다. 동일 대상의 재시도는 `attempt_number`로 구분하며 `parse_status`로 상태를 남긴다. |
| `audit_event` | 증거 취급과 중요 상태 변경 이력. 관련 파일·대상·파싱 실행을 연결하고 판정 근거와 사유를 남긴다. |
- 입력 자체의 해시는 `input_source.source_sha256`에, 개별 파일의 해시와 상태는 `file_entry.sha256`과 `hash_status`에, 대상에 포함할 때 확인한 해시는 `target_file.content_hash_snapshot`에 기록한다.
- 파일시스템 폴더 입력의 `source_sha256`은 NULL로 두고 그 안의 파일 해시를 기록한다.

### 4.3 Common DB

COMMON DB 

JSONL과 COMMON DB 대응표 

| 테이블 | 역할 |
| --- | --- |
| `common_run` | 매핑·정규화·적재 실행, 적용 규칙 버전, 사용한 입력과 파일의 출처를 관리한다. |
| `source_record` | 원본 기록의 위치·순서·부모 관계와 입력·파일 참조를 관리한다. |
| `value_basis` | 시각 기준, 좌표계, 로컬 원점과 높이 기준 등 값을 해석할 실제 기준을 관리한다. |
| `aircraft` | 확인된 기체 식별 정보와 관측. |
| `device` | 확인된 단말 식별 정보와 관측. |
| `time_position` | 시각·경과시간·위경도·로컬 위치·높이와 그 해석 기준. |
| `behavior` | 비행 상태, 자세, 속도, 추적, 경고 등의 관측. |
| `control` | 제어·요청·응답 및 관련 역할과 관측. |
| `media` | 촬영물 식별·위치 및 시작·종료 시각 관측. |
| `app_info` | 앱 식별과 버전, 관측된 계정 정보. |
| `analysis_input` | 등록된 분석 키 가운데 해당 정의를 충족한 최종 값. |
- `common_run.source_input_ref`는 Evidence의 `input_source_id`를, `common_run.source_parse_run_id`는 해당 증거의 선택된 `parse_run_id`를 논리 참조한다.
- 같은 원본 기록에서 나온 여러 유형의 결과는 동일한 `source_record_id`로 추적하며, 결과 행의 `evidence_file_id`는 그 기록의 `source_file_ref`를 따른다.

### 4.4 Analysis DB

Anlaysisresult DB 

| 테이블 | 역할 |
| --- | --- |
| `analysis_run` | 분석 실행 한 건. `scope`에 읽은 Common 실행과 분석 범위를, `common_db_sha256`에 실제 읽은 Common DB의 해시를 기록한다. `previous_analysis_run_id`로 재분석 이력을 연결한다. |
| `time_basis` | 분석에서 사용한 시각 보정 기준. `evidence_file_id`로 해당 Evidence 파일을 참조한다. |
| `norm_record` | Common 기록을 바탕으로 분석한 시각·위치·품질·회차 정보. `source_record_id`로 Common 기록을 참조한다. |
| `flight_session` | 원천별 비행 회차와 경계·이륙·착륙 근거. |
| `session_link` | 서로 다른 원천의 회차를 연결할 때 쓰는 관계와 근거. |
| `event` | 사건과 동작에서의 역할·순서 및 해당 기록. |
| `action` | 동작, 제어 주체 판정, 판정 근거와 실행 구간. |
| `identity` | 원본 근거에 연결한 식별값, 대조용 해시 및 표시값. |
- D의 속성표에서 `analysis_run`의 실행 ID는 INTEGER이며 분석 상태는 `running`, `done`, `failed`, `cancelled`를 사용한다.
- `norm_record`의 PK는 `record_id`이고 분석 실행과 `source_record_id` 조합으로 같은 실행 안의 원본 기록을 구분한다.

### 4.5 통합 ERD와 DB 간 논리 참조

```mermaid
flowchart LR
    EI["Evidence · input_source"]
    EF["Evidence · file_entry"]
    ET["Evidence · parsing_target"]
    EP["Evidence · parse_run"]
    CR["Common · common_run"]
    SR["Common · source_record"]
    AR["Analysis · analysis_run"]
    TB["Analysis · time_basis"]
    NR["Analysis · norm_record"]
    ET -->|"target_id"| EP
    EI -. "source_input_ref" .-> CR
    EI -. "source_input_ref" .-> SR
    EP -. "source_parse_run_id" .-> CR
    EF -. "source_file_ref" .-> SR
    EF -. "evidence_file_id" .-> TB
    CR -. "scope의 Common 실행 ID" .-> AR
    SR -. "source_record_id" .-> NR
```

- 참조 대상에서 그 값을 기록하는 테이블 순으로 흐름이 이어진다(화살표 표시). 실선은 같은 DB 안의 FK, 점선은 다른 DB의 값을 가리키는 논리 참조다.
- 분석 결과에서 원본에 접근할 때는 `norm_record.source_record_id`로 Common의 `source_record`를 찾는다. `source_input_ref`로 해당 증거의 Evidence DB를 찾고, 그 DB에서 `source_file_ref`에 대응하는 `file_entry`를 찾는다. 파일 안의 레코드 위치는 `record_locator`로 확인한다.

## 5. 기준 입력·탐지·플러그인 선택

제조사별 탐지 조건표 

### 5.1 기준 입력과 샘플

기체 추출본, Android 추출 폴더, iOS 앱 컨테이너 아카이브는 각각 해당 플랫폼의 기준 입력으로 정리한다. 각 샘플에는 입력 형태, 파일 목록과 상대 위치, 확인한 해시, 대표 파일과 동반 파일, 해당 입력에서 확인할 준비 상태를 함께 기록한다. 

| 샘플 | 확인 항목 |
| --- | --- |
| 정상 입력 | 전체 목록 등록, 후보 식별, 프로필 선택, 준비된 대상 전달 |
| 동반 파일이 빠진 입력 | 필수·선택 여부, 실제 접근·검색 범위, 대상 준비 상태와 사유 |
| 손상되었거나 지원 범위 밖인 입력 | 판독 실패, 형식 확인 여부, 버전 지원 여부와 근거 |
| 같은 입력의 재실행 | 입력과 파일 출처 유지, 대상별 실행 시도 구분, 보존한 산출물 재사용 |

### 5.2 입력 열기와 형식·버전 확인

입력은 파일시스템 `폴더`, `img`, `zip`, `tar`, `tar.gz`, 개별 파일을 지원 대상으로 정리한다. 폴더·지원 아카이브의 목록과 준비에는 iLEAPP FileSeeker를, 이미지의 볼륨·파티션·파일시스템 접근에는 dfVFS를 사용한다. 개별 파일에는 외부 복호화를 거쳐 제공한 파일도 포함할 수 있다.

판독할 수 있는 범위의 파일·디렉터리·링크 목록을 먼저 확보한 후 일반 파일은 원문의 기준에 따라 작업 공간에 전개하고, 원본 위치와 작업 위치를 연결한다. 링크는 위치를 기록한다. 지원하는 내부 아카이브는 원본을 보존하면서 내부 계층·멤버 순서와 전개 경로를 함께 관리한다. 미열거 범위, 중복 경로, 전개 실패는 사유와 함께 Evidence 이력에서 추적한다.

등록부는 확장자·일반 헤더·기본 구조를 확인한다. 제조사별 탐지에서는 실제 테이블·키·레코드 또는 프레임 구조에 근거해 아티팩트 종류, 전용 형식과 버전을 판정한다. 파일 형식 버전과 앱·펌웨어 버전은 구분한다. 사용자가 선택한 플랫폼은 탐지의 참고 정보로 사용하며, 근거를 확인한 값은 `source_platform`에 기록한다. 확인할 수 없는 플랫폼은 현재 통합 기준에 따라 NULL로 보존한다.

### 5.3 탐지와 플러그인 선택 조건표

알려진 경로와 부모 구조(S1), 다른 위치의 이름과 패턴(S2), 실제 형식과 구조(S3)를 근거로 후보를 좁힌다. 후보의 수집·접근 상태, 보호·외부 처리 여부, 실제 형식·지원 범위를 확인한 뒤 프로필과 대표·동반 파일을 결정한다.

| 조건표 항목 | 기록할 내용 |
| --- | --- |
| 자료와 후보 조건 | 플랫폼·기종, 대표 경로와 이름, 부모 구조 또는 패턴 |
| 형식 확인 근거 | 일반 형식, 아티팩트, 실제 테이블·키·프레임과 버전 |
| 수집과 접근 상태 | 열거·판독 범위, 보호 여부, 외부 복호화·전처리 필요 여부 |
| 프로필 선택 | 프로필, 적용 조건과 판단 근거 |
| 파일 구성 | 대표 파일, 필요한 동반 파일, 역할과 필수·선택 구분 |
| 준비 상태와 사유 | 실행 가능 여부, 접근 실패, 후보가 모호하거나 필수 파일이 없어 보류한 근거 |

탐지 결과, 준비 조건과 파일 관계의 상세 기록 위치는 4절을 따른다. 조사 범위 설명에 필요한 판정과 미열거·접근 불가 사유는 관련 Evidence 이벤트에서 추적할 수 있게 한다.

### 5.4 파싱 대상과 `ParsingTarget`

함께 읽어야 할 대표·동반 파일과 읽기 규칙을 하나의 대상에 연결한다. 실행기는 `parsing_target`과 `target_file`을 조회해 입력 출처, 파일 참조, 원본 위치와 작업 경로, 역할·확보 상태, 형식·버전, 선택한 프로필을 가진 `ParsingTarget`을 구성한다. 실행 전에 현재 접근 상태와 필수 파일의 `content_hash_snapshot` 일치를 대조하고, 준비 조건을 충족한 대상을 실행한다. 파싱 단계 1~12의 4번

## 6. 파서 실행·상태·산출물 보존

참조 · 파싱 단계 1~12의 1·4·5·6·10번과 JSONL 재실행 규칙

### 6.1 실행기, 공통 리더와 플러그인

1. 실행기는 준비된 대상과 구성 파일을 조회해 `ParsingTarget`을 만든다.
2. 대상의 접근 상태와 필수 파일 해시를 대조하고 해당 플러그인과 리더를 선택한다.
3. 원본 파싱을 실제로 시작하는 대상의 실행 시도를 기록한다.
4. 공통 리더가 SQLite, JSON, XML, plist, CSV, 텍스트, 바이너리의 기본 구조와 위치를 읽는다. 플러그인은 제조사별 조건으로 기록의 의미와 필드를 해석한다.
5. 플러그인은 원본 기록을 한 건씩 `ParsedRecord`로 반환한다. 매퍼로의 전달과 결과 파일 확정은 8절을 따른다.
6. 시도가 끝나면 실행 상태·처리 건수·종료 시각과 확인된 오류를 기록한다.

이 순서는 대상 실행의 공통 절차다. 파일 형식별 읽기와 제조사별 판정 기준은 5·7절, 입출력 계약은 8절을 따른다. 

### 6.2 작업공간 관리

입력 원본, 사건 저장 공간, 임시 작업 공간을 구분한다. 작업 사본과 추출물에는 원본을 다시 찾을 수 있는 위치·해시를 연결한다. 종료 시 열린 리더와 연결을 정리하고 임시 파일은 원문의 기준에 따라 정리한다. 확정된 산출물과 작업·오류 이력은 사건 저장 공간에 보존한다.

원본에서 다시 판독해야 할 때는 입력의 동일성을 확인한 뒤 작업 파일을 준비한다. 이미지의 판독 불가 영역과 탐지 후보가 없는 경우를 구분하고 판독 불가 범위를 기록한다. 

### 6.3 대상별 실행의 상태와 실제 출처

준비된 대상의 실제 파싱 시작 시 새 `parse_run_id`를 부여한다. 같은 대상을 재시도할 때는 새 실행 행을 기록하고 `target_id`와 `attempt_number`로 이력을 조회한다. 파싱단계 1~12의 실행 요약에 따라 원본 파싱을 `RUNNING`에서 시작하고 `SUCCEEDED`, `FAILED`, `CANCELLED`, `INTERRUPTED` 중 해당 상태로 종료한다. 정상 범위에 기록이 0건인 경우와 범위를 끝내지 못한 경우를 구분한다. 원문의 부분 추출 실패 기준에 따라 `FAILED`와 대표 오류, 실제 건수와 누락 범위를 보존한다.

전체 요청을 조회하는 작업 ID와 대상별 `parse_run_id`는 구분한다. 공통 적재 실행은 최종 JSONL에 실제로 연결된 파싱 시도를 4절의 `source_parse_run_id`로 추적한다. 

### 6.4 보존·재사용·재실행

- 같은 대표·동반 파일 구성과 내용, 규칙·버전·설정으로 성공한 결과는 원문의 기준에 따라 재사용한다. 파일이나 규칙이 바뀌면 영향받는 범위를 다시 처리한다.
- 실패·취소·중단한 시도 및 부분 결과는 이력과 사유를 보존한다. 다시 실행한 단계에는 새 실행 ID를 적용하고, 재사용한 실행은 기존 ID로 연결한다.
- 쓰는 중인 JSONL과 완료된 산출물을 구분한다. 매니페스트에서 실제 선택한 실행, 출력 위치·건수·해시를 확인하고 확정 범위를 넘겨 처리한다. 미확정 부분은 원문의 복구 기준에 따라 처리한다.
- 파싱 규칙 변경은 원본부터, 매핑 규칙 변경은 필요한 원형이 보존된 `parsed_snapshot`부터, 정규화 규칙 변경은 보존한 매핑 관측부터 다시 처리한다. 이전 파서가 새 매핑에 필요한 필드를 읽지 않았다면 원본 파싱부터 시작한다.

## 7. 원본 파싱·공통항목 매핑·정규화 규칙

### 7.1 제조사별 원본 파싱 규칙

B 

제조사별 파싱 규칙은 읽을 테이블·열 또는 객체 경로, 기록 경계, 바이너리 프레임·오프셋, 자료형, 기록의 역할과 사유를 판별하는 조건을 정의한다. 파서는 원본 기록의 위치·순서와 추출한 값, 필요한 부모 관계, 읽기 상태를 `ParsedRecord`로 반환한다. 원본 필드의 위치나 의미를 다시 판단해야 하면 제조사별 파싱 규칙에서 확인한다. 파싱 단계 1~12의 8·11·12번

### 7.2 제조사별 공통 항목·분석 키 매핑

B 

제조사별 매핑표에서 원본 필드를 공통 항목 또는 등록된 분석 키에 대응시킨다. 매핑 관측에 원본값과 자료형, 사용한 원본 필드, 적용 근거와 역할을 연결한다. 매핑 단계의 관측은 파싱 때 읽은 값과 자료형을 보존한다. 관측값의 환산은 7.3~7.5절의 기준을 따른다.

같은 이름의 관측이 여러 개면 원본 기록 위치와 역할을 남긴다. 확인된 `0`, `false`, 빈 문자열, 명시적 NULL, 미기록, 읽기 실패와 미매핑을 구분한다. 파싱과 매핑 진단은 8·10절의 형식에 따라 원본 위치와 함께 보존한다. 파싱 단계 1~12의 플러그인 구성과 JSONL 설명

### 7.3 공통 검증과 정규화 대상

정규화 규칙 정리(플러그인 3번) 

입력 JSONL의 구조·자료형·필수 항목·참조·값 상태를 먼저 검증한다. C가 정한 최종 자료형·의미·단위·기준을 충족하는 값은 변환 없이 최종 결과 필드에 채운다. 변환이 필요한 관측만 적용한 규칙과 근거를 확인해 정규화 결과를 추가한다.

필요한 단위·시계 기준·좌표계·높이 기준을 확인할 수 없는 경우에는 파싱 원형과 확인한 사유를 유지한다. 다른 독립 관측은 각각의 판단을 보존한다. Common 적재 시 사용할 최종값 및 품질 정보는 9절을 따른다. 

### 7.4 공통 시각 환산

- 절대 시각은 확인한 시간 체계, 단위, 시간대와 epoch에 따라 UTC Unix 초로 환산한다.
- 경과시간은 확인한 단위로 구분해 보존한다. 표본의 시각을 계산할 때는 같은 연속 시계의 앵커, 증가율·단위, 리셋 범위와 해당 기록의 소속을 확인한다.
- Common 자료의 시각 환산에 사용한 기준과 적용 근거를 남긴다. 서로 다른 기기의 기록을 맞추는 분석 보정은 D의 분석 결과·시각 기준으로 추적한다.

C 정규화 규칙 · D 최종 ERD

### 7.5 공통 위치·좌표·높이 환산

- 위경도는 확인한 배율과 원래 좌표계에 근거해 WGS84 십진 도로 표현한다. 각도 단위 변환과 좌표계 검증을 각각 기록한다.
- 로컬 좌표와 높이는 확인한 단위를 m로 환산하고, 적용한 좌표축과 위쪽을 양수로 두는 부호 기준, 해석 원점을 보존한다. 좌표 벡터의 Z와 관측된 고도·높이의 의미를 구분한다.
- 구간 리셋, 서로 다른 좌표계 또는 높이 기준은 기준이 달라지는 경계로 남긴다.

### 7.6 이륙점 원점 보정 원문 대조

로컬 X·Y와 높이의 이륙점 원점 보정은 정규화에서 수행한다.

실제 이륙점을 확인하면 로컬 X·Y에서 이륙점을 `(0, 0)`, 높이에서 `0 m`로 맞춘다. 같은 좌표계와 높이 기준에서 이미 이륙점이 영점인 값은 그대로 사용한다. 이륙점 기준을 확인할 수 없는 값은 해당 보정값을 비워 두고 7.3절에 따라 파 g싱 원형과 사유를 보존한다.

최종 JSONL에 값과 적용 기준을 담아 Common DB에 적재한다. `time_position.position_x_m`·`position_y_m`은 로컬 X·Y를, `height_m`은 이륙점 기준 높이를 저장한다. 각 값의 기준은 `pos_basis_id`와 `height_basis_id`로 추적한다.

분석 엔진은 선택한 Common 실행에 저장된 값과 기준을 읽는다. `norm_record.x_m`·`y_m`·`alt_m`에는 Common 값에 적용된 이륙점 기준을 그대로 유지한다. D 최종 ERD의 분석 단계 ⑥에 서술된 이륙점 원점 보정은 이 통합 명세의 정규화 단계에 포함한다. 파싱 단계 1~12의 12번 · D 최종 ERD의 Common·Analysis 테이블 설명

## 8. 단계 간 데이터 전달 계약

### 8.1 파싱 → 공통항목 매핑

플러그인은 원본 기록 한 건의 `ParsedRecord`를 읽기 전용 메모리 데이터로 매퍼에 전달한다. 전달할 기록에는 원본 파일과 기록 위치, 기록 종류, 파싱 당시 필드와 값·자료형·읽기 상태, 필요한 순서와 부모 관계를 보존한다. 매퍼를 호출하기 전에 해당 기록의 파싱 원형을 확보한다. 원본 데이터의 전체 결과는 한 번에 메모리에 모으지 않고 기록 단위로 넘긴다.

### 8.2 공통항목 매핑 → 정규화

**첫 데이터 JSONL은 공통항목 매핑을 마친 뒤 생성한다.** 한 줄은 한 원본 기록의 파싱 원형과 매핑 관측을 함께 담는다. 파싱 원형은 공통 항목에 대응하지 않은 필드와 해당 읽기 상태도 보존한다.

또한 각 증거의 파싱 기록은 공통항목 매핑을 거쳐 동일한 형식의 매핑 JSONL로 기록하며 기록의 원본 출처를 보존한다.

| 전달 영역 | 내용 |
| --- | --- |
| `record_ref` | 파싱·매핑이 공유하는 원본 기록 참조 |
| `parsed_snapshot` | 매핑 전에 확보한 파싱 당시의 필드·값·자료형·위치·읽기 상태와 오류 |
| `observations` | 원본 필드와 공통 항목 및 역할을 연결한 매핑 관측 |
| `analysis_observations` | 등록된 분석 키에 대응한 관측 |
| `normalization` | 첫 매핑 JSONL에서는 `null` |

매핑 규칙, 원본 필드 연결, 미매핑 사유와 오류는 해당 기록의 계약에 따라 남긴다. 정규화는 확정된 매핑 JSONL을 입력으로 읽는다. 입력으로 받은 외부 JSONL은 Evidence의 원본 자료로 등록한다. 파싱 단계 1~12의 JSONL 설명 · C JSONL과 Common DB 대응표

### 8.3 정규화 → 최종 JSONL → Common 적재

정규화 모듈은 확정된 매핑 JSONL의 참조·구조·자료형·상태를 검증한다. 변환이 필요한 관측의 결과와 적용 규칙, 해석 기준, 상태와 사유를 해당 논리 기록의 `normalization`에 추가한다. `parsed_snapshot`과 기존 매핑 관측은 유지한다. 변환 없이 사용할 수 있는 값은 최종 JSONL의 매핑 관측에 남긴다.

**Common 적재기의 입력은 확정한 최종 JSONL이다.** 적재기는 9절의 대응표에 따라 최종 JSONL의 매핑 관측 또는 확인된 정규화 결과에서 값을 읽는다. 한 기록이 두 종류의 값을 함께 가지는 경우에도 해당 결과의 출처는 4절의 동일한 Common 실행과 원본 기록으로 추적한다. 물리 컬럼은 4절을 적용한다.

### 8.4 형식, 버전과 완료 검증

- JSONL은 UTF-8로 작성하며 데이터 객체 하나를 물리 한 줄에 기록한다.
- 저장이 완료된 파일인지, 구조·필수 자료형과 기록 참조가 유효한지 확인한다. 빈 줄, 중복 키, 잘린 줄이나 중단된 출력은 오류로 기록하고 완료한 산출물에서 제외한다.
- 작업 기록과 매니페스트로 선택한 파싱 시도, 실제 사용한 산출물, 출력 위치·해시를 추적한다. Evidence의 파싱 시도 ID와 JSONL의 실행 식별자는 각각의 계약을 따른다.
- 파싱 1~12 원문의 4번 요약에는 매핑 버전으로 `cerberus.mapped.v4`가 적혀 있다. C에서 채택한 최신 필드 경로와 버전 문자열을 확인한 뒤 통합 JSONL 예시와 검증에 같은 값을 적용한다.
- 필드 경로는 C 대응표를 따른다.

파싱 단계 1~12의 4번과 JSONL 설명 · C JSONL 대응표

## 9. 최종 JSONL과 Common DB 대응표

### 9.1 공통 참조와 결과 저장 위치

아래 대응은 4절의 테이블에 최종 JSONL의 정보를 연결하는 기준이다. 정확한 JSON 경로와 전체 컬럼별 대응은 C 원문의 표를 적용하고, DB 이름과 컬럼·제약의 충돌은 4절을 우선한다.

| 최종 JSONL 및 실행에서 읽는 정보 | Common DB 저장 위치 | 적용 기준 |
| --- | --- | --- |
| 선택한 Evidence 입력과 대상별 파싱 시도, 적용한 실행 정보와 출처 | `common_run.source_input_ref`, `source_parse_run_id`, `source_manifest_json` | 실제 적재한 산출물의 출처와 규칙을 연결한다. |
| 원본의 입력·파일 ID, 기록 위치·순서·부모 | `source_record.source_input_ref`, `source_file_ref`, `record_locator`, 해당 원본 기록의 순서·부모 참조 | 하나의 원본 기록에서 생성한 결과는 동일한 Common 실행 안에서 같은 `source_record_id`로 추적한다. |
| 시각·좌표·높이의 실제 해석 기준 | `value_basis`, 결과 테이블의 `time_basis_id`, `pos_basis_id`, `height_basis_id` 등 해당 기준 참조 | 적용한 단위, 좌표계, 원점 또는 시각 앵커의 근거를 따라갈 수 있게 한다. |
| 최종 시각·경과시간·위경도와 위치·높이 | `time_position`의 해당 컬럼. 예시는 `sample_time_utc_s`, `latitude_deg`, `longitude_deg`다. | 확정된 자료형과 단위, 해당 값의 기준을 확인한다. |
| 비행 상태·자세·속도·추적·경고 | `behavior`의 해당 컬럼 | 결과의 역할과 상태는 C 대응표를 적용한다. |
| 제어·요청·응답, 촬영 관련 값 | 각각 `control`, `media`의 해당 컬럼 | 요청·응답 역할과 시각, 미디어의 기록 출처를 보존한다. |
| 기체·단말·앱 및 계정 식별값 | `aircraft`, `device`, `app_info`의 해당 컬럼 | 확인된 관측값과 관측이 나온 플랫폼·원본을 추적한다. |
| 등록된 분석 키의 유효한 최종값 | `analysis_input`의 키 정의와 값 컬럼 | 정의가 요구하는 자료형·단위를 만족하는 값을 기록한다. |
| 단위·역할·코드 체계·상태와 결측 또는 실패 사유 | C가 정의한 결과 행의 `quality_json` 등 해당 위치 | 진단의 원형은 최종 JSONL과 처리 로그에서 함께 추적한다. |

유형별 결과의 `evidence_file_id`는 해당 `source_record.source_file_ref`와 일치한다. 같은 원본 기록에서 시각·위치와 비행 상태가 함께 발생하면 각 결과 테이블에서 동일한 원본 참조를 사용한다. C Common DB · C JSONL 대응표

### 9.2 적재할 값의 선택

| 관측 상태 | 적재기가 읽는 값 |
| --- | --- |
| 변환이 필요하고 변환이 성공함 | 최종 JSONL의 정규화 결과에서 해당 컬럼 값과 기준·품질 정보를 읽는다. |
| 매핑한 값이 최종 자료형·의미·단위·기준을 충족함 | 최종 JSONL에 보존된 매핑 관측에서 값을 그대로 읽는다. |
| 근거 부족 또는 환산 실패 | 최종값과 사유는 C가 정한 해당 컬럼의 NULL·품질 기준을 따른다. 원본값과 사유는 산출물과 진단으로 보존한다. |
| 명시적 NULL, 미기록, 읽기 실패 | 각 상태의 의미와 확인한 범위를 보존한다. 최종값과 상태 기록은 C의 대응을 적용한다. |

정규화가 필요한 관측과 매핑값을 그대로 쓰는 관측이 같은 결과 행에 속하면 그 행의 담당 컬럼을 한 번씩 연결한다. 확정한 값과 품질·근거를 함께 확인한다. C 정규화 규칙 · C JSONL 대응표

### 9.3 누락·실패와 추적

파싱 원형·매핑 관측·상세 진단은 JSONL과 처리 로그에서 추적하며 Common DB에는 확정된 결과와 원본 위치를 찾기 위한 참조, 결과별 품질 정보를 저장한다.

이전에서 일반 결과의 품질 상태는 `valid`, `preserved`, `source_null`, `unavailable`, `not_recorded`로 구분한다. 근거 부족이나 변환 실패에 해당하는 `unavailable`은 사유를 함께 남긴다. 개별 관측의 품질, 정규화 처리 결과와 `common_run.run_status`는 각각의 기록 대상에 따라 구분한다. 오류의 구조와 추적 방법은 10절을 따른다. C 정규화 규칙

### 9.4 Hover 샘플로 전달·적재 대조

아래 값은 NAV-PVT의 전달 경로를 검증하기 위한 설명용 숫자다. 실제 Hover 샘플의 좌표와 기록 위치는 B의 기준 입력에서 확인한다.

| 확인 값 | 매핑 JSONL (정규화 전) | 최종 JSONL (정규화 후) | DB의 적재 위치 |
| --- | --- | --- | --- |
| 원본 기록 위치 | `remote_fly/<session>.zip` 내부 `gps_log.ubx`의 NAV-PVT 위치를 원본 참조로 유지 | 동일한 원본 참조를 유지 | `source_record.source_file_ref`, `source_record.record_locator`로 파일과 기록 위치를 추적 |
| 원시 위도 `375000000` | 위도 원시값과 NAV-PVT 원본 필드 근거를 보존 | 해당 샘플의 확인된 배율 `10⁻⁷`을 적용한 `37.5`도와 변환 근거를 추가 | 좌표계와 기준을 확인한 경우 `time_position.latitude_deg` |
| 배율 또는 기준을 확인할 수 없는 좌표 | 원시값, 자료형과 출처를 보존 | 해당 관측의 환산 불가 사유를 보존 | C의 최종값·품질 규칙에 따라 해당 컬럼과 사유를 처리 |

한 기록의 적재 결과에서 Common 실행, 원본 기록, 해당 Evidence DB와 원본 파일까지 찾아갈 수 있는지 대조한다. 8절의 JSONL 키·버전에 대한 확인과 4절의 실제 컬럼 대조를 함께 수행한다. 파싱 단계 1~12의 Hover NAV-PVT 예시 · C Common DB

## 10. 공통 오류 처리 명세

### 10.1 공통 오류 객체

모듈 경계에서 외부 예외를 B의 공통 오류 형식으로 변환하고, 호출자에게 전달할 때 같은 형식을 사용한다. 공통 오류 객체에 아래 다섯 필드를 포함한다. 오류는 `code`로 분류한다. 사용자 메시지에는 필요한 설명을 담고, 진단에 필요한 세부 정보는 `details`에 보존한다.

| 필드 | 타입 | 의미 |
| --- | --- | --- |
| `code` | 문자열 | 동일한 원인에 적용하는 고정 코드 |
| `message` | 문자열 | 수행하지 못한 작업과 이유를 설명하는 메시지 |
| `module` | 문자열 | 오류를 공통 객체로 만든 모듈 식별자 |
| `occurred_at` | 문자열 | UTC ISO 8601 오류 발생 시각 |
| `details` | 객체 | 확인된 위치·대상·추가 정보. 없으면 빈 객체 |

### 10.2 초기 코드

| 코드 | 적용 조건 |
| --- | --- |
| `INPUT_NOT_FOUND` | 입력 파일을 찾지 못함 |
| `INPUT_ACCESS_DENIED` | 입력에 접근할 권한이 없음 |
| `INPUT_READ_FAILED` | 입력을 읽는 과정에서 실패 |
| `UNSUPPORTED_FORMAT` | 실제 형식은 확인했으며 해당 형식이 지원 범위 밖임 |
| `UNSUPPORTED_VERSION` | 확인된 버전이 지원 범위 밖임 |
| `PARSE_INVALID_HEADER` | 확인된 형식의 헤더 규칙을 위반함 |
| `PARSE_TRUNCATED_RECORD` | 레코드를 해석할 데이터가 충분하지 않음 |
| `PARSE_CHECKSUM_MISMATCH` | 저장한 체크섬과 계산한 값이 다름 |
| `NORMALIZE_FAILED` | 확인된 값을 규칙에 따라 정규화하지 못함 |
| `STORE_WRITE_FAILED` | 결과 저장 실패 |
| `INTERNAL_UNEXPECTED` | 초기 코드로 분류할 수 없는 예기치 않은 예외 |

형식 미확인, 확인된 형식의 미지원, 구조 손상을 각각 확인한 근거에 따라 구분한다. B 코드의 이름과 의미를 유지하며 지원 범위나 판정 근거는 5절의 조건표와 연결한다. B 공통 오류 처리 명세 초안

### 10.3 전달·기록과 조회

- 오류를 처리한 경계에서 같은 오류의 운영 로그를 한 번 기록한다. 확인 가능한 경우 입력·파일·대상·시도와 원본 위치를 함께 남긴다.
- 반환한 레코드에 연결되는 파싱·매핑 진단은 JSONL의 해당 기록에서 원형과 함께 조회할 수 있게 한다.
- 데이터 행을 만들기 전에 발생한 입력·대상 오류는 처리 로그에 남긴다. 검증 실패나 DB 쓰기 실패도 실행과 연결해 처리 로그에서 확인한다.
- 정규화 중 발생한 관측별 문제는 최종 JSONL에서 해당 관측의 원본과 처리 상태로 연결한다. 파싱 시도의 대표 오류와 전체 작업 상태는 6절의 실행 규칙에 따라 각각 추적한다.

B 공통 오류 처리 명세 초안 · 파싱 단계 1~12의 진단과 보존 기준