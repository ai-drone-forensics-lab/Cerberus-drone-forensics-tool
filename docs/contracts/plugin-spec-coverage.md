# 기종별 원본 규칙과 공통 파서의 대응

사용자가 제공한 6개 ZIP은 각 기종의 원본 파싱 규칙 Markdown을 담는다.
실행 가능한 Python 플러그인 패키지가 아니며, 이 문서들을 읽었다고 각 기종의
파서가 구현되거나 검증된 것은 아니다. 첨부 명세의 명령은 실행하지 않았다.

이번 변경은 공통 리더·호출 계약·출처 전달을 보완한다. 제조사별 테이블·키 경로·
메시지 이름·프레임 layout·CRC/XOR·복호화·매핑 조건은 외부 플러그인이 제공한다.
기종별 `plugins/` 구현을 새로 작성하지 않는다. 아래의 지원은 공통 기능을 뜻하며
해당 기종의 모든 실제 입력에서 파싱 성공했다는 뜻이 아니다.

## CSV 조건의 의미와 제공 주체

| 조건 | 공통 리더에서 쓰는 이유 | 제공 주체·현재 기본값 |
| --- | --- | --- |
| `encoding` | bytes를 문자열로 읽는 방식 | 플러그인 옵션, 기본 `utf-8-sig` |
| `delimiter` | 쉼표·탭 등 열 경계 | 플러그인 옵션, 기본 `,` |
| `header` | 첫 CSV 기록을 열 이름으로 소비할지 | 플러그인 옵션, 기본 `True` |
| `skip_rows` | 헤더 앞의 설명 기록 처리 | 플러그인 옵션, 기본 0; CSV 기록 단위 |
| `required_headers` | 적용 프로필의 필수 열 확인 | 플러그인이 검증한 열 이름 목록 |
| 중복·열 수 정책 | 누락·추가 열을 허용할지 | 기본 보존, 엄격한 프로필은 `error` 지정 |
| 인용·escape | 열 안의 구분자·줄바꿈 처리 | 플러그인 옵션과 CSV 문법 |

사용자가 매번 이 값을 입력하는 구조가 아니다. 플러그인의 파일·프로필 판별과
추출 정의에서 전달한다. 기본값은 공통 실행을 위한 값이며 제조사별 검증 결과가 아니다.

6개 문서에는 CSV 인코딩·구분자가 제조사별로 확정되어 있지 않다. HOVER는 헤더를
사용하고 중복 헤더·열 수 불일치를 정상 waypoint로 반환하지 말라고 명시한다(H 262–272,
837행). H 910행의 UTF-8·BOM 없음 규칙은 매핑 JSONL에 대한 규칙이며 CSV 인코딩으로
전용할 수 없다. 다른 문서에 CSV가 없다는 사실도 그 기종의 입력이 모두 CSV가
아니라는 보편적 판정으로 확대하지 않는다.

## 기종별 공통 지원과 기종 영역

| 첨부 | 원문 근거 | 공통 파서에서 제공·보완한 기능 | 기종 플러그인에 남는 것 | 미확정·제한 |
| --- | --- | --- | --- | --- |
| Atom | A 5–14, 22–35, 173–194, 346, 690–691행 | 안전한 YAML·XML/조상 속성·JSON/plist 구조 선택, `flatten=False`, 단일 본문과 balanced 경계, 범위 기반 전용 decoder 입력 | 클래스·필드·type 분기, 정확한 YAML/객체 경로, 비JSON ObjC/Swift 문법·프레임 해석 | CSV 조건 미기재. strict JSON으로 ObjC 표시를 읽지 않음. MMKV·Realm의 모든 변형 지원을 주장하지 않음 |
| HOVER | H 5, 25–37, 48–50, 262–272, 837, 913–914행 | CSV 필수 헤더·중복·열 수 정책, 원문 보존, 객체/배열 보존 선택, ULog dataset locator, 부모→여러 자식 연결, 내부 JSON | waypoint와 trajectory 구분, 실제 열·숫자 변환 선택, RPC wrapper·메시지명, 경고·상태 의미 | CSV encoding/delimiter 미확정. 빈 원문 배열과 자식 기록 0건은 다른 개념. 실제 손상 ULog를 성공으로 바꾸지 않음 |
| FIMI | F 5–13, 17–25, 29–66, 156–161행 | 바이트 범위·primitive, 전용 decoder cursor/context, JSON/plist/XML, JPEG EXIF, ISO BMFF box 경계 | BOX/FIMILink 프레임·체크섬·layout·별칭, Android/iOS 상이한 경로, `mvhd` version별 의미·필드 선택 | CSV 조건 미기재. 미확정 payload·복호화·Realm 삭제 복구를 새로 해석하지 않음 |
| DJI NEO | N 7–13, 34–52, 98–106, 149–164행 | JSON/JSONL·연속 텍스트, 0~N decoder와 부모 참조, 제한된 raw cursor, 원본·해독 공간별 provenance | DJI Log v3 frame·CRC/XOR·자기기술 schema, 메시지별 박스·요청·미디어 추출 | CSV 조건 미기재. ZIP 수집 상태·member 준비는 앞단에 연결. 특정 CRC/XOR나 DAT decoder를 구현하지 않음 |
| DJI FLY | D 7–15, 19–32, 65–78, 96–109, 119–120, 156–168, 225–234행 | JSON 배열/JSONL, WAL/SHM SQLite, BLOB→MessagePack→JSON, EXIF, decoder context와 locator space | type/parsedClass 분기, 실제 SQL·key·선택 필드, 외부 해독 출력과 원본 연결 근거 | CSV 조건 미기재. native FlightRecord TXT를 해독 JSON으로 가장하지 않음. decoder 출력 순서를 원본 순서로 추정하지 않음 |
| Mavic Air 2 | M 7–14, 18–36행 | manifest JSON·객체 경로, 연속 텍스트, 범위 cursor·context와 0~N decoder, 원시 byte 위치 | DJI Log v3·VIO/NAV frame·자기기술 layout, session별 선언 연결, 원본 메시지 선택 | CSV 조건 미기재. 앱 자료는 별도 DJI FLY 명세. 선언만으로 알려지지 않은 payload를 해석하지 않음 |

