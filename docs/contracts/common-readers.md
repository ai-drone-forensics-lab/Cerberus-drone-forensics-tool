# Common reader draft contract

첨부된 파싱 명세, 6개 기종별 원본 규칙 문서와 실제 “프레임워크 세션 기록 찾기 (2)”
대화의 공통 읽기 요구를 Python 호출 구조에 반영한 문서다. 내부 draft이며 API·DB의
승인된 최종 계약이나 모든 기종의 파싱 완료를 의미하지 않는다.

CSV의 인코딩·구분자·헤더 조건과 JSON의 선택 경로는 플러그인 정의가 제공한다.
사용자에게 파일마다 입력을 요구하는 설계가 아니다. 현재 CSV의 `utf-8-sig`·쉼표·
첫 행 헤더는 공통 기본값이며, 첨부 6개 문서에서 기종별 인코딩·구분자가 확정된
것으로 해석하지 않는다. HOVER의 헤더·중복·열 수 검증 요구는 프로필 옵션으로 적용한다.

## 공통 호출

플러그인은 `ExtractionDefinition`에 파일 역할, 리더 ID, 기록 종류, 읽기 조건과
선택적인 전용 디코더를 제공한다. 공통 실행기가 프로필에 맞는 정의를 골라 리더와
디코더를 호출한다. 전용 파일 디코더에는 제한된 읽기 전용 `DecoderInput`을 제공하며
DB 연결이나 쓰기 가능한 파일 핸들을 제공하지 않는다.

```python
ExtractionDefinition(
    file_role="telemetry_csv",
    reader_id="csv-v1",
    record_kind="telemetry_row",
    options={"encoding": "utf-8", "delimiter": ",", "header": True},
)
```

리더는 `read_source(source, options)` generator로 `ReadRecord`를 하나씩 반환한다.
`ReaderSource`는 실제 작업 경로, 취소 검사, 크기 제한과 동반 파일 참조를 제공한다.
실제 읽는 경로는 출처가 아니며, 원본 출처는 실행기가 붙이는 Evidence 파일 ID와
형식별 locator로 추적한다. 리더가 연 파일과 DB 연결은 리더가 닫고, 실행기는
중간 iterator를 정상·실패·취소·소비 중단 시 종료한다.

정상 조회 결과 0건과 파일 누락·손상은 서로 다르다. 예를 들어 SQL 조건에 맞는
행이 없거나 빈 CSV인 경우는 정상 0건이다. JSON 원문의 빈 배열·객체는 존재하는
값으로 보존한다. 선택 경로가 없는 JSON이나 잘못된 문서가 정상 빈 값으로
바뀌지는 않는다.

## 지원 형식

