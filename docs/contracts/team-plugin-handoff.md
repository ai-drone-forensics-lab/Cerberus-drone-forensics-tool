# 팀 플러그인과 공통 파서 연결

이 문서는 Python 3.14.x 공통 파서의 현재 연결 방법이다. 제조사별 읽기 규칙과
프로필 값은 해당 플러그인에서 정한다. 공용 프로필 값 목록을 새로 만들지 않는다.
기준은 통합 명세 5.5절의 식별자 규칙과 6.1·8.1절의 실행·메모리 전달 경계다.

## 패키지와 프로필

`plugins/<package>/plugin.py` 또는 `plugins/<package>/__init__.py`가
`get_plugin() -> PluginSpec` 하나나 `get_plugins() -> Iterable[PluginSpec]`를 제공한다.
시작 시 호출부가 다음과 같이 로드한다. 패키지 내부의 상대 import도 지원한다.

```python
from pathlib import Path
from cerberus_engine.plugin_runtime import PluginRegistry

registry = PluginRegistry()
registry.load_directory(Path("plugins"))
```

한 기종의 패키지에 여러 프로필을 둘 수 있다. 프로필 하나는 읽기 규칙 하나이며,
같은 CSV·DB라도 필드나 기록 경계가 다르면 각각의 프로필로 정의한다.
공통 실행기는 target에 기록된 키와 버전을 정확히 찾아 실행한다. 같은 키·버전의
중복 구현은 등록하지 않으며, 다른 버전이나 기종으로 임의 대체하지 않는다.

| 명세 이름 | 플러그인 / Evidence 이름 | 규칙 |
| --- | --- | --- |
| `profile_id` | `PluginSpec.profile_key`, `parsing_target.profile_key` | `{제조사}.{기종}.{플랫폼}.{자료 이름}`. 소문자로 시작하는 영문·숫자·밑줄 토큰을 점으로 구분하며 최소 네 토큰이다. 세 번째 토큰은 `aircraft`, `android`, `ios` 중 하나다. |
| `profile_revision` | `PluginSpec.profile_version`, `parsing_target.profile_version` | `"1"`부터 시작하는 ASCII 숫자 문자열. `0`, 선행 0, 숫자형 값은 허용하지 않는다. 읽을 필드·자료형·기록 경계 변경 시 올린다. |
| `record_kind` | `ExtractionDefinition.record_kind`, 반환 기록의 `record_kind` | 소문자 영문 단어를 단일 밑줄로 연결한다. 예: `sample_row`, `app_log_message`. |

공통 실행기는 위 문법을 검사하며 실제 프로필 값은 플러그인이 소유한다.
앱 버전·펌웨어 버전·파일 형식 버전은 프로필 revision과 별도로 보존한다.
디코더가 `ReadRecord.record_kind`를 지정하면 같은 문법으로 다시 검사한다.
실제 로그 메시지 이름은 `context["structure"]["message_kind"]`에 보존하고,
메시지 라벨을 `record_kind`로 직접 사용하지 않는다.

## 최소 CSV 예제

다음은 연결 방법을 확인하는 합성 예제다. 실제 제조사 프로필·탐지 규칙을 뜻하지 않는다.
파일 역할이 `primary`인 CSV에 `value` 헤더가 있고 UTF-8 쉼표 구분이라는 조건이다.

```python
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition, PluginSpec


def get_plugins():
    return (
        PluginSpec(
            plugin_id="synthetic.example",
            plugin_version="1",
            profile_key="synthetic.example.aircraft.csv",
            profile_version="1",
            parser_ruleset_version="synthetic-csv-v1",
            output_contract_version="cerberus-parsed-record-draft-v1",
            extractions=(
                ExtractionDefinition(
                    file_role="primary",
                    reader_id="csv-v1",
                    record_kind="sample_row",
                    options={
                        "encoding": "utf-8-sig",
                        "delimiter": ",",
                        "header": True,
                        "required_headers": ["value"],
                        "duplicate_header_policy": "error",
                        "row_width_policy": "error",
                    },
                ),
            ),
        ),
    )
```

`output_contract_version`은 내부 메모리 객체 계약이다. 매핑 이후 JSONL의
`cerberus.mapped.v4`와 구분한다. 위 예제에는 탐지 binding이 없으므로 이 파일을
로드한 것만으로 탐지 규칙이나 target이 생성되지는 않는다.

## 리더·디코더·탐지 연결

각 `ExtractionDefinition`은 target의 파일 역할, 공통 리더 ID, 기록 종류와 읽기 옵션을
정한다. CSV의 인코딩·구분자·헤더, SQLite의 테이블·열·SQL, JSON의 키 경로·배열 등은
플러그인이 실제 자료에 맞춰 제공한다. 상세 옵션은 [공통 리더 문서](common-readers.md)를 따른다.

