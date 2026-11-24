# CERBERUS drone forensics tool

탐지 담당자의 `PreparedParsingInput`은 `parsing.handoff.run_prepared_input()`으로
연결합니다. [인계 실행 계약](docs/architecture/prepared-parser-handoff.md)에 입력 형태,
선택 파일 처리, 동기 스트리밍과 결과 확정 규칙을 정리했습니다.
PR #17과 함께 설치한 경우 `parsing.pipeline.detect_and_parse_inputs()`가 실제 가용
프로필 전달부터 탐지·준비·파서 실행까지 같은 열린 사건 세션에서 연결합니다.

Python 공통 파서는 준비된 Evidence target과 프로필에 맞는 플러그인을 실행하고,
형식별 리더로 읽은 원시값·출처를 읽기 전용 `ParsedRecord`로 순차 반환합니다.
최신 명세 5.5절의 프로필·리비전·기록명 규칙을 검사하고, `record.execution`으로
실제 적용한 프로필·플러그인·리더 버전을 전달합니다. 배치 결과는 정상 0건,
실패와 건너뜀을 구분하며 건너뛴 대상의 fingerprint·파일·해시와 사유를 보존합니다.
팀원이 제공할 인터페이스는 [플러그인 연결 가이드](docs/contracts/team-plugin-handoff.md)에 정리했습니다.
SQLite, CSV, JSON·JSONL, XML, YAML, plist, 텍스트·SRT, 바이너리, MMKV, ULog,
MessagePack, JPEG EXIF와 ISO BMFF box의 공통 읽기 경로를 제공합니다. WPF 화면과
HTTP API, Common 적재 및 분석 엔진은 아직 연결하지 않았습니다.

새 통합 명세 6.1의 2번을 시작점으로, 전달받은 `ParsingTarget`의 접근·필수 해시와
플러그인/리더를 먼저 확인합니다. 준비 오류는 `ParserError`로 반환하고 실행 이력을
만들지 않습니다. 검사를 통과해 원본 파싱을 시작한 대상에만 `parse_run`을 만듭니다.
증거 등록·탐지·제조사별 의미 해석은 각각의 상위 단계와 플러그인 책임입니다.

## 시작하기

저장소 루트의 PowerShell에서 실행합니다. Python 3.14.x와 `uv`가 필요합니다.
현재 검증 환경은 Python 3.14.6 / SQLite 3.50.4입니다. XML 보호에는 `defusedxml`,
ULog 해석에는 `pyulog`, YAML에는 `PyYAML`, MessagePack에는 `msgpack`, JPEG
메타데이터에는 `Pillow`, 탐지·사건 세션 잠금에는 `filelock`을 사용하며,
`uv sync`가 필요한 의존성을 설치합니다.
빌드에는 setuptools를 사용합니다.

```powershell
uv sync --project engine
.\engine\.venv\Scripts\python.exe eng/run_tests.py
```

등록된 Evidence DB와 사용자가 지정한 임시폴더로 직접 실행할 수 있습니다.
먼저 target 목록을 확인하고, 해당 파일 ID가 임시폴더의 어느 상대 경로인지 전달합니다.

```powershell
.\engine\.venv\Scripts\python.exe -m cerberus_engine --evidence-db "<evidence.sqlite>" --list-targets
.\engine\.venv\Scripts\python.exe -m cerberus_engine --evidence-db "<evidence.sqlite>" --work-dir "<prepared-directory>" --target-id "<target-uuid>" --file-map "<file-map.json>" --summary "<new-summary.json>"
```

`--file-map`은 파일 UUID를 임시폴더 기준 상대 경로에 연결하는 JSON 객체입니다.
DB의 `vfs_path_spec.parser_context.work_relative_path`가 이미 등록되어 있으면
생략할 수 있습니다. 파일 구조가 Evidence의 `logical_path`와 같다고 명시할 때만
`--path-mode logical`을 사용합니다. 기본 `explicit` 모드에서는 파일명 재귀 검색이나
원본 경로 추정을 하지 않습니다. `READY` target이 정확히 하나일 때만 `--target-id`를
생략할 수 있습니다. 상세한 입력 계약과 실행 흐름은
[파서 시작·입력 연결](docs/architecture/parser-startup.md)을 참고하세요.

입력 파일은 읽기 전용입니다. 선택한 Evidence DB에는 새 실행과 상태·감사 이력을
기록합니다. 직접 실행은 기록을 순차 소비하며 요약에는 성공 기록 최대 3건만 남깁니다.
`--summary`는 검토용 snapshot이며 매핑 함수에 전달하는 파일이 아닙니다.

