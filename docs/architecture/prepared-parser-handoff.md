# 탐지 준비 결과와 공통 실행기 연결

`cerberus_engine.parsing.handoff.run_prepared_input(prepared, registry, consume_record)`는
`artifact-detection-handoff (1).md`의 PreparedParsingInput 형태를 받는다. 기준 생산자는
PR #17의 `41a7b14491ccb91f10ce7cdfd7d44fc974dac53b`이며, 실제 `detection.models`와
준비 함수를 연결해 검증한다. 테스트는 사용자 Evidence DB의 복사본에서 수행한다.

```python
from cerberus_engine.parsing.handoff import available_profiles, run_prepared_input

# Pass this set to detection before preparing its input.
profiles = available_profiles(registry)

# Consume inside the producer's open CaseSession.
outcomes = run_prepared_input(prepared, registry, mapping_stage)
```

호출자는 같은 열린 `CaseSession` 안에서
`detect_and_prepare_inputs(case, input_source_ids, available_profiles=profiles)`의 각
`(detection, prepared)` 쌍을 받아 위 함수를 호출한다. 기존 탐지 결과라면
`prepare_parsing_input(case, input_source_id)`로 현재 작업 경로를 다시 준비한다.
`DetectionResult` 자체나 등록 CLI의 `prepared_target_ids` JSON은 실행기 입력이 아니다.
새 프로세스에서 CLI 출력에 남은 옛 작업 경로를 재사용하지 않는다.

`parsing.pipeline.detect_and_parse_inputs`는 이 호출 순서를 연결한다. 호출자가 연
세션을 유지하면서 입력마다 탐지·준비를 마치고 즉시 파서로 전달한다. 실제 로드된
가용 프로필을 탐지에 넘기고, `None`이면 실행 이력을 만들지 않는다.

```python
from cerberus_engine.parsing.pipeline import detect_and_parse_inputs

# Keep the CaseSession open until the synchronous consumer finishes.
results = detect_and_parse_inputs(
    case, input_source_ids, registry, mapping_stage,
)
```

입력별 결과에는 원래 DetectionResult, 준비된 target ID, 대상별 파서 결과가 있다.
취소·중단·저장소 실패는 다음 입력 실행도 중지한다. 소비 함수 예외는 호출자에게
전파한다. 프로젝트 명세에 따라 Python 3.14.x와 filelock이 필요하다.

## 프로필 가용성

`available_profiles()`는 현재 플러그인 레지스트리에 로드됐고 사용하는 리더가
실행기에 등록된 키·문자열 버전만 반환한다. 상대 탐지가 알고 있는 전체 목록을
그대로 가용 목록으로 넘기지 않는다.

프로필 ID와 리비전은 최신 명세 5.5절에 따라 각 플러그인이 정한다.
`profile_id`는 `profile_key`, `profile_revision`은 `profile_version`으로 대응한다.
형식은 `제조사.기종.플랫폼.자료이름`이며 리비전은 1부터 시작하는 숫자 문자열이다.
현재 로컬 HOVER package.info 검증 예제는 `hover.x1_pro.aircraft.package_info`, `1`이다.
과거 예제 이름은 자동 별칭으로 바꾸지 않으며 기존 DB의 대상·해시·이력을 수정하지 않는다.
기본 탐지 목록 밖의 프로필에는
플러그인의 `DetectionBinding` 또는 호출자가 제공한 `ParserProfile` 정의도 필요하다.
실제 생성자는
`ParserProfile(key, version, artifact_key, format_version, aircraft_model=None,
manufacturer=None, companions=())`이다. `artifact_key`와 자료 버전은 탐지 규칙의
실제 결과와 일치해야 한다. 현재 factory package.info에는 기본 탐지 규칙도 없으므로
키만 넘겨서는 READY가 되지 않는다. 탐지 규칙을 공통 리더 안에 임의로 구현하지 않는다.

## 팀 플러그인 등록과 호출

시작 시 `registry.load_directory(Path("plugins"))`로 각 하위 패키지의 `plugin.py`
또는 `__init__.py`를 로드한다. 패키지는 `get_plugin()` 하나 또는 `get_plugins()`로
여러 프로필을 반환한다. 기체마다 실행기에 조건문을 추가할 필요는 없다.
CLI도 `--plugin`·`--plugin-dir`을 생략하면 저장소의 `plugins/`를 로드한다.

```text
플러그인 패키지 로드
→ 실행 가능한 profile_key + profile_version 목록 전달
→ 탐지가 원본 구조·형식·기종 조건에 맞는 ParsingTarget 생성
→ 실행기가 target의 동일한 키·버전으로 PluginSpec 선택
→ 해당 프로필의 공통 리더 / 플러그인 디코더 호출
→ ParsedRecord를 매핑 함수로 전달
```