한 추출 정의에는 다음 디코더 중 최대 하나를 지정한다.

| 인터페이스 | 입력과 반환 |
| --- | --- |
| `decoder(record)` | 공통 리더의 `ReadRecord`를 받고 하나의 `ReadRecord`, 기록 iterable 또는 `None`을 반환한다. |
| `decoder_with_context(record, context)` | 같은 기록과 읽기 전용 `DecoderContext`를 받는다. 반환 형식은 위와 같다. |
| `file_decoder(input)` | `reader_id="decoder-v1"`과 함께 사용한다. 제한된 읽기 전용 `DecoderInput`으로 독자 형식을 읽고 `ReadRecord` iterable을 반환한다. |

디코더에는 쓰기 가능한 파일 핸들이나 Evidence DB 연결을 주지 않는다.
원본 필드·값·자료형·위치와 읽기 상태를 유지하며, 전용 프레임·키·필드 선택은
플러그인이 처리한다. 단위·시각·좌표의 정규화는 후속 단계에서 수행한다.

`PluginSpec.detection_bindings`는 선택 사항이다. 지정할 때는 탐지 담당자가 실제로
제공하는 `artifact_key`, `format_version`, 기종 조건과 동반 파일 조건을 사용한다.
공통 파이프라인은 이를 탐지용 `ParserProfile`로 변환하며 키·버전은 같은 `PluginSpec`에서
가져온다. binding은 탐지 코드를 구현하지 않는다. 필요한 경우 호출자가 명시적인
`parser_profiles`를 제공할 수도 있다. 양쪽의 파일 역할과 필수·선택 여부도 일치시킨다.

## 매핑으로 전달되는 기록과 결과

공통 실행기는 `ReadRecord`를 출처가 연결된 읽기 전용 `ParsedRecord`로 만들어
동기 소비 함수 `consume_record(record)`에 한 건씩 전달한다. 파싱 단계에 JSONL writer를
추가하지 않는다. 매퍼는 전달받은 파싱 원형을 확보하고 첫 데이터 JSONL을 만든다.

`record.execution`은 실행기가 검증한 target과 선택한 플러그인에서 생성한 불변 정보다.
다음 값은 플러그인이 제공하는 `record.context`와 구분해서 읽는다.

- `profile_id`, `profile_revision`
- `plugin_id`, `plugin_version`, `parser_ruleset_version`, `output_contract_version`
- 확인된 `manufacturer`, `model`
- 기록에 적용한 `reader_id`, `reader_version`과 실행의 `reader_versions`

`record.target_id`, `record.parse_run_id`는 해당 대상과 실제 실행 시도를 연결한다.
0건 성공이나 시작 후 실패·취소에도 `RunResult.execution`은 실행 정보를 남긴다.
전달 중인 기록은 잠정 결과이며 최종 `RunResult.status == "SUCCEEDED"`인 대상의
출력만 성공 결과로 확정한다. 실패 전 생성한 기록 수와 오류는 별도로 보존한다.

`TargetOutcome`은 대상별 `parsed`, `failed`, `skipped`와 사유를 제공하고,
확보한 `TargetSnapshot`에는 fingerprint·프로필·구성 파일을 담는다. 프로필이 없는
이전 대상은 재탐지 필요 여부를 전달하며 실행기가 임의로 새 프로필을 배정하지 않는다.
target으로 선택되지 않은 후보는 `CandidateSkip`으로 구분한다. 이 객체들은 상위
집계·매핑 manifest 작성부에 전달할 정보이며 JSONL이나 manifest writer 자체는 아니다.

## 팀원이 전달할 항목

- 실행 가능한 Python 패키지와 프로필별 ID·revision·읽기 규칙.
- 탐지 담당자와 맞춘 아티팩트·형식 버전·파일 역할·동반 파일 조건.
- 실제 fixture의 출처·해시와 기대 필드·원본 위치·읽기 상태.
- 지원 버전과 손상·미지원 입력의 기대 진단.

합성 패키지 테스트는 로딩·분기·호출 계약을 검증한다. 제조사별 실제 파싱 완료는
팀원의 구현과 실제 Evidence DB·작업 파일로 통합 시험한 결과를 기준으로 판단한다.

종료 이력 저장 실패는 `persistence_confirmed=False`와 저장소 진단으로 구분한다.
실제 실행 ID와 생성 건수는 유지하지만 DB의 종료 상태가 저장됐다고 확정하지 않는다.