공개 합성 파일로 새 Evidence DB와 로컬 manifest를 준비합니다.

```powershell
.\engine\.venv\Scripts\python.exe eng/prepare_hover_fixture.py --source tests/fixtures/hover_package_synthetic/package.info --fixture-kind synthetic
```

위 명령이 출력한 `manifest` 경로를 사용합니다. 요약 파일은 새 경로를 지정합니다.

```powershell
.\engine\.venv\Scripts\python.exe -m cerberus_engine --manifest "<manifest.json>" --summary "<new-local-summary.json>"
```

기존 요약 파일은 덮어쓰지 않습니다. 요약 JSON은 사람이 결과를 검토하는 로컬
snapshot이며 파싱→매핑 전달 파일이 아닙니다. 매핑에는 메모리 객체를 전달합니다.

등록된 플러그인과 프로필을 확인하거나 여러 패키지를 명시할 수 있습니다.

```powershell
.\engine\.venv\Scripts\python.exe -m cerberus_engine --list-plugins
.\engine\.venv\Scripts\python.exe -m cerberus_engine --manifest "<manifest.json>" --plugin-dir "<plugin-directory>"
```

`--plugin <plugin.py>`와 `--plugin-dir <directory>`는 반복 지정할 수 있습니다.
기본 경로는 저장소의 `plugins/`입니다. 입력 프로필에 맞는 패키지만 실행하고
동일 프로필의 중복 등록은 오류로 처리합니다. 현재 기종별 실제 규칙은 HOVER
패키지 메타데이터용이며, 다른 기종의 팀 모듈이 추가되면 같은 호출 규격으로
연결합니다.

제공된 Atom·Hover·FIMI·DJI NEO·DJI FLY·Mavic Air 2 ZIP은 실행 모듈이 아니라
원본 파싱 규칙 문서입니다. 이 문서에서 확인한 공통 기능과 기종별 구현 경계는
[플러그인 명세 대응표](docs/contracts/plugin-spec-coverage.md)에 정리했습니다.
이번 확장은 공통 리더와 전용 디코더의 호출·출처 전달 계약이며, 제조사별 DAT·BOX·
FlightReplay·Realm 파서나 CRC/XOR 규칙을 대신 구현하지 않습니다.

CSV 인코딩·구분자·헤더는 사용자가 파일마다 입력하는 값이 아니라 검증된 플러그인
정의가 전달하는 옵션입니다. 현재 공통 기본값 `utf-8-sig`·쉼표·첫 행 헤더는 모든
제조사의 확정 형식이라는 뜻이 아닙니다. 필요한 프로필은 필수 헤더·중복 헤더·열 수
정책을 함께 지정하고, 리더는 원문 셀과 기록을 유지합니다.

## 코드 위치

| 경로 | 내용 |
| --- | --- |
| `engine/src/cerberus_engine/parsing/runner/` | target 실행·검증·취소·오류 처리 |
| `engine/src/cerberus_engine/parsing/service.py` | Evidence DB·임시폴더 입력을 연결하고 파서 시작 |
| `engine/src/cerberus_engine/workspaces/parser_paths.py` | 파일 ID와 임시폴더 경로의 안전한 연결 |
| `engine/src/cerberus_engine/parsing/readers/` | 공통 파일 형식 리더 |
| `engine/src/cerberus_engine/plugin_runtime/` | 플러그인 로딩과 추출 정의·디코더 계약 |
| `engine/src/cerberus_engine/persistence/` | Evidence target 조회·실행·감사 이력 |
| `plugins/hover_x1_pro/` | HOVER 프로필과 추출 정의 |
| `database/evidence/migrations/` | PR #2에서 병합한 Evidence DDL |
| `eng/` | 샘플 준비·테스트 명령 |

루트 `src/`는 WPF/.NET 영역입니다. Python 코드는 `engine/src/cerberus_engine/`
아래에 있습니다. 구조와 계약의 상세 설명은
[공통 파서 문서](docs/architecture/common-parser.md)와
[형식별 공통 리더 계약](docs/contracts/common-readers.md)을 참고하세요.

