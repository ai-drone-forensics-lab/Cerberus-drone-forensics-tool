# 파서 시작과 입력 연결

공통 파서는 **Evidence DB의 등록 정보와 사용자가 지정한 임시폴더를 연결하고,
등록된 프로필의 플러그인을 실행**한다. 원시 입력 파일은 읽기 전용으로 열고,
읽기 전용 `ParsedRecord`를 매핑 함수가 받을 수 있도록 메모리로 순차 반환한다.
핵심 실행기의 시작점은 새 통합 명세 **6.1의 2번**, 준비된 `ParsingTarget` 수신이다.
DB 조회와 작업 경로 연결은 입력 어댑터이며 증거 등록·탐지를 다시 수행하지 않는다.

```text
Evidence DB 경로 + 사용자 지정 임시폴더
→ 등록된 target 선택
→ 파일 ID와 작업 파일 경로 연결
→ 실제 접근·필수 content_hash_snapshot·프로필과 리더 검사
→ 검사를 통과한 대상의 parse_run 생성
→ 공통 리더·전용 디코더 실행
→ ParsedRecord를 메모리로 반환
→ 실행 상태·생성 건수·진단·감사 이력을 Evidence DB에 기록
```

사전검사 실패는 `ParserError`로 호출부에 반환한다. 이 경우 아직 원본 파싱을
시작하지 않았으므로 `parse_run`과 시작/종료 감사 행을 생성하지 않는다.
형식 손상 등 실제 읽기 중 발생한 오류는 시작한 시도를 실패로 기록한다.
첫 데이터 JSONL은 후속 매핑 단계에서 생성한다.

## 용어와 실제 동작

| 항목 | 실제 의미 |
| --- | --- |
| 원본 보존 | 입력 파일을 수정하지 않고 원래 필드·값·자료형·읽기 상태·위치를 유지한다. 문자열 `"326"`을 임의 정수로 바꾸지 않으며 `0`, `false`, 빈 문자열, NULL, 필드 부재, 읽기 실패를 구분한다. |
| 추가 해석 연결 | 플러그인이 지정한 경우에만 원시 필드 내부의 JSON·MessagePack 등을 추가로 읽는다. 원래 필드값을 교체하지 않고 별도의 자식 기록을 만든다. |
| 출처 검사 | target·파일·입력 ID가 Evidence의 등록 행으로 연결되고 같은 사건에 속하는지, 동반 파일이 같은 입력인지 확인한다. 결과의 파일 참조와 위치 정보를 유지하고, 위치 계약과 실제 제공된 byte 범위를 검사한다. |
| 무결성 검사 | 읽는 파일의 SHA-256이 등록 해시와 target snapshot에 맞는지 실행 전후 비교한다. SQLite용 private 작업 복사본도 복사 중 해시를 대조한다. |

예를 들어 앱 DB의 `content` 열에 JSON 문자열이 있다면, 원본 DB 행의 `content`는
그대로 남긴다. 플러그인이 내부 JSON 해석을 요청한 경우에만 JSON의 필드를 추가
기록으로 반환하고, 부모 기록 ID와 DB 행·열·JSON 경로를 연결한다. 어떤 열·키를
읽을지는 플러그인 정의가 제공한다. 이 단계에서 공통항목 매핑이나 단위·시간·좌표
변환을 자동으로 수행하지 않는다.

출처 검사는 획득 경위의 진실성이나 GPS 좌표·기체 시계의 정확성을 증명하는 기능이
아니다. 물리 byte offset을 얻을 수 없는 DB·JSON 등의 논리 위치에 가짜 offset을
붙이지 않는다. SHA-256 검사는 선택한 파일의 bytes가 등록된 bytes와 일치하는지
확인하며, 전체 IMG의 재추출·재검증을 의미하지 않는다.

SQLite의 FK·무결성 검사는 이와 별개다. FK는 DB 내부 참조를 검사하고
`integrity_check`는 SQLite 구조를 검사한다. 원본 파일의 SHA-256 비교를 대신하지 않는다.

## Evidence DB와 원시 입력 DB의 차이

선택한 **Evidence DB**는 사건·입력·파일·target과 실행 이력을 관리하는 작업 DB다.
파서 실행 시 이 DB에는 새 `parse_run`, 상태 변경과 `audit_event`를 기록한다.
따라서 Evidence DB 전체를 읽기 전용으로 사용하는 것은 아니다.

반면 파싱 대상인 Android 앱 SQLite DB, JSON, 로그 등의 **원시 입력 파일**은
읽기 전용이다. SQLite 공통 리더는 제공된 DB/WAL/SHM을 private 작업 snapshot에
복사해 읽으며 원본에서 checkpoint나 schema 변경을 수행하지 않는다.

## 직접 실행

저장소 루트의 PowerShell에서 실행한다. 먼저 Python 환경은 `uv sync --project engine`으로
준비한다. `--list-targets`는 DB에 등록된 target과 상태·프로필을 확인하는 용도다.

