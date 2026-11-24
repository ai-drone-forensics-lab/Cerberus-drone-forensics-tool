---

## 다이어그램

```mermaid
erDiagram
    direction TB

    investigationCase ||--o{ inputSource : "입력 출처 보유"
    inputSource ||--o{ fileEntry : "파일 항목 포함"
    fileEntry o|..o{ fileEntry : "상위 파일로 포함"

    fileEntry ||--o{ fileRelation : "관계 시작 파일"
    fileEntry ||--o{ fileRelation : "관계 대상 파일"

    investigationCase ||--o{ parsingTarget : "파싱 대상 보유"
    parsingTarget ||--|{ targetFile : "대상 파일 구성"
    fileEntry ||--o{ targetFile : "파싱 대상에 참여"

    parsingTarget ||--o{ parseRun : "원본 파싱 실행"

    investigationCase ||--o{ auditEvent : "감사 이력 기록"
    fileEntry o|..o{ auditEvent : "파일 참조"
    parsingTarget o|..o{ auditEvent : "파싱 대상 참조"
    parseRun o|..o{ auditEvent : "파싱 실행 참조"

    investigationCase["investigation_case"] {
        uuid case_id PK
        string case_name
        string case_number UK
        string case_status
        int evidence_revision
        string inventory_manifest_hash
        string workspace_uri
        datetime opened_at
        datetime closed_at "사건 진행 중에는 NULL"
    }

    inputSource["input_source"] {
        uuid input_source_id PK
        uuid case_id FK
        string source_kind
        string original_uri
        string acquisition_source
        datetime acquired_at
        json source_metadata
        string source_sha256 "FS_FOLDER는 NULL"
        string source_platform "출처 미확정 시 NULL"
    }

    fileEntry["file_entry"] {
        uuid file_entry_id PK
        uuid input_source_id FK
        uuid parent_file_id FK "최상위 항목은 NULL"
        string entry_type
        string logical_path
        json vfs_path_spec
        bigint size_bytes "디렉터리는 NULL 가능"
        string sha256 "디렉터리는 NULL 가능"
        string hash_status
        string access_state
        datetime discovered_at
    }

    fileRelation["file_relation"] {
        uuid file_relation_id PK
        uuid from_file_id FK
        uuid to_file_id FK
        string relation_type
        string basis
        decimal confidence
    }

    parsingTarget["parsing_target"] {
        uuid target_id PK
        uuid case_id FK
        string manufacturer
        string device_model
        string data_format
        string format_version
        string profile_key
        string profile_version
        string decision_source
        string decision_basis
        decimal confidence
        string target_fingerprint
        string target_status "READY BLOCKED INVALID EXCLUDED"
        datetime created_at
    }

    targetFile["target_file"] {
        uuid target_file_id PK
        uuid target_id FK
        uuid file_entry_id FK
        string file_role
        boolean is_required
        string content_hash_snapshot
    }

    parseRun["parse_run"] {
        uuid parse_run_id PK
        uuid target_id FK
        int attempt_number
        string plugin_id
        string plugin_version
        string parser_version "별도 버전 관리 시 사용"
        string config_hash
        string parse_status "RUNNING SUCCEEDED FAILED CANCELLED INTERRUPTED"
        string error_code "실패가 아니면 NULL"
        bigint parsed_record_count "실행 중에는 NULL 가능"
        datetime started_at
        datetime finished_at "실행 중에는 NULL"
    }

    auditEvent["audit_event"] {
        uuid audit_event_id PK
        uuid case_id FK
        uuid file_entry_id FK "관련 파일이 없으면 NULL"
        uuid target_id FK "관련 대상이 없으면 NULL"
        uuid parse_run_id FK "관련 실행이 없으면 NULL"
        string event_type
        string actor_ref
        string reason_code
        json event_detail
        datetime occurred_at
    }
```