| 리더 ID | 기본 반환 단위 | 플러그인 읽기 조건 | 원본 위치 |
| --- | --- | --- | --- |
| `sqlite-v1` | 조회 행 | 테이블·열 또는 SQL·params·identity columns | 테이블/조회 hash·행 ID·열 |
| `csv-v1` | CSV 행 | 인코딩·구분자·헤더·열 이름 | 논리 행 순번·원문 행 범위·열 |
| `json-v1` | 선택 객체·배열 원소·scalar | JSON Pointer·선택 필드·배열 반복 | 객체 경로·중복 member 순번·배열 인덱스 |
| `jsonl-v1` | 줄별 JSON에서 선택한 기록 | JSON 옵션·빈 줄 정책 | JSON 경로와 원문 줄·줄 byte 범위 |
| `xml-v1` | 선택 XML 요소 | 요소 경로·namespace·속성/본문 포함 | 요소 경로·속성/본문 경로 |
| `plist-v1` | 선택 객체·배열 원소·scalar | JSON과 같은 경로·선택 필드 조건 | 키 경로·배열 인덱스 |
| `text-v1` | 행·메시지 블록·정규식 매치 | 인코딩·패턴·블록 시작 조건 | 원문 행 범위·byte 범위 |
| `srt-v1` | 자막 블록 | 인코딩·블록 크기 | 자막 원문 행·byte 범위 |
| `binary-v1` | 지정 크기 기록 | offset·record size·count·struct/bytes 필드 | 기록·필드 byte 범위 |
| `mmkv-v1` | 유효 구간의 key/value 기록 | 키 선택·값 크기·지원 프로필 | 레코드/길이 접두/key/value byte 범위 |
| `ulog-v1` | dataset의 표본 | dataset·multi_id·필드 선택 | dataset·multi_id·row_index |
| `text-key-value-v1` | 파일 수준 key/value 기록 | ASCII 구분자 | 행·키·값 byte 범위 |
| `yaml-v1` | 안전하게 읽은 YAML 문서·선택 값 | 경로·필드·문서/깊이/노드 제한 | 문서 번호·키 경로·원문 mark |
| `msgpack-v1` | MessagePack 객체·선택 값 | 경로·필드·명시적 복수 객체 | 객체 번호·키 경로·typed map entry |
| `exif-v1` | JPEG의 선택 IFD | tag ID·IFD 선택 | EXIF hash·IFD·tag ID |
| `isobmff-v1` | ISO BMFF box | box type·container type·범위/깊이 제한 | box byte 범위·부모 box |
| `decoder-v1` | 전용 디코더가 반환한 기록 | `file_decoder`와 플러그인 구조 정의 | 디코더가 실제 확인한 원본 위치 |

JSON/plist/XML/YAML과 MessagePack은 문서를 구성하므로 기본 8 MiB 문서 상한이 있다. SQLite/CSV/텍스트/
JSONL과 범위 기반 바이너리는 순차 읽는다. ULog는 `pyulog`가 문서를 구성한 뒤
표본을 generator로 전달하며 기본 별도 상한은 64 MiB이다. 파일 단위 해시 검증의
기본 입력 상한은 512 MiB이다. 대용량 JSON을 자동 streaming한다고 주장하지 않는다.

## SQLite

테이블 모드는 실제 schema에서 지정 열과 rowid 또는 PK를 확인한다.

```python
options = {"table": "flight_samples", "columns": ["timestamp", "latitude", "height"]}
```

아래 이름은 읽기 조건을 설명하는 가상 예시다. 실제 기종의 테이블명·필드명·단위는
기종 플러그인이 검증한 규칙을 제공해야 한다.

```python
options = {
    "table": "events",
    "query": "SELECT id, content FROM events WHERE type = ? ORDER BY id",
    "params": ["flight"],
    "identity_columns": ["id"],
    "companions": {"wal": "app_db_wal", "shm": "app_db_shm"},
}
```

`companions` 값은 target의 파일 역할이다. 실행기가 같은 입력의 해당 역할을 찾아
검증한 경로·ID·hash를 리더에 전달한다. 리더는 메인 DB와 제공된 WAL/SHM을
private 작업 snapshot에 이름 관계를 유지해 배치하고 읽기 전용 연결로 연다.
원본의 checkpoint나 schema 변경은 수행하지 않는다.

`query_only`와 authorizer로 쓰기·ATTACH·직접 PRAGMA·허용되지 않은 함수를 차단한다.
SQL은 한 문장이며 params로 값을 전달한다. 행은 cursor를 순차 반복한다. custom
query의 identity columns는 결과에 유일한 이름으로 존재해야 한다. 지정하지 않은
경우 query hash와 결과 행 순번을 기록하며 이를 PK라고 표시하지 않는다.

SQL NULL, INTEGER, REAL, TEXT, BLOB을 구분하고 BLOB bytes를 보존한다. 테이블
모드는 선언 자료형과 실제 저장 자료형을 함께 기록하며 custom query의 표현식에
선언 자료형을 추정하지 않는다. 잘못된 UTF-8 TEXT는 raw hex와 읽기 실패 진단을
남겨 같은 행의 정상 열을 보존한다.