플러그인이 선택적 `detection_bindings`를 제공하면 파이프라인이 탐지용 정의를 만든다.
같은 키·버전의 기본 정의는 교체해 중복 후보를 만들지 않으며, 기존 다른 프로필의
기본 정의는 유지한다. 호출자가 `parser_profiles=`를 명시하면 그 정의를 우선한다.
artifact_key와 format_version은 실제 탐지 규칙의 결과와 정확히 일치해야 한다.
동반 파일은 `CompanionBinding`의 역할·필수 여부·연결 조건으로 전달한다.

한 제조사 패키지에 여러 읽기 프로필을 제공할 수 있다. CSV라도 추출 필드나
기록 경계가 다르면 프로필을 나눈다. 인계서의 특정 파일·탐지 규칙 예제는 공통
실행기의 지원 범위를 제한하거나 팀원의 실제 프로필 이름을 승인하지 않는다.
디코더 없이 이름만 추가해 지원 목록을 늘리지 않는다.

전달받은 여섯 ZIP은 제조사별 Markdown 규칙 문서이며 실행 가능한 Python 플러그인이
아니다. 팀원이 구현한 프로필과 탐지 담당자의 artifact/format/role 계약이 맞아야 한다.
모델명·확장자만 보고 다른 프로필을 대체 호출하지 않으며 미등록 키나 버전은 오류로
남긴다. 지원하지 않는 형식이나 모호한 탐지 결과에는 정상 파싱을 보장하지 않는다.

`test_team_plugin_dispatch.py`는 여섯 가상 패키지·여덟 프로필로 실제 실행기의 정확한
콜백 호출, HOVER factory/UBX 구분, 버전 구분, 미등록 프로필 거절을 검증한다.
이 테스트는 팀원의 실제 제조사 디코더 검증을 대신하지 않는다.

`mapping_stage(record)`는 동기 함수다. 받은 기록은 provisional이며, 반환된 각
TargetOutcome.result.status가 SUCCEEDED인 target만 확정해야 한다. 실패·취소·중단의
부분 출력은 미확정 상태로 보존한다. 매핑 writer 자체는 이번 변경에 포함하지 않는다.

## 입력과 보존 규칙

- prepared의 case_id/input_source_id는 UUID, database_path/workspace_path는 절대 Path다.
- targets는 전달된 목록만 순회한다. DB 전체 READY 목록을 다시 선택하지 않는다.
- target의 case_id/input_source_id를 prepared와 대조하고 target_id/profile_key/
  profile_version/data_format/format_version 및 파일 목록을 DB와 대조한다.
  실행에 사용하는 내부 상태 메타데이터는 DB에서 읽는다.
- 파일은 file_entry_id/file_role/is_required/work_path/content_hash_snapshot/original_path/
  original_locator/access_state/size_bytes를 제공한다. original_path는 원본 locator의
  문자열 original_path를 우선 사용하고, 없으면 DB logical_path로 대체한다. 원본
  이름과 표시용 이스케이프 경로는 다를 수 있다. 상태·크기는 등록값과 일치해야 한다.
- original_locator는 DB vfs_path_spec의 최상위 work_relative_path만 제외한 객체다.
  work_path는 별도로 전달한다. 다른 원본 위치·중첩 출처 메타데이터는 보존한다.
- locator는 대상 로드와 같은 읽기 트랜잭션에서 확보하고, parse_run을 생성하는
  쓰기 트랜잭션에서 원본 locator와 등록 크기를 다시 대조한다. 준비 이후 출처가
  바뀌면 시도 번호를 만들지 않고 거절한다.
- 모든 사용할 파일은 snapshot이 필요하다. 미준비 선택 파일은 work_path=None으로
  유지한다. 필수 파일 경로 누락은 실행 전 거절한다.
- 현재 등록 코드 기준 사용할 파일은 file/READY/COMPUTED 상태여야 한다.
  실제 작업 사본의 SHA-256과 등록 크기를 확인한 뒤 실행한다.
- format_check는 일반 형식 검사 참고 정보이며 실제 바이트·해시 검사를 대체하지 않는다.
- 작업 경로는 workspace 내부여야 하며 기존 경로 검증으로 링크·탈출·충돌을 거절한다.
- DB의 역할·원본 provenance를 바꾸지 않는다. HOVER 예제 프로필은 인계의 primary와
  기존 fixture의 package_info 역할을 모두 받는다.
- 원본 파일 VFS는 전달 기록의 context.original_file_locator에 보존한다. 이 키는
  인계 계층의 메타데이터용이다. 기록 내부의 record.locator와 구분한다.

## 결과와 오류