전용 디코더는 `decoder` 또는 `decoder_with_context`로 기록 0~N건을 반환하거나,
`reader_id="decoder-v1"`와 `file_decoder`로 제한된 읽기 전용 입력을 받을 수 있습니다.
공통 실행기가 해시·파일 열기·취소·결과 검증을 관리하고 플러그인은 자신의 구조만
해석합니다. 원본과 외부 해독 출력의 위치 기준은 `locator_space`와 provenance로
분리하고, 부모를 먼저 반환한 `record_key`/`parent_key`를 실제 기록 ID로 연결합니다.

호출부는 `ParserService.stream()`으로 DB·작업 폴더부터 연결할 수 있으며, 준비된
target이 있으면 `ParserRunner.stream()`을 직접 사용할 수 있습니다. 모두 context-managed
iterator입니다. 매핑은
반복 중 받은 기록을 임시 상태로 처리하고, 반복 종료 후 `stream.result.status`가
`SUCCEEDED`일 때만 확정해야 합니다. 중간 중단은 자원을 닫고 실행을 취소합니다.
`run()`은 소형 결과를 위한 제한된 수집 API이며 기본 상한은 10,000건/32 MiB입니다.

## 실물 fixture

`develop`의 Evidence DDL을 지정해 실제 준비 파일들을 입력별 DB로 등록하고,
그 DB의 target으로 공통 리더를 검증할 수 있습니다.
[HOVER Evidence 등록·검증](docs/architecture/hover-validation-registration.md)은
명시적으로 선택한 파일을 쓰는 검증 도구이며 전체 증거 등록·탐지 프로그램과 구분합니다.

실제 HOVER 준비 파일과 구형 Evidence DB는 읽기 전용 비교 자료로 사용합니다.
`eng/prepare_hover_fixture.py --source <file> --legacy-evidence <db>
--expected-sha256 <hash>`로 새 스키마의 DB·복사본·기대값·출처 manifest를 생성합니다.
실물 원시값과 출처, 생성 DB·요약 파일은 Git 제외 `.local/`에만 보관합니다.
공개 fixture는 실물과 다른 합성값입니다.

기체 `package.info`의 패키지 메타데이터와 행·바이트 위치를 검증합니다. 선택한
Android JSON·SQLite·MMKV, iOS plist, 기체 텍스트 및 이전 생성 Common DB·CSV·
JSONL은 아래 도구로 별도 검증할 수 있습니다. 이 형식 검증은 기종별 비행 의미,
좌표·시각 정규화의 검증과 구분합니다. 손상 판정 ULog는 성공으로 바꾸지 않습니다.
준비 파일 해시는 재계산하지만 IMG 전체의 해시나 재추출을 수행하지 않습니다.

```powershell
.\engine\.venv\Scripts\python.exe eng/test_hover_samples.py --samples "<local-samples.json>"
```

도구는 매번 새 결과 폴더와 Evidence DB를 만들고 `RESULTS.md`, `summary.json`,
성공 기록의 제한된 미리보기를 저장합니다. 원본 자료와 파생 비교 자료의 분류를
유지하며 원본 파일이나 기존 DB를 테스트용 Evidence 스키마로 재사용하지 않습니다.

```powershell
$env:CERBERUS_HOVER_FIXTURE = "<local-real-manifest.json>"
.\engine\.venv\Scripts\python.exe eng/run_tests.py
```

실물 manifest 환경 변수가 없으면 해당 실물 테스트는 skip하고 합성 테스트는
계속 실행합니다. 재실행마다 새 `parse_run_id`와 증가한 attempt를 기록합니다.

## VS Code와 테스트

이 저장소 폴더를 VS Code로 열면 `.vscode/settings.json`이
`engine/.venv/Scripts/python.exe`와 Python 소스 경로를 지정합니다. Python 및
Python Debugger 확장이 설치되어 있으면 `Run parser fixture` 디버그 구성에서
로컬 manifest를 입력해 실행할 수 있습니다.

- `engine/tests/unit/`: 모델·리더·플러그인·실행기의 단위 테스트.
- `engine/tests/integration/`: 실제 Evidence DDL과 실행 이력·FK·감사 이력 검증.
- 루트 `tests/e2e/`: fixture 준비부터 파서 실행까지 도구 수준 검증.
- 루트 `tests/contract/`: 향후 언어 간 계약 검증 위치.

VS Code의 기본 테스트 탐색은 단위 테스트를 대상으로 합니다. 전체 검증은
`eng/run_tests.py`를 실행하세요. 기존 DB migration을 수정하지 않으며 모든 변경은
이슈와 작업 브랜치를 거쳐 PR로 반영합니다.