WAL/SHM의 제공 여부·snapshot 포함 여부·파일 참조를 기록한다. 동반 파일을
등록하지 않은 상태와 등록됐지만 작업 파일을 읽을 수 없는 상태를 구분한다.
WAL 페이지가 실제 결과에 사용됐는지는 독립 측정하지 않으므로
`page_use=not_independently_measured`로 남긴다.

## CSV

주요 옵션은 `encoding`, `delimiter`, `header`, `fieldnames`, `skip_rows`,
`quotechar`, `escapechar`, `doublequote`, `quoting`, `max_record_chars`다.
인코딩은 문자 해독 방식, 구분자는 열 경계, 헤더는 첫 기록을 열 이름으로 사용할지의
조건이다. 플러그인이 실제 입력을 확인해 정의하며 사용자에게 매 파일마다 묻지 않는다.
기본 `utf-8-sig`, `,`, `header=True`는 BOM을 허용하는 공통 기본값이다. 첨부 문서들이
CSV 인코딩·구분자를 제조사별 확정값으로 지정했다고 해석하지 않는다.

`skip_rows`는 CSV 기록 단위이며
`header=True`이면 다음 기록을 헤더로 읽는다. `fieldnames`가 있으면 그 이름을
사용하되 헤더 행 소비 여부는 `header`를 따른다.

인용된 구분자와 여러 줄 필드를 CSV 문법으로 처리한다. 중복 헤더는 같은
`field_path`의 `occurrence`로 구분하고 초과 열도 버리지 않는다. 짧은 행의 없는
열은 `absent`, 존재하는 빈 칸은 `present`와 빈 문자열로 보존한다. 숫자처럼 보이는
값도 문자열이며 숫자·시간·좌표 변환은 플러그인과 후속 단계가 결정한다.

프로필은 `required_headers`, `duplicate_header_policy="error"`,
`row_width_policy="error"`로 필수 헤더·중복·열 수를 엄격히 확인할 수 있다.
기본 중복·열 수 정책은 `preserve`이며, 이는 엄격한 기종 프로필의 적용 조건을
대신하지 않는다. 다음은 가상 열 이름을 사용한 공통 계약 예시다.

```python
options = {
    "encoding": "utf-8-sig", "delimiter": ",", "header": True,
    "required_headers": ["tick", "value_raw"],
    "duplicate_header_policy": "error", "row_width_policy": "error",
}
```

숫자를 자동 변환하는 `QUOTE_NONNUMERIC` 등은 거절한다. 공통 helper
`parse_numeric_lexeme(text, "int" | "float")`는 명시된 숫자 문법만 검사하며 유한 실수만
허용한다. 어떤 열을 읽을지, 보조 숫자 필드를 만들지는 기종 디코더가 결정한다.
원문 셀은 그대로 유지하고, `ReadRecord.context`에는 `raw_text`, `header`,
`header_raw_text`, `encoding`, `delimiter`, `quoting`을 보존한다.

CSV locator는 원문 `line_start/line_end`, `row_index`, `column_index`와 헤더를
사용한다. 실제 필드 byte 범위를 구하지 않은 경우 임의 값을 생성하지 않는다.

## JSON·JSONL·plist

`path`는 JSON Pointer 문자열 또는 키/인덱스 token sequence다. `iterate=True`이면
선택한 배열의 원소를 기록별로 반환한다. `fields`는 선택한 기록을 기준으로 읽을
상대 Pointer 목록이다. 필드는 중첩 leaf 경로를 유지하며 빈 객체·배열도 값으로
남긴다. 부모 배열의 `parent_locator`와 `element_index`를 보존한다.

기본 `flatten=True`는 leaf 필드를 반환한다. `flatten=False`는 선택한 객체나 배열을
하나의 원시 필드로 유지한다. 중복 object member처럼 native dictionary로 손실이
생기는 구조는 `structured-components-v1`의 순서 있는 typed 표현을 사용하고 원시
숫자 lexeme·UID 정보를 context에 보존한다. `max_component_nodes`로 크기를 제한한다.