ERD는 `case_id`를 참조하는 SQL 관계를 나타낸다. 운영에서는 등록한 입력마다 Evidence DB 하나를 생성하고 해당 DB에 `input_source` 한 행을 둔다. 같은 사건의 여러 Evidence DB는 동일한 `case_id`로 묶는다.

### 1. investigation_case

- 사건 전체를 대표

| 속성 | 의미 |
| --- | --- |
| `case_id` | 사건 내부 불변 ID |
| `case_name` | 사건 이름 |
| `case_number` | 사용자에게 보여줄 사건 번호 |
| `case_status` | 사건의 현재 상태 |
| `evidence_revision` | 해당 Evidence DB에 등록된 입력 한 건의 `file_entry`가 추가될 때 증가하는 버전 |
| `inventory_manifest_hash` | 해당 Evidence DB에 등록된 입력 한 건의 파일 목록과 해시를 대표하는 값. 목록 등록이 성공하면 확정 |
| `opened_at` | 사건 생성 시각 |
| `closed_at` | 사건 종료 시각 |
| `workspace_uri` | 사건 저장 폴더 경로 |

---

### 2. input_source

- 사용자가 사건에 등록한 입력 자료 한 건을 나타낸다.

| 속성 | 의미 |
| --- | --- |
| `input_source_id` | 입력 원천 ID |
| `case_id` | 소속 사건 |
| `source_kind` | 폴더, 이미지, archive, 개별 파일 등의 구분 |
| `original_uri` | 원본 위치 |
| `acquisition_source` | 자료 획득 출처·방식 |
| `acquired_at` | 자료 획득 시각 |
| `source_metadata` | 입력 자료의 추가 메타데이터. 등록 시 사용자가 선택한 플랫폼은 `user_selected_platform` 키에 기록하여 탐지에 참고한다. |
| `source_sha256` | 입력받은 ZIP/이미지/개별 파일 자체의 SHA-256 |
| `source_platform` | 자료에서 확인한 출처 플랫폼(`aircraft`, `android`, `ios`). 출처 미확정 시 NULL. |

- 파일시스템 폴더 입력의 `source_sha256`은 NULL로 둔다.
- 입력 출처와 파싱 대상의 기기 판정이 다를 때의 오류 처리는 별도로 정한다.

---

### 3. file_entry

- 입력 경로 내부에서 발견된 파일·디렉터리·archive member를 나타냄

| 속성 | 의미 |
| --- | --- |
| `file_entry_id` | 파일 엔트리 ID |
| `input_source_id` | 파일이 발견된 입력 경로 |
| `parent_file_id` | 디렉터리·archive 계층상 부모 |
| `entry_type` | 파일, 디렉터리, archive member 등의 종류 |
| `logical_path` | 사용자에게 보여줄 논리 경로 |
| `vfs_path_spec` | 원본 폴더·개별 파일·아카이브·이미지에서 항목을 다시 찾기 위한 위치 정보와 작업 사본의 상대 경로(`work_relative_path`) |
| `size_bytes` | 파일 크기 |
| `sha256` | 파일 전체의 SHA-256 |
| `hash_status` | 해시 계산·검증 상태 |
| `access_state` | 등록 또는 재획득 시 확인한 항목의 접근 상태 |
| `discovered_at` | 파일을 발견한 시각 |

작업 사본의 정리 결과는 `audit_event`의 `workspace_closed` 이벤트에 기록한다. 작업 사본을 복원할 때는 `access_state`를 재획득 결과와 대조하고 작업 상대 경로를 갱신한다.

---

### 4. file_relation

- 관련 파일의 의미 관계를 나타냄

| 속성 | 의미 |
| --- | --- |
| `file_relation_id` | 관계 ID |
| `from_file_id` | 관계 시작 파일 |
| `to_file_id` | 관계 대상 파일 |
| `relation_type` | 관계 종류 |
| `basis` | 관계를 판단한 근거 |
| `confidence` | 자동 판단의 신뢰도 |

---

### 5. parsing_target

