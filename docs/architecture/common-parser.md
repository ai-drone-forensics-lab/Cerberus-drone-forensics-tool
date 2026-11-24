# Common parser runtime

Python 공통 파서는 새 통합 명세 6.1의 2번부터 담당한다. 준비된 `ParsingTarget`을
받아 접근·필수 파일 snapshot·플러그인과 리더를 검사하고 실제 원본 파싱을
시작할 때 실행 시도를 생성한다. 증거 등록·탐지·프로필 판정은 상위 단계다.
`ParserService`는 Evidence DB와 사용자 작업 폴더를 이 입력에 연결하는 어댑터다.

준비된 파일과 Evidence target을 받아 프로필에 맞는
플러그인의 추출 정의를 실행하고 읽기 전용 `ParsedRecord`를 순차 반환한다.
공통 리더는 SQLite, CSV, JSON·JSONL, XML, plist, 텍스트·SRT, 바이너리,
MMKV, ULog를 담당한다. 기종별 필드 선택과 독자 형식의 의미는 플러그인 규칙에
남긴다. 실제 HOVER 검증은 기체 `package.info` 패키지 메타데이터가 기준이며,
리더 추가가 모든 기종의 비행 기록 검증 완료를 의미하지는 않는다.
매핑·정규화·Common 적재·분석·UI 연결은 별도 단계다.

## 구성

| 경로 | 책임 |
| --- | --- |
| `engine/src/cerberus_engine/parsing/runner/` | target 실행, 읽기·출력 검증, 취소·오류 처리 |
| `engine/src/cerberus_engine/parsing/readers/` | 기종과 독립적인 파일 형식 읽기 |
| `engine/src/cerberus_engine/plugin_runtime/` | 플러그인 로딩 및 추출 정의·디코더 계약 |
| `engine/src/cerberus_engine/persistence/` | Evidence target 조회 및 실행 이력 기록 |
| `plugins/hover_x1_pro/` | HOVER 프로필과 추출 정의 |
| `eng/prepare_hover_fixture.py` | 실제·합성 파일에서 새로운 로컬 Evidence fixture 생성 |
| `tests/fixtures/hover_package_synthetic/` | 공개 가능한 합성 파일 |

플러그인은 추출 정의와 전용 디코더를 제공한다. 공통 실행기가 리더를 호출하고
기록을 생성·검증한다. 플러그인에서 공통 리더나 DB에 직접 연결하지 않는다.
파싱 결과는 중첩 값까지 보호한 메모리 객체이며 매핑 단계가 원본값을 덮어쓰지
않도록 한다. 각 기록에 plugin parser ruleset과 reader 버전을 남기고, 실행 설정
hash 및 `PARSE_STARTED` 감사 이력에도 reader 버전을 기록한다.
파싱과 매핑 사이에 JSONL 파일을 생성하는 단계는 없다.

각 리더는 `ReaderSource`와 읽기 조건을 받아 `read_source(source, options)`
generator로 기록을 반환한다. 열린 파일·DB와 중간 iterator는 정상 종료, 오류,
취소 및 조기 종료 시 닫는다. 정상적인 SQL 조회·빈 CSV·필터 선택은 0건으로
종료할 수 있다. 필수 파일 누락이나 읽기 실패와 구분한다.

locator는 형식에 따라 다르다. DB는 테이블·행 식별과 열, JSON/plist는 키 경로와
배열 인덱스, CSV는 원문 행 범위와 열, ULog는 dataset·multi_id·row_index를
사용한다. 실제 위치가 확인되는 텍스트·바이너리는 byte offset/length를 남긴다.
논리 위치에 임의의 물리 byte offset을 만들어 넣지 않는다. 구체 옵션과 예시는
[공통 리더 계약](../contracts/common-readers.md)을 따른다.

## 플러그인 선택과 메모리 전달

플러그인 모듈은 `get_plugin()` 또는 여러 프로필용 `get_plugins()`를 제공한다.
`PluginRegistry.load_directory()`는 패키지별 `plugin.py` 또는 `__init__.py`를
찾아 등록하고, target의 profile key/version으로 하나의 정의를 선택한다.
중복 프로필은 자동 우선순위로 고르지 않고 거절한다. 한 입력에 모든 제조사
플러그인을 순서대로 실행하지 않는다.