```python
options = {"path": "/flights", "iterate": True, "fields": ["/id", "/position/latitude"]}
```

JSON 중복 member는 마지막 값으로 덮어쓰지 않고 occurrence와 member 경로를
남긴다. 숫자의 원문 lexeme를 context에 보존하고, 큰 정수·float 원시 비트가 JSON
검토 파일에서 손실되지 않도록 별도 encoding을 사용한다. JSON null과 문자
`"null"`, `false`, `0`, 빈 문자열·배열·객체, 필드 부재를 구분한다.

JSONL은 한 줄씩 읽고, 기본적으로 빈 줄은 오류다. `skip_blank_lines=True`로
빈 줄 건너뛰기를 명시할 수 있다. JSONL record의 경로는 원문 줄 번호와 줄 byte
위치를 함께 기록한다. 지원 인코딩의 줄 구분 특성은 리더 옵션과 테스트 범위를 따른다.

문자열이나 bytes 안의 JSON은 자동 추측해서 해석하지 않는다. 플러그인이
`embedded_fields`에 원본 `field_path`, `format="json" | "msgpack"`와 읽기 조건을
지정하면 공통 실행기가 해당 `parse_value` helper를 호출한다. 이전
`embedded_json_fields`는 JSON 규칙으로 호환되며 같은 필드를 양쪽에 중복 정의하면
거절한다. 원본 기록을 먼저 그대로
반환하고 추가 해석 결과는 부모 기록·필드 locator와 연결한 child 기록으로 보존한다.
기종 플러그인이 DB나 공통 리더에 직접 연결할 필요가 없다.

다음은 가상 DB BLOB을 MessagePack으로 읽고 그 안의 문자열을 다시 JSON으로 읽는
정의다. 실제 테이블·열·key 이름과 형식 조건은 기종 플러그인이 제공한다.

```python
options = {
    "table": "sample_events",
    "embedded_fields": {
        "payload": {"format": "msgpack", "embedded_fields": {
            "/detail": {"format": "json"},
        }},
    },
}
```

다음은 가상 DB의 `content` 열과 그 안의 `/attributes/drone_log` 문자열을 각각
JSON으로 읽는 정의다. 매 단계의 `fields` 경로는 선택 객체 기준이며 중첩 규칙의
key는 해당 단계에서 반환된 완전한 `field_path`를 사용한다.

```python
options = {
    "table": "events",
    "columns": ["id", "content"],
    "embedded_json_fields": {
        "content": {
            "fields": ["/attributes/drone_log"],
            "embedded_json_fields": {
                "/attributes/drone_log": {"path": ""},
            },
        },
    },
}
```

중첩 해석은 최대 4단계로 제한한다. 내부 JSON이 잘못됐으면 해당 child의 읽기 실패와
진단을 남기며 정상 원본 필드나 다른 정상 필드를 폐기하지 않는다. 원래 문자열·bytes는
그대로 보존하고, 디코딩된 값으로 덮어쓰지 않는다.

plist는 XML/binary plist를 `plistlib`로 읽고 같은 경로 선택 규칙을 적용한다.
Data(bytes), date, UID를 일반 문자열로 바꾸지 않고 자료형과 원래 값을 보존한다.
중복 plist dictionary 키는 조용히 덮어쓰지 않고 오류로 처리한다. 깊이와 필드 수는
`max_depth`·`max_fields`로 제한하며, 일반 문서 상한을 넘는 자료는 별도 방식이 필요하다.

## XML

`defusedxml`로 DTD·entity·외부 entity를 거절한다. `path`는 ElementTree 경로,
`namespaces`는 prefix mapping이며 `iterate=True`이면 선택 요소의 자식을 기록별로
읽는다. `include_attributes`와 `include_text`로 읽을 영역을 지정한다.