- 탐지 결과와 파서 프로필을 포함한 최종 처리 대상을 나타냄

| 속성 | 의미 |
| --- | --- |
| `target_id` | ParsingTarget ID |
| `case_id` | 소속 사건 |
| `manufacturer` | 최종 결정된 제조사 |
| `device_model` | 최종 결정된 기종 |
| `data_format` | 자료 형식 |
| `format_version` | 자료 형식 버전 |
| `profile_key` | 실행할 파서 프로필 |
| `profile_version` | 프로필 버전 |
| `decision_source` | 자동 탐지, 사용자 입력, 분석가 확인 등의 결정 출처 |
| `decision_basis` | 결정 근거 |
| `confidence` | 자동 판단 신뢰도 |
| `target_fingerprint` | 파일 구성과 프로필을 대표하는 중복 방지 값 |
| `target_status` | 파싱 대상의 준비 가능 상태 |
| `created_at` | target 생성 시각 |

`decision_source` 예시:

```
automatic
user_hint
user_override
analyst_review
```

후보 전체를 보존하지 않고 최종 선택 결과만 저장하는 단순화입니다.

---

### 6. target_file

- ParsingTarget에 어떤 파일이 어떤 역할로 포함되는지 나타냄

| 속성 | 의미 |
| --- | --- |
| `target_file_id` | 연결 ID |
| `target_id` | ParsingTarget |
| `file_entry_id` | 포함된 파일 |
| `file_role` | primary, sidecar, WAL 등의 역할 |
| `is_required` | 파싱에 필수인 파일인지 여부 |
| `content_hash_snapshot` | target 생성 당시 파일 SHA-256 |

---

### 7. parse_run

- 하나의 ParsingTarget에 대해 원본 파일을 읽어 `ParsedRecord`를 생성하는 파싱 시도와 그 성공·실패 결과를 관리

| 속성 | 의미 |
| --- | --- |
| `parse_run_id` | 파싱 실행의 고유 ID |
| `target_id` | 실행한 `parsing_target` |
| `attempt_number` | 동일 대상의 파싱 재시도 순번 |
| `plugin_id` | 원본 파싱을 수행한 플러그인 |
| `plugin_version` | 플러그인 버전 |
| `parser_version` | 원본 파싱 규칙을 별도로 버전 관리할 때 사용 |
| `config_hash` | 원본 파싱 설정값의 해시 |
| `parse_status` | 대상별 파싱 시도의 상태. `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED`, `INTERRUPTED`. |
| `error_code` | 원본 파싱 실패 시 대표 오류 코드 |
| `parsed_record_count` | 생성된 `ParsedRecord` 개수 |
| `started_at` | 원본 파싱 시작 시각 |
| `finished_at` | 대상별 파싱 시도가 성공·실패·취소·중단으로 종료된 시각. 실행 중에는 NULL. |

부분 추출 실패는 `FAILED`로 기록하고 대표 오류 코드와 실제 추출 건수를 남긴다. 처리하지 못한 범위와 사유는 진단 또는 작업 기록에서 추적한다. 실행 전 대기와 전체 작업의 `PARTIAL`은 작업 상태로 관리한다.

---

### 8. audit_event

- 증거 취급과 중요한 상태 변경을 하나의 append-only 이벤트 테이블에서 관리

| 속성 | 의미 |
| --- | --- |
| `audit_event_id` | 이벤트 ID |
| `case_id` | 관련 사건 |
| `file_entry_id` | 관련 파일이 있을 경우 파일 ID |
| `target_id` | 관련 ParsingTarget이 있을 경우 target ID |
| `parse_run_id` | 관련 파서 실행이 있을 경우 run ID |
| `event_type` | 발생한 사건의 종류 |
| `actor_ref` | 사용자·서비스·worker 식별자 |
| `reason_code` | 표준 사유 코드 |
| `event_detail` | 추가 상세 정보 |
| `occurred_at` | 이벤트 발생 시각 |