`ParserRunner.stream()`은 context manager를 갖는 lazy iterator이다. 첫 반복에서
실행을 시작하며, 받은 기록은 최종 해시·출력 검증과 run 확정 전까지 provisional이다.
소비자는 매핑 결과를 임시 산출물에 기록하고 반복 종료 후 `stream.result.status`가
`SUCCEEDED`일 때 확정해야 한다. 실패·취소·중단 시 부분 결과는 미확정 상태로
사유와 함께 보존하며 후속 적재 대상으로 확정하지 않는다. 조기 종료는
실행을 `CANCELLED`로 마치며, 생성한 기록 수는 실행 이력에 남긴다.

```python
with runner.stream(target, store=store) as stream:
    for record in stream:
        mapping_staging.write(record)

if stream.result.status == "SUCCEEDED":
    mapping_staging.commit()
else:
    mapping_staging.preserve_unconfirmed(stream.result)
```

위 `mapping_staging`은 후속 매핑 모듈이 제공할 인터페이스 예시다. 현재 파서가
매핑 파일이나 Common 행을 직접 생성한다는 의미가 아니다. 산출물 매니페스트,
재사용과 `parsed_snapshot` 영속 보존은 후속 매핑·작업 관리 통합 범위다.
현재 파서는 생성 건수·진단·실행 이력과 provisional 스트림을 제공한다.
`run()`은 소형 호출을
위한 수집 wrapper로, 기본 10,000건/32 MiB 한도를 넘으면 실패한다.

## Evidence 계약

PR #2에서 병합된 `database/evidence/migrations/0001_init.sql`을 수정 없이
적용한다. 새 fixture는 사건·입력·파일·target·target member를 새 UUID로 생성한다.
DB의 UUID는 network byte order인 `UUID.bytes` 16바이트 BLOB으로 저장한다.
모든 DB 연결에서 FK 검사를 활성화한다. 폴더 입력의 `source_sha256`은 NULL이며
실제 선택한 파일 해시는 `file_entry`와 target의 hash snapshot에 기록한다.
새 통합 명세 4절을 따라 Evidence DB당 `input_source`는 한 행으로 구성하며,
기체·Android·iOS 입력 DB는 같은 사건 ID로 논리 연결할 수 있다.

필수 파일에는 `target_file.content_hash_snapshot`이 필요하다. 현재 파일을 열어
실제 접근과 SHA-256을 검사하고 등록 파일 해시와도 대조한다. 파일 누락·해시
불일치·필수 snapshot 누락·미등록 플러그인/리더는 `ParserError`로 반환하며
`parse_run`을 생성하지 않는다. 이미 취소된 요청도 실행 시도를 만들지 않는다.
원본 형식 손상처럼 실제 읽기 중 확인한 오류는 시작된 시도를 `FAILED`로 종료한다.
`entry_type`·`access_state`·`hash_status`·`format_version`은 DB에서 원형으로
전달하고 실행 직전 변경 여부를 확인한다. 승인된 enum이 없는 상태 문자열의
허용 목록을 추정하지 않으며, 실제 접근 가능 여부는 파일 열기로 확인한다.

현재 DDL의 `parse_run`은 target별 attempt이다. 입력 전체 실행과 target 하위
실행을 분리한 문서 예시와 구분해야 한다. 이 DDL에는 `parse_target_run`이 없고,
저장 가능한 실행 상태는 `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED`,
`INTERRUPTED`이다. 재실행은 새 run ID와 증가한 attempt로 기록한다. 이전 실행과
append-only 감사 이력을 덮어쓰지 않는다.

`original_uri`·`logical_path`·원본 locator는 출처이며, manifest의 `work_paths`는
실제 읽을 위치이다. 공통 실행기는 작업 경로를 원본 출처로 바꾸지 않는다.
현재의 `OPEN`, `FS_FOLDER`, `package_info` 등 fixture 값은 테스트 구성값이며
모든 제품 enum을 확정하는 선언이 아니다.

## 로컬 실행

저장소 루트에서 다음 명령을 실행한다. Python 3.11 이상과 SQLite STRICT 테이블 및
JSON 함수를 지원하는 런타임이 필요하다. 현재 Python 3.14.6 / SQLite 3.50.4에서
검증했다. XML 보호 라이브러리 `defusedxml`과 ULog 라이브러리 `pyulog`가
포함되며 빌드는 setuptools를 사용한다.