`ancestor_attributes=True`는 선택 요소와 조상의 정확한 경로·속성을
`context.xml_attribute_chain`에 보존한다. 속성의 실제 적용 범위나 기종별 type 해석은
디코더가 결정하며, 공통 리더가 조상 속성을 자식의 원본 속성으로 복사하지 않는다.

```python
options = {"path": ".//sample", "include_attributes": True, "include_text": True}
```

요소명·속성·text·tail과 같은 이름의 형제 순서를 경로에 유지한다. 비어 있는 요소는
빈 요소라는 context와 빈 문자열로 보존한다. XML 경로가 없거나 문법·보호 조건을
위반하면 진단을 반환하며 JSON/plist와 같은 문서·깊이·필드 수 제한을 적용한다.

## 텍스트·SRT

텍스트 기본 모드는 행 단위다. `pattern`의 named capture가 있으면 해당 필드를
반환한다. `mode=finditer`는 한 행의 여러 매치를, `block_start`는 연속 행 메시지를
구분한다. 일반 형식 읽기와 제조사 고유의 RPC·중첩 로그 문법 해석을 구분한다.

```python
options = {"mode": "finditer", "pattern": r"RPC\((?P<method>[^)]+)\)", "encoding": "utf-8"}
```

```python
options = {"mode": "block", "block_start": r"^BEGIN", "include_preamble": False}
```

원문 행 범위와 실제 byte 범위를 보존한다. UTF-8 및 명시적 UTF-16 계열을
지원하고, byte 위치를 보장하지 못하는 상태 기반 인코딩은 거절한다.
`max_line_bytes` 기본값은 1 MiB, 블록 상한은 기본 문서 제한이다. 읽지 못한 행은
raw hex와 `unreadable` 상태를 남기며 다른 정상 행을 보존한다.

`mode="document"`는 제한된 파일 본문을 한 문자열로 반환하고,
`trim_final_newline=True`일 때 마지막 줄바꿈 한 번만 제외한다. 공백·본문을 임의로
정리하지 않는다. `line_ending="lf"`는 LF만 제거해 바로 앞 CR을 원문으로 유지하며,
기본 `"crlf"`는 CRLF를 한 줄바꿈으로 취급한다.

`mode="balanced"`는 인용·escape와 중첩 `()`, `{}`, `[]`의 경계를 확인해 원문 span을
반환한다. `opener`, `quote_chars`, `max_depth` 또는 `pattern`과
`balanced_start_group`으로 경계 시작만 지정한다. 이는 문법 경계 도구이며 ObjC·Swift·
RPC·protobuf 텍스트의 필드 의미를 해석하지 않는다. `balanced_span`과
`iter_balanced_spans` helper의 인덱스는 문자열 character 범위다. 리더는 정확히
왕복 가능한 인코딩에서만 이를 실제 byte 범위로 연결한다.

SRT는 `index`, `start_raw`, `end_raw`, `text`와 있을 경우 settings를 보존한다.
시각 문자열을 UTC나 비행 시작 시각으로 바꾸지 않는다. 잘못된 블록은
`raw_block`과 진단으로 남기고 다음 블록을 계속 읽는다.

## 바이너리·MMKV·ULog

바이너리는 지정 범위를 읽으며 독자 형식의 프레임을 자동 추정하지 않는다.
`fields`는 이름·기록 내 offset과 explicit endian의 `struct` 형식 또는 bytes 길이를
지정한다. 기록 간격은 `record_size`, 시작은 `offset`, 읽을 수는 `count`로 지정한다.

```python
options = {"record_size": 8, "fields": [
    {"name": "counter", "offset": 0, "format": "<I"},
    {"name": "height_raw", "offset": 4, "format": ">f"},
]}
```