준비 결과 None은 `run_prepared_input`에서 실행 없이 빈 tuple을 반환한다.
각 TargetOutcome은 target_id, 실행 result 또는 실행 전 error, 원본 target 요약을 가진다.
`status`는 parsed/failed/skipped이며 정상 0건은 parsed다. skipped에는 skip_reason을
기록한다. 프로필 없음은 PROFILE_MISSING과 requires_redetection으로 상위에 알리고,
실행기가 임의 재탐지하지 않는다. 프로필·리더 미설치도 실행 없이 사유를 남긴다.
사전 오류와 skipped는 parse_run을 만들지 않는다. 일반 대상 오류는 다음 대상으로
진행하고 취소·중단·저장소 오류는 실제 실행을 멈추며 남은 전달 대상도 요약에 남긴다.
소비 함수 예외는 스트림을 닫고 호출부로 전파한다. 비동기 소비 함수는 지원하지 않는다.

`record.execution`과 최종 `result.execution`은 실행기가 확인한 프로필·리비전,
플러그인·파서 규칙·리더 버전이다. 플러그인의 context와 분리되어 원본 문맥이 이 값을
덮어쓸 수 없다. 매퍼는 기록의 target_id/parse_run_id와 함께 이 정보를 사용한다.

`detect_and_parse_inputs`는 현재 탐지 결과가 선택한 target 중 준비되지 않은 대상도
읽기 전용으로 조회하여 skipped 요약에 포함한다. DB 전체의 오래된 대상을 다시 골라
실행하지 않는다. target이 생성되지 않은 후보는 `InputOutcome.skipped_candidates`에
별도로 남기며 가짜 target ID를 만들지 않는다. 준비 결과가 None일 때의 DB 위치는
현재 CaseSession의 evidence_dir 아래 입력 UUID.sqlite3이며, 다른 배치는
`database_for_input(input_source_id)` 콜백으로 명시한다.

이 요약은 후속 매핑·manifest 작성부에 전달할 메모리 정보다. 이 계층에서 매핑 JSONL이나
manifest writer를 만들지 않는다. 팀 플러그인 연결 규격은
`docs/contracts/team-plugin-handoff.md`를 참고한다.

실행 중 실패·취소·중단의 마지막 진단 details.coverage에는 실제 생성 건수,
마지막 전달 기록 위치, 아직 리더를 시작하지 않은 파일 참조를 기록한다.
알 수 없는 미추출 기록 수는 null이다. 이 정보로 전체 미추출 범위를 정확히 복원했다고
판단하지 않으며, 리더 고유의 오류 locator와 함께 해석한다.

재개할 때에는 case_dir/input_source_id로 준비 함수를 다시 호출한다. 세션 종료 후의
옛 작업 경로를 재사용하지 않는다. 실제 Evidence DB 세 개에는 테스트 target을 넣지 않는다.

## 통합 검증 범위

- 실제 `detection.models` 객체로 기존 Evidence DB → 탐지·준비 → `run_prepared_input` 연결.
- 실제 `ParserProfile`과 실행기 가용 키·버전·파일 역할을 일치시킨 정상 사례.
- 가용 프로필 없음, 선택 파일 미준비, 필수 파일 준비 실패의 실제 반환 결과.
- 같은 세션에서 기록 소비 완료 후 종료 및 재개 시 작업 경로 재준비.
- `parse_run`은 탐지에서 만들지 않고 실행 전 검사를 통과한 대상에서만 생성.

등록·탐지 쪽 패키지와 공통 파서 패키지는 같은 통합 체크아웃에서 연결해야 한다.
서로 다른 체크아웃의 evidence 모듈을 sys.path 순서로 섞지 않는다. 특히 과거 로컬
복구 실험용 archive_recovery.py와 등록 담당자의 동명 모듈은 API가 다를 수 있다.

PR #17에는 plist 판별 예외가 후보 밖으로 전파되는 문제가 확인됐다. 사용자 iOS
DB의 정상 storyboard XML을 plistlib가 읽다가 IndexError로 중단하며, 잘린 XML
plist는 ExpatError로 중단한다. 해당 producer 오류를 파서에서 성공으로 바꾸거나
삼키지 않는다. 검토 결과와 별도 수정안의 결과를 구분해서 기록한다.

## 입력 검증과 종료 저장 확인

파싱 전에 요청 input ID, 탐지 결과 input ID, 준비 객체 input ID와 열린 사건 case ID를 대조한다.
다른 입력이나 사건이 섞이면 INPUT_TARGET_INVALID로 거절하고 파싱 시도를 만들지 않는다.

직접 registry 조회에서 미등록 프로필은 오류다. 배치 인계에서는 PROFILE_UNAVAILABLE로
건너뛴 사유를 남긴다. target이 없는 후보는 별도 목록에 보존한다.

종료 이력 저장 실패 시 실제 실행 ID·생성 건수·실행 문맥을 결과에 유지하고 저장소 진단과
persistence_confirmed=False를 반환한다. DB의 종료 상태가 저장됐다고 확정하지 않는다.
정상 저장은 True, 저장소 없는 직접 실행은 None이다. 기록 수 제한에 걸려 전달하지 못한
기록을 생성 건수에 포함하지 않는다.