```powershell
.\engine\.venv\Scripts\python.exe -m cerberus_engine --evidence-db "<evidence.sqlite>" --list-targets
.\engine\.venv\Scripts\python.exe -m cerberus_engine --evidence-db "<evidence.sqlite>" --work-dir "<prepared-directory>" --target-id "<target-uuid>" --file-map "<file-map.json>" --summary "<new-summary.json>"
```

- `--evidence-db`: 등록된 target이 있는 현재 스키마의 Evidence DB.
- `--work-dir`: 사용자가 지정한 기존 임시폴더. 입력 파일을 찾는 허용 범위다.
- `--target-id`: 실행할 등록 target. `READY`가 정확히 하나이면 생략할 수 있다.
- `--file-map`: 선택 사항인 `파일 UUID → 상대 경로` JSON 객체.
- `--path-mode`: 기본 `explicit`. 폴더 구조가 논리 경로와 같다는 명시적 선언일 때만 `logical`.
- `--plugin`·`--plugin-dir`: 다른 구현 패키지를 사용할 경우 지정하며 반복 입력할 수 있다.
- `--summary`: 기존 파일을 덮어쓰지 않는 검토용 결과 JSON.

예시 file map은 아래처럼 작성한다. UUID는 실제 Evidence 파일 ID로 바꿔야 한다.
경로는 `--work-dir` 기준이며 절대 경로가 아니다.

```json
{
  "00000000-0000-4000-8000-000000000011": "partition/files/sample.json",
  "00000000-0000-4000-8000-000000000012": "partition/files/sample.sqlite"
}
```

## 작업 경로를 결정하는 순서

1. `--file-map` 또는 서비스 호출의 명시적 file map.
2. DB의 `file_entry.vfs_path_spec.parser_context.work_relative_path`.
3. `--path-mode logical`을 지정한 경우에만 Evidence의 `logical_path`를 임시폴더에 결합.

앞단이 작업 파일 위치를 DB에 제공하는 예시는 다음과 같다. 기존 JSON 컬럼을
사용하는 내부 입력 계약이며 DB migration을 바꾸는 것은 아니다.

```json
{
  "parser_context": {
    "work_relative_path": "partition/files/sample.json",
    "locator_space": "source_file",
    "provenance": {}
  }
}
```

경로 힌트가 없고 `explicit` 모드이면 `WORK_PATH_MAPPING_REQUIRED`로 종료한다.
디스크를 재귀 검색하거나 basename만 맞춰 파일을 선택하지 않는다. 서로 다른
파티션이나 입력에 같은 이름이 있어도 임의로 연결하지 않는다.

`..`, 드라이브·UNC·URI·ADS, 링크·junction, 임시폴더 밖 경로, 서로 다른 파일 ID의
경로 충돌은 거절한다. 같은 파일 ID가 여러 역할로 등록된 경우는 허용한다.
매핑된 안전한 경로에 필수 파일이 없으면 실행기가 해당 파일 ID와 함께 누락 오류를
반환한다. 경로·접근·해시 사전검사 실패는 실행 시도 생성 전의 입력 오류다.

## Python 호출과 결과 확정

호출부는 `ParserService(evidence_db, registry)`로 서비스를 만들고 `list_targets()`로
대상을 조회한다. `stream(work_dir, target_id, file_map=..., path_mode=...)`은 DB 조회부터
경로 연결·파서 실행까지 수행하는 기본 context-managed iterator다. `run(...)`은
소형 결과를 위한 제한된 수집 편의 함수다.

```python
with service.stream(work_dir, target_id, file_map=file_map) as records:
    for record in records:
        mapping_stage(record)
    final_result = records.result
```

`mapping_stage`는 후속 매핑 함수의 연결 예시이며 이번 변경에서 매핑 모듈을 구현한
것은 아니다. 반복 중 결과는 임시 상태로 다루고 `final_result.status == "SUCCEEDED"`일
때만 매핑 산출물을 확정해야 한다. 중간 소비 중단이나 취소·오류는 정상·성공과
구분하고 열린 자원을 정리한다.
사전검사에서 `ParserError`가 발생하면 `records.result`는 아직 없으므로 호출부의
입력 오류 처리로 전달한다. 시작 후 실패·취소·중단의 부분 산출물은 이유와 함께
미확정 상태로 보존하고 후속 적재 대상으로 확정하지 않는다.

직접 CLI 실행은 이 스트리밍 경로를 사용한다. 요약에는 성공 기록 최대 3건만
미리보기로 저장하므로 전체 기록 수와 미리보기 수가 다를 수 있다. 기존 `--manifest`
fixture 모드는 호환 유지하며 소형 결과 snapshot을 저장한다. 어느 요약도
파싱→매핑 전달 파일은 아니다.

이 시작 경로는 현재 Evidence DDL과 기존 플러그인 호출을 연결한다. 새 DB migration,
기종별 파서, WPF 화면 또는 HTTP API를 추가하는 작업과는 구분한다.