record·field의 실제 byte 범위를 남기고 raw bytes와 원시 숫자 자료형을 보존한다.
기록 끝을 넘는 필드, 명시되지 않은 endian, 잘린 마지막 기록은 오류다.

MMKV는 파일 앞 uint32 LE 유효 길이와 선행 varint를 읽고, 유효 구간 안의
key 길이/key/value 길이/value bytes를 순차 반환한다. `keys`로 키를 선택할 수 있다.
유효 끝 이후 padding은 검색하지 않고 중복 키와 원래 순번을 보존한다. 선행 수치는
원시 메타데이터로 남기며 삭제·현재값의 의미를 추측하지 않는다. 계정 키별 내부
문자열/JSON 해석은 별도 검증된 규칙이 담당한다. CRC 검증·암호화·삭제 복구 옵션은
미지원으로 거절하며, CRC 파일이 제공됐다는 기록을 검증 완료로 표현하지 않는다.

ULog는 `datasets` 또는 `dataset`, 선택적 `multi_id`, `fields` 조건을 받아 `pyulog`로
읽은 표본을 순서대로 반환한다. dataset·multi_id·row_index와 원시 dtype을 보존하고
표본의 물리 byte offset을 추정하지 않는다. 중복 timestamp를 지우거나 시간을
UTC로 정규화하지 않는다. 라이브러리의 문서 구성 방식 때문에 입력 크기를 별도로
제한하며, ULog 읽기 기반과 특정 기종의 비행 의미 해석은 각각 검증한다.

Realm·DAT·FlightReplay 등 다른 독자 형식은 전용 디코더나 검증된 리더가 필요하다.
범용 바이너리 리더가 존재한다는 이유로 이 형식을 완전히 지원한다고 표시하지 않는다.

## YAML·MessagePack·미디어 metadata

`yaml-v1`은 SafeLoader 기반으로 문서·키 경로·원래 scalar 자료형을 반환한다.
JSON과 같은 `path`, `fields`, `iterate`, `flatten` 선택과 문서/깊이/노드 제한을 적용한다.
중복 mapping key·alias·위험한 constructor/tag는 명시적으로 거절한다. YAML tag,
원문 lexeme와 line/column mark는 context에 보존하고 실제 byte 위치로 가장하지 않는다.

`msgpack-v1`은 원시 bytes를 읽으며 JSON 여부를 추측하지 않는다. `path`, `fields`,
`iterate`, `max_depth`, `max_fields`를 적용하고, 기본 한 객체와 명시적
`stream_objects=True`의 복수 객체를 구분한다. 이 옵션은 제한된 문서 내 객체 순차
반환이며 대용량 원본 streaming을 뜻하지 않는다. 중복 map key와 비문자 key는 원래
entry 순서·typed key를 locator에 보존한다. 비문자 key의 표시 경로는 `@key[ordinal]`이고
실제 key는 `key_path`에 있다. binary, ExtType의 code·payload, Timestamp의 초·나노초를
보존한다. 잘못된 UTF-8 string은 읽기 실패와 원시 hex로 남긴다.

`exif-v1`은 JPEG에서 `tag_ids`, `ifds`, `max_fields` 조건으로 metadata만 읽는다.
IFD0/Exif/GPSInfo/Interop/IFD1과 tag ID를 locator에 유지하며, rational은 분자·분모,
bytes는 bytes로 보존한다. EXIF 없음과 선택 tag 없음은 정상 0건이다. pixel load,
사진 회전·재저장, GPS 도 단위 환산이나 날짜의 UTC 변환을 수행하지 않는다.

`isobmff-v1`은 box의 size/type, extended size, size=0, UUID extended type과 부모·파일
경계를 검사한다. `types`로 반환할 box를 선택하고 `container_types`로만 하위 box를
탐색한다. `offset`, `length`, `max_depth`, `max_boxes`를 지정할 수 있다. 원시 헤더와
payload 범위를 보존하고 `mdat` payload 전체를 읽지 않는다. `mvhd` version별 필드
선택·숫자 의미·creation time의 시간 기준은 기종 디코더에 남긴다.