## 호출·출처 계약

플러그인은 SQL·경로·배열·패턴·인코딩·헤더 조건을 `ExtractionDefinition.options`로
제공한다. 공통 리더는 읽기와 기본 구조를 제공하고, 전용 해석은 callback에 남긴다.

- `decoder(record)`와 `decoder_with_context(record, context)`는 0~N 기록을 반환한다.
- `file_decoder(input)`은 `decoder-v1`과 함께 사용하며 제한된 읽기 전용 cursor를 받는다.
- context는 기존 ID·논리 경로·profile·locator space·provenance·configuration·read options를 보존한다.
- 부모를 먼저 `record_key`로 반환하고 자식의 `parent_key`를 실제 부모 기록 ID로 연결한다.
- 원본 배열·사전 전체가 필요하면 `flatten=False`를 지정한다. 반복 member는 손실 없는 typed 표현으로 남긴다.
- SQLite BLOB·plist Data의 내부 값은 `embedded_fields`에서 형식을 명시한 경우만 추가 해석한다.
- `vfs_path_spec.parser_context`는 앞단이 제공한 출처 metadata다. 임시 경로를 원본 경로로 대체하지 않는다.

외부 해독 파일은 자체 Evidence 참조·해시가 있어야 한다. 원본 TAR/ZIP member,
원본 offset, decoder·version, output hash와 output offset은 확인된 정보만 provenance에
담는다. SDK가 제공하지 않은 물리 byte offset이나 원본 순서를 만들지 않는다.
ZIP/TAR 열기·추출·등록은 B의 입력·작업 준비 경계이며 이번 변경에서 새로 구현하지 않는다.

이 내부 Python DTO의 읽기 상태는 `present/null/absent/unreadable`이다. 첨부 문서의
`explicit_null/missing`과 의미를 대응할 수 있으나, 매핑 JSONL 외피나 `cerberus.mapped.v4`
작성기를 이번 공통 리더 변경으로 구현했다고 주장하지 않는다. 파싱은 메모리 객체를
전달하고 매핑·정규화·DB 적재는 후속 계층에 둔다.

## 근거 문서

행 번호는 사용자 첨부 ZIP 내부 Markdown의 LF 기준 1부터 시작한다. 아래는 문서
식별자이며 실제 샘플 원시값·개인 식별값·로컬 자료 경로는 이 대응표에 포함하지 않는다.

| 약호 | ZIP | 내부 문서 |
| --- | --- | --- |
| A | `Atom.zip` | `1 원본 파싱 규칙 c4497df963a84df9a7d282d2463545f7.md` |
| H | `Hover.zip` | `1 원본 파싱 규칙 a91d0c657843422eab56a509b8c355be.md` |
| F | `fimi.zip` | `1 원본 파싱 규칙 6ab175c6c872416fa0281641ba45f269.md` |
| N | `Dji neo.zip` | `1 원본 파싱 규칙 4dc51d392b2b4fa8a544314e793e10c4.md` |
| D | `Dji fly.zip` | `1 원본 파싱 규칙 41b09e01e8ca8061a18ce38a704549ac.md` |
| M | `Mavicair2.zip` | `1 원본 파싱 규칙 6945e3cd861f4cac85c02a6dc222394c.md` |