```powershell
uv sync --project engine
.\engine\.venv\Scripts\python.exe eng/run_tests.py
```

원본 HOVER 준비 파일은 수정하지 않고 Git 제외 `.local/` 아래에 작업 복사본과
새 Evidence DB를 생성한다. `--output` 아래에 매번 새 UUID 디렉터리를 만들므로
이전 DB와 실행 결과를 덮어쓰지 않는다.

```powershell
.\engine\.venv\Scripts\python.exe eng/prepare_hover_fixture.py --source "<prepared-package.info>" --legacy-evidence "<legacy-evidence.sqlite>" --expected-sha256 "<verified-sha256>"
```

명령이 출력한 `manifest` 경로를 사용한다. `uv sync`가 만든 가상환경에서 실행한다.

```powershell
.\engine\.venv\Scripts\python.exe -m cerberus_engine --manifest "<manifest.json>" --summary "<new-local-summary.json>"
$env:CERBERUS_HOVER_FIXTURE = "<manifest.json>"
.\engine\.venv\Scripts\python.exe eng/run_tests.py
```

`--summary`는 새 파일만 생성하며 기존 파일을 덮어쓰지 않는다. 생성한 JSON은
로컬 검토용 snapshot이다. 파싱→매핑 전달 형식이나 공통 매핑 JSONL이 아니다.
기록 본문은 메모리로 반환하며 CLI 표준 출력은 기록 본문을 제외한 상태·진단을
표시한다. DB 직접 실행은 스트리밍하고 fixture 명령은 소형 수집 API를 사용한다.
`--plugin`과 `--plugin-dir`은 반복
지정할 수 있고, 생략하면 checkout의 `plugins/`를 사용한다. `--list-plugins`는
등록된 프로필·버전·리더를 확인한다.

원본 파일의 기본 상한은 512 MiB이며 해시는 chunk 단위로 계산한다. JSON/plist/XML
문서 구성은 기본 8 MiB로 제한하고, SQLite/CSV/텍스트/JSONL은 순차 읽는다.
ULog는 라이브러리가 문서를 구성하므로 별도의 기본 64 MiB 상한을 둔다. 리더 실행
전후 해시를 비교하고 symlink/junction 작업 경로를 거부한다. SQLite의 동반 파일은
등록 ID·별도 hash와 제공 여부를 보존하여 private snapshot에 배치한다.
WAL 페이지가 실제 사용됐다는 판단은 별도 검증 없이 주장하지 않는다.
프로세스 강제 종료·전원 차단으로 남은
`RUNNING` 실행의 자동 복구는 후속 작업이다.

실물 fixture 환경 변수가 없으면 실물 검증은 명시적으로 skip한다. 합성 fixture를
사용하는 테스트는 계속 실행한다. 로컬 manifest와 DB에는 원본값·해시·기존 출처가
있으므로 `.local/`에서 관리한다. 공개 fixture는 실물값을 사용하지 않는다.

## 검증 범위와 출처

원본 파일에서 3개 필드의 값, UTF-8 자료형, 행과 바이트 위치를 확인한다.
원본 자료의 해시, 복사본 해시, target snapshot을 대조하며 정상 실행과 DB FK,
필수 파일 누락, 손상·해시 불일치, 취소 및 재실행을 검사한다.

기존 HOVER Evidence DB는 새 스키마 대신 사용하지 않고 읽기 전용 비교 자료로
사용한다. 동일 파일 해시·크기와 기존 파일 계보를 새 fixture의 출처 메타데이터로
보존한다. 기존의 IMG hash 및 `verified_against_original`은 과거 추출 단계의
기록이다. 현재 재계산한 준비 파일 해시와 구분하며, 대용량 IMG를 이번 실행에서
다시 검증했다는 의미로 해석하지 않는다.

Python DTO와 플러그인 인터페이스는 내부 draft 계약이다. Common DB/API의
승인된 최종 schema나 버전으로 취급하지 않는다. 공통 리더의 합성 테스트와
HOVER 실물 메타데이터 검증을 구분하며, 다른 기종의 실제 파싱 규칙과 HOVER
비행 로그 규칙은 이 호출 경로에 연결해 별도로 검증한다.