## 전용 디코더 호출과 출처

`ExtractionDefinition`은 아래 세 callback 중 하나만 지정한다.

| callback | 입력 | 반환 |
| --- | --- | --- |
| `decoder` | `ReadRecord` | 기록 하나, `None`, 또는 기록 iterator |
| `decoder_with_context` | `ReadRecord`, `DecoderContext` | 기록 하나, `None`, 또는 기록 iterator |
| `file_decoder` | `DecoderInput` | 기록 iterator; `reader_id="decoder-v1"` 사용 |

`DecoderContext`는 target/case/input/file ID, 파일 역할·논리 경로, profile/version,
`locator_space`, provenance와 configuration을 읽기 전용으로 제공한다.
`configuration`은 정의의 `context`, `read_options`는 정의의 `options`를 각각 보존한다.
`DecoderInput.open()`의 cursor에는 `size`, `tell`, 절대 위치 `seek`, 제한된 `read`와
`read_exact`만 있고 쓰기 메서드나 DB 연결은 없다. `read_range`와 `check_cancel`도
제공한다. 공통 실행기가 실제 파일 접근·해시·범위·자원 정리를 관리한다. 제조사별
frame 길이·CRC/XOR·schema 선택·resync 정책은 플러그인에서 검증한 구현이 제공해야 한다.

부모를 먼저 `record_key`와 함께 반환하고 자식에 `parent_key`를 지정하면 실행기가
실제 `ParsedRecord.source.parent_record_id`를 연결한다. 단순 배열 부모 경로는
`parent_locator`로 별도 보존한다. context와 provenance는 재계산하지 않고 보존한다.

Evidence `file_entry.vfs_path_spec.parser_context`의 `locator_space`와 `provenance`는
준비 단계가 제공한 metadata다. 외부 해독 파일은 자체 Evidence 파일 참조와 해시로
등록하고 원본 파일·container/member·decoder/output 정보는 확인된 관계만 provenance에
담는다. 리더의 배열 순번을 원본 frame index로 추정하거나 해독 output offset을 원본
암호문 byte offset으로 표시하지 않는다. ZIP/TAR 열기·해제·새 입력 등록은 앞단의 입력·
작업 준비 책임이며 이번 공통 파서는 준비 파일과 해당 출처 전달을 지원한다.

## 결과 확정과 진단

`ParsedRecord`는 원시 필드·값 상태·위치와 파서/리더 버전을 담는 읽기 전용 메모리
객체다. JSONL은 후속 매핑 단계에서 생성한다. 검토용 CLI JSON snapshot은 전달 계약이
아니다. `stream()`은 provisional 기록을 순차 전달하며 끝난 뒤 최종 상태를 확인한다.
매핑 writer는 임시 출력으로 처리한 뒤 `SUCCEEDED`에서만 확정한다. 실패·취소·중단의
부분 결과는 사유와 함께 미확정 상태로 보존하며 후속 적재 대상으로 선택하지 않는다.
이 산출물 보존은 후속 writer 책임이다. `run()`은 제한된 소형 수집 wrapper다.
접근·필수 snapshot·해시·플러그인/리더 사전검사가 실패하면 `ParserError`로 반환하며
아직 실행 시도가 없으므로 `parse_run`과 `stream.result`를 만들지 않는다.

필드 실패는 해당 필드의 `unreadable`·raw payload·진단으로 남기고 가능한 정상 필드를
보존한다. 컨테이너가 읽혔어도 필드 진단이 있으면 모든 값을 valid로 취급하지 않는다.
target 실패·취소에서는 성공 출력으로 확정하지 않되 이미 생성한 기록 수를 실행 이력에
보존한다. 오류 객체는 code/message/module/occurred_at/details를 기본으로 하며
알려진 파일 참조와 형식별 위치를 함께 전달한다.
